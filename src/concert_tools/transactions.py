"""Publish validated bundle edits in one filesystem operation."""

from __future__ import annotations

import ctypes
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .bundle import reject_nested_destination, reject_symlink_tree
from .errors import ConcertFormatError


def _rename(source: Path, destination: Path, *, exchange: bool) -> None:
    """Swap existing directories or exclusively create the destination. Fail closed."""
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin":
        # sys/stdio.h: RENAME_SWAP, RENAME_EXCL
        result = libc.renamex_np(src, dst, 2 if exchange else 4)
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        # AT_FDCWD with RENAME_EXCHANGE or RENAME_NOREPLACE
        result = libc.renameat2(-100, src, -100, dst, 2 if exchange else 1)
    else:
        raise OSError("This platform does not support atomic bundle publication.")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def _snapshot(path: Path) -> dict[Path, tuple[int, int, int, int]]:
    """Detect changes to the live tree while an edit is being prepared."""
    result = {}

    def visit(item: Path) -> None:
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ConcertFormatError(f"Symlink inside bundle is not supported: {item}")
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ConcertFormatError(f"Unsupported file in bundle: {item}")
        result[item] = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if stat.S_ISDIR(info.st_mode):
            for child in item.iterdir():
                visit(child)

    visit(path)
    return result


def _copy(source: Path, target: Path) -> None:
    if sys.platform == "darwin":
        # A write to an APFS clone can bump the source ctime after a delay.
        # Keep the strict snapshot check and copy independently, including forks and ACLs.
        result = subprocess.run(
            ["/usr/bin/ditto", "--noclone", source, target],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise OSError(f"Could not stage {source}: {result.stderr.strip()}")
    else:
        shutil.copytree(source, target, symlinks=True)
    reject_symlink_tree(target, kind="staged bundle")


def _check_destination(source: Path, destination: Path) -> None:
    reject_nested_destination(source, destination)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Refusing to overwrite {destination}")
    # On case-insensitive volumes a spelling variant can designate the same directory.
    for parent in destination.resolve(strict=False).parents:
        if parent.exists() and parent.samefile(source):
            raise ConcertFormatError("Destination cannot be inside its source bundle.")


@contextmanager
def stage_clone(source: Path, destination: Path) -> Iterator[Path]:
    """Prepare a clone privately and refuse to overwrite even a late-arriving destination."""
    source, destination = Path(source).absolute(), Path(destination).absolute()
    if not source.is_dir():
        raise ConcertFormatError(f"Expected a regular bundle directory: {source}")
    _check_destination(source, destination)
    before = _snapshot(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".concert-tools-", dir=destination.parent) as temp:
        staged = Path(temp) / destination.name
        _copy(source, staged)
        yield staged
        if before != _snapshot(source):
            raise ConcertFormatError(f"Bundle changed during cloning: {source}")
        _rename(staged, destination, exchange=False)


@contextmanager
def edit_bundle(path: Path, *, dry_run: bool = False, backup: Path | None = None) -> Iterator[Path]:
    """Yield a private copy. The caller must verify its changes before leaving the block.

    Errors discard staged writes. A dry run skips both backup and publication.
    An optional backup is a new copy of the original, published before the edit.
    Keep the bundle closed in MainStage during editing.
    """
    path = Path(path).absolute()
    if not path.is_dir() or path.is_symlink() or path.name in {"", ".."}:
        raise ConcertFormatError(f"Expected a regular bundle directory: {path}")
    if backup is not None:
        backup = Path(backup).absolute()
        _check_destination(path, backup)
        if not backup.parent.is_dir():
            raise ConcertFormatError(f"Invalid backup parent: {backup.parent}")

    before = _snapshot(path)
    with tempfile.TemporaryDirectory(prefix=".concert-tools-", dir=path.parent) as temp:
        staged = Path(temp) / path.name
        _copy(path, staged)
        yield staged
        if dry_run:
            return
        reject_symlink_tree(staged, kind="staged bundle")
        if backup is not None:
            with stage_clone(path, backup):
                if before != _snapshot(path):
                    raise ConcertFormatError(f"Bundle changed during backup: {path}")
        if before != _snapshot(path):
            raise ConcertFormatError(f"Bundle changed during edit: {path}")
        _rename(staged, path, exchange=True)
