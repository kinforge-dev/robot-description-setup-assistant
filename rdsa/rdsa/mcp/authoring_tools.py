"""The draft operations' home before #467: rdsa.operations.authoring, under its old name.

The name is the same module object, so attributes and patches agree under both names."""
import sys

from rdsa.operations import authoring

sys.modules[__name__] = authoring
