"""Cockpit sidecar: a stdio NDJSON JSON-RPC 2.0 engine over an llm_anthology corpus index.

The Electron/UI cockpit talks to this process over stdin/stdout — ONE compact JSON
object per line, each ``\\n``-terminated and flushed (NOT HTTP, NOT a socket). Every
request is ``{jsonrpc:"2.0",id,method,params}``; every reply is either
``{...,result}`` or ``{...,error:{code,message,data?}}``. The loop is deliberately
dumb and unkillable: one malformed line, one unknown method, one busy database — none
of them may crash the server, they each become a typed error response.

Layering
--------
The RPC surface is built ON the Phase-1 corpus API (``llm_anthology.corpus``): the thread
SPAWN GRAPH (threads + directed edges) is loaded into memory at construction via
``load_corpus`` (and REPLACED wholesale when a ``corpus.build`` ingest completes — see
that method); the contentless FTS5 index is queried live for search and stats; and
a single conversation transcript is re-parsed on demand from its rollout file via the
Codex rollout adapter. ``dispatch`` is a pure function of ``(method, params)`` so every
handler is testable WITHOUT real stdio; ``serve`` is the thin readline loop on top.

THREADING. Everything here answers on the single request thread EXCEPT the ``corpus.build``
worker, which runs the ingest on a background thread so a multi-minute build cannot hold
the client's one mutex-guarded stdio pipe. That worker touches only its own job record
(lock-guarded) and its own sqlite connection; ``self.conn`` is request-thread-only, because
``corpus.open_index`` uses sqlite3's default ``check_same_thread=True``.

Method status (all implemented; honest caveats inline)
------------------------------------------------------
* ``health.ping``      — FULL. Works even with no index attached (``corpus_ready`` False).
* ``corpus.stats``     — FULL. ``records`` = SUM(turn_count) and ``bytes`` = SUM(char_count)
                         over the index; the raw 2.2M-event count is NOT retained by the
                         index, so these are the honest index-computable aggregates.
* ``corpus.create``    — FULL. Initialise an EMPTY index at ``index_path`` and close it. The
                         explicit CREATE verb, and the ONLY data method that works with no
                         corpus attached — a user making their FIRST corpus has nothing open
                         by definition. It exists because the Rust ``open_corpus`` refuses a
                         path that is not an existing file (so "open" can never resurrect a
                         moved corpus as an empty one), which otherwise leaves no way to make
                         a new corpus in-app. Refuses to CLOBBER an existing file (-32006, a
                         code of its own so a UI can offer "open that one instead?"), refuses
                         UNC/relative, and refuses a missing parent rather than creating one.
* ``corpus.build``     — FULL, and the ONLY ingest surface (before it, the app could display
                         a corpus but never create one). NON-BLOCKING: it validates, starts
                         the ingest on a background thread and returns a job handle, because
                         the client is one mutex-guarded stdio pipe and a blocking build
                         would freeze every other RPC for the length of the ingest. ONE job
                         at a time (a second start -> -32004). THREE opt-in source roots —
                         ``sessions_root``, ``grok_root``, ``claude_root`` — at least one
                         named, each refused if UNC/relative, NONE defaulted: defaulting is how
                         ``loaders.load_corpus`` would otherwise read the owner's LIVE Codex
                         store. An in-memory index -> -32005 (the worker reopens the index
                         BY PATH, and a second connect to ':memory:' is a different
                         database). NO CANCEL is offered, deliberately — the reason and the
                         resumable-restart that stands in for it are in the section comment
                         on the handlers.
* ``corpus.build_status`` — FULL. Poll-safe at any time, including before any build (that
                         reads back ``{"state":"idle"}`` rather than an error).
                         ``indexed_conversations`` is a LIVE count from the index, so it
                         climbs as the worker commits chunks; per-file ingest errors are
                         surfaced (basenamed + sanitized), never swallowed. After a terminal
                         build (done OR failed — a failed one can still have committed the
                         graph) the request thread RE-READS the graph from the index, so an
                         incremental ingest shows the union of every build rather than only
                         the last one.
* ``graph.roots``      — FULL. ``order`` in {created(default)|recent|title}; limit/offset.
* ``graph.children``   — FULL.
* ``graph.subtree``    — FULL. Optional ``depth`` cap; cycle/diamond-safe.
* ``graph.ancestors``  — FULL. All spawn-ancestors, nearest first.
* ``graph.diff``       — FULL. Structural delta between two corpora. Each side is an
                         on-disk index path (``old_index`` / ``new_index``), a time-travel
                         snapshot of the loaded corpus as-of a birth ms (``as_of_a`` /
                         ``as_of_b``, via ``llm_anthology.timetravel.corpus_as_of``), or — when
                         neither is given — the corpus this sidecar already holds (so
                         ``{}`` is the empty self-diff). A named path must already exist (a
                         diff never creates one) and is read via SELECT only, so the corpus
                         data it holds is never modified; supplying a path AND an as-of for
                         one side is ambiguous (-32602). The DTO carries added/removed
                         node-id + edge sets and a per-field changed-node map; changed
                         ``rollout_path``s are basenamed and every changed free-text value
                         is sanitized. In the time-travel form ``changed_nodes`` is always
                         empty — both snapshots view one immutable corpus.
* ``graph.rollup``     — FULL. ``{thread_id: RollupMetrics}`` over every graph node — the
                         node's own plus its whole-subtree token/count/depth totals,
                         diamond-deduped and cycle-safe (see ``llm_anthology.rollup``). Counts and
                         graph shape only; no conversation text crosses.
* ``graph.timeline``   — FULL. ``{events, min_ms, max_ms, undated_count}`` — the sorted
                         distinct dated node births, their range, and the undated-NODE
                         count over the SAME node set graph.at views (threads UNION edge
                         endpoints, so a dangling endpoint counts as undated — matching the
                         frozen contract; see ``llm_anthology.timetravel.timeline``). Ints/None only.
* ``graph.at``         — FULL. The spawn graph AS-OF ``as_of_ms`` (a time-travel snapshot):
                         nodes born by T (undated/dangling always present) + edges whose
                         CHILD is born by T, projected exactly like graph.subtree.
                         child_count/depth are computed OVER THE SNAPSHOT, so the moment is
                         internally coherent (a node's fan-out matches its visible edges).
* ``export.plan``      — FULL. A dry-run tally ``{node_count, edge_count,
                         conversation_count, est_bytes, mode, credential_scan}`` of what
                         ``export.run`` ACTUALLY writes — the GRAPH only, so
                         ``conversation_count`` is 0 and ``est_bytes`` is the serialized
                         graph's byte size for the REQUESTED ``mode`` (NOT a transcript
                         Σ char_count that this bite never bundles). No filesystem access.
                         This is the PRE-WRITE warning surface (G-5): ``credential_scan``
                         carries the credential-shape findings for the artifact that mode
                         would write, plus the coverage-limit sentence saying the scan
                         matches SHAPES only and is blind to personal and medical content —
                         so an empty findings list is not a safety verdict.
* ``export.run``       — FULL. Writes the spawn-graph artifact to a drive-absolute-local
                         ``dest_path`` (UNC/network + relative + parent-traversal rejected)
                         and returns ``{ok, graph_gate, transcript_gate, mode,
                         credential_scan, written_path?}``, gate-enforced by
                         ``llm_anthology.export.export_with_gate``. This bite exports the
                         GRAPH only (the sidecar holds no rendered transcripts), so
                         ``transcript_gate`` is vacuously true. Optional ``mode``
                         (``"full"`` default | ``"shareable"`` — G-6: drop the ``preview``
                         excerpt, relativize ``cwd``/``rollout_path`` to ``~``, keep
                         structure/title/repo/branch) and optional ``scrub`` (bool, default
                         False — G-5: warn only, never silently mutate). Both fail closed at
                         -32602 on an unrecognized value.
* ``search.query``     — FULL match / paging / D-3 facets. ``provider``, ``since`` and
                         ``until`` narrow the set (dates are ``YYYY[-MM[-DD]]``, inclusive
                         at whatever width is given); ``histogram`` asks for a
                         hits-over-time roll-up of the WHOLE filtered set. ``snippet`` is
                         the (sanitized) title — the FTS index is CONTENTLESS, so no body
                         span is retrievable — and ``score`` stays POSITIONAL over a
                         bm25-ordered page: G-4 gave ``rank`` a real signal, so the ORDER is
                         relevance now, ``conversation_id`` breaking ties for the total
                         order that makes ``LIMIT``/``OFFSET`` partition the result set.
* ``thread.get``       — FULL metadata. ``rollout_path`` is withheld from the wire (a
                         local FS path) and surfaced only as ``has_rollout: bool``.
* ``conversation.get`` — FULL re-parse from EVERY rollout leg the index recorded for the
                         conversation, folded with the ingest's own merge policy, so the
                         transcript spans what the FTS body was built from; a documented
                         ``{available:false,reason}`` stub when no leg is readable. Never
                         raises on a bad file — it degrades to the stub.
* ``research.synthesize``     — FULL. TWO-TIER synthesis over the corpus. The default
                         tier (``tier:"cloud"``, or absent) redacts EVERY indexed
                         conversation to a ``redact.MetadataView`` and hands ONLY that
                         allowlist to the corpus-blind research plane
                         (``research.synthesize_over_metadata``): a cloud LLM may be the
                         backend, and it never sees a body/PII/local path — only
                         sanitized metadata + aggregate counts. ``tier:"local"`` runs the
                         LOCAL tier instead: it re-parses rollouts to synthesize over RAW
                         transcript text and feeds a LOCAL backend that never egresses, so
                         raw content is deliberately kept on-box. Any other ``tier`` ->
                         -32602. Returns ``{tier, summary, conversation_count}`` (summary
                         sanitized on the way back out).
* ``research.extract_entities`` — FULL. Metadata-only, exactly like the cloud tier of
                         synthesize: redact -> MetadataView -> ``research.extract_entities``.
                         Returns ``{entities, conversation_count}`` (each entity sanitized).

* ``metadata.get`` / ``metadata.set`` / ``metadata.clear`` / ``metadata.search`` /
  ``metadata.tags`` — FULL. The app-owned annotation layer absorbed from
                         codex-session-manager: alias / tags / notes per conversation.
                         ``set`` is a PARTIAL update — an omitted field is left unchanged,
                         an explicit ``""`` (or ``[]``) clears it — because the cockpit
                         edits one field at a time and a per-field call must not blank its
                         siblings. ``search`` matches ANNOTATIONS ONLY (never message
                         bodies), ANDing ``text`` and ``tag``, and returns [] for a blank
                         query rather than the whole catalogue. These annotations are
                         LOCAL-ONLY: they are deliberately absent from
                         ``redact.MetadataView``, so they can never ride the cloud research
                         plane. ``metadata`` never opens a session file, so no annotation
                         write can mutate the owner's originals.

* ``dedup.scan`` / ``dedup.sessions`` — FULL. The Codex physical-copy -> logical-session
                         collapse absorbed from codex-session-manager. ``scan`` walks the
                         known stores under an EXPLICIT ``codex_home`` (required, and
                         refused if UNC or relative — a UNC root would emit outbound
                         SMB/NTLM), consolidates, persists, and returns counts including
                         ``flagged_truncated``. ``sessions`` returns the view, re-deriving
                         the canonical choice rather than trusting the stored flag. A VIEW,
                         never a delete: every copy stays listed in ``duplicate_paths``, and
                         ``has_larger_copy`` reports when the canonical copy is a truncated
                         prefix of a sibling it demoted.

* ``maintenance.plan`` / ``maintenance.execute`` / ``maintenance.restore`` /
  ``maintenance.runs`` — FULL, and the ONLY DESTRUCTIVE surface in the engine. ``plan`` is
                         PURE (it creates nothing, not even the checkpoint directory) and
                         returns a preview plus a SINGLE-USE HANDLE. ``execute`` runs the
                         handle: ``apply`` defaults to False, so the destructive act is
                         always an explicit second step, and it refuses without the exact
                         typed confirmation. ``restore`` rolls a checkpoint back (also
                         dry-run by default). ``runs`` is the audit ledger.
                         THE CLIENT NEVER SENDS A PREVIEW BACK — see the section comment on
                         the handlers. ``maintenance`` validates paths against the roots
                         carried inside the preview, which is sound in-process and unsound
                         the moment a preview can be rebuilt from client JSON, so the server
                         keeps its own preview object and the forged-preview class cannot be
                         expressed at all. Every caller-supplied root is additionally refused
                         at this edge if UNC (an outbound SMB/NTLM vector) or relative.

Privacy (HARD): every free-text field derived from user/model content — a title, a
preview, a search snippet, a transcript block, a tool payload — passes through
``llm_anthology.sanitize.sanitize_for_copy`` before crossing the wire, so a hidden-unicode
prompt-injection channel in the corpus cannot be relayed into the next agent. ``stats``
and ``graph.*`` are aggregate/metadata only; a full transcript crosses only for the one
conversation the user explicitly opened, and even then it is sanitized.

Research plane / ACL split (Phase-4, HARD). ``llm_anthology.research`` is a SEPARATE, corpus-blind
surface: the ONLY conversation data it may feed a cloud LLM is the sanitized metadata
allowlist. This sidecar ENFORCES that split BY CONSTRUCTION — the cloud research handlers
build a ``list[redact.MetadataView]`` via ``_metadata_views`` (``redact.to_metadata_view``
per row) and pass ONLY that to ``research``; a ``Corpus``, a sqlite row, an FTS body, a
``rollout_path`` or any raw text is NEVER handed to the research plane. ``research`` itself
imports ``MetadataView`` for typing only, so it has no runtime path back to the raw corpus.
The one tier that reads raw content — ``tier:"local"`` — bypasses ``research`` entirely and
feeds a LOCAL, no-egress backend. Backends are injected at construction (``research_backend``
/ ``local_backend``); both default to a no-network ``research.MockBackend`` placeholder, so
an unconfigured host synthesizes nothing rather than reaching the network.
"""

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from dataclasses import asdict
from datetime import datetime

from llm_anthology import (
    __version__,
    corpus,
    dedup,
    diff,
    discover,
    export,
    ir,
    loaders,
    maintenance,
    metadata as metadata_store,
    redact,
    research,
    rollup,
    sanitize,
    timetravel,
)
from llm_anthology.adapters import claude_code, codex_rollout, grok

# Per-provider single-conversation readers: (module, function name, existence check).
#
# `exists` differs per provider because "the rollout is there" is a different question for
# each: Codex and Claude Code store a FILE path, Grok stores a session DIRECTORY. One shared
# `os.path.isfile` guard is what made every Grok conversation report itself as missing.
#
# The parser is held as a NAME and resolved with getattr at call time, not captured here as
# a function object. Everything else in this module is reached through a live module
# attribute (`export.serialize_graph`, `loaders.load_corpus`), and the tests patch those
# module attributes accordingly; a table of bound functions would silently ignore such a
# patch, so a test could pass while exercising the real parser it believed it had replaced.
#
# A provider ABSENT from this table has no per-conversation reader at all — the export
# formats (chatgpt/claude/gemini/codex export) put many conversations in one file, so a path
# does not identify one. Absent is a real, reported answer, never a fall-through to a default
# parser. `tests/test_sidecar_reparse.py` asserts that over every `discover.PROVIDERS` entry,
# so the next adapter added cannot silently inherit somebody else's parser.
_REPARSERS = {
    "codex": (codex_rollout, "parse_rollout_file", os.path.isfile),
    "claude-code": (claude_code, "parse_transcript_file", os.path.isfile),
    "grok": (grok, "parse_session", os.path.isdir),
}

#: (export provider, the param naming its optional SECOND path or "" for none).
#:
#: Mirrors `cli._export_specs` and the `--<provider>-export` flag set ONE FOR ONE, which is
#: deliberate: `loaders.ingest_exports` shipped with G-1 and worked — driven export ->
#: index -> search -> read — but had callers only in `cli.py`, so the APP could not import
#: a downloaded export at all. The missing piece was this seam, not the ingest, and a new
#: nested parameter shape here would have made the two surfaces disagree about what naming
#: a source looks like. Providers and second paths are `loaders.EXPORT_PROVIDERS` and
#: `loaders._EXPORT_SECOND_PATH`; `test_the_export_params_match_the_loader_vocabulary`
#: checks this table against them so a fifth provider cannot be added on one side only.
_EXPORT_PARAMS = (
    ("chatgpt", "chatgpt_projects"),
    ("claude", ""),
    ("codex", ""),
    ("gemini", "gemini_harvest"),
)

#: Every export param, primary and second, in refusal order. Read unconditionally so a
#: wrong TYPE is a caller bug rather than a silently skipped source.
_EXPORT_KEYS = tuple(
    key
    for provider, second in _EXPORT_PARAMS
    for key in ((provider + "_export",) + ((second,) if second else ()))
)

#: The one export param that is NOT existence-checked, and why it must stay that way.
#:
#: `--gemini-harvest` is a grouping HINT, not a corpus: `load_gemini` reports a
#: named-but-absent harvest as an ERROR and still falls back to the labelled provisional
#: grouping. Hard-failing it at this boundary would make that documented, tested path
#: unreachable from the app — exactly the exemption `cli.py:222-224` already carves out by
#: checking only `src`, `chatgpt_projects` and each spec's PRIMARY path. It is still
#: PATH-GUARDED: a UNC harvest is an outbound SMB/NTLM vector whether or not it exists.
_EXPORT_EXISTENCE_EXEMPT = frozenset({"gemini_harvest"})

# App-specific JSON-RPC error codes (standard codes -32700/-32600/-32601/-32602/-32603
# are used directly where they apply).
CORPUS_NOT_INDEXED = -32000
THREAD_NOT_FOUND = -32001
DB_BUSY = -32002
# A maintenance request the safety model REFUSED. Distinct from -32602: the params were
# well-formed, the operation was declined (unconfirmed, out of the store root, a plan that
# collides with itself, a stale plan). A client must be able to tell those apart.
MAINTENANCE_REFUSED = -32003
# A second corpus.build while one is still running. Well-formed, but only one ingest may
# own the index at a time — the client should poll corpus.build_status, not retry.
BUILD_IN_PROGRESS = -32004
# corpus.build cannot run against THIS engine: the attached index has no on-disk file (an
# in-memory database), so the worker has nothing to reopen. Not retryable.
BUILD_UNAVAILABLE = -32005
# corpus.create was asked to make an index where a file already exists. Distinct from
# -32602 on purpose: the path is perfectly valid, it is simply already taken, and only a
# separate code lets a UI offer "open that one instead?" rather than "bad path".
CORPUS_EXISTS = -32006

# The attached index is a shape THIS build cannot open — today a pre-G-4 (version 1) index,
# which is what every shipped build wrote. Distinct from CORPUS_NOT_INDEXED, and the
# distinction is the whole point: "not indexed" sends a user hunting for a missing file, when
# the file is present, intact, and merely old. Before this code existed the process did not
# get as far as answering — `corpus.open_index` raised out of `main` and the cockpit spawned
# a corpse: exit 1, ZERO bytes on stdout, an `IndexRebuildRequired` traceback nothing caught
# (measured against a synthetic v1 index). Decision G-2 says a user's corpus must survive an
# upgrade; a stack trace is the least survivable form that can take.
INDEX_REBUILD_REQUIRED = -32007

# Order vocabulary is owned by _order_nodes (unused global removed for CodeQL).

# The LOCAL synthesis tier's instruction. This tier reads RAW transcript text and feeds
# a LOCAL backend only, so the prompt never leaves the machine — it is deliberately NOT
# the sanitized-metadata prompt the cloud research plane builds.
_LOCAL_INSTRUCTION = (
    "LOCAL TIER (stays on this machine, never sent to any cloud backend): summarize "
    "the following RAW conversation transcripts."
)


class RpcError(Exception):
    """A JSON-RPC error carrying a numeric code and optional structured ``data``."""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


# ------------------------------------------------------------------- pure helpers


def _dumps(obj):
    """One compact NDJSON line (no spaces, UTF-8 preserved, no trailing newline)."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def _error_response(rid, code, message, data=None):
    """A JSON-RPC error envelope; ``data`` is omitted entirely when None."""
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": error}


def _clean(s):
    """Strip hidden/dangerous unicode from a string bound for the wire."""
    return sanitize.sanitize_for_copy(s)


def _sanitize_tree(obj):
    """Recursively sanitize every string inside a JSON-ish value; other types pass."""
    if isinstance(obj, str):
        return _clean(obj)
    if isinstance(obj, dict):
        return {k: _sanitize_tree(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_tree(v) for v in obj]
    return obj


def _redact_paths(meta):
    """Copy ``meta`` with any absolute ``rollout_path`` reduced to its basename, so the
    local filesystem layout never crosses the wire."""
    result = dict(meta)
    if result.get("rollout_path"):
        result["rollout_path"] = os.path.basename(result["rollout_path"])
    return result


def _to_ms(s):
    """An ISO-8601 timestamp -> epoch milliseconds, or None if absent/unparseable. A
    trailing 'Z' is normalised to +00:00 (datetime.fromisoformat rejects 'Z' on the
    Python versions this project supports)."""
    if not isinstance(s, str) or not s:
        return None
    text = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        return int(datetime.fromisoformat(text).timestamp() * 1000)
    except ValueError:
        return None


def _spawn_edge(edge):
    """A SpawnEdge -> its wire DTO; empty ``status`` is omitted."""
    dto = {"parent": edge.parent_thread_id, "child": edge.child_thread_id}
    if edge.status:
        dto["status"] = edge.status
    return dto


def _opt_int(params, key, default):
    """An optional non-negative-integer param; absent -> default, malformed -> -32602.
    Booleans are rejected even though ``bool`` is an ``int`` subclass."""
    if key not in params:
        return default
    value = params[key]
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RpcError(-32602, "%s must be a non-negative integer" % key)
    return value


def _req_str(params, key):
    """A required non-empty string param; anything else -> -32602."""
    value = params.get(key)
    if not isinstance(value, str) or not value:
        raise RpcError(-32602, "%s must be a non-empty string" % key)
    return value


def fts_match_expression(raw):
    """Turn arbitrary user text into an FTS5 MATCH expression that cannot raise.

    THE BUG THIS FIXES. The query string was bound straight into ``MATCH ?``. The binding was
    never an injection risk — it is a real parameter — but FTS5 parses the BOUND VALUE as a
    query *expression*, so ordinary typing crashes the search. Measured against the live
    index, every one of these raised ``sqlite3.OperationalError`` rather than returning
    results:

        foo(          fts5: syntax error near ""
        a AND         fts5: syntax error near ""
        "unclosed     unterminated string
        NEAR/         fts5: syntax error near "/"
        *             unknown special query
        a OR OR b     fts5: syntax error near "OR"

    A user typing a bracket got an exception. That is the whole defect.

    THE FIX, and its deliberate trade-off. Each whitespace-separated token becomes a QUOTED
    PHRASE, with embedded quotes doubled per FTS5's own escaping rule, and the phrases are
    ANDed implicitly. A quoted phrase is opaque to the FTS5 expression parser, so no input can
    reach it as syntax — which is what makes this total rather than a list of patched cases.

    The cost is that FTS5's operator vocabulary (AND/OR/NOT/NEAR, parentheses) stops being
    reachable from the search box, and typing AND now searches for the word "and". That is the
    right default for a box labelled "Search conversations…": the overwhelmingly common input
    is words, and today those same operators are mostly a way to crash it. Prefix search is
    kept, because ``foo*`` is a thing people genuinely type and FTS5 supports ``"foo"*``.

    ONE PIECE OF SYNTAX IS NOW ADMITTED: a DOUBLE-QUOTED phrase (CF-13). ``"alpha bravo"``
    matches those words adjacently; unquoted input is unchanged, still per-token and ANDed.
    Quotes were chosen because they are the one search-box convention users already know, and
    because admitting them costs nothing structurally — the terms inside still come from
    `_tokenize`, so the no-input-reaches-the-parser property is exactly as total as before.
    AND/OR/NOT/NEAR and parentheses stay out for the opposite reason: admitting THEM would
    reopen the expression surface that made ``foo(`` and ``a OR OR b`` crash.

    THIS IS SAFE ONLY BECAUSE detail=none IS UNREACHABLE, and that was verified by execution,
    not by reading the schema comment that claims it: a ``detail=none`` index raises
    ``fts5: phrase queries are not supported``, which is the very crash class this function
    prevents. `corpus.SCHEMA_VERSION` is 2 and `corpus._ADDITIVE_FROM` is EMPTY, so a
    version-1 (``detail=none``) index is refused by `corpus.open_index` with
    `IndexRebuildRequired` instead of being opened — driven against a hand-built one, which
    was refused. `test_a_detail_none_index_cannot_be_opened_at_all` pins it, because if that
    ever stops being true every phrase emitted here becomes a crash.

    WHY EACH QUOTED TERM WAS SPLIT TO A SINGLE TOKEN. Quoting alone was not enough, and the
    first version of this function was wrong in a way that mattered. ``corpus.py`` built the
    index ``detail=none`` (a measured choice: p95 33ms over 2.2M records), and **detail=none
    cannot execute phrase queries at all** — ``fts5: phrase queries are not supported``.
    A quoted string holding two tokens IS a phrase. So ``"file.py"`` still raised, because the
    tokenizer splits it into ``file`` + ``py``. Every path, hyphenated word, apostrophe and
    version number a user types was still a crash, which is most of what people search for in
    a corpus of coding sessions. G-4 removed that constraint — see the note below.

    The terms are therefore split on the tokenizer's own boundary before quoting, so no term
    can ever be a phrase. The split rule is "runs of alphanumerics", which is unicode61's
    documented separator rule; it was checked against SQLite's actual tokenizer over 32 inputs
    (ASCII punctuation, paths, URLs, CJK, RTL, fullwidth, emoji, soft hyphen) and agreed on
    32/32, while a deliberately-wrong rule disagreed on 14/32 — so the check can fail.
    (`.scratch/probe_tokenizer.py`.)

    Consequence worth stating plainly: ``file.py`` searches for ``file`` AND ``py``, not the
    exact string — a CHOICE now, not a limit: G-4 rebuilt at ``detail=full``, so the engine
    DOES run phrase queries; exposing them is a search-box syntax call, not made here.

    Returns "" for input with no usable token, which the caller must treat as "no results"
    rather than passing on — an empty MATCH is itself a syntax error.
    """
    parts = []
    for text, quoted, quoted_prefix in _split_quoted(raw or ""):
        if quoted:
            # A PHRASE: every term inside ONE pair of quotes, so FTS5 matches them
            # adjacently. Still opaque to the expression parser — the terms come from
            # `_tokenize`, so no character that could BE syntax survives into it.
            terms = _tokenize(text)
            if not terms:
                continue  # `""` — an empty phrase is a syntax error
            parts.append('"%s"%s' % (" ".join(terms), "*" if quoted_prefix else ""))
            continue
        for token in text.split():
            # A trailing "*" is the user asking for a prefix match; it binds to the last term.
            prefix = token.endswith("*")
            terms = _tokenize(token)
            if not terms:
                continue
            for term in terms[:-1]:
                parts.append('"%s"' % term)
            parts.append('"%s"*' % terms[-1] if prefix else '"%s"' % terms[-1])
    return " ".join(parts)


def _split_quoted(raw):
    """`raw` -> [(text, is_quoted, prefix)] segments, splitting on double quotes.

    AN UNTERMINATED QUOTE IS CLOSED FOR THE USER rather than refused. `"unclosed` is one of
    the measured crashers, and admitting quote syntax must not re-admit it: half-typed input
    is the NORMAL state of a search box, since the user is mid-keystroke between the opening
    quote and the closing one. Refusing it would make the box flicker an error while someone
    types the very syntax this function exists to accept.

    A `*` immediately after a CLOSING quote is a prefix on the phrase's last token
    (`"foo bar"*`, valid FTS5). A `*` anywhere else inside the quotes is just a separator,
    like every other non-alphanumeric.
    """
    out, i, n = [], 0, len(raw)
    while i < n:
        opened = raw.find('"', i)
        if opened < 0:
            out.append((raw[i:], False, False))
            break
        if opened > i:
            out.append((raw[i:opened], False, False))
        closed = raw.find('"', opened + 1)
        if closed < 0:
            out.append((raw[opened + 1 :], True, False))
            break
        prefix = closed + 1 < n and raw[closed + 1] == "*"
        out.append((raw[opened + 1 : closed], True, prefix))
        i = closed + 2 if prefix else closed + 1
    return out


def _tokenize(text):
    """Split `text` the way FTS5's unicode61 tokenizer does: runs of alphanumerics.

    Everything else is a separator, so the result can never contain a character that would
    reach the FTS5 expression parser — which is what makes quoting the terms safe rather than
    merely usual. See `fts_match_expression` for how this rule was verified.
    """
    out, cur = [], []
    for ch in text:
        if ch.isalnum():
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def _opt_str(params, key):
    """An optional string param: absent or empty -> "", wrong type -> -32602.

    Absent and empty collapse to the same thing deliberately. For an opt-in source root,
    "the caller did not name this source" and "the caller named it as an empty string" are
    the same intent, and treating the empty string as a VALID path would send a globbing
    adapter at the process's cwd. A non-string is still an error, because that is a caller
    bug rather than an omission.
    """
    if key not in params or params[key] is None:
        return ""
    value = params[key]
    if not isinstance(value, str):
        raise RpcError(-32602, "%s must be a string" % key)
    return value


def _req_int(params, key):
    """A required integer param; missing / non-int / bool -> -32602. Booleans are
    rejected even though ``bool`` is an ``int`` subclass, and a float is rejected too —
    a birth cutoff is an epoch-ms integer."""
    if key not in params:
        raise RpcError(-32602, "%s must be an integer" % key)
    value = params[key]
    if not isinstance(value, int) or isinstance(value, bool):
        raise RpcError(-32602, "%s must be an integer" % key)
    return value


def _reject_unc_spelling(path, label):
    """Reject a UNC / network path (``\\\\host\\share`` — a crafted target coerces an
    outbound SMB/NTLM auth, the Windows hash-leak class).

    Separate from :func:`_reject_nonlocal_path` because it must be judged on the path AS
    WRITTEN. A caller that resolves first destroys the evidence on POSIX: ``\\\\host\\share``
    contains no separator there, so it is an ordinary RELATIVE filename and
    ``os.path.abspath`` prepends the cwd, producing
    ``/current/dir/\\\\host\\share`` — no longer UNC-shaped, and absolute, so both checks
    below pass something they should have refused. On Windows ``abspath`` preserves the UNC
    prefix, which is why a Windows-only check of that ordering reported it safe; the CI
    Linux and macOS legs are what disproved it."""
    if path.replace("/", "\\").startswith("\\\\"):
        raise RpcError(-32602, "%s must be a local path, not a UNC/network path" % label)


def _reject_nonlocal_path(path, label):
    """Guard ANY caller-supplied filesystem path BEFORE any filesystem access: reject a
    UNC / network path and any non-absolute path. Drive-absolute local paths only.

    Pass the path AS THE CALLER GAVE IT. If a caller needs to absolutize first (only
    ``_reparse_rollout`` does, and it says why), it must run :func:`_reject_unc_spelling`
    on the raw value BEFORE resolving.

    Labelled so every path-bearing method reports in its own terms; the concrete modules
    (``export``, ``maintenance``) then re-check UNC + parent-traversal + confinement as
    defence in depth, because a guard that lives only at the RPC edge is one refactor away
    from being bypassed."""
    _reject_unc_spelling(path, label)
    if not os.path.isabs(path):
        raise RpcError(-32602, "%s must be an absolute local path" % label)


def _reject_nonlocal_dest(dest_path):
    """The export-destination spelling of :func:`_reject_nonlocal_path`."""
    _reject_nonlocal_path(dest_path, "dest_path")


def _now_ms():
    """Wall-clock epoch milliseconds — the same unit every ``*_at_ms`` field on this wire
    uses, so a UI can subtract a job's start from a node's birth without converting."""
    return int(time.time() * 1000)


def _default_build_runner(fn):
    """Run ``fn`` on a fresh DAEMON thread and return it (the caller ignores the handle;
    the tests join it, which is how the threaded path is asserted without a sleep).

    DAEMON is deliberate: an ingest of 13k files must never hold the interpreter open at
    shutdown. Abandoning it mid-run is safe because ``index.build_index`` commits and
    advances its checkpoint after every chunk, so the index is left valid-but-partial and
    the next build RESUMES from the last committed batch rather than restarting."""
    thread = threading.Thread(target=fn, name="corpus-build", daemon=True)
    thread.start()
    return thread


def _build_error(err):
    """One ingest error dict -> its wire form. The ``file`` key is a local filesystem path
    (it embeds the owner's username), so it is reduced to a basename exactly like every
    other path on this surface, and every remaining value is sanitized — a malformed
    rollout is attacker-influenced text and must not relay a hidden-unicode payload.

    ``file`` is indexed directly rather than guarded: every producer sets it — the rollout
    parser (codex_rollout.py:392, :392, :488) and ALSO loaders' own ``_ingest_docs`` /
    ``_admit`` and the Grok and Claude Code adapters, which this list used to omit — so a
    guard here would be unreachable, and a new producer should fail LOUD, not leak a path."""
    projected = dict(err)
    projected["file"] = os.path.basename(projected["file"])
    return _sanitize_tree(projected)


def _raw_transcript(conv):
    """Every block's RAW text in an ir.Conversation, joined. This is UNSANITIZED,
    NON-allowlisted body content — it feeds ONLY the LOCAL synthesis tier, which never
    egresses, so raw bodies/PII are intentionally kept here rather than stripped."""
    return "\n".join(block.text for turn in conv.turns for block in turn.blocks)


# -------------------------------------------------------------------- the engine


class Sidecar:
    """Holds the opened index (may be None) + the in-memory thread graph, and answers
    JSON-RPC requests. ``conn`` None means no corpus is attached: ``health.ping`` still
    works (reporting ``corpus_ready`` False) while every data method returns -32000."""

    def __init__(
        self, conn, research_backend=None, local_backend=None, build_runner=None, corpus_error=""
    ):
        # WHY A REASON AND NOT JUST `conn is None`. Both mean "no corpus attached", but they
        # are different situations for a USER: nothing was named, versus a real index that
        # this build cannot open. Collapsing them is what made a version-1 index report
        # "corpus not indexed" — sending someone to look for a file that is sitting right
        # there. Empty string is the ordinary no-corpus case.
        self.corpus_error = corpus_error
        self.conn = conn
        self.corpus = corpus.load_corpus(conn) if conn is not None else corpus.Corpus()
        # The metadata layer owns its OWN table, created idempotently here rather than in
        # corpus.py's schema, so the annotation store is additive over any existing index.
        if conn is not None:
            metadata_store.ensure_schema(conn)
            dedup.ensure_schema(conn)
            maintenance.ensure_schema(conn)
        # Previews the SERVER produced, held by handle. See _maintenance_plan for why the
        # client is never allowed to hand a preview back.
        self._plans = {}
        self._next_plan_id = 1
        # The cloud research plane's egress backend and the LOCAL tier's on-box backend.
        # Both default to a no-network placeholder, so an unconfigured host reaches the
        # network for neither; a real cockpit host injects the concrete backends.
        self.research_backend = (
            research.MockBackend() if research_backend is None else research_backend
        )
        self.local_backend = research.MockBackend() if local_backend is None else local_backend
        # The corpus.build job slot. AT MOST ONE ingest exists at a time, so a single slot
        # (rather than a registry) is the whole model — see _corpus_build. `_build_lock`
        # guards every field of `_build_job` because the worker THREAD writes it while the
        # request thread reads it; nothing else in this class is shared across threads.
        self._build_lock = threading.Lock()
        self._build_job = None
        self._next_build_id = 1
        # How the ingest is run. Injected so a test can execute it inline or capture it and
        # control the interleaving; production spawns a daemon thread.
        self._build_runner = _default_build_runner if build_runner is None else build_runner
        self._handlers = {
            "health.ping": self._health_ping,
            "corpus.stats": self._corpus_stats,
            "corpus.create": self._corpus_create,
            "sources.discover": self._sources_discover,
            "corpus.build": self._corpus_build,
            "corpus.build_status": self._corpus_build_status,
            "graph.roots": self._graph_roots,
            "graph.children": self._graph_children,
            "graph.subtree": self._graph_subtree,
            "graph.ancestors": self._graph_ancestors,
            "graph.diff": self._graph_diff,
            "graph.rollup": self._graph_rollup,
            "graph.timeline": self._graph_timeline,
            "graph.at": self._graph_at,
            "export.plan": self._export_plan,
            "export.run": self._export_run,
            "search.query": self._search_query,
            "thread.get": self._thread_get,
            "conversation.get": self._conversation_get,
            "conversation.list": self._conversation_list,  # why 2/line: the handler
            "research.synthesize": self._research_synthesize,
            "research.extract_entities": self._research_extract_entities,
            "metadata.get": self._metadata_get,
            "metadata.set": self._metadata_set,
            "metadata.clear": self._metadata_clear,
            "metadata.search": self._metadata_search,
            "metadata.tags": self._metadata_tags,
            "dedup.scan": self._dedup_scan,
            "dedup.sessions": self._dedup_sessions,
            "maintenance.plan": self._maintenance_plan,
            "maintenance.execute": self._maintenance_execute,
            "maintenance.restore": self._maintenance_restore,
            "maintenance.runs": self._maintenance_runs,
        }

    # -- transport ----------------------------------------------------------------

    def serve(self, stdin, stdout):
        """Read NDJSON requests line by line, writing one flushed response per line
        that warrants one (blank lines and notifications produce no output)."""
        for line in stdin:
            response = self.handle_line(line)
            if response is not None:
                stdout.write(_dumps(response) + "\n")
                stdout.flush()

    def handle_line(self, line):
        """One raw input line -> a response dict, or None to write nothing."""
        line = line.strip()
        if not line:
            return None
        try:
            request = json.loads(line)
        except ValueError:
            return _error_response(None, -32700, "Parse error")
        return self.handle_request(request)

    def handle_request(self, request):
        """A parsed request -> a response dict, or None for a notification (no ``id``)."""
        if not isinstance(request, dict):
            return _error_response(None, -32600, "Invalid Request")
        response = self._compute_response(
            request.get("id"), request.get("method"), request.get("params", {})
        )
        if "id" not in request:  # a notification is never answered
            return None
        return response

    def _compute_response(self, rid, method, params):
        if not isinstance(method, str):
            return _error_response(rid, -32600, "Invalid Request")
        try:
            return {"jsonrpc": "2.0", "id": rid, "result": self.dispatch(method, params)}
        except RpcError as e:
            return _error_response(rid, e.code, e.message, e.data)
        except Exception as e:  # never let one bad request kill the loop
            return _error_response(rid, -32603, "Internal error", {"detail": str(e)})

    def dispatch(self, method, params):
        """Route ``method`` to its handler. Unknown -> -32601; non-object params ->
        -32602; a SQLite lock/busy -> -32002 (with ``retry_ms``); any other operational
        DB failure -> -32603."""
        if not isinstance(params, dict):
            raise RpcError(-32602, "params must be an object")
        handler = self._handlers.get(method)
        if handler is None:
            raise RpcError(-32601, "method not found: %s" % method)
        # A finished ingest hands its Corpus back here, on the REQUEST thread, before any
        # handler reads self.corpus. Hanging this off dispatch rather than off
        # corpus.build_status means a UI that never polls still stops serving a stale
        # graph the moment it makes any other call.
        self._adopt_completed_build()
        try:
            return handler(params)
        except sqlite3.OperationalError as e:
            text = str(e).lower()
            if "lock" in text or "busy" in text:
                raise RpcError(DB_BUSY, "database is busy", {"retry_ms": 100})
            raise RpcError(-32603, "database error", {"detail": str(e)})

    def _require_corpus(self):
        if self.conn is None:
            if self.corpus_error:
                raise RpcError(INDEX_REBUILD_REQUIRED, self.corpus_error)
            raise RpcError(CORPUS_NOT_INDEXED, "corpus not indexed")

    # -- handlers -----------------------------------------------------------------

    def _health_ping(self, params):
        # `corpus_error` rides on the FIRST call the cockpit makes, so a UI can say WHY the
        # corpus is unavailable without provoking an error to find out. Always present, ""
        # when healthy — an absent-when-fine key makes every reader write the same guard.
        return {
            "ok": True,
            "engine_version": __version__,
            "ir_version": ir.IR_VERSION,
            "corpus_ready": self.conn is not None,
            "corpus_error": _clean(self.corpus_error),
        }

    def _corpus_stats(self, params):
        self._require_corpus()
        conn = self.conn
        conversations = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        records = conn.execute("SELECT COALESCE(SUM(turn_count), 0) FROM conversations").fetchone()[
            0
        ]
        total_bytes = conn.execute(
            "SELECT COALESCE(SUM(char_count), 0) FROM conversations"
        ).fetchone()[0]
        threads = conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0]
        edges = conn.execute("SELECT COUNT(*) FROM thread_spawn_edges").fetchone()[0]
        providers = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT provider, COUNT(*) FROM conversations GROUP BY provider"
            )
        }
        return {
            "conversations": conversations,
            "records": records,
            "threads": threads,
            "edges": edges,
            "bytes": total_bytes,
            "providers": providers,
        }

    # -- corpus.build (the ONLY ingest surface, and the only one that leaves this thread)
    #
    # WHY A JOB AND NOT A BLOCKING CALL. The Rust client is one stdio pipe behind one
    # mutex: `forward` (cockpit/src-tauri/src/lib.rs:36-47) locks, and `SidecarClient::call`
    # (cockpit/src-tauri/src/sidecar.rs:218-222) writes a line then BLOCKS on read_line for
    # the matching id. A build that answered only when the ingest finished would therefore
    # hold that mutex for minutes and freeze every other RPC — health.ping included. So
    # `build` starts the work and returns a handle, and `build_status` reports on it.
    #
    # WHY THE WORKER NEVER TOUCHES self.conn. corpus.open_index builds its connection with
    # sqlite3's DEFAULT check_same_thread=True (corpus.py:328), so any use of self.conn off
    # the request thread raises ProgrammingError — measured, not assumed. The worker is
    # handed the index PATH instead and loaders.load_corpus opens (loaders.py:490) and
    # closes (loaders.py:501) its OWN connection inside the worker thread, so the two
    # connections are thread-confined by construction. They do share the file, which is
    # exactly what WAL (corpus.py:317) is for: the request thread keeps reading committed
    # rows while the worker writes, and a transient collision is already typed as -32002.
    #
    # NO CANCEL. The only cooperative abort point is index.build_index's per-chunk
    # `progress` callback (index.py:189-190). This used to add that loaders.load_corpus
    # "does not forward one, so there is no hook to honour a cancel through". THAT PREMISE
    # IS DEAD: load_corpus takes `progress` (loaders.py:372) and forwards it
    # (loaders.py:499), and `ingest_exports` accepts one too. True now, and narrower:
    # NEITHER worker call passes one (sidecar.py:1163, :1166), a call-site gap and not an
    # architectural one — TWO of them since the export half was wired, so a cancel means
    # threading it through both; doing only the first would leave the export ingest
    # uncancellable while the UI claimed otherwise. What still holds: the phase BEFORE it,
    # codex_rollout.ingest_sessions, has no hook at all, so a cancel firing only after the
    # longest phase would be a lie, and killing the thread is unsafe in CPython. What
    # stands in for it: build_index commits and advances its checkpoint every chunk
    # (index.py:186-188), so an abandoned build leaves a VALID, partially-populated index
    # and the next RESUMES from the last committed batch. Recovery is "run it again".

    def _corpus_create(self, params):
        """Initialise an EMPTY index at ``index_path`` — the explicit CREATE verb.

        WHY IT EXISTS. The Rust ``open_corpus`` refuses any path that is not an existing
        file, so "open" can never resurrect a moved or deleted corpus as a silently-empty
        one. That split is right, and it leaves no way to make a NEW corpus in-app, because
        the path the user would name does not exist yet. This closes it as CREATE-then-OPEN
        with open still refusing to create.

        THE ONE DATA METHOD THAT DOES NOT ``_require_corpus``. A user creating their FIRST
        corpus has nothing attached by definition, so requiring one would make this
        unreachable exactly when it is needed. It touches no engine state — it opens a
        brand-new connection, applies the schema and closes it — so it is safe with or
        without an index attached, and the caller then OPENS the file it just made.

        It refuses to CLOBBER (``CORPUS_EXISTS``), which is the create-side mirror of open
        refusing to create: a corpus the user already has must never be replaced by an empty
        one. A missing parent directory is refused rather than created — materialising an
        arbitrary directory tree from a caller-named path is more surface than this needs.
        [The exists-check and the create are not one atomic step, so a second process could
        create the file in between; on a single-user desktop app that race is benign — it
        ends with an initialised index either way, never a truncated one, because
        ``open_index`` opens an existing database rather than overwriting it.]"""
        index_path = _req_str(params, "index_path")
        _reject_nonlocal_path(index_path, "index_path")
        if os.path.exists(index_path):
            raise RpcError(
                CORPUS_EXISTS,
                "a file already exists at %s; open it instead of creating it" % _clean(index_path),
            )
        if not os.path.isdir(os.path.dirname(index_path)):
            raise RpcError(
                -32602,
                "index_path parent directory does not exist: %s"
                % _clean(os.path.dirname(index_path)),
            )
        corpus.open_index(index_path).close()
        return {"index_path": _clean(index_path), "created": True}

    def _sources_discover(self, params):
        """Find AI session data already on this machine — the first-run entry point.

        WHY IT EXISTS. Attaching a corpus previously meant naming a SQLite index in a file
        dialog, which asks the user to know a path they have no reason to know, and made a
        fresh install a dead end. This reports what is actually present so the UI can offer
        it, rather than asking.

        LIKE ``corpus.create``, IT DOES NOT ``_require_corpus``: it exists precisely for the
        moment nothing is attached. It touches no engine state and holds no connection.

        NO ``roots`` PARAMETER, DELIBERATELY. Accepting caller-supplied roots would turn this
        into a directory-enumeration primitive usable against any path the engine can read,
        which is a capability the feature does not need — autodetection means known
        locations. ``discover`` guards its own roots anyway (it raises ValueError for a
        UNC/network or relative path, translated here to -32602 as its docstring asks), so
        the guard is belt-and-braces rather than the only defence.

        CONTENT-BLIND. ``discover`` detects from filenames, directory shapes, sizes and at
        most a sqlite-magic or JSON first-bytes sniff, so a store of private conversations is
        counted and located but never parsed. Paths and counts cross the wire; message text
        cannot, because it is never read. Everything is still passed through
        ``_sanitize_tree`` — a filename is attacker-influenceable text bound for a UI.
        """
        try:
            result = discover.discover()
        except ValueError as e:
            raise RpcError(-32602, str(e))
        return _sanitize_tree(result.as_dict())

    def _index_path(self):
        """The on-disk file backing the attached index, or "" for an in-memory database.

        Read from sqlite itself (the ``main`` row of PRAGMA database_list, column 2) rather
        than remembered from a constructor argument, so it is correct even for a connection
        this object did not open. Indexed positionally so it works with or without a
        row_factory."""
        return self.conn.execute("PRAGMA database_list").fetchone()[2]

    def _corpus_build(self, params):
        """START an ingest of ``sessions_root`` into the attached index; return a handle.

        Returns immediately — ``state`` in the start reply is always ``"running"``, because
        this call reports that the job was ACCEPTED, not that it finished; ``build_status``
        is the single source of truth for the outcome.

        ``codex_home`` is OPTIONAL — `_opt_str`, like the roots (sidecar.py:1074) — but is
        never DEFAULTED, exactly as ``dedup.scan`` refuses to default it and for the same
        measured reason: ``loaders.load_corpus`` with ``codex_home`` None falls back to the
        LIVE Codex store (codex_state.py:131-134), and an automated probe really did read
        the owner's real sessions that way. Omitting it means "no state graph", never "go
        find one". Both paths are refused if UNC (an outbound SMB/NTLM vector) or relative.

        EVERY source root must be an existing DIRECTORY. ingest_sessions globs
        (codex_rollout.py:478), so a typo'd root yields zero docs and zero errors and
        would otherwise report a perfectly "successful" build of nothing.

        THREE source roots now, each OPTIONAL and each opt-in: ``sessions_root`` (Codex
        rollouts), ``grok_root`` (a Grok Build session store) and ``claude_root`` (a
        Claude Code transcript tree). At least one must be named. ``claude_root`` was
        added because wiring the adapter into ``loaders.load_corpus`` alone would have
        left it unreachable from the app one layer up: the cockpit never calls that
        function, it drives THIS method. The same no-fallback rule governs it as governs
        ``grok_root`` — ``~/.claude`` is the owner's largest store and holds private
        medical material, so an unnamed root means "no Claude Code store", never "go find
        one"."""
        self._require_corpus()
        # EVERY source is opt-in by naming its root, and at least one must be named.
        #
        # `sessions_root` was required, which made a Grok-only import impossible: a machine
        # can hold a Grok store and no Codex store at all — discovery reports exactly that
        # for the owner's Grok finding — and the caller then had to invent a Codex path to
        # satisfy the argument, whereupon ingest_sessions globs nothing and the build
        # reports success for a store that does not exist.
        sessions_root = _opt_str(params, "sessions_root")
        grok_root = _opt_str(params, "grok_root")
        claude_root = _opt_str(params, "claude_root")
        # Read EVERY export key, named or not, so a wrong TYPE is a caller bug rather than
        # a silently skipped source: `_opt_str` collapses absent and empty to "".
        export = {key: _opt_str(params, key) for key in _EXPORT_KEYS}
        specs = [
            (provider, export[provider + "_export"], export[second_key] if second_key else "")
            for provider, second_key in _EXPORT_PARAMS
            if export[provider + "_export"]
        ]
        if not sessions_root and not grok_root and not claude_root and not specs:
            raise RpcError(
                -32602,
                "name at least one source: sessions_root (Codex), "
                "grok_root (Grok Build), claude_root (Claude Code) and/or a "
                "downloaded export (chatgpt_export, claude_export, "
                "codex_export, gemini_export)",
            )
        # EVERY root must EXIST when named. Each adapter walks or globs, so a typo'd root
        # yields zero docs and zero errors — a silent, perfectly "successful" build of
        # nothing, which is the failure mode this whole ingest path has been bitten by
        # before. `claude_code.ingest_sessions` documents a missing root as ([], []), an
        # honest empty result for the ADAPTER and a false success for a user who mistyped.
        for value, name in (
            (sessions_root, "sessions_root"),
            (grok_root, "grok_root"),
            (claude_root, "claude_root"),
        ):
            if not value:
                continue
            _reject_nonlocal_path(value, name)
            if not os.path.isdir(value):
                raise RpcError(
                    -32602, "%s must be an existing directory: %s" % (name, _clean(value))
                )
        # An export is a FILE **or** a directory (a sharded export is a directory; a Gemini
        # Takeout transcript is a file), so this is `exists`, not `isdir` — the roots'
        # `isdir` would refuse the single-file case the owner actually has. UNC is refused
        # first, for the roots' reason: `os.path.exists` on a UNC path reaches over SMB
        # itself, so an existence wording would mean the leak already happened.
        for name in _EXPORT_KEYS:
            value = export[name]
            if not value:
                continue
            _reject_nonlocal_path(value, name)
            if name in _EXPORT_EXISTENCE_EXEMPT:
                continue
            if not os.path.exists(value):
                raise RpcError(-32602, "%s must be an existing path: %s" % (name, _clean(value)))
        # OPTIONAL, like the roots. It is only the Codex state graph, which a Grok-only
        # ingest has none of. Leaving it unnamed skips that merge outright — `load_corpus`
        # no longer falls through to the live store, which is the behaviour that let an
        # automated probe read the owner's real sessions.
        codex_home = _opt_str(params, "codex_home")
        # Existence is NOT required here: codex_state.load_corpus skips a missing/busy
        # state DB by design (codex_state.py:101-103), so an absent one is a valid, silent
        # "no state graph to merge" rather than a failure.
        # Guarded only when NAMED. An empty string is not an absolute path, so running the
        # guard unconditionally rejected the very case this parameter was just made optional
        # for — omitting it raised "codex_home must be an absolute local path".
        if codex_home:
            _reject_nonlocal_path(codex_home, "codex_home")
        index_path = self._index_path()
        if not index_path:
            raise RpcError(
                BUILD_UNAVAILABLE,
                "this engine holds an in-memory index; corpus.build needs an "
                "on-disk index the worker can reopen",
            )

        with self._build_lock:
            cur = self._build_job
            if cur is not None and cur["state"] == "running":
                # Only one build worker may write the attached index at a time.
                raise RpcError(
                    BUILD_IN_PROGRESS,
                    "build %s is still running; poll corpus.build_status" % cur["job_id"],
                )
            job = {
                "job_id": "build-%d" % self._next_build_id,
                "state": "running",
                "sessions_root": sessions_root,
                "grok_root": grok_root,
                "claude_root": claude_root,
                "started_ms": _now_ms(),
                "finished_ms": None,
                "errors": [],
                "error": None,
                "needs_reload": False,
            }
            job.update(export)
            self._next_build_id += 1
            self._build_job = job
        # OUTSIDE the lock: a synchronous runner executes the worker inline, and the worker
        # takes this same non-reentrant lock — starting it while held would deadlock.
        self._build_runner(
            lambda: self._run_build(
                job, sessions_root, index_path, codex_home, grok_root, claude_root, specs
            )
        )
        reply = {
            "job_id": job["job_id"],
            "state": "running",
            "sessions_root": _clean(sessions_root),
            "grok_root": _clean(grok_root),
            "claude_root": _clean(claude_root),
            "started_ms": job["started_ms"],
        }
        # Echo the export sources too, for the roots' reason: a parameter that was accepted
        # and then ignored is otherwise invisible to the caller, which is precisely how this
        # whole surface came to be missing one.
        reply.update((key, _clean(value)) for key, value in export.items())
        return reply

    def _run_build(
        self, job, sessions_root, index_path, codex_home, grok_root="", claude_root="", specs=()
    ):
        """THE WORKER. Runs off the request thread; touches ONLY the job record (under the
        lock) and thread-local objects. Values are stored RAW and projected at the wire in
        ``_corpus_build_status``, like every other text-bearing surface here.

        The bare ``except Exception`` is load-bearing, not laziness: an exception escaping a
        thread's target has nowhere to propagate — the interpreter prints it and the job
        would sit "running" forever, so the UI would poll a dead build indefinitely. Every
        failure has to become a terminal state instead.

        NOTHING but plain data crosses the thread boundary. The Corpus ``load_corpus``
        returns is deliberately DISCARDED — see ``_adopt_completed_build`` for why the
        request thread re-reads the index instead of receiving that object. ``needs_reload``
        is set on BOTH outcomes because ``_persist_graph`` commits the graph BEFORE the long
        conversation ingest (loaders.py:492-492), so a FAILED build can still have changed
        the index and the live view must follow it.

        BOTH HALVES, ONE ERROR LIST. The session ingest and the DOWNLOADED-export ingest
        are separate calls against the same index — a streamed export must write and drop
        each conversation, so it cannot be a `load_corpus` argument — and `cli.py` folds
        their errors into one list before deciding its exit code. This does the same, so
        `build_status` reports a partial ingest identically whichever half was partial.
        `ingest_exports` runs UNCONDITIONALLY with an empty `specs`, reading nothing: the
        alternative is a branch whose untaken side is indistinguishable from an export
        parameter that was accepted and ignored."""
        try:
            _built, errors = loaders.load_corpus(
                sessions_root, index_path, codex_home, grok_root=grok_root, claude_root=claude_root
            )
            _files, export_errors = loaders.ingest_exports(index_path, specs)
            errors = errors + export_errors
        except Exception as exc:  # noqa: BLE001 — see the docstring
            with self._build_lock:
                job["error"] = "%s: %s" % (type(exc).__name__, exc)
                job["needs_reload"] = True
                job["finished_ms"] = _now_ms()
                job["state"] = "failed"
            return
        with self._build_lock:
            job["errors"] = errors
            job["needs_reload"] = True
            job["finished_ms"] = _now_ms()
            job["state"] = "done"

    def _adopt_completed_build(self):
        """Re-read the graph from the INDEX after a finished ingest — on the REQUEST thread,
        so every mutation of ``self.corpus`` stays single-threaded.

        WHY RE-READ RATHER THAN ADOPT THE WORKER'S OBJECT. ``loaders.load_corpus`` returns a
        Corpus assembled from THAT RUN ALONE (it starts from a fresh ``corpus.Corpus()``,
        loaders.py:431), while ``_persist_graph`` UPSERTS that run into the tables a previous
        build already populated (loaders.py:832-832, INSERT OR REPLACE). The in-app flow is "open an existing
        corpus, then ingest more sessions into it", so taking the returned object would drop
        every previously-ingested thread from the live view while the index on disk still
        held it — measured: a second build showed ['B1'] where the index had ['A1','B1'].
        The index is the only source carrying the union, so the index is what is read.

        It also means NO object crosses the thread boundary at all: the worker sets a flag,
        the request thread does the read on its own connection. The read is deliberately
        OUTSIDE the lock (no database I/O while the worker may be waiting on it) and the
        flag is cleared only AFTER it succeeds, so a failed re-read retries on the next call
        rather than leaving a stale graph served as if it were current. Only the single
        request thread ever runs this, so the flag cannot be lost between the two sections.
        """
        with self._build_lock:
            job = self._build_job
        if job is None or not job["needs_reload"]:
            return
        # Re-read outside the lock, then clear the reload flag on the same job dict.
        self.corpus = corpus.load_corpus(self.conn)
        with self._build_lock:
            job["needs_reload"] = False

    def _corpus_build_status(self, params):
        """Progress + outcome for the current (or last) ingest. Safe to poll at any time,
        including before any build — that reads back ``{"state": "idle"}`` rather than an
        error, so the UI can render unconditionally (the same choice ``metadata.get`` makes).

        ``indexed_conversations`` is REAL progress, not an estimate: it is counted from the
        index on this thread, and because the worker commits after every chunk
        (index.py:186-188) under WAL, the count climbs as those batches land.

        The optional ``job_id`` lets a client prove it is reading the job it started; a poll
        that raced a newer build gets -32602 rather than another job's progress."""
        self._require_corpus()
        requested = params.get("job_id")
        if requested is not None and not isinstance(requested, str):
            raise RpcError(-32602, "job_id must be a string")
        indexed = self.conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        with self._build_lock:
            snapshot = None if self._build_job is None else dict(self._build_job)
        if snapshot is None:
            if requested is not None:
                raise RpcError(-32602, "unknown job_id %r: no build has been started" % requested)
            return {"state": "idle", "indexed_conversations": indexed, "errors": []}
        if requested is not None and requested != snapshot["job_id"]:
            raise RpcError(
                -32602, "unknown job_id %r; the current job is %r" % (requested, snapshot["job_id"])
            )
        result = {
            "job_id": snapshot["job_id"],
            "state": snapshot["state"],
            "sessions_root": _clean(snapshot["sessions_root"]),
            "started_ms": snapshot["started_ms"],
            "indexed_conversations": indexed,
            "errors": [_build_error(e) for e in snapshot["errors"]],
        }
        # The other two roots the job records. They were stored and read by NOTHING, which
        # is worse than either alternative — they cost a field on the job and a reader on
        # the wire while answering no question. A client that polls rather than holding the
        # start reply (the only place they surfaced) could not recover which non-Codex
        # stores the job covered, and for a Grok- or Claude-Code-only build
        # `sessions_root` is EMPTY, so the status described the source not at all.
        #
        # Emitted only when named, matching this module's stated convention that optional
        # fields are the ones omitted when falsy — so a Codex-only status is unchanged
        # byte for byte, and the cockpit's mirror of this shape does not have to care.
        for key in ("grok_root", "claude_root"):
            if snapshot.get(key):
                result[key] = _clean(snapshot[key])
        if snapshot["finished_ms"] is not None:
            result["finished_ms"] = snapshot["finished_ms"]
        if snapshot["error"] is not None:
            result["error"] = _clean(snapshot["error"])
        return result

    def _graph_roots(self, params):
        self._require_corpus()
        limit = _opt_int(params, "limit", 100)
        offset = _opt_int(params, "offset", 0)
        nodes = [self._thread_node(tid) for tid in self.corpus.roots()]
        nodes = self._order_nodes(nodes, params.get("order"))
        return nodes[offset : offset + limit]

    def _graph_children(self, params):
        self._require_corpus()
        tid = _req_str(params, "thread_id")
        return [self._thread_node(child) for child in self.corpus.children_of(tid)]

    def _graph_subtree(self, params):
        self._require_corpus()
        tid = _req_str(params, "thread_id")
        depth = params.get("depth")
        if depth is not None and (
            not isinstance(depth, int) or isinstance(depth, bool) or depth < 0
        ):
            raise RpcError(-32602, "depth must be a non-negative integer")
        node_ids = self._collect_subtree(tid, depth)
        idset = set(node_ids)
        nodes = [self._thread_node(i) for i in node_ids]
        edges = [
            _spawn_edge(e)
            for e in self.corpus.edges
            if e.parent_thread_id in idset and e.child_thread_id in idset
        ]
        return {"nodes": nodes, "edges": edges}

    def _graph_ancestors(self, params):
        self._require_corpus()
        tid = _req_str(params, "thread_id")
        return [self._thread_node(i) for i in self._collect_ancestors(tid)]

    def _graph_diff(self, params):
        """The structural CorpusDiff between two corpora. Each operand is a path to another
        index (``old_index`` / ``new_index``), a time-travel snapshot of the loaded corpus
        as-of a birth ms (``as_of_a`` / ``as_of_b``), or — when neither is given — the
        corpus this sidecar already holds (see ``_diff_operand``). The result is projected
        to the wire with rollout paths basenamed and changed free-text sanitized. In the
        time-travel form ``changed_nodes`` is always empty: both snapshots view one
        immutable corpus, so a node present in both is byte-identical."""
        self._require_corpus()
        old = self._diff_operand(params, "old_index", "as_of_a")
        new = self._diff_operand(params, "new_index", "as_of_b")
        return self._project_diff(diff.diff_corpus(old, new))

    def _graph_rollup(self, params):
        """``{thread_id: RollupMetrics}`` over every node, keyed in sorted-id order. Each
        value is the flat RollupMetrics dataclass (all non-negative ints: self/subtree
        tokens+counts, max_depth, child_count), so no sanitization is needed."""
        self._require_corpus()
        return {tid: asdict(metrics) for tid, metrics in rollup.rollup(self.corpus).items()}

    def _graph_timeline(self, params):
        """The node-creation event axis for a time scrubber: ``{events, min_ms, max_ms,
        undated_count}`` from ``llm_anthology.timetravel.timeline`` (sorted distinct dated births,
        their range, and the count of undated NODES — threads UNION edge endpoints, so a
        dangling endpoint counts as undated). Ints/None only — no free text."""
        self._require_corpus()
        return timetravel.timeline(self.corpus)

    def _graph_at(self, params):
        """The spawn graph AS-OF a birth timestamp — a time-travel snapshot.
        ``timetravel.corpus_as_of`` selects the nodes born by ``as_of_ms`` (an undated /
        dangling node is always present) and the edges whose CHILD is born by then, and
        the result is projected exactly like graph.subtree. child_count/depth are computed
        over the SNAPSHOT, so a node's fan-out matches the edges visible as-of T (a
        coherent moment) rather than the final graph."""
        self._require_corpus()
        as_of = _req_int(params, "as_of_ms")
        return self._project_snapshot(timetravel.corpus_as_of(self.corpus, as_of))

    def _export_mode(self, params):
        """The optional G-6 ``mode`` param, validated against ``export.EXPORT_MODES``.

        FAILS CLOSED on anything unrecognized — including ``""`` and ``null``. The
        ``_opt_str`` convention of collapsing empty-to-unspecified is deliberately NOT used
        here: for a privacy mode, a client bug that sent an empty string would otherwise be
        answered with archive-of-record bytes while its user believed they had chosen the
        shareable projection. Only an ABSENT ``mode`` defaults, and it defaults to FULL —
        the mode that changes nothing.
        """
        if "mode" not in params:
            return export.MODE_FULL
        mode = params["mode"]
        if mode not in export.EXPORT_MODES:
            raise RpcError(-32602, "mode must be one of: %s" % ", ".join(export.EXPORT_MODES))
        return mode

    def _export_scrub(self, params):
        """The optional G-5 ``scrub`` opt-in. Absent -> False (warn only, touch nothing);
        anything that is not a real boolean -> -32602 rather than a truthiness guess, since
        the difference between the two values is whether the artifact gets modified."""
        if "scrub" not in params:
            return False
        value = params["scrub"]
        if not isinstance(value, bool):
            raise RpcError(-32602, "scrub must be a boolean")
        return value

    def _export_plan(self, params):
        """A dry-run tally of what ``export.run`` ACTUALLY writes — the spawn GRAPH only
        (this bite bundles NO transcripts, so ``export.run`` writes zero conversations and
        its ``transcript_gate`` is vacuously true). Distinct graph nodes (threads UNION edge
        endpoints), spawn edges, ``conversation_count`` = 0 (none are written), and
        ``est_bytes`` = the serialized graph artifact's UTF-8 byte size — so the dry-run
        preview matches the file run instead of overstating a Σ(char_count) of transcripts
        that never leave the index. No filesystem access. [Wiring transcript bundling is a
        later bite; when it lands, this tally grows the conversation_count/bytes it will then
        actually write — settle by mirroring export.run's conversation set here.]

        THIS IS THE PRE-WRITE WARNING SURFACE (G-5). It carries ``credential_scan`` — the
        credential-shape findings for the artifact this mode WOULD write, plus the
        coverage-limit sentence that states what the scan cannot see (it matches credential
        shapes and is blind to personal and medical content, so an empty findings list is
        not a safety verdict). A dry run is the only moment the user can still choose a
        different mode or opt into a scrub, so the warning has to exist here and not only in
        the result of a write that already happened.

        ``mode`` (optional, default FULL) selects the G-6 projection, and BOTH ``est_bytes``
        and the scan are measured on that projection via ``export.export_graph`` — the same
        function the write uses. A shareable preview therefore is not quoted at the size of
        the full artifact (measured on the synthetic fixture: dropping `preview` alone is a
        real reduction), and the estimate now also excludes the hidden-unicode bytes
        sanitization strips (measured 1989 -> 1977 on the test corpus), which the earlier
        raw-corpus estimate silently counted.
        """
        self._require_corpus()
        mode = self._export_mode(params)
        graph = export.export_graph(self.corpus, mode=mode)
        return {
            "node_count": len(self.corpus._nodes()),
            "edge_count": len(self.corpus.edges),
            "conversation_count": 0,
            "est_bytes": len(export.serialize_graph(graph).encode("utf-8")),
            "mode": mode,
            "credential_scan": _sanitize_tree(export.scan_for_export(self.corpus, mode=mode)),
        }

    def _export_run(self, params):
        """Write the spawn-graph export to ``dest_path`` and return the fidelity verdict.
        ``dest_path`` is drive-absolute-local-only (UNC/network and relative paths ->
        -32602, the SMB hash-leak class) and the write is confined to its own parent
        directory; ``llm_anthology.export.export_with_gate`` then enforces the structural
        round-trip gate (and rejects parent-traversal) and writes ONLY if it passes.

        This bite exports the GRAPH artifact — the sidecar holds the spawn graph, not
        rendered transcripts — so ``transcript_gate`` is vacuously true: no conversation
        body is bundled, so none can be lost. [UNVERIFIED: bundling + per-conversation
        token gating is a later bite; settle by wiring conversation.get -> render_html ->
        verify per row and passing the pairs to export_with_gate.]

        Two owner-locked privacy params, both defaulting to the behaviour that changes
        nothing:
          * ``mode`` (G-6) — FULL (default) writes every field; SHAREABLE drops the
            ``preview`` excerpt and relativizes ``cwd``/``rollout_path`` to ``~``.
          * ``scrub`` (G-5) — False (default) means the credential-shape scan WARNS and the
            bytes are untouched; True opts into replacing each reported shape.
        The result carries ``credential_scan`` either way, including its coverage limit.
        A finding never blocks the write — only the fidelity gates do.
        """
        self._require_corpus()
        dest_path = _req_str(params, "dest_path")
        mode, scrub = self._export_mode(params), self._export_scrub(params)
        _reject_nonlocal_dest(dest_path)
        try:
            report = export.export_with_gate(
                self.corpus, dest_path, root=os.path.dirname(dest_path), mode=mode, scrub=scrub
            )
        except export.ExportPathError as e:
            raise RpcError(-32602, "unsafe dest_path: %s" % e)
        return self._project_export_run(report)

    def _search_query(self, params):
        self._require_corpus()
        query = _req_str(params, "q")
        limit = _opt_int(params, "limit", 50)
        offset = _opt_int(params, "offset", 0)
        filt, bucket = _search_filters(params), _opt_bucket(params)  # D-3, both validated
        start = time.perf_counter()
        total, rows = self._run_search(query, limit, offset, filt)
        hits = []
        for i, row in enumerate(rows):
            hit = {
                "conversation_id": row["conversation_id"],
                "snippet": _clean(row["title"]),
                "score": 1.0 / (offset + i + 1),
                "provider": row["provider"],
            }
            if row["thread_id"]:
                hit["thread_id"] = row["thread_id"]
            ts = _to_ms(row["created_at"])
            if ts is not None:
                hit["ts_ms"] = ts
            hits.append(hit)
        extra = _hits_over_time(self.conn, query, filt, bucket)  # {"histogram": [..]} or {}
        took_ms = int((time.perf_counter() - start) * 1000)
        out = {"hits": hits, "total": total, "took_ms": took_ms}
        return dict(out, **extra)

    def _thread_get(self, params):
        self._require_corpus()
        tid = _req_str(params, "thread_id")
        meta = self.corpus.threads.get(tid)
        if meta is None:
            raise RpcError(THREAD_NOT_FOUND, "thread not found: %s" % tid)
        return self._thread_meta(meta)

    def _conversation_get(self, params):
        self._require_corpus()
        cid = _req_str(params, "id")
        row = self.conn.execute(
            "SELECT conversation_id, provider, title, thread_id, rollout_path, "
            "created_at, updated_at, account FROM conversations "
            "WHERE conversation_id=?",
            (cid,),
        ).fetchone()
        if row is None:
            raise RpcError(THREAD_NOT_FOUND, "conversation not found: %s" % cid)
        conv, info = self._read_conversation(row)  # archive first, reparse only as fallback
        if conv is None:
            return self._conversation_stub(row, info)
        return self._serialize_conversation(conv, info)

    def _reparse_rollout(self, path, provider):
        """Re-parse one conversation into ``(ir.Conversation, errors)``, or
        ``(None, reason)`` when it cannot be read. Never raises — every failure mode
        degrades to a reason string. Shared by ``conversation.get`` (which stubs on None)
        and the LOCAL research tier (which skips None).

        WHY `provider` IS A PARAMETER. This used to call ``codex_rollout.parse_rollout_file``
        unconditionally, ignoring the ``provider`` column in the very row that supplied the
        path, and it broke the two non-Codex readers in opposite ways:

          * **Grok became unreadable.** Its ``rollout_path`` is a session DIRECTORY, so a
            single ``os.path.isfile`` guard rejected it and every Grok conversation reported
            "rollout unavailable" — indistinguishable from a deleted file.
          * **Claude Code was read WRONG.** Its ``rollout_path`` is a ``.jsonl``, so the
            guard passed and the Codex parser consumed it happily: both formats are JSONL
            with a ``type`` field, so nothing raised, it simply produced a different
            conversation from the one on disk. A reader showing the wrong transcript is
            worse than one showing none, because nothing signals it.

        So each provider brings its own parser AND its own existence check, since "the
        rollout is there" means a file for two of them and a directory for the third.

        WHY THE PATH IS GUARDED HERE. ``path`` is not caller-supplied — it comes out of the
        ``rollout_path`` column, which is why it slipped past the review that added
        :func:`_reject_nonlocal_path` to the seven paths that DO arrive over the wire.
        (That review's list was also not complete on its own terms — ``graph.diff``'s
        ``old_index``/``new_index`` are caller-supplied and were missed; they are guarded in
        :meth:`_diff_operand` now. Treat "the seven" as history, not as an inventory.) That
        reasoning was wrong: ``discover`` offers found ``.sqlite`` files to ``corpus.open``, so
        a row can come from an index this machine never wrote. On Windows the existence check
        below is not a passive string test — resolving ``\\\\attacker\\share\\x`` makes the OS
        open an SMB session and offer the logged-in user's NTLM credentials. So the same guard
        runs BEFORE ``exists``, and the trust boundary is the value's ORIGIN, not its column.

        It is caught rather than propagated because this function is documented never to
        raise, and ``_research_local`` loops every row: one poisoned row must skip, not take
        the whole local synthesis down with it.
        """
        entry = _REPARSERS.get(provider)
        if entry is None:
            # An EXPORT-based provider (chatgpt/claude/gemini/codex export) keeps many
            # conversations in one file, so a path alone does not identify one — there is
            # no per-conversation reader to dispatch to. Say that, rather than hand the
            # file to whichever parser happens to be wired.
            return None, "no reader for provider %r" % provider
        module, funcname, exists = entry
        if not path:
            return None, "rollout unavailable"
        # RESOLVED first, then guarded. The guard rejects UNC *and* non-absolute paths, and
        # applying it whole to this column imported an absoluteness requirement the column
        # never satisfied: `cli.py` absolutizes only `--out-index` and `--out-html`, so an
        # index the CLI built from a relative source root stores RELATIVE rollout paths.
        # An earlier version of this code rejected those outright. That was a regression,
        # measured end to end before being fixed: the same conversation went
        # `available=true, turns=1` -> `available=false, "rollout rejected"`.
        #
        # Resolving changes nothing semantically — `exists()` already resolved a relative
        # path against the process cwd — it only makes that resolution explicit and gives the
        # absoluteness check a real string to judge.
        #
        # ORDER IS LOAD-BEARING: the UNC check runs on the RAW value, before `abspath`. An
        # earlier version resolved first and claimed `abspath` keeps every UNC spelling
        # recognisably UNC — "verified rather than assumed". It was verified on Windows ONLY,
        # where it is true, and it is FALSE on POSIX: `\\host\share` holds no separator there,
        # so it is an ordinary relative name and `abspath` returns `/cwd/\\host\share` —
        # not UNC-shaped and absolute, i.e. both checks pass a path they exist to refuse.
        # The Linux and macOS CI legs failed on exactly that while Windows stayed green.
        try:
            _reject_unc_spelling(path, "rollout_path")
            resolved = os.path.abspath(path)
            _reject_nonlocal_path(resolved, "rollout_path")
        except RpcError as e:
            return None, "rollout rejected: %s" % e.message
        if not exists(resolved):
            return None, "rollout unavailable"
        try:
            doc, errors = getattr(module, funcname)(resolved)
        except OSError as e:
            return None, "rollout unreadable: %s" % e
        return doc.conversation, errors

    # -- research plane (Phase-4 two-tier synthesis) ------------------------------

    def _metadata_views(self):
        """The ACL boundary: project EVERY indexed conversation row into a
        ``redact.MetadataView`` (the strict, sanitized allowlist). This is the ONLY
        value the corpus-blind research plane is ever handed — ``SELECT *`` deliberately
        pulls the whole row (incl. ``rowid`` and the local ``rollout_path``) to PROVE the
        projection drops everything off-allowlist, and the FTS body is not a column here,
        so no raw text can ride along. Sorted by id so the cloud prompt is byte-stable."""
        rows = self.conn.execute("SELECT * FROM conversations ORDER BY conversation_id").fetchall()
        return [redact.to_metadata_view(row) for row in rows]

    def _research_synthesize(self, params):
        """TWO-TIER synthesis. ``tier`` in {"cloud"(default), "local"}.

        cloud -> redact every conversation to a MetadataView and hand ONLY that allowlist
        to the corpus-blind ``research.synthesize_over_metadata`` (a cloud LLM backend
        never sees a body/PII/path). local -> synthesize over RAW transcript text through
        the on-box ``local_backend``, which never egresses. Any other tier -> -32602."""
        self._require_corpus()
        tier = params.get("tier", "cloud")
        if tier == "local":
            return self._research_local()
        if tier != "cloud":
            raise RpcError(-32602, "tier must be 'cloud' or 'local'")
        views = self._metadata_views()
        summary = research.synthesize_over_metadata(views, self.research_backend)
        return {"tier": "cloud", "summary": _clean(summary), "conversation_count": len(views)}

    def _research_extract_entities(self, params):
        """Metadata-only entity extraction: redact -> MetadataView -> the corpus-blind
        ``research.extract_entities``. Each returned entity is sanitized before it
        crosses the wire back to the UI."""
        self._require_corpus()
        views = self._metadata_views()
        entities = research.extract_entities(views, self.research_backend)
        return {"entities": [_clean(e) for e in entities], "conversation_count": len(views)}

    def _research_local(self):
        """The LOCAL tier: re-parse every conversation from ALL its rollout legs — the same
        fold ``conversation.get`` uses, and the SECOND place this defect lived; see
        :meth:`_reparse_conversation` — and synthesize over that RAW text via the on-box
        ``local_backend``. Nothing here reaches ``research`` or the network."""
        transcripts = []
        for row in self.conn.execute(
            "SELECT conversation_id, provider, rollout_path FROM conversations "
            "ORDER BY conversation_id"
        ).fetchall():
            conv, _info = self._reparse_conversation(row)
            if conv is not None:
                transcripts.append(_raw_transcript(conv))
        prompt = "\n\n".join([_LOCAL_INSTRUCTION, *transcripts])
        summary = self.local_backend.synthesize(prompt)
        return {"tier": "local", "summary": _clean(summary), "conversation_count": len(transcripts)}

    # -- metadata (the absorbed csm annotation layer) ------------------------------
    #
    # LOCAL-ONLY BY DESIGN. Alias/tags/notes are free text the owner authored, so they are
    # deliberately absent from `redact.MetadataView` and can never ride the cloud research
    # plane (see redact.py's docstring). They cross only this stdio wire, to the UI.
    # `metadata` never opens a session file, so none of these methods can mutate the
    # owner's originals.

    def _annotation(self, meta):
        """One `metadata.Metadata` as a wire dict. Free text is sanitized on the way OUT as
        well as in, exactly like every other text-bearing method here — an annotation is
        still attacker-influenced if it was pasted from a conversation."""
        return {
            "conversation_id": meta.conversation_id,
            "alias": _clean(meta.alias),
            "tags": [_clean(t) for t in meta.tags],
            "notes": _clean(meta.notes),
            "is_empty": meta.is_empty,
        }

    def _metadata_get(self, params):
        """Annotations for one conversation. Un-annotated reads back as an EMPTY annotation
        (``is_empty`` true), never an error, so the UI can render unconditionally."""
        self._require_corpus()
        cid = _req_str(params, "conversation_id")
        return self._annotation(metadata_store.get_metadata(self.conn, cid))

    def _metadata_set(self, params):
        """Partial update: an OMITTED field is left unchanged, an explicit "" (or []) clears
        it. That distinction is the whole point — the cockpit edits one field at a time and
        a per-field call must not silently blank the other two."""
        self._require_corpus()
        cid = _req_str(params, "conversation_id")
        tags = params.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise RpcError(-32602, "tags must be a list of strings")
        alias, notes = params.get("alias"), params.get("notes")
        for name, value in (("alias", alias), ("notes", notes)):
            if value is not None and not isinstance(value, str):
                raise RpcError(-32602, "%s must be a string" % name)
        # metadata._check_id raises ValueError for a key that cannot be stored; surface it
        # as an RPC param error rather than letting it escape as an internal fault.
        try:
            meta = metadata_store.set_metadata(self.conn, cid, alias=alias, tags=tags, notes=notes)
        except ValueError as exc:
            raise RpcError(-32602, str(exc)) from exc
        return self._annotation(meta)

    def _metadata_clear(self, params):
        """Drop the whole annotation. An absent row is a silent no-op, mirroring csm."""
        self._require_corpus()
        cid = _req_str(params, "conversation_id")
        try:
            return self._annotation(metadata_store.clear_metadata(self.conn, cid))
        except ValueError as exc:
            raise RpcError(-32602, str(exc)) from exc

    def _metadata_search(self, params):
        """Search ANNOTATIONS (never message bodies) by free text and/or tag, ANDed, joined
        to the display columns the listing needs. With neither filter the result is empty —
        a blank query must not dump the whole catalogue into the UI."""
        self._require_corpus()
        text, tag = params.get("text", ""), params.get("tag", "")
        for name, value in (("text", text), ("tag", tag)):
            if not isinstance(value, str):
                raise RpcError(-32602, "%s must be a string" % name)
        rows = metadata_store.search_conversations(self.conn, text=text, tag=tag)
        # Column order is fixed by metadata.search_conversations' SELECT; sqlite3.Row
        # supports positional access, so this works with or without a row_factory.
        return [
            {
                "conversation_id": r[0],
                "provider": r[1],
                "account": r[2],
                "title": _clean(r[3]),
                "created_at": r[4],
                "updated_at": r[5],
                "turn_count": r[6],
                "thread_id": r[7],
                "annotation": self._annotation(metadata_store.get_metadata(self.conn, r[0])),
            }
            for r in rows
        ]

    def _metadata_tags(self, params):
        """The tag facet: tag -> conversation count, case-collapsed and deterministically
        ordered by the store."""
        self._require_corpus()
        return [
            {"tag": _clean(tag), "count": count}
            for tag, count in metadata_store.tag_counts(self.conn).items()
        ]

    # -- dedup (Codex physical copies -> one logical session) ----------------------
    #
    # A VIEW, never a delete: `dedup` contains no write/delete/move call, so nothing here
    # can remove one of the owner's files. The paths it returns are LOCAL filesystem paths
    # (a rollout_path embeds the owner's username), so they travel only over this stdio
    # wire to the UI and are absent from `redact.MetadataView`.

    def _dedup_session(self, session):
        """One `dedup.LogicalSession` as a wire dict.

        ``has_larger_copy`` is deliberately on the wire: the canonical rule prefers the LIVE
        store over a mirror, which is correct, but that means a crash-truncated live rollout
        can outrank a complete backup of the same session. Nothing is lost on disk, yet the
        view would show the shorter conversation — so the condition is REPORTED and the UI
        can offer the fuller copy."""
        canonical = session.canonical
        return {
            "session_id": session.session_id,
            "canonical_path": canonical.file_path,
            "store_kind": canonical.store_kind,
            "size_bytes": canonical.size_bytes,
            "last_write_ms": canonical.last_write_ms,
            "copy_count": session.copy_count,
            "duplicate_paths": list(session.duplicate_paths),
            "is_identified": session.is_identified,
            "has_larger_copy": session.has_larger_copy,
        }

    def _dedup_scan(self, params):
        """Scan the known Codex stores under an EXPLICIT ``codex_home``, consolidate, persist.

        ``codex_home`` is REQUIRED and never defaulted. That is a deliberate safety choice,
        not ceremony: ``loaders.load_corpus`` with no ``codex_home`` falls back to the LIVE
        Codex store, and an automated probe really did read the owner's real sessions that
        way. A scan of private data must be something the caller asked for by name."""
        self._require_corpus()
        home = _req_str(params, "codex_home")
        _reject_nonlocal_path(home, "codex_home")
        copies, errors = dedup.scan_stores(dedup.known_store_roots(home))
        sessions = dedup.consolidate(copies)
        dedup.save_sessions(self.conn, sessions)
        self.conn.commit()
        return {
            "session_count": len(sessions),
            "copy_count": sum(s.copy_count for s in sessions),
            "duplicate_count": sum(s.copy_count - 1 for s in sessions),
            "flagged_truncated": sum(1 for s in sessions if s.has_larger_copy),
            "unidentified": sum(1 for s in sessions if not s.is_identified),
            "errors": [str(e) for e in errors],
        }

    def _dedup_sessions(self, params):
        """The persisted dedup view. ``load_sessions`` re-derives the canonical choice rather
        than trusting the stored flag, so the rule has exactly one implementation."""
        self._require_corpus()
        return [self._dedup_session(s) for s in dedup.load_sessions(self.conn)]

    # -- maintenance (the ONLY destructive surface) ---------------------------------
    #
    # WHY THE CLIENT NEVER SENDS A PREVIEW BACK. `maintenance` validates paths against the
    # roots carried INSIDE the preview it is given. That is sound while a preview can only
    # be produced in-process, and it is exactly what breaks if an RPC layer rebuilds one
    # from client JSON: a forged preview could name its own store/checkpoint/destination
    # root and the executor would honour them. So `plan` keeps the SERVER's own preview
    # object under a single-use handle and `execute` runs that object. The forged-preview
    # class is removed structurally rather than defended against.
    #
    # The engine still re-checks everything on its own (a poisoned root is refused, a plan
    # source outside `preview.allowed` is refused, every path is re-confined), because a
    # guard that lives only at the RPC edge is one refactor from being bypassed.

    @staticmethod
    def _copy_dto(copy):
        return {
            "session_id": copy.session_id,
            "file_path": copy.file_path,
            "store_kind": copy.store_kind.value,
            "last_write_ms": copy.last_write_ms,
            "size_bytes": copy.size_bytes,
            "is_hot": copy.is_hot,
        }

    def _preview_dto(self, plan_id, preview):
        return {
            "plan_id": plan_id,
            "action": preview.action.value,
            "store_root": preview.store_root,
            "destination_root": preview.destination_root,
            "checkpoint_root": preview.checkpoint_root,
            "allowed": [self._copy_dto(t) for t in preview.allowed],
            "blocked": [
                {"target": self._copy_dto(b.target), "reason": b.reason, "detail": _clean(b.detail)}
                for b in preview.blocked
            ],
            "warnings": [
                {
                    "severity": int(w.severity),
                    "severity_name": w.severity.name,
                    "message": _clean(w.message),
                }
                for w in preview.warnings
            ],
            "plan": [
                {"session_id": m.session_id, "source": m.source, "destination": m.destination}
                for m in preview.plan
            ],
            "requires_checkpoint": preview.requires_checkpoint,
            "requires_typed_confirmation": preview.requires_typed_confirmation,
            "required_typed_confirmation": preview.required_typed_confirmation,
        }

    @staticmethod
    def _result_dto(result):
        return {
            "executed": result.executed,
            "manifest_path": result.manifest_path,
            "moves": [
                {"session_id": m.session_id, "source": m.source, "destination": m.destination}
                for m in result.moves
            ],
            "unaccounted": list(result.unaccounted),
        }

    @staticmethod
    def _maintenance_call(fn, *args, **kwargs):
        """Run an engine call, mapping its refusals onto RPC codes.

        MaintenancePathError subclasses BOTH MaintenanceRefused and ValueError, so it is
        caught FIRST and reported as a param error; a plain refusal is a well-formed request
        the safety model declined, which is a different thing and gets its own code."""
        try:
            return fn(*args, **kwargs)
        except maintenance.MaintenancePathError as exc:
            raise RpcError(-32602, str(exc)) from exc
        except maintenance.MaintenanceRefused as exc:
            raise RpcError(MAINTENANCE_REFUSED, str(exc)) from exc

    def _maintenance_plan(self, params):
        """PURE. Build a preview and hold it under a single-use handle; no filesystem
        mutation happens here. Every caller-supplied root is refused if UNC or relative
        before it reaches the engine."""
        self._require_corpus()
        store_root = _req_str(params, "store_root")
        checkpoint_root = _req_str(params, "checkpoint_root")
        destination_root = params.get("destination_root", "")
        if not isinstance(destination_root, str):
            raise RpcError(-32602, "destination_root must be a string")
        for label, value in (("store_root", store_root), ("checkpoint_root", checkpoint_root)):
            _reject_nonlocal_path(value, label)
        if destination_root:
            _reject_nonlocal_path(destination_root, "destination_root")

        raw_action = _req_str(params, "action")
        try:
            action = maintenance.MaintenanceAction(raw_action)
        except ValueError as exc:
            raise RpcError(
                -32602,
                "action must be one of %s"
                % ", ".join(a.value for a in maintenance.MaintenanceAction),
            ) from exc

        raw_targets = params.get("targets")
        if not isinstance(raw_targets, list) or not raw_targets:
            raise RpcError(-32602, "targets must be a non-empty list")
        targets = []
        for item in raw_targets:
            if not isinstance(item, dict):
                raise RpcError(-32602, "each target must be an object")
            file_path = item.get("file_path")
            if not isinstance(file_path, str) or not file_path:
                raise RpcError(-32602, "each target needs a non-empty file_path")
            targets.append(
                maintenance.SessionCopy(
                    session_id=str(item.get("session_id", "")),
                    file_path=file_path,
                    store_kind=maintenance.SessionStoreKind.UNKNOWN,
                    size_bytes=item.get("size_bytes", 0) or 0,
                )
            )

        request = maintenance.MaintenanceRequest(
            action=action,
            targets=tuple(targets),
            store_root=store_root,
            checkpoint_root=checkpoint_root,
            destination_root=destination_root,
        )
        preview = self._maintenance_call(maintenance.plan_maintenance, request)

        plan_id = "plan-%d" % self._next_plan_id
        self._next_plan_id += 1
        self._plans[plan_id] = preview
        return self._preview_dto(plan_id, preview)

    def _maintenance_execute(self, params):
        """Run a handle the server issued. ``apply`` defaults to False, so the destructive
        act is always an explicit second step; the handle is consumed either way so a plan
        can never be replayed."""
        self._require_corpus()
        plan_id = _req_str(params, "plan_id")
        confirmation = params.get("confirmation", "")
        if not isinstance(confirmation, str):
            raise RpcError(-32602, "confirmation must be a string")
        apply_it = params.get("apply", False)
        if not isinstance(apply_it, bool):
            raise RpcError(-32602, "apply must be a boolean")
        if plan_id not in self._plans:
            raise RpcError(
                MAINTENANCE_REFUSED, "unknown or already-used plan_id %r; re-plan" % plan_id
            )
        preview = self._plans[plan_id]
        result = self._maintenance_call(
            maintenance.execute_maintenance, preview, confirmation, apply=apply_it
        )
        # Consumed only once the engine ACCEPTED it: a refused confirmation must be
        # correctable without forcing a re-plan, while a completed run cannot be replayed.
        del self._plans[plan_id]
        if result.executed and result.manifest_path:
            maintenance.record_run(self.conn, result.manifest_path)  # commits internally
        return self._result_dto(result)

    def _maintenance_restore(self, params):
        """Roll a checkpoint back. ``apply`` defaults to False here too, so a caller can see
        what a restore would do before doing it."""
        self._require_corpus()
        manifest_path = _req_str(params, "manifest_path")
        _reject_nonlocal_path(manifest_path, "manifest_path")
        apply_it = params.get("apply", False)
        if not isinstance(apply_it, bool):
            raise RpcError(-32602, "apply must be a boolean")
        skip = params.get("skip_unaccounted", False)
        if not isinstance(skip, bool):
            raise RpcError(-32602, "skip_unaccounted must be a boolean")
        result = self._maintenance_call(
            maintenance.restore_checkpoint, manifest_path, apply=apply_it, skip_unaccounted=skip
        )
        return self._result_dto(result)

    def _maintenance_runs(self, params):
        """The recorded destructive runs, newest first — the audit trail a UI shows."""
        self._require_corpus()
        limit = _opt_int(params, "limit", 50)
        return [dict(row) for row in maintenance.list_runs(self.conn, limit=limit)]

    # -- projections --------------------------------------------------------------

    def _thread_node(self, tid, cx=None):
        """A lean ThreadNode. An id present only on an edge (a dangling parent/child)
        has no threads-table row, so a bare node is synthesized for it. ``cx`` is the
        graph to read from — defaulting to the loaded corpus, but graph.at passes a
        time-travel snapshot so child_count/depth are computed as-of that moment."""
        cx = self.corpus if cx is None else cx
        meta = cx.threads.get(tid)
        if meta is None:
            meta = corpus.ThreadMeta(id=tid)
        # `provider` is the ADAPTER, the same fact `search.query` and `corpus.stats`
        # report under that name. It used to carry `model_provider` — the MODEL VENDOR —
        # so one wire name meant two different things depending on the surface, and the
        # UI's provider palette (keyed on adapter names) matched nothing for real Codex
        # threads, which record 'openai'. Both facts now travel, each under its own name.
        node = {
            "id": meta.id,
            "title": _clean(meta.title),
            "provider": meta.adapter,
            "model_provider": meta.model_provider,
            "created_at_ms": meta.created_at_ms,
            "child_count": cx.fan_out(tid),
            "depth": cx.depth(tid),
        }
        if meta.tokens_used:
            node["tokens"] = meta.tokens_used
        if meta.updated_at_ms is not None:
            node["updated_at_ms"] = meta.updated_at_ms
        if meta.git_branch:
            node["git_branch"] = meta.git_branch
        if meta.cwd:
            node["cwd"] = _clean(meta.cwd)
        if meta.agent_role:
            node["agent_role"] = meta.agent_role
        if meta.agent_nickname:
            node["agent_nickname"] = _clean(meta.agent_nickname)
        if meta.preview:
            node["preview"] = _clean(meta.preview)
        return node

    def _thread_meta(self, m):
        """The full ThreadMeta projection for thread.get. ``rollout_path`` (a local FS
        path) is withheld and surfaced only as ``has_rollout``."""
        return {
            "id": m.id,
            "title": _clean(m.title),
            "provider": m.adapter,
            "model_provider": m.model_provider,
            "tokens": m.tokens_used,
            "created_at_ms": m.created_at_ms,
            "updated_at_ms": m.updated_at_ms,
            "git_branch": m.git_branch,
            "cwd": _clean(m.cwd),
            "agent_role": m.agent_role,
            "agent_nickname": _clean(m.agent_nickname),
            "preview": _clean(m.preview),
            "child_count": self.corpus.fan_out(m.id),
            "depth": self.corpus.depth(m.id),
            "has_rollout": bool(m.rollout_path),
        }

    def _order_nodes(self, nodes, order):
        if order is None or order == "created":
            return sorted(
                nodes, key=lambda n: (n["created_at_ms"] is None, n["created_at_ms"] or 0, n["id"])
            )
        if order == "recent":
            return sorted(
                nodes, reverse=True, key=lambda n: n.get("updated_at_ms") or n["created_at_ms"] or 0
            )
        if order == "title":
            return sorted(nodes, key=lambda n: n["title"].lower())
        raise RpcError(-32602, "unknown order: %s" % order)

    def _collect_subtree(self, tid, depth):
        order, seen, frontier = [], set(), [(tid, 0)]
        while frontier:
            node, level = frontier.pop(0)
            if node in seen:
                continue
            seen.add(node)
            order.append(node)
            if depth is None or level < depth:
                frontier.extend((c, level + 1) for c in self.corpus.children_of(node))
        return order

    def _collect_ancestors(self, tid):
        order, seen, frontier = [], {tid}, [tid]
        while frontier:
            node = frontier.pop(0)
            for parent in self._parents_of(node):
                if parent not in seen:
                    seen.add(parent)
                    order.append(parent)
                    frontier.append(parent)
        return order

    def _parents_of(self, tid):
        return [e.parent_thread_id for e in self.corpus.edges if e.child_thread_id == tid]

    def _diff_operand(self, params, path_key, time_key):
        """Resolve one side of graph.diff — three mutually-exclusive forms:

        * ``time_key`` present (e.g. ``as_of_a``) -> the time-travel snapshot
          ``timetravel.corpus_as_of(self.corpus, T)`` as-of that birth ms.
        * ``path_key`` present (e.g. ``old_index``) -> another on-disk corpus index that
          must already exist (a diff never creates a file). It is opened and read WITHOUT
          applying the schema DDL — ``load_corpus`` issues only SELECTs, so the operand's
          data is never modified — and the connection is closed before returning.
        * NEITHER present -> the corpus this sidecar already holds (``self.corpus``).

        Supplying BOTH a path and an as-of for one side is ambiguous -> -32602.

        The path is guarded by :func:`_reject_nonlocal_path` BEFORE the existence check, for
        the reason spelled out on :meth:`_reparse_rollout`: on Windows, resolving
        ``\\\\attacker\\share\\x.db`` is not a passive string test — the OS opens an SMB
        session and offers the logged-in user's NTLM credentials, and ``sqlite3.connect``
        right below would do it again. These two operands are caller-supplied and arrive
        straight off the wire, so they were always in the class that guard covers; they were
        simply missed when it was applied to the others. Unlike ``_reparse_rollout`` this
        RAISES rather than returning a reason: ``graph.diff`` has one caller-chosen operand
        per side, so there is nothing to skip past."""
        has_path = path_key in params
        has_time = time_key in params
        if has_path and has_time:
            raise RpcError(-32602, "%s and %s are mutually exclusive" % (path_key, time_key))
        if has_time:
            return timetravel.corpus_as_of(self.corpus, _req_int(params, time_key))
        if not has_path:
            return self.corpus
        path = _req_str(params, path_key)
        _reject_nonlocal_path(path, path_key)
        if not os.path.isfile(path):
            raise RpcError(-32602, "%s not found: %s" % (path_key, path))
        conn = sqlite3.connect(path)
        try:
            conn.row_factory = sqlite3.Row
            return corpus.load_corpus(conn)
        finally:
            conn.close()

    def _project_diff(self, d):
        """A CorpusDiff -> its wire DTO. Node ids pass through as the graph's structural
        keys (as everywhere else on this surface); edges become ``{parent,child}`` objects
        exactly like graph.subtree; changed fields are privacy-projected. Every list is
        already sorted by ``diff_corpus``, so the DTO is byte-stable across runs."""
        return {
            "added_nodes": d.added_nodes,
            "removed_nodes": d.removed_nodes,
            "added_edges": [{"parent": p, "child": c} for p, c in d.added_edges],
            "removed_edges": [{"parent": p, "child": c} for p, c in d.removed_edges],
            "changed_nodes": self._project_changed(d.changed_nodes),
        }

    def _project_changed(self, changed):
        """``{id: {field: (old, new)}}`` -> the wire form ``{id: {field: [old, new]}}``, in
        the same sorted-id / declaration order ``diff_corpus`` produced. A changed
        ``rollout_path`` is reduced to its basename on both sides (the absolute FS layout
        never crosses the wire), and every value is run through the shared sanitizer so a
        hidden-unicode payload in a changed title/preview/cwd cannot be relayed onward."""
        out = {}
        for tid, field_diffs in changed.items():
            projected = {}
            for name, (old, new) in field_diffs.items():
                if name == "rollout_path":
                    old, new = os.path.basename(old), os.path.basename(new)
                projected[name] = [_sanitize_tree(old), _sanitize_tree(new)]
            out[tid] = projected
        return out

    def _project_snapshot(self, cx):
        """A time-travel Corpus snapshot -> the ``{nodes, edges}`` GraphSnapshot DTO.
        Nodes are every id in the snapshot (threads UNION edge endpoints) in sorted-id
        order, each a lean ThreadNode projected over the snapshot; edges are the
        snapshot's already-(parent,child)-sorted spawn edges, status preserved. Both are
        byte-stable, and each node's free text is sanitized by ``_thread_node``."""
        return {
            "nodes": [self._thread_node(tid, cx) for tid in sorted(cx._nodes())],
            "edges": [_spawn_edge(e) for e in cx.edges],
        }

    def _project_export_run(self, report):
        """export_with_gate's report -> the ExportResult DTO ``{ok, graph_gate,
        transcript_gate, mode, credential_scan, written_path?}``. ``graph_gate`` is the
        structural round-trip verdict (no node/edge add/remove and no changed field);
        ``transcript_gate`` is the token-fidelity verdict (no missing tokens);
        ``written_path`` is present only on a successful write, and is sanitized like any
        wire string.

        ``credential_scan`` is the G-5 warning — findings (each with scope/id/field/offset
        and a masked preview), the always-present coverage limit, and whether a scrub was
        applied. It is forwarded on FAILURE too: a blocked export is exactly when the user
        is about to retry, and dropping the warning there would make them retry blind.
        Every string in it goes through ``_sanitize_tree`` — defence in depth, since the
        export sanitizes before it scans, so the wire projection does not depend on that.
        """
        graph_gate = not (
            report["added"]["nodes"]
            or report["added"]["edges"]
            or report["removed"]["nodes"]
            or report["removed"]["edges"]
            or report["changed"]
        )
        result = {
            "ok": report["ok"],
            "graph_gate": graph_gate,
            "transcript_gate": not report["missing_tokens"],
            "mode": report["mode"],
            "credential_scan": _sanitize_tree(report["credential_scan"]),
        }
        if report["ok"]:
            result["written_path"] = _clean(report["path"])
        return result

    def _run_search(self, query, limit, offset, filt):
        """Mirror corpus.search's contentless-FTS JOIN, adding the offset/total the cockpit
        needs (the primitive offers only limit) plus the D-3 facets. `filt` is the validated
        ``(provider, since, until)`` triple from `_search_filters`; the WHERE fragment comes
        from ``corpus.search_filter_sql`` rather than being spelled again here, because two
        copies of a filter policy drift silently and both still return a plausible page."""
        match = fts_match_expression(query)
        if not match:
            # No usable token — e.g. the user typed only punctuation or whitespace. An empty
            # MATCH is itself an FTS5 syntax error, so this must short-circuit rather than be
            # passed on. Zero results is the honest answer to a query with no terms.
            return 0, []
        clause, bound = corpus.search_filter_sql(*filt)
        frm = (
            "FROM conversations_fts JOIN conversations c ON c.rowid = "
            "conversations_fts.rowid WHERE conversations_fts MATCH ?" + clause
        )
        args = [match] + bound
        total = self.conn.execute("SELECT COUNT(*) " + frm, args).fetchone()[0]
        # MOST RELEVANT FIRST, `conversation_id` breaking ties — a TOTAL order, which is what
        # makes LIMIT/OFFSET paging correct instead of lucky.
        #
        # THIS SORT HAS BEEN WRONG TWICE, in opposite directions, and both reasons are worth
        # keeping because the second one is why it moved back.
        #
        # It was originally `ORDER BY rank`, which sorted by NOTHING: the index was
        # contentless with `detail=none`, so FTS5 had no column or position data to score
        # with and `rank` collapsed to one constant (measured -0.0 for all 49 matches on the
        # synthetic corpus). A sort key equal for every row leaves the order unspecified, so
        # pages partitioned the result set only by whatever scan order SQLite happened to
        # pick — the failure mode being silent duplicate and dropped rows across pages, not
        # an error. It was replaced by `created_at DESC, conversation_id`, described here as
        # "the honest substitute for relevance given rank carries no signal".
        #
        # G-4 removed that premise: the table is `detail=full` now, and bm25 separates rows
        # by term frequency AND document length (measured — 3 distinct scores over 3 matching
        # docs, 8 hits outranking 1, and 1 hit in a long document ranking last). So recency
        # is retired as a substitute for a signal that exists again, and a search box sorts
        # by relevance. `conversation_id` stays as the tiebreaker: bm25 separates rows only
        # when they DIFFER, and byte-identical bodies still tie, so the totality of the order
        # — the property paging actually depends on — is not bought by the score.
        #
        # `bm25()` is spelled in both the SELECT and the ORDER BY rather than sorted by an
        # alias: `created_at` is still selected because the wire's `ts_ms` comes from it, and
        # naming the function twice is what keeps this a single statement SQLite can plan.
        rows = self.conn.execute(
            "SELECT c.conversation_id, c.thread_id, c.provider, c.title, c.created_at "
            + frm
            + " ORDER BY bm25(conversations_fts), c.conversation_id LIMIT ? OFFSET ?",
            args + [limit, offset],
        ).fetchall()
        return total, rows

    def _reparse_conversation(self, row):
        """Re-parse ONE conversation from EVERY rollout leg the index recorded for it, and
        fold them exactly as the ingest did -> ``(ir.Conversation, errors)`` or
        ``(None, reason)``. Never raises; :meth:`_reparse_rollout` carries that guarantee
        per leg and nothing here can escape it.

        WHY THIS EXISTS. A resumed Codex session writes a new rollout per resume, and
        ``loaders._merge_resumed_leg`` folds those legs into ONE conversation, so the FTS
        body spans all of them. ``conversations.rollout_path`` names only the LAST leg (the
        file ``codex resume`` continues). Re-parsing that single path — which is what this
        method replaced — meant a search could MATCH text and then open a transcript that
        did not contain it. Measured on the real store: 236 conversations merged from 1189
        files, the widest spanning 66 legs, so for those 236 the reader was showing a
        fraction of what search could find.

        ONE MERGE POLICY, NOT TWO. The fold is ``loaders.fold_leg_turns`` — the same
        function the ingest calls, deliberately reused rather than reimplemented. A private
        copy here would be free to drift, and the drift would be silent: both sides would
        still return a plausible transcript, they would simply stop being the same one.

        THE SINGLE-LEG PATH IS BYTE-IDENTICAL TO BEFORE. Fewer than two recorded legs falls
        straight through to ``_reparse_rollout`` on the ``conversations`` column, so the
        un-merged majority — and every index built before ``conversation_rollouts`` existed,
        where the leg list reads back empty for everything — behaves exactly as it did.
        That is the whole migration story: no rebuild is required, and a rebuild repairs.

        A LEG THAT NO LONGER READS IS DISCLOSED, NOT HIDDEN. It is skipped and counted in
        ``meta["rollout_legs_unreadable"]``; the reader now knows how many legs it was meant
        to fold, so rendering a partial transcript in silence would replace the old lie with
        a new one. When the FIRST leg is the missing one the title and ``created_at`` come
        from the earliest leg that DID read, so they can differ from the indexed row — the
        file that supplied them is gone, and inventing them back would be worse.

        The leg PATHS stay off the wire. ``meta`` carries counts plus the single basenamed
        resume target, because a local filesystem path is exactly what every other surface
        here refuses to relay.

        TWO CALLERS, BECAUSE THE DEFECT HAD TWO INSTANCES. ``conversation.get`` is the one
        the user sees, but :meth:`_research_local` re-parses raw transcripts for the on-box
        synthesis tier and read the same single ``rollout_path`` — so a local summary
        silently described a fraction of the corpus (953 of the 1189 measured files would
        never have reached it). Closing one and not the other would have left the residual
        alive while looking fixed, so both go through here.
        [Cost, stated: a merged conversation now parses every leg rather than one, about 2x
        the files on the measured store. Acceptable for a tier that already re-parses the
        whole corpus, and the alternative is synthesizing over a silently truncated one.]
        """
        legs = corpus.rollout_legs(self.conn, row["conversation_id"])
        if len(legs) < 2:
            return self._reparse_rollout(row["rollout_path"], row["provider"])
        merged, errors, divergent, missing = None, [], 0, []
        for path in legs:
            conv, info = self._reparse_rollout(path, row["provider"])
            if conv is None:
                missing.append(info)
                continue
            errors.extend(info)
            if merged is None:
                merged = conv
                continue
            divergent += loaders.fold_leg_turns(merged.turns, conv.turns)
            merged.updated_at = max(merged.updated_at, conv.updated_at)
        if merged is None:
            # Indexing is safe rather than defensive: `legs` is non-empty here, so every
            # leg took exactly one of the two branches above and an empty `merged` means
            # they all failed. The FIRST reason is the useful one — it names the earliest
            # leg that broke, which is where the store diverged from the index.
            return None, missing[0]
        merged.meta["rollout_legs"] = len(legs)
        merged.meta["rollout_path"] = legs[-1]
        if missing:
            merged.meta["rollout_legs_unreadable"] = len(missing)
        if divergent:
            merged.meta["merge_divergent_turns"] = divergent
        return merged, errors

    def _conversation_stub(self, row, reason):
        """A documented, honest partial for a conversation whose transcript body is not
        retrievable in this bite (no rollout, missing/unreadable file, or non-Codex)."""
        return {
            "id": row["conversation_id"],
            "title": _clean(row["title"]),
            "provider": row["provider"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "account": row["account"],
            "turns": [],
            "available": False,
            "reason": reason,
            "model": self._recorded_model(row["conversation_id"]),
        }

    def _serialize_conversation(self, conv, errors):
        return {
            "id": conv.id,
            "title": _clean(conv.title),
            "provider": conv.provider,
            "created_at": conv.created_at,
            "updated_at": conv.updated_at,
            "account": conv.account,
            "ir_version": conv.ir_version,
            "available": True,
            "turns": [self._serialize_turn(t) for t in conv.turns],
            "meta": _sanitize_tree(_redact_paths(conv.meta)),
            "model": self._recorded_model(conv.id),
            "parse_errors": len(errors),
        }

    def _serialize_turn(self, turn):
        dto = {
            "role": turn.role,
            "uuid": turn.uuid,
            "timestamp": turn.timestamp,
            "blocks": [self._serialize_block(b) for b in turn.blocks],
        }
        if turn.branch is not None:
            dto["branch"] = turn.branch
        return dto

    def _serialize_block(self, block):
        return {
            "type": block.type,
            "text": _clean(block.text),
            "data": _sanitize_tree(block.data),
            "citations": _sanitize_tree(block.citations),
        }

    # -- the archive reader (G-4) -------------------------------------------------
    #
    # APPENDED HERE, at the end of the class, rather than beside `_conversation_get` where it
    # is called. `sidecar.py` line numbers are cited BY LINE from `mock.ts`, `types.ts`,
    # `claude_code.py`, `grok.py` and `discover.py`, the highest pinned anchor is 1665, and
    # `tests/test_citation_anchors.py` turns a shifted anchor into a red build. Inserting a
    # method at 1185 would move ~40 of those anchors in files this change does not own and
    # may not edit, so `_conversation_get` swaps ONE call for another at its original line
    # count and the new code lives below every pin.

    def _read_conversation(self, row):
        """One conversation as `(ir.Conversation, errors)`, or `(None, reason)`. Never
        raises. The two-source resolution G-4 introduced lives here.

        WHAT WAS WRONG. This used to be a direct call to :meth:`_reparse_conversation`, so
        every read re-opened `rollout_path` and re-parsed the source file. The answer to
        "what is in this conversation" therefore depended on a file the index does not own:
        move the store, compact it, or delete the export it was imported from, and a fully
        indexed conversation came back as `{available: false, reason: "rollout unavailable"}`.
        On the owner's live corpus that was 1,071 conversations and 122.1 MB of text held
        hostage by paths that happened to still exist.

        STORED BODY FIRST, and the order is deliberate rather than incidental. It is NOT
        "whichever is fresher": `corpus.add_conversation` rewrites the body on every
        re-index, so the stored copy IS the ingest's current answer, and preferring the file
        would hand the reader straight back the dependency the archive exists to remove.

        THE FALL-BACK IS THE MIGRATION, and it is keyed on None, never on emptiness.
        `corpus.load_conversation_body` answers None only when no body row exists — which is
        every index built before G-4 — and `([], {})` for a conversation that genuinely has
        no turns (a Codex rollout carrying only a `session_meta` line parses to exactly
        that). Falling back on `not turns` instead would send every legitimately-empty
        conversation back to its rollout on every single read, which is the loop
        `conversation_bodies` exists to break.

        `errors` is `[]` on the archive path, and that is a statement rather than a
        placeholder: parse errors are a property of PARSING, they were counted when the body
        was ingested, and re-reporting them here would be inventing a number. Nothing was
        parsed to produce this answer.
        """
        stored = corpus.load_conversation_body(self.conn, row["conversation_id"])
        if stored is None:
            return self._reparse_conversation(row)
        turns, meta = stored
        return self._archived_conversation(row, turns, meta), []

    def _archived_conversation(self, row, turns, meta):
        """A stored body + its indexed row -> an ir.Conversation.

        THE DISPLAY COLUMNS COME FROM THE ROW, not from the archive, and deliberately are
        not stored twice. `title`, `provider`, `created_at`, `updated_at` and `account` are
        already columns on `conversations` — the surface search, listing and every other
        reader answers from. A second copy inside the archive could disagree with them, and
        the only way to notice would be a user seeing one title in a search hit and another
        in the reader.

        `meta` DOES come from the archive, because it is the one part of `ir.Conversation`
        that no column holds. `_serialize_conversation` still runs it through
        `_redact_paths` and the shared sanitizer, so a stored `rollout_path` is reduced to
        its basename and hostile text in an imported export cannot ride out to the UI.

        THE LEG PATH LIST IS TRANSLATED, NOT RELAYED — a privacy defect this method would
        otherwise have introduced. `loaders._bind` puts `meta["rollout_paths"]` on every
        ingested conversation (`loaders.py:588`, and `_merge_resumed_leg` appends to it): a
        LIST of absolute local paths, one per
        resumed leg. Before G-4 it could not reach the UI, because the wire only ever saw a
        freshly RE-PARSED conversation and no adapter produces that key — and `_redact_paths`
        would not have caught it either, since it basenames the SINGULAR `rollout_path` and
        knows nothing about the plural. Serving stored meta verbatim would therefore have
        published the user's whole session-store layout to the renderer.

        :meth:`_reparse_conversation` already states the policy this restores: the leg PATHS
        stay off the wire, `meta` carries the COUNT plus the single basenamed resume target.
        The count is set only when there really was a fold, because an ABSENT `rollout_legs`
        means "one file" — which is what every conversation looked like before legs existed,
        and what that path still reports for an un-merged session.
        """
        meta = dict(meta)
        legs = meta.pop("rollout_paths", None) or []
        if legs:
            meta.setdefault("rollout_path", legs[-1])  # basenamed by _redact_paths
        if len(legs) > 1:
            meta["rollout_legs"] = len(legs)
        return ir.Conversation(
            id=row["conversation_id"],
            title=row["title"],
            provider=row["provider"],
            turns=turns,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            account=row["account"],
            meta=meta,
        )

    # -- conversation.list (the browse feed) --------------------------------------
    #
    # APPENDED AT THE END OF THE CLASS, and its dispatch entry SHARES a line with its sibling,
    # for one measured reason. `tests/test_citation_anchors.py` pins seventy-six DISTINCT line
    # numbers in THIS file — cited from `mock.ts`, `types.ts`, `claude_code.py`, `grok.py`,
    # `corpus.py` and `discover.py` — and it compares by EXACT line number, so an insertion
    # anywhere above the highest of them breaks anchors in six files this change may not edit.
    # That was measured rather than assumed, with a both-states control: as committed the gate
    # is green, and with ONE blank line inserted above the highest pinned anchor it goes red.
    # `_read_conversation` above was placed here for the same reason. So the new code lives
    # below every pin, and the dict entry costs no line at all.

    def _conversation_list(self, params):
        """The ordered CONVERSATION feed — ``[{id, provider, title, created_at, updated_at,
        turn_count}]``, newest first, paged by ``limit``/``offset``, optionally narrowed to
        one ``provider``.

        WHY IT EXISTS. Every browse pane the cockpit has is fed by ``graph.roots``, which
        serves THREADS — and a downloaded export declares no thread, so the ingest writes no
        thread row and that feed answers ``[]``. Measured over a CHILD-PROCESS stdio session
        against a two-conversation ChatGPT export, before this handler existed:
        ``corpus.stats`` reported ``{"conversations": 2, "threads": 0, "edges": 0}``;
        ``graph.roots`` returned ``[]`` under BOTH orders; ``search.query`` answers a
        term-less query with zero hits by design, so it cannot stand in for a browse list
        either. A successful import was therefore indistinguishable from a failed one — while
        every record was fully indexed and ``conversation.get`` could open each one by id.
        Nothing was missing but the LIST VERB.

        NO SCHEMA CHANGE, NO RE-INDEX, NO NEW COLUMN. Every field this reads is already
        written by the ingest and already sorts correctly, so an index built by an older
        build gains the pane the moment the engine is upgraded.

        A BARE LIST, exactly like ``graph.roots``, and deliberately NOT an ``{items, total}``
        envelope. The total is not missing: ``corpus.stats`` already reports ``conversations``
        plus a per-provider breakdown in ``providers``, so a ``total`` here would be a second
        answer to a question the caller can already ask, bought with a COUNT query on every
        page. A client pages until it receives a short page, which is what the cockpit's roots
        loader already does — reusing that idiom rather than inventing a second one.

        THE ORDER IS TOTAL, which is the property paging depends on rather than a nicety.
        ``updated_at`` when it is non-empty, else ``created_at``, descending, with
        ``conversation_id`` breaking ties. The NULLIF inside the COALESCE is load-bearing:
        every column in ``conversations`` is NOT NULL DEFAULT '', so an "absent" timestamp is
        an EMPTY STRING, and a plain COALESCE would happily prefer it and sort a dated
        conversation as though it had no date. An undated row consequently sorts LAST instead
        of vanishing, which matters because the stats line drawn beside this list still counts
        it — Codex task exports really do write an empty ``created_at``. Without the id
        tie-break, two conversations sharing one instant come back in whatever order SQLite
        happened to scan, and a paged reader then silently drops one row and repeats another.

        ``provider`` IS THE ONLY FACET, and it routes through ``corpus.search_filter_sql``
        instead of spelling the clause again, so the browse facet and the search facet cannot
        drift into disagreeing about what "this provider" means. The date bounds that same
        function supports are NOT offered here, on purpose: accepting ``since``/``until`` and
        applying only ``provider`` would answer a filtered question with an unfiltered page,
        which is the plausible-wrong-page failure that function's own docstring exists to
        prevent. A non-string ``provider`` is refused in the same words the search facet uses,
        because bound as-is it matches no row and reads as a true negative.

        ``rollout_path`` AND ``account`` ARE NOT SELECTED. The first is a local filesystem
        path that embeds the owner's username, which this module keeps off the wire
        everywhere else; the second answers nothing a browse row asks, and unselected is the
        only form of "not leaked" that survives a later refactor. ``title``, ``created_at``
        and ``updated_at`` are each copied out of a source file by an adapter, so all three
        are sanitized here explicitly — ``dispatch`` does not sanitize results globally, which
        is precisely how a new wire key gets missed. Sanitizing cannot disturb the order,
        because the ORDER BY runs in SQL over the STORED values. ``provider`` is left as
        stored, matching every sibling on this wire: it is a label the adapter sets in code,
        not text lifted out of a file. [RESIDUAL, stated here rather than hidden at the end:
        ``conversation.get`` still relays ITS ``created_at``/``updated_at`` unsanitized, so
        the two surfaces can disagree by exactly one hidden-unicode payload. That is a
        pre-existing asymmetry in a method this change does not own; the settling edit is to
        route that DTO's two timestamps through the same helper.]
        """
        self._require_corpus()
        limit = _opt_int(params, "limit", 100)
        offset = _opt_int(params, "offset", 0)
        provider = params.get("provider")
        if provider is not None and not isinstance(provider, str):
            raise RpcError(-32602, "provider must be a string")
        # `WHERE 1=1` because `search_filter_sql` returns an AND-ed FRAGMENT and this query,
        # unlike `_run_search`, has no MATCH predicate of its own for it to hang off.
        clause, bound = corpus.search_filter_sql(provider)
        rows = self.conn.execute(
            "SELECT c.conversation_id, c.provider, c.title, c.created_at, c.updated_at, "
            "c.turn_count FROM conversations c WHERE 1=1"
            + clause
            + " ORDER BY COALESCE(NULLIF(c.updated_at,''), c.created_at) DESC, "
            "c.conversation_id LIMIT ? OFFSET ?",
            bound + [limit, offset],
        ).fetchall()
        return [
            {
                "id": row["conversation_id"],
                "provider": row["provider"],
                "title": _clean(row["title"]),
                "created_at": _clean(row["created_at"]),
                "updated_at": _clean(row["updated_at"]),
                "turn_count": row["turn_count"],
            }
            for row in rows
        ]

    # -- which MODEL answered (D-5, the read half) --------------------------------
    #
    # APPENDED AT THE END OF THE CLASS, and the two call sites above it changed a dict
    # literal rather than gaining a statement, for the reason `_conversation_list` and
    # `_read_conversation` state: `tests/test_citation_anchors.py` compares `sidecar.py:<n>`
    # citations in `mock.ts`/`types.ts` by line, the highest of them is 2039 (`types.ts:387`),
    # and an insertion above that shifts anchors in files this change may not edit. Both
    # edited literals and this method sit below it.

    def _recorded_model(self, conversation_id):
        """The model recorded for `conversation_id`, sanitized for the wire, or None.

        WHY THIS EXISTS AT ALL, since `conversation.get` already emitted the same string.
        `_serialize_conversation` relays the archived `conv.meta` with no key whitelist, so
        `meta.model_id` was ALREADY on the wire for any conversation with a stored body —
        measured, and the reason the brief for this seam ("no code path ever reads it, 0%
        reachable") is only two-thirds true and is recorded as such in
        `tests/test_corpus_model_id.py`. Three things this adds that that route does not:

          1. A NAMED FIELD. `meta` is whatever key an adapter privately chose; `model` is a
             contract, and `corpus.MODEL_ID_KEY` is the one place the spelling lives.
          2. THE CHEAP READ. `meta` arrives only because `load_conversation_body` inflated
             every frame of the archive to produce it — the cost `corpus.conversation_model`
             names in its own docstring; this is one SELECT against one short table.
          3. THE BODY-GONE STATE, the only case where the ANSWER changes rather than its
             shape. With no body row and no readable rollout the response is
             `_conversation_stub`, which carries no `meta` key at all — so the recorded model
             was unreachable in exactly the state D-5 built the table to survive. That is why
             the stub literal above calls this too, and not only the full serializer.

        `corpus.conversation_model` RATHER THAN AN INLINE SELECT. A second copy of
        table-and-column knowledge in this module is how it drifts — the same rule `_CONV_COLS`
        and `indexed_provider` exist under. `test_the_CHEAP_reader_is_what_the_wire_calls_not_a
        _second_copy_of_the_SQL` is an AST census that fails if this becomes a private query.

        None SURVIVES AS None, and is not run through `_clean`. `_clean` is
        `sanitize_for_copy`, which answers "" for a non-string, and "" is a value the corpus
        contract promises never to record — collapsing "not recorded" into "recorded, blank"
        at the wire would invent a fact. The key is still EMITTED on absence so a reader can
        tell "this build does not send the field" from "no model was recorded"; None means
        NOT RECORDED, three-way ambiguously (unknown id, an index predating the table, or an
        adapter that captured nothing), exactly as `corpus.conversation_model` documents.

        SANITIZED, because a model id is text an adapter lifted out of a downloaded export
        and `dispatch` does not sanitize results globally — every handler does it explicitly,
        which is precisely how a new wire key gets missed. The STORED value is left alone;
        this is a wire concern.

        NO GUARD FOR A MISSING TABLE. `corpus.open_index` runs `init_index` on every open and
        the DDL is `IF NOT EXISTS`, so an index that predates `conversation_models` gains it
        empty on the way in and answers None — the migration `test_an_index_built_BEFORE_this
        _table_still_works` drives end to end. A `try/except OperationalError` here would be a
        branch no reachable state exercises, and swallowing that error would hide a real
        schema fault behind a plausible "not recorded".

        STILL DEFERRED, INLINE rather than in a footnote: the cost ledger and model-reliance
        reporting D-5 split off remain unbuilt, so there is no aggregate or facet over
        `conversation_models` and no per-model rollup; and the cockpit does not declare or
        render this field (`cockpit/src/ipc/types.ts` is another unit's scope), so the fact
        reaches the wire and stops. UNVERIFIED that one string per conversation is what a UI
        needs — the settling experiment is the cockpit unit that renders it.
        """
        model = corpus.conversation_model(self.conn, conversation_id)
        return None if model is None else _clean(model)


# -------------------------------------------------------------------- entrypoint


def _parse_args(args):
    """Parse the sidecar CLI: an optional ``--index <path>`` that falls back to
    ``$LLM_ANTHOLOGY_INDEX`` then to no corpus. Kept tiny (no branches) so ``main`` stays
    fully covered by its four in-process tests."""
    parser = argparse.ArgumentParser(
        prog="llm_anthology.sidecar",
        description="stdio NDJSON JSON-RPC 2.0 engine over an llm_anthology corpus index",
    )
    parser.add_argument(
        "--index",
        default=None,
        help="path to the corpus index (SQLite); falls back to $LLM_ANTHOLOGY_INDEX, then "
        "serves with no corpus attached (health.ping still answers)",
    )
    return parser.parse_args(args)


def _as_utf8(stream):
    """Force a REAL stdio stream to UTF-8, returning it.

    THE BUG THIS FIXES, measured. ``_dumps`` uses ``ensure_ascii=False``, so a response
    carries real non-ASCII characters. On Windows ``sys.stdout`` defaults to the machine's
    ANSI code page (cp1252 here), so the first ``─`` ``→`` ``✓`` or CJK character in ANY
    response killed the process outright::

        UnicodeEncodeError: 'charmap' codec can't encode character '\\u2500'

    exit 1, zero bytes written, no JSON-RPC error — the host just sees the pipe close. Those
    characters are not exotic in this corpus; agentic transcripts are full of box drawing and
    check marks. (Em-dashes and curly quotes are NOT affected: cp1252 encodes them, which is
    part of why this went unnoticed.)

    It went unnoticed for two compounding reasons, and BOTH masks had to be lifted to see it:
    this developer's box has ``PYTHONIOENCODING=utf-8`` persisted at User scope, so it is
    immune while a stock Windows box is not; and every fixture in the suite was pure ASCII,
    so unsetting that variable alone still left all 1,225 tests green. The Tauri host passes a
    null ``lpEnvironment`` (``hardened_spawn.rs``), so the shipped engine inherits whatever
    the user happens to have — for everyone but this developer, nothing.

    stdin gets the same treatment: a search query containing CJK has to DECODE correctly on
    the way in, and it faces the identical code-page default.

    Newline mode is deliberately left alone. Windows text mode emits ``\\r\\n``, which is
    untidy for a line-delimited protocol, but the host reads with ``buf.trim_end()``
    (``cockpit/src-tauri/src/sidecar.rs:66``) and has always handled it. Changing transport
    framing while fixing an encoding bug would be an unverified change riding along with a
    verified one.
    """
    reconfigure = getattr(stream, "reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure(encoding="utf-8")
        except (ValueError, OSError, LookupError):
            # A stream that refuses (already detached, or not a text wrapper) must not turn
            # a hardening step into a new startup crash.
            pass
    return stream


def main(argv=None, stdin=None, stdout=None):
    """Open the index (from ``--index`` or $LLM_ANTHOLOGY_INDEX; None -> no corpus) and serve on
    the given streams (defaulting to the real stdio). This is the entrypoint the cockpit
    launches as ``python -m llm_anthology.sidecar --index <path>``.

    Only the REAL stdio is forced to UTF-8 (see :func:`_as_utf8`). A caller that hands in its
    own streams owns their encoding, and silently mutating them would be a surprise."""
    args = sys.argv[1:] if argv is None else list(argv)
    path = _parse_args(args).index or os.environ.get("LLM_ANTHOLOGY_INDEX")
    conn, corpus_error = None, ""
    if path:
        try:
            conn = corpus.open_index(path)
        except corpus.IndexVersionError as exc:
            # SERVE ANYWAY. This raised straight out of `main` before, and the cockpit —
            # which SPAWNS this process and then waits on a reply — got a corpse: exit 1,
            # ZERO bytes of stdout, a traceback nothing in the app catches or renders.
            # Decision G-2 says a user's existing corpus must survive an upgrade, and the
            # least survivable form that can take is a stack trace. `Sidecar(None)` was
            # already a supported state, so the fix is to REACH it instead of dying: the
            # process comes up, `health.ping` answers, and every corpus call returns a typed
            # INDEX_REBUILD_REQUIRED naming the command to run.
            corpus_error = corpus.rebuild_guidance(exc)
    try:
        Sidecar(conn, corpus_error=corpus_error).serve(
            stdin if stdin is not None else _as_utf8(sys.stdin),
            stdout if stdout is not None else _as_utf8(sys.stdout),
        )
    finally:
        if conn is not None:  # release the index on EOF/shutdown
            conn.close()
    return 0


# ------------------------------------------------ D-3 search facets (APPENDED, see below)
#
# WHY THESE THREE LIVE AT THE BOTTOM AND NOT BESIDE `_opt_int` / `_req_str`, WHERE A READER
# WOULD LOOK FIRST. `cockpit/src/ipc/mock.ts` and `types.ts` document this module by citing
# exact line numbers — roughly forty of them, reaching most of the way down the file — and
# `tests/test_citation_anchors.py` pins every one against the line it names. (That table is
# the authority for the current set; a number repeated here would just be a second copy free
# to rot, which is the defect the table exists to catch.) Inserting a helper up with the
# other `_opt_*` functions pushes all of those citations down, and the repair is then not
# "re-anchor a test" — it is editing citation TEXT inside two cockpit files, which this work
# unit does not own. So the new code is APPENDED, exactly as `corpus.py`'s schema-version
# section is and for exactly the same reason, and `_search_query`/`_run_search` were rewritten
# to the same line count they already had. Module globals resolve at CALL time, so the
# position costs nothing at runtime.
#
# The honest cost of the constraint, stated rather than hidden: proximity. A reader looking
# for the `since` validator beside the other param readers will not find it there. This
# section header is the compensation, and it is a worse one than adjacency would have been.


def _search_filters(params):
    """The D-3 facet triple ``(provider, since, until)`` off the wire, VALIDATED -> -32602.

    VALIDATED HERE, AT THE EDGE, and not lazily inside the query builder. `_run_search`
    short-circuits on a query with no usable token, so a malformed ``since`` beside a query
    of pure punctuation would have produced a cheerful zero-hit page instead of an error —
    the same "looks like a true negative" failure `corpus.date_bound` exists to prevent, one
    layer up.

    ``corpus.date_bound`` is REUSED rather than restated, so the RPC and the library cannot
    come to disagree about what a date is. Its ValueError is TRANSLATED to -32602 because
    letting it escape as -32603 "internal error" would tell the UI the engine broke when the
    truth is that the user typed a bad date; only -32602 lets the UI say which field.
    """
    provider = params.get("provider")
    if provider is not None and not isinstance(provider, str):
        raise RpcError(-32602, "provider must be a string")
    bounds = []
    for key in ("since", "until"):
        if key not in params:
            bounds.append(None)
            continue
        try:
            bounds.append(corpus.date_bound(params[key], key))
        except ValueError as e:
            raise RpcError(-32602, str(e))
    return (provider, bounds[0], bounds[1])


def _opt_bucket(params):
    """The optional ``histogram`` granularity -> a `corpus.search_histogram` bucket name, or
    None when the caller did not ask for one.

    ABSENT MEANS DO NOT COMPUTE IT, which is why this is a granularity STRING and not a
    boolean with a default: the cockpit already calls ``search.query``, and an old caller
    must pay neither a new response key nor a second SQL query. ``True`` is refused
    explicitly rather than coerced — a flag-shaped value from a caller that guessed the API
    has to fail loudly instead of silently selecting a granularity nobody chose.
    """
    if "histogram" not in params:
        return None
    value = params["histogram"]
    if isinstance(value, str) and value in corpus.SEARCH_BUCKETS:
        return value
    raise RpcError(-32602, "histogram must be one of %s" % ", ".join(sorted(corpus.SEARCH_BUCKETS)))


def _hits_over_time(conn, query, filt, bucket):
    """``{"histogram": [{"bucket": key, "count": n}, ...]}``, or ``{}`` when no granularity
    was asked for.

    A DICT rather than a list-or-None so the caller MERGES it into the response instead of
    branching on the wire shape. That is what keeps the pre-D-3 response exactly three keys:
    absent means the key never appears at all.

    DELIBERATELY NOT PAGE-SCOPED. It rolls up the whole filtered match set, not the ``limit``
    rows this page returned, because its entire job is to tell the user where the OTHER pages
    are. Hence its counts sum to ``total`` and not to ``len(hits)`` — an invariant
    `test_the_histogram_counts_sum_to_the_total_it_is_drawn_beside` pins, because a roll-up
    that disagreed with the result count would draw a March missing conversations the list
    beside it can still open.

    It re-derives the match expression rather than being handed `_run_search`'s. The two must
    agree — a histogram over a different expression would be a different question — and
    `fts_match_expression` is a pure tokenizer over one short string, so the honest choice
    between a second call and widening `_run_search`'s return shape is the second call.

    THE KEY IS `_clean`ed. It is a SLICE OF `created_at`, which an adapter copied out of a
    source file, so it is other-process-influenceable text bound for a UI — the exact class
    this module's privacy boundary covers. `dispatch` does not sanitize results globally
    (every handler does it explicitly, which is how a new wire key gets missed), so a
    zero-width space inside a corrupt timestamp reached the wire until this call was added.
    """
    if bucket is None:
        return {}
    match = fts_match_expression(query)
    if not match:  # the same short-circuit `_run_search` makes, same reason
        return {"histogram": []}
    return {
        "histogram": [
            {"bucket": _clean(key), "count": count}
            for key, count in corpus.search_histogram(conn, match, bucket, *filt)
        ]
    }


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
