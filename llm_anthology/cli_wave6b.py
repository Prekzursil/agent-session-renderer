"""Wave 6B CLI subcommands (`polyglot`, `rehydrate`, `bridge`, `agents`, `forensics`, `export-target`)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable

from llm_anthology import build, csir_v2, export_targets, forensics, live_agents, loaders
from llm_anthology.ir import Conversation

WAVE6B_COMMANDS: frozenset[str] = frozenset(
    {"polyglot", "rehydrate", "bridge", "agents", "forensics", "export-target"}
)

_PROVIDER_CHOICES: tuple[str, ...] = (
    "auto",
    "claude",
    "chatgpt",
    "codex",
    "gemini",
    "csir",
    "live",
)


def _add_agent_root_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--codex-home", default=None, help="opt-in Codex root directory")
    parser.add_argument("--claude-home", default=None, help="opt-in Claude Code projects root")
    parser.add_argument("--grok-home", default=None, help="opt-in Grok session store root")
    parser.add_argument("--dsh-home", default=None, help="opt-in DeepSeek Harness (.zstd) root")
    parser.add_argument("--cursor-home", default=None, help="opt-in Cursor vscdb/transcripts root")
    parser.add_argument("--opencode-home", default=None, help="opt-in OpenCode SQLite root")
    parser.add_argument("--cyberstrike-home", default=None, help="opt-in CyberStrike SQLite root")
    parser.add_argument("--antigravity-home", default=None, help="opt-in Antigravity root")
    parser.add_argument("--aider-root", default=None, help="opt-in Aider history file or root")
    parser.add_argument("--wsl-root", default=None, help="opt-in WSL mount root (e.g. \\\\wsl$)")


def _roots_from_args(args: argparse.Namespace) -> dict[str, str]:
    pairs = (
        ("codex", getattr(args, "codex_home", None)),
        ("claude-code", getattr(args, "claude_home", None)),
        ("grok", getattr(args, "grok_home", None)),
        ("deepseek-harness", getattr(args, "dsh_home", None)),
        ("cursor", getattr(args, "cursor_home", None)),
        ("opencode", getattr(args, "opencode_home", None)),
        ("cyberstrike", getattr(args, "cyberstrike_home", None)),
        ("antigravity-cli", getattr(args, "antigravity_home", None)),
        ("aider", getattr(args, "aider_root", None)),
    )
    return {prov: str(val) for prov, val in pairs if val}


def register_wave6b_subcommands(sub: Any) -> None:
    """Register `polyglot`, `rehydrate`, `bridge`, `agents`, `forensics`, and `export-target`."""
    pol = sub.add_parser("polyglot", help="render a Merkle-sealed csir/1.0 Polyglot HTML page")
    pol.add_argument("src")
    pol.add_argument("out_html")
    pol.add_argument("--provider", choices=_PROVIDER_CHOICES, default="auto")

    reh = sub.add_parser("rehydrate", help="extract lossless csir/1.0 JSONL from Polyglot HTML")
    reh.add_argument("src_html")
    reh.add_argument("out_jsonl")

    bri = sub.add_parser("bridge", help="bridge a live 16-harness session into Polyglot HTML")
    bri.add_argument("identifier")
    bri.add_argument("out_html")
    bri.add_argument("--harness", default="auto")
    _add_agent_root_flags(bri)

    ag = sub.add_parser("agents", help="browse, show, export, replay, or watch live agent stores")
    ag_sub = ag.add_subparsers(dest="agents_cmd")

    ag_list = ag_sub.add_parser("list", help="list catalogued parent and subagent runs")
    _add_agent_root_flags(ag_list)
    ag_list.add_argument("--provider", default=None)
    ag_list.add_argument("--query", default=None)
    ag_list.add_argument("--status", default=None)
    ag_list.add_argument("--json", action="store_true", dest="as_json")

    ag_show = ag_sub.add_parser("show", help="show final output and provenance for one agent run")
    _add_agent_root_flags(ag_show)
    ag_show.add_argument("--selector", required=True)
    ag_show.add_argument("--full", action="store_true")
    ag_show.add_argument("--json", action="store_true", dest="as_json")
    ag_show.add_argument("--include-sensitive", action="store_true")

    ag_exp = ag_sub.add_parser("export", help="export a selected agent run bundle")
    _add_agent_root_flags(ag_exp)
    ag_exp.add_argument("--selector", required=True)
    ag_exp.add_argument("--out", required=True, dest="out_dir")
    ag_exp.add_argument(
        "--format",
        choices=("all", "markdown", "ansi", "html", "json"),
        default="all",
        dest="fmt",
    )
    ag_exp.add_argument("--include-sensitive", action="store_true")
    ag_exp.add_argument("--overwrite", action="store_true")

    ag_rep = ag_sub.add_parser("replay", help="print terminal replay scrollback for one agent run")
    _add_agent_root_flags(ag_rep)
    ag_rep.add_argument("--selector", required=True)
    ag_rep.add_argument("--no-color", action="store_true")
    ag_rep.add_argument("--include-sensitive", action="store_true")

    ag_wat = ag_sub.add_parser("watch", help="observe parent/subagent status snapshot")
    _add_agent_root_flags(ag_wat)
    ag_wat.add_argument("--once", action="store_true", default=True)
    ag_wat.add_argument("--json", action="store_true", dest="as_json")

    fore = sub.add_parser("forensics", help="run deterministic failure, cost, heatmap & git blame")
    fore.add_argument("src")
    fore.add_argument("--provider", choices=_PROVIDER_CHOICES, default="auto")
    fore.add_argument("--json", action="store_true", dest="as_json")

    ext = sub.add_parser("export-target", help="export to canvas, otlp, sharegpt, pr-card, or html")
    ext.add_argument("src")
    ext.add_argument("out_file")
    ext.add_argument(
        "--format", choices=export_targets.VALID_EXPORT_TARGETS, required=True, dest="fmt"
    )
    ext.add_argument(
        "--tier",
        choices=export_targets.VALID_REDACTION_TIERS,
        default="safe-share",
    )
    ext.add_argument("--provider", choices=_PROVIDER_CHOICES, default="auto")


def load_conversations_any(src: str, provider: str = "auto") -> list[Conversation]:
    """Load conversations from an export file/dir, a CSIR `.jsonl`, or a live harness file."""
    p = Path(src)
    eff = _detect_source_provider(p) if provider == "auto" else provider
    if eff == "csir":
        recs = [
            json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        return [csir_v2.csir_to_conversation(recs)]
    if eff == "claude":
        convs, _ = loaders.load_claude(src, "")
        return list(convs)
    if eff == "chatgpt":
        convs, _, _ = loaders.load_chatgpt(src)
        return list(convs)
    if eff == "codex":
        convs, _ = loaders.load_codex(src, "")
        return list(convs)
    if eff == "gemini":
        convs, _, _ = loaders.load_gemini(src)
        return list(convs)
    return [live_agents.load_standalone_conversation(src)]


def _detect_source_provider(path: Path) -> str:
    low = path.name.lower()
    if low.endswith((".jsonl", ".jsonl.zst", ".jsonl.zstd", ".pb", ".vscdb", ".db", ".md")):
        if low.endswith(".jsonl") and path.is_file():
            first = path.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
            if first and '"record_type"' in first[0] and '"csir/1.0"' in first[0]:
                return "csir"
        return "live"
    if path.is_file():
        head = path.read_text(encoding="utf-8", errors="replace")[:512]
        if '"chat_messages"' in head:
            return "claude"
        if '"mapping"' in head:
            return "chatgpt"
        if '"response_md"' in head or '"verb"' in head:
            return "gemini"
        return "codex"
    return "claude"


def _handle_polyglot(args: argparse.Namespace) -> int:
    if not os.path.exists(args.src):
        print(f"ERROR: no such file or directory: {args.src}", file=sys.stderr)
        return 1
    convs = load_conversations_any(args.src, args.provider)
    if not convs:
        print("ERROR: source yielded zero conversations", file=sys.stderr)
        return 3
    out = os.path.abspath(args.out_html)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    build.write_text(out, csir_v2.render_csir_polyglot_html(convs[0]))
    print("POLYGLOT_WRITTEN", args.out_html)
    return 0


def _handle_rehydrate(args: argparse.Namespace) -> int:
    if not os.path.isfile(args.src_html):
        print(f"ERROR: no such file: {args.src_html}", file=sys.stderr)
        return 1
    html_text = Path(args.src_html).read_text(encoding="utf-8")
    try:
        records = csir_v2.extract_csir_from_polyglot_html(html_text)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3
    if not csir_v2.verify_csir_integrity(records):
        print("ERROR: CSIR Merkle / hash-chain integrity verification failed", file=sys.stderr)
        return 3
    out = os.path.abspath(args.out_jsonl)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    ndjson = "\n".join(csir_v2.canonical_json_str(r) for r in records) + "\n"
    build.write_text(out, ndjson)
    ev_cnt = sum(1 for r in records if r.get("record_type") == "event")
    print("REHYDRATED_EVENTS", ev_cnt, "->", args.out_jsonl)
    return 0


def _handle_bridge(args: argparse.Namespace) -> int:
    roots = _roots_from_args(args)
    try:
        conv = csir_v2.load_conversation_via_session_ops(
            args.identifier,
            harness=args.harness,
            fallback_roots=roots or None,
        )
    except (FileNotFoundError, LookupError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    out = os.path.abspath(args.out_html)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    build.write_text(out, csir_v2.render_csir_polyglot_html(conv))
    print("BRIDGE_WRITTEN", args.out_html)
    return 0


def _handle_forensics(args: argparse.Namespace) -> int:
    if not os.path.exists(args.src):
        print(f"ERROR: no such file or directory: {args.src}", file=sys.stderr)
        return 1
    convs = load_conversations_any(args.src, args.provider)
    if not convs:
        print("ERROR: source yielded zero conversations", file=sys.stderr)
        return 3
    reports = [forensics.analyze_conversation_forensics(c).to_dict() for c in convs]
    heatmap = forensics.build_calendar_heatmap(convs)
    payload = {"sessions": reports, "calendar_heatmap": heatmap}
    if args.as_json:
        print(json.dumps(payload, indent=2))
    else:
        r0 = reports[0]
        cost0 = r0["cost"]
        print(
            f"FORENSICS id={r0['conversation_id']} health={r0['health']} "
            f"turns={r0['turn_count']} tools={r0['tool_call_count']} "
            f"errors={r0['tool_error_count']} cost_usd={cost0['estimated_cost_usd']}"
        )
    return 0


def _handle_export_target(args: argparse.Namespace) -> int:
    if not os.path.exists(args.src):
        print(f"ERROR: no such file or directory: {args.src}", file=sys.stderr)
        return 1
    convs = load_conversations_any(args.src, args.provider)
    rendered = export_targets.export_target(convs, fmt=args.fmt, tier=args.tier)
    out = os.path.abspath(args.out_file)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    build.write_text(out, rendered)
    print("EXPORT_TARGET_WRITTEN", args.fmt, args.out_file)
    return 0


def _catalog_from_cli_args(args: argparse.Namespace) -> list[live_agents.AgentDetail]:
    roots = _roots_from_args(args)
    wsl_root = getattr(args, "wsl_root", None)
    return live_agents.catalog_live_agents(roots, wsl_mount_root=wsl_root)


def _agents_list(args: argparse.Namespace) -> int:
    items = _catalog_from_cli_args(args)
    if args.provider:
        items = [d for d in items if d.summary.provider == args.provider]
    if args.status:
        items = [d for d in items if d.summary.status == args.status]
    if args.query:
        ql = args.query.lower()
        items = [
            d
            for d in items
            if ql in d.summary.name.lower()
            or ql in d.summary.title.lower()
            or ql in d.summary.id.lower()
        ]
    if args.as_json:
        out_rows = []
        for d in items:
            row = asdict(d.summary)
            row.pop("source_path", None)
            out_rows.append(row)
        print(json.dumps(out_rows, indent=2))
    else:
        for d in items:
            s = d.summary
            p_tag = f" parent={s.parent_id}" if s.parent_id else ""
            print(f"{s.provider}:{s.id} [{s.status}] {s.name} (tools={s.tool_count}{p_tag})")
    return 0


def _agents_show(args: argparse.Namespace) -> int:
    items = _catalog_from_cli_args(args)
    try:
        detail = live_agents.resolve_agent_selector(items, args.selector)
    except LookupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    out_txt = detail.final_output
    if not args.include_sensitive:
        out_txt = export_targets.redact_text_for_tier(out_txt, "safe-share")
    if args.as_json:
        s_dict = asdict(detail.summary)
        s_dict.pop("source_path", None)
        print(
            json.dumps(
                {
                    "summary": s_dict,
                    "final_output": out_txt or None,
                    "final_output_source": detail.final_output_source,
                },
                indent=2,
            )
        )
    else:
        print(f"AGENT {detail.summary.provider}:{detail.summary.id} [{detail.summary.status}]")
        print(out_txt or "(no final output)")
        if args.full:
            for idx, t in enumerate(detail.conversation.turns, 1):
                body = "\n".join(b.text for b in t.blocks if b.text)
                if not args.include_sensitive:
                    body = export_targets.redact_text_for_tier(body, "safe-share")
                print(f"--- Turn {idx} ({t.role}) ---\n{body}")
    return 0


def _agents_export(args: argparse.Namespace) -> int:
    items = _catalog_from_cli_args(args)
    try:
        detail = live_agents.resolve_agent_selector(items, args.selector)
        receipt = live_agents.export_agent_bundle(
            detail,
            args.out_dir,
            fmt=args.fmt,
            include_sensitive=args.include_sensitive,
            overwrite=args.overwrite,
        )
    except (LookupError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(receipt))
    return 0


def _agents_replay(args: argparse.Namespace) -> int:
    items = _catalog_from_cli_args(args)
    try:
        detail = live_agents.resolve_agent_selector(items, args.selector)
    except LookupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    text = live_agents.render_agent_ansi_replay(
        detail,
        color=not args.no_color,
        include_sensitive=args.include_sensitive,
    )
    print(text, end="")
    return 0


def _agents_watch(args: argparse.Namespace) -> int:
    items = _catalog_from_cli_args(args)
    snap = live_agents.watch_agents_snapshot(items)
    if args.as_json:
        print(json.dumps(snap, indent=2))
    else:
        for row in snap:
            print(
                f"[{row['status']}] {row['provider']}:{row['id']} "
                f"{row['name']} (tools={row['tool_count']})"
            )
    return 0


_AGENTS_DISPATCH: dict[str, Callable[[argparse.Namespace], int]] = {
    "list": _agents_list,
    "show": _agents_show,
    "export": _agents_export,
    "replay": _agents_replay,
    "watch": _agents_watch,
}


def _handle_agents(args: argparse.Namespace) -> int:
    sub_cmd = getattr(args, "agents_cmd", None)
    handler = _AGENTS_DISPATCH.get(str(sub_cmd or ""))
    if handler is None:
        print("ERROR: specify one of: list, show, export, replay, watch", file=sys.stderr)
        return 2
    return handler(args)


_CMD_DISPATCH: dict[str, Callable[[argparse.Namespace], int]] = {
    "polyglot": _handle_polyglot,
    "rehydrate": _handle_rehydrate,
    "bridge": _handle_bridge,
    "agents": _handle_agents,
    "forensics": _handle_forensics,
    "export-target": _handle_export_target,
}


def dispatch_wave6b(args: argparse.Namespace) -> int:
    """Dispatch any Wave 6B CLI subcommand."""
    return _CMD_DISPATCH[str(args.cmd)](args)
