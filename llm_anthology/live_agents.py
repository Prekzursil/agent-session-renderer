"""16-Harness Live Agent Session Catalog, `.zst`/`.zstd` Reader, Replay & Safe Bundle Exporter.

Implements standalone cross-harness discovery, transcript/event normalization, multi-leg overlap
folding (`fold_leg_events`), evidence-backed status truth table, selector resolution, and
redacted-safe `UNIT-COMPLETE` bundle export across 17 live CLI/IDE agent families (21 total
sources alongside the 4 web exports):

`codex` (including `sessions/`, `archived_sessions/`, and `sessions_backup/` mirrors + `.jsonl` /
`.jsonl.zst`), `claude-code` (including `subagents/` + `ADV-P2-1` interrupted tool synthesis),
`grok` (including `subagents/` + allowlisted `unified.jsonl` status correlation),
`deepseek-harness` (`.jsonl.zstd` / `.jsonl.zst` / `.jsonl`), `antigravity-desktop`,
`antigravity-cli` (JSONL + wire-level Protobuf UTF-8 fallback), `cursor` (`state.vscdb` +
`agent-transcripts`), `opencode` & `cyberstrike` (v1 `session_message` + v2 `session`/`message`/
`part` SQLite), `copilot`, `gemini-cli`, `cline`, `aider` (`.aider.chat.history.md`),
`continue-dev`, `goose`, `hermes`, and `zcode`.

Zero network imports, zero live-store mutation, opt-in roots only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import html as _html
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

import zstandard

from llm_anthology import redact, sanitize, sqlite_readonly
from llm_anthology.ir import Block, Conversation, Turn

SUPPORTED_HARNESSES: tuple[str, ...] = (
    "codex",
    "claude-code",
    "grok",
    "deepseek-harness",
    "antigravity-desktop",
    "antigravity-cli",
    "cursor",
    "opencode",
    "cyberstrike",
    "copilot",
    "gemini-cli",
    "cline",
    "aider",
    "continue-dev",
    "goose",
    "hermes",
    "zcode",
)

VALID_STATUSES: frozenset[str] = frozenset(
    {"running", "active", "idle", "completed", "failed", "unknown"}
)

MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024  # 64 MB streaming decompression cap
_UNSAFE_TERM_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_WIN_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
    }
)
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")

_REPLAY_HTML_JS = """(function(){
  const filter = document.getElementById("ev-filter");
  if (filter) {
    filter.addEventListener("input", function() {
      const q = filter.value.toLowerCase();
      const rows = document.querySelectorAll(".ev-row");
      for (const r of rows) {
        const txt = (r.textContent || "").toLowerCase();
        r.hidden = q !== "" && txt.indexOf(q) === -1;
      }
    });
  }
})();"""

_REPLAY_HTML_JS_SHA256 = hashlib.sha256(_REPLAY_HTML_JS.encode("utf-8")).digest()
_REPLAY_HTML_CSP_HASH = __import__("base64").b64encode(_REPLAY_HTML_JS_SHA256).decode("ascii")


class SelectorNotFoundError(LookupError):
    """Raised when no catalogued agent session matches a selector."""


class AmbiguousSelectorError(LookupError):
    """Raised when a selector matches two or more distinct agent sessions."""

    def __init__(self, selector: str, candidates: Sequence[AgentSummary]) -> None:
        self.selector = selector
        self.candidates = list(candidates)
        desc = ", ".join(f"{c.provider}:{c.id} ({c.name})" for c in self.candidates)
        super().__init__(f"Ambiguous selector {selector!r}; candidates: {desc}")


@dataclass(frozen=True)
class TranscriptLeg:
    """One physical transcript source leg contributing to a logical agent session."""

    provider: str
    session_id: str
    path: str
    compressed: bool
    ordinal: int
    updated_at_ms: int | None = None


@dataclass(frozen=True)
class ReplayEvent:
    """Provider-neutral chronological event preserving tool transitions and cadence."""

    seq: int
    kind: str
    role: str
    label: str
    payload: str
    timestamp_ms: int | None = None
    call_id: str = ""
    status: str = ""
    event_id: str = ""


@dataclass(frozen=True)
class AgentSummary:
    """Bounded catalog metadata for one root or subagent run."""

    provider: str
    id: str
    session_id: str
    name: str
    title: str
    role: str = "primary"
    parent_id: str | None = None
    workflow_id: str | None = None
    aliases: tuple[str, ...] = ()
    status: str = "unknown"
    status_basis: str = "no_terminal_or_activity_signal"
    created_at_ms: int | None = None
    updated_at_ms: int | None = None
    duration_ms: int | None = None
    tool_count: int = 0
    model: str = ""
    cwd: str = ""
    has_transcript: bool = True
    has_final_output: bool = False
    source_path: str = ""


@dataclass
class AgentDetail:
    """Full selected agent record combining catalog summary, IR conversation, and replay events."""

    summary: AgentSummary
    conversation: Conversation
    replay_events: list[ReplayEvent] = field(default_factory=list)
    legs: list[TranscriptLeg] = field(default_factory=list)
    final_output: str = ""
    final_output_source: str = "transcript"
    parent_output_disagreement: bool = False
    divergent_events: int = 0


def sanitize_terminal_text(text: str) -> str:
    """Strip unsafe C0/C1/ESC/BEL and bidi control characters from untrusted transcript text."""
    cleaned = _UNSAFE_TERM_CTRL_RE.sub("", text)
    return sanitize.sanitize_for_copy(cleaned)


def parse_timestamp_ms(raw: Any) -> int | None:
    """Normalize ISO-8601 strings or epoch seconds/milliseconds into integer milliseconds."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        return int(val * 1000) if val < 10_000_000_000 else int(val)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s.isdigit():
            return parse_timestamp_ms(int(s))
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    return None


def ms_to_iso(ts_ms: int | None) -> str:
    """Format epoch milliseconds as UTC ISO-8601 string, or '' when absent."""
    if ts_ms is None:
        return ""
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_jsonl_records(
    path: Path, *, max_decompressed_bytes: int = MAX_DECOMPRESSED_BYTES
) -> list[dict[str, Any]]:
    """Stream-read `.jsonl`, `.jsonl.zst` (Codex), or `.jsonl.zstd` (DeepSeek Harness) safely."""
    name_low = path.name.lower()
    is_zstd = name_low.endswith(".zst") or name_low.endswith(".zstd")
    raw_text: str
    if is_zstd:
        dctx = zstandard.ZstdDecompressor()
        chunks: list[bytes] = []
        total = 0
        with path.open("rb") as fh, dctx.stream_reader(fh) as reader:
            while True:
                piece = reader.read(65536)
                if not piece:
                    break
                total += len(piece)
                if total > max_decompressed_bytes:
                    raise ValueError(
                        f"Decompressed zstd stream exceeds {max_decompressed_bytes} byte cap"
                    )
                chunks.append(piece)
        raw_text = b"".join(chunks).decode("utf-8", errors="replace")
    else:
        if path.stat().st_size > max_decompressed_bytes:
            raise ValueError(f"Plain JSONL exceeds {max_decompressed_bytes} byte cap")
        raw_text = path.read_text(encoding="utf-8", errors="replace")

    records: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            parsed = json.loads(s)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def extract_protobuf_utf8_strings(raw_bytes: bytes, *, min_len: int = 4) -> list[str]:
    """Pure-stdlib wire-level length-delimited (wire type 2) UTF-8 extractor for `.pb` steps."""
    found: list[str] = []
    idx = 0
    limit = len(raw_bytes)
    while idx < limit:
        tag_byte = raw_bytes[idx]
        idx += 1
        wire_type = tag_byte & 0x07
        if wire_type == 0:
            while idx < limit and (raw_bytes[idx] & 0x80) != 0:
                idx += 1
            idx += 1
        elif wire_type == 1:
            idx += 8
        elif wire_type == 5:
            idx += 4
        elif wire_type == 2:
            length, idx = _decode_varint_len(raw_bytes, idx, limit)
            if length < 0 or idx + length > limit:
                break
            chunk = raw_bytes[idx : idx + length]
            idx += length
            try:
                decoded = chunk.decode("utf-8")
            except UnicodeDecodeError:
                continue
            printable = sum(1 for ch in decoded if ch.isprintable() or ch in "\n\t")
            if len(decoded) >= min_len and printable == len(decoded):
                found.append(decoded.strip())
        else:
            break
    return [s for s in found if s]


def _decode_varint_len(raw_bytes: bytes, idx: int, limit: int) -> tuple[int, int]:
    length = 0
    shift = 0
    while idx < limit:
        b = raw_bytes[idx]
        idx += 1
        length |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return length, idx
        shift += 7
    return -1, idx


def compute_agent_status(
    *,
    explicit_terminal: str | None = None,
    pid_alive_correlated: bool = False,
    last_activity_ms: int | None = None,
    now_ms: int | None = None,
    active_window_ms: int = 120_000,
    has_persistent_lock: bool = False,
    detector_failed: bool = False,
) -> tuple[str, str]:
    """Evidence-backed status truth table (`ai-sessions-render-on3`).

    A persistent lock file alone NEVER yields `running`. Explicit terminal records win.
    """
    if explicit_terminal in ("completed", "succeeded", "done", "ok"):
        return "completed", "explicit_terminal_completed"
    if explicit_terminal in ("failed", "error", "aborted", "cancelled"):
        return "failed", f"explicit_terminal_{explicit_terminal}"
    if detector_failed:
        return "unknown", "detector_error_unknown"

    ref_now = (
        now_ms if now_ms is not None else int(datetime.now(tz=timezone.utc).timestamp() * 1000)
    )
    is_fresh = last_activity_ms is not None and (ref_now - last_activity_ms) <= active_window_ms
    if pid_alive_correlated and is_fresh:
        return "running", "correlated_live_pid_and_fresh_activity"
    if is_fresh:
        basis = (
            "fresh_activity_lock_ignored" if has_persistent_lock else "fresh_transcript_activity"
        )
        return "active", basis
    if last_activity_ms is not None:
        basis = "stale_activity_lock_ignored" if has_persistent_lock else "bounded_idle_activity"
        return "idle", basis
    return "unknown", "lock_only_insufficient" if has_persistent_lock else "no_activity_evidence"


def _event_fold_key(ev: ReplayEvent) -> str:
    if ev.event_id:
        return f"id:{ev.event_id}"
    digest = hashlib.sha256(
        f"{ev.kind}|{ev.timestamp_ms}|{ev.call_id}|{ev.role}|{ev.payload}".encode("utf-8")
    ).hexdigest()[:16]
    return f"fp:{digest}"


def fold_leg_events(leg_events: Sequence[Sequence[ReplayEvent]]) -> tuple[list[ReplayEvent], int]:
    """Fold multi-leg resumed rollouts without omitting leg 0 or duplicating overlapping prefixes."""
    if not leg_events:
        return [], 0
    merged: list[ReplayEvent] = []
    index_by_key: dict[str, int] = {}
    divergences = 0

    for leg in leg_events:
        for ev in leg:
            key = _event_fold_key(ev)
            existing_idx = index_by_key.get(key)
            if existing_idx is None:
                index_by_key[key] = len(merged)
                merged.append(ev)
            else:
                prev = merged[existing_idx]
                if prev.payload != ev.payload:
                    divergences += 1
                    if len(ev.payload) > len(prev.payload):
                        merged[existing_idx] = ev

    resequenced = [
        ReplayEvent(
            seq=i + 1,
            kind=e.kind,
            role=e.role,
            label=e.label,
            payload=e.payload,
            timestamp_ms=e.timestamp_ms,
            call_id=e.call_id,
            status=e.status,
            event_id=e.event_id,
        )
        for i, e in enumerate(merged)
    ]
    return resequenced, divergences


def _synthesize_interrupted_tool_results(turns: list[Turn]) -> list[Turn]:
    """`ADV-P2-1`: Ensure every `tool_use` block without a matching `tool_result` gets an explicit
    synthetic interrupted result block so `tool_call == tool_result` invariants hold.
    """
    pending_calls: list[tuple[str, str]] = []
    seen_results: set[str] = set()
    for t in turns:
        for b in t.blocks:
            cid = str(b.data.get("call_id") or b.data.get("id") or "")
            if b.type == "tool_use" and cid:
                pending_calls.append((cid, b.text or str(b.data.get("name") or "tool")))
            elif b.type == "tool_result" and cid:
                seen_results.add(cid)

    missing = [(cid, label) for cid, label in pending_calls if cid not in seen_results]
    if not missing:
        return turns
    synth_blocks = [
        Block(
            type="tool_result",
            text=f"[interrupted — no tool_result recorded for {label}]",
            data={"call_id": cid, "synthetic_interrupted": True, "is_error": True},
        )
        for cid, label in missing
    ]
    out = list(turns)
    out.append(Turn(role="assistant", blocks=synth_blocks))
    return out


def _normalize_generic_jsonl_session(
    provider: str, session_id: str, records: Sequence[Mapping[str, Any]], source_path: str
) -> tuple[Conversation, list[ReplayEvent], str | None, str]:
    """Normalize heterogeneous JSONL records (Codex, Claude Code, DSH, Gemini CLI, etc.) to IR."""
    turns: list[Turn] = []
    events: list[ReplayEvent] = []
    terminal_state: str | None = None
    model = ""
    title = ""
    parent_id: str | None = None

    for idx, rec in enumerate(records, 1):
        rtype = str(rec.get("type") or rec.get("record_type") or rec.get("kind") or "")
        if not model and isinstance(rec.get("model"), str):
            model = str(rec["model"])
        if rtype in ("session_meta", "session_header"):
            raw_pl = rec.get("payload")
            payload = raw_pl if isinstance(raw_pl, dict) else rec
            title = str(payload.get("title") or title)
            raw_parent = payload.get("parent_session_id") or payload.get("parent_id")
            if isinstance(raw_parent, str) and raw_parent:
                parent_id = raw_parent
            if isinstance(payload.get("model"), str) and not model:
                model = str(payload["model"])
            continue
        if rtype in ("session_end", "result", "turn_complete"):
            st = str(rec.get("status") or "completed").lower()
            terminal_state = st
            continue

        role_raw = str(rec.get("role") or rec.get("sender") or "")
        msg = rec.get("message")
        if isinstance(msg, dict):
            role_raw = str(msg.get("role") or role_raw)
            if isinstance(msg.get("model"), str) and not model:
                model = str(msg["model"])
            content = msg.get("content")
        else:
            content = rec.get("content") if "content" in rec else rec.get("text")

        ts_raw = rec.get("timestamp") or rec.get("created_at") or rec.get("ts")
        ts_ms = parse_timestamp_ms(ts_raw)
        ts_iso = ms_to_iso(ts_ms)
        ev_id = str(rec.get("uuid") or rec.get("id") or "")

        blocks = _extract_blocks_from_record(rtype, role_raw, content, rec)
        if not blocks:
            continue
        norm_role = "human" if role_raw in ("user", "human") else "assistant"
        if not title and norm_role == "human":
            first_txt = next((b.text for b in blocks if b.text.strip()), "")
            title = first_txt.splitlines()[0][:80] if first_txt else ""
        turns.append(Turn(role=norm_role, blocks=blocks, uuid=ev_id, timestamp=ts_iso))
        for b in blocks:
            events.append(
                ReplayEvent(
                    seq=len(events) + 1,
                    kind=b.type,
                    role=norm_role,
                    label=b.type if b.type != "text" else norm_role,
                    payload=b.text or json.dumps(b.data, sort_keys=True),
                    timestamp_ms=ts_ms,
                    call_id=str(b.data.get("call_id") or ""),
                    event_id=f"{ev_id}:{idx}:{b.type}" if ev_id else "",
                )
            )

    turns = _synthesize_interrupted_tool_results(turns)
    created_iso = turns[0].timestamp if turns else ""
    updated_iso = turns[-1].timestamp if turns else ""
    meta: dict[str, Any] = {"source_path": source_path}
    if model:
        meta["models"] = [model]
    if parent_id:
        meta["parent_session_id"] = parent_id
    conv = Conversation(
        id=session_id,
        title=title or f"{provider} {session_id}",
        provider=provider,
        turns=turns,
        created_at=created_iso,
        updated_at=updated_iso,
        meta=meta,
    )
    return conv, events, terminal_state, model


def _extract_blocks_from_record(
    rtype: str, role_raw: str, content: Any, rec: Mapping[str, Any]
) -> list[Block]:
    blocks: list[Block] = []
    if rtype in ("function_call", "tool_call", "tool_use"):
        name = str(rec.get("name") or rec.get("tool") or "tool")
        cid = str(rec.get("call_id") or rec.get("id") or "")
        args = rec.get("arguments") or rec.get("input") or rec.get("data") or {}
        return [
            Block(type="tool_use", text=name, data={"name": name, "call_id": cid, "input": args})
        ]
    if rtype in ("function_call_output", "tool_result"):
        cid = str(rec.get("call_id") or rec.get("tool_use_id") or rec.get("id") or "")
        out = str(rec.get("output") or content or "")
        return [Block(type="tool_result", text=out, data={"call_id": cid})]

    # Reasoning / thinking fields (including DeepSeek / GLM `reasoning_content`)
    rc = rec.get("reasoning_content")
    if isinstance(rc, str) and rc.strip():
        blocks.append(Block(type="thinking", text=rc))

    if isinstance(content, str) and content.strip():
        btype = "thinking" if rtype == "thinking" else "text"
        blocks.append(Block(type=btype, text=content))
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, str) and item.strip():
                blocks.append(Block(type="text", text=item))
            elif isinstance(item, dict):
                itype = str(item.get("type") or "text")
                if itype in ("text", "input_text", "output_text"):
                    txt = str(item.get("text") or "")
                    if txt:
                        blocks.append(Block(type="text", text=txt))
                elif itype == "thinking":
                    blocks.append(
                        Block(
                            type="thinking",
                            text=str(item.get("thinking") or item.get("text") or ""),
                        )
                    )
                elif itype == "tool_use":
                    nm = str(item.get("name") or "tool")
                    cid = str(item.get("id") or "")
                    blocks.append(
                        Block(
                            type="tool_use",
                            text=nm,
                            data={"name": nm, "call_id": cid, "input": item.get("input") or {}},
                        )
                    )
                elif itype == "tool_result":
                    cid = str(item.get("tool_use_id") or item.get("call_id") or "")
                    blocks.append(
                        Block(
                            type="tool_result",
                            text=str(item.get("content") or ""),
                            data={"call_id": cid, "is_error": bool(item.get("is_error"))},
                        )
                    )
    del role_raw
    return blocks


def parse_aider_markdown(path: Path) -> Conversation:
    """Parse Aider `.aider.chat.history.md` into an `llm_anthology.ir.Conversation`."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    turns: list[Turn] = []
    cur_role = "assistant"
    cur_lines: list[str] = []

    def _flush() -> None:
        body = "\n".join(cur_lines).strip()
        if body:
            turns.append(Turn(role=cur_role, blocks=[Block(type="text", text=body)]))
        cur_lines.clear()

    for line in raw.splitlines():
        if line.startswith("#### "):
            _flush()
            cur_role = "human"
            cur_lines.append(line[5:])
        elif line.startswith("> ") and cur_role == "human":
            cur_lines.append(line[2:])
        else:
            if cur_role == "human" and cur_lines and line.strip() == "":
                _flush()
                cur_role = "assistant"
            else:
                cur_lines.append(line)
    _flush()
    title = turns[0].blocks[0].text.splitlines()[0][:80] if turns else path.stem
    return Conversation(
        id=f"aider-{path.parent.name or path.stem}",
        title=title,
        provider="aider",
        turns=turns,
        meta={"source_path": str(path)},
    )


def load_opencode_or_cyberstrike_sqlite(
    db_path: Path, *, provider: str = "opencode"
) -> list[Conversation]:
    """Read OpenCode v1/v2 or CyberStrike 2.0 SQLite DBs zero-lock via `sqlite_readonly`."""
    tables = set(sqlite_readonly.list_safe_tables(db_path))
    conversations: list[Conversation] = []
    if {"session", "message"}.issubset(tables):
        sessions = sqlite_readonly.query_readonly_sqlite(
            db_path, "SELECT id, title FROM session ORDER BY id"
        )
        has_part = "part" in tables
        for srow in sessions:
            sid = str(srow.get("id") or "")
            msgs = sqlite_readonly.query_readonly_sqlite(
                db_path,
                "SELECT id, data FROM message WHERE session_id = ? ORDER BY id",
                (sid,),
            )
            turns: list[Turn] = []
            for mrow in msgs:
                mid = str(mrow.get("id") or "")
                mdata = _safe_json_obj(mrow.get("data"))
                role = "human" if mdata.get("role") in ("user", "human") else "assistant"
                blocks: list[Block] = []
                if has_part:
                    parts = sqlite_readonly.query_readonly_sqlite(
                        db_path,
                        "SELECT data FROM part WHERE message_id = ? ORDER BY id",
                        (mid,),
                    )
                    for prow in parts:
                        pdata = _safe_json_obj(prow.get("data"))
                        ptype = str(pdata.get("type") or "text")
                        txt = str(pdata.get("text") or pdata.get("content") or "")
                        if ptype in ("tool", "tool_use", "tool-invocation"):
                            blocks.append(
                                Block(
                                    type="tool_use",
                                    text=str(pdata.get("tool") or pdata.get("name") or "tool"),
                                    data=pdata,
                                )
                            )
                        elif txt:
                            btype = "thinking" if ptype in ("reasoning", "thinking") else "text"
                            blocks.append(Block(type=btype, text=txt))
                if not blocks and isinstance(mdata.get("content"), str) and mdata["content"]:
                    blocks.append(Block(type="text", text=str(mdata["content"])))
                if blocks:
                    turns.append(Turn(role=role, blocks=blocks, uuid=mid))
            conversations.append(
                Conversation(
                    id=sid,
                    title=str(srow.get("title") or f"{provider} {sid}"),
                    provider=provider,
                    turns=turns,
                    meta={"source_path": str(db_path)},
                )
            )
    elif "session_message" in tables:
        rows = sqlite_readonly.query_readonly_sqlite(
            db_path,
            "SELECT session_id, role, content FROM session_message ORDER BY rowid",
        )
        grouped: dict[str, list[Turn]] = {}
        for r in rows:
            sid = str(r.get("session_id") or "default")
            role = "human" if str(r.get("role")) in ("user", "human") else "assistant"
            grouped.setdefault(sid, []).append(
                Turn(role=role, blocks=[Block(type="text", text=str(r.get("content") or ""))])
            )
        for sid, tlist in grouped.items():
            conversations.append(
                Conversation(
                    id=sid,
                    title=f"{provider} {sid}",
                    provider=provider,
                    turns=tlist,
                    meta={"source_path": str(db_path)},
                )
            )
    return conversations


def load_cursor_vscdb(db_path: Path) -> list[Conversation]:
    """Read Cursor `state.vscdb` (`ItemTable` / `cursorDiskKV`) zero-lock via `sqlite_readonly`."""
    tables = set(sqlite_readonly.list_safe_tables(db_path))
    convs: list[Conversation] = []
    for tbl in ("cursorDiskKV", "ItemTable"):
        if tbl not in tables:
            continue
        rows = sqlite_readonly.query_readonly_sqlite(
            db_path,
            f"SELECT key, value FROM {tbl} WHERE key LIKE 'composerData:%' OR key LIKE '%chatdata%'",
        )
        for r in rows:
            key = str(r.get("key") or "")
            obj = _safe_json_obj(r.get("value"))
            bubbles = obj.get("conversation") or obj.get("tabs") or []
            turns: list[Turn] = []
            if isinstance(bubbles, list):
                for b in bubbles:
                    if not isinstance(b, dict):
                        continue
                    txt = str(b.get("text") or b.get("rawText") or "")
                    if not txt:
                        continue
                    btype_num = b.get("type")
                    role = "human" if (btype_num == 1 or b.get("role") == "user") else "assistant"
                    turns.append(Turn(role=role, blocks=[Block(type="text", text=txt)]))
            if turns:
                cid = key.split(":", 1)[-1] or key
                convs.append(
                    Conversation(
                        id=cid,
                        title=str(obj.get("name") or turns[0].blocks[0].text[:60]),
                        provider="cursor",
                        turns=turns,
                        meta={"source_path": str(db_path)},
                    )
                )
    return convs


def _safe_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return dict(raw) if isinstance(raw, dict) else {}


def discover_wsl_provider_roots(wsl_mount_root: str | Path) -> dict[str, list[Path]]:
    """Discover opt-in coding-agent session directories inside `<wsl_mount_root>/<distro>/home/*`."""
    base = Path(wsl_mount_root)
    discovered: dict[str, list[Path]] = {}
    if not base.is_dir() or base.is_symlink():
        return discovered
    mapping: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("codex", (".codex",)),
        ("claude-code", (".claude", "projects")),
        ("opencode", (".local", "share", "opencode")),
        ("cyberstrike", (".local", "share", "cyberstrike")),
        ("gemini-cli", (".gemini", "tmp")),
        ("goose", (".local", "share", "goose", "sessions")),
        ("hermes", (".hermes", "sessions")),
    )
    for distro in sorted(base.iterdir()):
        home_dir = distro / "home"
        if distro.is_symlink() or not home_dir.is_dir():
            continue
        for user_dir in sorted(home_dir.iterdir()):
            if user_dir.is_symlink() or not user_dir.is_dir():
                continue
            for provider, rel_parts in mapping:
                candidate = user_dir.joinpath(*rel_parts)
                if candidate.exists() and not candidate.is_symlink():
                    discovered.setdefault(provider, []).append(candidate)
    return discovered


def _collect_codex_files(codex_root: Path) -> list[Path]:
    """Enumerate Codex `sessions/`, `archived_sessions/`, and CSM `sessions_backup/` mirrors."""
    if codex_root.is_file() and not codex_root.is_symlink():
        return [codex_root]
    subdirs = [
        codex_root / "sessions",
        codex_root / "archived_sessions",
        codex_root / "sessions_backup",
    ]
    roots = [d for d in subdirs if d.is_dir()] or ([codex_root] if codex_root.is_dir() else [])
    by_stem: dict[str, Path] = {}
    for r in roots:
        for p in sorted(r.rglob("rollout-*")):
            if p.is_symlink() or not p.is_file():
                continue
            low = p.name.lower()
            if not (low.endswith(".jsonl") or low.endswith(".jsonl.zst")):
                continue
            logical_key = str(p.with_suffix("")) if low.endswith(".zst") else str(p)
            # Prefer plain .jsonl over compressed .jsonl.zst twin for identical stem
            if logical_key not in by_stem or low.endswith(".jsonl"):
                by_stem[logical_key] = p
    return sorted(by_stem.values())


def _read_grok_allowlisted_pid_set(grok_root: Path, freshness_Floor_ms: int) -> set[str]:
    """Read bounded tail of `<grok_root>/logs/unified.jsonl`, allowlisting only session_id/pid."""
    log_file = grok_root / "logs" / "unified.jsonl"
    active_sessions: set[str] = set()
    if not log_file.is_file() or log_file.is_symlink():
        return active_sessions
    raw = log_file.read_bytes()[-65536:].decode("utf-8", errors="replace")
    for line in raw.splitlines():
        obj = _safe_json_obj(line)
        ctx = obj.get("ctx")
        if not isinstance(ctx, dict):
            continue
        sid = ctx.get("session_id")
        pid = ctx.get("pid") or obj.get("pid")
        ts_ms = parse_timestamp_ms(obj.get("timestamp"))
        if (
            isinstance(sid, str)
            and sid
            and isinstance(pid, int)
            and pid > 0
            and ts_ms is not None
            and ts_ms >= freshness_Floor_ms
        ):
            active_sessions.add(sid)
    return active_sessions


def _catalog_grok_root(grok_root: Path, now_ms: int) -> list[AgentDetail]:
    details: list[AgentDetail] = []
    if not grok_root.is_dir():
        return details
    fresh_pids = _read_grok_allowlisted_pid_set(grok_root, now_ms - 120_000)
    parent_outputs: dict[str, tuple[str, str, dict[str, Any]]] = {}

    session_dirs = [
        p
        for p in sorted(grok_root.rglob("*"))
        if p.is_dir()
        and not p.is_symlink()
        and ((p / "summary.json").is_file() or (p / "updates.jsonl").is_file())
    ]
    for sdir in session_dirs:
        sub_root = sdir / "subagents"
        if sub_root.is_dir():
            for child_dir in sorted(sub_root.iterdir()):
                if not child_dir.is_dir():
                    continue
                meta = _safe_json_obj(
                    (child_dir / "meta.json").read_text(encoding="utf-8")
                    if (child_dir / "meta.json").is_file()
                    else "{}"
                )
                out_obj = _safe_json_obj(
                    (child_dir / "output.json").read_text(encoding="utf-8")
                    if (child_dir / "output.json").is_file()
                    else "{}"
                )
                parent_outputs[child_dir.name] = (
                    sdir.name,
                    str(out_obj.get("result") or out_obj.get("output") or ""),
                    meta,
                )

    seen_ids: set[str] = set()
    for sdir in session_dirs:
        sid = sdir.name
        seen_ids.add(sid)
        summary_obj = _safe_json_obj(
            (sdir / "summary.json").read_text(encoding="utf-8")
            if (sdir / "summary.json").is_file()
            else "{}"
        )
        upd_path = sdir / "updates.jsonl"
        recs = read_jsonl_records(upd_path) if upd_path.is_file() else []
        conv, events, term, model = _normalize_generic_jsonl_session("grok", sid, recs, str(sdir))
        parent_info = parent_outputs.get(sid)
        parent_id = parent_info[0] if parent_info else None
        p_out = parent_info[1] if parent_info else ""
        p_meta = parent_info[2] if parent_info else {}
        explicit_st = (
            str(p_meta.get("status") or summary_obj.get("status") or term or "").lower() or None
        )
        mtime_ms = int(sdir.stat().st_mtime * 1000)
        has_lock = (sdir / ".lock").exists()
        st, basis = compute_agent_status(
            explicit_terminal=explicit_st,
            pid_alive_correlated=(sid in fresh_pids),
            last_activity_ms=mtime_ms,
            now_ms=now_ms,
            has_persistent_lock=has_lock,
        )
        t_final = _extract_final_assistant_text(conv)
        final_out = t_final or p_out
        disagree = bool(t_final and p_out and t_final.strip() != p_out.strip())
        name = str(p_meta.get("name") or summary_obj.get("title") or conv.title or sid)
        tool_cnt = sum(1 for e in events if e.kind == "tool_use") or int(
            p_meta.get("tool_count") or 0
        )
        summ = AgentSummary(
            provider="grok",
            id=sid,
            session_id=sid,
            name=name,
            title=conv.title,
            role=str(p_meta.get("role") or ("subagent" if parent_id else "primary")),
            parent_id=parent_id,
            aliases=(name,) if name != sid else (),
            status=st,
            status_basis=basis,
            created_at_ms=parse_timestamp_ms(conv.created_at),
            updated_at_ms=mtime_ms,
            duration_ms=(
                int(p_meta["duration_ms"]) if isinstance(p_meta.get("duration_ms"), int) else None
            ),
            tool_count=tool_cnt,
            model=model,
            has_transcript=bool(recs),
            has_final_output=bool(final_out),
            source_path=str(sdir),
        )
        details.append(
            AgentDetail(
                summary=summ,
                conversation=conv,
                replay_events=events,
                legs=[TranscriptLeg("grok", sid, str(sdir), False, 0, mtime_ms)],
                final_output=final_out,
                final_output_source="transcript"
                if t_final
                else ("parent_output" if p_out else "none"),
                parent_output_disagreement=disagree,
            )
        )

    # Orphan child records where child directory was pruned but parent `output.json` survived
    for cid, (pid, p_out, p_meta) in sorted(parent_outputs.items()):
        if cid in seen_ids:
            continue
        name = str(p_meta.get("name") or cid)
        st, basis = compute_agent_status(
            explicit_terminal=str(p_meta.get("status") or "completed").lower(),
            now_ms=now_ms,
        )
        conv = Conversation(
            id=cid,
            title=name,
            provider="grok",
            turns=[Turn(role="assistant", blocks=[Block(type="text", text=p_out)])]
            if p_out
            else [],
        )
        summ = AgentSummary(
            provider="grok",
            id=cid,
            session_id=cid,
            name=name,
            title=name,
            role="subagent",
            parent_id=pid,
            aliases=(name,),
            status=st,
            status_basis=basis,
            duration_ms=(
                int(p_meta["duration_ms"]) if isinstance(p_meta.get("duration_ms"), int) else None
            ),
            tool_count=int(p_meta.get("tool_count") or 0),
            has_transcript=False,
            has_final_output=bool(p_out),
            source_path="",
        )
        details.append(
            AgentDetail(
                summary=summ,
                conversation=conv,
                replay_events=[],
                legs=[],
                final_output=p_out,
                final_output_source="parent_output",
            )
        )
    return details


def _extract_final_assistant_text(conv: Conversation) -> str:
    for turn in reversed(conv.turns):
        if turn.role == "assistant":
            texts = [b.text.strip() for b in turn.blocks if b.type == "text" and b.text.strip()]
            if texts:
                return "\n\n".join(texts)
    return ""


def _catalog_codex_root(codex_root: Path, now_ms: int) -> list[AgentDetail]:
    files = _collect_codex_files(codex_root)
    grouped: dict[str, list[tuple[Path, list[dict[str, Any]]]]] = {}
    for fpath in files:
        recs = read_jsonl_records(fpath)
        sid = fpath.stem.replace(".jsonl", "")
        for r in recs[:5]:
            if r.get("type") == "session_meta":
                pl = r.get("payload")
                if isinstance(pl, dict) and isinstance(pl.get("id"), str) and pl["id"]:
                    sid = pl["id"]
                    break
        grouped.setdefault(sid, []).append((fpath, recs))

    details: list[AgentDetail] = []
    for sid, legs_raw in sorted(grouped.items()):
        leg_objs: list[TranscriptLeg] = []
        leg_event_lists: list[list[ReplayEvent]] = []
        all_turns: list[Turn] = []
        term_state: str | None = None
        model = ""
        title = ""
        parent_id: str | None = None
        latest_mtime = 0

        for ordinal, (fpath, recs) in enumerate(legs_raw):
            mtime_ms = int(fpath.stat().st_mtime * 1000)
            latest_mtime = max(latest_mtime, mtime_ms)
            is_comp = fpath.name.lower().endswith((".zst", ".zstd"))
            leg_objs.append(TranscriptLeg("codex", sid, str(fpath), is_comp, ordinal, mtime_ms))
            conv_leg, ev_leg, term_leg, model_leg = _normalize_generic_jsonl_session(
                "codex", sid, recs, str(fpath)
            )
            leg_event_lists.append(ev_leg)
            if not all_turns:
                all_turns.extend(conv_leg.turns)
            else:
                existing_uuids = {t.uuid for t in all_turns if t.uuid}
                for t in conv_leg.turns:
                    if not t.uuid or t.uuid not in existing_uuids:
                        all_turns.append(t)
            term_state = term_leg or term_state
            model = model or model_leg
            title = title or conv_leg.title
            raw_p = conv_leg.meta.get("parent_session_id")
            if isinstance(raw_p, str) and raw_p:
                parent_id = raw_p

        folded_events, div_count = fold_leg_events(leg_event_lists)
        conv = Conversation(
            id=sid,
            title=title or f"codex {sid}",
            provider="codex",
            turns=all_turns,
            created_at=all_turns[0].timestamp if all_turns else "",
            updated_at=all_turns[-1].timestamp if all_turns else "",
            meta={"source_path": leg_objs[0].path, "parent_session_id": parent_id},
        )
        st, basis = compute_agent_status(
            explicit_terminal=term_state,
            last_activity_ms=latest_mtime or None,
            now_ms=now_ms,
        )
        final_out = _extract_final_assistant_text(conv)
        summ = AgentSummary(
            provider="codex",
            id=sid,
            session_id=sid,
            name=conv.title,
            title=conv.title,
            role="subagent" if parent_id else "primary",
            parent_id=parent_id,
            status=st,
            status_basis=basis,
            created_at_ms=parse_timestamp_ms(conv.created_at),
            updated_at_ms=latest_mtime or None,
            tool_count=sum(1 for e in folded_events if e.kind == "tool_use"),
            model=model,
            has_transcript=True,
            has_final_output=bool(final_out),
            source_path=leg_objs[0].path,
        )
        details.append(
            AgentDetail(
                summary=summ,
                conversation=conv,
                replay_events=folded_events,
                legs=leg_objs,
                final_output=final_out,
                divergent_events=div_count,
            )
        )
    return details


def _catalog_generic_provider_root(provider: str, root: Path, now_ms: int) -> list[AgentDetail]:
    """Catalog any JSONL / `.zst` / `.zstd` / `.pb` / `.md` / SQLite harness root."""
    details: list[AgentDetail] = []
    if not root.exists() or root.is_symlink():
        return details
    files = (
        [root]
        if root.is_file()
        else sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
    )
    for fpath in files:
        low = fpath.name.lower()
        mtime_ms = int(fpath.stat().st_mtime * 1000)
        if low.endswith((".db", ".sqlite", ".sqlite3", ".vscdb")):
            convs = (
                load_cursor_vscdb(fpath)
                if provider == "cursor" or low.endswith(".vscdb")
                else load_opencode_or_cyberstrike_sqlite(fpath, provider=provider)
            )
            for conv in convs:
                details.append(_conversation_to_detail(provider, conv, fpath, mtime_ms, now_ms))
        elif low.endswith(".aider.chat.history.md") or (
            provider == "aider" and low.endswith(".md")
        ):
            conv = parse_aider_markdown(fpath)
            details.append(_conversation_to_detail("aider", conv, fpath, mtime_ms, now_ms))
        elif low.endswith(".pb"):
            strs = extract_protobuf_utf8_strings(fpath.read_bytes())
            turns = (
                [Turn(role="assistant", blocks=[Block(type="text", text="\n".join(strs))])]
                if strs
                else []
            )
            conv = Conversation(
                id=fpath.stem,
                title=strs[0][:60] if strs else fpath.stem,
                provider=provider,
                turns=turns,
                meta={"source_path": str(fpath)},
            )
            details.append(_conversation_to_detail(provider, conv, fpath, mtime_ms, now_ms))
        elif low.endswith((".jsonl", ".jsonl.zst", ".jsonl.zstd")):
            sid = fpath.name.split(".jsonl", 1)[0]
            parent_id: str | None = None
            res_parts = fpath.resolve().parts
            if "subagents" in res_parts:
                parent_id = res_parts[res_parts.index("subagents") - 1]
            recs = read_jsonl_records(fpath)
            conv, events, term, model = _normalize_generic_jsonl_session(
                provider, sid, recs, str(fpath)
            )
            eff_parent = parent_id or (
                str(conv.meta["parent_session_id"])
                if isinstance(conv.meta.get("parent_session_id"), str)
                else None
            )
            st, basis = compute_agent_status(
                explicit_terminal=term, last_activity_ms=mtime_ms, now_ms=now_ms
            )
            final_out = _extract_final_assistant_text(conv)
            is_comp = low.endswith((".zst", ".zstd"))
            summ = AgentSummary(
                provider=provider,
                id=sid,
                session_id=sid,
                name=conv.title,
                title=conv.title,
                role="subagent" if eff_parent else "primary",
                parent_id=eff_parent,
                status=st,
                status_basis=basis,
                created_at_ms=parse_timestamp_ms(conv.created_at),
                updated_at_ms=mtime_ms,
                tool_count=sum(1 for e in events if e.kind == "tool_use"),
                model=model,
                has_transcript=True,
                has_final_output=bool(final_out),
                source_path=str(fpath),
            )
            details.append(
                AgentDetail(
                    summary=summ,
                    conversation=conv,
                    replay_events=events,
                    legs=[TranscriptLeg(provider, sid, str(fpath), is_comp, 0, mtime_ms)],
                    final_output=final_out,
                )
            )
    return details


def _conversation_to_detail(
    provider: str, conv: Conversation, fpath: Path, mtime_ms: int, now_ms: int
) -> AgentDetail:
    events: list[ReplayEvent] = []
    for t in conv.turns:
        for b in t.blocks:
            events.append(
                ReplayEvent(
                    seq=len(events) + 1,
                    kind=b.type,
                    role=t.role,
                    label=b.type if b.type != "text" else t.role,
                    payload=b.text or json.dumps(b.data, sort_keys=True),
                    timestamp_ms=parse_timestamp_ms(t.timestamp),
                )
            )
    st, basis = compute_agent_status(last_activity_ms=mtime_ms, now_ms=now_ms)
    final_out = _extract_final_assistant_text(conv)
    summ = AgentSummary(
        provider=provider,
        id=conv.id,
        session_id=conv.id,
        name=conv.title,
        title=conv.title,
        status=st,
        status_basis=basis,
        updated_at_ms=mtime_ms,
        tool_count=sum(1 for e in events if e.kind == "tool_use"),
        has_transcript=bool(conv.turns),
        has_final_output=bool(final_out),
        source_path=str(fpath),
    )
    return AgentDetail(
        summary=summ,
        conversation=conv,
        replay_events=events,
        legs=[TranscriptLeg(provider, conv.id, str(fpath), False, 0, mtime_ms)],
        final_output=final_out,
    )


def catalog_live_agents(
    roots: Mapping[str, str | Path],
    *,
    wsl_mount_root: str | Path | None = None,
    now_ms: int | None = None,
) -> list[AgentDetail]:
    """Catalog agent runs across explicit opt-in provider roots (+ optional WSL mount root)."""
    ref_now = (
        now_ms if now_ms is not None else int(datetime.now(tz=timezone.utc).timestamp() * 1000)
    )
    combined_roots: list[tuple[str, Path]] = [
        (prov, Path(p)) for prov, p in roots.items() if str(p)
    ]
    if wsl_mount_root is not None:
        for prov, plist in discover_wsl_provider_roots(wsl_mount_root).items():
            for p in plist:
                combined_roots.append((prov, p))

    all_details: list[AgentDetail] = []
    for provider, rpath in combined_roots:
        if provider == "codex":
            all_details.extend(_catalog_codex_root(rpath, ref_now))
        elif provider == "grok":
            all_details.extend(_catalog_grok_root(rpath, ref_now))
        else:
            all_details.extend(_catalog_generic_provider_root(provider, rpath, ref_now))
    all_details.sort(key=lambda d: (d.summary.provider, d.summary.id))
    return all_details


def resolve_agent_selector(details: Sequence[AgentDetail], selector: str) -> AgentDetail:
    """Resolve `selector` by exact id -> unique prefix -> exact name/alias -> unique substring."""
    q = selector.strip()
    if not q:
        raise SelectorNotFoundError("Empty selector")
    q_low = q.lower()

    tiers: tuple[Callable[[AgentSummary], bool], ...] = (
        lambda s: f"{s.provider}:{s.id}".lower() == q_low or s.id.lower() == q_low,
        lambda s: (
            s.id.lower().startswith(q_low) or f"{s.provider}:{s.id}".lower().startswith(q_low)
        ),
        lambda s: (
            s.name.lower() == q_low
            or s.title.lower() == q_low
            or any(a.lower() == q_low for a in s.aliases)
        ),
        lambda s: (
            q_low in s.name.lower()
            or q_low in s.title.lower()
            or any(q_low in a.lower() for a in s.aliases)
        ),
    )
    for matcher in tiers:
        hits = [d for d in details if matcher(d.summary)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise AmbiguousSelectorError(q, [h.summary for h in hits])
    raise SelectorNotFoundError(f"No agent session matched selector {q!r}")


def load_standalone_conversation(
    identifier: str,
    *,
    harness: str = "auto",
    roots: Mapping[str, str | Path] | None = None,
) -> Conversation:
    """Standalone `UNIFY-1` loader resolving a direct file path or a selector across `roots`."""
    p = Path(identifier)
    if p.exists():
        prov = _infer_harness_from_path(p) if harness == "auto" else harness
        items = catalog_live_agents({prov: p})
        if items:
            return items[0].conversation
    if roots:
        filtered = roots if harness == "auto" else {k: v for k, v in roots.items() if k == harness}
        items = catalog_live_agents(filtered)
        return resolve_agent_selector(items, identifier).conversation
    raise FileNotFoundError(f"Could not resolve standalone session {identifier!r}")


def _infer_harness_from_path(path: Path) -> str:
    low = str(path).lower()
    if low.endswith(".zstd") or "dsh" in low:
        return "deepseek-harness"
    if "rollout-" in path.name.lower() or ".codex" in low:
        return "codex"
    if ".vscdb" in low or "cursor" in low:
        return "cursor"
    if "cyberstrike" in low:
        return "cyberstrike"
    if "opencode" in low:
        return "opencode"
    if ".aider" in low:
        return "aider"
    if low.endswith(".pb") or "antigravity" in low:
        return "antigravity-cli"
    return "claude-code"


def make_safe_export_stem(summary: AgentSummary) -> str:
    """Build deterministic Windows/POSIX-safe export filename stem."""
    dt_str = (
        datetime.fromtimestamp(summary.updated_at_ms / 1000.0, tz=timezone.utc).strftime(
            "%Y-%m-%d_%H%M"
        )
        if summary.updated_at_ms is not None
        else "1970-01-01_0000"
    )
    clean_name = sanitize_terminal_text(summary.name).replace(":", "_")
    slug = _SAFE_STEM_RE.sub("-", clean_name).strip(".- ")[:40] or "session"
    if slug.upper().split(".")[0] in _WIN_RESERVED_NAMES:
        slug = f"run-{slug}"
    short_id = hashlib.sha256(f"{summary.provider}:{summary.id}".encode("utf-8")).hexdigest()[:8]
    prov_slug = _SAFE_STEM_RE.sub("-", summary.provider).strip("-") or "agent"
    return f"{dt_str}_{prov_slug}_{slug}_{short_id}"


def _scrub_text_if_needed(text: str, *, include_sensitive: bool) -> tuple[str, int]:
    safe = sanitize_terminal_text(text)
    if include_sensitive:
        return safe, 0
    findings = redact.scan_credential_shapes(safe)
    scrubbed = redact.scrub_credential_shapes(safe)
    home_str = str(Path.home())
    if home_str and home_str in scrubbed:
        scrubbed = scrubbed.replace(home_str, "~")
    return scrubbed, len(findings)


def render_agent_ansi_replay(
    detail: AgentDetail, *, color: bool = True, include_sensitive: bool = False
) -> str:
    """Render deterministic terminal scrollback ending with `UNIT-COMPLETE: <id>`."""
    s = detail.summary
    hdr_prefix = "\x1b[1;36m" if color else ""
    hdr_reset = "\x1b[0m" if color else ""
    lines = [
        f"{hdr_prefix}=== AGENT REPLAY: {s.provider}:{s.id} ({s.status}) ==={hdr_reset}",
        f"Title: {sanitize_terminal_text(s.title)}",
        f"Role: {s.role} | Parent: {s.parent_id or 'none'} | Tools: {s.tool_count} | Basis: {s.status_basis}",
        "-" * 72,
    ]
    if not detail.replay_events:
        lines.append("[chronological replay history unavailable; showing retained final output]")
        out_txt, _ = _scrub_text_if_needed(detail.final_output, include_sensitive=include_sensitive)
        lines.append(out_txt or "(empty)")
    else:
        for ev in detail.replay_events:
            body, _ = _scrub_text_if_needed(ev.payload, include_sensitive=include_sensitive)
            tag = f"[{ev.seq:03d} {ev.role}/{ev.kind}]"
            if color:
                tag = f"\x1b[33m{tag}\x1b[0m"
            lines.append(f"{tag} {body}")
    lines.append("-" * 72)
    lines.append(f"UNIT-COMPLETE: {s.id}")
    return "\n".join(lines) + "\n"


def export_agent_bundle(
    detail: AgentDetail,
    out_dir: str | Path,
    *,
    fmt: str = "all",
    include_sensitive: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Export validated `.md`, `.ansi`, `.html`, and/or `.json` artifacts with `UNIT-COMPLETE` sentinels."""
    valid_fmts = ("all", "markdown", "ansi", "html", "json")
    if fmt not in valid_fmts:
        raise ValueError(f"Unsupported format {fmt!r}; expected one of {valid_fmts}")
    raw_root = Path(out_dir)
    if raw_root.is_symlink():
        raise PermissionError(f"Refusing symlinked export root: {raw_root}")
    root = raw_root.resolve()
    root.mkdir(parents=True, exist_ok=True)

    stem = make_safe_export_stem(detail.summary)
    s = detail.summary
    final_txt, red_final = _scrub_text_if_needed(
        detail.final_output, include_sensitive=include_sensitive
    )
    redaction_hits = red_final
    written: dict[str, str] = {}

    want_md = fmt in ("all", "markdown")
    want_ansi = fmt in ("all", "ansi")
    want_html = fmt in ("all", "html")
    want_json = fmt in ("all", "json")

    targets: list[tuple[str, Path, str]] = []
    if want_md:
        md_lines = [
            f"# {sanitize_terminal_text(s.title)}",
            "",
            f"- **Provider**: `{s.provider}`",
            f"- **Agent ID**: `{s.id}`",
            f"- **Parent ID**: `{s.parent_id or 'none'}`",
            f"- **Role / Status**: `{s.role}` / `{s.status}` (`{s.status_basis}`)",
            f"- **Model / Tools**: `{s.model or 'unspecified'}` / `{s.tool_count}`",
            f"- **Redaction Mode**: `{'include-sensitive' if include_sensitive else 'safe-default'}`",
            f"- **Final Output Source**: `{detail.final_output_source}`"
            + (" *(disagrees with transcript)*" if detail.parent_output_disagreement else ""),
            "",
            "## Final Output",
            "",
            final_txt or "_No final assistant prose recorded._",
            "",
            "## Normalized Transcript",
            "",
        ]
        for idx, turn in enumerate(detail.conversation.turns, 1):
            md_lines.append(f"### Turn {idx} ({turn.role})")
            for blk in turn.blocks:
                btxt, rhits = _scrub_text_if_needed(
                    blk.text or json.dumps(blk.data, sort_keys=True),
                    include_sensitive=include_sensitive,
                )
                redaction_hits += rhits
                md_lines.append(f"**[{blk.type}]** {btxt}")
                md_lines.append("")
        md_body = _pad_to_1kib("\n".join(md_lines), comment_style="md", sentinel_id=s.id)
        targets.append(("markdown", root / f"{stem}.md", md_body))

    if want_ansi:
        ansi_raw = render_agent_ansi_replay(
            detail, color=False, include_sensitive=include_sensitive
        )
        # Replace trailing sentinel with padded >=1KiB block + sentinel
        base_ansi = ansi_raw.rsplit(f"UNIT-COMPLETE: {s.id}", 1)[0].rstrip("\n")
        ansi_body = _pad_to_1kib(base_ansi, comment_style="ansi", sentinel_id=s.id)
        targets.append(("ansi", root / f"{stem}.ansi", ansi_body))

    if want_html:
        html_body = _render_replay_html(detail, include_sensitive=include_sensitive)
        targets.append(("html", root / f"{stem}.html", html_body))

    if want_json:
        scrubbed_events = []
        for ev in detail.replay_events:
            etxt, rhits = _scrub_text_if_needed(ev.payload, include_sensitive=include_sensitive)
            redaction_hits += rhits
            d_ev = asdict(ev)
            d_ev["payload"] = etxt
            scrubbed_events.append(d_ev)
        summary_dict = asdict(s)
        summary_dict["source_path"] = "" if not include_sensitive else s.source_path
        json_obj = {
            "schema": "llm-anthology-agent-export/1.0",
            "summary": summary_dict,
            "final_output": final_txt,
            "final_output_source": detail.final_output_source,
            "parent_output_disagreement": detail.parent_output_disagreement,
            "divergent_events": detail.divergent_events,
            "redaction": {
                "mode": "include-sensitive" if include_sensitive else "safe-default",
                "scrubbed_findings": redaction_hits,
            },
            "replay_events": scrubbed_events,
            "audit_padding": "0" * 512,
            "unit_complete": f"UNIT-COMPLETE: {s.id}",
        }
        targets.append(("json", root / f"{stem}.json", json.dumps(json_obj, indent=2) + "\n"))

    for _kind, dest, _content in targets:
        resolved_dest = dest.resolve()
        if resolved_dest.exists() and not overwrite:
            raise FileExistsError(f"Refusing to overwrite existing export file: {resolved_dest}")

    for kind, dest, content in targets:
        tmp_dest = dest.with_suffix(dest.suffix + ".tmp")
        tmp_dest.write_bytes(content.replace("\r\n", "\n").encode("utf-8"))
        os.replace(tmp_dest, dest)
        written[kind] = str(dest)

    return {
        "ok": True,
        "id": s.id,
        "provider": s.provider,
        "stem": stem,
        "written": written,
        "redacted_findings": redaction_hits,
    }


def _pad_to_1kib(body: str, *, comment_style: str, sentinel_id: str) -> str:
    sentinel = f"UNIT-COMPLETE: {sentinel_id}\n"
    encoded_len = len((body + "\n" + sentinel).encode("utf-8"))
    pad_needed = max(0, 1040 - encoded_len)
    if pad_needed > 0:
        filler = ("# " if comment_style == "ansi" else "<!-- ") + ("-" * pad_needed)
        if comment_style != "ansi":
            filler += " -->"
        body = body + "\n" + filler
    return body + "\n" + sentinel


def _render_replay_html(detail: AgentDetail, *, include_sensitive: bool) -> str:
    s = detail.summary
    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{_REPLAY_HTML_CSP_HASH}';"
    )
    rows: list[str] = []
    for ev in detail.replay_events:
        etxt, _ = _scrub_text_if_needed(ev.payload, include_sensitive=include_sensitive)
        rows.append(
            f'<article class="ev-row" data-kind="{_html.escape(ev.kind)}">'
            f"<strong>#{ev.seq} {_html.escape(ev.role)} ({_html.escape(ev.kind)})</strong>"
            f"<pre>{_html.escape(etxt)}</pre></article>"
        )
    if not rows:
        ftxt, _ = _scrub_text_if_needed(detail.final_output, include_sensitive=include_sensitive)
        rows.append(f'<article class="ev-row"><pre>{_html.escape(ftxt)}</pre></article>')

    doc = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">\n'
        f"<title>{_html.escape(sanitize_terminal_text(s.title))}</title>\n"
        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;"
        "margin:0;padding:1rem}.ev-row{background:#1e293b;padding:.75rem;margin:.5rem 0;"
        "border-radius:6px}pre{white-space:pre-wrap;word-break:break-word}"
        "input{padding:.4rem;width:100%;max-width:24rem;margin-bottom:1rem}</style>\n"
        "</head>\n<body>\n"
        f"<header><h1>{_html.escape(sanitize_terminal_text(s.title))}</h1>"
        f"<p>Provider: <code>{_html.escape(s.provider)}</code> · Status: "
        f"<code>{_html.escape(s.status)}</code> · Tools: <code>{s.tool_count}</code></p>"
        '<input id="ev-filter" type="search" aria-label="Filter events" placeholder="Filter replay steps...">'
        "</header>\n"
        f"<main>{''.join(rows)}</main>\n"
        f"<script>{_REPLAY_HTML_JS}</script>\n"
    )
    closing = f"<!-- UNIT-COMPLETE: {_html.escape(s.id)} -->\n</body>\n</html>\n"
    deficit = max(0, 1040 - len((doc + closing).encode("utf-8")))
    pad = f"<!-- {'-' * deficit} -->\n" if deficit > 0 else ""
    return doc + pad + closing


def watch_agents_snapshot(details: Sequence[AgentDetail]) -> list[dict[str, Any]]:
    """Build deterministic parent->child status snapshot for `anth agents watch --once --json`."""
    rows: list[dict[str, Any]] = []
    for d in details:
        s = d.summary
        last_ev = d.replay_events[-1].payload[:80] if d.replay_events else d.final_output[:80]
        rows.append(
            {
                "provider": s.provider,
                "id": s.id,
                "parent_id": s.parent_id,
                "role": s.role,
                "status": s.status,
                "status_basis": s.status_basis,
                "name": sanitize_terminal_text(s.name),
                "tool_count": s.tool_count,
                "duration_ms": s.duration_ms,
                "latest_event": sanitize_terminal_text(last_ev),
            }
        )
    return rows
