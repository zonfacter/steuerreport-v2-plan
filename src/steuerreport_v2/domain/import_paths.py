"""Constrain HTTP file inputs to operator-owned roots, independent of the web profile."""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Iterator

from steuerreport_v2.paths import PROJECT_ROOT


class ImportPathError(Exception):
    """Use a fixed public error. Never echo the rejected path or an OS error."""


def import_root() -> Path:
    return Path(os.environ.get("STEUERREPORT_USERTRANSFER_ROOT", PROJECT_ROOT / "imports")).expanduser()


def artifact_root() -> Path:
    # Docker uses /app/var -> /state/var. Start at the state directory directly.
    base = Path(os.environ.get("STEUERREPORT_STATE_DIR", PROJECT_ROOT))
    return Path(os.environ.get("STEUERREPORT_ARTIFACT_ROOT", base / "var/staging_audits")).expanduser()


def _checked(value: str, root: Path, *, directory: bool = False) -> Path:
    if (not value or not root.is_absolute() or root == root.parent
            or ".." in root.parts or any(ord(char) < 32 for char in value)):
        raise ImportPathError
    path = Path(value)
    if ".." in path.parts or (path.anchor and not path.is_absolute()):
        raise ImportPathError
    if os.name == "nt" and (path.drive.startswith("\\") or any(":" in part for part in path.parts[1:])):
        raise ImportPathError
    if not path.is_absolute():
        path = root / path
    if not path.is_relative_to(root) or (path == root and not directory):
        raise ImportPathError
    try:
        # lstat every component before canonicalization, including the configured root.
        for part in [*reversed(path.parents), path]:
            try:
                meta = part.lstat()
            except FileNotFoundError:
                break  # Compatible with the existing "missing" preflight response.
            if stat.S_ISLNK(meta.st_mode) or (getattr(meta, "st_file_attributes", 0) & 0x400):
                raise ImportPathError
            if part != path or directory:
                if not stat.S_ISDIR(meta.st_mode):
                    raise ImportPathError
            elif not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                raise ImportPathError
        normalized = os.path.realpath(path)
        if Path(normalized) != path:
            raise ImportPathError
        if directory and path == root:
            return root
        # The trailing separator excludes sibling directories sharing the prefix.
        if normalized.startswith(str(root) + os.sep):
            return Path(normalized)
        raise ImportPathError
    except (OSError, ValueError, RuntimeError):
        raise ImportPathError from None


def import_path(value: str, *, directory: bool = False) -> str:
    return str(_checked(value, import_root(), directory=directory))


def artifact_path(value: str) -> Path:
    if Path(value).suffix.lower() != ".json":
        raise ImportPathError
    return _checked(value, artifact_root())


def price_config(value: str) -> str:
    name = "configs/crypto_price_sources.json"
    if value in {name, str(PROJECT_ROOT / name)}:
        return str(_checked(name, PROJECT_ROOT))
    if Path(value).suffix.lower() != ".json":
        raise ImportPathError
    return import_path(value)


def scan_files(
    root: Path, suffixes: set[str], *, rejected: list[Path] | None = None,
) -> Iterator[Path]:
    """Never traverse linked directories or hand linked files to a parser."""
    allowed = import_root()
    directory = _checked(str(root), allowed, directory=True)
    for path in sorted(directory.rglob("*")):
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            if rejected is None:
                raise ImportPathError
            rejected.append(path)
            continue
        if path.suffix.lower() in suffixes and path.is_file():
            yield _checked(str(path), allowed)


def read_regular_text(path: Path, *, root: Path, encoding: str = "utf-8") -> str:
    """Revalidate at open time and walk from the filesystem root without following links."""
    path = _checked(str(path), root)
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        return path.read_text(encoding=encoding)
    flags = os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(os.sep, flags | os.O_DIRECTORY)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        filename = os.path.basename(path)
        if filename in {"", ".", ".."}:
            raise ImportPathError
        fd = os.open(filename, flags | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "r", encoding=encoding) as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
            raise ImportPathError
        return stream.read()
