/**
 * IPC wire contract (engine <-> UI).
 *
 * These interfaces mirror, field-for-field, the DTOs the committed Python sidecar
 * (`llm_anthology/sidecar.py`) emits over stdio NDJSON JSON-RPC 2.0. Optional fields marked
 * `?` are the ones the sidecar OMITS when empty/falsy (see `_thread_node` /
 * `_search_query`); fields typed `| null` are always present but may be null
 * (see `_thread_meta`). Keeping the shapes exact is what lets the integrate stage
 * swap the mock for the real sidecar with a one-line flag flip (see `./index.ts`).
 */

/** One spawn-graph node. `id` maps 1:1 to a record id (used as the canvas node id). */
export interface ThreadNode {
  id: string;
  title: string;
  /**
   * The ADAPTER that produced this thread: "codex", "grok", "claude-code", ... — the same
   * meaning `SearchHit.provider` and `corpus.stats.providers` carry. This is the field the
   * provider palette keys on.
   */
  provider: string;
  /**
   * The MODEL VENDOR the session ran against ("openai"), which is a DIFFERENT fact and is
   * often empty. Never pass this to `providerTint`: measured over 250 real Codex rollouts
   * it is 'openai' 92.8% of the time and absent for the rest, so tinting by it painted
   * every Codex node the "unknown" grey. It used to be delivered as `provider`.
   */
  model_provider: string;
  /** Model slug; omitted by the sidecar's lean node projection. */
  model?: string;
  /** Tokens used; omitted when 0. */
  tokens?: number;
  /** Epoch ms; null for a synthesized dangling node with no threads-table row. */
  created_at_ms: number | null;
  updated_at_ms?: number;
  git_branch?: string;
  cwd?: string;
  agent_role?: string;
  agent_nickname?: string;
  preview?: string;
  /** Out-degree: distinct threads this node spawned. */
  child_count: number;
  /** Distance to nearest root (a root is 0), shortest parent path. */
  depth: number;
}

/** One directed spawn edge: `parent` spawned `child`. */
export interface SpawnEdge {
  parent: string;
  child: string;
  /** Spawn/child outcome (e.g. completed / failed); omitted when empty. */
  status?: string;
}

/** One full-text search hit. */
export interface SearchHit {
  conversation_id: string;
  thread_id?: string;
  snippet: string;
  score: number;
  provider: string;
  ts_ms?: number;
}

/** `health.ping` result. Works even with no corpus attached. */
export interface HealthInfo {
  ok: boolean;
  engine_version: string;
  ir_version: string;
  corpus_ready: boolean;
}

/** `corpus.stats` result. `providers` is a provider -> conversation-count map. */
export interface CorpusStats {
  conversations: number;
  records: number;
  threads: number;
  edges: number;
  bytes: number;
  providers: Record<string, number>;
}

/** `graph.subtree` result. */
export interface Subtree {
  nodes: ThreadNode[];
  edges: SpawnEdge[];
}

/**
 * The D-3 histogram granularity, mirroring `corpus.SEARCH_BUCKETS`. The
 * value doubles as an ISO-prefix WIDTH in the engine — year=4, month=7, day=10 — which is
 * why the vocabulary is closed and a near-miss is refused rather than coerced.
 */
export type SearchBucket = "year" | "month" | "day";

/** One histogram column: an ISO date PREFIX and how many matches fall under it. */
export interface SearchHistogramBucket {
  /** `2026`, `2026-03` or `2026-03-15`, per the requested granularity. */
  bucket: string;
  count: number;
}

/**
 * `search.query` result.
 *
 * `histogram` IS OPTIONAL, AND THAT IS THE WIRE RATHER THAN A CHOICE. The engine merges the
 * key in only when the caller asked for a granularity (`_hits_over_time`); absent means the
 * key never appears, so an old caller pays neither a new response field nor a second query.
 *
 * Contrast `ExportPlan.mode` / `ExportResult.credential_scan`, which are REQUIRED: the engine
 * always returns those, so required is what models that wire honestly and optional would let
 * an adapter omit them and still typecheck. Same discipline — model the wire exactly — and it
 * lands on the opposite answer here because the wire itself differs. An always-present
 * `histogram: []` would be a lie a UI could not distinguish from "asked, and empty".
 */
export interface SearchResult {
  hits: SearchHit[];
  total: number;
  took_ms: number;
  /** Present ONLY when `SearchParams.histogram` named a granularity. */
  histogram?: SearchHistogramBucket[];
}

/** `thread.get` result: the full node projection (every field present, may be null). */
export interface ThreadMeta {
  id: string;
  title: string;
  /** The ADAPTER — see `ThreadNode.provider`. */
  provider: string;
  /** The MODEL VENDOR — see `ThreadNode.model_provider`. Not for tinting. */
  model_provider: string;
  tokens: number | null;
  created_at_ms: number | null;
  updated_at_ms: number | null;
  git_branch: string | null;
  cwd: string | null;
  agent_role: string | null;
  agent_nickname: string | null;
  preview: string | null;
  child_count: number;
  depth: number;
  has_rollout: boolean;
}

export interface ConversationBlock {
  type: string;
  text: string;
  data?: unknown;
  citations?: unknown;
}

export interface ConversationTurn {
  role: string;
  uuid?: string;
  timestamp?: string | null;
  blocks: ConversationBlock[];
  branch?: unknown;
}

/** A fully-parsed conversation body. */
export interface ConversationAvailable {
  id: string;
  title: string;
  provider: string;
  created_at?: string | null;
  updated_at?: string | null;
  account?: string | null;
  ir_version?: string;
  available: true;
  turns: ConversationTurn[];
  meta?: unknown;
  parse_errors?: number;
}

/** An honest partial for a conversation whose body is not retrievable. */
export interface ConversationStub {
  id: string;
  title?: string;
  provider?: string;
  created_at?: string | null;
  updated_at?: string | null;
  account?: string | null;
  turns: [];
  available: false;
  reason: string;
}

export type Conversation = ConversationAvailable | ConversationStub;

/** Ordering for `graph.roots`. */
export type RootOrder = "created" | "recent" | "title";

export interface RootsParams {
  limit?: number;
  offset?: number;
  order?: RootOrder;
}

/**
 * `conversation.list` parameters (`Sidecar._conversation_list`).
 *
 * Reaches conversations in corpora with zero thread rows (e.g. downloaded ChatGPT / Claude /
 * Gemini / Codex exports). Default `limit` is 100 and `offset` is 0; `provider` narrows the
 * list while keeping recency-descending order (`updated_at` else `created_at`, ties broken by
 * ascending `id`, undated rows last).
 */
export interface ConversationListParams {
  limit?: number;
  offset?: number;
  provider?: string;
}

/** One row returned by `conversation.list` (`Sidecar._conversation_list`). */
export interface ConversationSummary {
  id: string;
  title: string;
  provider: string;
  created_at: string;
  updated_at: string;
  turn_count: number;
}

/**
 * `search.query` parameters, including the D-3 facets.
 *
 * `since` / `until` are INCLUSIVE PREFIX bounds, not timestamps: `2026` covers the year and
 * `2026-03` covers the month, at whatever granularity the caller expressed. Accepted forms
 * are exactly `YYYY`, `YYYY-MM`, `YYYY-MM-DD` and nothing else — `2026-3` is refused, because
 * the comparison is a prefix compare and a six-character bound would match nothing at all.
 * An empty result is the worst possible answer to a typo: it cannot be told apart from a true
 * negative. The engine validates at the edge (`_search_filters`) and answers -32602.
 *
 * A bound also EXCLUDES undated rows, deliberately (`corpus.search_filter_sql`) — otherwise
 * `until` would admit exactly the rows `since` rejects.
 *
 * The engine references in this block name CONSTRUCTS rather than `<file>:<line>`, against
 * this file's usual convention and on purpose: they point into `sidecar.py`/`corpus.py`, which
 * were being actively rewritten when this landed, so a line number would have been a claim
 * about a moving target and stale within the hour. A function name survives the move and is
 * greppable. Upgrade these to pinned line citations once that file settles — the pin table is
 * the better tool whenever it can actually be kept true.
 */
export interface SearchParams {
  q: string;
  limit?: number;
  offset?: number;
  provider?: string;
  /** Inclusive lower bound, `YYYY` | `YYYY-MM` | `YYYY-MM-DD`. */
  since?: string;
  /** Inclusive upper bound, same three forms. */
  until?: string;
  /**
   * Ask for a hits-over-time roll-up at this granularity. ABSENT MEANS DO NOT COMPUTE IT —
   * a granularity string rather than a boolean precisely so that omitting it costs an
   * existing caller nothing, neither a response key nor a second query (`_opt_bucket`).
   */
  histogram?: SearchBucket;
}

/**
 * `graph.rollup` value: per-node subtree aggregates, mirroring `llm_anthology/rollup.py`'s
 * `RollupMetrics` (every value a non-negative int; `self_count` is always 1). The wire
 * form is the flat dataclass `asdict`, so the field names are snake_case.
 */
export interface RollupMetrics {
  /** Tokens this node alone used (0 for a dangling id with no thread row). */
  self_tokens: number;
  /** Tokens this node PLUS every distinct descendant used (diamond-deduped). */
  subtree_tokens: number;
  /** Always 1 — present so `subtree_count == sum of descendants' self_count` holds. */
  self_count: number;
  /** Count of this node PLUS all distinct descendants (a leaf is 1). */
  subtree_count: number;
  /** Greatest shortest-path spawn distance to any subtree node (a leaf is 0). */
  max_depth: number;
  /** Direct out-degree (== the node's fan-out). */
  child_count: number;
}

/** `graph.rollup` result: `{thread_id: RollupMetrics}` over EVERY graph node. */
export type RollupTable = Record<string, RollupMetrics>;

/**
 * `graph.timeline` result: the spawn tree's creation-event axis for a time scrubber.
 * `events` is the sorted, DISTINCT set of node creation timestamps (epoch ms);
 * `min_ms`/`max_ms` bound that range (both null when no node is dated); `undated_count`
 * is how many graph nodes carry no timestamp (a dangling edge endpoint) and so float
 * outside the axis.
 */
export interface Timeline {
  events: number[];
  min_ms: number | null;
  max_ms: number | null;
  undated_count: number;
}

/**
 * `graph.at` result: the spawn graph as it stood AS-OF a timestamp. Same shape as
 * {@link Subtree}, but the members are the time-travel snapshot — nodes whose
 * `created_at_ms <= T` (an undated dangling node is ALWAYS present) and edges whose
 * CHILD is present as-of T (an edge's time is its child's spawn time). Both are sorted
 * by stable id.
 */
export interface GraphSnapshot {
  nodes: ThreadNode[];
  edges: SpawnEdge[];
}

/** One side of a changed-node field delta: `[old, new]`, post-sanitize. */
export type ChangedValue = string | number | null;

/** A changed node's per-field `{field: [old, new]}` map (declaration order). */
export type ChangedFields = Record<string, [ChangedValue, ChangedValue]>;

/**
 * `graph.diff` result: the structural delta between two spawn-graph snapshots, mirroring
 * the sidecar's `_project_diff`. Node deltas are sorted id lists; edge deltas are
 * status-FREE {@link SpawnEdge}s (edge identity is the (parent, child) pair), sorted by
 * (parent, child); `changed_nodes` is `{id: {field: [old, new]}}`. In the time-travel
 * variant (`graph.diff{as_of_a?, as_of_b?}`) `changed_nodes` is always empty — the two
 * snapshots view one immutable corpus, so a node in both is byte-identical — but the
 * field is carried for parity with the sidecar's two-index diff.
 */
export interface CorpusDiffDto {
  added_nodes: string[];
  removed_nodes: string[];
  added_edges: SpawnEdge[];
  removed_edges: SpawnEdge[];
  changed_nodes: Record<string, ChangedFields>;
}

/**
 * The G-6 export projection. `full` is the archive of record — every field, unchanged.
 * `shareable` drops the `preview` excerpt and relativizes `cwd`/`rollout_path` to `~`.
 * The vocabulary is the engine's `EXPORT_MODES` (`export.py:104`).
 *
 * ABSENT means `full` — the mode that changes nothing. Anything ELSE unrecognized is a
 * -32602, INCLUDING `""` and `null`: the engine deliberately does NOT use `_opt_str`'s
 * empty-collapses-to-unspecified convention here (`sidecar.py:1338`), because a client bug
 * that sent an empty string would otherwise be answered with archive-of-record bytes while
 * its user believed they had asked for the shareable projection.
 */
export type ExportMode = "full" | "shareable";

/**
 * One credential-shape hit, LOCATED. `scope`/`id`/`field`/`offset` is the difference
 * between a finding and a bare alarm — it is what lets a reader go and look at the thing
 * (`export.py:276`). `preview` is MASKED; the raw matched run is never put on the wire
 * (`redact.py:283`).
 */
export interface CredentialFinding {
  /** The pinned shape label — which pattern matched, not the matched text. */
  shape: string;
  /** Character offset of the run inside `field`. */
  offset: number;
  /** A MASKED excerpt. Never the raw secret. */
  preview: string;
  /** Whether the hit sits on a graph node or a spawn edge. */
  scope: "thread" | "edge";
  /** The thread id, or `<parent>-><child>` for an edge. */
  id: string;
  /** Which field of that node/edge carried it. */
  field: string;
}

/**
 * The G-5 credential-shape warning (`export.py:300`), carried by BOTH export RPCs.
 *
 * `coverage_limit` IS THE LOAD-BEARING FIELD and it is unconditional — present with zero
 * findings, by design (`redact.py:205`). It states what the scan cannot see: it matches
 * credential SHAPES and is blind to personal and medical content, so an empty `findings`
 * list is NOT a safety verdict. Rendering the findings without that sentence turns a
 * shape-matcher into what a reader will mistake for a PII tool, so anything that surfaces
 * this must surface the sentence too.
 *
 * `scrubbed` reports whether bytes were actually replaced. A dry run is always false.
 */
export interface CredentialScan {
  findings: CredentialFinding[];
  coverage_limit: string;
  scrubbed: boolean;
}

/**
 * `export.plan` result: a dry-run tally of what `export.run` would write (no write, no
 * filesystem access) — `sidecar.py:1366`.
 *
 * This is the PRE-WRITE WARNING SURFACE. A dry run is the only moment the user can still
 * choose a different mode or opt into a scrub, so the warning has to live here and not
 * only in the result of a write that already happened.
 */
export interface ExportPlan {
  /** Distinct graph nodes (threads UNION edge endpoints, incl. any dangling parent). */
  node_count: number;
  /** Directed spawn edges. */
  edge_count: number;
  /** Conversations (thread rows) whose transcripts would be exported. */
  conversation_count: number;
  /** Estimated exported size in bytes, measured on the graph THIS MODE would write. */
  est_bytes: number;
  /** The projection the tally was measured against. Echoed, never guessed. */
  mode: ExportMode;
  /** The pre-write credential-shape warning for the artifact this mode would write. */
  credential_scan: CredentialScan;
}

/**
 * `export.run` result: the verdict of an actual export. `ok` is the overall success (a
 * write happened AND both fidelity gates passed); `written_path` is present only when a
 * file was written; `graph_gate` / `transcript_gate` are the independent structural /
 * token-fidelity gate verdicts (`sidecar.py:2146`).
 *
 * `credential_scan` is forwarded on FAILURE too. A blocked export is exactly the moment
 * the user is about to retry, and dropping the warning there would make them retry blind.
 * A finding never blocks the write — only the fidelity gates do.
 */
export interface ExportResult {
  ok: boolean;
  written_path?: string;
  graph_gate: boolean;
  transcript_gate: boolean;
  /** The projection actually written. */
  mode: ExportMode;
  /** The credential-shape warning, present on success AND on failure. */
  credential_scan: CredentialScan;
}

/**
 * The data-access surface the cockpit UI codes against. Both the mock and the real
 * (Tauri `invoke`) adapter implement this; the app never imports one directly, only
 * the `ipc` singleton from `./index.ts`.
 */
/**
 * `open_corpus` result: the engine was (re)spawned against `index`.
 *
 * This is a LIFECYCLE call, not a data read — it replaces the sidecar process, so every
 * cached read taken before it is stale afterwards.
 */
export interface OpenCorpusResult {
  ok: boolean;
  index: string;
}

/**
 * `corpus.create` result: an EMPTY index was initialised at `index_path`.
 *
 * A different shape from {@link OpenCorpusResult} on purpose — the engine returns
 * `{index_path, created}` here (`llm_anthology/sidecar.py:944`) and `{ok, index}` there —
 * so the two are not interchangeable. Creating does NOT attach; `openCorpus` still has to
 * follow (`cockpit/src-tauri/src/lib.rs:91-107`).
 */
export interface CreateCorpusResult {
  index_path: string;
  created: boolean;
}

/**
 * One thing auto-discovery found on this machine, mirroring `discover.Finding.as_dict`
 * (`llm_anthology/discover.py:185-218`).
 *
 * Two fields are easy to get wrong and both are load-bearing:
 *
 *   * `newest_mtime` is UNIX **SECONDS** (a float), not milliseconds — everything else in
 *     this app is `_ms`. It is `0.0`, never null, when nothing datable was seen
 *     (`discover.py:737`: `max(mtimes) if mtimes else 0.0`), so 0 means "unknown date"
 *     rather than 1970.
 *   * `detail` is an OPEN dict whose keys vary by provider: a built index carries
 *     `{tables, conversations}` (`discover.py:861-863`), a Codex store
 *     `{rollouts_jsonl, rollouts_zst, state_db, ingestable, items_root}`
 *     (`discover.py:358-362`), a Claude Code store `{"*.jsonl", ingestable, items_root,
 *     project_dirs}`, and an export file `{size_bytes, ambiguous_with?}`
 *     (`discover.py:805-807`). It must be rendered generically; assuming a fixed key set
 *     would silently drop whatever a newly-added provider reports.
 *
 * `kind` and `confidence` are typed as plain `string` rather than unions for the same
 * reason: adding a provider is a table edit in the engine (`discover.py:50-53`), and a
 * UI that narrowed them would have to be recompiled to keep displaying a new one.
 */
export interface DiscoveryFinding {
  provider: string;
  /** `built_index` | `session_store` | `export_file` (`discover.py:69-71`). */
  kind: string;
  /** ABSOLUTE local path. Not redacted on the wire — the sidecar only strips hidden
   *  unicode (`_sanitize_tree` -> `_clean`, `sidecar.py:365-377`) — so it is usable as an
   *  engine argument, and it embeds the local layout, so it is display-sensitive. */
  path: string;
  count: number;
  /** UNIX SECONDS (float). 0 means no datable item was seen. */
  newest_mtime: number;
  /** `high` | `medium` | `low` (`discover.py:73-75`). */
  confidence: string;
  detail: Record<string, unknown>;
}

/**
 * The DECISION G-10 app-data locations, resolved against the real OS environment by
 * `AppLocations::to_json` (`cockpit/src-tauri/src/lib.rs:440-453`).
 *
 * All five are DEFAULTS, not requirements — the user can attach any index they like, and
 * `index_path` is only where the app would put one of its own. Every path is a plain
 * string here because it crossed the wire through `to_string_lossy`.
 *
 * `grant_roots` is the MINIMAL set of directory roots the AppContainer membrane would have
 * to be granted, which is why it is a separate field rather than something a caller
 * derives: the derivation lives in Rust and a second implementation here could drift from
 * it silently.
 */
export interface AppLocations {
  data_dir: string;
  /** The DEFAULT corpus index. A default, not a requirement. */
  index_path: string;
  logs_dir: string;
  cache_dir: string;
  /** Default destination for `export.run` artifacts. */
  exports_dir: string;
  grant_roots: string[];
}

/**
 * `app_info` — static per-install metadata, answered by Rust with NO engine round trip and
 * NO corpus attached (`cockpit/src-tauri/src/lib.rs:48-62`). That is what makes it callable
 * on the boot path, before anything has been opened.
 *
 * MODEL THE WIRE EXACTLY: `locations` and `locations_error` are BOTH always present and
 * exactly one is null (`lib.rs:26-29`), so a consumer branches on shape rather than on a
 * missing key. Resolution genuinely can fail — a stripped environment with no
 * `%USERPROFILE%` / `$HOME` — and a caller that assumed `locations` was always there would
 * be writing the crash it was meant to prevent.
 *
 * `diagnostics` is deliberately left `unknown`. It is the DECISION G-8 "Copy diagnostics"
 * payload and nothing in this change reads a single field of it; typing it here would be
 * inventing a contract that no caller exercises, which is the same unwired-shape problem
 * this type exists to fix. Whoever wires the diagnostics surface owns that shape.
 */
export interface AppInfo {
  name: string;
  version: string;
  /** "not-wired" until a corpus is opened — a bare launch has no sidecar. */
  engine: string;
  locations: AppLocations | null;
  locations_error: string | null;
  diagnostics: unknown;
}

/**
 * What one scan cost and whether it saw everything (`discover.ScanStats`,
 * `llm_anthology/discover.py:229-242`).
 *
 * `truncated_groups` holds `"<provider>/<kind>"` keys whose findings the ENGINE capped at
 * `DEFAULT_MAX_PER_GROUP` (`discover.py:109`, `:1000`) — a truncation that happened before
 * the UI ever saw the data, and therefore a different fact from any collapsing the UI does
 * for display. `errors` is one string per location that could not be read.
 */
export interface DiscoveryStats {
  elapsed_seconds: number;
  roots_scanned: number;
  dirs_visited: number;
  files_examined: number;
  budget_exhausted: boolean;
  truncated_groups: string[];
  errors: string[];
}

/** `sources.discover` result. Answers with NO corpus attached — it is the first-run call. */
export interface DiscoveryResult {
  findings: DiscoveryFinding[];
  stats: DiscoveryStats;
}

/**
 * `corpus.build` parameters. EVERY ONE is optional and none is defaulted by the engine —
 * each is read with `_opt_str` (`llm_anthology/sidecar.py:1020-1067`). Optional is not
 * lax: the engine refuses when NO source at all is named (`sidecar.py:1031-1036`), and omitting
 * `codex_home` means "no state graph" rather than "go find one", because defaulting it
 * would make the app read the user's live private store without being asked.
 *
 * NINE PARAMETERS, IN TWO FAMILIES, and this block used to enumerate only the first.
 *
 *   * THREE SESSION-STORE ROOTS — `sessions_root`, `grok_root`, `claude_root` — each a
 *     directory the engine walks, plus `codex_home` for the Codex state graph.
 *   * SIX DOWNLOADED-EXPORT PATHS — `chatgpt_export`, `chatgpt_projects`, `claude_export`,
 *     `codex_export`, `gemini_export`, `gemini_harvest` — read from `_EXPORT_KEYS`
 *     (`sidecar.py:282`) and turned into ingest specs at `sidecar.py:1025-1028`.
 *
 * The six were MISSING here while the engine had accepted them for a release, and the
 * absence was not inert: `discoveryPanel` told users "this app cannot import a downloaded
 * export yet", the mock's refusal text named only the three roots, and a green test pinned
 * both. The engine's own note at `sidecar.py:266-268` says the seam was added precisely so
 * the app could import an export; it was never propagated across this boundary. So the
 * lesson worth keeping is narrow and mechanical: an RPC parity gate that compares method
 * NAMES cannot see a missing PARAMETER, which is the level a whole capability hid at.
 *
 * MEASURED, not read off the source (in-process `dispatch`, synchronous build runner):
 * `corpus.build{chatgpt_export}` alone is ACCEPTED and reaches `state: "done"`; each SECOND
 * path alone — `{chatgpt_projects}` or `{gemini_harvest}` with nothing else — is refused
 * -32602 with the at-least-one-source text, because `specs` is keyed on the PRIMARY
 * `<provider>_export` (`sidecar.py:1026-1028`) and a second path with no primary names no
 * source at all. A caller sending only a projects file has therefore named nothing.
 */
export interface BuildParams {
  /**
   * The Codex date-nested `YYYY/MM/DD/rollout-*.jsonl` tree. OPTIONAL: every source is
   * opt-in by naming its root, and `corpus.build` refuses only when NONE is named. A
   * machine can hold a Grok store and no Codex store at all.
   */
  sessions_root?: string;
  /**
   * A Grok Build session store (`<enc-cwd>/<session-id>/`). Opt-in, like the above.
   */
  grok_root?: string;
  /**
   * A Claude Code store — the `projects/` tree under a Claude home. Opt-in, like the above.
   *
   * MEASURED against `corpus.build` rather than read off the engine, because the UI has to
   * match its refusals exactly: accepted ALONE with no other source named; UNC (both `\\`
   * and `//` spellings), relative, non-existent and non-string roots each refused -32602
   * with the same wording `grok_root` uses; and the UNC guard fires BEFORE the directory
   * check, so a network path never comes back as "must be an existing directory".
   *
   * An EMPTY STRING means ABSENT, not invalid — it falls through to the at-least-one-source
   * refusal rather than being validated. Same as `grok_root`. Do not send `""` expecting a
   * complaint about it.
   */
  claude_root?: string;
  /**
   * The Codex home whose `state_5.sqlite` spawn graph is merged in. OPTIONAL, and omitting
   * it means "no state graph" — NOT "go find one". The engine used to fall through to the
   * live `~/.codex` when this was absent, which is how an automated probe read the owner's
   * real sessions; that fallback is gone and omission is now the safe choice.
   */
  codex_home?: string;
  /**
   * A downloaded ChatGPT account export — the `conversations.json` file itself, or the
   * directory holding a sharded one. A FILE is honoured as given: the export guard is
   * `os.path.exists`, deliberately NOT the roots' `isdir` (`sidecar.py:1056-1070`), because
   * the single-file case is the one a user actually has.
   *
   * Opt-in like every other source, and enough ON ITS OWN — an export-only build names no
   * root at all and is accepted.
   */
  chatgpt_export?: string;
  /**
   * The optional companion `projects.json` that groups a ChatGPT export.
   *
   * A SECOND path, never a source. `specs` is built from the PRIMARY key
   * (`sidecar.py:1026-1028`), so this alone is refused -32602 — measured. Discovery does not
   * report it either, so nothing in the cockpit sends it today.
   */
  chatgpt_projects?: string;
  /** A downloaded Claude account export (`conversations.json`). Opt-in; sufficient alone. */
  claude_export?: string;
  /** A downloaded Codex task export. Opt-in; sufficient alone. */
  codex_export?: string;
  /** A Google Takeout "Gemini Apps" transcript. Opt-in; sufficient alone. */
  gemini_export?: string;
  /**
   * The optional Gemini harvest file — a grouping HINT, not a corpus.
   *
   * The ONE path the engine does not existence-check (`_EXPORT_EXISTENCE_EXEMPT`,
   * `sidecar.py:296`): a named-but-absent harvest is reported as an error and the ingest
   * still falls back to provisional grouping, so hard-failing it would make a documented
   * path unreachable. It IS still UNC-guarded. Like `chatgpt_projects`, it is a second path
   * and is refused alone.
   */
  gemini_harvest?: string;
}

/** `corpus.build` result: the job was ACCEPTED, not finished (`sidecar.py:988-990`). */
export interface BuildHandle {
  job_id: string;
  state: string;
  /**
   * ALL NINE SOURCE KEYS — the three roots and the six export paths — each echoed AS ITSELF
   * and each `""` when that source was not named, so a Grok-only build carries
   * `sessions_root: ""` alongside a populated `grok_root`, and an export-only build carries
   * both of those empty alongside a populated `chatgpt_export`.
   *
   * UNCONDITIONAL, and that is the load-bearing half. `reply.update(...)` at
   * `sidecar.py:1132` writes every key of the export dict whether or not it was named, on
   * top of the three roots — MEASURED: an export-only handle came back with all twelve keys
   * (nine sources + `job_id`, `state`, `started_ms`), the eight unnamed sources empty.
   * {@link BuildStatus} does the opposite and omits what was not named. That asymmetry is
   * the ENGINE's, not a modelling choice here, and it is documented rather than smoothed
   * over because a client that "helpfully" normalised the two would hide which surface it
   * was actually reading.
   *
   * This said "all three roots" while the engine echoed nine keys. An echo exists exactly so
   * an accepted-then-ignored parameter cannot be invisible (`sidecar.py:1129-1131` says so),
   * and a type that omits six of them defeats that on the client side.
   */
  sessions_root: string;
  grok_root: string;
  claude_root: string;
  chatgpt_export: string;
  chatgpt_projects: string;
  claude_export: string;
  codex_export: string;
  gemini_export: string;
  gemini_harvest: string;
  started_ms: number;
}

/**
 * `corpus.build_status` result (`llm_anthology/sidecar.py:1210-1213`).
 *
 * Poll-safe at any time, INCLUDING before any build has ever started — that answers
 * `{state: "idle", indexed_conversations, errors: []}` rather than erroring, which is why
 * every field except those three is optional here. `state` is `idle` | `running` | `done`
 * | `failed`; `indexed_conversations` is a live `COUNT(*)` off the index, so it climbs
 * while a build runs.
 */
export interface BuildStatus {
  state: string;
  indexed_conversations: number;
  errors: string[];
  job_id?: string;
  sessions_root?: string;
  /**
   * The other two roots the job covers, each present only when that source was named.
   *
   * They exist because `sessions_root` alone cannot describe a job: for a Grok-only or
   * Claude-Code-only build it is EMPTY, so a poller holding nothing but the status could
   * not tell what was being read. The engine recorded both on the job from the start and
   * projected neither, so they were written and read by nothing.
   */
  grok_root?: string;
  claude_root?: string;
  started_ms?: number;
  finished_ms?: number;
  /** Terminal failure text; present only on a failed build. */
  error?: string;
}

// ---------------------------------------------------------------------------
// NOT BOUND: the research plane (`research.*`)
// ---------------------------------------------------------------------------
//
// `research.synthesize` and `research.extract_entities` are registered by the engine
// (`llm_anthology/sidecar.py:747-748`) and deliberately have NO binding here, no Tauri
// command (`cockpit/src-tauri/src/lib.rs:322-333`) and no mock. They are deferred out of v1.
//
// THE REASON IS STRUCTURAL, NOT SCHEDULING. The research plane has no backend at all:
// `main()` constructs `Sidecar(conn)` with no backend arguments, so `research_backend` and
// `local_backend` both fall back to `research.MockBackend()` (`sidecar.py:712-715`), whose
// `synthesize` returns its `response` — default `""` (`llm_anthology/research.py:89-98`). The
// only two `synthesize` implementations in the package are that mock and the Protocol stub
// (`research.py:76`). So BOTH methods return an empty result in the shipped app BY
// CONSTRUCTION — including extraction, which routes through the same
// `self.research_backend` (`sidecar.py:1606`).
//
// Typing them would hand a panel a contract for a feature that cannot produce output, and
// wiring a real LLM backend touches a standing privacy rule about this corpus. Do NOT add
// `ResearchTier` / `ResearchSynthesis` / `ResearchEntities` back without that decision.

// ---------------------------------------------------------------------------
// annotations (`metadata.*`)
// ---------------------------------------------------------------------------

/**
 * One owner-authored annotation (`llm_anthology/sidecar.py:1598-1604`).
 *
 * LOCAL-ONLY BY DESIGN. Alias/tags/notes are deliberately absent from
 * `redact.MetadataView`, so they can never ride the cloud research plane
 * (`sidecar.py:1626-1632`) — they cross only the stdio wire to this UI.
 *
 * Every field is always present. An un-annotated conversation reads back as an EMPTY
 * annotation with `is_empty: true` rather than an error (`sidecar.py:1647-1648`), so a
 * panel can render it unconditionally without a null check.
 */
export interface Annotation {
  conversation_id: string;
  alias: string;
  /** Deterministically ordered by the store (`tests/test_sidecar_metadata.py:103`). */
  tags: string[];
  notes: string;
  /** True when alias, tags and notes are all empty. */
  is_empty: boolean;
}

/**
 * `metadata.set` parameters (`llm_anthology/sidecar.py:1653-1673`).
 *
 * PARTIAL UPDATE, and the tri-state is the whole point (`sidecar.py:1654-1656`):
 *
 *   * field OMITTED (`undefined`) -> left UNCHANGED;
 *   * field present but EMPTY (`""` / `[]`) -> CLEARED.
 *
 * The cockpit edits one field at a time, so a per-field call that sent `{alias}` alone
 * must not blank tags and notes — pinned by `tests/test_sidecar_metadata.py:108-116`. Never
 * send `null`: the engine type-checks with `isinstance(str)` / `isinstance(list)` and a
 * null fails as -32602 (`sidecar.py:1660-1665`).
 */
export interface MetadataSetParams {
  conversation_id: string;
  alias?: string;
  tags?: string[];
  notes?: string;
}

/**
 * `metadata.search` parameters (`llm_anthology/sidecar.py:1683-1692`).
 *
 * The two filters are ANDed, not ORed, and with NEITHER supplied the result is EMPTY — a
 * blank query deliberately does not dump the whole catalogue into the UI
 * (`sidecar.py:1685-1686`, `llm_anthology/metadata.py:533-534`).
 */
export interface MetadataSearchParams {
  /** Free text over the annotation, never over message bodies. */
  text?: string;
  tag?: string;
}

/**
 * One `metadata.search` row: the matching annotation JOINED to its display columns
 * (`llm_anthology/sidecar.py:1581-1595`).
 *
 * Nothing here is nullable. The join reads `conversations`, whose every column is
 * `NOT NULL DEFAULT ''` / `DEFAULT 0` (`llm_anthology/corpus.py:204-216`), so an absent
 * `account` / `thread_id` arrives as `""` and NOT as null — a renderer testing
 * `row.account === null` would never fire.
 *
 * Note the shape difference from {@link SearchHit}: this is an ANNOTATION search, so there
 * is no snippet and no score, and `created_at` / `updated_at` are ISO-ish STRINGS off the
 * index rather than the `_ms` epoch numbers the graph surface uses.
 */
export interface MetadataSearchRow {
  conversation_id: string;
  provider: string;
  account: string;
  title: string;
  created_at: string;
  updated_at: string;
  turn_count: number;
  thread_id: string;
  annotation: Annotation;
}

/**
 * One entry of the tag facet (`llm_anthology/sidecar.py:1715-1716`).
 *
 * Counts collapse CASE-INSENSITIVELY — 'Beta' and 'beta' are one entry with count 2 — and
 * `tag` is the lexicographically-first display form among the variants, ordered by the
 * casefolded tag (`llm_anthology/metadata.py:564-579`). So the facet never lists the same
 * tag twice, and the label shown is not necessarily the form the owner last typed.
 */
export interface TagCount {
  tag: string;
  count: number;
}

// ---------------------------------------------------------------------------
// dedup (`dedup.*`) — a VIEW, never a delete
// ---------------------------------------------------------------------------

/**
 * `dedup.scan` result (`llm_anthology/sidecar.py:1735-1742`).
 *
 * A scan is a READ: `dedup` contains no write/delete/move call, so nothing here can remove
 * one of the owner's files (`sidecar.py:1719-1724`). It does persist the derived view into
 * the attached index.
 *
 * `errors` is one string per store location that could not be read; a MISSING `codex_home`
 * is an empty result, not a failure (`tests/test_sidecar_dedup.py:122-128`).
 */
export interface DedupScanResult {
  /** Distinct LOGICAL sessions after collapsing copies. */
  session_count: number;
  /** Physical files seen on disk (>= `session_count`). */
  copy_count: number;
  /** `copy_count - session_count`: how many physical copies were collapsed away. */
  duplicate_count: number;
  /** Sessions whose canonical copy is SMALLER than one it demoted — see
   *  {@link DedupSession.has_larger_copy}. */
  flagged_truncated: number;
  /** Sessions with no recoverable session id (path-keyed singletons, never merged). */
  unidentified: number;
  errors: string[];
}

/**
 * One logical session and its physical copies (`llm_anthology/sidecar.py:1638-1648`).
 *
 * `store_kind` is a PLAIN STRING here — `dedup.PhysicalCopy.store_kind` is a `str`
 * (`llm_anthology/dedup.py:122`), one of `live` | `backup` | `mirror` | `other` | `unknown`
 * (`dedup.py:88-92`) — whereas the `maintenance.*` surface carries a real enum serialized
 * via `.value` ({@link MaintenanceStoreKind}). Same field name, two different engine types,
 * so do not share one narrowing helper between the surfaces.
 *
 * `canonical_path` and `duplicate_paths` are LOCAL filesystem paths that embed the owner's
 * username. They travel only over this stdio wire and are absent from
 * `redact.MetadataView` (`sidecar.py:1722-1724`) — display-sensitive.
 */
export interface DedupSession {
  session_id: string;
  /** The copy this view puts forward (the LIVE store outranks a mirror). */
  canonical_path: string;
  /** `live` | `backup` | `mirror` | `other` | `unknown` (`dedup.py:88-92`). */
  store_kind: string;
  size_bytes: number;
  /** Epoch ms, or null — `PhysicalCopy.last_write_ms` is `Optional[int]` (`dedup.py:123`). */
  last_write_ms: number | null;
  copy_count: number;
  /** The non-canonical copies, still fully retained as evidence (`dedup.py:139-142`). */
  duplicate_paths: string[];
  /** False when no session id could be recovered from the file OR its name. */
  is_identified: boolean;
  /**
   * True when the canonical copy is SMALLER than one it demoted, i.e. the copy shown is a
   * truncated prefix of a sibling (`dedup.py:149-164`).
   *
   * Store rank outranks size on purpose — a live store must never be demoted behind a
   * stale mirror — but that means a crash-truncated live rollout can win over a complete
   * backup. Nothing is lost on disk (`duplicate_paths` still lists the fuller copy), so
   * the condition is REPORTED rather than silently resolved and a UI can offer the other
   * copy. Ignoring this flag is how a UI shows the owner the shorter conversation.
   */
  has_larger_copy: boolean;
}

// ---------------------------------------------------------------------------
// maintenance (`maintenance.*`) — the ONLY destructive surface
// ---------------------------------------------------------------------------

/** `maintenance.plan` action (`llm_anthology/maintenance.py:144-150`). Closed: any other
 *  value is -32602 (`llm_anthology/sidecar.py:1871-1876`). */
export type MaintenanceActionName = "delete" | "archive" | "move" | "reconcile";

/**
 * A target's store classification (`llm_anthology/maintenance.py:163-170`), serialized from
 * a real `enum` via `.value` (`llm_anthology/sidecar.py:1795`).
 *
 * Every target the RPC edge builds is forced to `UNKNOWN` (`sidecar.py:1895`) — the client
 * cannot assert a store kind — so a plan's `allowed` entries read `"unknown"` unless the
 * engine itself classified them. Do not render this as "we could not tell".
 */
export type MaintenanceStoreKind = "unknown" | "live" | "backup" | "mirror" | "other";

/** One session file inside a plan (`llm_anthology/sidecar.py:1793-1795`,
 *  `llm_anthology/maintenance.py:190-198`). */
export interface MaintenanceCopy {
  session_id: string;
  file_path: string;
  store_kind: MaintenanceStoreKind;
  /** Epoch ms, or null (`maintenance.py:205`). */
  last_write_ms: number | null;
  size_bytes: number;
  /** Being written right now — raises a REVIEW warning (`maintenance.py:588-591`). */
  is_hot: boolean;
}

/** A target the safety model REFUSED, with the reason (`llm_anthology/sidecar.py:1809-1810`). */
export interface MaintenanceBlocked {
  target: MaintenanceCopy;
  reason: string;
  detail: string;
}

/**
 * One preview warning (`llm_anthology/sidecar.py:1813-1814`).
 *
 * A CLEAN PLAN IS NOT A QUIET PLAN. The engine emits a DANGEROUS warning for EVERY allowed
 * target plus a closing INFO summary (`llm_anthology/maintenance.py:563-565`, `:570-573`), so a 2-file
 * plan carries 3 warnings with nothing wrong. A UI that treats a non-empty `warnings` as
 * "something is broken" flags every healthy plan; filter on `severity` instead.
 */
export interface MaintenanceWarning {
  /** 0 INFO | 1 REVIEW | 2 DANGEROUS (`maintenance.py:154-159`). */
  severity: number;
  severity_name: "INFO" | "REVIEW" | "DANGEROUS";
  message: string;
}

/** One planned source -> destination move (`llm_anthology/sidecar.py:1821-1822`). */
export interface PlannedMove {
  session_id: string;
  source: string;
  destination: string;
}

/** One target offered to `maintenance.plan` (`llm_anthology/sidecar.py:1884-1896`). */
export interface MaintenanceTarget {
  /** REQUIRED and non-empty, else -32602 (`sidecar.py:1888-1890`). */
  file_path: string;
  /** Defaults to `""` when omitted (`sidecar.py:1893`). */
  session_id?: string;
  /** Defaults to 0 when omitted (`sidecar.py:1896`). */
  size_bytes?: number;
}

/**
 * `maintenance.plan` parameters (`llm_anthology/sidecar.py:1856-1897`).
 *
 * `store_root` and `checkpoint_root` are REQUIRED non-empty strings; every root is rejected
 * at the RPC edge if UNC or relative (`sidecar.py:1866-1870`), because merely resolving
 * `\\host\share` on Windows initiates an outbound SMB/NTLM authentication. `targets` must
 * be a NON-EMPTY array (`sidecar.py:1882-1883`).
 */
export interface MaintenancePlanParams {
  store_root: string;
  checkpoint_root: string;
  action: MaintenanceActionName;
  targets: MaintenanceTarget[];
  /** Required in practice for `archive` / `move`; ignored for `delete`. */
  destination_root?: string;
}

/**
 * `maintenance.plan` result: a PURE preview under a single-use handle
 * (`llm_anthology/sidecar.py:1801-1818`). No filesystem mutation happens
 * (`tests/test_sidecar_maintenance.py:162-175`).
 *
 * THE CLIENT NEVER SENDS THIS BACK. `maintenance` validates paths against the roots carried
 * INSIDE the preview, so a forged preview rebuilt from client JSON could name its own
 * store/checkpoint/destination root and be honoured. The server therefore keeps its OWN
 * preview object and `maintenance.execute` takes only the opaque `plan_id`
 * (`sidecar.py:1776-1788`). Treat every field here as DISPLAY-ONLY.
 */
export interface MaintenancePreview {
  /** The single-use handle to pass to `maintenance.execute`. Ids are `plan-1`, `plan-2`, … */
  plan_id: string;
  action: MaintenanceActionName;
  store_root: string;
  /**
   * The EFFECTIVE destination, not the one requested (`maintenance.py:468-477`):
   * a `delete` quarantines under `<checkpoint_root>/deleted` and a `reconcile` under
   * `<destination_root>/reconciled`. This is the path the files really go to.
   */
  destination_root: string;
  checkpoint_root: string;
  allowed: MaintenanceCopy[];
  blocked: MaintenanceBlocked[];
  warnings: MaintenanceWarning[];
  plan: PlannedMove[];
  /** Always true (`maintenance.py:628`). */
  requires_checkpoint: boolean;
  /** Always true (`maintenance.py:628`). */
  requires_typed_confirmation: boolean;
  /**
   * The exact phrase the operator must type, e.g. `"DELETE 2 FILES"` / `"ARCHIVE 1 FILE"`
   * (`maintenance.py:479-486`). Derived from the ALLOWED count, never from what the caller
   * offered — so a plan that changed since the operator last looked changes the phrase too.
   * Echo it verbatim; do not reconstruct it client-side.
   */
  required_typed_confirmation: string;
}

/**
 * `maintenance.execute` parameters (`llm_anthology/sidecar.py:1914-1931`).
 *
 * `apply` DEFAULTS TO FALSE, so the destructive act is always an explicit second step
 * (`tests/test_sidecar_maintenance.py:227-237`). The handle is consumed once the engine
 * ACCEPTS the run, so a completed plan cannot be replayed — but a REFUSED confirmation
 * leaves it usable, so a typo is correctable without re-planning (`sidecar.py:1934-1936`,
 * `tests/test_sidecar_maintenance.py:205-217`).
 */
export interface MaintenanceExecuteParams {
  plan_id: string;
  /** Must equal {@link MaintenancePreview.required_typed_confirmation} to apply. */
  confirmation?: string;
  apply?: boolean;
}

/**
 * `maintenance.restore` parameters (`llm_anthology/sidecar.py:1941-1952`).
 *
 * `apply` defaults to false here too, so a caller can see what a restore would do first.
 * `manifest_path` is rejected at the edge if UNC or relative (`sidecar.py:1946`).
 */
export interface MaintenanceRestoreParams {
  /** A `manifest_path` the engine itself issued from a prior `maintenance.execute`. */
  manifest_path: string;
  apply?: boolean;
  /**
   * Restore the accounted moves anyway and REPORT the rest in
   * {@link MaintenanceResult.unaccounted}. Without it an unaccounted move refuses the whole
   * batch rather than guessing (`maintenance.py:788-793`).
   */
  skip_unaccounted?: boolean;
}

/**
 * `maintenance.execute` / `maintenance.restore` result (`llm_anthology/sidecar.py:1761-1767`).
 *
 * `manifest_path` is `""` — NOT null and NOT absent — on a dry run
 * (`llm_anthology/maintenance.py:714`, `tests/test_sidecar_maintenance.py:235-236`), so
 * truthiness is the correct test for "did this write a checkpoint".
 */
export interface MaintenanceResult {
  /** False for a dry run: nothing on disk changed. */
  executed: boolean;
  /** The checkpoint manifest; `""` when nothing was written. Feed it to `maintenance.restore`. */
  manifest_path: string;
  moves: PlannedMove[];
  /** Recorded originals a restore could not account for (`maintenance.py:291`). */
  unaccounted: string[];
}

/**
 * One row of the destructive-run audit ledger (`llm_anthology/maintenance.py:918-927`,
 * schema at `:885-898`). Newest first; `manifest_path` breaks ties (`maintenance.py:949-950`).
 *
 * Only an APPLIED run lands here — a dry run does not
 * (`tests/test_sidecar_maintenance.py:345-352`).
 */
export interface MaintenanceRun {
  manifest_path: string;
  action: string;
  /** `pending` | `executed` | `restored` (`maintenance.py:764`, `:770`, `:800`). */
  status: string;
  recorded_at_ms: number;
  moved_count: number;
  blocked_count: number;
  store_root: string;
}

// ---------------------------------------------------------------------------
// RPC error codes
// ---------------------------------------------------------------------------
//
// THE CODE ARRIVES AS TEXT, NOT AS A FIELD. The sidecar answers a failure with a JSON-RPC
// envelope `{code, message}` (`llm_anthology/sidecar.py:358-362`), but the Rust bridge
// flattens the whole envelope into a STRING —
// `Err(format!("rpc error (id {id}): {err}"))` (`cockpit/src-tauri/src/sidecar.rs:161`) —
// and Tauri's `invoke` rejects with that string. So there is no typed error object to
// narrow: a caller that needs the code has to parse it back out. {@link rpcErrorCode} is
// that parser, and it is the ONLY sanctioned way to read a code — do not hand-roll a
// second regex.

/** A well-formed request whose params were wrong (`llm_anthology/sidecar.py:810`). */
export const RPC_INVALID_PARAMS = -32602;
/** An unhandled engine fault (`llm_anthology/sidecar.py:803`), carrying `{detail}`. */
export const RPC_INTERNAL_ERROR = -32603;
/** No corpus attached — call `openCorpus` first (`llm_anthology/sidecar.py:300`). */
export const RPC_CORPUS_NOT_INDEXED = -32000;
/** `llm_anthology/sidecar.py:301`. */
export const RPC_THREAD_NOT_FOUND = -32001;
/** SQLite lock/busy; the envelope carries `retry_ms` (`llm_anthology/sidecar.py:302`). */
export const RPC_DB_BUSY = -32002;
/**
 * A maintenance request the safety model REFUSED (`llm_anthology/sidecar.py:303-305`).
 *
 * DISTINCT FROM {@link RPC_INVALID_PARAMS} and the distinction is the whole point: the
 * params were well-formed and the operation was DECLINED — unconfirmed, outside the store
 * root, or a single-use plan that has already been spent. A Maintenance panel must branch
 * on this to say "that plan expired, re-plan" instead of a generic failure toast, because
 * the two need completely different next actions from the operator.
 */
export const RPC_MAINTENANCE_REFUSED = -32003;
/**
 * A second `corpus.build` while one is still running (`llm_anthology/sidecar.py:307-309`).
 *
 * THE CORRECT UI IS NOT A RETRY. The engine's own comment is explicit: only one ingest may
 * own the index at a time, so "the client should poll corpus.build_status, not retry". A
 * generic failure toast with a Retry button here trains the operator to do exactly the wrong
 * thing, and each retry earns the same refusal while the real build is progressing fine.
 */
export const RPC_BUILD_IN_PROGRESS = -32004;
/**
 * `corpus.build` cannot run against THIS engine (`llm_anthology/sidecar.py:310-312`): the
 * attached index has no on-disk file (an in-memory database), so the build worker has
 * nothing to reopen.
 *
 * Explicitly NOT RETRYABLE — retrying is guaranteed to fail until a different corpus is
 * attached, so this must not be offered a retry affordance either.
 */
export const RPC_BUILD_UNAVAILABLE = -32005;
/**
 * `corpus.create` was pointed at a path where a file already exists
 * (`llm_anthology/sidecar.py:313-315`).
 *
 * Distinct from {@link RPC_INVALID_PARAMS} deliberately: the path is perfectly VALID, it is
 * simply taken. That distinction is the whole reason the code exists — it lets a UI offer
 * "open that one instead?" or "pick another name", where "bad path" would be a lie.
 */
export const RPC_CORPUS_EXISTS = -32006;

/**
 * The attached index was written by an older schema and must be REBUILT (`sidecar.py:326`).
 *
 * Distinct from {@link RPC_CORPUS_NOT_INDEXED}, and the distinction is the whole point:
 * "not indexed" sends a user hunting for a missing file when the file is present, intact and
 * merely old. A UI that collapses the two tells them to find something they already have.
 *
 * Added here because the engine landed it (`bbac4f8`) and the TS vocabulary lagged: the
 * drift test in `mock.test.ts` reads the engine's source and had gone red. That test is the
 * only thing standing between a new engine code and a cockpit that renders it as an unknown
 * number, so it is a real gate rather than bookkeeping.
 */
export const RPC_INDEX_REBUILD_REQUIRED = -32007;

/**
 * Recover the JSON-RPC code from a rejection, or null when the text carries none.
 *
 * Null is NOT "no error" — it means the failure did not come from the engine's error
 * envelope at all (a transport fault, a mutex poisoning, `no corpus attached` raised by the
 * Rust bridge itself at `lib.rs:45`, or a mock/JS `Error`). Treat null as "unclassified
 * failure", never as success.
 *
 * A missing checkpoint manifest is worth knowing about specifically: `read_checkpoint`
 * opens the file directly (`llm_anthology/maintenance.py:668`), so a bad path raises
 * `FileNotFoundError`, which is NOT a `MaintenanceRefused` and escapes the refusal mapping
 * — it arrives as {@link RPC_INTERNAL_ERROR}, not {@link RPC_MAINTENANCE_REFUSED}.
 */
export function rpcErrorCode(error: unknown): number | null {
  const text = error instanceof Error ? error.message : typeof error === "string" ? error : "";
  const match = /"code"\s*:\s*(-?\d+)/.exec(text);
  return match === null ? null : Number(match[1]);
}

export interface IpcClient {
  /**
   * Attach the engine to the corpus index at `indexPath`, replacing any corpus already
   * open. Every other method on this interface fails with "no corpus attached" until this
   * has succeeded once, so this is the app's entry point rather than an optional extra.
   */
  openCorpus(indexPath: string): Promise<OpenCorpusResult>;

  /**
   * Static per-install metadata, including the DECISION G-10 default app-data locations.
   * REQUIRED, and needs no corpus: this is the one call that answers before anything is
   * attached, which is precisely when the corpus bar needs to say where the default index
   * would live. It was registered in Rust and bound by nothing until CF-1.
   */
  appInfo(): Promise<AppInfo>;

  // -- first-run auto-discovery + ingest -----------------------------------------
  // REQUIRED, unlike the optional Phase-3 block below. These are the only route a fresh
  // install has to a usable corpus, and an adapter that silently omitted one would
  // disable autodetection without any type error — the same invisible-dead-path failure
  // `ipc/index.ts` documents for the mock/real mix-up.

  /**
   * Find AI session data already on this machine. Takes no arguments and needs NO corpus:
   * it runs on a throwaway index-less engine (`cockpit/src-tauri/src/lib.rs:111-125`)
   * precisely because it is the call made when nothing is attached yet.
   */
  discoverSources(): Promise<DiscoveryResult>;
  /** Initialise an EMPTY index at `indexPath`. Refuses to clobber an existing file. */
  createCorpus(indexPath: string): Promise<CreateCorpusResult>;
  /** START an ingest into the ATTACHED index; returns a handle, not a result. */
  corpusBuild(params: BuildParams): Promise<BuildHandle>;
  /** Poll an ingest. Safe before any build (answers `{state:"idle"}`). */
  corpusBuildStatus(jobId?: string): Promise<BuildStatus>;
  healthPing(): Promise<HealthInfo>;
  corpusStats(): Promise<CorpusStats>;
  graphRoots(params?: RootsParams): Promise<ThreadNode[]>;
  graphSubtree(threadId: string, depth?: number): Promise<Subtree>;
  // NOT BOUND (DECISION G-17): `graph.children` and `graph.ancestors`. The engine serves
  // both and Rust registers both commands, but no panel, view or `app.ts` path ever asked
  // for a node's direct children or its ancestor chain — the graph pane renders from
  // `graphRoots` + `graphSubtree`, and the reader walks `threadGet`. Declaring them here
  // obliged both adapters to carry a method nothing called. Re-add WITH the caller.
  searchQuery(params: SearchParams): Promise<SearchResult>;
  threadGet(threadId: string): Promise<ThreadMeta>;
  conversationGet(id: string): Promise<Conversation>;
  conversationList(params?: ConversationListParams): Promise<ConversationSummary[]>;

  // -- Phase-3 time-travel + export surface --------------------------------------
  // OPTIONAL on the base contract so the not-yet-wired real (Tauri) adapter still
  // satisfies IpcClient during this contract-freeze step (adding them as REQUIRED
  // would break `real.ts`, a concrete object literal). The mock implements all six
  // (see FullIpcClient / createMockIpc); a later integrate step wires the Rust
  // commands and can then tighten them to required.
  /** `graph.rollup`: per-node subtree token/count/depth aggregates. */
  graphRollup?(): Promise<RollupTable>;
  /** `graph.timeline`: the node-creation event axis + undated count. */
  graphTimeline?(): Promise<Timeline>;
  /** `graph.at`: the spawn graph as-of `asOfMs` (undated nodes always present). */
  graphAt?(asOfMs: number): Promise<GraphSnapshot>;
  /** `graph.diff`: structural delta between two as-of snapshots (an omitted side = now). */
  graphDiff?(asOfA?: number, asOfB?: number): Promise<CorpusDiffDto>;
  /**
   * `export.plan`: dry-run tally of what an export would write (no write).
   *
   * `dest` is VESTIGIAL AT THE WIRE — the engine's `_export_plan` reads only `mode` and
   * ignores any destination. It is retained because existing callers pass one, not because
   * it does anything. `mode` is the live param; omitted means `full`.
   */
  exportPlan?(dest?: string, mode?: ExportMode): Promise<ExportPlan>;
  /**
   * `export.run`: write the export and return the gate verdict.
   *
   * `mode` omitted means `full`; `scrub` omitted means false (WARN only, bytes untouched).
   * `scrub: true` opts into replacing each reported credential shape — an opt-in because an
   * archive of record must not be altered behind the owner's back (`sidecar.py:1355`).
   */
  exportRun?(destPath: string, mode?: ExportMode, scrub?: boolean): Promise<ExportResult>;

  // -- annotations / dedup / maintenance ------------------------------------------
  //
  // ELEVEN methods. REQUIRED, unlike the OPTIONAL Phase-3 block above. That block is
  // optional for one stated reason — `real.ts` did not implement it yet at the time — and
  // that reason does not apply here: both adapters land all eleven in the same change, so
  // requiring them costs nothing and buys the thing optionality throws away. A UI panel
  // calls `ipc.dedupScan(...)` with no optional-chaining dance, and an adapter that FORGOT
  // one fails at `tsc` instead of at first paint. The mock is typed {@link FullIpcClient},
  // so the compiler now forces the mock to keep pace with this interface.
  //
  // The engine registers 13 methods in these four groups; the two `research.*` ones are
  // deliberately absent — see the NOT BOUND note above.
  //
  // NAMING: RPC `a.b` -> Tauri command `a_b` -> this camelCase method. `dedup.scan` ->
  // `dedup_scan` -> `dedupScan`; `maintenance.restore` -> `maintenance_restore` ->
  // `maintenanceRestore`. A deviation is invisible to tsc AND to vitest (the mock never
  // names a command) and surfaces only when a real button is pressed.

  /** `metadata.get`: one conversation's annotation. Un-annotated answers `is_empty: true`. */
  metadataGet(conversationId: string): Promise<Annotation>;
  /** `metadata.set`: PARTIAL update — omitted leaves unchanged, `""`/`[]` clears. */
  metadataSet(params: MetadataSetParams): Promise<Annotation>;
  /** `metadata.clear`: drop the whole annotation. An absent row is a silent no-op. */
  metadataClear(conversationId: string): Promise<Annotation>;
  /** `metadata.search`: search ANNOTATIONS (never bodies). Filters ANDed; neither -> `[]`. */
  metadataSearch(params?: MetadataSearchParams): Promise<MetadataSearchRow[]>;
  /** `metadata.tags`: the tag facet, case-collapsed and deterministically ordered. */
  metadataTags(): Promise<TagCount[]>;

  /**
   * `dedup.scan`: scan the Codex stores under `codexHome`, consolidate, persist the view.
   *
   * `codexHome` is REQUIRED and must never be defaulted or guessed by the UI. That is a
   * safety choice, not ceremony: an automated probe really did read the owner's live Codex
   * sessions through a similar fallback (`llm_anthology/sidecar.py:1748-1753`). A scan of
   * private data has to be something the operator named.
   */
  dedupScan(codexHome: string): Promise<DedupScanResult>;
  /** `dedup.sessions`: the persisted dedup view. `[]` before any scan. */
  dedupSessions(): Promise<DedupSession[]>;

  /**
   * `maintenance.plan`: build a preview under a single-use handle. PURE — no filesystem
   * mutation. This is the ONLY way to obtain a `plan_id`.
   */
  maintenancePlan(params: MaintenancePlanParams): Promise<MaintenancePreview>;
  /**
   * `maintenance.execute`: run a handle the SERVER issued.
   *
   * THE ONLY DESTRUCTIVE CALL ON THIS INTERFACE. `apply` defaults to false, so the default
   * invocation is a dry run; applying additionally requires `confirmation` to equal the
   * preview's `required_typed_confirmation` verbatim.
   */
  maintenanceExecute(params: MaintenanceExecuteParams): Promise<MaintenanceResult>;
  /** `maintenance.restore`: roll a checkpoint back. `apply` defaults to false here too. */
  maintenanceRestore(params: MaintenanceRestoreParams): Promise<MaintenanceResult>;
  /** `maintenance.runs`: the applied-run audit ledger, newest first (engine default 50). */
  maintenanceRuns(limit?: number): Promise<MaintenanceRun[]>;
}

/**
 * The FULL data surface: {@link IpcClient} with the six Phase-3 time-travel / export
 * methods made REQUIRED. The mock (`createMockIpc`) is typed as this — it is the
 * reference implementation the UI and backend build against — so callers reach the new
 * methods without an optional-chaining dance. `FullIpcClient` is assignable to
 * `IpcClient`, so it drops straight into the `ipc` singleton.
 */
export type FullIpcClient = IpcClient &
  Required<
    Pick<
      IpcClient,
      "graphRollup" | "graphTimeline" | "graphAt" | "graphDiff" | "exportPlan" | "exportRun"
    >
  >;
