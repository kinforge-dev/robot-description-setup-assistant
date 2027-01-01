"""This module's home before #467: rdsa.operations.datasheets, under its old name.

The name is the same module object, so attributes and patches agree under both names."""
import sys

from rdsa.operations import datasheets

sys.modules[__name__] = datasheets
