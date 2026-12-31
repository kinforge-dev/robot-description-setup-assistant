"""This module's home before #467: rdsa.operations.build, under its old name.

The name is the same module object, so attributes and patches agree under both names."""
import sys

from rdsa.operations import build

sys.modules[__name__] = build
