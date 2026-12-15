// @vitest-environment happy-dom
/**
 * Full DOM coverage suite for `ReaderOverlay` (`cockpit/src/ui/reader.ts`):
 * - Loading, race-token cancellation, error handling, stub & zero-turn explanations;
 * - CSM 4-Mode switching (`Readable` | `Dialogue` | `Audit` | `Raw`);
 * - Collapsible paired tool bursts, unified `+/-` diff blocks, thinking disclosures;
 * - Clickable file-path filter pills, live text filtering, empty-filter notice, and `Ctrl+F`;
 * - Progressive `READER_TURN_CHUNK` windowing (`revealMore` + focus transfer when button finishes);
 * - `Escape` close & focus restoration.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Conversation, ConversationTurn, IpcClient } from "../ipc";
import { ReaderOverlay } from "./reader";

function makeRichConversation(extraTurns: ConversationTurn[] = []): Conversation {
  const baseTurns: ConversationTurn[] = [
    {
      role: "human",
      timestamp: "2026-12-08T10:00:00Z",
      blocks: [{ type: "text", text: "Please update src/main.ts" }],
    },
    {
      role: "assistant",
      timestamp: "",
      blocks: [
        { type: "thinking", text: "Planning edit" },
        {
          type: "tool_use",
          text: "Edit",
          data: {
            name: "Edit",
            input: {
              file_path: "src/main.ts",
              old_string: "const ctx = 0;\nconst a = 1;",
              new_string: "const ctx = 0;\nconst a = 2;\nconst b = 3;",
            },
          },
        },
        { type: "tool_result", text: "Applied edit", data: { rc: 0 } },
        { type: "text", text: "Updated src/main.ts cleanly." },
      ],
    },
    {
      role: "assistant",
      blocks: [
        { type: "tool_use", text: "Bash", data: { name: "Bash", command: "npm test" } },
        { type: "tool_result", text: "Error: 1 failing", data: { is_error: true } },
      ],
    },
    ...extraTurns,
  ];
  return {
    id: "conv-rich",
    title: "Rich Reader Session",
    provider: "claude-code",
    available: true,
    turns: baseTurns,
  };
}

function fakeIpc(handler: (id: string) => Promise<Conversation>): IpcClient {
  return {
    conversationGet: handler,
  } as unknown as IpcClient;
}

describe("ReaderOverlay DOM & CSM 4-Mode Interactive Suite", () => {
  let openerBtn: HTMLButtonElement;
  let container: HTMLElement;

  beforeEach(() => {
    document.body.replaceChildren();
    openerBtn = document.createElement("button");
    openerBtn.textContent = "Open Session";
    container = document.createElement("div");
    document.body.append(openerBtn, container);
    openerBtn.focus();
  });

  it("renders rich readable view, diffs, tool bursts, CSM 4-modes, file pills, filter, Ctrl+F, and Escape", async () => {
    const reader = new ReaderOverlay(
      fakeIpc(async () => makeRichConversation()),
      container,
    );
    expect(reader.isOpen).toBe(false);
    expect(reader.mode).toBe("readable");

    // Switching mode before any conversation is open updates state safely without painting
    reader.setMode("readable"); // no-op same-mode branch
    reader.setMode("audit");
    expect(reader.mode).toBe("audit");
    reader.setMode("readable");

    await reader.open("conv-rich");
    expect(reader.isOpen).toBe(true);
    expect(container.querySelector(".reader-hud")?.textContent).toContain("HEALTHY");

    // Readable mode: thinking is collapsed <details>, diff view has + / - / ctx lines, error burst auto-opens
    expect(container.querySelectorAll("details.reader-thinking-details")).toHaveLength(1);
    expect(container.querySelectorAll(".reader-diff")).toHaveLength(1);
    expect(container.querySelectorAll(".reader-diff-add").length).toBeGreaterThan(0);
    expect(container.querySelectorAll(".reader-diff-del").length).toBeGreaterThan(0);
    expect(container.querySelectorAll(".reader-diff-ctx").length).toBeGreaterThan(0);
    const bursts = container.querySelectorAll<HTMLDetailsElement>("details.reader-tool-burst");
    expect(bursts).toHaveLength(2);
    expect(bursts[0].open).toBe(false);
    expect(bursts[1].open).toBe(true); // error burst opens automatically

    // Switch through Dialogue -> Audit -> Raw modes via toolbar buttons
    const dlgBtn = container.querySelector<HTMLButtonElement>('[data-mode="dialogue"]');
    const auditBtn = container.querySelector<HTMLButtonElement>('[data-mode="audit"]');
    const rawBtn = container.querySelector<HTMLButtonElement>('[data-mode="raw"]');
    dlgBtn?.click();
    expect(reader.mode).toBe("dialogue");
    expect(container.querySelectorAll(".reader-dialogue-chip").length).toBeGreaterThan(0);

    auditBtn?.click();
    expect(reader.mode).toBe("audit");
    const auditBursts = container.querySelectorAll<HTMLDetailsElement>("details.reader-tool-burst");
    expect(auditBursts[0].open).toBe(true);

    rawBtn?.click();
    expect(reader.mode).toBe("raw");
    expect(container.querySelector(".reader-badge")?.textContent).toContain("raw:");

    // File pill click filters to turns mentioning `src/main.ts`, second click clears filter
    const pill = container.querySelector<HTMLButtonElement>(".reader-file-pill");
    expect(pill?.textContent).toBe("src/main.ts");
    pill?.click();
    expect(pill?.getAttribute("aria-pressed")).toBe("true");
    expect(container.querySelectorAll(".reader-turn")).toHaveLength(2);
    pill?.click();
    expect(pill?.getAttribute("aria-pressed")).toBe("false");
    expect(container.querySelectorAll(".reader-turn")).toHaveLength(3);

    // Ctrl+F focuses filter input; typing an unmatched query shows empty-filter notice
    const filterInput = container.querySelector<HTMLInputElement>(".reader-filter-input")!;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "f", ctrlKey: true }));
    expect(document.activeElement).toBe(filterInput);

    // Non-Escape / non-Ctrl+F keydown is ignored
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown" }));

    filterInput.value = "zzz-never-matches";
    filterInput.dispatchEvent(new Event("input"));
    expect(container.querySelector(".reader-filter-empty")?.textContent).toContain(
      "No turns match",
    );

    // Escape closes overlay and restores focus to openerBtn; keydown while closed is a no-op
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    expect(reader.isOpen).toBe(false);
    expect(document.activeElement).toBe(openerBtn);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));

    reader.destroy();
  });

  it("handles stub conversations, zero-turn bookkeeping sessions, IPC errors, and stale open races", async () => {
    // 1. Stub conversation (available: false, provider omitted)
    const stubReader = new ReaderOverlay(
      fakeIpc(async () => ({
        id: "stub-1",
        turns: [],
        available: false,
        reason: "rollout unavailable",
      })),
      container,
    );
    await stubReader.open("stub-1");
    expect(container.querySelector(".reader-stub")?.textContent).toContain("moved");
    container.querySelector<HTMLButtonElement>(".reader-close")?.click();
    expect(stubReader.isOpen).toBe(false);
    stubReader.destroy();

    // 2. Bookkeeping zero-turn conversation
    const container2 = document.createElement("div");
    document.body.append(container2);
    const emptyReader = new ReaderOverlay(
      fakeIpc(async () => ({
        id: "empty-1",
        title: "Bookkeeping",
        provider: "codex",
        available: true,
        turns: [],
      })),
      container2,
    );
    await emptyReader.open("empty-1");
    expect(container2.querySelector(".reader-stub")?.textContent).toContain("bookkeeping");
    emptyReader.destroy();

    // 3. IPC error + stale race cancellation (both resolve-after-close and reject-after-close)
    const container3 = document.createElement("div");
    document.body.append(container3);
    let rejectSlow!: (err: Error) => void;
    let resolveSlow!: (c: Conversation) => void;
    const callMock = vi
      .fn<(id: string) => Promise<Conversation>>()
      .mockImplementationOnce(async () => {
        throw new Error("sidecar offline");
      })
      .mockImplementationOnce(
        () =>
          new Promise<Conversation>((_res, rej) => {
            rejectSlow = rej;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<Conversation>((res) => {
            resolveSlow = res;
          }),
      );

    const raceReader = new ReaderOverlay(fakeIpc(callMock), container3);
    await raceReader.open("err-1");
    expect(container3.querySelector(".reader-subtitle")?.textContent).toContain("sidecar offline");

    const pRej = raceReader.open("stale-err");
    raceReader.close();
    rejectSlow(new Error("late failure"));
    await pRej;
    expect(raceReader.isOpen).toBe(false);

    const pRes = raceReader.open("stale-ok");
    raceReader.close();
    resolveSlow(makeRichConversation());
    await pRes;
    expect(raceReader.isOpen).toBe(false);
    raceReader.destroy();
  });

  it("paginates >200 turns via revealMore across multiple chunks and hands focus to reader-body when focused", async () => {
    const manyTurns: ConversationTurn[] = Array.from({ length: 410 }, (_, i) => ({
      role: i % 2 === 0 ? "human" : "assistant",
      blocks: [{ type: "text", text: `Turn ${i}` }],
    }));
    const reader = new ReaderOverlay(
      fakeIpc(async () => ({
        id: "long-1",
        title: "Long Session",
        provider: "codex",
        available: true,
        turns: manyTurns,
        parse_errors: 2,
      })),
      container,
    );
    await reader.open("long-1");
    expect(container.querySelectorAll(".reader-turn")).toHaveLength(200);
    const moreBtn = container.querySelector<HTMLButtonElement>(".reader-more-btn")!;
    expect(moreBtn).not.toBeNull();
    // Chunk 2 (200 -> 400): button stays alive with updated label ("Show 10 more turns")
    moreBtn.click();
    expect(container.querySelectorAll(".reader-turn")).toHaveLength(400);
    expect(moreBtn.textContent).toContain("10");
    // Chunk 3 (400 -> 410) while focused: removes footer and moves focus to reader-body
    moreBtn.focus();
    moreBtn.click();
    expect(container.querySelectorAll(".reader-turn")).toHaveLength(410);
    expect(container.querySelector(".reader-more")).toBeNull();
    expect(document.activeElement).toBe(container.querySelector(".reader-body"));
    reader.destroy();
  });
});
