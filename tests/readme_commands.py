"""Print the build commands of a downloaded package's README, if they are the ones RDSA writes.

test_clean_workspace.sh runs the first ```bash block of a README, as a user would. That is
safe only for a README that RDSA generated (#239): this script refuses any line that is not one
of the commands the package writer emits, so that a changed or foreign README cannot run
anything else. The package name must be a plain ROS package name.

    python3 tests/readme_commands.py src/<package>/README.md <package>
"""
from __future__ import annotations

import re
import sys

PACKAGE = r"[a-z][a-z0-9_]*"
UNPACK = ('GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=filter.daegz.smudge GIT_CONFIG_VALUE_0="gzip -d" '
          'GIT_CONFIG_KEY_1=filter.daegz.clean GIT_CONFIG_VALUE_1="gzip -n -9" ')


def allowed(package: str) -> list[re.Pattern[str]]:
    name = re.escape(package)
    return [re.compile(pattern) for pattern in (
        rf"(?:{re.escape(UNPACK)})?vcs import src < src/{name}/dependencies\.repos",
        r"rosdep update",
        rf"rosdep install -r -y --ignore-src --from-paths \$\(colcon list --packages-up-to "
        rf"{name} --paths-only\)",
        rf"colcon build --packages-up-to {name} --parallel-workers 1",
        r"source install/setup\.bash",
    )]


def first_block(readme: str) -> list[str]:
    """The commands of the first ```bash block, with continued lines joined."""
    match = re.search(r"^```bash\n(.*?)^```$", readme, re.M | re.S)
    if not match:
        raise ValueError("the README has no ```bash block")
    joined = re.sub(r"\\\n", " ", match.group(1))
    return [re.sub(r"\s+", " ", line).strip() for line in joined.splitlines() if line.strip()]


def commands(readme: str, package: str) -> list[str]:
    if not re.fullmatch(PACKAGE, package):
        raise ValueError(f"not a package name: {package!r}")
    patterns = allowed(package)
    lines = first_block(readme)
    for line in lines:
        if not any(pattern.fullmatch(line) for pattern in patterns):
            raise ValueError(f"not a command that RDSA writes, so it is not run: {line}")
    return lines


def main() -> int:
    path, package = sys.argv[1:3]
    try:
        with open(path, encoding="utf-8") as file:
            print("\n".join(commands(file.read(), package)))
    except ValueError as error:
        print(f"{path}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
