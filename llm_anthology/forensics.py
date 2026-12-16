"""Deterministic Offline Session Forensics, Token/Cache-ROI/Cost Ledger, Heatmap & Git Blame.

Provides zero-LLM, zero-network analyzers inspired by Inspect View, Omnilogue, Langfuse,
claude-session-analyzer, and Entire.io:
- Tool-error bursts, doom-loops (repeated identical failing tool calls or edit-revert thrash),
  prompt-cache bust cliffs, and context-compaction drop counts;
- Granular input / output / cache-read / cache-write / reasoning token accounting with a static
  offline USD pricing table and per-tool / per-skill token attribution;
- 365-day UTC calendar activity heatmap + longest active streak calculator;
- Bidirectional Git commit SHA <-> turn / file-touch blame extraction.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta
import json
import re
from typing import Any, Mapping, Sequence

from llm_anthology.ir import Block, Conversation

# Static offline USD per 1,000,000 tokens: (input, output, cache_read, cache_write)
OFFLINE_MODEL_PRICES_PER_1M: dict[str, tuple[float, float, float, float]] = {
    "claude-opus": (15.00, 75.00, 1.50, 18.75),
    "claude-sonnet": (3.00, 15.00, 0.30, 3.75),
    "claude-haiku": (0.80, 4.00, 0.08, 1.00),
    "gpt-5": (2.50, 10.00, 0.25, 2.50),
    "gpt-4o": (2.50, 10.00, 1.25, 2.50),
    "o3": (2.00, 8.00, 0.50, 2.00),
    "gemini-4": (1.25, 10.00, 0.31, 1.25),
    "gemini-3": (1.25, 10.00, 0.31, 1.25),
    "gemini-2.5": (1.25, 10.00, 0.31, 1.25),
    "deepseek": (0.27, 1.10, 0.07, 0.27),
    "glm-5": (0.50, 2.00, 0.10, 0.50),
    "grok": (3.00, 15.00, 0.75, 3.00),
    "default": (2.00, 8.00, 0.40, 2.00),
}

_GIT_COMMIT_BRACKET_RE = re.compile(r"\[([A-Za-z0-9._/-]+)\s+([0-9a-f]{7,40})\]\s+([^\r\n]+)")
_GIT_COMMIT_LINE_RE = re.compile(r"\bcommit\s+([0-9a-f]{7,40})\b", re.IGNORECASE)
_COMPACTION_MARKERS: tuple[str, ...] = (
    "<context_summary>",
    "[context compacted]",
    "conversation history that has been truncated",
    "context_compaction",
)
_EDIT_TOOLS: frozenset[str] = frozenset(
    {"edit", "edit_file", "multiedit", "apply_patch", "replace", "str_replace_editor"}
)
_WRITE_TOOLS: frozenset[str] = frozenset({"write", "write_file", "create_file", "save_file"})
_READ_TOOLS: frozenset[str] = frozenset({"read", "read_file", "view_file"})


@dataclass(frozen=True)
class CostLedger:
    """Offline token, prompt-cache ROI, and USD cost summary."""

    model: str
    matched_tier: str
    token_source: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    reasoning_tokens: int
    estimated_cost_usd: float
    uncached_baseline_usd: float
    cache_savings_usd: float


@dataclass(frozen=True)
class DoomLoopFinding:
    """Detected repeated failing tool invocation or edit-revert thrash loop."""

    kind: str
    tool_name: str
    target: str
    occurrences: int
    turn_indices: tuple[int, ...]


@dataclass(frozen=True)
class FileTouchRecord:
    """One read, write, or edit operation correlated to a specific conversation turn."""

    path: str
    action: str
    tool_name: str
    turn_index: int
    turn_uuid: str


@dataclass(frozen=True)
class CommitBlameRecord:
    """Git commit SHA correlated to the conversation turn and recently touched files."""

    sha: str
    branch: str
    subject: str
    turn_index: int
    turn_uuid: str
    files: tuple[str, ...]


@dataclass(frozen=True)
class ForensicsReport:
    """Complete deterministic health, cost, attribution, and git-blame report for one session."""

    conversation_id: str
    provider: str
    title: str
    health: str
    turn_count: int
    tool_call_count: int
    tool_error_count: int
    max_error_burst: int
    compaction_drops: int
    cache_bust_cliffs: int
    doom_loops: tuple[DoomLoopFinding, ...]
    cost: CostLedger
    tool_attribution: dict[str, dict[str, int]]
    skill_attribution: dict[str, int]
    files_touched: tuple[FileTouchRecord, ...]
    commits: tuple[CommitBlameRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def match_pricing_tier(model: str) -> str:
    """Map an arbitrary model identifier to a static offline pricing tier."""
    low = model.strip().lower()
    for prefix in (
        "claude-opus",
        "claude-sonnet",
        "claude-haiku",
        "gpt-5",
        "gpt-4o",
        "o3",
        "gemini-4",
        "gemini-3",
        "gemini-2.5",
        "deepseek",
        "glm-5",
        "grok",
    ):
        if prefix in low:
            return prefix
    return "default"


def estimate_token_cost(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    reasoning_tokens: int = 0,
    token_source: str = "explicit",
) -> CostLedger:
    """Calculate USD cost and prompt-cache savings using the bundled offline rate table."""
    tier = match_pricing_tier(model)
    in_rate, out_rate, cr_rate, cw_rate = OFFLINE_MODEL_PRICES_PER_1M[tier]
    eff_out = output_tokens + reasoning_tokens
    cost = (
        (input_tokens * in_rate)
        + (eff_out * out_rate)
        + (cache_read_tokens * cr_rate)
        + (cache_write_tokens * cw_rate)
    ) / 1_000_000.0
    uncached = (
        (input_tokens + cache_read_tokens + cache_write_tokens) * in_rate + eff_out * out_rate
    ) / 1_000_000.0
    savings = max(0.0, uncached - cost)
    return CostLedger(
        model=model or "unspecified",
        matched_tier=tier,
        token_source=token_source,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        reasoning_tokens=reasoning_tokens,
        estimated_cost_usd=round(cost, 6),
        uncached_baseline_usd=round(uncached, 6),
        cache_savings_usd=round(savings, 6),
    )


def _is_tool_result_error(block: Block) -> bool:
    if bool(block.data.get("is_error")):
        return True
    rc = block.data.get("rc", block.data.get("exit_code"))
    if isinstance(rc, int) and rc != 0:
        return True
    txt = block.text.lstrip()
    return txt.startswith(("Error:", "ERROR:", "Traceback (most recent call last):"))


def _extract_tool_name_and_input(block: Block) -> tuple[str, dict[str, Any]]:
    name = str(block.data.get("name") or block.data.get("tool") or block.text or "tool").strip()
    raw_in = block.data.get("input")
    if isinstance(raw_in, dict):
        return name, raw_in
    if isinstance(raw_in, str):
        try:
            parsed = json.loads(raw_in)
        except ValueError:
            # Malformed JSON tool-input string: fall back to outer block.data mapping.
            return name, dict(block.data)
        if isinstance(parsed, dict):
            return name, parsed
    return name, dict(block.data)


def _extract_target_path(tool_input: Mapping[str, Any]) -> str:
    for key in ("file_path", "path", "Path", "TargetFile", "target_file", "filename"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_skill_name(tool_name: str, tool_input: Mapping[str, Any], path: str) -> str:
    low_tool = tool_name.lower()
    if low_tool in ("skill", "use_skill", "load_skill"):
        sk = str(tool_input.get("skill") or tool_input.get("name") or "").strip()
        if sk:
            return sk
    norm_path = path.replace("\\", "/")
    if "/skills/" in norm_path and norm_path.endswith("/SKILL.md"):
        parts = norm_path.split("/skills/", 1)[1].split("/")
        return parts[0] if len(parts) >= 2 else ""
    return ""


def _accumulate_usage_dict(usage: Mapping[str, Any], totals: dict[str, int]) -> bool:
    found = False
    mapping = (
        ("input_tokens", ("input_tokens", "input", "prompt_tokens")),
        ("output_tokens", ("output_tokens", "output", "completion_tokens")),
        ("cache_read_tokens", ("cache_read_tokens", "cache_read_input_tokens", "cached_tokens")),
        ("cache_write_tokens", ("cache_write_tokens", "cache_creation_input_tokens")),
        ("reasoning_tokens", ("reasoning_tokens", "thinking_tokens")),
    )
    for dest_key, aliases in mapping:
        for alias in aliases:
            val = usage.get(alias)
            if isinstance(val, int) and val > 0:
                totals[dest_key] += val
                found = True
                break
    return found


def analyze_conversation_forensics(conv: Conversation) -> ForensicsReport:
    """Run deterministic offline forensics, cost accounting, and git blame on `conv`."""
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
    }
    explicit_usage = False
    meta_tokens = conv.meta.get("tokens")
    if isinstance(meta_tokens, dict):
        explicit_usage = _accumulate_usage_dict(meta_tokens, totals) or explicit_usage

    tool_calls = 0
    tool_errors = 0
    cur_err_burst = 0
    max_err_burst = 0
    compactions = 0
    cache_busts = 0
    prev_cache_read = 0

    tool_attr: dict[str, dict[str, int]] = {}
    skill_attr: dict[str, int] = {}
    file_touches: list[FileTouchRecord] = []
    commits: list[CommitBlameRecord] = []
    recent_edited_files: list[str] = []
    call_fail_history: dict[tuple[str, str], list[int]] = {}
    edit_counts_by_file: dict[str, list[int]] = {}
    last_tool_sig: tuple[str, str] | None = None

    est_in_chars = 0
    est_out_chars = 0
    est_think_chars = 0

    for t_idx, turn in enumerate(conv.turns):
        turn_cache_read: int | None = None
        for block in turn.blocks:
            b_len = len(block.text)
            if turn.role == "human":
                est_in_chars += b_len
            elif block.type == "thinking":
                est_think_chars += b_len
            else:
                est_out_chars += b_len

            low_txt = block.text.lower()
            if bool(block.data.get("compacted")) or any(m in low_txt for m in _COMPACTION_MARKERS):
                compactions += 1

            b_usage = block.data.get("usage")
            if isinstance(b_usage, dict):
                if _accumulate_usage_dict(b_usage, totals):
                    explicit_usage = True
                cr_val = b_usage.get("cache_read_tokens", b_usage.get("cache_read_input_tokens"))
                if isinstance(cr_val, int):
                    turn_cache_read = cr_val

            if block.type == "tool_use":
                tool_calls += 1
                t_name, t_in = _extract_tool_name_and_input(block)
                t_path = _extract_target_path(t_in)
                sig_target = (
                    t_path or str(t_in.get("command") or t_in.get("CommandLine") or "")[:80]
                )
                last_tool_sig = (t_name, sig_target)
                stat = tool_attr.setdefault(t_name, {"calls": 0, "errors": 0, "est_tokens": 0})
                stat["calls"] += 1
                stat["est_tokens"] += max(1, (len(json.dumps(t_in, sort_keys=True)) + b_len) // 4)

                sk = _extract_skill_name(t_name, t_in, t_path)
                if sk:
                    skill_attr[sk] = skill_attr.get(sk, 0) + stat["est_tokens"]

                if t_path:
                    low_t = t_name.lower()
                    action = (
                        "edit"
                        if low_t in _EDIT_TOOLS
                        else (
                            "write"
                            if low_t in _WRITE_TOOLS
                            else ("read" if low_t in _READ_TOOLS else "touch")
                        )
                    )
                    file_touches.append(FileTouchRecord(t_path, action, t_name, t_idx, turn.uuid))
                    if action in ("edit", "write"):
                        if t_path not in recent_edited_files:
                            recent_edited_files.append(t_path)
                        edit_counts_by_file.setdefault(t_path, []).append(t_idx)

            elif block.type == "tool_result":
                is_err = _is_tool_result_error(block)
                if last_tool_sig is not None:
                    t_stat = tool_attr.setdefault(
                        last_tool_sig[0], {"calls": 0, "errors": 0, "est_tokens": 0}
                    )
                    t_stat["est_tokens"] += max(1, b_len // 4)
                    if is_err:
                        t_stat["errors"] += 1
                        call_fail_history.setdefault(last_tool_sig, []).append(t_idx)
                if is_err:
                    tool_errors += 1
                    cur_err_burst += 1
                    max_err_burst = max(max_err_burst, cur_err_burst)
                else:
                    cur_err_burst = 0
                _scan_commits_from_output(
                    block.text, t_idx, turn.uuid, recent_edited_files, commits
                )

        if turn_cache_read is not None:
            if prev_cache_read >= 1000 and turn_cache_read < (prev_cache_read * 0.5):
                cache_busts += 1
            prev_cache_read = turn_cache_read

    if not explicit_usage:
        totals["input_tokens"] = max(1, est_in_chars // 4) if est_in_chars else 0
        totals["output_tokens"] = max(1, est_out_chars // 4) if est_out_chars else 0
        totals["reasoning_tokens"] = max(1, est_think_chars // 4) if est_think_chars else 0

    doom_loops = _build_doom_loops(call_fail_history, edit_counts_by_file)
    models = conv.meta.get("models")
    model_name = (
        str(models[0])
        if isinstance(models, list) and models
        else str(conv.meta.get("model") or conv.provider)
    )
    cost = estimate_token_cost(
        model_name,
        input_tokens=totals["input_tokens"],
        output_tokens=totals["output_tokens"],
        cache_read_tokens=totals["cache_read_tokens"],
        cache_write_tokens=totals["cache_write_tokens"],
        reasoning_tokens=totals["reasoning_tokens"],
        token_source="explicit" if explicit_usage else "estimated",
    )
    health = (
        "critical"
        if doom_loops
        else ("warning" if (max_err_burst >= 2 or cache_busts > 0) else "healthy")
    )
    return ForensicsReport(
        conversation_id=conv.id,
        provider=conv.provider,
        title=conv.title,
        health=health,
        turn_count=len(conv.turns),
        tool_call_count=tool_calls,
        tool_error_count=tool_errors,
        max_error_burst=max_err_burst,
        compaction_drops=compactions,
        cache_bust_cliffs=cache_busts,
        doom_loops=tuple(doom_loops),
        cost=cost,
        tool_attribution=tool_attr,
        skill_attribution=skill_attr,
        files_touched=tuple(file_touches),
        commits=tuple(commits),
    )


def _scan_commits_from_output(
    text: str,
    t_idx: int,
    t_uuid: str,
    recent_files: list[str],
    commits: list[CommitBlameRecord],
) -> None:
    seen_shas = {c.sha for c in commits}
    for m in _GIT_COMMIT_BRACKET_RE.finditer(text):
        branch, sha, subj = m.group(1), m.group(2), m.group(3).strip()
        if sha not in seen_shas:
            commits.append(CommitBlameRecord(sha, branch, subj, t_idx, t_uuid, tuple(recent_files)))
            seen_shas.add(sha)
    for m2 in _GIT_COMMIT_LINE_RE.finditer(text):
        sha2 = m2.group(1)
        if sha2 not in seen_shas:
            commits.append(
                CommitBlameRecord(sha2, "", "git commit", t_idx, t_uuid, tuple(recent_files))
            )
            seen_shas.add(sha2)


def _build_doom_loops(
    call_fail_history: Mapping[tuple[str, str], Sequence[int]],
    edit_counts_by_file: Mapping[str, Sequence[int]],
) -> list[DoomLoopFinding]:
    findings: list[DoomLoopFinding] = []
    for (t_name, target), idxs in sorted(call_fail_history.items()):
        if len(idxs) >= 3:
            findings.append(
                DoomLoopFinding(
                    kind="repeated_tool_failure",
                    tool_name=t_name,
                    target=target or "(untargeted)",
                    occurrences=len(idxs),
                    turn_indices=tuple(idxs),
                )
            )
    for fpath, idxs in sorted(edit_counts_by_file.items()):
        if len(idxs) >= 5:
            findings.append(
                DoomLoopFinding(
                    kind="file_edit_thrash",
                    tool_name="edit",
                    target=fpath,
                    occurrences=len(idxs),
                    turn_indices=tuple(idxs),
                )
            )
    return findings


def _extract_utc_day(conv: Conversation) -> str:
    for candidate in (conv.created_at, conv.updated_at):
        if len(candidate) >= 10 and candidate[4] == "-" and candidate[7] == "-":
            return candidate[:10]
    for turn in conv.turns:
        ts = turn.timestamp
        if len(ts) >= 10 and ts[4] == "-" and ts[7] == "-":
            return ts[:10]
    return ""


def build_calendar_heatmap(conversations: Sequence[Conversation]) -> dict[str, Any]:
    """Aggregate 365-day UTC calendar activity heatmap + longest consecutive streak."""
    days: dict[str, dict[str, Any]] = {}
    for conv in conversations:
        rep = analyze_conversation_forensics(conv)
        day = _extract_utc_day(conv) or "undated"
        bucket = days.setdefault(
            day,
            {"conversations": 0, "turns": 0, "tokens": 0, "cost_usd": 0.0},
        )
        bucket["conversations"] += 1
        bucket["turns"] += rep.turn_count
        bucket["tokens"] += (
            rep.cost.input_tokens
            + rep.cost.output_tokens
            + rep.cost.cache_read_tokens
            + rep.cost.reasoning_tokens
        )
        bucket["cost_usd"] = round(float(bucket["cost_usd"]) + rep.cost.estimated_cost_usd, 6)

    dated_keys = sorted(k for k in days if k != "undated")
    parsed_dates: list[date] = []
    for k in dated_keys:
        try:
            parsed_dates.append(date.fromisoformat(k))
        except ValueError:
            continue

    longest_streak = 0
    cur_streak = 0
    prev_d: date | None = None
    for d in parsed_dates:
        if prev_d is not None and d == prev_d + timedelta(days=1):
            cur_streak += 1
        else:
            cur_streak = 1
        longest_streak = max(longest_streak, cur_streak)
        prev_d = d

    max_tokens = max((int(v["tokens"]) for v in days.values()), default=0)
    return {
        "days": dict(sorted(days.items())),
        "total_active_days": len(parsed_dates),
        "max_daily_tokens": max_tokens,
        "longest_streak_days": longest_streak,
    }
