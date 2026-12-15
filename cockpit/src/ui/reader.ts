/**
 * The transcript reader: a full-width overlay that shows one conversation, with:
 *   - CSM 4-mode switch (`Readable` | `Dialogue` | `Audit` | `Raw`),
 *   - collapsible paired tool-call/result burst cards,
 *   - unified `+/-` file-edit diff blocks,
 *   - clickable touched-file filter pills & `Ctrl+F` step filter,
 *   - deterministic forensics & cost HUD badge,
 *   - append-only progressive windowing (`READER_TURN_CHUNK`).
 *
 * Every DOM mutation uses `createElement` + `textContent` — zero HTML parsing sinks anywhere.
 */

import type { Conversation, ConversationAvailable, ConversationTurn, IpcClient } from "../ipc";
import { engineErrorText } from "./errors";
import {
  blockClass,
  buildTurnRenderUnits,
  type EditDiffView,
  extractTouchedFiles,
  filterTurns,
  READER_MODE_LABELS,
  READER_MODES,
  type ReaderMode,
  readerSubtitle,
  readerTitle,
  roleLabel,
  stubExplanation,
  summarizeReaderForensics,
  type TurnRenderUnit,
  turnWhen,
} from "./readerPresent";
import { moreButtonLabel, turnWindow, windowStatus } from "./readerWindow";

export class ReaderOverlay {
  private readonly root: HTMLElement;
  private readonly titleEl: HTMLElement;
  private readonly subtitleEl: HTMLElement;
  private readonly hudEl: HTMLElement;
  private readonly toolbarEl: HTMLElement;
  private readonly filterInput: HTMLInputElement;
  private readonly filePillsEl: HTMLElement;
  private readonly bodyEl: HTMLElement;
  private readonly closeBtn: HTMLButtonElement;
  private readonly modeButtons = new Map<ReaderMode, HTMLButtonElement>();
  /** Focus to restore on close, so keyboard users are not dumped at the top of the page. */
  private returnFocusTo: HTMLElement | null = null;
  /** Guards against a slow open being overwritten by, or overwriting, a newer one. */
  private latest = 0;
  private readonly onKeyDown: (e: KeyboardEvent) => void;
  /** Unfiltered turns of the open conversation. */
  private allTurns: ConversationTurn[] = [];
  /** Filtered turns currently eligible for windowed display. */
  private turns: ConversationTurn[] = [];
  private shownTurns = 0;
  private currentMode: ReaderMode = "readable";
  private activeFileFilter = "";

  constructor(
    private readonly ipc: IpcClient,
    container: HTMLElement,
  ) {
    this.root = container;
    this.root.classList.add("reader");
    this.root.setAttribute("role", "dialog");
    this.root.setAttribute("aria-modal", "true");
    this.root.hidden = true;

    const header = document.createElement("header");
    header.className = "reader-header";

    const heading = document.createElement("div");
    heading.className = "reader-heading";
    this.titleEl = document.createElement("h2");
    this.titleEl.id = "reader-title";
    this.subtitleEl = document.createElement("p");
    this.subtitleEl.className = "reader-subtitle";
    this.hudEl = document.createElement("p");
    this.hudEl.className = "reader-hud";
    this.hudEl.hidden = true;
    heading.append(this.titleEl, this.subtitleEl, this.hudEl);

    this.closeBtn = document.createElement("button");
    this.closeBtn.type = "button";
    this.closeBtn.className = "reader-close";
    this.closeBtn.textContent = "Close";
    this.closeBtn.addEventListener("click", () => this.close());
    header.append(heading, this.closeBtn);

    this.toolbarEl = document.createElement("div");
    this.toolbarEl.className = "reader-toolbar";
    this.toolbarEl.hidden = true;

    const modeGroup = document.createElement("div");
    modeGroup.className = "reader-modes";
    modeGroup.setAttribute("role", "group");
    modeGroup.setAttribute("aria-label", "Transcript view mode");
    for (const mode of READER_MODES) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `reader-mode-btn reader-mode-${mode}`;
      btn.dataset.mode = mode;
      btn.textContent = READER_MODE_LABELS[mode];
      btn.setAttribute("aria-pressed", mode === this.currentMode ? "true" : "false");
      btn.addEventListener("click", () => this.setMode(mode));
      this.modeButtons.set(mode, btn);
      modeGroup.append(btn);
    }

    this.filterInput = document.createElement("input");
    this.filterInput.type = "search";
    this.filterInput.className = "reader-filter-input";
    this.filterInput.placeholder = "Filter steps or files (Ctrl+F)…";
    this.filterInput.setAttribute("aria-label", "Filter transcript steps");
    this.filterInput.addEventListener("input", () => {
      this.activeFileFilter = "";
      this.syncFilePillSelection();
      this.rebuildFilteredWindow();
    });

    this.filePillsEl = document.createElement("div");
    this.filePillsEl.className = "reader-file-pills";

    this.toolbarEl.append(modeGroup, this.filterInput, this.filePillsEl);

    this.bodyEl = document.createElement("div");
    this.bodyEl.className = "reader-body";
    this.bodyEl.tabIndex = 0;

    this.root.setAttribute("aria-labelledby", this.titleEl.id);
    this.root.append(header, this.toolbarEl, this.bodyEl);

    this.onKeyDown = (e) => {
      if (this.root.hidden) return;
      if (e.key === "Escape") {
        e.preventDefault();
        this.close();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f" && !this.toolbarEl.hidden) {
        e.preventDefault();
        this.filterInput.focus();
      }
    };
    document.addEventListener("keydown", this.onKeyDown);
  }

  /** Is the reader currently showing? */
  get isOpen(): boolean {
    return !this.root.hidden;
  }

  /** Active CSM transcript display mode. */
  get mode(): ReaderMode {
    return this.currentMode;
  }

  /** Switch between `readable`, `dialogue`, `audit`, and `raw` modes. */
  setMode(mode: ReaderMode): void {
    if (this.currentMode === mode) return;
    this.currentMode = mode;
    for (const [m, btn] of this.modeButtons.entries()) {
      btn.setAttribute("aria-pressed", m === mode ? "true" : "false");
    }
    if (this.allTurns.length > 0) {
      this.rebuildFilteredWindow();
    }
  }

  /** Fetch and show one conversation. */
  async open(conversationId: string): Promise<void> {
    const token = ++this.latest;
    this.returnFocusTo = document.activeElement as HTMLElement | null;
    this.root.hidden = false;
    this.titleEl.textContent = "Loading…";
    this.subtitleEl.textContent = "";
    this.hudEl.hidden = true;
    this.toolbarEl.hidden = true;
    this.filterInput.value = "";
    this.activeFileFilter = "";
    this.allTurns = [];
    this.resetBody();
    this.closeBtn.focus();

    let conv: Conversation;
    try {
      conv = await this.ipc.conversationGet(conversationId);
    } catch (err) {
      if (token !== this.latest) return;
      this.titleEl.textContent = conversationId;
      this.subtitleEl.textContent = engineErrorText(err, "Could not open this conversation");
      return;
    }
    if (token !== this.latest) return;
    this.render(conv);
  }

  close(): void {
    this.latest++;
    this.root.hidden = true;
    this.hudEl.hidden = true;
    this.toolbarEl.hidden = true;
    this.allTurns = [];
    this.resetBody();
    this.returnFocusTo?.focus();
    this.returnFocusTo = null;
  }

  destroy(): void {
    document.removeEventListener("keydown", this.onKeyDown);
  }

  private render(conv: Conversation): void {
    this.titleEl.textContent = readerTitle(conv);
    if (conv.available === false) {
      this.subtitleEl.textContent = conv.provider ?? "";
      const note = document.createElement("p");
      note.className = "reader-stub";
      note.textContent = stubExplanation(conv);
      this.resetBody();
      this.bodyEl.append(note);
      return;
    }
    const available = conv as ConversationAvailable;
    this.subtitleEl.textContent = readerSubtitle({
      provider: available.provider,
      turns: available.turns.length,
      parseErrors: available.parse_errors ?? 0,
    });
    if (available.turns.length === 0) {
      const note = document.createElement("p");
      note.className = "reader-stub";
      note.textContent =
        "This session parsed successfully but contains no messages — it " +
        "holds only bookkeeping records.";
      this.resetBody();
      this.bodyEl.append(note);
      return;
    }

    const hud = summarizeReaderForensics(available.turns);
    this.hudEl.textContent = hud.badgeText;
    this.hudEl.dataset.health = hud.health;
    this.hudEl.hidden = false;

    this.allTurns = available.turns;
    this.mountFilePills(extractTouchedFiles(available.turns));
    this.toolbarEl.hidden = false;
    this.rebuildFilteredWindow();
    this.bodyEl.scrollTop = 0;
  }

  private mountFilePills(files: readonly string[]): void {
    this.filePillsEl.replaceChildren();
    for (const filePath of files) {
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = "reader-file-pill";
      pill.dataset.file = filePath;
      pill.textContent = filePath;
      pill.setAttribute("aria-pressed", "false");
      pill.addEventListener("click", () => {
        const next = this.activeFileFilter === filePath ? "" : filePath;
        this.activeFileFilter = next;
        this.filterInput.value = next;
        this.syncFilePillSelection();
        this.rebuildFilteredWindow();
      });
      this.filePillsEl.append(pill);
    }
  }

  private syncFilePillSelection(): void {
    const buttons = this.filePillsEl.querySelectorAll("button");
    for (const btn of buttons) {
      const match = this.activeFileFilter !== "" && btn.dataset.file === this.activeFileFilter;
      btn.setAttribute("aria-pressed", match ? "true" : "false");
    }
  }

  private rebuildFilteredWindow(): void {
    this.resetBody();
    const matched = filterTurns(this.allTurns, this.filterInput.value);
    if (matched.length === 0) {
      const empty = document.createElement("p");
      empty.className = "reader-stub reader-filter-empty";
      empty.textContent = "No turns match the active filter.";
      this.bodyEl.append(empty);
      return;
    }
    this.turns = matched;
    const footer = this.mountMoreFooter();
    this.revealMore(footer);
  }

  private resetBody(): void {
    this.bodyEl.replaceChildren();
    this.turns = [];
    this.shownTurns = 0;
  }

  private mountMoreFooter(): {
    foot: HTMLElement;
    status: HTMLElement;
    btn: HTMLButtonElement;
  } {
    const foot = document.createElement("div");
    foot.className = "reader-more";
    const status = document.createElement("p");
    status.className = "reader-more-status";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "reader-more-btn";
    const footer = { foot, status, btn };
    btn.addEventListener("click", () => this.revealMore(footer));
    foot.append(status, btn);
    this.bodyEl.append(foot);
    return footer;
  }

  private revealMore(footer: {
    foot: HTMLElement;
    status: HTMLElement;
    btn: HTMLButtonElement;
  }): void {
    const win = turnWindow(this.turns.length, this.shownTurns);
    const fragment = document.createDocumentFragment();
    for (let i = win.from; i < win.end; i++) {
      fragment.append(this.renderTurn(this.turns[i]));
    }
    this.bodyEl.insertBefore(fragment, footer.foot);
    this.shownTurns = win.end;

    const label = moreButtonLabel(win.remaining);
    footer.status.textContent = windowStatus(this.shownTurns, this.turns.length);
    if (label === null) {
      const hadFocus = document.activeElement === footer.btn;
      footer.foot.remove();
      if (hadFocus) this.bodyEl.focus({ preventScroll: true });
      return;
    }
    footer.btn.textContent = label;
  }

  private renderTurn(turn: ConversationTurn): HTMLElement {
    const el = document.createElement("article");
    el.className = `reader-turn reader-turn-${blockClass(turn.role)}`;

    const meta = document.createElement("div");
    meta.className = "reader-turn-meta";
    const who = document.createElement("span");
    who.className = "reader-role";
    who.textContent = roleLabel(turn.role);
    const when = document.createElement("time");
    when.className = "reader-when";
    when.textContent = turnWhen(turn.timestamp ?? "");
    if (turn.timestamp) when.dateTime = turn.timestamp;
    meta.append(who, when);

    const units = buildTurnRenderUnits(turn, this.currentMode);
    el.append(meta, ...units.map((u) => this.renderUnit(u)));
    return el;
  }

  private renderUnit(unit: TurnRenderUnit): HTMLElement {
    if (unit.unitKind === "dialogue_chip") {
      const chip = document.createElement("div");
      chip.className = "reader-dialogue-chip";
      chip.textContent = unit.summary;
      return chip;
    }

    if (unit.unitKind === "tool_burst") {
      const details = document.createElement("details");
      details.className =
        unit.errorCount > 0 ? "reader-tool-burst reader-tool-burst-error" : "reader-tool-burst";
      if (this.currentMode === "audit" || unit.errorCount > 0) {
        details.open = true;
      }
      const summary = document.createElement("summary");
      summary.className = "reader-tool-burst-summary";
      summary.textContent = unit.summary;
      details.append(summary);
      for (const item of unit.items) {
        details.append(this.renderSingleBlock(item.display, item.diff, item.isError));
      }
      return details;
    }

    if (unit.display.kind === "thinking" && this.currentMode === "readable") {
      const details = document.createElement("details");
      details.className = "reader-thinking-details";
      const summary = document.createElement("summary");
      summary.className = "reader-badge";
      summary.textContent = unit.display.label;
      const body = document.createElement("pre");
      body.className = "reader-text";
      body.textContent = unit.display.body;
      details.append(summary, body);
      return details;
    }

    return this.renderSingleBlock(unit.display, unit.diff, unit.isError);
  }

  private renderSingleBlock(
    shown: { kind: string; label: string; body: string },
    diff: EditDiffView | null,
    isError: boolean,
  ): HTMLElement {
    const wrap = document.createElement("div");
    const errSuffix = isError ? " reader-block-error" : "";
    wrap.className = `reader-block reader-block-${blockClass(shown.kind)}${errSuffix}`;
    if (shown.label !== "") {
      const badge = document.createElement("span");
      badge.className = "reader-badge";
      badge.textContent = shown.label;
      wrap.append(badge);
    }
    if (diff !== null) {
      wrap.append(this.renderDiffView(diff));
      return wrap;
    }
    const body = document.createElement("pre");
    body.className = "reader-text";
    body.textContent = shown.body;
    wrap.append(body);
    return wrap;
  }

  private renderDiffView(diff: EditDiffView): HTMLElement {
    const box = document.createElement("div");
    box.className = "reader-diff";
    const hdr = document.createElement("div");
    hdr.className = "reader-diff-header";
    hdr.textContent = `${diff.toolName} · ${diff.path}`;
    box.append(hdr);
    for (const line of diff.lines) {
      const row = document.createElement("pre");
      row.className = `reader-diff-line reader-diff-${line.kind}`;
      const prefix = line.kind === "add" ? "+ " : line.kind === "del" ? "- " : "  ";
      row.textContent = `${prefix}${line.text}`;
      box.append(row);
    }
    return box;
  }
}
