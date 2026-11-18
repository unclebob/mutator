import errno
import os
from pathlib import Path

import pytest

from mutator.workers import create_workers, delete_tree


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



def _project(root: Path) -> None:
    package = root / "pkg"
    (package / "src").mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "src" / "__init__.py").write_text("", encoding="utf-8")
    (package / "src" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package / "other.py").write_text("", encoding="utf-8")


def test_package_inits_on_the_source_path_resolve_inside_the_worker(tmp_path):
    root = tmp_path / "proj"
    _project(root)
    original = (root / "pkg" / "src" / "mod.py").read_bytes()

    [worker] = create_workers(tmp_path / "run", root, "pkg/src/mod.py", original, 1)

    for init in (worker / "pkg" / "__init__.py", worker / "pkg" / "src" / "__init__.py"):
        assert not init.is_symlink()
        assert init.resolve().is_relative_to(worker.resolve())
    assert (worker / "pkg" / "other.py").is_symlink()


def test_a_mutated_package_init_is_the_worker_copy(tmp_path):
    root = tmp_path / "proj"
    _project(root)
    original = (root / "pkg" / "src" / "__init__.py").read_bytes()

    [worker] = create_workers(tmp_path / "run", root, "pkg/src/__init__.py", original, 1)

    init = worker / "pkg" / "src" / "__init__.py"
    assert not init.is_symlink()
    assert init.read_bytes() == original


def test_a_python_tree_beside_the_source_is_mirrored_not_linked(tmp_path):
    root = tmp_path / "proj"
    _project(root)
    (root / "tests" / "unit").mkdir(parents=True)
    (root / "tests" / "unit" / "test_mod.py").write_text("", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "index.md").write_text("", encoding="utf-8")
    original = (root / "pkg" / "src" / "mod.py").read_bytes()

    [worker] = create_workers(tmp_path / "run", root, "pkg/src/mod.py", original, 1)

    assert not (worker / "tests").is_symlink()
    assert not (worker / "tests" / "unit").is_symlink()
    assert (worker / "tests" / "unit" / "test_mod.py").is_symlink()
    escaped = Path(os.path.realpath(worker / "tests" / "unit" / ".." / ".."))
    assert escaped == worker.resolve()
    assert (worker / "docs").is_symlink()
