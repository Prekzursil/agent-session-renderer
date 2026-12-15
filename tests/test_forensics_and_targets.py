"""100%-branch-coverage suite for `forensics`, `export_targets`, and `cli_wave6b`."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from llm_anthology import cli, csir_v2, export_targets, forensics
from llm_anthology.ir import Block, Conversation, Turn

KEY_PROBE = "sk-" + "S" * 40


def _rich_forensics_conversation() -> Conversation:
    turns: list[Turn] = [
        Turn(
            role="human",
            uuid="t0",
            timestamp="2026-12-08T09:00:00Z",
            blocks=[
                Block(
                    type="text", text=f"Fix bug using key {KEY_PROBE} in C:\\Users\\alice\\app.py"
                )
            ],
        ),
        Turn(
            role="assistant",
            uuid="t1",
            timestamp="2026-12-08T09:01:00Z",
            blocks=[
                Block(
                    type="thinking",
                    text="Reading skill first",
                    data={
                        "usage": {
                            "input_tokens": 2000,
                            "output_tokens": 300,
                            "cache_read_tokens": 4000,
                            "cache_write_tokens": 500,
                            "reasoning_tokens": 100,
                        }
                    },
                ),
                Block(
                    type="tool_use",
                    text="Read",
                    data={
                        "name": "Read",
                        "call_id": "c-read",
                        "input": json.dumps(
                            {"file_path": "/home/alice/.agents/skills/zero-issue-coding/SKILL.md"}
                        ),
                    },
                ),
                Block(type="tool_result", text="skill body", data={"call_id": "c-read"}),
                Block(
                    type="tool_use",
                    text="Skill",
                    data={"name": "Skill", "input": {"skill": "deep-research"}},
                ),
                Block(type="tool_result", text="loaded", data={}),
            ],
        ),
    ]
    for i in range(5):
        turns.append(
            Turn(
                role="assistant",
                uuid=f"edit-{i}",
                timestamp="2026-12-08T09:02:00Z",
                blocks=[
                    Block(
                        type="tool_use",
                        text="Edit",
                        data={
                            "name": "Edit",
                            "call_id": f"ce-{i}",
                            "input": {"file_path": "src/engine.py"},
                            "usage": {"cache_read_tokens": 200},
                        },
                    ),
                    Block(
                        type="tool_result",
                        text="Error: test failed" if i < 3 else "ok",
                        data={"call_id": f"ce-{i}", "rc": 1 if i < 3 else 0},
                    ),
                ],
            )
        )
    turns.append(
        Turn(
            role="assistant",
            uuid="t-commit",
            timestamp="2026-12-08T09:05:00Z",
            blocks=[
                Block(type="text", text="<CONTEXT_SUMMARY> compacted prior turns"),
                Block(
                    type="tool_use",
                    text="Write",
                    data={"name": "Write", "input": {"path": "src/new.py"}},
                ),
                Block(
                    type="tool_result",
                    text="[feat/sota abc1234def] Ship forensics engine\ncommit 9988776655443322",
                    data={"rc": 0},
                ),
                Block(
                    type="tool_use",
                    text="CustomTool",
                    data={
                        "name": "CustomTool",
                        "input": "not-json-string",
                        "path": "src/other.txt",
                    },
                ),
                Block(type="tool_result", text="done", data={"is_error": True}),
            ],
        )
    )
    return Conversation(
        id="fore-1",
        title="Forensics & Blame Run",
        provider="claude-code",
        created_at="2026-12-08T09:00:00Z",
        updated_at="2026-12-08T09:06:00Z",
        account="acct-1",
        turns=turns,
        meta={
            "models": ["claude-sonnet-4-5"],
            "tokens": {"input": 100},
            "files_touched": [r"C:\Users\alice\app.py"],
        },
    )


def test_forensics_pricing_doom_loops_blame_and_calendar_heatmap() -> None:
    assert forensics.match_pricing_tier("claude-opus-4-6") == "claude-opus"
    assert forensics.match_pricing_tier("gpt-5.4") == "gpt-5"
    assert forensics.match_pricing_tier("unknown-custom-llm") == "default"

    conv = _rich_forensics_conversation()
    rep = forensics.analyze_conversation_forensics(conv)
    assert rep.health == "critical"
    assert rep.compaction_drops >= 1
    assert rep.cache_bust_cliffs >= 1
    assert rep.max_error_burst == 3
    assert {d.kind for d in rep.doom_loops} == {"repeated_tool_failure", "file_edit_thrash"}
    assert "zero-issue-coding" in rep.skill_attribution
    assert "deep-research" in rep.skill_attribution
    assert {c.sha for c in rep.commits} == {"abc1234def", "9988776655443322"}
    assert rep.cost.cache_savings_usd > 0
    assert rep.to_dict()["conversation_id"] == "fore-1"

    c_day2 = Conversation(
        id="c2",
        title="Day 2",
        provider="codex",
        turns=[
            Turn(
                role="human",
                timestamp="2026-12-09T10:00:00Z",
                blocks=[Block(type="text", text="Prompt on day 2")],
            ),
            Turn(
                role="assistant",
                timestamp="2026-12-09T10:01:00Z",
                blocks=[
                    Block(type="thinking", text="Thinking text"),
                    Block(type="text", text="Reply on day 2"),
                ],
            ),
        ],
    )
    c_undated = Conversation(id="c3", title="Undated", provider="gemini", turns=[])
    c_baddate = Conversation(
        id="c4", title="BadDate", provider="gemini", created_at="2026-99-99", turns=[]
    )
    hm = forensics.build_calendar_heatmap([conv, c_day2, c_undated, c_baddate])
    assert hm["longest_streak_days"] == 2
    assert hm["total_active_days"] == 2
    assert "undated" in hm["days"]

    # Additional branch coverage for orphan tool_result, non-dict JSON input, empty skill, dup SHAs, and undated turn1
    edge_conv = Conversation(
        id="fore-edge",
        title="Edge",
        provider="codex",
        turns=[
            Turn(
                role="assistant",
                timestamp="",
                blocks=[
                    Block(
                        type="tool_result", text="orphan ok", data={"usage": {"input_tokens": 0}}
                    ),
                    Block(type="tool_use", text="Skill", data={"input": "[1,2]"}),
                    Block(
                        type="tool_use",
                        text="T2",
                        data={"name": "Read", "input": 99, "path": "/skills/SKILL.md"},
                    ),
                    Block(
                        type="tool_result",
                        text="[main deadbeef] m1\n[main deadbeef] dup\ncommit 11223344\ncommit 11223344",
                        data={},
                    ),
                ],
            ),
            Turn(
                role="human",
                timestamp="2026-12-11T00:00:00Z",
                blocks=[Block(type="text", text="hi")],
            ),
        ],
    )
    edge_rep = forensics.analyze_conversation_forensics(edge_conv)
    assert len(edge_rep.commits) == 2
    assert forensics.build_calendar_heatmap([edge_conv])["total_active_days"] == 1


def test_export_targets_all_5_formats_and_all_3_redaction_tiers() -> None:
    parent = _rich_forensics_conversation()
    child = Conversation(
        id="fore-child",
        title="Child Spawn",
        provider="codex",
        turns=[
            Turn(role="human", blocks=[Block(type="text", text="")]),
            Turn(role="assistant", blocks=[Block(type="text", text="Child complete")]),
        ],
        meta={"parent_session_id": "fore-1"},
    )

    with pytest.raises(ValueError, match="Unknown redaction tier"):
        export_targets.redact_text_for_tier("hi", "invalid-tier")
    with pytest.raises(ValueError, match="Unknown redaction tier"):
        export_targets.apply_redaction_tier_to_conversation(parent, "invalid-tier")
    with pytest.raises(ValueError, match="Unsupported export target"):
        export_targets.export_target([parent], fmt="unknown-fmt")

    red_txt = export_targets.redact_text_for_tier(
        f"Key {KEY_PROBE} and {KEY_PROBE} at C:\\Users\\alice\\x",
        "safe-share",
        home=r"C:\Users\alice",
    )
    assert KEY_PROBE not in red_txt
    assert "[REDACTED:" in red_txt
    assert "~/x" in red_txt or "~\\x" in red_txt
    assert export_targets.redact_text_for_tier("secret", "corpus-blind") == ""

    for tier in export_targets.VALID_REDACTION_TIERS:
        for fmt in export_targets.VALID_EXPORT_TARGETS:
            rendered = export_targets.export_target(
                [parent, child], fmt=fmt, tier=tier, home=r"C:\Users\alice"
            )
            assert rendered.strip() != ""
            if tier != "owner-raw":
                assert KEY_PROBE not in rendered
            if tier == "corpus-blind":
                assert "Forensics & Blame Run" not in rendered

    canvas_obj = json.loads(export_targets.export_target([parent, child], fmt="canvas"))
    assert canvas_obj["version"] == "1.0"
    assert any(e.get("label") == "spawned" for e in canvas_obj["edges"])

    otlp_lines = [
        json.loads(line) for line in export_targets.export_target([parent], fmt="otlp").splitlines()
    ]
    assert otlp_lines[0]["attributes"]["gen_ai.operation.name"] == "invoke_agent"
    assert any(s["attributes"]["gen_ai.operation.name"] == "execute_tool" for s in otlp_lines)

    sg_row = json.loads(export_targets.export_target([child], fmt="sharegpt").splitlines()[0])
    assert sg_row["conversations"][0]["from"] == "gpt"

    assert "(empty corpus)" in export_targets.export_target([], fmt="pr-card")

    html_doc = export_targets.export_target([parent, child], fmt="searchable-html")
    expected_b64 = base64.b64encode(
        hashlib.sha256(export_targets._SEARCHABLE_ARCHIVE_JS.encode("utf-8")).digest()
    ).decode("ascii")
    assert f"script-src 'sha256-{expected_b64}';" in html_doc
    assert "innerHTML" not in html_doc


def test_cli_wave6b_all_subcommands_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claude_src = tmp_path / "claude_exp.json"
    claude_src.write_text(
        json.dumps(
            [
                {
                    "uuid": "c1",
                    "name": "Claude Chat",
                    "created_at": "2026-12-08T10:00:00Z",
                    "updated_at": "2026-12-08T10:01:00Z",
                    "account": {"uuid": "a1"},
                    "chat_messages": [
                        {
                            "uuid": "m1",
                            "parent_message_uuid": None,
                            "sender": "human",
                            "created_at": "2026-12-08T10:00:01Z",
                            "content": [
                                {"type": "text", "text": "Hello polyglot", "citations": []}
                            ],
                            "attachments": [],
                            "files": [],
                            "text": "",
                        }
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    empty_claude = tmp_path / "empty_claude.json"
    empty_claude.write_text("[]", encoding="utf-8")

    chatgpt_src = tmp_path / "cg.json"
    chatgpt_src.write_text(
        json.dumps(
            [{"conversation_id": "cg1", "title": "CG", "mapping": {}, "current_node": None}]
        ),
        encoding="utf-8",
    )
    gemini_src = tmp_path / "gem.json"
    gemini_src.write_text(
        json.dumps(
            [
                {
                    "verb": "Prompted",
                    "prompt": "p",
                    "response_md": "r",
                    "timestamp_iso": "2026-01-01T00:00:00",
                }
            ]
        ),
        encoding="utf-8",
    )
    codex_exp_src = tmp_path / "codex_task.json"
    codex_exp_src.write_text(json.dumps([]), encoding="utf-8")

    assert cli.main(["polyglot", str(tmp_path / "missing.json"), str(tmp_path / "x.html")]) == 1
    assert cli.main(["polyglot", str(empty_claude), str(tmp_path / "x.html")]) == 3

    poly_out = tmp_path / "poly.html"
    assert cli.main(["polyglot", str(claude_src), str(poly_out)]) == 0

    assert cli.main(["rehydrate", str(tmp_path / "missing.html"), str(tmp_path / "out.jsonl")]) == 1
    bad_html = tmp_path / "bad.html"
    bad_html.write_text("<html>no csir</html>", encoding="utf-8")
    assert cli.main(["rehydrate", str(bad_html), str(tmp_path / "out.jsonl")]) == 3

    tampered_recs = csir_v2.extract_csir_from_polyglot_html(poly_out.read_text(encoding="utf-8"))
    tampered_recs[-1]["merkle_root"] = "0" * 64
    tampered_html = tmp_path / "tampered.html"
    tampered_html.write_text(csir_v2.render_csir_polyglot_html(tampered_recs), encoding="utf-8")
    assert cli.main(["rehydrate", str(tampered_html), str(tmp_path / "out.jsonl")]) == 3

    rehyd_jsonl = tmp_path / "rehydrated.jsonl"
    assert cli.main(["rehydrate", str(poly_out), str(rehyd_jsonl)]) == 0
    assert cli.main(["forensics", str(rehyd_jsonl)]) == 0
    assert cli.main(["forensics", str(chatgpt_src), "--json"]) == 0
    assert cli.main(["forensics", str(gemini_src)]) == 0
    assert cli.main(["forensics", str(codex_exp_src)]) == 3
    assert cli.main(["forensics", str(tmp_path / "missing")]) == 1

    c_dir = tmp_path / "claude_dir"
    c_dir.mkdir()
    (c_dir / "conversations.json").write_text(
        claude_src.read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert cli.main(["forensics", str(c_dir)]) == 0

    assert (
        cli.main(
            ["export-target", str(tmp_path / "missing"), str(tmp_path / "o"), "--format", "canvas"]
        )
        == 1
    )
    canvas_out = tmp_path / "graph.canvas"
    assert (
        cli.main(
            [
                "export-target",
                str(claude_src),
                str(canvas_out),
                "--format",
                "canvas",
                "--tier",
                "safe-share",
            ]
        )
        == 0
    )
    assert canvas_out.is_file()

    grok_home = tmp_path / "grok_cli_store"
    sdir = grok_home / "enc" / "sci-run-1"
    sdir.mkdir(parents=True)
    (sdir / "summary.json").write_text(
        json.dumps({"title": "Science Subagent", "status": "completed"}), encoding="utf-8"
    )
    (sdir / "updates.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"role": "user", "content": "Run science analysis"}),
                json.dumps({"role": "assistant", "content": "Science hypothesis confirmed"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    bridge_html = tmp_path / "bridged.html"
    assert cli.main(["bridge", "Science", str(bridge_html), "--grok-home", str(grok_home)]) == 0
    assert bridge_html.is_file()
    assert (
        cli.main(["bridge", "nonexistent-id", str(bridge_html), "--grok-home", str(grok_home)]) == 1
    )

    assert cli.main(["agents"]) == 2
    assert (
        cli.main(
            [
                "agents",
                "list",
                "--grok-home",
                str(grok_home),
                "--provider",
                "grok",
                "--status",
                "completed",
                "--query",
                "science",
            ]
        )
        == 0
    )
    assert cli.main(["agents", "list", "--grok-home", str(grok_home), "--json"]) == 0
    assert (
        cli.main(
            ["agents", "show", "--grok-home", str(grok_home), "--selector", "science", "--full"]
        )
        == 0
    )
    assert (
        cli.main(
            [
                "agents",
                "show",
                "--grok-home",
                str(grok_home),
                "--selector",
                "science",
                "--json",
                "--include-sensitive",
            ]
        )
        == 0
    )
    assert cli.main(["agents", "show", "--grok-home", str(grok_home), "--selector", "missing"]) == 1

    bundle_dir = tmp_path / "cli_agent_export"
    assert (
        cli.main(
            [
                "agents",
                "export",
                "--grok-home",
                str(grok_home),
                "--selector",
                "science",
                "--out",
                str(bundle_dir),
            ]
        )
        == 0
    )
    assert (
        cli.main(
            [
                "agents",
                "export",
                "--grok-home",
                str(grok_home),
                "--selector",
                "science",
                "--out",
                str(bundle_dir),
            ]
        )
        == 1
    )

    assert (
        cli.main(
            [
                "agents",
                "replay",
                "--grok-home",
                str(grok_home),
                "--selector",
                "science",
                "--no-color",
            ]
        )
        == 0
    )
    assert (
        cli.main(["agents", "replay", "--grok-home", str(grok_home), "--selector", "missing"]) == 1
    )
    assert cli.main(["agents", "watch", "--grok-home", str(grok_home)]) == 0
    assert cli.main(["agents", "watch", "--grok-home", str(grok_home), "--json"]) == 0

    # Non-CSIR live `.jsonl` auto-detect + plain `agents show` without `--full` + `--full --include-sensitive`
    live_f = sdir / "updates.jsonl"
    aider_md = tmp_path / ".aider.chat.history.md"
    aider_md.write_text("#### Prompt\n\nAnswer\n", encoding="utf-8")
    assert cli.main(["forensics", str(live_f)]) == 0
    assert cli.main(["forensics", str(aider_md)]) == 0
    assert cli.main(["agents", "show", "--grok-home", str(grok_home), "--selector", "science"]) == 0
    assert (
        cli.main(
            [
                "agents",
                "show",
                "--grok-home",
                str(grok_home),
                "--selector",
                "science",
                "--full",
                "--include-sensitive",
            ]
        )
        == 0
    )
    capsys.readouterr()
