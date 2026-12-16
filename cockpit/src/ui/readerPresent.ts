/**
 * What the transcript reader shows — the content decisions, split out from the DOM.
 *
 * Same reason as `emptyStateLabel` and `searchPresent`: vitest runs `environment: "node"`
 * here, so a rule inside a method that also calls `document.createElement` cannot be tested.
 *
 * The rule this module exists to enforce: NO BLOCK RENDERS AS NOTHING.
 */

import type { ConversationBlock, ConversationStub, ConversationTurn } from "../ipc/types";

/**
 * Every block type the engine can emit, from `llm_anthology/ir.py` and the adapters.
 */
export const BLOCK_KINDS = [
  "text",
  "thinking",
  "tool_use",
  "tool_result",
  "code",
  "attachment",
  "file",
  "media",
  "event",
  "unknown",
] as const;

/**
 * Four-mode transcript switch absorbed from `codex-session-manager` (`SessionTranscriptFormatter`):
 * - `readable`: collapsible paired tool bursts, unified file diffs, collapsed thinking;
 * - `dialogue`: human/assistant prose foregrounded, tool/thinking chatter condensed to a 1-line chip;
 * - `audit`: all thinking, tool calls/results, diffs, and metadata expanded for forensic review;
 * - `raw`: uncoalesced verbatim block payloads.
 */
export const READER_MODES = ["readable", "dialogue", "audit", "raw"] as const;
export type ReaderMode = (typeof READER_MODES)[number];

export const READER_MODE_LABELS: Record<ReaderMode, string> = {
  readable: "Readable",
  dialogue: "Dialogue",
  audit: "Audit",
  raw: "Raw",
};

/** Human labels for the block types that are not plain prose. "" means render bare. */
const BLOCK_LABELS: Record<string, string> = {
  text: "",
  thinking: "thinking",
  tool_use: "tool call",
  tool_result: "tool result",
  code: "code",
  attachment: "attachment",
  file: "file",
  media: "media",
  event: "event",
  unknown: "unrecognised",
};

/** One block, ready to render. */
export interface BlockDisplay {
  /** The block's own type, so the DOM can class it and CSS can style it. */
  kind: string;
  /** Badge text; "" for plain prose. */
  label: string;
  /** The text to show. Never empty. */
  body: string;
}

/** One line in a unified file-edit diff view. */
export interface DiffLine {
  kind: "add" | "del" | "ctx";
  text: string;
}

/** Extracted structured file-edit diff from an `Edit`/`Write`/`MultiEdit`/`apply_patch` block. */
export interface EditDiffView {
  path: string;
  toolName: string;
  lines: DiffLine[];
}

/** Grouped unit inside a turn for `readable` / `audit` presentation. */
export type TurnRenderUnit =
  | {
      unitKind: "single";
      block: ConversationBlock;
      display: BlockDisplay;
      diff: EditDiffView | null;
      isError: boolean;
    }
  | {
      unitKind: "tool_burst";
      summary: string;
      errorCount: number;
      items: Array<{
        block: ConversationBlock;
        display: BlockDisplay;
        diff: EditDiffView | null;
        isError: boolean;
      }>;
    }
  | {
      unitKind: "dialogue_chip";
      summary: string;
    };

/** Deterministic client-side forensics & token/cost HUD summary for the open transcript. */
export interface ReaderForensicsHud {
  health: "healthy" | "warning" | "critical";
  turnCount: number;
  toolCalls: number;
  toolErrors: number;
  doomLoops: number;
  estTokens: number;
  estCostUsd: number;
  badgeText: string;
}

/** Decide how one block appears. */
export function blockDisplay(block: ConversationBlock): BlockDisplay {
  const label = BLOCK_LABELS[block.type] ?? block.type;
  const text = (block.text ?? "").trim();
  if (text !== "") return { kind: block.type, label, body: text };
  const payload = block.data === undefined ? "" : JSON.stringify(block.data);
  return {
    kind: block.type,
    label,
    body: payload && payload !== "{}" ? payload : "(empty)",
  };
}

/** Reduce a block type to a safe CSS class suffix (`[a-z0-9-]`). */
export function blockClass(kind: string): string {
  return kind.replace(/[^a-z0-9]+/gi, "-").toLowerCase() || "unknown";
}

/** Who is speaking. An unexpected role is shown as itself rather than guessed at. */
export function roleLabel(role: string): string {
  if (role === "human") return "You";
  if (role === "assistant") return "Assistant";
  return role === "" ? "unknown" : role;
}

/** A turn's time, formatted for reading rather than sorting: `YYYY-MM-DD HH:MM` in UTC. */
export function turnWhen(timestamp: string): string {
  if (!timestamp) return "";
  const ms = Date.parse(timestamp);
  if (Number.isNaN(ms)) return "";
  return new Date(ms).toISOString().replace("T", " ").slice(0, 16);
}

/** The reader's heading. Never empty — an untitled conversation still needs identifying. */
export function readerTitle(conv: { id: string; title?: string }): string {
  const title = (conv.title ?? "").trim();
  return title === "" ? `untitled · ${conv.id}` : title;
}

/** The line under the heading, disclosing `parse_errors` honestly. */
export function readerSubtitle(info: {
  provider: string;
  turns: number;
  parseErrors: number;
}): string {
  const turns = `${info.turns} turn${info.turns === 1 ? "" : "s"}`;
  if (info.parseErrors <= 0) return `${info.provider} · ${turns}`;
  const lines = `${info.parseErrors} line${info.parseErrors === 1 ? "" : "s"}`;
  return `${info.provider} · ${turns} · ${lines} could not be parsed`;
}

/** Why a conversation cannot be shown, in words a user can act on. */
export function stubExplanation(stub: ConversationStub): string {
  const reason = (stub.reason ?? "").trim();
  const noReader = /^no reader for provider '?"?([^'"]*)'?"?$/.exec(reason);
  if (noReader !== null) {
    return (
      `This conversation came from a ${noReader[1]} export, and an export holds many ` +
      "conversations in one file — so its transcript cannot be re-read from the index " +
      "alone. Its metadata and search text are still indexed."
    );
  }
  if (reason === "rollout unavailable") {
    return (
      "The session file this conversation was indexed from is no longer where the " +
      "index recorded it. It may have been moved, deleted, or written to a drive that " +
      "is not mounted."
    );
  }
  const rejected = /^rollout rejected: (.+)$/s.exec(reason);
  if (rejected !== null) {
    return (
      "This conversation was indexed from a location the engine refused to read, so " +
      "its transcript was not loaded. This protects you: opening a network path can leak " +
      `your Windows credentials to whoever controls it. Reason given: ${rejected[1]}`
    );
  }
  if (reason === "") return "This conversation has no readable transcript.";
  return `This conversation has no readable transcript: ${reason}`;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value === "object" && value !== null && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return null;
}

function unwrapToolInput(block: ConversationBlock): {
  toolName: string;
  input: Record<string, unknown>;
} {
  const outer = asRecord(block.data) ?? {};
  const rawName = outer.name ?? outer.tool ?? block.text ?? "tool";
  const toolName = typeof rawName === "string" && rawName.trim() !== "" ? rawName.trim() : "tool";
  const nested = asRecord(outer.input);
  if (nested !== null) return { toolName, input: nested };
  if (typeof outer.input === "string") {
    try {
      const parsed: unknown = JSON.parse(outer.input);
      const rec = asRecord(parsed);
      if (rec !== null) return { toolName, input: rec };
    } catch {
      // keep outer fallback
    }
  }
  return { toolName, input: outer };
}

function pickFilePath(input: Record<string, unknown>): string {
  for (const key of ["file_path", "path", "Path", "TargetFile", "target_file", "filename"]) {
    const candidate = input[key];
    if (typeof candidate === "string" && candidate.trim() !== "") {
      return candidate.trim();
    }
  }
  return "";
}

/** Build a compact line-by-line unified diff between `oldText` and `newText`. */
export function computeUnifiedDiffLines(oldText: string, newText: string): DiffLine[] {
  const oldLines = oldText === "" ? [] : oldText.split(/\r?\n/);
  const newLines = newText === "" ? [] : newText.split(/\r?\n/);
  const out: DiffLine[] = [];
  let prefix = 0;
  while (
    prefix < oldLines.length &&
    prefix < newLines.length &&
    oldLines[prefix] === newLines[prefix]
  ) {
    out.push({ kind: "ctx", text: oldLines[prefix] });
    prefix++;
  }
  let oldEnd = oldLines.length - 1;
  let newEnd = newLines.length - 1;
  const suffix: DiffLine[] = [];
  while (oldEnd >= prefix && newEnd >= prefix && oldLines[oldEnd] === newLines[newEnd]) {
    suffix.push({ kind: "ctx", text: oldLines[oldEnd] });
    oldEnd--;
    newEnd--;
  }
  for (let i = prefix; i <= oldEnd; i++) out.push({ kind: "del", text: oldLines[i] });
  for (let j = prefix; j <= newEnd; j++) out.push({ kind: "add", text: newLines[j] });
  suffix.reverse();
  out.push(...suffix);
  return out;
}

function parsePatchLines(patchText: string): { path: string; lines: DiffLine[] } | null {
  const rawLines = patchText.split(/\r?\n/);
  const lines: DiffLine[] = [];
  let path = "";
  for (const raw of rawLines) {
    if (raw.startsWith("*** Update File: ") || raw.startsWith("*** Add File: ")) {
      path = raw.replace(/^\*\*\* (?:Update|Add) File:\s*/, "").trim();
    } else if (raw.startsWith("+++ b/")) {
      path = raw.slice(6).trim();
    } else if (raw.startsWith("+") && !raw.startsWith("+++")) {
      lines.push({ kind: "add", text: raw.slice(1) });
    } else if (raw.startsWith("-") && !raw.startsWith("---")) {
      lines.push({ kind: "del", text: raw.slice(1) });
    } else if (raw.startsWith(" ")) {
      lines.push({ kind: "ctx", text: raw.slice(1) });
    }
  }
  return lines.length > 0 ? { path: path || "(patch)", lines } : null;
}

/** Extract a structured file-edit diff from a `tool_use` block when present. */
export function extractEditDiff(block: ConversationBlock): EditDiffView | null {
  if (block.type !== "tool_use") return null;
  const { toolName, input } = unwrapToolInput(block);
  const path = pickFilePath(input);

  const oldStr = input.old_string ?? input.Target ?? input.oldText;
  const newStr = input.new_string ?? input.Replacement ?? input.newText;
  if (typeof oldStr === "string" && typeof newStr === "string") {
    return {
      path: path || "(file)",
      toolName,
      lines: computeUnifiedDiffLines(oldStr, newStr),
    };
  }

  if (Array.isArray(input.edits) && input.edits.length > 0) {
    const merged: DiffLine[] = [];
    for (const item of input.edits) {
      const rec = asRecord(item);
      if (rec !== null) {
        const o = typeof rec.old_string === "string" ? rec.old_string : String(rec.Target ?? "");
        const n =
          typeof rec.new_string === "string" ? rec.new_string : String(rec.Replacement ?? "");
        merged.push(...computeUnifiedDiffLines(o, n));
      }
    }
    if (merged.length > 0) return { path: path || "(file)", toolName, lines: merged };
  }

  const patchCandidate = input.patch ?? input.diff ?? block.text;
  if (typeof patchCandidate === "string" && patchCandidate.includes("*** ")) {
    const parsed = parsePatchLines(patchCandidate);
    if (parsed !== null) return { path: path || parsed.path, toolName, lines: parsed.lines };
  }

  const writeBody = input.content ?? input.Content;
  if (path !== "" && typeof writeBody === "string" && writeBody !== "") {
    return {
      path,
      toolName,
      lines: computeUnifiedDiffLines("", writeBody),
    };
  }
  return null;
}

/** Detect whether a `tool_result` block represents a tool failure. */
export function isBlockError(block: ConversationBlock): boolean {
  if (block.type !== "tool_result") return false;
  const rec = asRecord(block.data);
  if (rec !== null) {
    if (rec.is_error === true) return true;
    const rc = rec.rc ?? rec.exit_code;
    if (typeof rc === "number" && rc !== 0) return true;
  }
  const trimmed = (block.text ?? "").trimStart();
  return (
    trimmed.startsWith("Error:") ||
    trimmed.startsWith("ERROR:") ||
    trimmed.startsWith("Traceback (most recent call last):")
  );
}

/** Extract distinct touched file paths across `turns` in order of first appearance. */
export function extractTouchedFiles(turns: readonly ConversationTurn[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const turn of turns) {
    for (const block of turn.blocks) {
      if (block.type !== "tool_use") continue;
      const { input } = unwrapToolInput(block);
      const direct = pickFilePath(input);
      if (direct !== "" && !seen.has(direct)) {
        seen.add(direct);
        out.push(direct);
      }
      const diff = extractEditDiff(block);
      if (diff !== null && !diff.path.startsWith("(") && !seen.has(diff.path)) {
        seen.add(diff.path);
        out.push(diff.path);
      }
    }
  }
  return out;
}

/** Project one turn's blocks into `TurnRenderUnit` items for the active `ReaderMode`. */
export function buildTurnRenderUnits(turn: ConversationTurn, mode: ReaderMode): TurnRenderUnit[] {
  if (mode === "raw") {
    return turn.blocks.map((block) => ({
      unitKind: "single",
      block,
      display: {
        kind: block.type,
        label: `raw:${block.type}`,
        body: JSON.stringify(block, null, 2),
      },
      diff: null,
      isError: isBlockError(block),
    }));
  }

  if (mode === "dialogue") {
    const units: TurnRenderUnit[] = [];
    let toolCount = 0;
    let thinkCount = 0;
    for (const block of turn.blocks) {
      if (block.type === "tool_use") {
        toolCount++;
      } else if (block.type === "tool_result") {
        // paired with tool_use count
      } else if (block.type === "thinking") {
        thinkCount++;
      } else {
        units.push({
          unitKind: "single",
          block,
          display: blockDisplay(block),
          diff: null,
          isError: false,
        });
      }
    }
    if (toolCount > 0 || thinkCount > 0 || units.length === 0) {
      const parts: string[] = [];
      if (thinkCount > 0) {
        parts.push(`${thinkCount} thinking step${thinkCount === 1 ? "" : "s"}`);
      }
      if (toolCount > 0) {
        parts.push(`${toolCount} tool call${toolCount === 1 ? "" : "s"}`);
      }
      units.push({
        unitKind: "dialogue_chip",
        summary: parts.length > 0 ? parts.join(" · ") : "tool result",
      });
    }
    return units;
  }

  // `readable` & `audit`: group consecutive tool_use / tool_result blocks into tool bursts
  const units: TurnRenderUnit[] = [];
  let burst: Array<{
    block: ConversationBlock;
    display: BlockDisplay;
    diff: EditDiffView | null;
    isError: boolean;
  }> = [];

  const flushBurst = (): void => {
    if (burst.length === 0) return;
    const counts = new Map<string, number>();
    let errorCount = 0;
    for (const item of burst) {
      if (item.block.type === "tool_use") {
        const { toolName } = unwrapToolInput(item.block);
        counts.set(toolName, (counts.get(toolName) ?? 0) + 1);
      }
      if (item.isError) errorCount++;
    }
    const parts: string[] = [];
    for (const [name, cnt] of counts.entries()) {
      parts.push(`${name} ×${cnt}`);
    }
    if (parts.length === 0) parts.push(`tool results ×${burst.length}`);
    if (errorCount > 0) parts.push(`${errorCount} error${errorCount === 1 ? "" : "s"}`);
    units.push({
      unitKind: "tool_burst",
      summary: parts.join(" · "),
      errorCount,
      items: burst,
    });
    burst = [];
  };

  for (const block of turn.blocks) {
    if (block.type === "tool_use" || block.type === "tool_result") {
      burst.push({
        block,
        display: blockDisplay(block),
        diff: extractEditDiff(block),
        isError: isBlockError(block),
      });
    } else {
      flushBurst();
      units.push({
        unitKind: "single",
        block,
        display: blockDisplay(block),
        diff: null,
        isError: false,
      });
    }
  }
  flushBurst();
  return units;
}

/** Filter turns matching a case-insensitive query across prose, tool names, and file paths. */
export function filterTurns(turns: readonly ConversationTurn[], query: string): ConversationTurn[] {
  const needle = query.trim().toLowerCase();
  if (needle === "") return [...turns];
  return turns.filter((turn) =>
    turn.blocks.some((block) => {
      if ((block.text ?? "").toLowerCase().includes(needle)) return true;
      if (block.data !== undefined && JSON.stringify(block.data).toLowerCase().includes(needle)) {
        return true;
      }
      return false;
    }),
  );
}

/** Compute deterministic offline forensics & token/cost HUD metrics over `turns`. */
export function summarizeReaderForensics(turns: readonly ConversationTurn[]): ReaderForensicsHud {
  let toolCalls = 0;
  let toolErrors = 0;
  let totalChars = 0;
  const failBySig = new Map<string, number>();
  let lastSig = "";

  for (const turn of turns) {
    for (const block of turn.blocks) {
      totalChars += (block.text ?? "").length;
      if (block.data !== undefined) totalChars += JSON.stringify(block.data).length;
      if (block.type === "tool_use") {
        toolCalls++;
        const { toolName, input } = unwrapToolInput(block);
        lastSig = `${toolName}:${pickFilePath(input)}`;
      } else if (block.type === "tool_result" && isBlockError(block)) {
        toolErrors++;
        const key = lastSig || "tool";
        failBySig.set(key, (failBySig.get(key) ?? 0) + 1);
      }
    }
  }

  let doomLoops = 0;
  for (const count of failBySig.values()) {
    if (count >= 3) doomLoops++;
  }
  const estTokens = totalChars === 0 ? 0 : Math.max(1, Math.round(totalChars / 4));
  const estCostUsd = Number(((estTokens / 1_000_000) * 3.0).toFixed(4));
  const health: "healthy" | "warning" | "critical" =
    doomLoops > 0 ? "critical" : toolErrors >= 2 ? "warning" : "healthy";
  const badgeText =
    `${health.toUpperCase()} · ${toolCalls} tools · ${toolErrors} errors` +
    (doomLoops > 0 ? ` · ${doomLoops} doom-loop` : "") +
    ` · ~${estTokens.toLocaleString("en-US")} tok ($${estCostUsd.toFixed(4)})`;

  return {
    health,
    turnCount: turns.length,
    toolCalls,
    toolErrors,
    doomLoops,
    estTokens,
    estCostUsd,
    badgeText,
  };
}
