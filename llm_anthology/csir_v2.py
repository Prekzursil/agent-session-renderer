"""`csir/1.0` v2.0 Multi-Harness Convergence & Self-Rehydrating Polyglot HTML Bridge.

Connects `llm_anthology.ir.Conversation` bidirectionally with the estate-wide `csir/1.0`
Canonical Session IR (`session_header`, RFC 8785 JCS hash-chained `event`s, RFC 6962 §2.1
Merkle-sealed `session_footer`), emits/rehydrates hash-locked CSP polyglot HTML Time-Machine
documents, and bridges live 10-harness sessions via `session_ops`.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import importlib
import json
import sys
from collections import Counter
from collections.abc import Iterable
from html import escape as _html_escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from llm_anthology.ir import Block, Conversation, Turn

CSIR_VERSION = "csir/1.0"
GENESIS_HASH = "0" * 64

_BLOCK_TYPE_TO_CSIR: dict[str, tuple[str, str]] = {
    "thinking": ("thinking", "assistant"),
    "tool_use": ("tool_call", "assistant"),
    "tool_result": ("tool_result", "tool"),
}

_CSIR_KIND_TO_TURN_BLOCK: dict[str, tuple[str, str]] = {
    "user_prompt": ("human", "text"),
    "thinking": ("assistant", "thinking"),
    "tool_call": ("assistant", "tool_use"),
    "tool_result": ("assistant", "tool_result"),
    "assistant_message": ("assistant", "text"),
    "interactive_qa": ("assistant", "text"),
}

_TIME_MACHINE_JS = """(function(){
  const views = ["chat", "dag", "files", "board"];
  function switchView(target) {
    for (const v of views) {
      const panel = document.getElementById("view-" + v);
      const btn = document.getElementById("tab-" + v);
      if (panel) panel.hidden = (v !== target);
      if (btn) btn.setAttribute("aria-selected", v === target ? "true" : "false");
    }
  }
  document.addEventListener("click", function(ev) {
    const t = ev.target;
    if (t && t.dataset && t.dataset.view) switchView(t.dataset.view);
    if (t && t.id === "btn-theme") {
      const root = document.documentElement;
      root.dataset.theme = root.dataset.theme === "light" ? "dark" : "light";
    }
    if (t && t.id === "btn-download-ir") {
      const el = document.getElementById("canonical-session-ir");
      if (el && typeof DecompressionStream !== "undefined") {
        const bin = Uint8Array.from(atob(el.textContent.trim()), c => c.charCodeAt(0));
        new Response(new Blob([bin]).stream().pipeThrough(new DecompressionStream("gzip")))
          .blob().then(b => {
            const a = document.createElement("a");
            a.href = URL.createObjectURL(b);
            a.download = "session.csir.jsonl";
            a.click();
          });
      }
    }
  });
})();"""

VIEWER_JS_SHA256_B64 = base64.b64encode(
    hashlib.sha256(_TIME_MACHINE_JS.encode("utf-8")).digest()
).decode("ascii")


class _CanonicalIrExtractor(HTMLParser):
    """Linear-time stdlib HTML5 extractor for `<script id="canonical-session-ir">`."""

    def __init__(self) -> None:
        super().__init__()
        self._capturing = False
        self.found = False
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and dict(attrs).get("id") == "canonical-session-ir":
            self._capturing = True
            self.found = True

    def handle_data(self, data: str) -> None:
        if self._capturing:
            self.chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._capturing and tag == "script":
            self._capturing = False


def canonical_jcs_bytes(obj: Any) -> bytes:
    """Deterministic UTF-8 JSON canonicalization (sorted keys, compact separators)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def compute_event_hash(prev_hash: str, event_dict: dict[str, Any]) -> str:
    """Compute SHA-256 event hash chain link excluding `event_hash` itself."""
    payload = {k: v for k, v in event_dict.items() if k != "event_hash"}
    payload["prev_hash"] = prev_hash
    return hashlib.sha256(canonical_jcs_bytes(payload)).hexdigest()


def compute_merkle_root(events: list[dict[str, Any]]) -> str:
    """Compute RFC 6962 §2.1 (`0x00` leaf / `0x01` internal node) Merkle tree root."""
    if not events:
        return hashlib.sha256(b"").hexdigest()
    leaves = [hashlib.sha256(b"\x00" + canonical_jcs_bytes(ev)).digest() for ev in events]

    def _mth(nodes: list[bytes]) -> bytes:
        n = len(nodes)
        if n == 1:
            return nodes[0]
        k = 1 << ((n - 1).bit_length() - 1)
        left = _mth(nodes[:k])
        right = _mth(nodes[k:])
        return hashlib.sha256(b"\x01" + left + right).digest()

    return _mth(leaves).hex()


def _block_to_csir_kind_and_role(turn_role: str, block: Block) -> tuple[str, str]:
    mapped = _BLOCK_TYPE_TO_CSIR.get(block.type)
    if mapped is not None:
        return mapped
    norm_role = "user" if turn_role == "human" else "assistant"
    if block.type == "text":
        return (
            ("user_prompt", "user") if norm_role == "user" else ("assistant_message", "assistant")
        )
    return "vendor_passthrough", norm_role


def _build_session_header(
    conv: Conversation,
    *,
    fidelity: str,
    redaction_tier: str,
) -> dict[str, Any]:
    return {
        "record_type": "session_header",
        "ir_version": CSIR_VERSION,
        "session_id": conv.id,
        "source_harness": conv.provider,
        "source_path": str(conv.meta.get("source_path", "")),
        "parent_session_id": conv.meta.get("parent_session_id"),
        "agent_depth": int(conv.meta.get("agent_depth", 0)),
        "agent_role": str(conv.meta.get("agent_role", "primary")),
        "title": conv.title,
        "workspace_roots": list(conv.meta.get("workspace_roots", [])),
        "models": list(conv.meta.get("models", [])),
        "started_at": conv.created_at,
        "completed_at": conv.updated_at,
        "fidelity": fidelity,
        "redaction_tier": redaction_tier,
        "otel_mapping": "semconv-genai-2026",
        "lineage": dict(conv.meta.get("lineage", {})),
    }


def _build_event_record(
    conv: Conversation,
    header: dict[str, Any],
    turn: Turn,
    step_idx: int,
    block: Block,
    seq: int,
    prev_hash: str,
) -> dict[str, Any]:
    kind, role = _block_to_csir_kind_and_role(turn.role, block)
    data_payload = dict(block.data)
    if block.citations:
        data_payload["citations"] = list(block.citations)
    if turn.uuid:
        data_payload["turn_uuid"] = turn.uuid
    if turn.branch is not None:
        data_payload["branch"] = dict(turn.branch)
    data_payload.setdefault("orig_block_type", block.type)

    ev: dict[str, Any] = {
        "record_type": "event",
        "seq": seq,
        "kind": kind,
        "timestamp": turn.timestamp,
        "agent_id": conv.id,
        "agent_name": conv.provider,
        "agent_depth": header["agent_depth"],
        "step_index": step_idx,
        "model": header["models"][0] if header["models"] else None,
        "role": role,
        "content": block.text,
        "data": data_payload,
        "prev_hash": prev_hash,
    }
    ev["event_hash"] = compute_event_hash(prev_hash, ev)
    return ev


def conversation_to_csir(
    conv: Conversation,
    *,
    fidelity: str = "standard",
    redaction_tier: str = "safe-share",
) -> list[dict[str, Any]]:
    """Convert an `llm_anthology.ir.Conversation` into a Merkle-sealed `csir/1.0` stream."""
    header = _build_session_header(conv, fidelity=fidelity, redaction_tier=redaction_tier)
    events: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    prev_hash = GENESIS_HASH
    seq = 0

    for step_idx, turn in enumerate(conv.turns):
        for block in turn.blocks:
            seq += 1
            ev = _build_event_record(conv, header, turn, step_idx, block, seq, prev_hash)
            prev_hash = str(ev["event_hash"])
            counts[str(ev["kind"])] += 1
            events.append(ev)

    footer: dict[str, Any] = {
        "record_type": "session_footer",
        "session_id": conv.id,
        "event_count": len(events),
        "counts_by_kind": dict(counts),
        "merkle_root": compute_merkle_root(events),
        "chain_head_hash": prev_hash,
        "tokens": dict(conv.meta.get("tokens", {})),
        "files_touched": list(conv.meta.get("files_touched", [])),
        "redaction_summary": dict(conv.meta.get("redaction_summary", {})),
    }
    return [header, *events, footer]


def _event_to_turn_spec(ev: dict[str, Any]) -> tuple[str, Block, str, str, dict[str, Any] | None]:
    kind = str(ev.get("kind") or "vendor_passthrough")
    data = dict(ev.get("data") or {})
    citations = list(data.pop("citations", []))
    turn_uuid = str(data.pop("turn_uuid", ""))
    branch = data.pop("branch", None)
    orig_btype = data.pop("orig_block_type", None)

    mapped = _CSIR_KIND_TO_TURN_BLOCK.get(kind)
    if mapped is not None:
        t_role, b_type = mapped
    else:
        t_role = "human" if ev.get("role") == "user" else "assistant"
        b_type = str(orig_btype or "unknown")

    blk = Block(type=b_type, text=str(ev.get("content") or ""), data=data, citations=citations)
    ts = str(ev.get("timestamp") or "")
    return t_role, blk, turn_uuid, ts, branch


def csir_to_conversation(records: Iterable[dict[str, Any]]) -> Conversation:
    """Reconstruct an `llm_anthology.ir.Conversation` from a `csir/1.0` record stream."""
    recs = list(records)
    header = next((r for r in recs if r.get("record_type") == "session_header"), {})
    footer = next((r for r in recs if r.get("record_type") == "session_footer"), {})
    events = [r for r in recs if r.get("record_type") == "event"]

    turns: list[Turn] = []
    for ev in events:
        t_role, blk, turn_uuid, ts, branch = _event_to_turn_spec(ev)
        if (
            turns
            and turns[-1].role == t_role
            and turns[-1].timestamp == ts
            and turns[-1].uuid == turn_uuid
        ):
            turns[-1].blocks.append(blk)
        else:
            turns.append(
                Turn(role=t_role, blocks=[blk], uuid=turn_uuid, timestamp=ts, branch=branch)
            )

    meta = {
        "csir_version": header.get("ir_version", CSIR_VERSION),
        "merkle_root": footer.get("merkle_root", ""),
        "chain_head_hash": footer.get("chain_head_hash", ""),
        "source_path": header.get("source_path", ""),
        "parent_session_id": header.get("parent_session_id"),
        "agent_depth": header.get("agent_depth", 0),
        "agent_role": header.get("agent_role", "primary"),
        "workspace_roots": header.get("workspace_roots", []),
        "models": header.get("models", []),
        "lineage": header.get("lineage", {}),
        "tokens": footer.get("tokens", {}),
        "files_touched": footer.get("files_touched", []),
        "redaction_summary": footer.get("redaction_summary", {}),
    }
    return Conversation(
        id=str(header.get("session_id") or "csir-session"),
        title=str(header.get("title") or "Untitled Session"),
        provider=str(header.get("source_harness") or "unknown"),
        turns=turns,
        created_at=str(header.get("started_at") or ""),
        updated_at=str(header.get("completed_at") or ""),
        meta=meta,
    )


def verify_csir_integrity(records: Iterable[dict[str, Any]]) -> bool:
    """Verify RFC 8785 event hash chain and RFC 6962 Merkle root of a `csir/1.0` stream."""
    recs = list(records)
    events = [r for r in recs if r.get("record_type") == "event"]
    footers = [r for r in recs if r.get("record_type") == "session_footer"]
    if len(footers) != 1:
        return False
    prev_hash = GENESIS_HASH
    for idx, ev in enumerate(events, 1):
        if ev.get("seq") != idx or ev.get("prev_hash") != prev_hash:
            return False
        expected = compute_event_hash(prev_hash, ev)
        if ev.get("event_hash") != expected:
            return False
        prev_hash = expected
    ftr = footers[0]
    return ftr.get("chain_head_hash") == prev_hash and ftr.get(
        "merkle_root"
    ) == compute_merkle_root(events)


def _render_event_rows(events: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    stream_rows: list[str] = []
    board_rows: list[str] = []
    for ev in events:
        seq = int(ev.get("seq") or 0)
        kind = _html_escape(str(ev.get("kind") or "event"))
        role = _html_escape(str(ev.get("role") or "assistant"))
        body = _html_escape(str(ev.get("content") or ""))
        row_html = (
            f'<article class="turn" data-seq="{seq}" data-kind="{kind}" data-role="{role}">'
            f"<header><strong>#{seq} {role}</strong> <span>({kind})</span></header>"
            f"<pre>{body}</pre></article>"
        )
        stream_rows.append(row_html)
        if ev.get("kind") == "swarm_board_post":
            board_rows.append(row_html)
    return stream_rows, board_rows


_POLYGLOT_CSS = (
    ":root{--bg:#0F172A;--fg:#F8FAFC;--card:#1E293B;--accent:#38BDF8}"
    '[data-theme="light"]{--bg:#FFFFFF;--fg:#0F172A;--card:#F1F5F9;--accent:#0284C7}'
    "body{background:var(--bg);color:var(--fg);font-family:system-ui,sans-serif;margin:0;padding:1rem}"
    ".hud{display:flex;gap:.5rem;align-items:center;margin-bottom:1rem;flex-wrap:wrap}"
    ".turn{content-visibility:auto;background:var(--card);padding:.75rem;"
    "margin:.5rem 0;border-radius:6px}"
    "pre{white-space:pre-wrap;word-break:break-word;margin:.5rem 0 0}"
)


def render_csir_polyglot_html(conv_or_records: Conversation | Iterable[dict[str, Any]]) -> str:
    """Render a hash-locked CSP 4-View Polyglot HTML Time-Machine embedding gzipped CSIR."""
    records = (
        conversation_to_csir(conv_or_records)
        if isinstance(conv_or_records, Conversation)
        else list(conv_or_records)
    )
    header = next((r for r in records if r.get("record_type") == "session_header"), {})
    footer = next((r for r in records if r.get("record_type") == "session_footer"), {})
    events = [r for r in records if r.get("record_type") == "event"]

    ndjson_bytes = (
        "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records) + "\n"
    ).encode("utf-8")
    stream_sha = hashlib.sha256(ndjson_bytes).hexdigest()
    gz_b64 = base64.b64encode(gzip.compress(ndjson_bytes, mtime=0)).decode("ascii")
    merkle_root = _html_escape(str(footer.get("merkle_root") or ""))
    title = _html_escape(str(header.get("title") or "Session Time-Machine"))
    harness = _html_escape(str(header.get("source_harness") or "unknown"))
    depth = int(header.get("agent_depth") or 0)

    stream_rows, board_rows = _render_event_rows(events)
    files_rows = [
        f"<li><code>{_html_escape(str(f))}</code></li>" for f in (footer.get("files_touched") or [])
    ]
    csp = (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{VIEWER_JS_SHA256_B64}';"
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en" data-theme="dark">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">\n'
        f"<title>{title} — {harness}</title>\n"
        f"<style>{_POLYGLOT_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '<nav class="hud" aria-label="Workbench Views">'
        '<button id="tab-chat" data-view="chat" aria-selected="true">Chat Stream</button>'
        '<button id="tab-dag" data-view="dag" aria-selected="false">'
        "Multi-Agent DAG &amp; Swimlanes</button>"
        '<button id="tab-files" data-view="files" aria-selected="false">'
        "Files &amp; Thrash Map</button>"
        '<button id="tab-board" data-view="board" aria-selected="false">Swarm Board</button>'
        '<button id="btn-theme" type="button">Toggle Theme</button>'
        '<button id="btn-download-ir" type="button">Download .jsonl IR</button>'
        f"<span>Merkle: <code>{merkle_root[:16]}</code></span>"
        "</nav>\n"
        f'<main id="view-chat">{"".join(stream_rows)}</main>\n'
        f'<section id="view-dag" hidden>'
        f"<p>Agent depth: {depth} · Events: {len(events)}</p></section>\n"
        f'<section id="view-files" hidden><ul>{"".join(files_rows)}</ul></section>\n'
        f'<section id="view-board" hidden>{"".join(board_rows)}</section>\n'
        f'<script id="canonical-session-ir" type="application/gzip+base64" '
        f'data-ir-version="{CSIR_VERSION}" data-sha256="{stream_sha}" '
        f'data-merkle-root="{merkle_root}">{gz_b64}</script>\n'
        f'<script id="viewer-app">{_TIME_MACHINE_JS}</script>\n'
        "</body>\n"
        "</html>\n"
    )


def extract_csir_from_polyglot_html(html_text: str) -> list[dict[str, Any]]:
    """Extract and decompress lossless `csir/1.0` NDJSON records from polyglot HTML."""
    parser = _CanonicalIrExtractor()
    parser.feed(html_text)
    if not parser.found:
        raise ValueError('Missing <script id="canonical-session-ir"> block in HTML')
    raw_b64 = "".join("".join(parser.chunks).split())
    ndjson_bytes = gzip.decompress(base64.b64decode(raw_b64))
    return [json.loads(line) for line in ndjson_bytes.decode("utf-8").splitlines() if line.strip()]


def load_conversation_via_session_ops(
    identifier: str,
    *,
    harness: str = "auto",
    scripts_root: str | Path | None = None,
) -> Conversation:
    """Bridge live multi-harness sessions (all 10 local families) via `session_ops`."""
    root = (
        Path(scripts_root)
        if scripts_root is not None
        else (Path.home() / ".agents" / "skills" / "session-export" / "scripts")
    )
    if not (root / "session_ops").is_dir():
        raise FileNotFoundError(f"session_ops package not found under {root}")
    root_str = str(root)
    added = False
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
        added = True
    try:
        so_mod = importlib.import_module("session_ops")
        target = so_mod.resolve_session(identifier, harness=harness)
        records = list(so_mod.stream_csir(target))
        return csir_to_conversation(records)
    finally:
        if added and root_str in sys.path:
            sys.path.remove(root_str)
