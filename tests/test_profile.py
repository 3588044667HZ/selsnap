import pytest

from selsnap.config import Settings
from selsnap.errors import ToolError
from selsnap.sessions import claim_profile_owner, profile_owner_path


def test_claim_profile_owner_creates_file(tmp_path):
    settings = Settings(profile_root=str(tmp_path))
    claim_profile_owner(settings, "login", "agent-a")
    path = profile_owner_path(settings, "login")
    assert path.read_text(encoding="utf-8") == "agent-a"


def test_claim_profile_owner_same_agent_ok(tmp_path):
    settings = Settings(profile_root=str(tmp_path))
    claim_profile_owner(settings, "login", "agent-a")
    claim_profile_owner(settings, "login", "agent-a")


def test_claim_profile_owner_other_agent_forbidden(tmp_path):
    settings = Settings(profile_root=str(tmp_path))
    claim_profile_owner(settings, "login", "agent-a")
    with pytest.raises(ToolError) as info:
        claim_profile_owner(settings, "login", "agent-b")
    assert info.value.code == "forbidden"
    assert info.value.details["owner"] == "agent-a"


def test_claim_profile_owner_empty_file_claimed(tmp_path):
    settings = Settings(profile_root=str(tmp_path))
    path = profile_owner_path(settings, "login")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    claim_profile_owner(settings, "login", "agent-b")
    assert path.read_text(encoding="utf-8") == "agent-b"
