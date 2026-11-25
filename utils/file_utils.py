# utils/file_utils.py

"""File operation utilities."""

import datetime
import hashlib
import os
import platform
import re
import stat
import sys
from datetime import datetime as dt
from pathlib import Path, PureWindowsPath
from typing import Optional

from utils.platform_utils import get_platform_info


def path_is_native_and_exists(path_obj: Path) -> bool:
    """
    Checks if a Path/PurePath object is compatible with the native OS and exists on disk.
    """
    try:
        # Convert PurePath to concrete Path for current OS
        concrete_path = Path(path_obj)

        # Check if it's the right type of path for current OS
        is_windows_path_type = isinstance(path_obj, PureWindowsPath)
        is_on_windows_os = platform.system() == "Windows"

        path_is_native = (is_windows_path_type and is_on_windows_os) or (
            not is_windows_path_type and not is_on_windows_os
        )

        if not path_is_native:
            return False

        # Now check if the concrete path exists
        return concrete_path.exists()

    except (TypeError, OSError, ValueError):
        # Errors can occur if the path string is invalid on the current OS
        return False


def format_size(size_bytes: int) -> str:
    """Formats bytes into a human-readable string (KB, MB, GB)."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    size = float(size_bytes) / 1024.0
    for unit in ["KB", "MB", "GB", "TB"]:
        if size < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} PB"


def _comparable_ctime_ns(st):
    # On Windows, CPython 3.12+ fills st_ctime differently depending on the call:
    # os.stat()/DirEntry.stat() keep the legacy creation time, while os.fstat()
    # reports the NTFS change time. Comparing those two would flag every
    # written file as changed, so on Windows compare the creation time, which
    # all of them report identically (st_birthtime_ns; before 3.12 st_ctime_ns
    # already is the creation time everywhere). POSIX keeps the inode change time.
    if os.name == "nt":
        return getattr(st, "st_birthtime_ns", st.st_ctime_ns)
    return st.st_ctime_ns


def _same_file_version(first, second):
    # Windows DirEntry metadata may omit device/inode numbers. Compare identity
    # when supplied, and always compare the available size and nanosecond dates.
    identity_known = first.st_ino and first.st_dev and second.st_ino and second.st_dev
    return (
        (not identity_known or (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino))
        and first.st_size == second.st_size
        and first.st_mtime_ns == second.st_mtime_ns
        and _comparable_ctime_ns(first) == _comparable_ctime_ns(second)
    )


def calculate_file_hash(file_path: Path, hash_algo: str, *, cancel_event=None, expected_stat=None) -> str:
    """Hash all bytes, rejecting cancellation or a detected file-version change.

    Compare the indexed metadata with the opened file and recheck both the
    descriptor and pathname after reading. This is a best-effort consistency
    check on a live filesystem, not a filesystem snapshot or a file lock.
    """
    hash_obj = hashlib.new(hash_algo)
    try:
        if cancel_event is not None and cancel_event.is_set():
            return ""
        expected = expected_stat if expected_stat is not None else file_path.stat()
        if not stat.S_ISREG(expected.st_mode):
            raise OSError("Not a regular file")
        with file_path.open("rb") as f:
            opened = os.fstat(f.fileno())
            if not stat.S_ISREG(opened.st_mode) or not _same_file_version(expected, opened):
                raise OSError("File changed between metadata lookup and hashing")
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return ""
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                hash_obj.update(chunk)
            if not _same_file_version(opened, os.fstat(f.fileno())) or not _same_file_version(opened, file_path.stat()):
                raise OSError("File changed while hashing")
        return hash_obj.hexdigest()
    except OSError as e:
        print(f"Warning: Could not read file {file_path}: {e}", file=sys.stderr)
        return ""


def parse_size(size_str: str) -> int:
    """Parse size string like '5MB', '2.5GB' to bytes."""
    if not size_str or size_str.lower() == "any":
        return 0

    size_str = size_str.strip().upper()
    match = re.match(r"^([\d.]+)\s*([KMGT]?B?)$", size_str)
    if not match:
        raise ValueError(f"Invalid size format: {size_str}")

    number = float(match.group(1))
    unit = match.group(2) or "B"

    if len(unit) == 1 and unit in "KMGT":
        unit += "B"

    multipliers = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
    return int(number * multipliers.get(unit, 1))


def parse_date(date_str: str) -> Optional[dt]:
    """Parse date string in various formats."""
    if not date_str or date_str.lower() in ["any", ""]:
        return None

    # Handle relative dates in multiple languages
    date_str_lower = date_str.lower()
    now = dt.now()

    relative_dates = {
        "today": now.replace(hour=0, minute=0, second=0, microsecond=0),
        "heute": now.replace(hour=0, minute=0, second=0, microsecond=0),
        "yesterday": (now - datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0),
        "gestern": (now - datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0),
    }

    if date_str_lower in relative_dates:
        return relative_dates[date_str_lower]

    # Try various date formats
    formats = [
        "%Y-%m-%d",
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%m/%d/%Y",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
    ]

    for fmt in formats:
        try:
            return dt.strptime(date_str, fmt)
        except ValueError:
            continue

    raise ValueError(f"Invalid date format: {date_str}")


def is_subdirectory(child: Path, parent: Path) -> bool:
    """Checks if one path is a subdirectory of another."""
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def filter_overlapping_paths(paths: list[Path]) -> list[Path]:
    """Removes paths that are subdirectories of others in the list."""
    sorted_paths = sorted(paths, key=lambda p: len(str(p)))
    unique_paths = []
    for path in sorted_paths:
        if not any(is_subdirectory(path, existing) for existing in unique_paths):
            unique_paths.append(path)
    return unique_paths


def get_caf_path(dest_path: Path, hash_algo: str) -> Path:
    """Generates a consistent CAF file path based on hash algorithm."""
    suffix = f"_{hash_algo}" if hash_algo != "md5" else ""
    return dest_path.parent / f"{dest_path.name}_index{suffix}.caf"


def get_default_script_name() -> str:
    """Generates a default script name with a timestamp."""
    from datetime import datetime as dt

    platform_info = get_platform_info()
    return f"delete_duplicates_{dt.now().strftime('%Y%m%d_%H%M%S')}{platform_info['script_ext']}"


def escape_script_path(path: Path) -> str:
    """Escapes a file path for use in a shell/batch script."""
    return get_platform_info()["path_quote"](path)
