/**
 * The reader's content decisions, unified file-edit diff extractor, CSM 4-mode projection,
 * step filter, and deterministic forensics HUD.
 */
import { describe, expect, it } from "vitest";

import type { ConversationBlock, ConversationStub, ConversationTurn } from "../ipc/types";
import {
  BLOCK_KINDS,
  blockClass,
  blockDisplay,
  buildTurnRenderUnits,
  computeUnifiedDiffLines,
  extractEditDiff,
  extractTouchedFiles,
  filterTurns,
  isBlockError,
  READER_MODE_LABELS,
  READER_MODES,
  readerSubtitle,
  readerTitle,
  roleLabel,
  stubExplanation,
  summarizeReaderForensics,
  turnWhen,
} from "./readerPresent";

const block = (over: Partial<ConversationBlock> = {}): ConversationBlock => ({
  type: "text",
  text: "hello",
  data: {},
  citations: [],
  ...over,
});

describe("blockDisplay", () => {
  it("shows a text block as its body, with no decoration", () => {
    expect(blockDisplay(block())).toEqual({ kind: "text", label: "", body: "hello" });
  });

  it("labels every non-body type so the reader shows WHAT it is", () => {
    expect(blockDisplay(block({ type: "thinking", text: "hmm" }))).toEqual({
      kind: "thinking",
      label: "thinking",
      body: "hmm",
    });
    expect(blockDisplay(block({ type: "tool_use", text: "Bash" }))).toEqual({
      kind: "tool_use",
      label: "tool call",
      body: "Bash",
    });
    expect(blockDisplay(block({ type: "tool_result", text: "ok" }))).toEqual({
      kind: "tool_result",
      label: "tool result",
      body: "ok",
    });
  });

  it("RENDERS SOMETHING for every block type the engine can emit", () => {
    for (const type of BLOCK_KINDS) {
      const out = blockDisplay(block({ type, text: "payload" }));
      expect(out.body, `${type} rendered no body`).not.toBe("");
      expect(out.kind, `${type} lost its kind`).toBe(type);
    }
  });

  it("renders an UNKNOWN type rather than dropping it", () => {
    const out = blockDisplay(block({ type: "brand-new-thing", text: "payload" }));
    expect(out.body).toBe("payload");
    expect(out.label).toBe("brand-new-thing");
  });

  it("falls back to the payload when a labelled block carries no text", () => {
    const out = blockDisplay(block({ type: "tool_use", text: "", data: { name: "Read" } }));
    expect(out.body).toContain("Read");
  });

  it("says a block is empty rather than rendering a blank bubble", () => {
    const out = blockDisplay(block({ type: "text", text: "", data: {}, citations: [] }));
    expect(out.body).toBe("(empty)");
  });
});

describe("roleLabel, turnWhen, readerTitle, readerSubtitle, stubExplanation, blockClass", () => {
  it("names the two roles and preserves unknown roles", () => {
    expect(roleLabel("human")).toBe("You");
    expect(roleLabel("assistant")).toBe("Assistant");
    expect(roleLabel("system")).toBe("system");
    expect(roleLabel("")).toBe("unknown");
  });

  it("formats timestamps and handles empty/invalid ones", () => {
    expect(turnWhen("2026-08-07T10:04:05.000Z")).toBe("2026-08-07 10:04");
    expect(turnWhen("")).toBe("");
    expect(turnWhen("not a date")).toBe("");
  });

  it("titles conversations and falls back when untitled", () => {
    expect(readerTitle({ id: "c1", title: "Fixing the layout" })).toBe("Fixing the layout");
    expect(readerTitle({ id: "c1", title: "" })).toBe("untitled · c1");
    expect(readerTitle({ id: "c1", title: "   " })).toBe("untitled · c1");
    expect(readerTitle({ id: "c1" })).toBe("untitled · c1");
  });

  it("formats subtitles with and without parse errors", () => {
    expect(readerSubtitle({ provider: "codex", turns: 12, parseErrors: 0 })).toBe(
      "codex · 12 turns",
    );
    expect(readerSubtitle({ provider: "codex", turns: 12, parseErrors: 3 })).toBe(
      "codex · 12 turns · 3 lines could not be parsed",
    );
    expect(readerSubtitle({ provider: "grok", turns: 1, parseErrors: 1 })).toBe(
      "grok · 1 turn · 1 line could not be parsed",
    );
  });

  it("explains all stub failure modes honestly", () => {
    const stub = (reason: string): ConversationStub =>
      ({ id: "c1", available: false, reason }) as ConversationStub;
    expect(stubExplanation(stub("rollout unavailable")).toLowerCase()).toContain("moved");
    expect(stubExplanation(stub("rollout unreadable: permission denied"))).toContain(
      "rollout unreadable: permission denied",
    );
    expect(stubExplanation(stub("no reader for provider 'chatgpt'"))).toContain("chatgpt");
    const rej = stubExplanation(
      stub("rollout rejected: rollout_path must be a local path, not a UNC/network path"),
    );
    expect(rej.toLowerCase()).toContain("refused");
    expect(stubExplanation(stub(""))).toBe("This conversation has no readable transcript.");
    const bare = { id: "c1", turns: [], available: false } as unknown as ConversationStub;
    expect(stubExplanation(bare)).toBe("This conversation has no readable transcript.");
    expect(blockDisplay({ type: "text" } as ConversationBlock).body).toBe("(empty)");
  });

  it("sanitizes arbitrary block kinds into safe CSS class suffixes", () => {
    expect(blockClass("text")).toBe("text");
    expect(blockClass("tool_use")).toBe("tool-use");
    expect(blockClass("")).toBe("unknown");
    for (const hostile of ['x" onload="y', "a b\tc", "<script>", "../../etc", "ünïcøde"]) {
      expect(blockClass(hostile)).toMatch(/^[a-z0-9-]+$/);
    }
    for (const kind of BLOCK_KINDS) {
      expect(blockClass(kind)).toMatch(/^[a-z0-9-]+$/);
    }
  });
});

describe("extractEditDiff, computeUnifiedDiffLines, isBlockError, and extractTouchedFiles", () => {
  it("computes unified diff lines with prefix, changed middle, and suffix context", () => {
    const lines = computeUnifiedDiffLines("a\nb\nc", "a\nB\nc");
    expect(lines).toEqual([
      { kind: "ctx", text: "a" },
      { kind: "del", text: "b" },
      { kind: "add", text: "B" },
      { kind: "ctx", text: "c" },
    ]);
    expect(computeUnifiedDiffLines("", "only-new")).toEqual([{ kind: "add", text: "only-new" }]);
    expect(computeUnifiedDiffLines("only-old", "")).toEqual([{ kind: "del", text: "only-old" }]);
  });

  it("extracts diffs from Edit, JSON-string input, MultiEdit, apply_patch, and Write blocks", () => {
    expect(extractEditDiff(block({ type: "text" }))).toBeNull();
    expect(
      extractEditDiff(block({ type: "tool_use", text: "Bash", data: { cmd: "ls" } })),
    ).toBeNull();

    const editDiff = extractEditDiff(
      block({
        type: "tool_use",
        text: "",
        data: {
          name: "Edit",
          input: JSON.stringify({
            file_path: "src/a.ts",
            old_string: "x = 1",
            new_string: "x = 2",
          }),
        },
      }),
    );
    expect(editDiff?.path).toBe("src/a.ts");
    expect(editDiff?.lines.some((l) => l.kind === "add")).toBe(true);

    // Invalid JSON input string falls back cleanly; unnamed tool defaults to "tool"
    const fallbackEdit = extractEditDiff({
      type: "tool_use",
      data: { input: "{bad-json", Target: "old", Replacement: "new" },
    } as ConversationBlock);
    expect(fallbackEdit?.toolName).toBe("tool");
    expect(fallbackEdit?.path).toBe("(file)");

    // outer.tool name fallback, non-string name fallback, & parsed non-record JSON string fallback
    const toolFieldEdit = extractEditDiff(
      block({
        type: "tool_use",
        text: "",
        data: { tool: "EditTool", input: "42", Target: "old", Replacement: "new" },
      }),
    );
    expect(toolFieldEdit?.toolName).toBe("EditTool");
    expect(
      extractEditDiff(
        block({ type: "tool_use", text: "", data: { name: 123, Target: "a", Replacement: "b" } }),
      )?.toolName,
    ).toBe("tool");

    // MultiEdit array (including non-object entry ignored, Target/Replacement fallback, and empty edit object)
    const multi = extractEditDiff(
      block({
        type: "tool_use",
        text: "MultiEdit",
        data: {
          input: {
            edits: [
              null,
              { old_string: "a", new_string: "b" },
              { Target: "c", Replacement: "d" },
              {},
            ],
          },
        },
      }),
    );
    expect(multi?.lines.length).toBeGreaterThanOrEqual(4);

    // Empty edits array falls through
    expect(
      extractEditDiff(
        block({ type: "tool_use", text: "MultiEdit", data: { input: { edits: [null] } } }),
      ),
    ).toBeNull();

    // apply_patch unified patch format (both *** Update File and +++ b/ headers)
    const patch1 = extractEditDiff(
      block({
        type: "tool_use",
        text: "apply_patch",
        data: {
          patch: "*** Begin Patch\n*** Update File: src/p.py\n@@\n ctx\n-old\n+new\n*** End Patch",
        },
      }),
    );
    expect(patch1?.path).toBe("src/p.py");

    const patch2 = extractEditDiff(
      block({
        type: "tool_use",
        text: "*** header\n--- a/x.py\n+++ b/src/q.py\n+added",
        data: [1, 2, 3],
      }),
    );
    expect(patch2?.path).toBe("src/q.py");

    const patchNoHeader = extractEditDiff(
      block({
        type: "tool_use",
        text: "*** header\n+line",
        data: undefined,
      }),
    );
    expect(patchNoHeader?.path).toBe("(patch)");

    // Header without diff lines returns null
    expect(
      extractEditDiff(block({ type: "tool_use", text: "*** header only", data: {} })),
    ).toBeNull();

    // Write file content diff
    const writeDiff = extractEditDiff(
      block({
        type: "tool_use",
        text: "Write",
        data: { Path: "src/new.ts", Content: "export const v = 1;" },
      }),
    );
    expect(writeDiff?.path).toBe("src/new.ts");
  });

  it("detects tool_result errors via is_error, exit code, or Error/Traceback prefixes", () => {
    expect(isBlockError(block({ type: "text", text: "Error: not a tool" }))).toBe(false);
    expect(isBlockError(block({ type: "tool_result", text: "ok", data: { is_error: true } }))).toBe(
      true,
    );
    expect(isBlockError(block({ type: "tool_result", text: "ok", data: { rc: 2 } }))).toBe(true);
    expect(isBlockError(block({ type: "tool_result", text: "Error: failed", data: null }))).toBe(
      true,
    );
    expect(isBlockError(block({ type: "tool_result", text: "ERROR: failed" }))).toBe(true);
    expect(
      isBlockError(
        block({ type: "tool_result", text: "Traceback (most recent call last):\n  File x" }),
      ),
    ).toBe(true);
    expect(isBlockError({ type: "tool_result" } as ConversationBlock)).toBe(false);
  });

  it("collects deduplicated touched file paths from direct inputs and patch headers", () => {
    const turns: ConversationTurn[] = [
      {
        role: "assistant",
        blocks: [
          block({ type: "text", text: "prose" }),
          block({ type: "tool_use", text: "Read", data: { file_path: "src/a.ts" } }),
          block({ type: "tool_use", text: "Read", data: { file_path: "src/a.ts" } }),
          block({
            type: "tool_use",
            text: "apply_patch",
            data: { patch: "*** Update File: src/b.ts\n+ok" },
          }),
        ],
      },
    ];
    expect(extractTouchedFiles(turns)).toEqual(["src/a.ts", "src/b.ts"]);
  });
});

describe("CSM 4-Mode projection, filterTurns, and summarizeReaderForensics", () => {
  const sampleTurn: ConversationTurn = {
    role: "assistant",
    blocks: [
      block({ type: "thinking", text: "Step 1" }),
      block({ type: "tool_use", text: "Bash", data: { name: "Bash", file_path: "a.py" } }),
      block({ type: "tool_result", text: "Error: boom", data: { rc: 1 } }),
      block({ type: "text", text: "Final answer" }),
    ],
  };

  it("projects all 4 CSM modes (readable, dialogue, audit, raw) cleanly", () => {
    expect(READER_MODES.map((m) => READER_MODE_LABELS[m])).toEqual([
      "Readable",
      "Dialogue",
      "Audit",
      "Raw",
    ]);

    const rawUnits = buildTurnRenderUnits(sampleTurn, "raw");
    expect(rawUnits).toHaveLength(4);
    expect(rawUnits[0].unitKind === "single" && rawUnits[0].display.label).toBe("raw:thinking");

    const dlgUnits = buildTurnRenderUnits(sampleTurn, "dialogue");
    expect(dlgUnits).toHaveLength(2);
    expect(dlgUnits[1]).toEqual({
      unitKind: "dialogue_chip",
      summary: "1 thinking step · 1 tool call",
    });

    const dlgPlural = buildTurnRenderUnits(
      {
        role: "assistant",
        blocks: [
          block({ type: "thinking", text: "t1" }),
          block({ type: "thinking", text: "t2" }),
          block({ type: "tool_use", text: "A" }),
          block({ type: "tool_use", text: "B" }),
        ],
      },
      "dialogue",
    );
    expect(dlgPlural[0]).toEqual({
      unitKind: "dialogue_chip",
      summary: "2 thinking steps · 2 tool calls",
    });

    // Orphan tool_result-only turn in dialogue & readable modes never renders empty
    const orphanTurn: ConversationTurn = {
      role: "assistant",
      blocks: [block({ type: "tool_result", text: "done" })],
    };
    expect(buildTurnRenderUnits(orphanTurn, "dialogue")[0]).toEqual({
      unitKind: "dialogue_chip",
      summary: "tool result",
    });
    const orphanReadable = buildTurnRenderUnits(orphanTurn, "readable");
    expect(orphanReadable[0].unitKind === "tool_burst" && orphanReadable[0].summary).toBe(
      "tool results ×1",
    );

    const readableUnits = buildTurnRenderUnits(sampleTurn, "readable");
    expect(readableUnits).toHaveLength(3);
    expect(readableUnits[1].unitKind === "tool_burst" && readableUnits[1].summary).toBe(
      "Bash ×1 · 1 error",
    );

    const auditMultiErr = buildTurnRenderUnits(
      {
        role: "assistant",
        blocks: [
          block({ type: "tool_use", text: "Bash", data: { name: "Bash" } }),
          block({ type: "tool_result", text: "Error: 1" }),
          block({ type: "tool_result", text: "Error: 2" }),
        ],
      },
      "audit",
    );
    expect(auditMultiErr[0].unitKind === "tool_burst" && auditMultiErr[0].summary).toBe(
      "Bash ×1 · 2 errors",
    );
  });

  it("filters turns by prose or data payload and computes healthy/warning/critical HUDs", () => {
    const turns: ConversationTurn[] = [
      sampleTurn,
      { role: "human", blocks: [{ type: "text" } as ConversationBlock] },
    ];
    expect(filterTurns(turns, "   ")).toHaveLength(2);
    expect(filterTurns(turns, "final answer")).toHaveLength(1);
    expect(filterTurns(turns, "a.py")).toHaveLength(1);
    expect(filterTurns(turns, "no-such-needle")).toHaveLength(0);

    expect(summarizeReaderForensics([]).health).toBe("healthy");
    expect(summarizeReaderForensics([]).estTokens).toBe(0);
    expect(
      summarizeReaderForensics([{ role: "human", blocks: [{ type: "text" } as ConversationBlock] }])
        .health,
    ).toBe("healthy");

    const warnTurns: ConversationTurn[] = [
      {
        role: "assistant",
        blocks: [
          block({ type: "tool_result", text: "Error: orphan1" }),
          block({ type: "tool_use", text: "Edit", data: { file_path: "x.ts" } }),
          block({ type: "tool_result", text: "Error: fail2" }),
        ],
      },
    ];
    expect(summarizeReaderForensics(warnTurns).health).toBe("warning");

    const critTurns: ConversationTurn[] = [
      {
        role: "assistant",
        blocks: [
          block({ type: "tool_use", text: "Edit", data: { file_path: "x.ts" } }),
          block({ type: "tool_result", text: "Error: 1" }),
          block({ type: "tool_use", text: "Edit", data: { file_path: "x.ts" } }),
          block({ type: "tool_result", text: "Error: 2" }),
          block({ type: "tool_use", text: "Edit", data: { file_path: "x.ts" } }),
          block({ type: "tool_result", text: "Error: 3" }),
        ],
      },
    ];
    const critHud = summarizeReaderForensics(critTurns);
    expect(critHud.health).toBe("critical");
    expect(critHud.doomLoops).toBe(1);
    expect(critHud.badgeText).toContain("doom-loop");
  });
});
