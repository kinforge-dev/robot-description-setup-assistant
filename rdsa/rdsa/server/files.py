"""Serve files of ROS packages and of the mesh bundle, and nothing outside of them."""
from __future__ import annotations

import os
from functools import cache
from pathlib import Path


def inside(folder: Path, relative: str) -> Path | None:
    """The file at this path, or None if there is none or it is outside of the folder.

    Symlinks are followed: colcon build --symlink-install links the files of a package to
    their source. So ".." must go before the file system sees the path.
    """
    path = os.path.normpath(os.path.join(folder, relative))
    if not path.startswith(f"{folder}{os.sep}"):
        return None
    return Path(path) if os.path.isfile(path) else None


@cache
def package_folders() -> dict[str, Path]:
    """The share folder of every installed package."""
    from ament_index_python.packages import get_packages_with_prefixes

    return {name: Path(prefix, "share", name)
            for name, prefix in get_packages_with_prefixes().items()}


def in_package(package: str, relative: str) -> Path | None:
    share = package_folders().get(package)
    return inside(share, relative) if share else None
