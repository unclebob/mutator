import errno
from pathlib import Path

import pytest

from mutator.workers import delete_tree, importers_of


def test_delete_tree_retries_when_a_directory_gains_a_file(tmp_path, monkeypatch):
    tree = tmp_path / "worker"
    tree.mkdir()
    (tree / "old-report.xml").write_text("done", encoding="utf-8")
    injected = {"count": 0}
    original_rmdir = Path.rmdir

    def rmdir(self):
        if self == tree and injected["count"] == 0:
            injected["count"] += 1
            (self / "late-report.xml").write_text("flushed", encoding="utf-8")
            raise OSError(errno.ENOTEMPTY, "Directory not empty")
        return original_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", rmdir)
    delete_tree(tree, attempts=3, sleep=lambda _: None)
    assert not tree.exists()
    assert injected["count"] == 1


def test_delete_tree_tolerates_a_file_that_vanishes(tmp_path, monkeypatch):
    tree = tmp_path / "worker"
    tree.mkdir()
    vanishing = tree / "report.xml"
    vanishing.write_text("temp", encoding="utf-8")
    original_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == vanishing and vanishing.exists():
            original_unlink(self)
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    delete_tree(tree, attempts=1, sleep=lambda _: None)
    assert not tree.exists()


def test_delete_tree_ignores_a_missing_path(tmp_path):
    missing = tmp_path / "already-gone"
    delete_tree(missing, attempts=1, sleep=lambda _: None)
    assert not missing.exists()


def test_delete_tree_removes_a_regular_file(tmp_path):
    path = tmp_path / "worker-file"
    path.write_text("x", encoding="utf-8")
    delete_tree(path, attempts=1, sleep=lambda _: None)
    assert not path.exists()


def test_delete_tree_unlinks_a_symlink_without_following_it(tmp_path):
    real = tmp_path / "project"
    real.mkdir()
    kept = real / "important.txt"
    kept.write_text("keep", encoding="utf-8")
    tree = tmp_path / "worker"
    tree.mkdir()
    (tree / "src").symlink_to(real)
    link_root = tmp_path / "worker-link"
    link_root.symlink_to(real)
    delete_tree(tree, attempts=1, sleep=lambda _: None)
    delete_tree(link_root, attempts=1, sleep=lambda _: None)
    assert not tree.exists()
    assert not link_root.exists()
    assert kept.read_text(encoding="utf-8") == "keep"


def test_delete_tree_unlinks_a_symlink_that_vanishes(tmp_path, monkeypatch):
    real = tmp_path / "project"
    real.mkdir()
    kept = real / "important.txt"
    kept.write_text("keep", encoding="utf-8")
    link = tmp_path / "worker-link"
    link.symlink_to(real)
    original_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == link and link.is_symlink():
            original_unlink(self)
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    delete_tree(link, attempts=1, sleep=lambda _: None)
    assert not link.exists()
    assert kept.read_text(encoding="utf-8") == "keep"


def test_symlink_replaces_a_file_and_creates_a_missing_parent(tmp_path):
    from mutator.workers import symlink

    target = tmp_path / "real.txt"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "nested" / "link.txt"
    link.parent.mkdir()
    link.write_text("old", encoding="utf-8")
    symlink(link, target)
    other = tmp_path / "deep" / "child" / "link.txt"
    symlink(other, target)
    assert link.is_symlink()
    assert link.read_text(encoding="utf-8") == "keep"
    assert other.is_symlink()
    assert other.read_text(encoding="utf-8") == "keep"
    assert target.read_text(encoding="utf-8") == "keep"


def test_delete_tree_reraises_after_the_attempts_are_exhausted(tmp_path, monkeypatch):
    tree = tmp_path / "worker"
    tree.mkdir()
    (tree / "stuck.txt").write_text("x", encoding="utf-8")

    def rmdir(self):
        raise OSError(errno.ENOTEMPTY, "Directory not empty")

    monkeypatch.setattr(Path, "rmdir", rmdir)
    sleeps: list[float] = []
    with pytest.raises(OSError) as caught:
        delete_tree(tree, attempts=3, sleep=sleeps.append)
    assert caught.value.errno == errno.ENOTEMPTY
    assert sleeps == [0.25, 0.5]
    assert tree.exists()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_importers_of_follows_the_imports_of_the_nearest_package_json(tmp_path):
    _write(
        tmp_path / "package.json",
        """{"imports": {
            "#src/*": "./src/*",
            "#bare/*": "./src/*.ts",
            "#built/*.js": "./src/*.ts",
            "#target": {"browser": null, "default": ["./src/target.ts"]}
        }}""",
    )
    _write(tmp_path / "src" / "target.ts", "export const x = 1;\n")
    _write(tmp_path / "test" / "pattern.ts", "import { x } from '#src/target.ts';\n")
    _write(tmp_path / "test" / "bare.ts", "import { x } from \"#bare/target\";\n")
    _write(tmp_path / "test" / "suffix.ts", "import { x } from '#built/target.js';\n")
    _write(tmp_path / "test" / "exact.ts", "import { x } from '#target';\n")
    _write(tmp_path / "test" / "outer.ts", "import './pattern.ts';\n")
    _write(tmp_path / "test" / "undeclared.ts", "import '#other/target.ts';\n")
    _write(tmp_path / "test" / "longer.ts", "import '#target/more';\n")
    _write(tmp_path / "test" / "sibling.ts", "import '#src/other.ts';\n")
    # Another package has its own imports, so `#src` means nothing there.
    _write(tmp_path / "packages" / "a" / "package.json", "{}")
    _write(tmp_path / "packages" / "a" / "own.ts", "import '#src/target.ts';\n")
    assert importers_of(tmp_path, "src/target.ts") == {
        "test/bare.ts",
        "test/exact.ts",
        "test/outer.ts",
        "test/pattern.ts",
        "test/suffix.ts",
    }


@pytest.mark.parametrize("manifest", [None, "not json", "[]", '{"imports": []}', '{"imports": {"#a": 1}}'])
def test_importers_of_ignores_a_manifest_without_imports(tmp_path, manifest):
    if manifest is not None:
        _write(tmp_path / "package.json", manifest)
    _write(tmp_path / "a.ts", "export const x = 1;\n")
    _write(tmp_path / "aliased.ts", "import '#a';\n")
    _write(tmp_path / "relative.ts", "import './a';\n")
    assert importers_of(tmp_path, "a.ts") == {"relative.ts"}
