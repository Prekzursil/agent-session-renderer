/**
 * Conversations browse fallback for thread-less corpora (U-CB1).
 *
 * Downloaded exports (ChatGPT, Claude, Gemini, Codex task exports) declare no `thread_id`, so
 * `graph.roots` legitimately answers `[]` while `corpus.stats.conversations > 0`. When the
 * root thread list is empty, this module pages `conversation.list` and renders DOM-safe rows
 * (`createElement` + `textContent` only — zero `innerHTML`) that open the transcript reader.
 */

import type { ConversationSummary, IpcClient } from "../ipc/types";

export interface LoadedConversations {
  items: ConversationSummary[];
  complete: boolean;
}

/** Page `conversation.list` up to `maxPages * pageSize` rows. */
export async function loadAllConversations(
  client: Pick<IpcClient, "conversationList">,
  pageSize = 100,
  maxPages = 50,
): Promise<LoadedConversations> {
  const items: ConversationSummary[] = [];
  for (let pageIndex = 0; pageIndex < maxPages; pageIndex += 1) {
    const page = await client.conversationList({
      limit: pageSize,
      offset: pageIndex * pageSize,
    });
    items.push(...page);
    if (page.length < pageSize) {
      return { items, complete: true };
    }
  }
  return { items, complete: false };
}

/** Status line shown above the sidebar when browsing thread-less conversations. */
export function conversationsStatus(count: number, complete: boolean): string {
  if (count === 0) return "";
  const formatted = count.toLocaleString("en-US");
  if (!complete) return `First ${formatted} conversations shown`;
  return count === 1 ? "1 conversation" : `${formatted} conversations`;
}

/** Insert the sibling `#conversations-list` container immediately after `#roots-list`. */
export function mountConversationsList(rootsListEl: HTMLElement): HTMLElement {
  const el = document.createElement("div");
  el.id = "conversations-list";
  el.className = "list";
  el.setAttribute("role", "list");
  el.hidden = true;
  rootsListEl.after(el);
  return el;
}

/** Render clickable conversation rows using pure DOM APIs (`0` `innerHTML`). */
export function renderConversationsBrowse(
  container: HTMLElement,
  items: ConversationSummary[],
  onPick: (conversationId: string) => void,
): void {
  const nodes: HTMLElement[] = items.map((item) => {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "root-row conv-browse-row";
    row.setAttribute("role", "listitem");
    row.dataset.conversationId = item.id;

    const titleEl = document.createElement("div");
    titleEl.className = "root-title";
    titleEl.textContent = item.title !== "" ? item.title : item.id;

    const metaEl = document.createElement("div");
    metaEl.className = "root-meta muted";
    const turnWord = item.turn_count === 1 ? "turn" : "turns";
    const stamp = item.updated_at !== "" ? item.updated_at : item.created_at;
    const datePrefix = stamp !== "" ? ` · ${stamp.slice(0, 10)}` : "";
    metaEl.textContent = `${item.provider} · ${item.turn_count} ${turnWord}${datePrefix}`;

    row.append(titleEl, metaEl);
    row.addEventListener("click", () => onPick(item.id));
    return row;
  });
  container.replaceChildren(...nodes);
}
