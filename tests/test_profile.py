"""profiles/*.env 的加载与覆盖行为。"""

import os

import pytest

from config import load_profile


def test_load_profile_overrides_env(monkeypatch):
    monkeypatch.setenv("CONTEXT_BUDGET", "999")
    load_profile("local-vision")
    assert os.environ["CONTEXT_BUDGET"] == "80000"
    assert os.environ["LLM_MODEL"] == "local-vision"


def test_load_profile_missing_lists_available():
    with pytest.raises(SystemExit) as e:
        load_profile("no-such-profile")
    assert "no-such-profile.env" in str(e.value)
    assert "gemma4" in str(e.value)
