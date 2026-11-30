"""The versioned architecture page must match its generators: a stale page (templates or scenes changed) fails here."""

from __future__ import annotations

import subprocess
import sys

from conftest import REPO

BUILD = REPO / "scripts" / "diagrams" / "architecture" / "build.py"


def test_the_architecture_page_is_up_to_date_with_its_generators() -> None:
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script of this repository
        [sys.executable, str(BUILD), "--check"], cwd=REPO, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, (
        "docs/architecture-scenarios.html is stale: run `python scripts/diagrams/architecture/build.py` "
        f"and commit the page.\n{result.stdout}{result.stderr}"
    )
