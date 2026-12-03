"""install.sh's cosign check names the ONE workflow that may have signed the
image, anchored at both ends.

It was ``'https://github.com/Pizzaman213/derate/'``, unanchored: any workflow
in the repository on any branch -- or a ``derate-anything`` repository whose
URL contains that string -- satisfied it. The identity in a keyless GitHub
certificate is ``<repo>/.github/workflows/<file>@<ref>``; publish-image.yml
runs on main, dev (install-dev.sh's ``node-dev`` package) and ``v*`` tags.
"""

from __future__ import annotations

import re
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "install.sh"
WORKFLOW = "https://github.com/Pizzaman213/derate/.github/workflows/publish-image.yml@"


def _regexp() -> str:
    found = re.search(r"--certificate-identity-regexp '([^']+)'", INSTALL.read_text())
    assert found, "install.sh no longer verifies a certificate identity"
    return found.group(1)


def test_the_identity_is_the_publish_workflow_on_a_published_ref():
    pattern = re.compile(_regexp())
    for ref in ("refs/heads/main", "refs/heads/dev", "refs/tags/v1.4.0"):
        assert pattern.search(WORKFLOW + ref), ref


def test_nothing_else_in_or_near_the_repository_passes():
    pattern = re.compile(_regexp())
    for identity in (
        WORKFLOW + "refs/heads/some-branch",
        WORKFLOW.replace("publish-image.yml", "edge-security.yml") + "refs/heads/main",
        WORKFLOW.replace("/derate/", "/derate-fork/") + "refs/heads/main",
        "https://evil.example/https://github.com/Pizzaman213/derate/.github/workflows/"
        "publish-image.yml@refs/heads/main",
        WORKFLOW + "refs/heads/main/../../evil",
    ):
        assert not pattern.search(identity), identity
