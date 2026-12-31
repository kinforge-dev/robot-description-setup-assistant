"""Find the files of ROS packages and of the mesh bundle, and nothing outside of them."""
from __future__ import annotations

import os
import re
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


def package_folder(package: str) -> Path | None:
    """The share folder of an installed package. Not kept, so it is where xacro looks too.
    None when it is not installed, or when ament_index_python is there but AMENT_PREFIX_PATH is
    not set (#452); ImportError without ament_index_python."""
    from ament_index_python.packages import PackageNotFoundError, get_package_share_directory

    if not re.fullmatch(r"[A-Za-z][\w-]*", package):
        return None
    try:
        return Path(get_package_share_directory(package))
    except PackageNotFoundError:
        return None
    except OSError:  # ament is installed, but no workspace is sourced: no package is found
        return None


def in_package(package: str, relative: str) -> Path | None:
    share = package_folder(package)
    return inside(share, relative) if share else None
