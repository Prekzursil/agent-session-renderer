"""Pin the `<engine-file>:<line>` citations in the cockpit IPC layer to real code.

WHY THIS EXISTS. `cockpit/src/ipc/mock.ts` and `types.ts` document the engine surface by
citing exact lines. Those anchors DRIFT, and nothing else catches it. Two measured sweeps:

  * `maintenance.py` — 26 of 35 citations landed on unrelated code, four on blank lines.
  * `sidecar.py` · `dedup.py` · `discover.py` · `metadata.py` ·
    `test_sidecar_maintenance.py` — 102 citations audited, **21 wrong**, of which
    **14 of 14 `discover.py` anchors** needed correcting (ten landed on unrelated code or
    a blank line). The other four engine files were clean: `metadata.py` 9/9 and
    `test_sidecar_maintenance.py` 8/8 correct, `dedup.py` 10/10 correct.

The claims were almost all true; the anchors had rotted. That is not cosmetic. A reader who
follows `discover.py:673` to check what a built-index `detail` carries lands on a blank line
and concludes the comment is nonsense, so the next person re-derives by hand what the
citation was supposed to save them. This test makes that drift a red build instead of a slow
decay.

WHAT IT ASSERTS. For each pinned citation: the cited line must still CONTAIN a token
belonging to the construct the claim is about. Not an exact-text match — that would break on
a reword — and not a line-number equality against a pinned constant, which is
self-falsifying (an equality-to-a-pinned-value check reports a legitimate edit as a broken
detector). A token is the cheapest thing that survives formatting and dies on a real move.

TOKEN STRENGTH, DISCLOSED. Where a cited RANGE opens on a generic line the token is
necessarily weak: `return {` (4 rows), `return [`, `targets = []`, `patterns = [`,
`@property` (3 rows), `def as_dict` (`discover.py` has two). Those rows still catch the
common drift — an insertion above shifts the line and the token vanishes — but a shift that
happens to land on ANOTHER identical generic line would pass. Re-anchoring a correct
citation purely to buy a nicer token was rejected as dishonest, so the residual is named
here instead of hidden. Rows marked `# weak` below are that set.

WHY IN pytest AND NOT vitest. It reads Python source; the Python rail already runs on every
CI leg; and a vitest reaching into `llm_anthology/` needs a `?raw` import that only works
because vitest ignores the Vite `fs.allow` boundary — a coupling not worth a second instance
of.

COVERAGE BOUNDARY — what is now pinned, and what is not.
  * COVERED: every `.py` citation in `mock.ts` and `types.ts`, across all ELEVEN engine
    files they cite (see ENGINES). A citation to an engine file NOT in ENGINES is a
    VIOLATION, not a silent pass, so adding a twelfth file forces a deliberate edit here.
  * NOT COVERED: the other cockpit sources. `ipc/real.ts`, `ui/**` and `graph/**` carry
    their own `<engine-file>:<line>` citations, audited separately and NOT pinned by this
    file. Absence of a pin there is not evidence they are correct — a sweep of
    `discover.py`/`sidecar.py` anchors in one such file found ~11 of 18 wrong.
  * NOT COVERED: `.rs` citations (e.g. `src-tauri/src/lib.rs:91-107`) — the scraper matches
    `.py` only.
  * QUARANTINED: one citation is deliberately left BROKEN, because the sentence it anchors
    is FALSE and rewording a false claim into a true one would destroy the evidence. See
    QUARANTINE.

This file adds no `llm_anthology` code, so it does not move the 100% coverage gate.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

#: Every engine file the two IPC sources cite, keyed by the BASENAME a citation spells.
ENGINES = {
    "maintenance.py": REPO / "llm_anthology" / "maintenance.py",
    "sidecar.py": REPO / "llm_anthology" / "sidecar.py",
    "discover.py": REPO / "llm_anthology" / "discover.py",
    "dedup.py": REPO / "llm_anthology" / "dedup.py",
    "metadata.py": REPO / "llm_anthology" / "metadata.py",
    "research.py": REPO / "llm_anthology" / "research.py",
    "corpus.py": REPO / "llm_anthology" / "corpus.py",
    "codex_rollout.py": REPO / "llm_anthology" / "adapters" / "codex_rollout.py",
    # Added by the G-5/G-6 export-wire change. The IPC sources document the credential
    # scan and the mode projection, and BOTH live here rather than in sidecar.py — so
    # without these two entries every one of those anchors would be a silent pass.
    "export.py": REPO / "llm_anthology" / "export.py",
    "redact.py": REPO / "llm_anthology" / "redact.py",
    "test_sidecar_maintenance.py": REPO / "tests" / "test_sidecar_maintenance.py",
    "test_sidecar_metadata.py": REPO / "tests" / "test_sidecar_metadata.py",
    "test_sidecar_dedup.py": REPO / "tests" / "test_sidecar_dedup.py",
}

TS_FILES = {
    "mock.ts": REPO / "cockpit" / "src" / "ipc" / "mock.ts",
    "types.ts": REPO / "cockpit" / "src" / "ipc" / "types.ts",
}

#: A citation naming its file. The leading `[\w./\\-]*` is GREEDY on purpose: that is what
#: makes `tests/test_sidecar_maintenance.py:194` resolve to the TEST file instead of being
#: read as a `maintenance.py:194` citation. A naive `\bmaintenance\.py:(\d+)` produced eight
#: false readings during the audit; `test_the_scraper_tells_presence_from_absence` locks the
#: fix in both directions.
#: The trailing `((?:,\d+…)*)` group catches the COMMA-LIST spelling — `corpus.py:179,197`
#: and `adapters/gemini.py:1,8`, both real in `discover.py`. Without it the second number is
#: invisible and unpinnable. Neither IPC source uses that shape (measured), so adding it
#: cannot disturb the TS rows.
_PRIMARY = re.compile(r"([\w./\\-]*\.py):(\d+)(?:-(\d+))?((?:,\d+(?:-\d+)?)*)")
_EXTRA = re.compile(r",(\d+)(?:-(\d+))?")

#: A SECONDARY anchor in the same sentence, e.g. "`:645-648` runs ahead of `:669`". It is
#: attributed to the NEAREST primary ON THE SAME LINE by character distance — nearest in
#: EITHER direction, because `types.ts:787` writes the secondary BEFORE its own primary
#: ("schema at `:823-836`). ... (`maintenance.py:870-871`)"). A preceding-only rule orphans
#: it. Nearest-on-the-same-line is also what stops `metadata.py:243-269, :456-463` being
#: charged to a different engine file mentioned earlier in the comment.
#:
#: TWO SPELLINGS, not one. The backticked form is what the IPC sources use; the ENGINE
#: sources also write it BARE after a comma — `(codex_rollout.py:343, :347, :435)`. A
#: backtick-only pattern silently dropped two of those three anchors, and both were wrong,
#: so the detector was hiding exactly the drift it exists to find.
_SECONDARY = re.compile(r"`:(\d+)(?:-(\d+))?|,\s*:(\d+)(?:-(\d+))?")

#: (label, end-of-line pattern, the ONLY next-line start that completes a real citation).
#:
#: `_citations` matches PER LINE (see the split below), so a citation a docstring has WRAPPED
#: is invisible to it — and being invisible is strictly worse than being unpinned, because
#: `test_every_engine_citation_is_pinned` can only demand a pin for a citation it parsed.
#: Same structural defect as a `grep -c` that returned 0 for a quote real but line-wrapped.
#:
#: EACH SHAPE PAIRS ITS OWN COMPLETION, and that pairing is the whole correctness of this
#: table. A loose version — any line ending in a word-plus-period, followed by any line
#: starting with a digit — reported EIGHT wrapped citations, every one of them a numbered
#: list item ("3. turn['branch'] is a git branch NAME"). Over-firing and under-firing are the
#: same failure; requiring `^py:\d` rather than `^\d` is what separates them.
_WRAP_JOINS = (
    ("file.py: / NNN", re.compile(r"\.py:\s*$"), re.compile(r"^\d")),
    ("file. / py:NNN", re.compile(r"\b\w+\.\s*$"), re.compile(r"^py:\d")),
    ("file / .py:NNN", re.compile(r"\b[A-Za-z_]+\s*$"), re.compile(r"^\.py:\d")),
    ("range NNN- / NNN", re.compile(r"\.py:\d+-\s*$"), re.compile(r"^\d")),
    ("`: / NNN", re.compile(r"`:\s*$"), re.compile(r"^\d")),
)


def _wrapped_citations(text):
    """-> [(label, lineno, joined text)] for citations split across a line break."""
    found, lines = [], text.split("\n")
    for i, line in enumerate(lines[:-1]):
        nxt = lines[i + 1].strip()
        for label, end, start in _WRAP_JOINS:
            if end.search(line) and start.match(nxt):
                found.append((label, i + 1, line.strip()[-40:] + " / " + nxt[:40]))
    return found


def _citations(text, engines=None):
    """-> (rows, problems). rows are (engine_basename, cited_line) pairs.

    `problems` collects the two shapes that must never pass silently: a secondary anchor on
    a line with no primary to own it (so its file is unknowable), and a citation to a `.py`
    file absent from ENGINES (so nothing verifies it).
    """
    engines = ENGINES if engines is None else engines
    rows, problems = [], []
    for lineno, line in enumerate(text.split("\n"), 1):
        prims = []
        for m in _PRIMARY.finditer(line):
            base = m.group(1).replace("\\", "/").rsplit("/", 1)[-1]
            prims.append((m.start(), base, int(m.group(2))))
            for extra in _EXTRA.finditer(m.group(4) or ""):
                prims.append((m.start(), base, int(extra.group(1))))
            if base not in engines:
                problems.append(
                    "line %d cites %s:%s, which is not in ENGINES — add it (with its pin "
                    "rows) or remove the citation; an unlisted engine file is verified by "
                    "nothing" % (lineno, base, m.group(2))
                )
        for m in _SECONDARY.finditer(line):
            anchor = m.group(1) or m.group(3)
            if not prims:
                problems.append(
                    "line %d carries the secondary anchor `%s` but no `<file>.py:<line>` "
                    "citation on the SAME line to own it, so its engine file is unknowable. "
                    "Keep a secondary on its primary's line." % (lineno, m.group(0).strip())
                )
                continue
            nearest = min(prims, key=lambda p: abs(p[0] - m.start()))
            rows.append((nearest[1], int(anchor)))
        rows.extend((base, cited) for _pos, base, cited in prims)
    return rows, problems


#: (ts file, engine file, cited line, token that line must contain, what the claim is about).
#:
#: The token is chosen from the FIRST line of each cited range. Where a claim cites a range,
#: only its opening line is pinned — enough to catch a move, cheap enough to stay honest
#: about what it proves.
PINS = [
    (
        "mock.ts",
        "maintenance.py",
        309,
        "PROTECTED_PATH_MARKERS",
        "the protected-store markers, ported verbatim",
    ),
    (
        "mock.ts",
        "maintenance.py",
        399,
        "def _spells_protected",
        "the protected-path matcher this ports",
    ),
    (
        "mock.ts",
        "maintenance.py",
        468,
        "def _effective_destination_root",
        "the effective destination root",
    ),
    (
        "mock.ts",
        "maintenance.py",
        479,
        "def _confirmation_phrase",
        "the phrase the operator must type",
    ),
    ("mock.ts", "maintenance.py", 358, "def _classify", "the lexical outside-store-root half"),
    ("mock.ts", "maintenance.py", 553, "Checked last", "duplicate checked last, so protected wins"),
    ("mock.ts", "maintenance.py", 563, "warnings.append", "the blocked-target DANGEROUS warning"),
    ("mock.ts", "maintenance.py", 541, "planned_sources", "duplicate-target detection"),
    (
        "mock.ts",
        "maintenance.py",
        434,
        "def _measured_size",
        "size measured from disk, not the caller",
    ),
    ("mock.ts", "maintenance.py", 563, "warnings.append", "a DANGEROUS warning per ALLOWED target"),
    ("mock.ts", "maintenance.py", 487, "def _unique_name", "the deterministic -N suffix"),
    (
        "mock.ts",
        "maintenance.py",
        473,
        '"deleted"',
        "a delete quarantines under the checkpoint root",
    ),
    (
        "mock.ts",
        "maintenance.py",
        689,
        "requires_typed_confirmation or not confirmation",
        "the confirmation gate",
    ),
    ("mock.ts", "maintenance.py", 713, "if not apply", "the apply branch the gate precedes"),
    ("mock.ts", "maintenance.py", 714, "moves=preview.plan", "a dry run returns the planned moves"),
    ("mock.ts", "maintenance.py", 799, 'status = doc.get("status"', "restore's first check"),
    ("mock.ts", "maintenance.py", 838, "os.path.lexists(relocated)", "the per-entry restore rule"),
    ("mock.ts", "maintenance.py", 811, "seen_originals", "the duplicate-entry restore guards"),
    ("types.ts", "maintenance.py", 144, "class MaintenanceAction", "the action enum"),
    ("types.ts", "maintenance.py", 163, "class SessionStoreKind", "the store-kind enum"),
    ("types.ts", "maintenance.py", 190, "class SessionCopy", "one session file inside a plan"),
    ("types.ts", "maintenance.py", 205, "last_write_ms", "epoch ms, or null"),
    ("types.ts", "maintenance.py", 588, "is_hot", "a hot target raises a REVIEW warning"),
    (
        "types.ts",
        "maintenance.py",
        563,
        "warnings.append",
        "a DANGEROUS warning per ALLOWED target",
    ),
    ("types.ts", "maintenance.py", 570, "warnings.append", "the closing INFO summary"),
    ("types.ts", "maintenance.py", 154, "class MaintenanceWarningSeverity", "the severity enum"),
    (
        "types.ts",
        "maintenance.py",
        468,
        "def _effective_destination_root",
        "the EFFECTIVE destination",
    ),
    ("types.ts", "maintenance.py", 628, "requires_typed_confirmation=True", "always true"),
    ("types.ts", "maintenance.py", 628, "requires_typed_confirmation=True", "always true"),
    (
        "types.ts",
        "maintenance.py",
        479,
        "def _confirmation_phrase",
        "the exact phrase, from the ALLOWED count",
    ),
    (
        "types.ts",
        "maintenance.py",
        788,
        "skip_unaccounted",
        "without it, the whole batch is refused",
    ),
    ("types.ts", "maintenance.py", 714, 'manifest_path=""', "an empty manifest path on a dry run"),
    (
        "types.ts",
        "maintenance.py",
        291,
        "unaccounted",
        "recorded originals a restore could not account for",
    ),
    ("types.ts", "maintenance.py", 918, "def record_run", "one row of the audit ledger"),
    ("types.ts", "maintenance.py", 885, "MAINTENANCE_SCHEMA", "the ledger schema"),
    (
        "types.ts",
        "maintenance.py",
        949,
        "ORDER BY recorded_at_ms DESC, manifest_path",
        "newest first, path breaks ties",
    ),
    ("types.ts", "maintenance.py", 764, '"pending"', "the pending status"),
    ("types.ts", "maintenance.py", 770, '"executed"', "the executed status"),
    ("types.ts", "maintenance.py", 800, '"restored"', "the restored status"),
    ("types.ts", "maintenance.py", 668, "def read_checkpoint", "opens the manifest directly"),
    ("mock.ts", "discover.py", 109, "DEFAULT_MAX_PER_GROUP", "the per-group cap the census equals"),
    (
        "mock.ts",
        "discover.py",
        293,
        'report: str = "base"',
        "the field the two store shapes differ in",
    ),
    (
        "mock.ts",
        "discover.py",
        735,
        'spec.report == "subdir"',
        "where report decides the named path",
    ),
    (
        "mock.ts",
        "discover.py",
        737,
        "max(mtimes) if mtimes else 0.0",
        "0.0 and never null when nothing is datable",
    ),
    ("types.ts", "discover.py", 185, "class Finding:", "the Finding DTO this mirrors"),
    (
        "types.ts",
        "discover.py",
        737,
        "max(mtimes) if mtimes else 0.0",
        "0.0 and never null when nothing is datable",
    ),
    ("types.ts", "discover.py", 861, '"tables": tuple(sorted', "a built index's detail keys"),
    ("types.ts", "discover.py", 358, 'provider="codex"', "a Codex store's detail keys"),
    ("types.ts", "discover.py", 805, '"size_bytes": _size', "an export file's detail keys"),
    (
        "types.ts",
        "discover.py",
        50,
        "Adding a provider is a TABLE EDIT",
        "why kind/confidence stay plain strings",
    ),
    ("types.ts", "discover.py", 69, "KIND_BUILT_INDEX", "the kind vocabulary"),
    ("types.ts", "discover.py", 73, "CONF_HIGH", "the confidence vocabulary"),
    ("types.ts", "discover.py", 229, "class ScanStats", "what one scan cost"),
    (
        "types.ts",
        "discover.py",
        109,
        "DEFAULT_MAX_PER_GROUP",
        "the cap that names a truncated group",
    ),
    (
        "types.ts",
        "discover.py",
        1000,
        "truncated_groups.append",
        "where a group is recorded as truncated",
    ),
    ("mock.ts", "dedup.py", 149, "@property", "has_larger_copy, the truncated-canonical flag"),
    ("mock.ts", "dedup.py", 123, "last_write_ms: Optional[int]", "epoch ms, or None"),
    ("mock.ts", "dedup.py", 255, "def scan_store", "one store root -> copies + errors"),
    ("mock.ts", "dedup.py", 260, "A missing root", "a missing root is empty, not an error"),
    (
        "types.ts",
        "dedup.py",
        122,
        "store_kind: str = STORE_UNKNOWN",
        "store_kind is a plain str here",
    ),
    ("types.ts", "dedup.py", 88, "STORE_LIVE", "the store-kind string vocabulary"),
    ("types.ts", "dedup.py", 123, "last_write_ms: Optional[int]", "epoch ms, or null"),
    ("types.ts", "dedup.py", 139, "@property", "duplicate_paths, retained as evidence"),
    ("types.ts", "dedup.py", 149, "@property", "has_larger_copy, the truncated-canonical flag"),
    ("mock.ts", "metadata.py", 564, "def tag_counts", "the case-collapsing tag facet"),
    ("mock.ts", "metadata.py", 219, "def clean_tags", "the engine's tag canonicalisation"),
    ("mock.ts", "metadata.py", 533, "if not clauses", "neither filter -> empty, not the catalogue"),
    ("mock.ts", "metadata.py", 248, "def _tags_key", "the sentinel-delimited whole-tag column"),
    ("mock.ts", "metadata.py", 488, "never LIKE", "whole-tag instr(), never a LIKE"),
    ("mock.ts", "metadata.py", 502, "instead of an FTS query", "free text is a substring match"),
    (
        "types.ts",
        "metadata.py",
        533,
        "if not clauses",
        "neither filter -> empty, not the catalogue",
    ),
    ("types.ts", "metadata.py", 564, "def tag_counts", "the case-collapsing tag facet"),
    ("mock.ts", "sidecar.py", 358, "JSON-RPC error envelope", "the {code, message} envelope"),
    (
        "mock.ts",
        "sidecar.py",
        931,
        "_reject_nonlocal_path(index_path",
        "the index_path guard the mock reproduces",
    ),
    (
        "mock.ts",
        "sidecar.py",
        988,
        "Returns immediately",
        "the build reply means ACCEPTED, not finished",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1031,
        "if not sessions_root and not grok_root",
        "at least one source root must be named",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1045,
        '(sessions_root, "sessions_root")',
        "each named root refused if UNC or relative",
    ),
    ("mock.ts", "sidecar.py", 1228, "if snapshot is None", "no job yet is a state, not an error"),
    (
        "mock.ts",
        "sidecar.py",
        1232,
        'requested is not None and requested != snapshot["job_id"]',
        "a stale job_id is refused, not answered",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1239,
        '"sessions_root": _clean(snapshot["sessions_root"])',
        "build_status reports the root the job started with",
    ),
    (
        "types.ts",
        "sidecar.py",
        1020,
        'sessions_root = _opt_str(params, "sessions_root")',
        "every corpus.build param is optional",
    ),
    (
        "types.ts",
        "sidecar.py",
        1031,
        "if not sessions_root and not grok_root",
        "the only refusal: NEITHER root named",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1212,
        '"state": "idle"',
        "idle before any build, rather than erroring",
    ),
    ("mock.ts", "sidecar.py", 712, "self.research_backend", "the MockBackend fallback"),
    (
        "mock.ts",
        "sidecar.py",
        1654,
        "Partial update: an OMITTED field",
        "the metadata.set tri-state",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1748,
        "Scan the known Codex stores under an EXPLICIT",
        "dedup.scan requires codex_home",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1895,
        "SessionStoreKind.UNKNOWN",
        "the edge forces every target to UNKNOWN",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1937,
        "result.executed and result.manifest_path",
        "only an applied run is recorded",
    ),
    (
        "types.ts",
        "sidecar.py",
        944,
        '"index_path": _clean(index_path)',
        "corpus.create returns {index_path, created}",
    ),
    ("types.ts", "sidecar.py", 365, "def _clean", "the hidden-unicode strip, via _sanitize_tree"),
    (
        "types.ts",
        "sidecar.py",
        988,
        "Returns immediately",
        "the build reply means ACCEPTED, not finished",
    ),
    ("types.ts", "sidecar.py", 1210, "def _corpus_build_status", "the poll-safe status surface"),
    (
        "types.ts",
        "sidecar.py",
        747,
        '"research.synthesize"',
        "the research methods exist on the engine",
    ),
    ("types.ts", "sidecar.py", 712, "self.research_backend", "the MockBackend fallback"),
    (
        "types.ts",
        "sidecar.py",
        1606,
        "research.extract_entities(views, self.research_backend)",
        "extraction routes through the same backend",
    ),
    ("types.ts", "sidecar.py", 1598, "return {", "the annotation DTO"),
    (
        "types.ts",
        "sidecar.py",
        1626,
        "the absorbed csm annotation layer",
        "annotations are local-only by design",
    ),
    (
        "types.ts",
        "sidecar.py",
        1647,
        "Un-annotated reads back as an EMPTY",
        "is_empty rather than an error",
    ),
    ("types.ts", "sidecar.py", 1653, "def _metadata_set", "the metadata.set surface"),
    (
        "types.ts",
        "sidecar.py",
        1654,
        "Partial update: an OMITTED field",
        "the tri-state is the whole point",
    ),
    (
        "types.ts",
        "sidecar.py",
        1660,
        "if tags is not None and not isinstance",
        "a non-list tags is -32602",
    ),
    ("types.ts", "sidecar.py", 1683, "def _metadata_search", "the metadata.search surface"),
    (
        "types.ts",
        "sidecar.py",
        1685,
        "With neither filter the result is empty",
        "a blank query dumps nothing",
    ),
    ("types.ts", "sidecar.py", 1581, "return [", "the search row DTO"),
    ("types.ts", "sidecar.py", 1715, '{"tag": _clean(tag)', "one entry of the tag facet"),
    (
        "types.ts",
        "sidecar.py",
        1719,
        "Codex physical copies -> one logical session",
        "dedup is a view, never a delete",
    ),
    (
        "types.ts",
        "sidecar.py",
        1722,
        "The paths it returns are LOCAL filesystem paths",
        "display-sensitive, absent from MetadataView",
    ),
    ("types.ts", "sidecar.py", 1638, "return {", "the DedupSession DTO"),
    ("types.ts", "sidecar.py", 1735, "return {", "the dedup.scan result"),
    (
        "types.ts",
        "sidecar.py",
        1776,
        "the ONLY destructive surface",
        "why the client never sends a preview back",
    ),
    (
        "types.ts",
        "sidecar.py",
        1793,
        '"session_id": copy.session_id',
        "one session file inside a plan",
    ),
    ("types.ts", "sidecar.py", 1795, "copy.store_kind.value", "a real enum serialized via .value"),
    ("types.ts", "sidecar.py", 1801, "def _preview_dto", "the plan preview DTO"),
    ("types.ts", "sidecar.py", 1809, '"blocked": [', "a refused target and its reason"),
    ("types.ts", "sidecar.py", 1813, '"warnings": [', "the warning DTO"),
    ("types.ts", "sidecar.py", 1821, '"plan": [', "the planned moves"),
    ("types.ts", "sidecar.py", 1761, "return {", "the execute/restore result"),
    ("types.ts", "sidecar.py", 1856, "def _maintenance_plan", "maintenance.plan is pure"),
    (
        "types.ts",
        "sidecar.py",
        1866,
        '(("store_root", store_root)',
        "both roots refused if UNC or relative",
    ),
    ("types.ts", "sidecar.py", 1871, '_req_str(params, "action")', "an unknown action is -32602"),
    (
        "types.ts",
        "sidecar.py",
        1882,
        "raw_targets, list) or not raw_targets",
        "targets must be a non-empty array",
    ),
    ("types.ts", "sidecar.py", 1884, "targets = []", "how the edge builds each target"),
    ("types.ts", "sidecar.py", 1888, 'item.get("file_path")', "file_path is required per target"),
    ("types.ts", "sidecar.py", 1893, 'item.get("session_id"', "session_id defaults to empty"),
    (
        "types.ts",
        "sidecar.py",
        1895,
        "SessionStoreKind.UNKNOWN",
        "the edge forces every target to UNKNOWN",
    ),
    ("types.ts", "sidecar.py", 1896, 'item.get("size_bytes", 0) or 0', "size_bytes defaults to 0"),
    ("types.ts", "sidecar.py", 1914, "def _maintenance_execute", "the execute surface"),
    (
        "types.ts",
        "sidecar.py",
        1934,
        "Consumed only once the engine ACCEPTED it",
        "a refused confirmation is correctable",
    ),
    ("types.ts", "sidecar.py", 1941, "def _maintenance_restore", "the restore surface"),
    (
        "types.ts",
        "sidecar.py",
        1946,
        "_reject_nonlocal_path(manifest_path",
        "manifest_path refused if UNC or relative",
    ),
    (
        "types.ts",
        "sidecar.py",
        1748,
        "Scan the known Codex stores under an EXPLICIT",
        "dedup.scan requires codex_home",
    ),
    ("types.ts", "sidecar.py", 358, "JSON-RPC error envelope", "the {code, message} envelope"),
    ("types.ts", "sidecar.py", 810, "params must be an object", "-32602, wrong params"),
    ("types.ts", "sidecar.py", 803, "Internal error", "-32603, an unhandled engine fault"),
    ("types.ts", "sidecar.py", 300, "CORPUS_NOT_INDEXED", "-32000, no corpus attached"),
    ("types.ts", "sidecar.py", 301, "THREAD_NOT_FOUND", "-32001"),
    ("types.ts", "sidecar.py", 302, "DB_BUSY", "-32002, sqlite lock/busy"),
    ("types.ts", "sidecar.py", 303, "the safety model REFUSED", "the maintenance-refused code"),
    (
        "types.ts",
        "sidecar.py",
        307,
        "A second corpus.build while one is still running",
        "the build-in-progress code",
    ),
    ("types.ts", "sidecar.py", 310, "cannot run against THIS engine", "the build-unavailable code"),
    ("types.ts", "sidecar.py", 313, "where a file already exists", "the corpus-exists code"),
    (
        "types.ts",
        "sidecar.py",
        326,
        "INDEX_REBUILD_REQUIRED = -32007",
        "the index-too-old code CF-22 added, distinct from not-indexed, wired to the UI here",
    ),
    (
        "mock.ts",
        "test_sidecar_maintenance.py",
        109,
        "def test_a_parent_traversal_root_is_caught_by_the_ENGINE",
        "traversal is the engine's refusal, not the edge's",
    ),
    (
        "mock.ts",
        "test_sidecar_maintenance.py",
        205,
        "def test_a_refused_confirmation_leaves_the_handle_usable",
        "a typo is correctable without a re-plan",
    ),
    (
        "mock.ts",
        "test_sidecar_maintenance.py",
        345,
        "def test_a_dry_run_does_not_enter_the_ledger",
        "only an applied run enters the ledger",
    ),
    (
        "types.ts",
        "test_sidecar_maintenance.py",
        162,
        "def test_plan_is_pure_and_touches_nothing",
        "plan mutates no filesystem",
    ),
    (
        "types.ts",
        "test_sidecar_maintenance.py",
        227,
        "def test_execute_defaults_to_a_dry_run",
        "apply defaults to False",
    ),
    (
        "types.ts",
        "test_sidecar_maintenance.py",
        205,
        "def test_a_refused_confirmation_leaves_the_handle_usable",
        "a typo is correctable without a re-plan",
    ),
    (
        "types.ts",
        "test_sidecar_maintenance.py",
        235,
        'assert out["executed"] is False',
        "a dry run reports executed False",
    ),
    (
        "types.ts",
        "test_sidecar_maintenance.py",
        345,
        "def test_a_dry_run_does_not_enter_the_ledger",
        "only an applied run enters the ledger",
    ),
    (
        "mock.ts",
        "codex_rollout.py",
        411,
        "MEASURED on a live store",
        "2043 .zst and zero plain .jsonl",
    ),
    ("mock.ts", "codex_rollout.py", 469, "patterns = [", "ingest_sessions globs both forms"),
    (
        "mock.ts",
        "research.py",
        89,
        'response="", responder=None',
        "MockBackend returns '' by default",
    ),
    (
        "types.ts",
        "research.py",
        89,
        'response="", responder=None',
        "MockBackend returns '' by default",
    ),
    (
        "types.ts",
        "research.py",
        76,
        "def synthesize(self, prompt: str) -> str:",
        "the Protocol stub, the only other synthesize",
    ),
    ("mock.ts", "corpus.py", 186, "account", "conversations.account is NOT NULL DEFAULT ''"),
    (
        "types.ts",
        "corpus.py",
        204,
        "CREATE TABLE IF NOT EXISTS conversations",
        "every column NOT NULL, so no nulls",
    ),
    (
        "mock.ts",
        "test_sidecar_metadata.py",
        147,
        "def test_metadata_set_whitespace_only_id",
        "a whitespace-only id is -32602",
    ),
    (
        "types.ts",
        "test_sidecar_metadata.py",
        103,
        "the store orders tags deterministically",
        "tags come back sorted",
    ),
    (
        "types.ts",
        "test_sidecar_metadata.py",
        108,
        "def test_metadata_set_is_partial",
        "an omitted field is untouched",
    ),
    (
        "mock.ts",
        "test_sidecar_dedup.py",
        122,
        "def test_dedup_scan_of_a_missing_home_is_empty_not_an_error",
        "a missing home is empty, not an error",
    ),
    (
        "mock.ts",
        "test_sidecar_dedup.py",
        192,
        "def test_dedup_sessions_is_empty_before_any_scan",
        "no scan yet -> empty",
    ),
    (
        "types.ts",
        "test_sidecar_dedup.py",
        122,
        "def test_dedup_scan_of_a_missing_home_is_empty_not_an_error",
        "a missing home is empty, not an error",
    ),
    ("mock.ts", "sidecar.py", 1366, "def _export_plan", "the dry-run surface the mock mirrors"),
    ("mock.ts", "export.py", 115, "_TEXT_NODE_FIELDS", "the field set a node scan covers"),
    ("mock.ts", "export.py", 250, "def _project_shareable", "project BEFORE tallying and scanning"),
    (
        "mock.ts",
        "export.py",
        270,
        "def _sorted_findings",
        "scope/id/field/offset, so a report is diffable",
    ),
    ("mock.ts", "export.py", 276, "def _located", "what turns a bare alarm into a finding"),
    (
        "mock.ts",
        "export.py",
        300,
        "def _credential_scan",
        "the findings/coverage_limit/scrubbed block",
    ),
    (
        "mock.ts",
        "export.py",
        310,
        "def scan_for_export",
        "a dry run scans without writing, so scrubbed is False",
    ),
    (
        "mock.ts",
        "redact.py",
        205,
        "CREDENTIAL_SHAPE_COVERAGE_LIMIT",
        "the sentence copied verbatim into the mock",
    ),
    ("mock.ts", "redact.py", 250, "def _mask", "first 4 chars + length, never the run itself"),
    (
        "types.ts",
        "sidecar.py",
        1338,
        "def _export_mode",
        "absent means full; empty and null are -32602",
    ),
    (
        "types.ts",
        "sidecar.py",
        1355,
        "def _export_scrub",
        "a real bool or -32602, never a truthiness guess",
    ),
    ("types.ts", "sidecar.py", 1366, "def _export_plan", "the pre-write warning surface"),
    (
        "types.ts",
        "sidecar.py",
        2146,
        "def _project_export_run",
        "the ExportResult DTO, scan forwarded on failure",
    ),
    ("types.ts", "export.py", 104, "EXPORT_MODES", "the mode vocabulary the union mirrors"),
    ("types.ts", "export.py", 276, "def _located", "why a finding carries scope/id/field/offset"),
    ("types.ts", "export.py", 300, "def _credential_scan", "the CredentialScan shape"),
    (
        "types.ts",
        "redact.py",
        205,
        "CREDENTIAL_SHAPE_COVERAGE_LIMIT",
        "coverage_limit is unconditional",
    ),
    (
        "types.ts",
        "redact.py",
        283,
        "def scan_credential_shapes",
        "the shape/offset/preview finding keys",
    ),
    (
        "types.ts",
        "sidecar.py",
        266,
        "loaders.ingest_exports",
        "the seam whose only callers were in cli.py, which is why the app could not import",
    ),
    (
        "types.ts",
        "sidecar.py",
        282,
        "_EXPORT_KEYS = tuple(",
        "the flattened export key list the TS field set mirrors one for one",
    ),
    (
        "types.ts",
        "sidecar.py",
        296,
        "_EXPORT_EXISTENCE_EXEMPT",
        "gemini_harvest is a grouping HINT, so it is not existence-checked",
    ),
    (
        "types.ts",
        "sidecar.py",
        1025,
        "_opt_str(params, key)",
        "every export key is read unconditionally, so a wrong TYPE is a caller bug",
    ),
    (
        "types.ts",
        "sidecar.py",
        1026,
        "specs = [",
        "how a named export becomes a (provider, primary, second) spec",
    ),
    (
        "types.ts",
        "sidecar.py",
        1056,
        "An export is a FILE",
        "an export may be a file OR a directory, so it is exists() not isdir()",
    ),
    (
        "types.ts",
        "sidecar.py",
        1129,
        "Echo the export sources too",
        "the reply echoes accepted export params, as the roots already did",
    ),
    (
        "types.ts",
        "sidecar.py",
        1132,
        "reply.update((key, _clean(value))",
        "the echoed export values are cleaned before they reach the reply",
    ),
    (
        "mock.ts",
        "sidecar.py",
        282,
        "_EXPORT_KEYS = tuple(",
        "the mock refuses on the same key set the engine reads",
    ),
    (
        "mock.ts",
        "sidecar.py",
        614,
        "must be a local path, not a UNC/network path",
        "the UNC refusal wording the mock reproduces verbatim",
    ),
    (
        "mock.ts",
        "sidecar.py",
        631,
        "must be an absolute local path",
        "the absolute-path refusal wording the mock reproduces verbatim",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1026,
        "specs = [",
        "the mock builds the same spec shape so a preview cannot diverge",
    ),
    (
        "mock.ts",
        "sidecar.py",
        973,
        "raise RpcError(-32602,",
        "the no-source-named refusal the mock error text must match",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1061,
        "for name in _EXPORT_KEYS",
        "export paths are guarded in the same refusal order as the engine",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1068,
        "os.path.exists(value)",
        "existence, not isdir, because a Gemini Takeout export is a single file",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1111,
        "job.update(export)",
        "the running job carries the export params it was started with",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1129,
        "Echo the export sources too",
        "the mock echoes export sources so the preview matches the real reply",
    ),
    (
        "mock.ts",
        "sidecar.py",
        1132,
        "reply.update((key, _clean(value))",
        "the echoed export values are cleaned before they reach the reply",
    ),
]

#: (ts file, engine file, cited line, the FALSE sentence, why it is not simply re-anchored).
#:
#: A wrong anchor is drift and gets fixed. A FALSE CLAIM is a different and worse defect, and
#: re-pointing its anchor would launder it: there is no engine line that supports a claim the
#: engine contradicts. So the citation is left exactly as the audit found it and recorded
#: here instead. `test_a_quarantined_claim_has_not_been_quietly_reworded` asserts the false
#: sentence is still present VERBATIM, so editing it is a red build — which is the point:
#: the decision about what the sentence should say belongs to a human, not to whoever next
#: runs a sweep.
#: EMPTY, and that is a RESOLVED state rather than an unused table. The one row this list
#: ever held — types.ts saying `corpus.build` parameters "BOTH are required" — was resolved
#: by a human exactly as the row demanded, and the resolution is recorded in
#: FALSE_PREMISES_FIXED. `test_a_quarantined_claim_has_not_been_quietly_reworded` refuses to
#: pass on an empty list unless that record exists, so emptying this table cannot become a
#: silent way to switch the check off.
QUARANTINE = []


# ---------------------------------------------------------------- the ENGINE-SIDE surface
#
# Everything above pins the citations the COCKPIT makes about the engine. The engine also
# cites ITSELF — `sidecar.py` explains its threading model by pointing at `corpus.py` and
# `loaders.py`, `claude_code.py` justifies its edge shape against `grok.py`, and so on.
# Those anchors rot the same way and were unpinned entirely. A 2026-08-08 sweep of all 63:
# 16 were wrong, of which THREE were not merely mis-anchored but stated something the code
# CONTRADICTS (see FALSE_PREMISES_FIXED). One landed on a blank line.
#
# Kept as separate tables rather than folded into ENGINES/PINS because the two surfaces have
# different membership: `test_the_scrape_finds_citations_at_all` asserts every ENGINES entry
# is still cited BY THE IPC SOURCES, and `build.py` / `index.py` / `chatgpt.py` are cited
# only from inside the engine. Merging the maps would make that test red for a false reason.

#: The engine files that CARRY citations. A file with none does not belong here.
#:
#: HAND-MAINTAINED, AND THAT WAS A HOLE. Every engine test below iterates THIS dict, so a
#: citation-carrying file missing from it is not "unpinned" — it is invisible: no anchor
#: check, no pin requirement, no scrape. Measured 2026-08-10: `corpus.py` acquired NINETEEN
#: citations after the first sweep and was verified by nothing, and two of them
#: (`sidecar.py:737,742`, written twice as a back-reference) were already stale.
#: `test_no_citation_carrying_engine_file_escapes_the_sweep` now derives the set from the
#: tree and fails if this dict disagrees, so the next new source cannot slip through.
PY_SOURCES = {
    "archive.py": REPO / "llm_anthology" / "archive.py",
    "sidecar.py": REPO / "llm_anthology" / "sidecar.py",
    "discover.py": REPO / "llm_anthology" / "discover.py",
    "cli.py": REPO / "llm_anthology" / "cli.py",
    "corpus.py": REPO / "llm_anthology" / "corpus.py",
    "loaders.py": REPO / "llm_anthology" / "loaders.py",
    "claude_code.py": REPO / "llm_anthology" / "adapters" / "claude_code.py",
    "grok.py": REPO / "llm_anthology" / "adapters" / "grok.py",
}

#: Every engine file an engine-side citation NAMES. Same fail-closed rule as ENGINES: a
#: citation to a file absent from here is a VIOLATION, not a silent pass.
PY_TARGETS = {
    "build.py": REPO / "llm_anthology" / "build.py",
    "chatgpt.py": REPO / "llm_anthology" / "adapters" / "chatgpt.py",
    "claude.py": REPO / "llm_anthology" / "adapters" / "claude.py",
    "claude_code.py": REPO / "llm_anthology" / "adapters" / "claude_code.py",
    "cli.py": REPO / "llm_anthology" / "cli.py",
    "codex.py": REPO / "llm_anthology" / "adapters" / "codex.py",
    "codex_rollout.py": REPO / "llm_anthology" / "adapters" / "codex_rollout.py",
    "codex_state.py": REPO / "llm_anthology" / "adapters" / "codex_state.py",
    "corpus.py": REPO / "llm_anthology" / "corpus.py",
    "dedup.py": REPO / "llm_anthology" / "dedup.py",
    "discover.py": REPO / "llm_anthology" / "discover.py",
    "gemini.py": REPO / "llm_anthology" / "adapters" / "gemini.py",
    "grok.py": REPO / "llm_anthology" / "adapters" / "grok.py",
    "index.py": REPO / "llm_anthology" / "index.py",
    "loaders.py": REPO / "llm_anthology" / "loaders.py",
    "render_html.py": REPO / "llm_anthology" / "render_html.py",
    "sidecar.py": REPO / "llm_anthology" / "sidecar.py",
}

#: (source engine file, cited engine file, cited line, token that line must contain, claim).
#: Same token-containment contract as PINS, and the same honesty rule about weak tokens.
PY_PINS = [
    (
        "archive.py",
        "corpus.py",
        1296,
        "return archive.encode_records(",
        "the corpus-side caller this module encodes records for",
    ),
    (
        "archive.py",
        "corpus.py",
        1319,
        "archive.SeekableReader(blob).decompressed_size",
        "the reader used to size a stored body without decompressing it whole",
    ),
    (
        "archive.py",
        "corpus.py",
        1351,
        "for frame in archive.SeekableReader(bytes(row[1]))",
        "the reader used to slice a stored body back out frame by frame",
    ),
    ("sidecar.py", "codex_rollout.py", 392, '"file": rollout_path', "a producer of the `file` key"),
    ("sidecar.py", "codex_rollout.py", 392, '"file": rollout_path', "a producer of the `file` key"),
    (
        "sidecar.py",
        "codex_rollout.py",
        488,
        '"file": path, "stage": "read"',
        "the third producer of `file`",
    ),
    ("sidecar.py", "corpus.py", 328, "sqlite3.connect(path)", "the DEFAULT check_same_thread=True"),
    (
        "sidecar.py",
        "corpus.py",
        317,
        "PRAGMA journal_mode=WAL",
        "WAL is what lets both connections share the file",
    ),
    (
        "sidecar.py",
        "loaders.py",
        490,
        "corpus.open_index(index_path)",
        "the worker opens its OWN connection",
    ),
    ("sidecar.py", "loaders.py", 501, "conn.close()", "...and closes it, inside the worker thread"),
    (
        "sidecar.py",
        "index.py",
        189,
        "if progress is not None",
        "the only cooperative abort point in the stack",
    ),
    (
        "sidecar.py",
        "loaders.py",
        372,
        "def load_corpus",
        "load_corpus DOES accept a progress callback",
    ),
    (
        "sidecar.py",
        "loaders.py",
        499,
        "progress=progress",
        "...and DOES forward it — the old premise is dead",
    ),
    ("sidecar.py", "sidecar.py", 1163, "loaders.load_corpus(", "the worker call that passes none"),
    (
        "sidecar.py",
        "sidecar.py",
        1166,
        "loaders.ingest_exports(",
        "the SECOND uncancellable call site, added when the export half was wired",
    ),
    (
        "sidecar.py",
        "sidecar.py",
        1074,
        'codex_home = _opt_str(params, "codex_home")',
        "codex_home is read OPTIONAL, never required",
    ),
    (
        "sidecar.py",
        "cli.py",
        222,
        "checked = [args.src, args.chatgpt_projects]",
        "the CLI existence-check the export guard ports, harvest deliberately excluded",
    ),
    ("sidecar.py", "index.py", 186, "corpus.set_checkpoint", "the per-chunk commit + checkpoint"),
    ("sidecar.py", "codex_state.py", 131, "def _db_path", "the LIVE Codex store fallback"),
    (
        "sidecar.py",
        "codex_rollout.py",
        478,
        "glob.glob(pattern",
        "ingest_sessions globs, so a typo'd root is silent",
    ),
    (
        "sidecar.py",
        "codex_state.py",
        101,
        "is retried then",
        "a missing/busy state DB is skipped by design",
    ),
    (
        "sidecar.py",
        "loaders.py",
        492,
        "_persist_graph(conn, result)",
        "the graph commits BEFORE the long ingest",
    ),
    (
        "sidecar.py",
        "loaders.py",
        431,
        "result = corpus.Corpus()",
        "load_corpus starts from a FRESH Corpus",
    ),
    (
        "sidecar.py",
        "loaders.py",
        832,
        "upsert_thread(conn",
        "the run is UPSERTed into a previous build's tables",
    ),
    (
        "sidecar.py",
        "loaders.py",
        588,
        'conv.meta["rollout_paths"]',
        "the ingest stores a LIST of absolute leg paths",
    ),
    (
        "discover.py",
        "loaders.py",
        75,
        "never ingest our own output",
        "loaders already refuses its own output tree",
    ),
    (
        "discover.py",
        "corpus.py",
        204,
        "CREATE TABLE IF NOT EXISTS conversations",
        "the index schema",
    ),
    (
        "discover.py",
        "corpus.py",
        222,
        "CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts",
        "its FTS half",
    ),
    (
        "discover.py",
        "codex_state.py",
        47,
        '_DB_NAME = "state_5.sqlite"',
        "the state-DB marker filename",
    ),
    (
        "discover.py",
        "codex_rollout.py",
        1,
        "Codex CLI session rollout logs",
        "the rollout store shape",
    ),
    (
        "discover.py",
        "sidecar.py",
        259,
        '"claude-code": (claude_code',
        "the reparser that makes the finding openable",
    ),
    (
        "discover.py",
        "claude_code.py",
        1,
        "Claude Code transcripts",
        "the adapter that makes this store openable",
    ),
    ("discover.py", "grok.py", 1, "Grok Build session store", "the Grok store shape"),
    ("discover.py", "chatgpt.py", 1, "ChatGPT native export", "the ChatGPT export shape"),
    ("discover.py", "cli.py", 8, "llm-anthology chatgpt", "the CLI verb for it"),
    ("discover.py", "claude.py", 1, "Claude native account-export", "the Claude export shape"),
    ("discover.py", "cli.py", 7, "llm-anthology claude", "the CLI verb for it"),
    (
        "discover.py",
        "loaders.py",
        56,
        "users.json, memories.json",
        "the real sibling set of an export dir",
    ),
    ("discover.py", "codex.py", 1, "Codex task export", "the task-export shape"),
    ("discover.py", "cli.py", 9, "llm-anthology codex", "the CLI verb for it"),
    ("discover.py", "gemini.py", 1, 'Google Takeout "Gemini Apps"', "the Takeout activity shape"),
    ("discover.py", "gemini.py", 8, "probed from the real transcript.json", "its probed schema"),
    (
        "discover.py",
        "codex_state.py",
        133,
        'os.environ.get("CODEX_HOME")',
        "the same home resolution discovery uses",
    ),
    (
        "discover.py",
        "sidecar.py",
        617,
        "def _reject_nonlocal_path",
        "the path refusal this mirrors",
    ),
    (
        "discover.py",
        "codex_state.py",
        11,
        "READ-ONLY + IMMUTABLE",
        "why the probe opens mode=ro&immutable=1",
    ),
    ("cli.py", "loaders.py", 372, "def load_corpus", "load_corpus DOES accept a progress callback"),
    (
        "cli.py",
        "loaders.py",
        499,
        "progress=progress",
        "...and forwards it after every committed chunk",
    ),
    (
        "cli.py",
        "codex_state.py",
        133,
        'os.environ.get("CODEX_HOME")',
        "where the disclosed path resolves from, even when it is NOT read",
    ),
    (
        "cli.py",
        "build.py",
        145,
        "carries NO turns is a silent",
        "the silent false-success this was bitten by",
    ),
    (
        "claude_code.py",
        "corpus.py",
        377,
        "def add_conversation",
        "a duplicate id OVERWRITES, it does not drop",
    ),
    (
        "claude_code.py",
        "discover.py",
        373,
        'provider="claude-code"',
        "the StoreSpec that finds this store",
    ),
    (
        "claude_code.py",
        "discover.py",
        369,
        "Claude Code writes one .jsonl transcript",
        "the corrected openable note",
    ),
    (
        "claude_code.py",
        "grok.py",
        675,
        "def _read_subagents",
        "grok has the PARENT read `subagents/`",
    ),
    (
        "claude_code.py",
        "claude.py",
        199,
        "def _active_path",
        "the DAG walk this deliberately does NOT do",
    ),
    ("claude_code.py", "grok.py", 681, "glob.escape", "the percent/bracket-bearing slug hazard"),
    (
        "claude_code.py",
        "sidecar.py",
        1983,
        '"provider": meta.adapter',
        "the adapter label surfaced as `provider`",
    ),
    (
        "claude_code.py",
        "render_html.py",
        245,
        'if b.type == "media"',
        "the renderer needs a LOCAL relative path",
    ),
    ("claude_code.py", "render_html.py", 194, "body = (", "a result is JSON-dumped"),
    (
        "claude_code.py",
        "claude.py",
        280,
        'for item in m.get("content")',
        "the claude.ai block vocabulary this matches",
    ),
    (
        "claude_code.py",
        "render_html.py",
        180,
        'or "tool"',
        'the renderer already falls back to "tool"',
    ),
    (
        "claude_code.py",
        "codex_rollout.py",
        31,
        "THE DEVELOPER ENVELOPE",
        "the shape codex_rollout drops",
    ),
    (
        "claude_code.py",
        "grok.py",
        543,
        "if not parent or not child",
        "half an edge is never emitted",
    ),
    (
        "loaders.py",
        "corpus.py",
        377,
        "def add_conversation",
        "the re-index that replaced the early-return",
    ),
    (
        "loaders.py",
        "dedup.py",
        38,
        "UNIDENTIFIED COPIES",
        "CF-18: the blank-id rule, re-pointed at the block that SURVIVED cf371fe",
    ),
    ("loaders.py", "codex_rollout.py", 323, "tid = _s(ms.get(", "how a Codex thread id is derived"),
    (
        "loaders.py",
        "codex_rollout.py",
        302,
        'ir.Turn("human"',
        "a human turn carrying the provider item id",
    ),
    (
        "loaders.py",
        "codex_rollout.py",
        310,
        'ir.Turn("assistant"',
        "the assistant turn opened with the first id",
    ),
    ("loaders.py", "grok.py", 316, "def want", "grok never sets a turn uuid at all"),
    (
        "loaders.py",
        "codex_rollout.py",
        96,
        "convenience alias of the node id",
        "thread.id is present by construction",
    ),
    ("loaders.py", "codex_rollout.py", 104, "def thread_id", "the alias property itself"),
    (
        "corpus.py",
        "sidecar.py",
        884,
        "check_same_thread=True (corpus.py:328)",
        "a back-ref: who cites corpus by line",
    ),
    ("corpus.py", "sidecar.py", 889, "WAL (corpus.py:317)", "the other sidecar back-ref"),
    ("corpus.py", "discover.py", 332, "# corpus.py:204,222", "discover's schema citation"),
    (
        "corpus.py",
        "claude_code.py",
        78,
        "`corpus.py:377` (`add_conversation`)",
        "the adapter's add_conversation citation",
    ),
    ("corpus.py", "loaders.py", 535, "(corpus.py:377-390)", "loaders' re-index citation"),
    (
        "corpus.py",
        "corpus.py",
        313,
        "`conversation_rollouts` appears",
        "why a new TABLE is a no-op and a COLUMN is not",
    ),
    (
        "corpus.py",
        "corpus.py",
        317,
        'wal = "PRAGMA journal_mode=WAL"',
        "the WAL pragma whose line others cite",
    ),
    (
        "corpus.py",
        "corpus.py",
        328,
        "conn = sqlite3.connect(path)",
        "the connect whose line others cite",
    ),
    ("corpus.py", "corpus.py", 377, "def add_conversation", "the function whose line others cite"),
    (
        "corpus.py",
        "claude_code.py",
        738,
        '"model_id": self.model_id',
        "one of the two model_id producers",
    ),
    (
        "corpus.py",
        "grok.py",
        596,
        '"model_id": _s(summary.get("current_model_id"))',
        "the other model_id producer",
    ),
    (
        "grok.py",
        "codex_rollout.py",
        159,
        'ir.Block("thinking"',
        "what codex does with a reasoning summary",
    ),
    (
        "grok.py",
        "render_html.py",
        169,
        'if b.type == "thinking"',
        "a thinking block renders in a collapsed <details>",
    ),
    (
        "grok.py",
        "sidecar.py",
        1983,
        '"provider": meta.adapter',
        "the adapter label surfaced as `provider`",
    ),
]

#: Secondary anchors in the engine that belong to a NON-`.py` primary written on an EARLIER
#: line — all three point into `.scratch/CLAUDE-CODE-SCHEMA.md`, cited at
#: `claude_code.py:30`. The scraper cannot attribute them (it only understands `.py`
#: primaries), so they are listed rather than swallowed: a NEW orphan still fails.
#:
#: DISCLOSED DEFECT, not fixed here: `.scratch/` is gitignored (`.gitignore:43`), so those
#: three anchors point at a file that does not exist in a fresh clone. Every reader outside
#: this machine follows them nowhere. Moving the spec into the repo is a call for the owner,
#: not a citation sweep, so it is recorded and left.
#:
#: THE SPELLING IS THE KEY, and it must be the WHOLE anchor as the scraper reports it —
#: `` `:116-122 ``, not `` `:116 ``. The first version of this set recorded three truncated
#: spellings and every one of them went RED, which is the behaviour to keep: an exemption
#: that does not match is an exemption that does not fire, so the orphan is reported. It
#: fails CLOSED. The alternative fixes were both rejected. Inventing a `.py` primary for
#: these lines would be a lie — they anchor into a MARKDOWN spec (the `.md` primary is at
#: `claude_code.py:31`), and rewording honest prose to please a `.py`-only scraper is the
#: dishonesty this file's header already refuses. Dropping the exemption entirely would
#: make the suite permanently red for three citations that are correct.
#: KEYED BY (file, spelling) — NOT by line number, which is what it used to be.
#:
#: The line number was pure maintenance cost with no verification value. It pinned nothing
#: about the citation; it only recorded where the citation happened to sit, so ANY edit
#: above one of these lines reddened the gate for a reason that had nothing to do with
#: citations. That is not theoretical — it fired three times in a single session, twice on
#: edits to the very docstring being corrected, and each time the "fix" was to renumber a
#: waiver that had never been wrong. A gate whose false alarms outnumber its catches is a
#: gate somebody eventually deletes.
#:
#: Dropping the line does NOT widen the waiver, because the exactly-one-site check below
#: replaces what the line was doing: a waiver may cover ONE orphan, and a second occurrence
#: of the same spelling in the same file is reported rather than silently absorbed. So the
#: set still cannot grow coverage by accident — it just stops caring where the line moved.
PY_ORPHAN_SECONDARIES = {
    ("claude_code.py", "`:116-122"),
    ("claude_code.py", "`:120-122"),
    ("claude_code.py", "`:102"),
}

#: (source, target, cited line, token it SHOULD have landed on, why it is not fixed here).
#:
#: Anchors that are BROKEN and belong to a file this sweep may not edit. Recording them beats
#: both alternatives: pinning them normally ships a red build for a defect the sweep cannot
#: close, and omitting them re-opens the exact hole
#: `test_no_citation_carrying_engine_file_escapes_the_sweep` exists to shut.
#:
#: SELF-RETIRING. `test_a_known_broken_anchor_is_still_broken` asserts each is STILL wrong, so
#: the day the owning unit fixes one, this file goes red and says "move it to PY_PINS". A
#: waiver that cannot expire is how a defect becomes permanent.
PY_KNOWN_BROKEN = [
    (
        "loaders.py",
        "claude_code.py",
        263,
        "uuid",
        "ANCHOR-DRIFTED. Cited from loaders.py:409 for the two adapters agreeing on the SHAPE "
        "of a turn `uuid` vs `rollout_path`; :263-277 is now the `_int`/`_bump`/`_first_line` "
        "counter helpers, which say nothing about either. Fixing it means editing loaders.py.",
    ),
]

#: Claims found FALSE — not mis-anchored, but contradicted by the code they cite — and
#: rewritten in place. Recorded so the correction is not silently re-reverted. Unlike
#: QUARANTINE these ARE fixed, because each had a true replacement sentence available.
FALSE_PREMISES_FIXED = (
    "sidecar.py:745-758 and cli.py:88-93 both said `loaders.load_corpus` does not forward "
    "a `progress` callback, so there was 'no hook to honour a cancel through'. It forwards "
    "one at loaders.py:428 and has taken the parameter since loaders.py:319 — and the "
    "comment at loaders.py:381-386 names sidecar.py as the passage its change invalidated, "
    "so the staleness was known and left. What is actually true is narrower and is now "
    "what the comments say: the two CALL SITES pass none.",
    "discover.py:311-313 told a caller 'no adapter in this repository reads that shape "
    "yet', of the Claude Code store. adapters/claude_code.py reads exactly that shape and "
    "sidecar.py:246 wires it into _REPARSERS, so the finding IS openable; the adapter's own "
    "docstring quoted the note and announced it obsolete without editing it.",
    "types.ts said `corpus.build` parameters 'BOTH are required and neither is defaulted by "
    "the engine', and the engine's own docstring said ``codex_home`` is REQUIRED. Both were "
    "FALSE: every one of the three params is read with `_opt_str` (sidecar.py:856-876) and "
    "the only refusal is when NEITHER root is named (sidecar.py:858-861). This was the sole "
    "QUARANTINE row — held broken on purpose because the fix was a human's call, not a "
    "sweep's — and it is now resolved on BOTH sides. The DECISION it justified survives "
    "intact and is what the corrected text says: never DEFAULT codex_home, because "
    "defaulting it once let an automated probe read the owner's live store. Optional is not "
    "lax; 'omitted' means no state graph, not go and find one.",
)


def _read(path):
    """Read a source file, FAILING LOUDLY if it has moved.

    Not `pytest.skip`: a skip on a missing input is the vacuous-pass shape this whole file
    exists to prevent. If a path moved, the pin must go red so someone re-points it.
    """
    if not path.exists():
        pytest.fail(
            "cannot find %s — this pin cannot verify anything until the path is re-pointed "
            "(a skip here would be a green build proving nothing)" % path
        )
    return path.read_text(encoding="utf-8")


def _engine_lines(name):
    return _read(ENGINES[name]).split("\n")


# ----------------------------------------------------------------- the detector's own control


def test_the_scraper_tells_presence_from_absence():
    """The both-states control: the scraper must FIRE on a real citation and stay SILENT on
    the spellings that look like one. Extended with the new engine files, because a control
    that only exercises `maintenance.py` says nothing about the other ten."""
    fire, problems = _citations("see (`llm_anthology/maintenance.py:645`) for the gate")
    assert fire == [("maintenance.py", 645)] and problems == []
    assert _citations("bare (`maintenance.py:295`)")[0] == [("maintenance.py", 295)]

    # THE TRAP: this filename ENDS IN `maintenance.py` but is a different file. A naive
    # `\bmaintenance\.py:(\d+)` graded eight test-file citations against the engine.
    assert _citations("(`tests/test_sidecar_maintenance.py:194-206`)")[0] == [
        ("test_sidecar_maintenance.py", 194)
    ]
    # Same trap, one directory deeper, and for a file whose basename is not a suffix of another.
    assert _citations("(`llm_anthology/adapters/codex_rollout.py:357-359`)")[0] == [
        ("codex_rollout.py", 357)
    ]
    # ...and the windows spelling, since these citations are authored on this box.
    assert _citations(r"(`llm_anthology\sidecar.py:995`)")[0] == [("sidecar.py", 995)]

    # A secondary is charged to the NEAREST primary on its line, in either direction.
    assert _citations("(`maintenance.py:645` ahead of `:669`)")[0] == [
        ("maintenance.py", 669),
        ("maintenance.py", 645),
    ]
    assert _citations("schema at `:823`). ties (`maintenance.py:870`).")[0] == [
        ("maintenance.py", 823),
        ("maintenance.py", 870),
    ]
    # ...so a secondary beside `metadata.py` is NOT charged to a file named earlier elsewhere.
    assert _citations("(`metadata.py:243`, `:456`)")[0] == [
        ("metadata.py", 456),
        ("metadata.py", 243),
    ]

    # Both failure shapes must be REPORTED, not swallowed.
    assert "no `<file>.py:<line>` citation on the SAME line" in _citations("stray `:785`")[1][0]
    assert "not in ENGINES" in _citations("(`llm_anthology/render.py:12`)")[1][0]


def test_the_scrape_finds_citations_at_all():
    """Fail closed on an empty scrape, per TS file AND per engine file.

    Deliberately `> 0` rather than a pinned total: an exact-count assertion is
    self-falsifying — removing one legitimate citation would report "the scrape is broken",
    sending the next reader after a phantom parser bug instead of at their own edit.

    The per-ENGINE leg also catches a dead ENGINES entry: if every citation to a file is
    legitimately removed, this goes red and forces that entry to be deleted deliberately
    rather than left behind as decoration.
    """
    per_engine = {}
    for name, path in TS_FILES.items():
        rows, problems = _citations(_read(path))
        assert not problems, "%s: %s" % (name, "\n  ".join(problems))
        assert rows, (
            "found ZERO engine citations in %s. Either the file no longer documents the "
            "engine (then delete this pin deliberately) or the scraper broke (then fix it) "
            "— but a green build here would prove nothing." % name
        )
        for engine, _line in rows:
            per_engine[engine] = per_engine.get(engine, 0) + 1
    unused = sorted(set(ENGINES) - set(per_engine))
    assert not unused, (
        "ENGINES lists %s, which nothing in mock.ts/types.ts cites any more. Remove the "
        "entry (and its PINS rows) deliberately." % ", ".join(unused)
    )


# ------------------------------------------------------------------------------- the pin


def test_every_pinned_citation_lands_on_its_construct():
    """Each cited engine line must still contain a token from the construct it is cited for."""
    problems = []
    for name, engine, cited, token, about in PINS:
        lines = _engine_lines(engine)
        if cited > len(lines):
            problems.append(
                "%s cites %s:%d for %s, but that file now has only %d lines"
                % (name, engine, cited, about, len(lines))
            )
            continue
        actual = lines[cited - 1]
        if token not in actual:
            problems.append(
                "%s cites %s:%d for %s\n"
                "      expected that line to contain: %r\n"
                "      the line actually contains:    %r\n"
                "      -> the code moved; find %s in %s and re-point the citation"
                % (name, engine, cited, about, token, actual.strip(), token, engine)
            )
    assert not problems, "citation anchors have drifted:\n  " + "\n  ".join(problems)


def test_every_citation_is_pinned():
    """A citation may not be added or re-anchored without also being pinned here.

    Without this, the pin protects only the anchors that happened to be wrong once, and the
    next drift lands in whatever was never listed. Two unpinned anchors were caught this way
    while the maintenance table was being written.
    """
    pinned = {(n, e, c) for n, e, c, _t, _a in PINS}
    pinned |= {(n, e, c) for n, e, c, _s, _w in QUARANTINE}
    unpinned = []
    for name, path in TS_FILES.items():
        rows, _problems = _citations(_read(path))
        for engine, anchor in sorted(set(rows)):
            if (name, engine, anchor) not in pinned:
                unpinned.append(
                    "%s cites %s:%d but no PINS row verifies it — add "
                    '("%s", "%s", %d, "<token on that line>", "<what the claim is about>")'
                    % (name, engine, anchor, name, engine, anchor)
                )
    assert not unpinned, "unverified citations:\n  " + "\n  ".join(unpinned)


def test_every_pinned_engine_citation_lands_on_its_construct():
    """The engine-side twin of the pin above: each cited line must still contain a token
    from the construct it is cited for."""
    problems = []
    for src, target, cited, token, about in PY_PINS:
        lines = _read(PY_TARGETS[target]).split("\n")
        if cited > len(lines):
            problems.append(
                "%s cites %s:%d for %s, but that file now has only %d lines"
                % (src, target, cited, about, len(lines))
            )
            continue
        actual = lines[cited - 1]
        if token not in actual:
            problems.append(
                "%s cites %s:%d for %s\n"
                "      expected that line to contain: %r\n"
                "      the line actually contains:    %r\n"
                "      -> the code moved; find %s in %s and re-point the citation"
                % (src, target, cited, about, token, actual.strip(), token, target)
            )
    assert not problems, "engine citation anchors have drifted:\n  " + "\n  ".join(problems)


#: A token SHAPED like a citation: a dotted identifier followed by `:<line>`. Every segment
#: must begin with a letter or underscore, which is what keeps `192.0.2.1:445` and
#: `127.0.0.1:8812` — both real in these files — out of the match.
_CITATION_SHAPED = re.compile(r"\b([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)+):(\d+)")

#: The suffixes `_PRIMARY` can actually resolve. Anything else ending a citation-shaped
#: token is a spelling the scraper will silently skip.
_READABLE_SUFFIXES = (
    "py",
    "ts",
    "rs",
    "json",
    "html",
    "md",
    "toml",
    "jsonl",
    "mjs",
    "yml",
    "yaml",
    "ps1",
    "sh",
    "lock",
    "cfg",
    "ini",
    "txt",
)


def test_no_citation_uses_a_shape_the_scraper_cannot_SEE():
    """The gate's own blind spot, which is the one thing it cannot report on itself.

    `_PRIMARY` requires a `.py` filename. A FUNCTION-qualified citation —
    `corpus.add_conversation:278-281` — matches nothing, so it is not an unpinned citation,
    it is an INVISIBLE one: `test_every_engine_citation_is_pinned` cannot complain about a
    citation it never parses, and every other leg here is downstream of that same parse.

    That is not hypothetical. Exactly one existed, in `claude_code.py`, and it was wrong in
    both available ways at once: the anchor pointed at `init_index` rather than
    `add_conversation`, and the CLAIM beside it — that a duplicate id is "treated as
    already-present" and "SILENTLY DROPS" — described the pre-reindex early-return. That
    dead premise is the same one that let `loaders._admit` destroy 47% of the real Codex
    store, living on in a second file where nothing could see it. It survived every pass
    this suite has made.

    So the fix is not to teach the scraper one more shape — it is to refuse shapes it cannot
    read, which converts an invisible citation into a loud one. A reader who wants to cite a
    FUNCTION can still name it in prose; what must be machine-checkable is the anchor.
    """
    offenders = []
    for name, path in list(PY_SOURCES.items()) + list(TS_FILES.items()):
        for lineno, line in enumerate(_read(path).split("\n"), 1):
            for m in _CITATION_SHAPED.finditer(line):
                dotted = m.group(1)
                if dotted.rsplit(".", 1)[-1].lower() in _READABLE_SUFFIXES:
                    continue  # a real filename — the scraper reads it
                offenders.append(
                    "%s:%d cites %r, which `_PRIMARY` cannot parse — so nothing verifies "
                    "it. Re-spell it as <file>.py:<line> (name the function in prose if "
                    "that matters) and add a PINS row." % (name, lineno, m.group(0))
                )
    assert not offenders, "citation shapes the scraper cannot see:\n  " + "\n  ".join(offenders)


def test_the_unreadable_shape_detector_can_actually_fire():
    """Control for the test above — its whole value is a NEGATIVE result, and a negative
    result from a detector that cannot fire is worth nothing.

    The real corpus is (now) clean, so the passing case alone would be identical to a regex
    that matches nothing at all. This feeds it the exact string that was live in
    `claude_code.py`, and the two false-positive shapes that must NOT trip it: an IP:port
    and a dotted version, both of which appear in these files for real.
    """

    def unreadable(text):
        return [
            m.group(0)
            for m in _CITATION_SHAPED.finditer(text)
            if m.group(1).rsplit(".", 1)[-1].lower() not in _READABLE_SUFFIXES
        ]

    assert unreadable("`corpus.add_conversation:278-281` treats a duplicate") == [
        "corpus.add_conversation:278"
    ], "the shape that actually shipped must be caught"
    assert unreadable("outbound SynSent to 192.0.2.1:445 (SMB)") == [], (
        "an IP:port is not a citation"
    )
    assert unreadable("the agent-mail server on 127.0.0.1:8812") == []
    assert unreadable("see corpus.py:347 and mock.ts:1241") == [], "real filenames are readable"


def test_no_citation_is_split_across_a_line_break():
    """The scraper's OTHER blind spot: not an unreadable shape, an unreadable POSITION.

    `test_no_citation_uses_a_shape_the_scraper_cannot_SEE` catches a citation whose SPELLING
    `_PRIMARY` cannot parse. This catches one whose spelling is perfect but which a docstring
    has WRAPPED across two lines, so `_citations` — which matches per line — never sees it at
    all. Both produce an invisible citation; only the mechanism differs.

    The prompt for this was a real `grep -c` returning 0 for a sentence that IS present in
    `loaders.py`, wrapped across :581-582. A line-based matcher structurally cannot see text
    a line break has divided, and every leg in this file is downstream of a line-based match.

    SCANS EVERY ENGINE FILE, NOT `PY_SOURCES`, and the difference is the point. PY_SOURCES is
    itself derived from what the scraper can SEE, so a file whose ONLY citation is wrapped
    would be absent from it — invisible to `test_no_citation_carrying_engine_file_escapes_the
    _sweep` as well. Scanning the tree directly is what stops the two holes from covering for
    each other.

    Currently ZERO instances; this is a latent fail-open hole in a fail-closed gate, closed
    before it has cost anything rather than after.
    """
    offenders = []
    paths = [
        p for p in sorted((REPO / "llm_anthology").rglob("*.py")) if "__pycache__" not in p.parts
    ]
    paths += [p for p in TS_FILES.values()]
    for path in paths:
        for label, lineno, joined in _wrapped_citations(_read(path)):
            offenders.append(
                "%s:%d wraps a citation across the line break [%s]: %r — the scraper matches "
                "per line, so nothing parses or verifies it. Re-flow the comment so the whole "
                "`<file>.py:<line>` sits on ONE line."
                % (path.relative_to(REPO).as_posix(), lineno, label, joined)
            )
    assert not offenders, "citations split across a line break:\n  " + "\n  ".join(offenders)


def test_the_wrapped_citation_detector_can_actually_fire():
    """Control for the test above, in BOTH directions — the rule this thread earned.

    A negative result from a probe that cannot fire is worth nothing, and a probe that fires
    on everything is worth less than nothing: the first version of this detector reported
    eight wrapped citations that were all numbered list items, and I was one step from
    reporting them. So this asserts the positive AND pins the exact near-misses that must
    stay silent.
    """

    def wraps(*lines):
        return [lab for lab, _n, _t in _wrapped_citations("\n".join(lines))]

    # FIRES — every join shape, one at a time.
    assert wraps("settled the same question in dedup.", "py:339-345 already") == ["file. / py:NNN"]
    assert wraps("see llm_anthology/corpus.py:", "347 for the re-index") == ["file.py: / NNN"]
    assert wraps("the rule lives in dedup", ".py:339 as stated") == ["file / .py:NNN"]
    assert wraps("the producers at codex_rollout.py:343-", "347 both set it") == [
        "range NNN- / NNN"
    ]
    assert wraps("(`maintenance.py:645` ahead of `:", "669`)") == ["`: / NNN"]

    # STAYS SILENT — the eight phantom findings were all this shape: a sentence ending in a
    # word-plus-period followed by a numbered list item.
    assert wraps("with a synthesized status block.", "3. turn['branch'] is a git branch NAME") == []
    assert wraps("no checkpoint, no directory, no move.", "4. repo_file_citation parts carry") == []
    # ...and ordinary prose that merely ends in a word, or merely starts with a digit.
    assert wraps("the reader reported rollout", "unavailable for a file that exists") == []
    assert wraps("measured over the real store", "2043 .zst and zero plain .jsonl") == []
    # A citation that is NOT wrapped must not be reported as wrapped.
    assert wraps("see corpus.py:347 for the re-index", "and dedup.py:88 for the map") == []


def test_every_engine_citation_is_pinned():
    """No engine-to-engine citation may exist unverified.

    Also the fail-closed leg for the two citation SPELLINGS the original scraper could not
    see — a comma-list primary (`corpus.py:179,197`) and a bare comma secondary
    (`codex_rollout.py:343, :347`). Both are real in this tree and both were WRONG when
    found, so a scraper blind to them is worse than no scraper.

    The last two legs retire DEAD entries, in both directions.

    ORPHANED PIN ROWS. `unpinned` catches a citation with no row; nothing caught a row with
    no citation, and that asymmetry is not academic — five such rows accumulated here, and
    three of them are how a re-anchoring pass lost track of which side had moved. The pin
    said `sidecar.py:934`, the comment said `:928`, both looked deliberate, and the only
    thing that noticed was the token check firing on an unrelated line.

    DEAD EXEMPTIONS. PY_ORPHAN_SECONDARIES already fails closed when a spelling is wrong
    (the orphan is simply reported), but nothing noticed an entry that matches nothing at
    all — the same decoration hazard `test_the_engine_scrape_is_not_silently_empty` guards
    for PY_TARGETS. An exemption is a standing waiver, so it has to be spent or deleted.

    NOT DONE HERE: the IPC twin `test_every_citation_is_pinned` has the same one-directional
    hole, and PINS is not checked for orphaned rows. Left alone deliberately — mock.ts and
    types.ts were being rewritten while this was authored, and adding a gate whose first act
    is to red-build somebody else's in-flight edit is how a useful check gets disabled.
    """
    pinned = {(s, t, c) for s, t, c, _tok, _a in PY_PINS}
    # A known-broken anchor still counts as ACCOUNTED FOR — it is recorded, with a reason and
    # an expiry test, which is the whole difference between a waiver and a blind spot.
    pinned |= {(s, t, c) for s, t, c, _tok, _w in PY_KNOWN_BROKEN}
    unpinned, problems, exercised, cited = [], [], set(), set()
    for name, path in PY_SOURCES.items():
        rows, probs = _citations(_read(path), engines=PY_TARGETS)
        cited.update((name, t, a) for t, a in rows)
        for p in probs:
            spelling = p.split("anchor ")[1].split(" but")[0].strip("`") if "anchor " in p else ""
            key = (name, "`:" + spelling.lstrip("`:"))
            if key in PY_ORPHAN_SECONDARIES:
                # A waiver covers ONE site. This is what the line number used to do, without
                # the false alarms: dropping the line stopped the gate caring WHERE the
                # anchor sits, and this keeps it caring HOW MANY it excuses, so a second
                # occurrence of the same spelling cannot slip in under an existing waiver.
                if key in exercised:
                    problems.append(
                        "%s: a SECOND orphan anchor `%s` — one waiver excuses one site, so "
                        "this one is unwaived. Give it a primary on its own line, or add a "
                        "deliberate second entry." % (name, spelling)
                    )
                    continue
                exercised.add(key)
                continue
            problems.append("%s: %s" % (name, p))
        for target, anchor in sorted(set(rows)):
            if (name, target, anchor) not in pinned:
                unpinned.append(
                    "%s cites %s:%d but no PY_PINS row verifies it — add "
                    '("%s", "%s", %d, "<token on that line>", "<what the claim is about>")'
                    % (name, target, anchor, name, target, anchor)
                )
    assert not problems, "engine citation problems:\n  " + "\n  ".join(problems)
    assert not unpinned, "unverified engine citations:\n  " + "\n  ".join(unpinned)
    orphaned = sorted("%s -> %s:%d" % k for k in pinned - cited)
    assert not orphaned, (
        "PY_PINS rows verify citations that no source makes any more: %s. This is the "
        "mirror of the check above and it is not cosmetic — a row nobody cites is verified "
        "against nothing, yet it reads as coverage. FIVE such rows accumulated silently "
        "before this leg existed, and three of them were how a re-anchoring sweep lost "
        "track of which side had moved: the pin said one line, the comment said another, "
        "and only the pin was ever read. Re-point the row to the line the source now cites, "
        "or delete it with the citation." % ", ".join(orphaned)
    )
    spent = sorted("%s %s`" % k for k in PY_ORPHAN_SECONDARIES - exercised)
    assert not spent, (
        "PY_ORPHAN_SECONDARIES waives %s, which no longer matches any orphan anchor. Either "
        "the citation moved (re-point the entry to the spelling the scraper now reports) or "
        "it is gone (delete the entry) — a waiver nothing spends is decoration, and the next "
        "reader will trust it as evidence the anchor was checked." % ", ".join(spent)
    )


#: The EXACT waivers this file is allowed to carry. Adding a row means editing this set too.
#:
#: Without it PY_KNOWN_BROKEN is a one-way valve: `test_a_known_broken_anchor_is_still_broken`
#: retires a row that gets FIXED, but nothing objected to a row being ADDED, so any future
#: broken anchor could be waived into silence and the suite would stay green. A waiver list
#: that grows unattended is how a gate stops gating.
PY_KNOWN_BROKEN_EXPECTED = {
    ("loaders.py", "claude_code.py", 263),
}


def test_the_known_broken_list_cannot_grow_unnoticed():
    """Adding a waiver must be a DELIBERATE act, not a way to silence a red build.

    The pairing matters: the other leg expires a waiver whose defect got fixed, this one
    refuses a waiver nobody signed off. Together they make the table a ledger with two-sided
    entry rather than a drawer things get put in.
    """
    actual = {(s, t, c) for s, t, c, _tok, _w in PY_KNOWN_BROKEN}
    added = sorted("%s -> %s:%d" % k for k in actual - PY_KNOWN_BROKEN_EXPECTED)
    removed = sorted("%s -> %s:%d" % k for k in PY_KNOWN_BROKEN_EXPECTED - actual)
    assert not added, (
        "NEW known-broken waiver(s) not in PY_KNOWN_BROKEN_EXPECTED: %s. A broken anchor is "
        "not closed by waiving it. Fix it if you can; if you genuinely cannot, add it here "
        "AND say in the row who owns the fix and what decision it is waiting on." % ", ".join(added)
    )
    assert not removed, (
        "waiver(s) %s left PY_KNOWN_BROKEN but are still listed as expected. If the anchor "
        "was fixed, drop it from PY_KNOWN_BROKEN_EXPECTED in the same edit — a stale "
        "expectation is the same decoration hazard the other retirement legs guard against."
        % ", ".join(removed)
    )
    assert len(actual) == len(PY_KNOWN_BROKEN), (
        "PY_KNOWN_BROKEN has duplicate (source, target, line) keys, so one row's stated "
        "reason is shadowing another's."
    )


def test_a_known_broken_anchor_is_still_broken():
    """Expire the waivers. Each PY_KNOWN_BROKEN row must STILL be wrong.

    A waiver that survives its own defect is worse than no waiver: it reads as a considered
    decision while silently excusing a line that someone already fixed. So the moment an
    anchor starts landing, this goes red and asks for the row to be promoted into PY_PINS.
    """
    problems = []
    for src, target, cited, token, why in PY_KNOWN_BROKEN:
        assert why.strip(), "%s -> %s:%d has no stated reason" % (src, target, cited)
        lines = _read(PY_TARGETS[target]).split("\n")
        if cited > len(lines):
            continue  # still past EOF: still broken
        actual = lines[cited - 1]
        if token is not None and token not in actual:
            continue  # still landing on the wrong thing
        problems.append(
            "%s -> %s:%d now RESOLVES (%r). It was waived as broken because:\n      %s\n"
            "      Move it into PY_PINS with a real token, and delete this row."
            % (src, target, cited, actual.strip(), why)
        )
    assert not problems, "a known-broken anchor was fixed:\n  " + "\n  ".join(problems)


# ===================================================== `lib.rs` citations (CF-24)
#
# The gate reads `.py` citations only, by its own docstring. `cockpit/src-tauri/src/lib.rs`
# is cited 39 times from 14 files across `llm_anthology/` and `cockpit/src/`, and it reached
# 1982 lines tonight — a fast-moving target that nothing watches.
#
# THE ROT IS NOT HYPOTHETICAL, IT HAS ALREADY HAPPENED. Measured:
#   * `cockpit/src/ui/corpusBar.test.ts:107` cites `lib.rs:61` and quotes it as
#     `format!("no corpus index at {index_path}")`. Line 61 is `})`.
#   * `cockpit/src/ipc/real.test.ts:30` and `:110` cite `lib.rs:102-108` for `create_corpus`.
#     Line 102 is a bare `///`.
#   * 5 of the 39 anchors land on a structurally EMPTY line (`}`, `})`, `};`, `///`). That is
#     a FLOOR on the drift, not the total — an anchor on real code can still be semantically
#     wrong, as `lib.rs:61` demonstrates.
#
# WHY THIS PINS A COUNT AND NOT 39 TOKEN ROWS. Pinning them would require asserting that
# today's anchors are CORRECT, and they measurably are not. A row saying `lib.rs:61` must
# contain `})` would encode the drift as the expected state and turn the gate into a
# guarantee that the wrong thing stays wrong — the "green gate that lies" failure, which is
# strictly worse than the red one it replaces. Verifying 39 claims spans 13 files owned by
# another unit and is not a one-pass job.
#
# So this guards the DIRECTION that matters: the inventory cannot GROW silently. A new
# `lib.rs` citation, or a new file that starts citing one, fails here and has to be added
# deliberately — at which point the adder can pin it properly. Shrinking is allowed only by
# editing the number, so a fix is also visible. Same fail-closed shape as
# `test_no_citation_carrying_engine_file_escapes_the_sweep`, applied to a language the
# scraper cannot read.

#: Files carrying `lib.rs:<line>` citations -> how many each carries TODAY.
#: NOT an assertion that they are correct — several are known wrong (see above). It is a
#: budget: adding one is a deliberate act, and fixing one means lowering a number.
RS_CITATION_INVENTORY = {
    "cockpit/src/graph/forest.test.ts": 1,
    "cockpit/src/graph/forest.ts": 2,
    "cockpit/src/ipc/index.test.ts": 1,
    "cockpit/src/ipc/mock.test.ts": 3,
    "cockpit/src/ipc/mock.ts": 2,
    "cockpit/src/ipc/real.test.ts": 7,
    "cockpit/src/ipc/real.ts": 3,
    "cockpit/src/ipc/types.ts": 7,
    "cockpit/src/ui/corpusBar.dom.test.ts": 1,
    "cockpit/src/ui/corpusBar.test.ts": 5,
    "cockpit/src/ui/corpusBar.ts": 4,
    "cockpit/src/ui/discoveryPanel.test.ts": 5,
    "cockpit/src/ui/discoveryPanel.ts": 5,
    "llm_anthology/sidecar.py": 1,
}

_RS_CITATION = re.compile(r"lib\.rs:(\d+)")


def _rs_citation_census():
    """-> {posix path: count} for every `lib.rs:<line>` citation in the scanned tree."""
    out = {}
    for sub in ("llm_anthology", "cockpit/src"):
        for path in sorted((REPO / sub).rglob("*")):
            if path.suffix not in (".py", ".ts") or "node_modules" in path.parts:
                continue
            hits = _RS_CITATION.findall(path.read_text(encoding="utf-8"))
            if hits:
                out[path.relative_to(REPO).as_posix()] = len(hits)
    return out


def test_no_new_lib_rs_citation_is_added_unwatched():
    """The inventory may SHRINK by a deliberate edit; it may not grow by accident."""
    actual = _rs_citation_census()
    added = {f: n for f, n in actual.items() if n > RS_CITATION_INVENTORY.get(f, 0)}
    assert not added, (
        "new `lib.rs:<line>` citation(s) in %s. lib.rs is ~1982 lines and moving, and "
        "NOTHING re-anchors these — 5 of the existing 39 already land on a bare `}` or "
        "`///`. Pin the new one properly or do not add it: raise the count here only with "
        "the anchor verified against the line it names." % sorted(added)
    )
    gone = {
        f: RS_CITATION_INVENTORY[f]
        for f, n in ((f, actual.get(f, 0)) for f in RS_CITATION_INVENTORY)
        if n < RS_CITATION_INVENTORY[f]
    }
    assert not gone, (
        "citation(s) removed from %s without lowering RS_CITATION_INVENTORY. A stale budget "
        "is the decoration hazard every other retirement leg here guards against — it would "
        "silently re-admit the same number of unverified citations later." % sorted(gone)
    )


def test_the_lib_rs_census_can_actually_see_a_citation():
    """Control. A census that matched nothing would make the budget above vacuously green,
    which is the shape this file exists to refuse."""
    assert sum(_rs_citation_census().values()) == sum(RS_CITATION_INVENTORY.values()) > 0
    assert _RS_CITATION.findall("see lib.rs:61 and lib.rs:102-108") == ["61", "102"]
    assert _RS_CITATION.findall("no citation here") == []


def test_no_citation_carrying_engine_file_escapes_the_sweep():
    """DERIVE the source set from the tree; a hand-maintained list cannot fail closed.

    Every other engine test iterates PY_SOURCES, so omission is not a weaker check — it is NO
    check. `corpus.py` proved it: nineteen citations, two of them already stale, verified by
    nothing, because nobody added it to the dict. This walks `llm_anthology/**/*.py` and
    requires that anything carrying a `<file>.py:<line>` citation is declared.

    Deliberately asymmetric. A file listed in PY_SOURCES that no longer cites anything is
    caught by `test_the_engine_scrape_is_not_silently_empty`; this leg catches the opposite
    and more dangerous direction, a file nothing is watching.
    """
    undeclared = []
    for path in sorted((REPO / "llm_anthology").rglob("*.py")):
        if "__pycache__" in path.parts or path.name == "__init__.py":
            continue
        rows, _problems = _citations(path.read_text(encoding="utf-8"), engines=PY_TARGETS)
        if rows and path.name not in PY_SOURCES:
            undeclared.append(
                "%s carries %d engine citation(s) but is not in PY_SOURCES, so NOTHING "
                "verifies them — add it (and its PY_PINS rows)"
                % (path.relative_to(REPO).as_posix(), len(rows))
            )
    assert not undeclared, "citation sources escaping the sweep:\n  " + "\n  ".join(undeclared)


def test_the_engine_scrape_is_not_silently_empty():
    """Fail closed per SOURCE file, and retire a dead PY_TARGETS entry deliberately.

    Same reasoning as the IPC twin: a `> 0` floor rather than a pinned total, because an
    exact-count assertion reports a legitimate edit as a broken detector.
    """
    seen = set()
    for name, path in PY_SOURCES.items():
        rows, _probs = _citations(_read(path), engines=PY_TARGETS)
        assert rows, (
            "found ZERO engine citations in %s. Either it no longer cites other engine "
            "files (then delete its PY_SOURCES entry deliberately) or the scraper broke." % name
        )
        seen.update(t for t, _line in rows)
    unused = sorted(set(PY_TARGETS) - seen)
    assert not unused, (
        "PY_TARGETS lists %s, which no engine source cites any more. Remove the entry "
        "(and its PY_PINS rows) deliberately." % ", ".join(unused)
    )


def test_the_scraper_reads_both_secondary_spellings():
    """The both-states control for the two shapes added with the engine sweep.

    Each must FIRE on the real spelling and the comma-list must not swallow a following
    sentence. Without this, `_SECONDARY` could quietly regress to backtick-only again and
    every bare `, :347` would vanish from the pinned set with the suite still green.
    """
    # bare comma secondaries, as sidecar.py:548 writes them
    rows, problems = _citations(
        "(`codex_rollout.py:343, :347, :435`) every producer", engines=PY_TARGETS
    )
    assert problems == []
    assert sorted(rows) == [
        ("codex_rollout.py", 343),
        ("codex_rollout.py", 347),
        ("codex_rollout.py", 435),
    ]
    # comma-list primaries, as discover.py writes them
    assert sorted(_citations("# corpus.py:179,197 — the index schema", engines=PY_TARGETS)[0]) == [
        ("corpus.py", 179),
        ("corpus.py", 197),
    ]
    assert sorted(_citations("# adapters/gemini.py:1,8 — Takeout", engines=PY_TARGETS)[0]) == [
        ("gemini.py", 1),
        ("gemini.py", 8),
    ]
    # a lone range still reports only its opening line, as before
    assert _citations("(`loaders.py:64-66`)", engines=PY_TARGETS)[0] == [("loaders.py", 64)]
    # and the backticked spelling still works, so the IPC rows are unaffected
    assert _citations("(`maintenance.py:645` ahead of `:669`)")[0] == [
        ("maintenance.py", 669),
        ("maintenance.py", 645),
    ]


def test_the_recorded_false_premises_are_not_re_asserted():
    """The two FALSE claims this sweep fixed must not creep back verbatim.

    A rewritten sentence is only as durable as the next person's memory of why. These two
    were each contradicted by code that a LATER change introduced, which is the hardest
    class to notice by reading — so the exact dead phrasings are asserted absent.

    A LITERAL SUBSTRING BAN, AND IT CATCHES A QUOTATION TOO. This is deliberate, and it
    has already fired once for that reason: the corrected `cli.py` comment quoted its own
    dead phrasing back ('an earlier version said load_corpus "..."'), which is a MENTION,
    not a re-assertion — and the build went red anyway. The fix was to paraphrase the
    mention, not to teach this test the difference. A use-vs-mention-aware check would let
    a genuine re-assertion hide inside quote marks, and this gate's whole value is that it
    cannot be argued with. Paraphrasing costs the comment nothing: the `_build_index`
    comment in `cli.py` still says exactly what the old claim was and why it died. So if
    this goes red, fix the SOURCE — do not add a quotation carve-out here.

    (No line number on that pointer on purpose. Nothing pins a citation made from THIS
    file — adding it to PY_SOURCES would demand pinning the deliberately-broken control
    strings below too — so an unverifiable `cli.py:<line>` here would be the exact rot the
    module exists to stop. A construct name survives the edit; a line number does not.)
    """
    assert len(FALSE_PREMISES_FIXED) > 0, "the record of what was corrected may not be emptied"
    progress_is_forwarded = (
        "load_corpus takes `progress` (loaders.py:319) and forwards it (loaders.py:428)"
    )
    dead = [
        (REPO / "llm_anthology" / "cli.py", "exposes no progress hook", progress_is_forwarded),
        (
            REPO / "llm_anthology" / "sidecar.py",
            "loaders.load_corpus does not forward one",
            progress_is_forwarded,
        ),
        (
            REPO / "llm_anthology" / "discover.py",
            "# reads that shape yet, so this finding",
            "adapters/claude_code.py reads the Claude Code shape and sidecar.py:246 wires it "
            "into _REPARSERS",
        ),
        # The former QUARANTINE row, resolved on BOTH sides. Pinned as dead phrasings so the
        # resolution cannot be reverted by a later sweep that only reads one of the two.
        # SCOPED TO corpus.build ON PURPOSE, and the scoping is the whole lesson. A bare
        # ban on "``codex_home`` is REQUIRED" went red against `_dedup_scan`'s docstring
        # (sidecar.py:1431) — where the claim is TRUE, because that method reads the param
        # with `_req_str` (sidecar.py:1436). Conflating the two methods is exactly how the
        # false premise was born: corpus.build's docstring copied dedup.scan's rule onto a
        # param it reads with `_opt_str`. So the dead phrasing carries the clause that
        # names dedup.scan, and dedup.scan's own correct sentence stays untouched.
        (
            REPO / "llm_anthology" / "sidecar.py",
            "is REQUIRED and never defaulted, exactly as ``dedup.scan``",
            "that is corpus.build's docstring, where codex_home is read with _opt_str "
            "(sidecar.py:876) and the only refusal is NEITHER root named (sidecar.py:858-861). "
            "It is OPTIONAL there — never DEFAULTED, which is the true half worth keeping. "
            "dedup.scan is the method that genuinely requires it (_req_str, sidecar.py:1436)",
        ),
        (
            TS_FILES["types.ts"],
            "BOTH are required and neither is defaulted",
            "all three corpus.build params are read with _opt_str (sidecar.py:856-876)",
        ),
    ]
    problems = []
    for path, phrase, why in dead:
        if phrase in _read(path):
            problems.append(
                "%s has re-acquired the refuted claim %r. It is FALSE: %s. See "
                "FALSE_PREMISES_FIXED." % (path.name, phrase, why)
            )
    assert not problems, "a corrected false premise came back:\n  " + "\n  ".join(problems)


def test_a_quarantined_claim_has_not_been_quietly_reworded():
    """A quarantined FALSE claim must survive VERBATIM until a human decides what it says.

    This is the one place the file asserts exact text rather than a token, and deliberately
    so: the value of the record is that the wrong sentence is still readable. Rewording it
    to something true would erase the evidence that it was ever wrong, which is exactly how
    a defect gets re-introduced later.

    The table is now EMPTY, because the only row in it was resolved — by a human, which is
    what it was waiting for. An empty table would make this function pass vacuously, so an
    empty table is legal only against a recorded resolution.
    """
    if not QUARANTINE:
        assert any("QUARANTINE row" in entry for entry in FALSE_PREMISES_FIXED), (
            "QUARANTINE is empty and nothing in FALSE_PREMISES_FIXED records a resolved "
            "quarantine, so this test now passes vacuously — the single outcome it exists "
            "to prevent. Either restore the row or record how it was resolved."
        )
    problems = []
    for name, engine, cited, sentence, why in QUARANTINE:
        assert why.strip(), "%s:%s quarantine row has no stated reason" % (name, cited)
        body = _read(TS_FILES[name])
        if sentence not in body:
            problems.append(
                "%s no longer contains the quarantined sentence\n"
                "      %r\n"
                "      If it was FIXED: delete this QUARANTINE row and add a normal PINS row\n"
                "      for the corrected anchor. If it was merely reworded, put it back —\n"
                "      the reason it is quarantined is:\n      %s" % (name, sentence, why)
            )
            continue
        lines = _engine_lines(engine)
        if cited <= len(lines) and lines[cited - 1].strip():
            problems.append(
                "%s:%d was quarantined as a BROKEN anchor under a false claim, but that "
                "line now holds code (%r). Someone re-pointed it without resolving the "
                "claim. The claim is the problem:\n      %s"
                % (engine, cited, lines[cited - 1].strip(), why)
            )
    assert not problems, "quarantine drift:\n  " + "\n  ".join(problems)
