"""`agent_session_renderer` — primary Python package namespace for Agent Session Renderer (`asr`).

Re-exports the engine modules while keeping `llm_anthology` 100% backward-compatible for
existing scripts, plugins, and archived polyglot bundles.
"""

from __future__ import annotations

from llm_anthology import (
    __version__,
    adapters,
    archive,
    audit,
    build,
    cli,
    corpus,
    csir_v2,
    dedup,
    demo,
    diff,
    discover,
    export,
    export_targets,
    forensics,
    index,
    ir,
    live_agents,
    loaders,
    maintenance,
    metadata,
    redact,
    render_html,
    render_md,
    research,
    sanitize,
    sidecar,
    sqlite_readonly,
    verify,
)

main = cli.main

__all__ = [
    "__version__",
    "adapters",
    "archive",
    "audit",
    "build",
    "cli",
    "corpus",
    "csir_v2",
    "dedup",
    "demo",
    "diff",
    "discover",
    "export",
    "export_targets",
    "forensics",
    "index",
    "ir",
    "live_agents",
    "loaders",
    "main",
    "maintenance",
    "metadata",
    "redact",
    "render_html",
    "render_md",
    "research",
    "sanitize",
    "sidecar",
    "sqlite_readonly",
    "verify",
]
