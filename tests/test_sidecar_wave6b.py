"""100% branch-coverage test suite for `llm_anthology.sidecar_wave6b`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm_anthology import corpus, csir_v2, sidecar, sidecar_wave6b


def _make_codex_fixture(root: Path) -> Path:
    sess_dir = root / "sessions" / "2026" / "12" / "08"
    sess_dir.mkdir(parents=True, exist_ok=True)
    rollout = sess_dir / "rollout-2026-12-08T10-00-00-sess6b.jsonl"
    lines = [
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": "sess6b", "title": "Wave 6B\u200b", "cwd": str(root)},
            }
        ),
        json.dumps(
            {
                "id": "m1",
                "role": "user",
                "content": "Audit Wave 6B sidecar\u200b",
                "timestamp": "2026-12-08T10:00:01Z",
            }
        ),
        json.dumps(
            {
                "id": "m2",
                "role": "assistant",
                "content": "Sidecar verified.",
                "timestamp": "2026-12-08T10:00:02Z",
            }
        ),
    ]
    rollout.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return rollout


def test_wave6b_sidecar_rpc_end_to_end_and_error_guards(tmp_path: Path) -> None:
    codex_root = tmp_path / "codex_home"
    rollout = _make_codex_fixture(codex_root)
    idx_path = tmp_path / "corpus.sqlite"
    conn = corpus.open_index(str(idx_path))
    try:
        srv = sidecar_wave6b.register_wave6b_handlers(sidecar.Sidecar(conn))
        assert set(sidecar_wave6b.WAVE6B_METHODS).issubset(srv._handlers.keys())

        # 1. agents.list (explicit harness, all-harnesses scan, & validation errors)
        res_list = srv.dispatch("agents.list", {"root": str(codex_root), "harness": "codex"})
        assert res_list["total"] == 1
        assert res_list["agents"][0]["source_path"] == rollout.name
        assert "\u200b" not in json.dumps(res_list)

        res_all = srv.dispatch("agents.list", {"root": str(codex_root), "limit": 5})
        assert res_all["total"] >= 1

        with pytest.raises(sidecar.RpcError) as exc_missing_root:
            srv.dispatch("agents.list", {"root": str(tmp_path / "nope")})
        assert exc_missing_root.value.code == -32602

        with pytest.raises(sidecar.RpcError) as exc_bad_harness:
            srv.dispatch("agents.list", {"root": str(codex_root), "harness": "not-a-harness"})
        assert exc_bad_harness.value.code == -32602

        with pytest.raises(sidecar.RpcError) as exc_unc:
            srv.dispatch("agents.list", {"root": "\\\\evil\\share\\sessions"})
        assert exc_unc.value.code == -32602

        # 2. corpus.ingest_harness (success + validation errors)
        ing = srv.dispatch(
            "corpus.ingest_harness",
            {"harness": "codex", "root": str(codex_root), "limit": 10},
        )
        assert ing == {"ok": True, "harness": "codex", "ingested_conversations": 1}

        with pytest.raises(sidecar.RpcError):
            srv.dispatch("corpus.ingest_harness", {"harness": "unknown", "root": str(codex_root)})
        with pytest.raises(sidecar.RpcError):
            srv.dispatch(
                "corpus.ingest_harness",
                {"harness": "codex", "root": str(tmp_path / "absent")},
            )

        # Lookup ingested conversation_id
        cid_row = conn.execute("SELECT conversation_id FROM conversations LIMIT 1").fetchone()
        assert cid_row is not None
        cid = cid_row[0]

        # 3. forensics.analyze (via conversation_id AND via src_path, plus error guards)
        for_by_id = srv.dispatch("forensics.analyze", {"conversation_id": cid})
        assert for_by_id["forensics"]["turn_count"] == 2
        assert for_by_id["calendar_heatmap"]["total_active_days"] == 1

        for_by_src = srv.dispatch("forensics.analyze", {"src_path": str(rollout)})
        assert for_by_src["forensics"]["turn_count"] == 2

        with pytest.raises(sidecar.RpcError):
            srv.dispatch("forensics.analyze", {})
        with pytest.raises(sidecar.RpcError):
            srv.dispatch("forensics.analyze", {"conversation_id": cid, "src_path": str(rollout)})
        with pytest.raises(sidecar.RpcError) as exc_nf:
            srv.dispatch("forensics.analyze", {"conversation_id": "no-such-id"})
        assert exc_nf.value.code == sidecar.THREAD_NOT_FOUND
        with pytest.raises(sidecar.RpcError):
            srv.dispatch("forensics.analyze", {"src_path": str(tmp_path / "missing.jsonl")})

        # Unreadable archived/reparsed body branch (`conv is None`)
        conn.execute(
            "INSERT INTO conversations (conversation_id, provider, title, created_at, updated_at,"
            " account, turn_count, char_count, thread_id, rollout_path)"
            " VALUES ('ghost-1', 'codex', 'Ghost', '', '', '', 0, 0, '', '')"
        )
        conn.commit()
        with pytest.raises(sidecar.RpcError) as exc_unavail:
            srv.dispatch("forensics.analyze", {"conversation_id": "ghost-1"})
        assert exc_unavail.value.code == sidecar.THREAD_NOT_FOUND

        # 4. export.polyglot_html (round-trip Merkle integrity + dest_path & tier guards)
        poly_dest = tmp_path / "out.polyglot.html"
        poly_res = srv.dispatch(
            "export.polyglot_html",
            {"conversation_id": cid, "dest_path": str(poly_dest), "tier": "safe-share"},
        )
        assert poly_res["ok"] is True
        recs = csir_v2.extract_csir_from_polyglot_html(poly_dest.read_text(encoding="utf-8"))
        assert csir_v2.verify_csir_integrity(recs) is True

        with pytest.raises(sidecar.RpcError):
            srv.dispatch(
                "export.polyglot_html",
                {
                    "conversation_id": cid,
                    "dest_path": str(tmp_path / "no_dir" / "out.html"),
                },
            )
        with pytest.raises(sidecar.RpcError):
            srv.dispatch(
                "export.polyglot_html",
                {
                    "conversation_id": cid,
                    "dest_path": str(poly_dest),
                    "tier": "bad-tier",
                },
            )

        # 5. export.target (valid format + bad format guard)
        canvas_dest = tmp_path / "out.canvas"
        tgt_res = srv.dispatch(
            "export.target",
            {
                "src_path": str(rollout),
                "dest_path": str(canvas_dest),
                "format": "canvas",
                "tier": "owner-raw",
            },
        )
        assert tgt_res["ok"] is True
        assert canvas_dest.is_file()

        with pytest.raises(sidecar.RpcError):
            srv.dispatch(
                "export.target",
                {
                    "src_path": str(rollout),
                    "dest_path": str(canvas_dest),
                    "format": "not-a-format",
                },
            )
    finally:
        conn.close()
