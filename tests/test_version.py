import re

import selsnap
from selsnap import server


def test_version_is_semver_and_matches_server():
    assert re.match(r"^\d+\.\d+\.\d+$", selsnap.__version__)
    assert server.mcp.version == selsnap.__version__
