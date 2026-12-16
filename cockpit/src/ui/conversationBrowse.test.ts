// @vitest-environment happy-dom
import { describe, expect, it, vi } from "vitest";

import type { ConversationSummary } from "../ipc/types";
import {
  conversationsStatus,
  loadAllConversations,
  mountConversationsList,
  renderConversationsBrowse,
} from "./conversationBrowse";

function row(id: string, overrides: Partial<ConversationSummary> = {}): ConversationSummary {
  return {
    id,
    title: `Title ${id}`,
    provider: "chatgpt",
    created_at: "2026-03-01T00:00:00Z",
    updated_at: "2026-03-02T00:00:00Z",
    turn_count: 2,
    ...overrides,
  };
}

describe("loadAllConversations", () => {
  it("returns complete=true on a single short page", async () => {
    const conversationList = vi.fn(async () => [row("c-1"), row("c-2")]);
    const res = await loadAllConversations({ conversationList }, 10, 5);
    expect(res).toEqual({ items: [row("c-1"), row("c-2")], complete: true });
    expect(conversationList).toHaveBeenCalledTimes(1);
    expect(conversationList).toHaveBeenCalledWith({ limit: 10, offset: 0 });
  });

  it("pages across full pages until a short tail arrives", async () => {
    const pages = [[row("c-1"), row("c-2")], [row("c-3")]];
    const conversationList = vi.fn(async ({ offset = 0 }: { offset?: number } = {}) =>
      offset === 0 ? pages[0] : pages[1],
    );
    const res = await loadAllConversations({ conversationList }, 2, 5);
    expect(res.complete).toBe(true);
    expect(res.items.map((r) => r.id)).toEqual(["c-1", "c-2", "c-3"]);
    expect(conversationList).toHaveBeenCalledTimes(2);
  });

  it("stops at maxPages and flags complete=false when the corpus exceeds the cap", async () => {
    const conversationList = vi.fn(async ({ offset = 0 }: { offset?: number } = {}) => [
      row(`c-${offset}`),
      row(`c-${offset + 1}`),
    ]);
    const res = await loadAllConversations({ conversationList }, 2, 2);
    expect(res.complete).toBe(false);
    expect(res.items).toHaveLength(4);
    expect(conversationList).toHaveBeenCalledTimes(2);
  });
});

describe("conversationsStatus", () => {
  it("formats zero, singular, plural and capped counts accurately", () => {
    expect(conversationsStatus(0, true)).toBe("");
    expect(conversationsStatus(1, true)).toBe("1 conversation");
    expect(conversationsStatus(1250, true)).toBe("1,250 conversations");
    expect(conversationsStatus(5000, false)).toBe("First 5,000 conversations shown");
  });
});

describe("mountConversationsList and renderConversationsBrowse", () => {
  it("mounts hidden after #roots-list and renders clickable DOM-safe rows", () => {
    const parent = document.createElement("div");
    const roots = document.createElement("div");
    roots.id = "roots-list";
    parent.append(roots);

    const list = mountConversationsList(roots);
    expect(list.id).toBe("conversations-list");
    expect(list.hidden).toBe(true);
    expect(roots.nextElementSibling).toBe(list);

    const picked: string[] = [];
    renderConversationsBrowse(
      list,
      [
        row("c-1", { title: "<script>alert(1)</script>", turn_count: 1 }),
        row("c-2", {
          title: "",
          updated_at: "",
          created_at: "2026-04-10T12:00:00Z",
          turn_count: 4,
        }),
        row("c-3", { title: "Undated", updated_at: "", created_at: "", provider: "codex" }),
      ],
      (id) => picked.push(id),
    );

    const buttons = list.querySelectorAll("button.conv-browse-row");
    expect(buttons).toHaveLength(3);
    // Literal textContent, never parsed as HTML
    expect(buttons[0].querySelector("script")).toBeNull();
    expect(buttons[0].querySelector(".root-title")?.textContent).toBe("<script>alert(1)</script>");
    expect(buttons[0].querySelector(".root-meta")?.textContent).toBe(
      "chatgpt · 1 turn · 2026-03-02",
    );
    expect(buttons[1].querySelector(".root-title")?.textContent).toBe("c-2");
    expect(buttons[1].querySelector(".root-meta")?.textContent).toBe(
      "chatgpt · 4 turns · 2026-04-10",
    );
    expect(buttons[2].querySelector(".root-meta")?.textContent).toBe("codex · 2 turns");

    (buttons[1] as HTMLButtonElement).click();
    expect(picked).toEqual(["c-2"]);
  });
});
