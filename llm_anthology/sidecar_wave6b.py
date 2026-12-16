"""Wave 6B JSON-RPC 2.0 Sidecar Extensions (`export.polyglot_html`, `corpus.ingest_harness`,
`agents.list`, `forensics.analyze`, `export.target`).

Kept in a dedicated module so all 5 Wave 6B handlers achieve 100% statement + branch coverage
and zero line-number shift against `tests/test_citation_anchors.py` pins on `sidecar.py`.
Every handler enforces the sidecar's non-negotiable security invariants:
- `sidecar._reject_nonlocal_path` / `_reject_nonlocal_dest` (no UNC/SMB/NTLM, no relative paths);
- Explicit opt-in roots only (never silently defaults to live `~/.claude` or `~/.codex` stores);
- `os.path.basename` path redaction and `sidecar._sanitize_tree` invisible-Unicode stripping on
  every wire payload.
"""

from __future__ import annotations

from dataclasses import asdict
import os
from pathlib import Path
from typing import Any

from llm_anthology import corpus, csir_v2, export_targets, forensics, live_agents, redact, sidecar
from llm_anthology.ir import Conversation

WAVE6B_METHODS: tuple[str, ...] = (
    "export.polyglot_html",
    "corpus.ingest_harness",
    "agents.list",
    "forensics.analyze",
    "export.target",
)


def _resolve_conversation_arg(srv: Any, params: dict[str, Any]) -> Conversation:
    """Resolve one `ir.Conversation` from either `conversation_id` (corpus) or local `src_path`."""
    cid = sidecar._opt_str(params, "conversation_id")
    src_path = sidecar._opt_str(params, "src_path")
    if (not cid and not src_path) or (cid and src_path):
        raise sidecar.RpcError(-32602, "specify exactly one of conversation_id or src_path")
    if cid:
        srv._require_corpus()
        row = srv.conn.execute(
            "SELECT * FROM conversations WHERE conversation_id = ?",
            (cid,),
        ).fetchone()
        if row is None:
            raise sidecar.RpcError(
                sidecar.THREAD_NOT_FOUND,
                f"conversation not found: {sidecar._clean(cid)}",
            )
        conv, info = srv._read_conversation(row)
        if conv is None:
            raise sidecar.RpcError(
                sidecar.THREAD_NOT_FOUND,
                f"conversation body unavailable: {sidecar._clean(str(info))}",
            )
        return conv

    sidecar._reject_nonlocal_path(src_path, "src_path")
    if not os.path.exists(src_path):
        raise sidecar.RpcError(
            -32602,
            f"src_path does not exist: {sidecar._clean(src_path)}",
        )
    return live_agents.load_standalone_conversation(src_path)


def _validate_dest_path(params: dict[str, Any]) -> str:
    """Validate `dest_path` as an absolute local path inside an existing parent directory."""
    dest_path = sidecar._req_str(params, "dest_path")
    sidecar._reject_nonlocal_dest(dest_path)
    parent = os.path.dirname(dest_path)
    if not os.path.isdir(parent):
        raise sidecar.RpcError(
            -32602,
            f"dest_path parent directory does not exist: {sidecar._clean(parent)}",
        )
    return dest_path


def _validate_tier(params: dict[str, Any]) -> str:
    """Validate optional `tier` (`safe-share` default | `owner-raw` | `corpus-blind`)."""
    tier = sidecar._opt_str(params, "tier") or "safe-share"
    if tier not in export_targets.VALID_REDACTION_TIERS:
        raise sidecar.RpcError(
            -32602,
            f"tier must be one of {export_targets.VALID_REDACTION_TIERS}",
        )
    return tier


def handle_agents_list(_srv: Any, params: dict[str, Any]) -> Any:
    """List live CLI/IDE agent sessions under an explicit local `root`."""
    root = sidecar._req_str(params, "root")
    sidecar._reject_nonlocal_path(root, "root")
    if not os.path.exists(root):
        raise sidecar.RpcError(-32602, f"root does not exist: {sidecar._clean(root)}")
    harness = sidecar._opt_str(params, "harness")
    if harness and harness not in live_agents.SUPPORTED_HARNESSES:
        raise sidecar.RpcError(-32602, f"unknown harness: {sidecar._clean(harness)}")
    limit = sidecar._opt_int(params, "limit", 100)
    roots_map = {harness: root} if harness else {h: root for h in live_agents.SUPPORTED_HARNESSES}
    details = live_agents.catalog_live_agents(roots_map)
    rows: list[dict[str, Any]] = []
    for item in details[:limit]:
        dto = asdict(item.summary)
        dto["source_path"] = os.path.basename(dto["source_path"])
        rows.append(dto)
    return sidecar._sanitize_tree({"agents": rows, "total": len(details)})


def handle_corpus_ingest_harness(srv: Any, params: dict[str, Any]) -> Any:
    """Ingest sessions from any of the 17 supported live CLI/IDE harnesses into the corpus."""
    srv._require_corpus()
    harness = sidecar._req_str(params, "harness")
    if harness not in live_agents.SUPPORTED_HARNESSES:
        raise sidecar.RpcError(-32602, f"unknown harness: {sidecar._clean(harness)}")
    root = sidecar._req_str(params, "root")
    sidecar._reject_nonlocal_path(root, "root")
    if not os.path.exists(root):
        raise sidecar.RpcError(-32602, f"root does not exist: {sidecar._clean(root)}")
    limit = sidecar._opt_int(params, "limit", 500)
    details = live_agents.catalog_live_agents({harness: root})[:limit]
    for item in details:
        body = "\n".join(b.text for t in item.conversation.turns for b in t.blocks if b.text)
        corpus.add_conversation(
            srv.conn,
            item.conversation,
            body=body,
            rollout_path=item.summary.source_path,
        )
    srv.conn.commit()
    srv.corpus = corpus.load_corpus(srv.conn)
    return sidecar._sanitize_tree(
        {
            "ok": True,
            "harness": harness,
            "ingested_conversations": len(details),
        }
    )


def handle_forensics_analyze(srv: Any, params: dict[str, Any]) -> Any:
    """Run deterministic offline forensics, cost/cache-ROI ledger, and heatmap on a session."""
    conv = _resolve_conversation_arg(srv, params)
    report = forensics.analyze_conversation_forensics(conv).to_dict()
    heatmap = forensics.build_calendar_heatmap([conv])
    return sidecar._sanitize_tree({"forensics": report, "calendar_heatmap": heatmap})


def handle_export_polyglot_html(srv: Any, params: dict[str, Any]) -> Any:
    """Export one conversation to a tier-redacted CSIR v2 Polyglot HTML Time-Machine."""
    dest_path = _validate_dest_path(params)
    tier = _validate_tier(params)
    conv = _resolve_conversation_arg(srv, params)
    safe_conv = export_targets.apply_redaction_tier_to_conversation(conv, tier)
    html_out = csir_v2.render_csir_polyglot_html(safe_conv)
    raw_bytes = html_out.replace("\r\n", "\n").encode("utf-8")
    Path(dest_path).write_bytes(raw_bytes)
    findings = redact.scan_credential_shapes(html_out)
    return sidecar._sanitize_tree(
        {
            "ok": True,
            "written_path": dest_path,
            "tier": tier,
            "bytes_written": len(raw_bytes),
            "credential_findings": len(findings),
        }
    )


def handle_export_target(srv: Any, params: dict[str, Any]) -> Any:
    """Export one conversation to `canvas`, `otlp`, `sharegpt`, `pr-card`, or `searchable-html`."""
    dest_path = _validate_dest_path(params)
    fmt = sidecar._req_str(params, "format")
    if fmt not in export_targets.VALID_EXPORT_TARGETS:
        raise sidecar.RpcError(
            -32602,
            f"format must be one of {export_targets.VALID_EXPORT_TARGETS}",
        )
    tier = _validate_tier(params)
    conv = _resolve_conversation_arg(srv, params)
    rendered = export_targets.export_target([conv], fmt=fmt, tier=tier)
    raw_bytes = rendered.replace("\r\n", "\n").encode("utf-8")
    Path(dest_path).write_bytes(raw_bytes)
    return sidecar._sanitize_tree(
        {
            "ok": True,
            "written_path": dest_path,
            "format": fmt,
            "tier": tier,
            "bytes_written": len(raw_bytes),
        }
    )


def register_wave6b_handlers(srv: Any) -> Any:
    """Bind all 5 Wave 6B JSON-RPC 2.0 methods onto a `sidecar.Sidecar` instance."""
    srv._handlers.update(
        {
            "export.polyglot_html": lambda p: handle_export_polyglot_html(srv, p),
            "corpus.ingest_harness": lambda p: handle_corpus_ingest_harness(srv, p),
            "agents.list": lambda p: handle_agents_list(srv, p),
            "forensics.analyze": lambda p: handle_forensics_analyze(srv, p),
            "export.target": lambda p: handle_export_target(srv, p),
        }
    )
    return srv
