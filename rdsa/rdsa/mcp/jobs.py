"""The job operations' home before #467: rdsa.operations.jobs, under its old name.

The name is the same module object, so attributes and patches agree under both names."""
import sys

from rdsa.operations import jobs

sys.modules[__name__] = jobs
