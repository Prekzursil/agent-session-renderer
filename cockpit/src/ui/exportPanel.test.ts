import { describe, expect, it } from "vitest";

import { CREDENTIAL_SHAPE_COVERAGE_LIMIT } from "../ipc/mock";
// The engine source as a Vite `?raw` asset, the same way `ipc/mock.test.ts` reads it for
// the credential-shape parity check. NOT `node:fs`: this tsconfig is browser-only.
// @ts-ignore — vite resolves `?raw` to the file text; there is no ambient declaration.
import REDACT_PY from "../../../llm_anthology/redact.py?raw";
import type { CredentialFinding, CredentialScan, ExportMode, ExportPlan } from "../ipc/types";
import {
  asExportMode,
  derivePreview,
  exportIpcFrom,
  deriveVerdict,
  ExportPanel,
  formatBytes,
  modeLabel,
  renderView,
  SHAREABLE_TREATMENT,
  type ExportIpc,
  type ExportRunResult,
  type ExportView,
} from "./exportPanel";

// ---------------------------------------------------------------------------
// fixtures
// ---------------------------------------------------------------------------

/**
 * The G-5 scan every export result now carries. `coverage_limit` is imported rather than
 * retyped: it is the field that stops "no findings" reading as "safe to share", and a
 * fixture that invented its own wording would be the one place this suite could quietly
 * disagree with the wire it is standing in for.
 */
function scanFixture(over: Partial<CredentialScan> = {}): CredentialScan {
  return {
    findings: [],
    coverage_limit: CREDENTIAL_SHAPE_COVERAGE_LIMIT,
    scrubbed: false,
    ...over,
  };
}

/**
 * The masked excerpt a finding carries on the wire. NOT A SECRET and not a truncation of
 * one: `redact.py:280` masks before the value is ever put on the wire, so this is the shape
 * label plus a length, which is all the engine itself would ever emit. Kept as a named
 * constant so no case below can drift into pasting something that looks like a real key.
 */
const MASKED_EXCERPT = "sk-a… (34 chars)";

/** One MASKED credential finding, located on a thread field. */
function findingFixture(over: Partial<CredentialFinding> = {}): CredentialFinding {
  return {
    shape: "api-key",
    offset: 12,
    preview: MASKED_EXCERPT,
    scope: "thread",
    id: "t-7",
    field: "preview",
    ...over,
  };
}

function planFixture(over: Partial<ExportPlan> = {}): ExportPlan {
  return {
    node_count: 16,
    edge_count: 20,
    conversation_count: 15,
    est_bytes: 3_400_000,
    mode: "full",
    credential_scan: scanFixture(),
    ...over,
  };
}

/**
 * A run result with the privacy fields filled in. They are REQUIRED on the wire but
 * orthogonal to what most cases below assert — a verdict is derived from the gates, not
 * from `mode`/`credential_scan` — so defaulting them here keeps each case about its own
 * subject instead of restating six fields to test two.
 */
function runResult(over: Partial<ExportRunResult> = {}): ExportRunResult {
  return {
    ok: true,
    graph_gate: true,
    transcript_gate: true,
    mode: "full",
    credential_scan: scanFixture(),
    ...over,
  };
}

/** A blocked run-result carrying the full round-trip delta + a missing-token shortfall. */
function blockedFull(): ExportRunResult {
  return runResult({
    ok: false,
    graph_gate: false,
    transcript_gate: false,
    // Deliberately UNSORTED so the derivation's own sort is exercised, not the wire's.
    diff: {
      added_nodes: ["n2", "n1"],
      removed_nodes: ["r1"],
      added_edges: [
        { parent: "b", child: "c" },
        { parent: "a", child: "z" },
        { parent: "a", child: "c" },
      ],
      removed_edges: [{ parent: "x", child: "y" }],
      changed_nodes: {
        z1: { title: ["old", "new"], tokens: [10, 20] },
        a1: { provider: ["claude", "codex"] },
      },
    },
    missing_tokens: ["b", "a"],
  });
}

/** A minimal deferred so a still-pending IPC call can be held open mid-test. */
function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

function fakeIpc(over: Partial<ExportIpc> = {}): ExportIpc {
  return {
    exportPlan: async () => planFixture(),
    exportRun: async (): Promise<ExportRunResult> =>
      runResult({
        ok: true,
        graph_gate: true,
        transcript_gate: true,
        written_path: "/out/export.json",
      }),
    ...over,
  };
}

// ---------------------------------------------------------------------------
// G-5 / G-6: the privacy plane, reachable from the panel
// ---------------------------------------------------------------------------

describe("the export privacy plane", () => {
  const FINDING = {
    shape: "api-key",
    offset: 12,
    preview: "sk-a… (34 chars)",
    scope: "thread" as const,
    id: "t-7",
    field: "preview",
  };

  it("carries the mode and the scan onto the preview", () => {
    const preview = derivePreview(planFixture({ mode: "shareable" }));
    expect(preview.mode).toBe("shareable");
    expect(preview.scan.coverageLimit).toBe(CREDENTIAL_SHAPE_COVERAGE_LIMIT);
  });

  it("RENDERS the coverage limit even when there are ZERO findings", () => {
    // The load-bearing case. An empty findings list is not a safety verdict, and the sentence
    // is the only thing that says so. A clean scan is exactly when a reader is most likely to
    // conclude "nothing to worry about", so this is where the limit matters most.
    const lines = renderView({ kind: "planned", preview: derivePreview(planFixture()) });
    expect(lines.join("\n")).toContain(CREDENTIAL_SHAPE_COVERAGE_LIMIT);
    expect(lines.some((l) => /no credential shapes/i.test(l))).toBe(true);
  });

  it("lists each finding LOCATED and MASKED, never echoing the run", () => {
    const preview = derivePreview(
      planFixture({ credential_scan: scanFixture({ findings: [FINDING] }) }),
    );
    expect(preview.scan.findings).toEqual([
      "api-key in thread t-7 field preview: sk-a… (34 chars)",
    ]);
    // The whole point of the mask: a report is rendered, logged and pasted into bug threads,
    // so a finding that echoed the secret to prove it found one would be the worst possible bug.
    expect(preview.scan.findings.join()).not.toContain("sk-abcdefghijklmnop");
    const lines = renderView({ kind: "planned", preview });
    expect(lines.join("\n")).toContain("api-key in thread t-7");
    expect(lines.join("\n")).toContain(CREDENTIAL_SHAPE_COVERAGE_LIMIT);
  });

  it("describes what shareable ACTUALLY strips, without overpromising", () => {
    // The engine relativizes cwd/rollout_path and drops preview. It does NOT strip `title`,
    // `git_branch` or `agent_nickname` — and a Codex title is `_first_line(first_user, 80)`,
    // so for a coding corpus the title frequently IS a path. Labelling this "anonymised"
    // would be a lie the UI tells on the engine's behalf.
    const label = modeLabel("shareable");
    expect(label).toMatch(/preview/i);
    expect(label).toMatch(/~/);
    expect(label).not.toMatch(/anonymi[sz]ed|safe to share|removes all/i);
    expect(modeLabel("full")).toMatch(/every field|archive of record/i);

    // UPDATED FOR CF-23 (868a033). The first version of this label said title and git branch
    // are "NOT stripped". That was true when written and the engine has since closed it —
    // `shareable_thread` now runs both through `scrub_home_mentions` — so the warning became
    // inaccurate in the SAFE direction, which is still inaccurate. A label that overstates
    // the risk trains the reader to discount it.
    expect(label).toMatch(/home/i); // says WHAT is scrubbed out of the prose fields
    expect(label).not.toMatch(/title.{0,30}NOT stripped/i);
    // POSITIVE, not merely the negation above. The label must NAME the two prose fields it
    // now scrubs. Without these two lines a mutant that silently drops "out of the title and
    // git branch" keeps every other assertion in this case green — measured, it SURVIVED.
    // /home/i alone is satisfied by the unrelated "only HOME paths" clause further down.
    expect(label).toMatch(/title/i);
    expect(label).toMatch(/branch/i);
    // ...and it still names the two real residuals, because both survive: only the home ROOT
    // is substituted, and agent role/nickname are untouched by construction.
    expect(label).toMatch(/nickname/i);
    expect(label).toMatch(/D:|non-home|only home/i);
  });

  it("surfaces the scan on the verdict too, INCLUDING a blocked run", () => {
    // Forwarded on failure deliberately: a blocked export is exactly when the user is about
    // to retry, and dropping the warning there would make them retry blind.
    const blocked = deriveVerdict(
      runResult({
        ok: false,
        graph_gate: false,
        credential_scan: scanFixture({ findings: [FINDING] }),
      }),
    );
    expect(blocked.scan.findings).toHaveLength(1);
    const lines = renderView({ kind: "done", preview: null, verdict: blocked });
    expect(lines.join("\n")).toContain(CREDENTIAL_SHAPE_COVERAGE_LIMIT);
  });

  it("distinguishes a scrub that REPLACED something from one that matched nothing", () => {
    // The first draft of this case asserted /replaced/ on a scrub with ZERO findings, which
    // was wrong: nothing was replaced, and saying so would be the opposite lie. Both facts
    // matter to someone about to hand the file over, so both are asserted.
    const nothingToDo = deriveVerdict(
      runResult({ credential_scan: scanFixture({ scrubbed: true }) }),
    );
    expect(nothingToDo.scan.scrubbed).toBe(true);
    expect(nothingToDo.scan.headline).toMatch(/scrub was ON/i);
    expect(nothingToDo.scan.headline).not.toMatch(/REPLACED/);

    const replaced = deriveVerdict(
      runResult({ credential_scan: scanFixture({ scrubbed: true, findings: [FINDING] }) }),
    );
    expect(replaced.scan.headline).toMatch(/REPLACED in the written bytes/);
    expect(renderView({ kind: "done", preview: null, verdict: replaced }).join("\n")).toMatch(
      /REPLACED/,
    );
  });

  it("ADAPTS a client into ExportIpc while preserving mode and scrub", async () => {
    // This exists because a mutation proved it was needed. Reverting app.ts's wiring to
    // `exportRun: (destPath) => ipc.exportRun!(destPath)` — the exact CF-17 defect, one layer
    // up — left the whole suite GREEN, because app.ts has no tests and cannot get them here.
    // The adapter shaping is the only part of that wiring with behaviour, so it moves into a
    // function this suite can hold. What remains untested in app.ts is DOM plumbing.
    const seen: unknown[] = [];
    const client = {
      exportPlan: async (dest?: string, mode?: ExportMode) => {
        seen.push(["plan", dest, mode]);
        return planFixture();
      },
      exportRun: async (destPath: string, mode?: ExportMode, scrub?: boolean) => {
        seen.push(["run", destPath, mode, scrub]);
        return runResult();
      },
    };
    const adapted = exportIpcFrom(client);
    expect(adapted).not.toBeNull();
    await adapted!.exportPlan("/d", "shareable");
    await adapted!.exportRun("/d", "shareable", true);
    expect(seen).toEqual([
      ["plan", "/d", "shareable"],
      ["run", "/d", "shareable", true],
    ]);
  });

  it("returns null when the engine does not offer the export methods", () => {
    // app.ts paints "Export unavailable" on this; the decision is logic, so it is tested here
    // rather than left to an `if` nothing exercises.
    expect(exportIpcFrom({})).toBeNull();
    expect(exportIpcFrom({ exportPlan: async () => planFixture() })).toBeNull();
    expect(exportIpcFrom({ exportRun: async () => runResult() })).toBeNull();
  });

  it("narrows a raw select value to a mode, defaulting to the harmless one", () => {
    // Exists as a function purely so app.ts's one piece of wiring LOGIC has a test — the same
    // reason `searchPresent.searchParams` exists. `app.ts` itself cannot be unit-tested here
    // (constructing CockpitApp needs a canvas 2D context and a Worker, and vitest runs on
    // node), so the choice is between extracting this and leaving it unexercised.
    expect(asExportMode("shareable")).toBe("shareable");
    expect(asExportMode("full")).toBe("full");
    // ANYTHING ELSE IS `full`. A select that lost its options, a stale value, or a typo must
    // not silently downgrade the archive of record into a lossy projection — the safe default
    // is the one that changes nothing about the bytes.
    for (const junk of ["", "SHAREABLE", "share", "undefined", "null"]) {
      expect(asExportMode(junk)).toBe("full");
    }
  });

  it("FORWARDS the chosen mode to export.plan", async () => {
    let seen: [string | undefined, string | undefined] = ["UNSET", "UNSET"];
    const panel = new ExportPanel(
      fakeIpc({
        exportPlan: async (dest, mode) => {
          seen = [dest, mode];
          return planFixture({ mode: mode ?? "full" });
        },
      }),
      () => {},
    );
    await panel.plan("/out/x.json", "shareable");
    expect(seen).toEqual(["/out/x.json", "shareable"]);
  });

  it("FORWARDS mode and the scrub opt-in to export.run", async () => {
    let seen: unknown[] = [];
    const panel = new ExportPanel(
      fakeIpc({
        exportRun: async (destPath, mode, scrub) => {
          seen = [destPath, mode, scrub];
          return runResult({ written_path: destPath });
        },
      }),
      () => {},
    );
    await panel.run("/out/x.json", "shareable", true);
    expect(seen).toEqual(["/out/x.json", "shareable", true]);
  });

  it("defaults to WARN-ONLY: no scrub unless the caller opts in", async () => {
    // G-5's rule. The archive must not be altered behind the owner's back, so the absence of
    // a choice is "warn", never "quietly rewrite".
    let seenScrub: unknown = "UNSET";
    const panel = new ExportPanel(
      fakeIpc({
        exportRun: async (destPath, _mode, scrub) => {
          seenScrub = scrub;
          return runResult({ written_path: destPath });
        },
      }),
      () => {},
    );
    await panel.run("/out/x.json");
    expect(seenScrub).toBeUndefined();
  });
});

// ---------------------------------------------------------------------------
// formatBytes
// ---------------------------------------------------------------------------

describe("formatBytes", () => {
  it("keeps sub-KB values in raw bytes", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1023)).toBe("1023 B");
  });

  it("scales into KB/MB with one decimal", () => {
    expect(formatBytes(1024)).toBe("1.0 KB");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(812_345)).toBe("793.3 KB");
    expect(formatBytes(2_000_000)).toBe("1.9 MB");
  });

  it("caps at the largest unit for very large sizes", () => {
    // 1024**5 exceeds TB (1024**4); the loop stops at TB rather than inventing a unit.
    expect(formatBytes(1024 ** 5)).toBe("1024.0 TB");
  });
});

// ---------------------------------------------------------------------------
// derivePreview
// ---------------------------------------------------------------------------

describe("derivePreview", () => {
  it("maps an ExportPlan to a render-ready preview with a humanized size", () => {
    const preview = derivePreview(planFixture());
    expect(preview).toEqual({
      nodeCount: 16,
      edgeCount: 20,
      conversationCount: 15,
      estBytes: 3_400_000,
      mode: "full",
      scan: {
        findings: [],
        coverageLimit: CREDENTIAL_SHAPE_COVERAGE_LIMIT,
        scrubbed: false,
        headline: "No credential shapes found — read the coverage limit below before sharing.",
      },
      estBytesLabel: "3.2 MB",
      summary: "16 nodes · 20 edges · 15 conversations · ~3.2 MB",
    });
  });
});

// ---------------------------------------------------------------------------
// deriveVerdict
// ---------------------------------------------------------------------------

describe("deriveVerdict", () => {
  it("reports a written path on a successful export", () => {
    const verdict = deriveVerdict(
      runResult({
        ok: true,
        graph_gate: true,
        transcript_gate: true,
        written_path: "C:/out/export.json",
      }),
    );
    expect(verdict).toEqual({
      status: "ok",
      graphGate: true,
      transcriptGate: true,
      writtenPath: "C:/out/export.json",
      headline: "Export written to C:/out/export.json",
      scan: {
        findings: [],
        coverageLimit: CREDENTIAL_SHAPE_COVERAGE_LIMIT,
        scrubbed: false,
        headline: "No credential shapes found — read the coverage limit below before sharing.",
      },
    });
  });

  it("falls back to a generic headline when ok but no path is echoed", () => {
    const verdict = deriveVerdict(runResult({ ok: true, graph_gate: true, transcript_gate: true }));
    expect(verdict.status).toBe("ok");
    if (verdict.status !== "ok") throw new Error("unreachable");
    expect(verdict.writtenPath).toBe("");
    expect(verdict.headline).toBe("Export written.");
  });

  it("blocks on the structural gate with no diff detail (lean wire)", () => {
    const verdict = deriveVerdict(
      runResult({ ok: false, graph_gate: false, transcript_gate: true }),
    );
    expect(verdict).toEqual({
      status: "blocked",
      graphGate: false,
      transcriptGate: true,
      headline: "Blocked: structural fidelity gate failed",
      addedNodes: [],
      removedNodes: [],
      addedEdges: [],
      removedEdges: [],
      changedNodes: [],
      missingTokens: [],
      totalChanges: 0,
      scan: {
        findings: [],
        coverageLimit: CREDENTIAL_SHAPE_COVERAGE_LIMIT,
        scrubbed: false,
        headline: "No credential shapes found — read the coverage limit below before sharing.",
      },
    });
  });

  it("blocks on the transcript gate and surfaces the sorted missing tokens", () => {
    const verdict = deriveVerdict(
      runResult({
        ok: false,
        graph_gate: true,
        transcript_gate: false,
        missing_tokens: ["zeta", "alpha", "alpha"],
      }),
    );
    expect(verdict.status).toBe("blocked");
    if (verdict.status !== "blocked") throw new Error("unreachable");
    expect(verdict.headline).toBe("Blocked: transcript fidelity gate failed");
    // multiset difference: a duplicate missing token is preserved, sorted.
    expect(verdict.missingTokens).toEqual(["alpha", "alpha", "zeta"]);
    expect(verdict.totalChanges).toBe(3);
  });

  it("blocks on both gates and normalizes the full delta, sorted deterministically", () => {
    const verdict = deriveVerdict(blockedFull());
    expect(verdict.status).toBe("blocked");
    if (verdict.status !== "blocked") throw new Error("unreachable");
    expect(verdict.headline).toBe("Blocked: structural and transcript fidelity gates failed");
    expect(verdict.addedNodes).toEqual(["n1", "n2"]);
    expect(verdict.removedNodes).toEqual(["r1"]);
    expect(verdict.addedEdges).toEqual([
      { parent: "a", child: "c", label: "a → c" },
      { parent: "a", child: "z", label: "a → z" },
      { parent: "b", child: "c", label: "b → c" },
    ]);
    expect(verdict.removedEdges).toEqual([{ parent: "x", child: "y", label: "x → y" }]);
    expect(verdict.changedNodes).toEqual([
      { id: "a1", fields: [{ field: "provider", old: "claude", new: "codex" }] },
      {
        id: "z1",
        fields: [
          { field: "title", old: "old", new: "new" },
          { field: "tokens", old: 10, new: 20 },
        ],
      },
    ]);
    expect(verdict.missingTokens).toEqual(["a", "b"]);
    expect(verdict.totalChanges).toBe(11);
  });

  it("blocks with an honest headline when neither gate names the failure", () => {
    const verdict = deriveVerdict(
      runResult({ ok: false, graph_gate: true, transcript_gate: true }),
    );
    expect(verdict.status).toBe("blocked");
    if (verdict.status !== "blocked") throw new Error("unreachable");
    expect(verdict.headline).toBe("Blocked: export did not complete");
    expect(verdict.totalChanges).toBe(0);
  });
});

// ---------------------------------------------------------------------------
// renderView
// ---------------------------------------------------------------------------

describe("renderView", () => {
  it("renders the transient states", () => {
    expect(renderView({ kind: "idle" })).toEqual(["Export idle. Choose a destination to preview."]);
    expect(renderView({ kind: "planning" })).toEqual(["Planning export…"]);
    expect(renderView({ kind: "running", preview: null })).toEqual(["Exporting…"]);
  });

  it("renders the planned preview line, the mode, and the scan", () => {
    // The scan lines are NOT optional trailing decoration — the coverage limit is the
    // load-bearing half of G-5, so it is asserted as part of the exact output rather than
    // with a `toContain` that would still pass if it silently disappeared.
    const preview = derivePreview(planFixture());
    expect(renderView({ kind: "planned", preview })).toEqual([
      `Ready to export: ${preview.summary}`,
      `Mode: ${modeLabel("full")}`,
      "No credential shapes found — read the coverage limit below before sharing.",
      CREDENTIAL_SHAPE_COVERAGE_LIMIT,
    ]);
  });

  it("renders an ok verdict as a single headline", () => {
    const verdict = deriveVerdict(
      runResult({
        ok: true,
        graph_gate: true,
        transcript_gate: true,
        written_path: "/out/export.json",
      }),
    );
    expect(renderView({ kind: "done", preview: null, verdict })).toEqual([
      "Export written to /out/export.json",
      // Carried on SUCCESS too: a clean write is still an artifact about to be handed over.
      "No credential shapes found — read the coverage limit below before sharing.",
      CREDENTIAL_SHAPE_COVERAGE_LIMIT,
    ]);
  });

  it("renders a blocked verdict enumerating added/removed/changed + missing tokens", () => {
    const verdict = deriveVerdict(blockedFull());
    expect(renderView({ kind: "done", preview: null, verdict })).toEqual([
      "Blocked: structural and transcript fidelity gates failed",
      "gates: structural FAIL · transcript FAIL",
      "+2 nodes: n1, n2",
      "-1 nodes: r1",
      "+3 edges: a → c, a → z, b → c",
      "-1 edges: x → y",
      "~2 changed: a1, z1",
      "missing 2 tokens: a, b",
      // The warning travels with the REJECTION, which is the moment a retry is decided.
      "No credential shapes found — read the coverage limit below before sharing.",
      CREDENTIAL_SHAPE_COVERAGE_LIMIT,
    ]);
  });

  it("renders a clean-but-blocked verdict with a no-difference note and PASS gates", () => {
    const verdict = deriveVerdict(
      runResult({ ok: false, graph_gate: true, transcript_gate: true }),
    );
    expect(renderView({ kind: "done", preview: null, verdict })).toEqual([
      "Blocked: export did not complete",
      "gates: structural PASS · transcript PASS",
      "no structural or token differences reported",
      // The warning travels with the REJECTION, which is the moment a retry is decided.
      "No credential shapes found — read the coverage limit below before sharing.",
      CREDENTIAL_SHAPE_COVERAGE_LIMIT,
    ]);
  });

  it("renders the failure of either stage", () => {
    expect(renderView({ kind: "error", stage: "plan", message: "boom" })).toEqual([
      "Export plan failed: boom",
    ]);
    expect(renderView({ kind: "error", stage: "run", message: "nope" })).toEqual([
      "Export run failed: nope",
    ]);
  });
});

// ---------------------------------------------------------------------------
// ExportPanel controller
// ---------------------------------------------------------------------------

describe("ExportPanel", () => {
  it("plans: emits planning then planned, forwarding the destination", async () => {
    let seenDest: string | undefined = "UNSET";
    const views: ExportView[] = [];
    const panel = new ExportPanel(
      fakeIpc({
        exportPlan: async (dest) => {
          seenDest = dest;
          return planFixture();
        },
      }),
      (v) => views.push(v),
    );

    expect(panel.current).toEqual({ kind: "idle" });
    await panel.plan("/dest/path.json");

    expect(views.map((v) => v.kind)).toEqual(["planning", "planned"]);
    expect(seenDest).toBe("/dest/path.json");
    const planned = views[1];
    if (planned.kind !== "planned") throw new Error("unreachable");
    expect(planned.preview.nodeCount).toBe(16);
    expect(panel.current).toBe(planned);
  });

  it("plans with no destination (dry-run to the default)", async () => {
    let seenDest: string | undefined = "UNSET";
    const panel = new ExportPanel(
      fakeIpc({
        exportPlan: async (dest) => {
          seenDest = dest;
          return planFixture();
        },
      }),
      () => {},
    );
    await panel.plan();
    expect(seenDest).toBeUndefined();
  });

  it("plans: reports an Error message on failure", async () => {
    const views: ExportView[] = [];
    const panel = new ExportPanel(
      fakeIpc({
        exportPlan: async () => {
          throw new Error("plan blew up");
        },
      }),
      (v) => views.push(v),
    );
    await panel.plan();
    expect(views.map((v) => v.kind)).toEqual(["planning", "error"]);
    const err = views[1];
    if (err.kind !== "error") throw new Error("unreachable");
    expect(err.stage).toBe("plan");
    expect(err.message).toBe("plan blew up");
  });

  it("plans: stringifies a non-Error rejection", async () => {
    const views: ExportView[] = [];
    const panel = new ExportPanel(
      fakeIpc({ exportPlan: () => Promise.reject("stringy failure") }),
      (v) => views.push(v),
    );
    await panel.plan();
    const err = views[1];
    if (err.kind !== "error") throw new Error("unreachable");
    expect(err.message).toBe("stringy failure");
  });

  it("runs after a plan: carries the preview and derives the verdict", async () => {
    let seenPath = "UNSET";
    const views: ExportView[] = [];
    const panel = new ExportPanel(
      fakeIpc({
        exportRun: async (dest) => {
          seenPath = dest;
          return runResult({
            ok: true,
            graph_gate: true,
            transcript_gate: true,
            written_path: dest,
          });
        },
      }),
      (v) => views.push(v),
    );
    await panel.plan("/dest.json");
    views.length = 0;
    await panel.run("/out/export.json");

    expect(seenPath).toBe("/out/export.json");
    expect(views.map((v) => v.kind)).toEqual(["running", "done"]);
    const running = views[0];
    if (running.kind !== "running") throw new Error("unreachable");
    expect(running.preview?.nodeCount).toBe(16);
    const done = views[1];
    if (done.kind !== "done") throw new Error("unreachable");
    expect(done.verdict.status).toBe("ok");
    expect(done.preview?.nodeCount).toBe(16);
  });

  it("runs without a prior plan: SCANS first, so the preview is never null", async () => {
    // THIS CASE USED TO ASSERT THE OPPOSITE — `expect(running.preview).toBeNull()` — and
    // that assertion was pinning the defect. A null preview here meant the panel was about
    // to write bytes it had never measured, which is exactly the one-click unscanned write
    // the pre-write gate exists to stop. The panel now takes the write-free dry run itself,
    // so a run always carries the scan that licensed it.
    const views: ExportView[] = [];
    const panel = new ExportPanel(fakeIpc(), (v) => views.push(v));
    await panel.run("/out/export.json");
    expect(views.map((v) => v.kind)).toEqual(["planning", "running", "done"]);
    const running = views[1];
    if (running.kind !== "running") throw new Error("unreachable");
    expect(running.preview?.nodeCount).toBe(16);
    const done = views[2];
    if (done.kind !== "done") throw new Error("unreachable");
    expect(done.preview?.nodeCount).toBe(16);
  });

  it("runs: reports an Error message on failure", async () => {
    const views: ExportView[] = [];
    const panel = new ExportPanel(
      fakeIpc({
        exportRun: async () => {
          throw new Error("write denied");
        },
      }),
      (v) => views.push(v),
    );
    // Plan first, as the shell's Plan button does: this case is about the WRITE failing, and
    // without a scan on hand the panel would take one and shift every index by one.
    await panel.plan("/dest.json");
    views.length = 0;
    await panel.run("/out/export.json");
    const err = views[1];
    if (err.kind !== "error") throw new Error("unreachable");
    expect(err.stage).toBe("run");
    expect(err.message).toBe("write denied");
  });

  it("ignores a re-entrant plan while one is in flight", async () => {
    const gate = deferred<ExportPlan>();
    let calls = 0;
    const views: ExportView[] = [];
    const panel = new ExportPanel(
      fakeIpc({
        exportPlan: () => {
          calls += 1;
          return gate.promise;
        },
      }),
      (v) => views.push(v),
    );

    const first = panel.plan();
    const second = panel.plan(); // busy -> no-op
    await second;
    expect(calls).toBe(1);
    expect(views.map((v) => v.kind)).toEqual(["planning"]);

    gate.resolve(planFixture());
    await first;
    expect(calls).toBe(1);
    expect(views.map((v) => v.kind)).toEqual(["planning", "planned"]);
  });

  it("ignores a re-entrant run while one is in flight", async () => {
    const gate = deferred<ExportRunResult>();
    let calls = 0;
    const views: ExportView[] = [];
    const panel = new ExportPanel(
      fakeIpc({
        exportRun: () => {
          calls += 1;
          return gate.promise;
        },
      }),
      (v) => views.push(v),
    );

    // A scan on hand keeps this case about RE-ENTRANCY: `run()` then reaches `export.run`
    // synchronously, so the counters below are read at a deterministic point rather than
    // wherever the microtask queue happened to be. The in-flight-DRY-RUN variant is covered
    // separately, in the pre-write-credential-gate block.
    await panel.plan("/dest.json");
    views.length = 0;

    const first = panel.run("/out/export.json");
    const second = panel.run("/out/export.json"); // busy -> no-op
    await second;
    expect(calls).toBe(1);
    expect(views.map((v) => v.kind)).toEqual(["running"]);

    gate.resolve(
      runResult({
        ok: true,
        graph_gate: true,
        transcript_gate: true,
        written_path: "/out/export.json",
      }),
    );
    await first;
    expect(views.map((v) => v.kind)).toEqual(["running", "done"]);
  });

  it("resets to idle and clears the carried preview", async () => {
    const views: ExportView[] = [];
    const panel = new ExportPanel(fakeIpc(), (v) => views.push(v));
    await panel.plan("/dest.json");
    views.length = 0;

    panel.reset();
    expect(views).toEqual([{ kind: "idle" }]);
    expect(panel.current).toEqual({ kind: "idle" });

    views.length = 0;
    await panel.run("/out/export.json");
    // The carried preview really is gone — the run has to go and take a fresh scan rather
    // than reusing the one from before the reset.
    expect(views.map((v) => v.kind)).toEqual(["planning", "running", "done"]);
  });
});

// ---------------------------------------------------------------------------
// the pre-write credential gate
// ---------------------------------------------------------------------------

/**
 * Before this gate existed, `run()` had no dependency on a prior `plan()` and no dependency
 * on the scan at all: `export.py:375` documents the scrub as "OPT-IN, default False", and
 * `sidecar.py:1364` states outright that "a finding never blocks the write". With `app.ts`'s
 * defaults in force — mode FULL (`app.ts:793`), scrub checkbox UNCHECKED (`app.ts:802-808`) —
 * ONE click on Export wrote any matched credential verbatim, and the user first learned it
 * had been in there from a report rendered AFTER the bytes were already on disk.
 *
 * BOTH-STATES. Every case below asserts on `seen.writes`, the number of times `export.run`
 * was actually invoked. Against the pre-gate module the credential-bearing cases measured
 * `writes === 1` — that is the state these were watched failing in, and it is what makes a
 * green run here mean the gate FIRES rather than that the assertion is vacuous. The clean
 * cases measured `writes === 1` before and after: they are the other half of the control,
 * pinning that the gate did not simply break exporting.
 *
 * NO FIXTURE HERE CARRIES A SECRET. `preview` on a finding is the engine's MASKED excerpt
 * (`redact.py:280` never puts the matched run on the wire), so the strings below are
 * synthetic shape labels — there is no credential in this file to leak into a failure
 * message, a CI log or a pasted diff.
 */
describe("the pre-write credential gate", () => {
  /**
   * A panel whose dry run reports `findings`, instrumented with the two counters that
   * matter: how many times a WRITE happened, and how many dry-run scans it took.
   */
  function gated(findings: CredentialFinding[], over: Partial<ExportIpc> = {}) {
    const views: ExportView[] = [];
    const seen = { writes: 0, plans: 0 };
    const panel = new ExportPanel(
      fakeIpc({
        exportPlan: async (_dest, mode) => {
          seen.plans += 1;
          return planFixture({ mode: mode ?? "full", credential_scan: scanFixture({ findings }) });
        },
        exportRun: async (destPath) => {
          seen.writes += 1;
          return runResult({ written_path: destPath, credential_scan: scanFixture({ findings }) });
        },
        ...over,
      }),
      (v) => views.push(v),
    );
    return { panel, views, seen };
  }

  const ONE = [findingFixture()];
  const TWO = [findingFixture(), findingFixture({ id: "t-9", offset: 40 })];

  it("WITHHOLDS the write when the pre-write scan found a credential shape", async () => {
    const { panel, views, seen } = gated(ONE);
    await panel.plan("/out/x.json");
    views.length = 0;

    await panel.run("/out/x.json");

    // THE LOAD-BEARING ASSERTION. Not "a warning was rendered" — no bytes left the process.
    expect(seen.writes).toBe(0);
    expect(views.map((v) => v.kind)).toEqual(["withheld"]);
  });

  it("lets a CLEAN scan straight through to the write", async () => {
    const { panel, views, seen } = gated([]);
    await panel.plan("/out/x.json");
    views.length = 0;

    await panel.run("/out/x.json");

    expect(seen.writes).toBe(1);
    expect(views.map((v) => v.kind)).toEqual(["running", "done"]);
  });

  it("SCANS FIRST when Export is pressed without a Plan, and withholds on a finding", async () => {
    // The defect's actual shape: `app.ts:837` wires the Export button straight to `run()`,
    // so the one-click path never went through a scan at all. The panel now takes the dry
    // run itself rather than writing blind — `export.plan` touches no filesystem.
    const { panel, views, seen } = gated(ONE);

    await panel.run("/out/x.json");

    expect(seen).toEqual({ writes: 0, plans: 1 });
    expect(views.map((v) => v.kind)).toEqual(["planning", "withheld"]);
  });

  it("scans first and then writes when that unprompted scan comes back clean", async () => {
    const { panel, views, seen } = gated([]);

    await panel.run("/out/x.json");

    expect(seen).toEqual({ writes: 1, plans: 1 });
    expect(views.map((v) => v.kind)).toEqual(["planning", "running", "done"]);
  });

  it("does NOT let a scan taken in another MODE license the write", async () => {
    // `export.py:298` computes the scan over `export_graph(corpus, mode=mode)`, and
    // MODE_SHAREABLE drops `preview` — the very field the finding fixture sits on. So a
    // clean `shareable` scan says nothing about a `full` write, and reusing it would be a
    // gate that can be walked past by touching the mode dropdown.
    let planned: (ExportMode | undefined)[] = [];
    const { panel, views, seen } = gated([], {
      exportPlan: async (_dest, mode) => {
        planned.push(mode);
        return planFixture({
          mode: mode ?? "full",
          credential_scan: scanFixture({ findings: mode === "shareable" ? [] : ONE }),
        });
      },
    });

    await panel.plan("/out/x.json", "shareable");
    views.length = 0;
    await panel.run("/out/x.json", "full");

    expect(planned).toEqual(["shareable", "full"]);
    expect(seen.writes).toBe(0);
    expect(views.map((v) => v.kind)).toEqual(["planning", "withheld"]);
  });

  it("writes without withholding when the caller opted into the scrub", async () => {
    // Scrub ON means the engine REPLACES the matched runs in the written bytes
    // (`export.py:441` carries `scrubbed: True`), so there is nothing to withhold.
    const { panel, views, seen } = gated(ONE);
    await panel.plan("/out/x.json");
    views.length = 0;

    await panel.run("/out/x.json", undefined, true);

    expect(seen.writes).toBe(1);
    expect(views.map((v) => v.kind)).toEqual(["running", "done"]);
  });

  it("writes on an IDENTICAL second press — the warning is a hold, not a dead end", async () => {
    // `app.ts` has no confirm control and this unit may not add one, so the acknowledgement
    // has to ride the button the user already has. First press discloses, second press
    // commits. Without this the owner could never export their own archive of record.
    const { panel, views, seen } = gated(ONE);
    await panel.plan("/out/x.json");
    views.length = 0;

    await panel.run("/out/x.json");
    await panel.run("/out/x.json");

    expect(seen.writes).toBe(1);
    expect(views.map((v) => v.kind)).toEqual(["withheld", "running", "done"]);
  });

  it("re-withholds when the acknowledged write is not the write being asked for", async () => {
    // The acknowledgement is bound to the exact parameters that were shown. Agreeing to
    // write a credential to a scratch file is not agreeing to write it to a shared drive.
    const { panel, views, seen } = gated(ONE);
    await panel.plan("/out/x.json", "full");
    views.length = 0;

    await panel.run("/tmp/scratch.json", "full", false);
    await panel.run("//share/team/export.json", "full", false);

    expect(seen.writes).toBe(0);
    expect(views.map((v) => v.kind)).toEqual(["withheld", "withheld"]);
  });

  it("re-arms after a completed write, so the NEXT export is gated again too", async () => {
    const { panel, views, seen } = gated(ONE);
    await panel.plan("/out/x.json");
    await panel.run("/out/x.json"); // withheld
    await panel.run("/out/x.json"); // acknowledged -> written
    views.length = 0;

    await panel.run("/out/x.json");

    expect(seen.writes).toBe(1);
    expect(views.map((v) => v.kind)).toEqual(["withheld"]);
  });

  it("re-arms on a fresh Plan — a new scan is new information", async () => {
    const { panel, views, seen } = gated(ONE);
    await panel.run("/out/x.json"); // scans, withholds, arms
    await panel.plan("/out/x.json"); // the user looks again -> the hold is back
    views.length = 0;

    await panel.run("/out/x.json");

    expect(seen.writes).toBe(0);
    expect(views.map((v) => v.kind)).toEqual(["withheld"]);
  });

  it("re-arms on reset", async () => {
    const { panel, views, seen } = gated(ONE);
    await panel.plan("/out/x.json");
    await panel.run("/out/x.json"); // withheld, armed
    panel.reset();
    views.length = 0;

    await panel.run("/out/x.json");

    expect(seen.writes).toBe(0);
    expect(views.map((v) => v.kind)).toEqual(["planning", "withheld"]);
  });

  it("reports the dry run failing instead of falling back to writing blind", async () => {
    // FAIL CLOSED. If the scan cannot be taken, the answer is not "write it anyway".
    const { panel, views, seen } = gated(ONE, {
      exportPlan: async () => {
        throw new Error("engine gone");
      },
    });

    await panel.run("/out/x.json");

    expect(seen.writes).toBe(0);
    expect(views.map((v) => v.kind)).toEqual(["planning", "error"]);
    expect(renderView(views[1])).toEqual(["Export plan failed: engine gone"]);
  });

  it("counts the shapes, singular and plural, and never echoes one", async () => {
    const one = gated(ONE);
    await one.panel.run("/out/x.json");
    const oneLines = renderView(one.views[1]).join("\n");
    expect(oneLines).toContain("1 credential shape would be written");

    const two = gated(TWO);
    await two.panel.run("/out/x.json");
    const twoLines = renderView(two.views[1]).join("\n");
    expect(twoLines).toContain("2 credential shapes would be written");

    // The masked excerpt reaches the screen; the run it stands for does not exist here.
    expect(oneLines).toContain(MASKED_EXCERPT);
    expect(oneLines).not.toContain("sk-abcdefghijklmnopqrstuvwxyz012345");
  });

  it("renders the hold with the destination, the remedies, the findings and the LIMIT last", async () => {
    const { panel, views } = gated(ONE);
    await panel.plan("/out/x.json");
    views.length = 0;
    await panel.run("//share/team/export.json");

    expect(renderView(views[0])).toEqual([
      "Withheld before writing: 1 credential shape would be written VERBATIM to //share/team/export.json.",
      "Enable the scrub option to replace the matched runs, or press Export again to write them as they are.",
      "1 credential shape found — warning only, bytes untouched.",
      `api-key in thread t-7 field preview: ${MASKED_EXCERPT}`,
      // LAST, exactly as in every other view: an empty findings list is not a safety
      // verdict, so the sentence that says so must not be buried mid-block.
      CREDENTIAL_SHAPE_COVERAGE_LIMIT,
    ]);
  });

  it("ignores a re-entrant run while the dry-run scan is still in flight", async () => {
    const gate = deferred<ExportPlan>();
    const { panel, views, seen } = gated(ONE, { exportPlan: () => gate.promise });

    const first = panel.run("/out/x.json");
    const second = panel.run("/out/x.json"); // busy -> no-op, NOT a second write path
    await second;
    expect(views.map((v) => v.kind)).toEqual(["planning"]);

    gate.resolve(planFixture({ credential_scan: scanFixture({ findings: ONE }) }));
    await first;
    expect(seen.writes).toBe(0);
    expect(views.map((v) => v.kind)).toEqual(["planning", "withheld"]);
  });
});

/**
 * THE STRUCTURAL FIX. This sentence rotted THREE times by the identical mechanism before
 * this test existed: the pre-CF-23 wording, the CF-23 wording, and then `2b2492c` dropping
 * `agent_nickname` while the label still told users it was kept. Each time the engine
 * changed a field's treatment, the label kept describing the previous engine, every suite
 * stayed green, and the only detector was somebody re-reading both files side by side.
 *
 * A fourth hand-correction would buy a fourth rotation. So the label is no longer written
 * as prose: it is DERIVED from {@link SHAREABLE_TREATMENT}, and this test derives the same
 * table INDEPENDENTLY from the engine's own source and demands they match exactly. Change a
 * field's treatment in `redact.shareable_thread` and this goes red until the table follows;
 * the label text then updates itself.
 *
 * Same `?raw` technique as the `CREDENTIAL_SHAPE_COVERAGE_LIMIT` parity check in
 * `ipc/mock.test.ts`, and for the same reason: the truth lives in Python, nothing in
 * TypeScript changes when it moves, and a stale-but-plausible string produces no type error.
 */
describe("shareable treatment parity with redact.shareable_thread", () => {
  /**
   * Classify every field of the engine's `shareable_thread` constructor by what it DOES to
   * that field. FAILS CLOSED: an expression this cannot recognise becomes "unknown", which
   * no table entry can match, so a new treatment the label has never heard of turns this red
   * rather than being silently filed under something plausible.
   */
  function engineTreatments(source: string): Record<string, string> {
    const block = /def shareable_thread\([\s\S]*?return ThreadMeta\(([\s\S]*?)\n {4}\)/.exec(
      source,
    );
    if (block === null) throw new Error("shareable_thread's ThreadMeta(...) block not found");
    const out: Record<string, string> = {};
    for (const line of block[1].split("\n")) {
      const m = /^\s*([a-z_]+)=(.+),\s*$/.exec(line);
      if (m === null) continue; // comment or blank
      const [, field, expr] = m;
      out[field] =
        expr === `meta.${field}`
          ? "kept"
          : expr.startsWith("scrub_home_mentions(")
            ? "scrubbed"
            : expr.startsWith("relativize_home(")
              ? "relativized"
              : expr === `""`
                ? "dropped"
                : "unknown";
    }
    return out;
  }

  it("CONTROL: the parser reads the real file and recognises every expression", () => {
    // Rule 3 of single-signal verification — verify the detector before trusting a match.
    // A regex that silently matched nothing would make the parity assertion below pass by
    // comparing two empty objects.
    const parsed = engineTreatments(REDACT_PY);
    expect(Object.keys(parsed).length).toBeGreaterThanOrEqual(10);
    expect(Object.values(parsed)).not.toContain("unknown");
    // Anchors picked from three different treatment classes, so a parser that collapsed
    // everything into one bucket cannot pass.
    expect(parsed.title).toBe("scrubbed");
    expect(parsed.cwd).toBe("relativized");
    expect(parsed.id).toBe("kept");
  });

  it("CONTROL: the parser can tell the treatments apart", () => {
    // The both-states half. Feed it a synthetic block where one field moved from dropped to
    // kept and confirm the reading CHANGES — a parser hardcoded to the real file would not.
    const synthetic = [
      "def shareable_thread(meta, home=None):",
      '    """doc"""',
      "    return ThreadMeta(",
      "        agent_nickname=meta.agent_nickname,",
      '        preview="",',
      "        title=scrub_home_mentions(meta.title, home=home),",
      "    )",
    ].join("\n");
    expect(engineTreatments(synthetic)).toEqual({
      agent_nickname: "kept",
      preview: "dropped",
      title: "scrubbed",
    });
  });

  it("the declared table matches the ENGINE, field for field, with no gaps either way", () => {
    // Exact equality in BOTH directions on purpose. A subset check would let the engine grow
    // a field the label never mentions, which is precisely how `agent_nickname` went stale.
    expect(SHAREABLE_TREATMENT).toEqual(engineTreatments(REDACT_PY));
  });

  it("says agent_nickname is DROPPED, which is the regression that motivated all this", () => {
    // Named explicitly rather than left to the table comparison, so the failure message
    // points at the field a reader is looking for. `2b2492c` dropped it engine-side while
    // the label still read "agent role/nickname are not [scrubbed]".
    expect(SHAREABLE_TREATMENT.agent_nickname).toBe("dropped");
    expect(SHAREABLE_TREATMENT.agent_role).toBe("kept");
    const label = modeLabel("shareable");
    expect(label).toContain("agent_nickname");
    expect(label).not.toMatch(/agent[ _]role\/?,? ?(and )?nickname are not/i);
  });

  it("the LABEL names every dropped and scrubbed field, because it is generated from the table", () => {
    // The coupling made observable: no field may be protected silently, and none may be
    // claimed as protected that is not.
    const label = modeLabel("shareable");
    for (const [field, treatment] of Object.entries(SHAREABLE_TREATMENT)) {
      if (treatment === "kept") continue;
      expect(label, `${field} is ${treatment} but the label never names it`).toContain(field);
    }
  });

  it("keeps the two residuals the table cannot express", () => {
    // Neither is derivable from a field list: home-ROOT-only substitution is a property of
    // `scrub_home_mentions` itself, and "kept means verbatim" is what makes the kept list a
    // warning rather than trivia. Both stay hand-written, so both stay asserted.
    const label = modeLabel("shareable");
    expect(label).toMatch(/D:|non-home|only home/i);
    expect(label).not.toMatch(/anonymi[sz]ed|safe to share|removes all/i);
  });
});
