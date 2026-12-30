"""Where RDSA may read and write, and what it may run (#239).

Reading is the default and executes nothing. Writing goes to a private staging folder under the
output root and is published once, atomically, without replacing anything. Running a program
needs an operation that this code declares, with typed arguments, and a policy that allows it.
Nothing here turns text from a package, the catalog or a log into a command.
"""
from __future__ import annotations

from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.handles import HandleRegistry
from rdsa.workspace.limits import Limits
from rdsa.workspace.roots import Workspace
from rdsa.workspace.staging import Published, inventory, publish_directory, publish_file

__all__ = ["HandleRegistry", "Limits", "Published", "Workspace", "WorkspaceError",
           "inventory", "publish_directory", "publish_file"]
