"""Serve files of ROS packages and of the mesh bundle, and nothing outside of them."""
from __future__ import annotations

import os
from pathlib import Path


def inside(folder: Path, relative: str) -> Path | None:
    """The file at this path, or None if there is none or it is outside of the folder.

    Symlinks are followed: colcon build --symlink-install links the files of a package to
    their source. So ".." must go before the file system sees the path.
    """
    path = Path(os.path.normpath(folder / relative))
    return path if folder in path.parents and path.is_file() else None


def in_package(package: str, relative: str) -> Path | None:
    from ament_index_python.packages import get_package_share_directory

    try:
        share = Path(get_package_share_directory(package))
    except (LookupError, ValueError):  # not installed, not a package name
        return None
    return inside(share, relative)
