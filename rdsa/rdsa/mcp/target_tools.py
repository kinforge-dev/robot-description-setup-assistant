"""This module's home before #467: rdsa.operations.compatibility, under its old name.

The name is the same module object, so attributes and patches agree under both names."""
import sys

from rdsa.operations import compatibility

sys.modules[__name__] = compatibility
