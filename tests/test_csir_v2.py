"""100%-branch-coverage suite for `llm_anthology.csir_v2` (`csir/1.0` & polyglot HTML)."""

from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path

import pytest

from llm_anthology import csir_v2, verify
from llm_anthology.ir import Block, Conversation, Turn


def _sample_conversation() -> Conversation:
    return Conversation(
        id="conv-csir-01",
        title="Multi-Harness CSIR Convergence",
        provider="codex",
        created_at="2026-12-08T10:00:00Z",
        updated_at="2026-12-08T10:05:00Z",
        turns=[
            Turn(
                role="human",
                uuid="u-1",
                timestamp="2026-12-08T10:00:00Z",
                branch={"index": 0, "total": 2},
                blocks=[
                    Block(type="text", text="Verify RFC 6962 Merkle proofs.", citations=["ref1"]),
                    Block(type="attachment", text="spec.md", data={"name": "spec.md"}),
                ],
            ),
            Turn(
                role="assistant",
                uuid="",
                timestamp="2026-12-08T10:01:00Z",
                blocks=[
                    Block(type="thinking", text="Checking 0x00 leaf and 0x01 node prefixes."),
                    Block(type="tool_use", text="pytest", data={"tool": "pytest"}),
                    Block(type="tool_result", text="all green", data={"rc": 0}),
                    Block(type="text", text="All 5 invariants verified across harnesses."),
                ],
            ),
        ],
        meta={
            "models": ["gpt-5.4"],
            "files_touched": ["llm_anthology/csir_v2.py"],
            "tokens": {"input": 120, "output": 80},
        },
    )


def test_empty_and_single_event_merkle_and_integrity() -> None:
    empty_conv = Conversation(id="empty-1", title="Empty", provider="claude", turns=[])
    recs_empty = csir_v2.conversation_to_csir(empty_conv)
    assert csir_v2.verify_csir_integrity(recs_empty) is True

    one_conv = Conversation(
        id="one-1",
        title="Single",
        provider="claude",
        turns=[Turn(role="human", blocks=[Block(type="text", text="Hello")])],
    )
    recs_one = csir_v2.conversation_to_csir(one_conv)
    assert csir_v2.verify_csir_integrity(recs_one) is True


def test_bidirectional_csir_roundtrip_and_all_event_kinds() -> None:
    conv = _sample_conversation()
    records = csir_v2.conversation_to_csir(conv)
    assert csir_v2.verify_csir_integrity(records) is True

    # Append interactive_qa, swarm_board_post, and user-role vendor_passthrough events
    footer = records.pop()
    prev = records[-1]["event_hash"]
    extra_specs = [
        ("interactive_qa", "assistant", "Proceed with Option 1?"),
        ("swarm_board_post", "swarm", "@verifier [done] all checks green"),
        ("state_change", "user", "manual user checkpoint"),
    ]
    for offset, (kind, role, content) in enumerate(extra_specs, start=1):
        ev = {
            "record_type": "event",
            "seq": len(records),
            "kind": kind,
            "timestamp": f"2026-12-08T10:0{offset + 1}:00Z",
            "agent_id": conv.id,
            "agent_name": "estate-scout",
            "agent_depth": 1,
            "step_index": 99,
            "model": "gemini-4",
            "role": role,
            "content": content,
            "data": {},
            "prev_hash": prev,
        }
        ev["event_hash"] = csir_v2.compute_event_hash(prev, ev)
        prev = ev["event_hash"]
        records.append(ev)

    events_only = [r for r in records if r["record_type"] == "event"]
    footer["event_count"] = len(events_only)
    footer["chain_head_hash"] = prev
    footer["merkle_root"] = csir_v2.compute_merkle_root(events_only)
    records.append(footer)
    assert csir_v2.verify_csir_integrity(records) is True

    rebuilt = csir_v2.csir_to_conversation(records)
    assert rebuilt.id == conv.id
    assert rebuilt.provider == "codex"
    assert rebuilt.turns[0].branch == {"index": 0, "total": 2}
    assert rebuilt.turns[0].blocks[0].citations == ["ref1"]
    assert any(b.type == "tool_use" for t in rebuilt.turns for b in t.blocks)
    assert any(b.type == "tool_result" for t in rebuilt.turns for b in t.blocks)


def test_verify_csir_integrity_rejects_tampering() -> None:
    records = csir_v2.conversation_to_csir(_sample_conversation())
    assert (
        csir_v2.verify_csir_integrity([r for r in records if r["record_type"] != "session_footer"])
        is False
    )

    bad_seq = [dict(r) for r in records]
    bad_seq[1] = {**bad_seq[1], "seq": 99}
    assert csir_v2.verify_csir_integrity(bad_seq) is False

    bad_hash = [dict(r) for r in records]
    bad_hash[1] = {**bad_hash[1], "content": "tampered text"}
    assert csir_v2.verify_csir_integrity(bad_hash) is False

    bad_merkle = [dict(r) for r in records]
    bad_merkle[-1] = {**bad_merkle[-1], "merkle_root": "f" * 64}
    assert csir_v2.verify_csir_integrity(bad_merkle) is False


def test_polyglot_html_csp_fidelity_and_lossless_rehydration() -> None:
    conv = _sample_conversation()
    html_from_conv = csir_v2.render_csir_polyglot_html(conv)

    # Verify strict hash-locked CSP matches inline #viewer-app script SHA-256
    expected_b64 = base64.b64encode(
        hashlib.sha256(csir_v2._TIME_MACHINE_JS.encode("utf-8")).digest()
    ).decode("ascii")
    assert f"script-src 'sha256-{expected_b64}';" in html_from_conv
    assert "default-src 'none';" in html_from_conv

    # Verify llm_anthology text-exact prose fidelity gate passes 100%
    fid = verify.verify(conv, html_from_conv)
    assert fid["ok"] is True, fid

    # Verify lossless CSIR extraction round-trip and re-render from CSIR record list
    extracted = csir_v2.extract_csir_from_polyglot_html(html_from_conv)
    assert csir_v2.verify_csir_integrity(extracted) is True

    # Add a swarm_board_post event and render directly from record list
    records = list(extracted)
    ftr = records.pop()
    prev = records[-1]["event_hash"]
    board_ev = {
        "record_type": "event",
        "seq": len(records),
        "kind": "swarm_board_post",
        "timestamp": "2026-12-08T10:09:00Z",
        "agent_id": "a1",
        "agent_name": "scout",
        "agent_depth": 1,
        "step_index": 5,
        "model": None,
        "role": "swarm",
        "content": "@coordinator [done] board message",
        "data": {},
        "prev_hash": prev,
    }
    board_ev["event_hash"] = csir_v2.compute_event_hash(prev, board_ev)
    records.append(board_ev)
    evs = [r for r in records if r["record_type"] == "event"]
    ftr["event_count"] = len(evs)
    ftr["chain_head_hash"] = board_ev["event_hash"]
    ftr["merkle_root"] = csir_v2.compute_merkle_root(evs)
    records.append(ftr)

    html_from_recs = csir_v2.render_csir_polyglot_html(records)
    assert csir_v2.extract_csir_from_polyglot_html(html_from_recs) == records

    with pytest.raises(ValueError, match="canonical-session-ir"):
        csir_v2.extract_csir_from_polyglot_html("<html><body>no ir</body></html>")


def test_load_conversation_via_session_ops_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(FileNotFoundError, match="session_ops package not found"):
        csir_v2.load_conversation_via_session_ops("s-1", scripts_root=tmp_path / "missing")

    # Build a hermetic stub `session_ops` package under simulated ~/.agents/skills/session-export
    scripts_root = tmp_path / ".agents" / "skills" / "session-export" / "scripts"
    pkg_dir = scripts_root / "session_ops"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text(
        "def resolve_session(identifier, harness='auto'):\n"
        "    return {'id': identifier, 'harness': harness}\n"
        "def stream_csir(target):\n"
        "    return [\n"
        "        {'record_type': 'session_header', 'ir_version': 'csir/1.0',\n"
        "         'session_id': target['id'], 'source_harness': target['harness'],\n"
        "         'title': 'Bridged Session'},\n"
        "        {'record_type': 'event', 'seq': 1, 'kind': 'user_prompt', 'role': 'user',\n"
        "         'timestamp': '2026-12-08T12:00:00Z', 'content': 'Bridged hello', 'data': {}},\n"
        "        {'record_type': 'session_footer', 'session_id': target['id'], 'event_count': 1}\n"
        "    ]\n",
        encoding="utf-8",
    )

    sys.modules.pop("session_ops", None)
    # Branch 1: scripts_root=None default resolution via Path.home(), NOT yet in sys.path
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    conv1 = csir_v2.load_conversation_via_session_ops("s-bridge-1", harness="antigravity-cli")
    assert conv1.id == "s-bridge-1"
    assert conv1.provider == "antigravity-cli"
    assert conv1.turns[0].blocks[0].text == "Bridged hello"
    assert str(scripts_root) not in sys.path

    # Branch 2: scripts_root explicitly passed and ALREADY in sys.path
    sys.path.insert(0, str(scripts_root))
    try:
        conv2 = csir_v2.load_conversation_via_session_ops(
            "s-bridge-2", harness="codex", scripts_root=scripts_root
        )
        assert conv2.id == "s-bridge-2"
    finally:
        sys.path.remove(str(scripts_root))
        sys.modules.pop("session_ops", None)
