"""Verify `agent_session_renderer` package exports and CLI script shims."""

from __future__ import annotations

import importlib
import json
import pathlib
import re

import pytest

import agent_session_renderer
from llm_anthology import __version__ as anth_version
from llm_anthology import cli as anth_cli
from llm_anthology import sidecar as anth_sidecar

REPO = pathlib.Path(__file__).resolve().parents[1]
SOURCE_MARKER = REPO / ".github" / "workflows" / "release.yml"


def test_agent_session_renderer_reexports_engine_surface():
    asr_cli = importlib.import_module("agent_session_renderer.cli")
    asr_sidecar = importlib.import_module("agent_session_renderer.sidecar")
    assert agent_session_renderer.__version__ == anth_version
    assert agent_session_renderer.main is anth_cli.main
    assert asr_cli.main is anth_cli.main
    assert asr_sidecar.main is anth_sidecar.main
    assert asr_sidecar.Sidecar is anth_sidecar.Sidecar
    for attr in agent_session_renderer.__all__:
        assert hasattr(agent_session_renderer, attr), attr


def test_pyproject_declares_all_six_cli_entrypoints():
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "agent-session-renderer"' in text
    for script in (
        "agent-session-renderer",
        "asr",
        "llm-anthology",
        "anth",
        "ai-sessions-render",
        "aisr",
    ):
        pattern = r"(?m)^" + re.escape(script) + r'\s*=\s*"llm_anthology\.cli:main"\s*$'
        assert re.search(pattern, text) is not None, script


@pytest.mark.skipif(not SOURCE_MARKER.is_file(), reason="not a full source checkout")
def test_js_package_declares_matching_name_and_six_cli_bins():
    pkg = json.loads((REPO / "js" / "package.json").read_text(encoding="utf-8"))
    assert pkg["name"] == "agent-session-renderer"
    assert set(pkg["bin"].keys()) == {
        "agent-session-renderer",
        "asr",
        "llm-anthology",
        "anth",
        "ai-sessions-render",
        "aisr",
    }
