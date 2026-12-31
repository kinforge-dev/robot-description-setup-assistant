"""Every link to this repository names one owner (#388).

The owner is the one in frontend/src/site.ts; tools/set-repo-owner.sh changes all of them.
The first owner, sshaizkhan, stays where it is meant to: the image of release 1.0.0, the
CHANGELOG and the schema $ids, which are identifiers rather than links.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIRST_OWNER = "sshaizkhan"
NAME = "robot-description-setup-assistant"
# github.com/<owner>/<name>, <owner>.github.io/<name> (also as a regex), "/<owner>/<name>".
LINK = re.compile(
    r"(?:github\.com/|ghcr\.io/|[\"'`(/])([A-Za-z0-9-]+)/" + NAME
    + r"|([A-Za-z0-9-]+)(?:\.|\\\.)github(?:\.|\\\.)io(?:/|\\/)" + NAME
)


def owner() -> str:
    site = (ROOT / "frontend/src/site.ts").read_text()
    return re.search(r"https://github\.com/([^/]+)/" + NAME, site).group(1)


def test_every_link_names_the_owner():
    files = subprocess.run(
        ["git", "grep", "-l", NAME], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    stale = []
    for name in files:
        path = ROOT / name
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            for match in LINK.finditer(line):
                found = match.group(1) or match.group(2)
                if found not in (owner(), FIRST_OWNER, "src", "ws"):
                    stale.append(f"{name}:{number}: {found}")
    assert not stale, "links name another owner; run tools/set-repo-owner.sh:\n" + "\n".join(stale)


def test_the_owner_is_tinfoilmoon():
    assert owner() == "tinfoilmoon"
