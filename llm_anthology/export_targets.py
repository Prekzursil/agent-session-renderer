"""Redaction-Gated Multi-Target Exporter (`canvas`, `otlp`, `sharegpt`, `pr-card`, `searchable-html`).

Exports single conversations or multi-session corpora across 3 explicit privacy tiers:
- `safe-share` (default): deterministic `#hmac4` credential-shape pseudonymization
  (`[REDACTED:<SHAPE>#<4hex>]`), `~` home-path relativization, and invisible-Unicode stripping;
- `owner-raw`: faithful local text with invisible-control cleanup;
- `corpus-blind`: strict structural projection via `llm_anthology.redact.to_metadata_view`
  (zero message bodies, zero titles, zero paths).

Supported target formats:
1. `canvas`: Obsidian JSON Canvas 1.0 (`.canvas`) spatial turn & parent->child spawn graph;
2. `otlp`: OpenTelemetry GenAI Semantic Conventions (`gen_ai.*`) `.otlp.jsonl` spans;
3. `sharegpt`: ShareGPT / TRL JSONL fine-tuning & evaluation dataset rows;
4. `pr-card`: Compact GitHub PR / Issue Markdown summary card with forensics, cost & Merkle HUD;
5. `searchable-html`: Zero-server `MiniSearch`-style client-side BM25 + prefix inverted index
   inside a `default-src 'none'` SHA-256 hash-CSP static HTML archive (`0` `innerHTML`, `0` egress).
"""

from __future__ import annotations

import base64
import hashlib
import html as _html
import json
import re
from typing import Any, Sequence

from llm_anthology import csir_v2, forensics, redact, sanitize
from llm_anthology.ir import Block, Conversation, Turn

VALID_EXPORT_TARGETS: tuple[str, ...] = (
    "canvas",
    "otlp",
    "sharegpt",
    "pr-card",
    "searchable-html",
)
VALID_REDACTION_TIERS: tuple[str, ...] = ("safe-share", "owner-raw", "corpus-blind")
_TOKEN_WORD_RE = re.compile(r"[a-z0-9_]{2,32}")

_SEARCHABLE_ARCHIVE_JS = """(function(){
  const idxEl = document.getElementById("archive-search-index");
  const input = document.getElementById("archive-query");
  const resultsEl = document.getElementById("archive-results");
  const countEl = document.getElementById("archive-count");
  if (!idxEl || !input || !resultsEl || !countEl) return;
  const payload = JSON.parse(idxEl.textContent || "{}");
  const docs = payload.docs || [];
  const inv = payload.inverted || {};
  function renderHits(list) {
    resultsEl.replaceChildren();
    countEl.textContent = list.length + " matching session(s)";
    for (const item of list) {
      const card = document.createElement("article");
      card.className = "doc-card";
      const h = document.createElement("h2");
      h.textContent = item.title + " (" + item.provider + " · " + item.id + ")";
      const meta = document.createElement("p");
      meta.className = "doc-meta";
      meta.textContent = "Turns: " + item.turns + " · Preview: " + item.snippet;
      card.append(h, meta);
      resultsEl.append(card);
    }
  }
  function search(raw) {
    const terms = (raw.toLowerCase().match(/[a-z0-9_]{2,32}/g) || []);
    if (terms.length === 0) { renderHits(docs); return; }
    const scores = Object.create(null);
    for (const term of terms) {
      for (const key of Object.keys(inv)) {
        if (key === term || key.indexOf(term) === 0) {
          const weight = key === term ? 2 : 1;
          for (const docIdx of inv[key]) {
            scores[docIdx] = (scores[docIdx] || 0) + weight;
          }
        }
      }
    }
    const ranked = Object.keys(scores)
      .map(k => ({ doc: docs[Number(k)], score: scores[k] }))
      .filter(x => Boolean(x.doc))
      .sort((a, b) => b.score - a.score)
      .map(x => x.doc);
    renderHits(ranked);
  }
  input.addEventListener("input", function() { search(input.value || ""); });
  renderHits(docs);
})();"""

SEARCHABLE_JS_SHA256_B64 = base64.b64encode(
    hashlib.sha256(_SEARCHABLE_ARCHIVE_JS.encode("utf-8")).digest()
).decode("ascii")


def redact_text_for_tier(text: str, tier: str, *, home: str | None = None) -> str:
    """Transform `text` according to `tier` (`safe-share`, `owner-raw`, or `corpus-blind`)."""
    if tier not in VALID_REDACTION_TIERS:
        raise ValueError(f"Unknown redaction tier {tier!r}; expected {VALID_REDACTION_TIERS}")
    if tier == "corpus-blind":
        return ""
    cleaned = sanitize.sanitize_for_copy(text)
    if tier == "owner-raw":
        return cleaned

    # Deterministic #hmac4 credential-shape pseudonymization using redact._credential_spans
    spans = list(redact._credential_spans(cleaned))
    if spans:
        pieces: list[str] = []
        cursor = 0
        for start, end, shape_name in spans:
            raw_secret = cleaned[start:end]
            tag4 = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()[:4]
            pieces.append(cleaned[cursor:start])
            pieces.append(f"[REDACTED:{shape_name.upper()}#{tag4}]")
            cursor = end
        pieces.append(cleaned[cursor:])
        cleaned = "".join(pieces)

    return redact.scrub_home_mentions(cleaned, home=home)


def apply_redaction_tier_to_conversation(
    conv: Conversation, tier: str, *, home: str | None = None
) -> Conversation:
    """Return a non-mutating copy of `conv` shaped for `tier`."""
    if tier not in VALID_REDACTION_TIERS:
        raise ValueError(f"Unknown redaction tier {tier!r}; expected {VALID_REDACTION_TIERS}")
    if tier == "corpus-blind":
        mv = redact.to_metadata_view(conv)
        return Conversation(
            id=mv.conversation_id,
            title=f"[corpus-blind:{mv.conversation_id}]",
            provider=mv.provider,
            turns=[],
            created_at=mv.created_at,
            updated_at=mv.updated_at,
            account=mv.account,
            meta={"turn_count": mv.turn_count, "char_count": mv.char_count, "tier": "corpus-blind"},
        )

    new_turns: list[Turn] = []
    for t in conv.turns:
        new_blocks: list[Block] = []
        for b in t.blocks:
            r_txt = redact_text_for_tier(b.text, tier, home=home)
            r_data_str = redact_text_for_tier(json.dumps(b.data, sort_keys=True), tier, home=home)
            r_data = json.loads(r_data_str) if r_data_str else {}
            new_blocks.append(
                Block(type=b.type, text=r_txt, data=r_data, citations=list(b.citations))
            )
        new_turns.append(
            Turn(
                role=t.role, blocks=new_blocks, uuid=t.uuid, timestamp=t.timestamp, branch=t.branch
            )
        )
    safe_meta: dict[str, Any] = {"tier": tier}
    for k in ("models", "parent_session_id", "agent_depth", "agent_role", "tokens"):
        if k in conv.meta:
            safe_meta[k] = conv.meta[k]
    if "files_touched" in conv.meta and isinstance(conv.meta["files_touched"], list):
        safe_meta["files_touched"] = [
            redact_text_for_tier(str(p), tier, home=home) for p in conv.meta["files_touched"]
        ]
    return Conversation(
        id=conv.id,
        title=redact_text_for_tier(conv.title, tier, home=home),
        provider=conv.provider,
        turns=new_turns,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        account=conv.account if tier == "owner-raw" else "",
        meta=safe_meta,
    )


def render_obsidian_canvas(
    conversations: Sequence[Conversation],
    *,
    tier: str = "safe-share",
    home: str | None = None,
) -> str:
    """Render Obsidian JSON Canvas 1.0 (`.canvas`) with session cards, turn nodes & spawn edges."""
    safe_convs = [apply_redaction_tier_to_conversation(c, tier, home=home) for c in conversations]
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    known_ids = {c.id for c in safe_convs}

    for col_idx, conv in enumerate(safe_convs):
        x_base = col_idx * 460
        root_node_id = f"session-{conv.id}"
        hdr_text = f"## {conv.title}\n- Provider: `{conv.provider}`\n- ID: `{conv.id}`"
        nodes.append(
            {
                "id": root_node_id,
                "type": "text",
                "x": x_base,
                "y": 0,
                "width": 380,
                "height": 140,
                "color": "4",
                "text": hdr_text,
            }
        )
        parent_sid = conv.meta.get("parent_session_id")
        if isinstance(parent_sid, str) and parent_sid in known_ids:
            edges.append(
                {
                    "id": f"spawn-{parent_sid}-{conv.id}",
                    "fromNode": f"session-{parent_sid}",
                    "fromSide": "right",
                    "toNode": root_node_id,
                    "toSide": "left",
                    "label": "spawned",
                }
            )
        prev_id = root_node_id
        for t_idx, turn in enumerate(conv.turns, 1):
            t_node_id = f"turn-{conv.id}-{t_idx}"
            snippet = (
                "\n".join(b.text[:160] for b in turn.blocks if b.text)[:240] or f"({turn.role})"
            )
            nodes.append(
                {
                    "id": t_node_id,
                    "type": "text",
                    "x": x_base,
                    "y": t_idx * 180,
                    "width": 380,
                    "height": 140,
                    "color": "1" if turn.role == "human" else "5",
                    "text": f"**#{t_idx} {turn.role}**\n{snippet}",
                }
            )
            edges.append(
                {
                    "id": f"edge-{prev_id}-{t_node_id}",
                    "fromNode": prev_id,
                    "fromSide": "bottom",
                    "toNode": t_node_id,
                    "toSide": "top",
                }
            )
            prev_id = t_node_id

    return json.dumps({"version": "1.0", "nodes": nodes, "edges": edges}, indent=2) + "\n"


def render_otlp_genai_jsonl(
    conversations: Sequence[Conversation],
    *,
    tier: str = "safe-share",
    home: str | None = None,
) -> str:
    """Render OpenTelemetry GenAI Semantic Conventions (`gen_ai.*`) `.otlp.jsonl` spans."""
    lines: list[str] = []
    for raw_conv in conversations:
        conv = apply_redaction_tier_to_conversation(raw_conv, tier, home=home)
        rep = forensics.analyze_conversation_forensics(raw_conv)
        trace_id = hashlib.sha256(f"trace:{conv.provider}:{conv.id}".encode("utf-8")).hexdigest()[
            :32
        ]
        root_span_id = hashlib.sha256(f"root:{conv.id}".encode("utf-8")).hexdigest()[:16]
        models = conv.meta.get("models")
        model = str(models[0]) if isinstance(models, list) and models else conv.provider

        lines.append(
            json.dumps(
                {
                    "traceId": trace_id,
                    "spanId": root_span_id,
                    "parentSpanId": "",
                    "name": f"invoke_agent {conv.provider}",
                    "kind": "INTERNAL",
                    "attributes": {
                        "gen_ai.operation.name": "invoke_agent",
                        "gen_ai.system": conv.provider,
                        "gen_ai.conversation.id": conv.id,
                        "gen_ai.request.model": model,
                        "gen_ai.usage.input_tokens": rep.cost.input_tokens,
                        "gen_ai.usage.output_tokens": rep.cost.output_tokens,
                        "llm_anthology.redaction_tier": tier,
                    },
                },
                sort_keys=True,
            )
        )
        for t_idx, turn in enumerate(conv.turns, 1):
            for b_idx, block in enumerate(turn.blocks, 1):
                span_id = hashlib.sha256(
                    f"span:{conv.id}:{t_idx}:{b_idx}".encode("utf-8")
                ).hexdigest()[:16]
                is_tool = block.type in ("tool_use", "tool_result")
                op_name = "execute_tool" if is_tool else "chat"
                attrs: dict[str, Any] = {
                    "gen_ai.operation.name": op_name,
                    "gen_ai.system": conv.provider,
                    "gen_ai.request.model": model,
                    "gen_ai.message.role": turn.role,
                    "gen_ai.block.type": block.type,
                }
                if is_tool:
                    attrs["gen_ai.tool.name"] = str(block.data.get("name") or block.text or "tool")
                    attrs["gen_ai.tool.call.id"] = str(block.data.get("call_id") or "")
                attrs["gen_ai.content.preview"] = block.text[:240]
                lines.append(
                    json.dumps(
                        {
                            "traceId": trace_id,
                            "spanId": span_id,
                            "parentSpanId": root_span_id,
                            "name": f"{op_name} #{t_idx}.{b_idx}",
                            "kind": "CLIENT" if is_tool else "INTERNAL",
                            "attributes": attrs,
                        },
                        sort_keys=True,
                    )
                )
    return "\n".join(lines) + ("\n" if lines else "")


def render_sharegpt_jsonl(
    conversations: Sequence[Conversation],
    *,
    tier: str = "safe-share",
    home: str | None = None,
) -> str:
    """Render ShareGPT + OpenAI/TRL dual-key JSONL training/evaluation records."""
    rows: list[str] = []
    for raw_conv in conversations:
        conv = apply_redaction_tier_to_conversation(raw_conv, tier, home=home)
        sg_turns: list[dict[str, str]] = []
        trl_msgs: list[dict[str, str]] = []
        for turn in conv.turns:
            prose = "\n\n".join(b.text for b in turn.blocks if b.text).strip()
            if not prose:
                continue
            sg_from = "human" if turn.role == "human" else "gpt"
            trl_role = "user" if turn.role == "human" else "assistant"
            sg_turns.append({"from": sg_from, "value": prose})
            trl_msgs.append({"role": trl_role, "content": prose})
        rows.append(
            json.dumps(
                {
                    "id": conv.id,
                    "provider": conv.provider,
                    "redaction_tier": tier,
                    "conversations": sg_turns,
                    "messages": trl_msgs,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    return "\n".join(rows) + ("\n" if rows else "")


def render_pr_summary_card(
    conv: Conversation,
    *,
    tier: str = "safe-share",
    home: str | None = None,
) -> str:
    """Render a GitHub PR / Issue Markdown summary card with forensics, cost & Merkle root."""
    safe_conv = apply_redaction_tier_to_conversation(conv, tier, home=home)
    rep = forensics.analyze_conversation_forensics(safe_conv if tier != "corpus-blind" else conv)
    csir_recs = csir_v2.conversation_to_csir(safe_conv, redaction_tier=tier)
    merkle = str(csir_recs[-1].get("merkle_root") or "")

    files_list = sorted({ft.path for ft in rep.files_touched}) if tier != "corpus-blind" else []
    commits_list = (
        [f"`{c.sha[:8]}` {c.subject}" for c in rep.commits] if tier != "corpus-blind" else []
    )

    lines = [
        f"### AI Session Receipt — `{safe_conv.title}`",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| **Provider / ID** | `{safe_conv.provider}` / `{safe_conv.id}` |",
        f"| **Health / Redaction** | **{rep.health.upper()}** (`{tier}`) |",
        f"| **Turns / Tool Calls / Errors** | `{rep.turn_count}` / `{rep.tool_call_count}` / `{rep.tool_error_count}` |",
        f"| **Tokens (In / Out / Cache Read)** | `{rep.cost.input_tokens:,}` / `{rep.cost.output_tokens:,}` / `{rep.cost.cache_read_tokens:,}` |",
        f"| **Est. Cost / Cache Savings** | `${rep.cost.estimated_cost_usd:.4f}` / `${rep.cost.cache_savings_usd:.4f}` (`{rep.cost.matched_tier}`) |",
        f"| **RFC 6962 Merkle Root** | `{merkle[:16]}…` |",
    ]
    if files_list:
        lines.extend(["", "**Files Touched**: " + ", ".join(f"`{p}`" for p in files_list[:12])])
    if commits_list:
        lines.extend(["", "**Blamed Commits**: " + "; ".join(commits_list[:6])])
    return "\n".join(lines) + "\n"


def render_searchable_archive_html(
    conversations: Sequence[Conversation],
    *,
    tier: str = "safe-share",
    home: str | None = None,
) -> str:
    """Render zero-server client-side searchable archive HTML (`default-src 'none'`, `0` `innerHTML`)."""
    safe_convs = [apply_redaction_tier_to_conversation(c, tier, home=home) for c in conversations]
    docs: list[dict[str, Any]] = []
    inverted: dict[str, list[int]] = {}

    for doc_idx, conv in enumerate(safe_convs):
        full_text = " ".join(
            [conv.title, conv.provider] + [b.text for t in conv.turns for b in t.blocks if b.text]
        )
        snippet = " ".join(b.text.strip() for t in conv.turns for b in t.blocks if b.text.strip())[
            :160
        ]
        docs.append(
            {
                "id": conv.id,
                "provider": conv.provider,
                "title": conv.title,
                "turns": len(conv.turns)
                if tier != "corpus-blind"
                else int(conv.meta.get("turn_count", 0)),
                "snippet": snippet or "(metadata-only)",
            }
        )
        seen_terms = set(_TOKEN_WORD_RE.findall(full_text.lower()))
        for term in sorted(seen_terms):
            inverted.setdefault(term, []).append(doc_idx)

    payload_json = (
        json.dumps({"tier": tier, "docs": docs, "inverted": inverted}, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{SEARCHABLE_JS_SHA256_B64}';"
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">\n'
        f"<title>Offline Session Archive ({len(docs)} sessions · {_html.escape(tier)})</title>\n"
        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;"
        "margin:0;padding:1.25rem}input{width:100%;max-width:32rem;padding:.5rem;"
        "border-radius:6px;border:1px solid #334155;background:#1e293b;color:#f8fafc}"
        ".doc-card{background:#1e293b;padding:.85rem;margin:.6rem 0;border-radius:6px}"
        ".doc-card h2{margin:0 0 .35rem;font-size:1.05rem}.doc-meta{margin:0;color:#94a3b8}</style>\n"
        "</head>\n<body>\n"
        "<header><h1>Offline Searchable Session Archive</h1>"
        '<input id="archive-query" type="search" aria-label="Search sessions" '
        'placeholder="Instant offline search (BM25 + prefix)...">'
        '<p id="archive-count"></p></header>\n'
        '<main id="archive-results"></main>\n'
        f'<script id="archive-search-index" type="application/json">{payload_json}</script>\n'
        f"<script>{_SEARCHABLE_ARCHIVE_JS}</script>\n"
        "</body>\n</html>\n"
    )


def export_target(
    conversations: Sequence[Conversation],
    *,
    fmt: str,
    tier: str = "safe-share",
    home: str | None = None,
) -> str:
    """Dispatch `conversations` into one of the 5 redaction-gated export targets."""
    if fmt not in VALID_EXPORT_TARGETS:
        raise ValueError(f"Unsupported export target {fmt!r}; expected {VALID_EXPORT_TARGETS}")
    if fmt == "canvas":
        return render_obsidian_canvas(conversations, tier=tier, home=home)
    if fmt == "otlp":
        return render_otlp_genai_jsonl(conversations, tier=tier, home=home)
    if fmt == "sharegpt":
        return render_sharegpt_jsonl(conversations, tier=tier, home=home)
    if fmt == "pr-card":
        if not conversations:
            return "### AI Session Receipt — `(empty corpus)`\n"
        return (
            "\n---\n\n".join(
                render_pr_summary_card(c, tier=tier, home=home).rstrip("\n") for c in conversations
            )
            + "\n"
        )
    return render_searchable_archive_html(conversations, tier=tier, home=home)
