"""100%-branch-coverage suite for `llm_anthology.live_agents`."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import struct

import pytest
import zstandard

from llm_anthology import live_agents


def _write_zstd(path: Path, lines: list[dict[str, object]]) -> None:
    raw = ("\n".join(json.dumps(r) for r in lines) + "\n").encode("utf-8")
    cctx = zstandard.ZstdCompressor()
    path.write_bytes(cctx.compress(raw))


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while val >= 0x80:
        out.append((val & 0x7F) | 0x80)
        val >>= 7
    out.append(val)
    return bytes(out)


def _craft_protobuf_blob() -> bytes:
    parts = bytearray()
    parts.append((1 << 3) | 0)
    parts.extend(_encode_varint(300))
    parts.append((2 << 3) | 1)
    parts.extend(struct.pack("<Q", 42))
    parts.append((3 << 3) | 5)
    parts.extend(struct.pack("<I", 7))
    msg = b"Antigravity CortexStep hello"
    parts.append((4 << 3) | 2)
    parts.extend(_encode_varint(len(msg)))
    parts.extend(msg)
    parts.append((5 << 3) | 2)
    parts.extend(_encode_varint(2))
    parts.extend(b"hi")
    parts.append((6 << 3) | 2)
    parts.extend(_encode_varint(2))
    parts.extend(b"\xff\xfe")
    parts.append((7 << 3) | 3)
    return bytes(parts)


def test_timestamps_status_truth_table_and_protobuf_wire() -> None:
    assert len(live_agents.SUPPORTED_HARNESSES) >= 16
    assert live_agents.parse_timestamp_ms(None) is None
    assert live_agents.parse_timestamp_ms(True) is None
    assert live_agents.parse_timestamp_ms(-5) is None
    assert live_agents.parse_timestamp_ms(1_700_000_000) == 1_700_000_000_000
    assert live_agents.parse_timestamp_ms(1_700_000_000_123) == 1_700_000_000_123
    assert live_agents.parse_timestamp_ms("   ") is None
    assert live_agents.parse_timestamp_ms("1700000000") == 1_700_000_000_000
    assert live_agents.parse_timestamp_ms("2026-12-08T10:00:00Z") is not None
    assert live_agents.parse_timestamp_ms("2026-12-08T10:00:00") is not None
    assert live_agents.parse_timestamp_ms("not-a-date") is None
    assert live_agents.parse_timestamp_ms(["bad"]) is None
    assert live_agents.ms_to_iso(None) == ""
    assert live_agents.ms_to_iso(0) == "1970-01-01T00:00:00Z"

    assert live_agents.compute_agent_status(explicit_terminal="completed")[0] == "completed"
    assert live_agents.compute_agent_status(explicit_terminal="failed")[0] == "failed"
    assert live_agents.compute_agent_status(detector_failed=True)[0] == "unknown"
    assert (
        live_agents.compute_agent_status(
            pid_alive_correlated=True, last_activity_ms=99_000, now_ms=100_000
        )[0]
        == "running"
    )
    st_act, basis_act = live_agents.compute_agent_status(
        last_activity_ms=99_000, now_ms=100_000, has_persistent_lock=True
    )
    assert st_act == "active" and "lock_ignored" in basis_act
    st_idle, basis_idle = live_agents.compute_agent_status(
        last_activity_ms=1_000, now_ms=500_000, has_persistent_lock=True
    )
    assert st_idle == "idle" and "lock_ignored" in basis_idle
    st_lock, basis_lock = live_agents.compute_agent_status(has_persistent_lock=True, now_ms=100_000)
    assert st_lock == "unknown" and basis_lock == "lock_only_insufficient"
    assert live_agents.compute_agent_status(now_ms=100_000)[0] == "unknown"
    assert live_agents.compute_agent_status()[0] == "unknown"

    strs = live_agents.extract_protobuf_utf8_strings(_craft_protobuf_blob())
    assert strs == ["Antigravity CortexStep hello"]
    trunc_pb = bytes([(1 << 3) | 2, 50]) + b"short"
    assert live_agents.extract_protobuf_utf8_strings(trunc_pb) == []


def test_fold_leg_events_and_jsonl_limits(tmp_path: Path) -> None:
    assert live_agents.fold_leg_events([]) == ([], 0)
    e1 = live_agents.ReplayEvent(1, "text", "human", "human", "hi", event_id="ev-1")
    e2_short = live_agents.ReplayEvent(2, "text", "assistant", "assistant", "part", event_id="ev-2")
    e2_rich = live_agents.ReplayEvent(
        1, "text", "assistant", "assistant", "partial expanded answer", event_id="ev-2"
    )
    e3 = live_agents.ReplayEvent(2, "tool_use", "assistant", "tool_use", "pytest")
    folded, divs = live_agents.fold_leg_events([[e1, e2_short], [e1, e2_rich, e3, e3]])
    assert len(folded) == 3
    assert divs == 1
    assert folded[1].payload == "partial expanded answer"
    assert [e.seq for e in folded] == [1, 2, 3]

    big_plain = tmp_path / "big.jsonl"
    big_plain.write_text('{"a": 1}\n\n{bad json\n[1,2,3]\n', encoding="utf-8")
    assert live_agents.read_jsonl_records(big_plain) == [{"a": 1}]
    with pytest.raises(ValueError, match="Plain JSONL exceeds"):
        live_agents.read_jsonl_records(big_plain, max_decompressed_bytes=4)

    zstd_path = tmp_path / "traj.jsonl.zstd"
    _write_zstd(
        zstd_path, [{"role": "user", "reasoning_content": "think", "content": "dsh prompt"}]
    )
    assert len(live_agents.read_jsonl_records(zstd_path)) == 1
    with pytest.raises(ValueError, match="Decompressed zstd"):
        live_agents.read_jsonl_records(zstd_path, max_decompressed_bytes=4)


def test_codex_backup_mirrors_multi_leg_grok_claude_dsh_sqlite_aider_and_wsl(
    tmp_path: Path,
) -> None:
    now_ms = 2_000_000_000_000

    codex_root = tmp_path / "codex_home"
    (codex_root / "sessions").mkdir(parents=True)
    (codex_root / "sessions_backup").mkdir(parents=True)
    (codex_root / "archived_sessions").mkdir(parents=True)

    leg1 = codex_root / "sessions" / "rollout-leg1.jsonl"
    leg1.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "session_meta",
                        "payload": {
                            "id": "cx-shared",
                            "title": "Codex Multi-Leg",
                            "model": "gpt-5",
                        },
                    }
                ),
                json.dumps(
                    {
                        "id": "m1",
                        "role": "user",
                        "content": "Run tests",
                        "timestamp": "2026-12-08T10:00:00Z",
                    }
                ),
                json.dumps(
                    {
                        "type": "function_call",
                        "name": "bash",
                        "call_id": "c1",
                        "arguments": {"cmd": "pytest"},
                    }
                ),
                json.dumps({"type": "function_call_output", "call_id": "c1", "output": "ok"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _write_zstd(
        codex_root / "sessions" / "rollout-leg1.jsonl.zst",
        [{"type": "session_meta", "payload": {"id": "cx-shared"}}],
    )
    _write_zstd(
        codex_root / "sessions_backup" / "rollout-leg2.jsonl.zst",
        [
            {
                "type": "session_meta",
                "payload": {"id": "cx-shared", "parent_session_id": "cx-root"},
            },
            {
                "id": "m1",
                "role": "user",
                "content": "Run tests",
                "timestamp": "2026-12-08T10:00:00Z",
            },
            {
                "id": "m2",
                "role": "assistant",
                "content": "All green on resume!",
                "timestamp": "2026-12-08T10:02:00Z",
            },
            {"type": "session_end", "status": "completed"},
        ],
    )

    grok_root = tmp_path / "grok_home"
    (grok_root / "logs").mkdir(parents=True)
    (grok_root / "logs" / "unified.jsonl").write_text(
        "\n".join(
            [
                "not-json",
                json.dumps({"no_ctx": True}),
                json.dumps(
                    {"timestamp": now_ms - 5_000, "ctx": {"session_id": "gk-parent", "pid": 4242}}
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    p_dir = grok_root / "proj" / "gk-parent"
    p_dir.mkdir(parents=True)
    (p_dir / ".lock").write_text("4242", encoding="utf-8")
    (p_dir / "summary.json").write_text(json.dumps({"title": "Grok Parent"}), encoding="utf-8")
    (p_dir / "updates.jsonl").write_text(
        json.dumps({"role": "assistant", "content": "Dispatched science & orphan"}) + "\n",
        encoding="utf-8",
    )
    sub_sci = p_dir / "subagents" / "gk-science"
    sub_sci.mkdir(parents=True)
    (sub_sci / "meta.json").write_text(
        json.dumps(
            {
                "name": "Science lens brainstorm",
                "status": "completed",
                "duration_ms": 1200,
                "tool_count": 2,
            }
        ),
        encoding="utf-8",
    )
    (sub_sci / "output.json").write_text(
        json.dumps({"result": "Parent summary output"}), encoding="utf-8"
    )
    c_dir = grok_root / "proj" / "gk-science"
    c_dir.mkdir(parents=True)
    (c_dir / "updates.jsonl").write_text(
        json.dumps({"role": "assistant", "content": "Full child science output"}) + "\n",
        encoding="utf-8",
    )
    sub_orph = p_dir / "subagents" / "gk-orphan"
    sub_orph.mkdir(parents=True)
    (sub_orph / "meta.json").write_text(
        json.dumps(
            {"name": "Novelty orphan", "status": "completed", "duration_ms": 500, "tool_count": 1}
        ),
        encoding="utf-8",
    )
    (sub_orph / "output.json").write_text(
        json.dumps({"output": "Recovered orphan output"}), encoding="utf-8"
    )

    claude_root = tmp_path / "claude_projects"
    sub_cc = claude_root / "cc-parent" / "subagents"
    sub_cc.mkdir(parents=True)
    (sub_cc / "agent-1.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "uuid": "u1",
                        "message": {
                            "role": "user",
                            "model": "claude-sonnet-4-5",
                            "content": ["plain item", {"type": "text", "text": "Inspect repo"}],
                        },
                    }
                ),
                json.dumps(
                    {
                        "uuid": "u2",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "thinking", "thinking": "Checking files"},
                                {
                                    "type": "tool_use",
                                    "id": "tu-1",
                                    "name": "Bash",
                                    "input": {"command": "ls"},
                                },
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "tu-1",
                                    "content": "README.md",
                                },
                                {
                                    "type": "tool_use",
                                    "id": "tu-2",
                                    "name": "Edit",
                                    "input": {"file_path": "a.py"},
                                },
                                {"type": "text", "text": "Claude subagent finished"},
                            ],
                        },
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    dsh_root = tmp_path / "dsh_sessions"
    dsh_root.mkdir()
    _write_zstd(
        dsh_root / "dsh-run-1.jsonl.zstd",
        [
            {"role": "user", "content": "Optimize DSH"},
            {"role": "assistant", "reasoning_content": "step 1", "content": "DSH trajectory done"},
        ],
    )

    agy_root = tmp_path / "agy_brain"
    agy_root.mkdir()
    (agy_root / "step-01.pb").write_bytes(_craft_protobuf_blob())

    aider_file = tmp_path / ".aider.chat.history.md"
    aider_file.write_text(
        "#### Fix bug in parser\n> extra quote context\n\nFixed the off-by-one bug.\n",
        encoding="utf-8",
    )

    cursor_db = tmp_path / "state.vscdb"
    conn = sqlite3.connect(str(cursor_db))
    conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        (
            "composerData:cur-1",
            json.dumps(
                {
                    "name": "Cursor Composer Run",
                    "conversation": [
                        "skip-non-dict",
                        {"type": 1, "text": ""},
                        {"type": 1, "text": "Hello Cursor"},
                        {"type": 2, "text": "Hello back from Cursor"},
                    ],
                }
            ),
        ),
    )
    conn.commit()
    conn.close()

    oc_v2_db = tmp_path / "cyberstrike.db"
    conn2 = sqlite3.connect(str(oc_v2_db))
    conn2.execute("CREATE TABLE session (id TEXT, title TEXT)")
    conn2.execute("CREATE TABLE message (id TEXT, session_id TEXT, data TEXT)")
    conn2.execute("CREATE TABLE part (id TEXT, message_id TEXT, data TEXT)")
    conn2.execute("INSERT INTO session VALUES ('cs-1', 'CyberStrike Audit')")
    conn2.execute(
        "INSERT INTO message VALUES ('m1', 'cs-1', ?)",
        (json.dumps({"role": "user", "content": "fallback user"}),),
    )
    conn2.execute(
        "INSERT INTO message VALUES ('m2', 'cs-1', ?)", (json.dumps({"role": "assistant"}),)
    )
    conn2.execute(
        "INSERT INTO part VALUES ('p1', 'm2', ?)",
        (json.dumps({"type": "reasoning", "text": "thinking..."}),),
    )
    conn2.execute(
        "INSERT INTO part VALUES ('p2', 'm2', ?)", (json.dumps({"type": "tool", "tool": "nmap"}),)
    )
    conn2.execute(
        "INSERT INTO part VALUES ('p3', 'm2', ?)",
        (json.dumps({"type": "text", "text": "CyberStrike complete"}),),
    )
    conn2.commit()
    conn2.close()

    oc_v1_db = tmp_path / "opencode_v1.db"
    conn3 = sqlite3.connect(str(oc_v1_db))
    conn3.execute("CREATE TABLE session_message (session_id TEXT, role TEXT, content TEXT)")
    conn3.execute("INSERT INTO session_message VALUES ('oc1', 'user', 'Legacy hi')")
    conn3.execute("INSERT INTO session_message VALUES ('oc1', 'assistant', 'Legacy reply')")
    conn3.commit()
    conn3.close()

    wsl_mount = tmp_path / "wsl_mnt"
    gem_dir = wsl_mount / "Ubuntu" / "home" / "alice" / ".gemini" / "tmp"
    gem_dir.mkdir(parents=True)
    (wsl_mount / "OtherDistroWithoutHome").mkdir(parents=True)
    (gem_dir / "gem-1.jsonl").write_text(
        json.dumps({"role": "assistant", "content": "WSL Gemini CLI answer"}) + "\n",
        encoding="utf-8",
    )

    catalog = live_agents.catalog_live_agents(
        {
            "codex": codex_root,
            "grok": grok_root,
            "claude-code": claude_root,
            "deepseek-harness": dsh_root,
            "antigravity-cli": agy_root,
            "aider": aider_file,
            "cursor": cursor_db,
            "cyberstrike": oc_v2_db,
            "opencode": oc_v1_db,
            "missing-prov": tmp_path / "does_not_exist",
        },
        wsl_mount_root=wsl_mount,
        now_ms=now_ms,
    )
    providers_found = {d.summary.provider for d in catalog}
    assert {
        "codex",
        "grok",
        "claude-code",
        "deepseek-harness",
        "antigravity-cli",
        "aider",
        "cursor",
        "cyberstrike",
        "opencode",
        "gemini-cli",
    }.issubset(providers_found)

    cc_det = live_agents.resolve_agent_selector(catalog, "claude-code:agent-1")
    assert cc_det.summary.parent_id == "cc-parent"
    tu_cnt = sum(1 for t in cc_det.conversation.turns for b in t.blocks if b.type == "tool_use")
    tr_cnt = sum(1 for t in cc_det.conversation.turns for b in t.blocks if b.type == "tool_result")
    assert tu_cnt == 2 and tr_cnt == 2

    sci_det = live_agents.resolve_agent_selector(catalog, "science")
    assert sci_det.final_output == "Full child science output"
    assert sci_det.parent_output_disagreement is True

    orph_det = live_agents.resolve_agent_selector(catalog, "novelty")
    assert orph_det.final_output == "Recovered orphan output"
    assert orph_det.final_output_source == "parent_output"

    assert live_agents.resolve_agent_selector(catalog, "dsh-run").summary.id == "dsh-run-1"
    with pytest.raises(live_agents.SelectorNotFoundError):
        live_agents.resolve_agent_selector(catalog, "   ")
    with pytest.raises(live_agents.SelectorNotFoundError):
        live_agents.resolve_agent_selector(catalog, "nonexistent-xyz")
    with pytest.raises(live_agents.AmbiguousSelectorError):
        live_agents.resolve_agent_selector(catalog, "gk-")

    assert (
        live_agents.load_standalone_conversation(str(dsh_root / "dsh-run-1.jsonl.zstd")).provider
        == "deepseek-harness"
    )
    assert live_agents.load_standalone_conversation(str(leg1)).provider == "codex"
    assert live_agents.load_standalone_conversation(str(cursor_db)).provider == "cursor"
    assert live_agents.load_standalone_conversation(str(oc_v2_db)).provider == "cyberstrike"
    assert live_agents.load_standalone_conversation(str(oc_v1_db)).provider == "opencode"
    assert live_agents.load_standalone_conversation(str(aider_file)).provider == "aider"
    assert (
        live_agents.load_standalone_conversation(str(agy_root / "step-01.pb")).provider
        == "antigravity-cli"
    )
    assert (
        live_agents.load_standalone_conversation(str(sub_cc / "agent-1.jsonl")).provider
        == "claude-code"
    )
    assert (
        live_agents.load_standalone_conversation(
            "science", harness="grok", roots={"grok": grok_root}
        ).id
        == "gk-science"
    )
    with pytest.raises(FileNotFoundError):
        live_agents.load_standalone_conversation("missing-id")

    fake_secret = "sk-" + "S" * 40
    orph_det.final_output = f"Result with {fake_secret} at {Path.home()}\\secret.txt"
    exp_dir = tmp_path / "exported_bundle"
    receipt = live_agents.export_agent_bundle(orph_det, exp_dir, fmt="all")
    assert receipt["ok"] is True
    assert receipt["redacted_findings"] >= 1
    for kind, fstr in receipt["written"].items():
        fp = Path(fstr)
        raw_b = fp.read_bytes()
        assert len(raw_b) >= 1024, kind
        tail = raw_b[-600:].decode("utf-8")
        assert f"UNIT-COMPLETE: {orph_det.summary.id}" in tail
        assert fake_secret not in raw_b.decode("utf-8")

    with pytest.raises(FileExistsError):
        live_agents.export_agent_bundle(orph_det, exp_dir, fmt="markdown", overwrite=False)
    res_con = live_agents.AgentSummary(
        provider="codex", id="id1", session_id="id1", name="CON", title="CON"
    )
    assert "run-CON" in live_agents.make_safe_export_stem(res_con)
    receipt2 = live_agents.export_agent_bundle(
        sci_det, exp_dir, fmt="all", include_sensitive=True, overwrite=True
    )
    assert receipt2["ok"] is True

    with pytest.raises(ValueError, match="Unsupported format"):
        live_agents.export_agent_bundle(sci_det, exp_dir, fmt="invalid")

    ansi_col = live_agents.render_agent_ansi_replay(sci_det, color=True)
    assert "\x1b[" in ansi_col and f"UNIT-COMPLETE: {sci_det.summary.id}" in ansi_col
    ansi_plain = live_agents.render_agent_ansi_replay(orph_det, color=False)
    assert "\x1b[" not in ansi_plain and "unavailable" in ansi_plain

    snap = live_agents.watch_agents_snapshot(catalog)
    assert len(snap) == len(catalog)
    assert live_agents.discover_wsl_provider_roots(tmp_path / "missing_wsl") == {}


def test_live_agents_remaining_edge_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Empty protobuf, multi-byte (>=128) protobuf string, and truncated varint EOF
    assert live_agents.extract_protobuf_utf8_strings(b"") == []
    long_msg = b"A" * 150
    pb_long = bytes([(1 << 3) | 2]) + _encode_varint(len(long_msg)) + long_msg
    assert live_agents.extract_protobuf_utf8_strings(pb_long) == ["A" * 150]
    assert live_agents.extract_protobuf_utf8_strings(bytes([(1 << 3) | 2, 0x80])) == []

    # Shorter divergent payload on leg 2 keeps richer leg 1 event
    ev_rich = live_agents.ReplayEvent(
        1, "text", "assistant", "assistant", "longer text", event_id="k1"
    )
    ev_short = live_agents.ReplayEvent(1, "text", "assistant", "assistant", "short", event_id="k1")
    folded, divs = live_agents.fold_leg_events([[ev_rich], [ev_short]])
    assert divs == 1 and folded[0].payload == "longer text"

    # Generic JSONL edge shapes: top-level model, empty record, non-list/non-str content, list variants
    edge_jsonl = tmp_path / "edge.jsonl"
    edge_jsonl.write_text(
        "\n".join(
            [
                json.dumps({"type": "session_meta", "payload": {}}),
                json.dumps({"type": "noop", "model": "gpt-5"}),
                json.dumps({"role": "assistant", "content": 42}),
                json.dumps(
                    {
                        "role": "assistant",
                        "content": [
                            99,
                            {"type": "text", "text": ""},
                            {"type": "other_custom"},
                        ],
                    }
                ),
                json.dumps({"role": "assistant", "content": "x" * 1500}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "ignore.txt").write_text("ignored", encoding="utf-8")

    # Codex extra non-jsonl / directory named rollout-* + empty session_meta payload
    cx_edge = tmp_path / "cx_edge"
    (cx_edge / "sessions" / "rollout-dir").mkdir(parents=True)
    (cx_edge / "sessions" / "rollout-skip.txt").write_text("x", encoding="utf-8")
    (cx_edge / "sessions" / "rollout-empty-meta.jsonl").write_text(
        json.dumps({"type": "session_meta", "payload": {}}) + "\n", encoding="utf-8"
    )
    assert len(live_agents.catalog_live_agents({"codex": cx_edge})) == 1

    # Grok missing root, invalid unified.jsonl pid row, and plain file inside subagents/
    assert live_agents._catalog_grok_root(tmp_path / "no_grok", 1000) == []
    gk_edge = tmp_path / "gk_edge"
    (gk_edge / "logs").mkdir(parents=True)
    (gk_edge / "logs" / "unified.jsonl").write_text(
        json.dumps({"timestamp": 1000, "ctx": {"session_id": "", "pid": 0}}) + "\n",
        encoding="utf-8",
    )
    gk_s = gk_edge / "s1"
    (gk_s / "subagents").mkdir(parents=True)
    (gk_s / "subagents" / "note.txt").write_text("x", encoding="utf-8")
    (gk_s / "summary.json").write_text("{}", encoding="utf-8")
    assert len(live_agents.catalog_live_agents({"grok": gk_edge}, now_ms=2000)) == 1

    # SQLite edge shapes: session+message without `part` table (incl. empty msg), empty part row,
    # empty DB without known tables, and Cursor vscdb with non-list conversation!
    db_nopart = tmp_path / "nopart.db"
    c1 = sqlite3.connect(str(db_nopart))
    c1.execute("CREATE TABLE session (id TEXT, title TEXT)")
    c1.execute("CREATE TABLE message (id TEXT, session_id TEXT, data TEXT)")
    c1.execute("INSERT INTO session VALUES ('s1', 'NoPart')")
    c1.execute("INSERT INTO message VALUES ('m1', 's1', '{}')")
    c1.commit()
    c1.close()
    assert len(live_agents.load_opencode_or_cyberstrike_sqlite(db_nopart)) == 1

    db_emptypart = tmp_path / "emptypart.db"
    c2 = sqlite3.connect(str(db_emptypart))
    c2.execute("CREATE TABLE session (id TEXT, title TEXT)")
    c2.execute("CREATE TABLE message (id TEXT, session_id TEXT, data TEXT)")
    c2.execute("CREATE TABLE part (id TEXT, message_id TEXT, data TEXT)")
    c2.execute("INSERT INTO session VALUES ('s1', 'EmptyPart')")
    c2.execute("INSERT INTO message VALUES ('m1', 's1', '{}')")
    c2.execute('INSERT INTO part VALUES (\'p1\', \'m1\', \'{"type":"other","text":""}\')')
    c2.commit()
    c2.close()
    assert len(live_agents.load_opencode_or_cyberstrike_sqlite(db_emptypart)) == 1

    db_unrelated = tmp_path / "unrelated.db"
    c3 = sqlite3.connect(str(db_unrelated))
    c3.execute("CREATE TABLE misc (k TEXT)")
    c3.commit()
    c3.close()
    assert live_agents.load_opencode_or_cyberstrike_sqlite(db_unrelated) == []

    db_cur_bad = tmp_path / "bad.vscdb"
    c4 = sqlite3.connect(str(db_cur_bad))
    c4.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
    c4.execute(
        "INSERT INTO ItemTable VALUES ('composerData:1', '{\"conversation\": \"not-list\"}')"
    )
    c4.commit()
    c4.close()
    assert live_agents.load_cursor_vscdb(db_cur_bad) == []

    # _safe_json_obj bytes / list-json / dict / int + WSL non-dir file under home/
    assert live_agents._safe_json_obj(b'{"k": 1}') == {"k": 1}
    assert live_agents._safe_json_obj("[1, 2]") == {}
    assert live_agents._safe_json_obj({"k": 2}) == {"k": 2}
    assert live_agents._safe_json_obj(123) == {}
    gen_mix = tmp_path / "gen_mix"
    gen_mix.mkdir()
    (gen_mix / "ignore.txt").write_text("skip", encoding="utf-8")
    assert live_agents.catalog_live_agents({"claude-code": gen_mix}) == []
    wsl_e = tmp_path / "wsl_e"
    (wsl_e / "Ubuntu" / "home").mkdir(parents=True)
    (wsl_e / "Ubuntu" / "home" / "stray.txt").write_text("x", encoding="utf-8")
    assert live_agents.discover_wsl_provider_roots(wsl_e) == {}

    # Empty dir passed to load_standalone_conversation falls through to FileNotFoundError
    empty_dir = tmp_path / "empty_store"
    empty_dir.mkdir()
    with pytest.raises(FileNotFoundError):
        live_agents.load_standalone_conversation(str(empty_dir))

    # Relative path starting with `subagents/...` (`idx == 0`) + large >1040B export (`pad_needed == 0`)
    rel_root = tmp_path / "sub_top"
    (rel_root / "subagents").mkdir(parents=True)
    (rel_root / "subagents" / "s.jsonl").write_text(
        edge_jsonl.read_text(encoding="utf-8"), encoding="utf-8"
    )
    det_large = live_agents.catalog_live_agents({"claude-code": edge_jsonl})[0]
    out_j = tmp_path / "out_json_only"
    assert live_agents.export_agent_bundle(det_large, out_j, fmt="json")["ok"] is True
    assert (
        live_agents.export_agent_bundle(det_large, tmp_path / "out_large_all", fmt="all")["ok"]
        is True
    )

    # Symlinked export root refusal
    monkeypatch.setattr(Path, "is_symlink", lambda self: True)
    with pytest.raises(PermissionError, match="symlinked export root"):
        live_agents.export_agent_bundle(det_large, tmp_path / "sym_out", fmt="json")
