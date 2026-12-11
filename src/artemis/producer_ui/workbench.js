// Artemis's window (docs/WINDOW.md; JP approved draft 4, docs/DECISIONS.md:50): the app bar of places; Conversations, 1 list beside 1 conversation
// view for the master chat and every session; Portfolio, Studio and Report, each owning the main area; the master chat panel docked on the right
// of every place; the status bar. It listens to the service's event stream and reads again only what a change touches, and nothing it draws again
// erases what JP is typing (#139).
const $ = id => document.getElementById(id);
const plain = text => { const e = document.createElement("span"); e.textContent = text == null ? "" : String(text); return e.innerHTML; };
const send = (path, fields) => fetch(path, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(fields || {}) });
const getJson = async path => { const reply = await fetch(path); if (!reply.ok) throw new Error(await reply.text()); return reply.json(); };
const VERSION = (document.querySelector('meta[name="artemis-version"]') || {}).content || "";
const NAME = document.title;
const NARROW = 760;

// The layout JP arranges, kept by the window between launches (VS Code, workbench state); Reset layout puts the defaults back.
const LAYOUT_KEY = "artemis.layout";
const DEFAULTS = { place: "conversations", main: { kind: "master" }, side: null, focusSide: false, listWidth: 320, listHidden: false, listRight: false,
  panelOpen: false, panelWidth: 400, folded: {}, order: [], pinned: [], focus: [], portfolioPage: null, studioPage: null, studioTab: "overview",
  reportDay: null, cardFacts: ["state", "progress", "sessions", "decisions"] };
let layout = Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem(LAYOUT_KEY) || "{}"));
const keep = () => localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout));
function resetLayout() {
  layout = JSON.parse(JSON.stringify(DEFAULTS));
  keep();
  applyLayout();
  showPlace("conversations");
  openMain({ kind: "master" });
}

// What the service last said: the list's groups, the questions in front of JP, the master chat's id, and the last pulse.
const known = { groups: [], questions: [], master: 0, pulse: null, flight: false };

function when(at) {
  // A time as a row shows it: minutes or hours ago today, else the day.
  if (!at) return "";
  const moment = new Date(at), now = new Date(), minutes = Math.round((now - moment) / 60000);
  if (minutes < 1) return "now";
  if (minutes < 60) return minutes + " min";
  if (moment.toDateString() === now.toDateString()) return Math.round(minutes / 60) + " h";
  const days = Math.round((now - moment) / 86400000);
  return days < 7 ? moment.toLocaleDateString("en-US", { weekday: "short" }) : moment.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}
const clock = at => at ? new Date(at).toTimeString().slice(0, 5) : "";
const ago = at => { const w = when(at); return !w ? "" : w === "now" ? "just now" : /min|h$/.test(w) ? w + " ago" : "on " + w; };
// A record's text in plain words, made safe: an ISO time as its clock time, and a decision log row as the ruling of its project, with the row
// in a tooltip (the master's review of draft 4, fix 7).
const ISO_TIME = /\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?/g;
const RULING_ROW = /\b(?:(\w[\w-]*) )?docs\/DECISIONS\.md:(\d+)(?:(?:,| and|, and) :\d+)*/g;
const inWords = text => plain(text).replace(ISO_TIME, at => clock(at)).replace(RULING_ROW, (row, project) => '<span class="ref" title="' + row + '">' + (project ? "a ruling of " + project : "a ruling") + "</span>");
const chevron = () => '<svg class="icon chevron" aria-hidden="true" width="12" height="12" viewBox="0 0 12 12"><path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>';
const dot = kind => '<span class="dot ' + kind + '"></span>';
// The state marks of a session, with their words for a screen reader (Fluent 2 status colors).
const MARKS = { running: "running", asks: "asks you", blocked: "blocked", done: "finished", stopped: "stopped" };
const markOf = s => '<span class="dot ' + (s.mark === "done" || s.mark === "stopped" ? "idle" : s.mark) + '" role="img" aria-label="' + (MARKS[s.mark] || s.mark) + '"></span>';

// The app bar: each place an icon with its name under it (Teams, app bar).
const PLACE_ICONS = { conversations: "chat", portfolio: "projects", studio: "company", report: "report", settings: "settings" };
for (const button of document.querySelectorAll(".place")) button.insertAdjacentHTML("afterbegin", icon(PLACE_ICONS[button.dataset.place], 24));

function narrow() { return window.innerWidth < NARROW; }

function applyLayout() {
  // The list's width, side and visibility and the panel's width, from the layout kept.
  const bench = $("workbench");
  bench.style.setProperty("--side-width", layout.listWidth + "px");
  $("list").style.setProperty("--side-width", layout.listWidth + "px");
  bench.style.setProperty("--panel-width", layout.panelWidth + "px");
  bench.classList.toggle("list-right", !!layout.listRight);
  bench.classList.toggle("list-hidden", !!layout.listHidden && !narrow());
  $("list-sash").setAttribute("aria-valuenow", layout.listWidth);
  $("panel-sash").setAttribute("aria-valuenow", layout.panelWidth);
  drawPanel();
}

function showPlace(name) {
  // Shows 1 place: it owns the main area; only Conversations and Report have a list beside it (docs/WINDOW.md).
  layout.place = name;
  keep();
  for (const button of document.querySelectorAll(".place")) button.setAttribute("aria-current", String(button.dataset.place === name));
  const bench = $("workbench");
  bench.classList.toggle("no-list", !["conversations", "report"].includes(name));
  bench.classList.remove("list-shown");
  $("list-find").hidden = name !== "conversations";
  hideMenu();
  if (name === "conversations") { drawList(); drawMain(); }
  else if (name === "portfolio") drawPortfolio();
  else if (name === "studio") drawStudio();
  else if (name === "report") drawReport();
  else if (name === "settings") drawSettings();
  drawPanel();
}

for (const button of document.querySelectorAll(".place")) button.addEventListener("click", () => {
  // In a narrow window the list lies over the main area: a click on Conversations while it is shown shows or hides its list.
  if (narrow() && button.dataset.place === layout.place && ["conversations", "report"].includes(layout.place)) { $("workbench").classList.toggle("list-shown"); return; }
  showPlace(button.dataset.place);
});

function setStatus(pulse) {
  // The status bar, the same in every place: today's cost, Live with the time of the last update, when GitHub was last read, the version.
  if (pulse) {
    $("status-live").classList.remove("down");
    $("live-text").textContent = "Live, updated " + clock(new Date());
    $("status-github").textContent = pulse.places ? "GitHub read " + clock(pulse.places) : "GitHub not read yet";
    if (pulse.cost != null) showCost(pulse.cost);
  }
}

function resizer(sash, read, write, sign) {
  // An edge that resizes what it bounds by dragging or with the arrow keys on it, its width kept (VS Code, sash; WAI-ARIA window splitter).
  sash.addEventListener("pointerdown", event => {
    event.preventDefault();
    sash.setPointerCapture(event.pointerId);
    sash.classList.add("dragging");
    const start = event.clientX, from = read();
    const move = e => { write(from + sign() * (e.clientX - start)); applyLayout(); };
    const up = () => { sash.classList.remove("dragging"); sash.removeEventListener("pointermove", move); keep(); };
    sash.addEventListener("pointermove", move);
    sash.addEventListener("pointerup", up, { once: true });
  });
  sash.addEventListener("keydown", event => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    write(read() + sign() * (event.key === "ArrowRight" ? 16 : -16));
    applyLayout();
    keep();
  });
}
// Each edge's bounds in pixels, which its separator states with its width (WAI-ARIA, window splitter: aria-valuemin, aria-valuemax, aria-valuenow).
const BOUNDS = { list: [220, 560], panel: [300, 720] };
resizer($("list-sash"), () => layout.listWidth, w => { layout.listWidth = Math.max(BOUNDS.list[0], Math.min(BOUNDS.list[1], w)); }, () => layout.listRight ? -1 : 1);
resizer($("panel-sash"), () => layout.panelWidth, w => { layout.panelWidth = Math.max(BOUNDS.panel[0], Math.min(BOUNDS.panel[1], w)); }, () => -1);
for (const [id, [low, high]] of [["list-sash", BOUNDS.list], ["panel-sash", BOUNDS.panel]]) { $(id).setAttribute("aria-valuemin", low); $(id).setAttribute("aria-valuemax", high); }

// 1 conversation view (docs/WINDOW.md, Conversations): the master chat, another chat with Artemis or a session, built the same way, in the main
// area, beside it when split, or in the master chat panel. What JP typed is kept by conversation, so moving between them never erases it (#139).
const drafts = {};
const itemKey = item => item.kind === "session" ? "session:" + item.id : item.kind === "master" ? "master" : "talk:" + item.project + ":" + item.tab;
// The steps a session takes with tools, folded into 1 line between its messages.
const TOOL_STEPS = ["tool", "allowed", "denied", "permission", "ruling"];

// Today's cost, labeled for what it is: the SDK prices each turn at the API's per-token prices, and runs on a subscription plan are not billed
// per token, so the figure is what the day would cost at API prices, not a charge (docs/DECISIONS.md:23).
function showCost(cost) {
  $("status-cost").textContent = "Today: $" + Number(cost).toFixed(2) + " at API prices";
  $("status-cost").title = "What today's runs and sessions, since midnight, would cost at the API's per-token prices, as the SDK counts them. Runs on a subscription plan are not billed per token, so this is not a charge. The morning report's usage covers the time since the previous start of day.";
}

// A run of a session's steps in plain words, as draft 4 draws it ("Ran 6 commands, read 4 files"): each tool's calls counted under what they
// did; 1 search names what it looked for. The steps themselves stay inside the fold.
const STEP_WORDS = {
  Read: ["read 1 file", "read N files"], Edit: ["edited 1 file", "edited N files"], MultiEdit: ["edited 1 file", "edited N files"], Write: ["wrote 1 file", "wrote N files"],
  NotebookEdit: ["edited 1 notebook", "edited N notebooks"], Bash: ["ran 1 command", "ran N commands"], PowerShell: ["ran 1 command", "ran N commands"],
  Glob: ["listed files once", "listed files N times"], Grep: ["searched once", "searched N times"], WebSearch: ["searched the web once", "searched the web N times"],
  WebFetch: ["read 1 web page", "read N web pages"], AskUserQuestion: ["asked you 1 question", "asked you N questions"], Agent: ["handed 1 task to a helper", "handed N tasks to helpers"], Task: ["handed 1 task to a helper", "handed N tasks to helpers"],
};
function stepsSummary(steps) {
  const counts = new Map();
  let refused = 0, asked = 0;
  for (const step of steps) {
    if (step.kind === "denied") { refused++; continue; }
    if (step.kind === "permission") { asked++; continue; }
    if (step.kind !== "tool") continue;
    const text = step.text || "", name = text.split(":")[0].trim() || "a tool";
    const one = counts.get(name) || { count: 0, text };
    one.count++;
    counts.set(name, one);
  }
  const said = [];
  for (const [name, one] of counts) {
    // A search names what it looked for only when that is plain words; a pattern is never shown (the master's review of draft 4, fix 1).
    if (name === "Grep" && one.count === 1) { const what = one.text.slice(5).trim(); said.push(PLAIN_WORDS.test(what) ? "searched for " + what : "searched the code once"); continue; }
    const words = STEP_WORDS[name] || ["used " + name + " once", "used " + name + " N times"];
    said.push(one.count === 1 ? words[0] : words[1].replace("N", one.count));
  }
  if (asked) said.push(asked === 1 ? "asked 1 permission" : "asked " + asked + " permissions");
  if (refused) said.push(refused === 1 ? "1 call refused" : refused + " calls refused");
  const line = said.join(", ") || plural(steps.length, "step", "steps");
  return line.charAt(0).toUpperCase() + line.slice(1);
}

// A question as the card shows it, as draft 4 draws it: the 1 question sentence in bold, the context before it in normal weight, and the lines
// that say which standards were checked with Artemis's grey note of what it checked; a record's path reads as words (the master's review, fix 1).
function askedParts(question, checked) {
  // The lines that name the standards checked go grey; of the rest, the last sentence that ends in "?" is the question, all else its context.
  const lines = String(question || "").split(/\r?\n/);
  const standards = lines.filter(line => /^\s*(No standard decides|Standards? checked|Standard:)/i.test(line));
  const rest = lines.filter(line => !standards.includes(line)).join("\n").trim();
  const end = rest.lastIndexOf("?");
  let context = "", asks = rest;
  if (end >= 0) {
    const before = rest.slice(0, end);
    const start = Math.max(before.lastIndexOf(". "), before.lastIndexOf("\n"));
    const after = rest.slice(end + 1).trim();
    context = [rest.slice(0, start + 1).trim(), after].filter(Boolean).join("\n");
    asks = rest.slice(start + 1, end + 1).trim();
  }
  const grey = standards.concat(checked ? [checked] : []).join(" ");
  return (context ? '<p class="context">' + inWords(context) + "</p>" : "") + '<p class="asks">' + inWords(asks) + "</p>" + (grey ? '<p class="note screened">' + inWords(grey) + "</p>" : "");
}

// What a session's answer step says: JP's words, each without the note Artemis adds for the session.
function answeredWords(text) {
  let said = [];
  try { said = Object.values(JSON.parse(text || "{}")).map(one => String(one).split("\n\n")[0]); } catch { said = [String(text || "")]; }
  return said.length ? "You answered: " + said.join("; ") : "Your answer reached it.";
}

// Who sent a message step: the step names it ("JP", "Artemis", "a session"); a step recorded before it did is Artemis's when its words are
// those of Artemis's follow-through, turn check or overturn, else JP's. Only JP's draw as his bubble (the master's review of draft 4).
const ARTEMIS_SAID = /^(Your group #|The checks of pull request #|Artemis checked your last turn|JP overturns Artemis's answer)/;
const messageFrom = step => step.by || (ARTEMIS_SAID.test(step.text || "") ? "Artemis" : "JP");
function sentWords(step) {
  const from = messageFrom(step), text = String(step.text || "").replace(/\s+/g, " ").trim();
  const lead = from === "a session" ? "A session told it: " : /^(Your group #|The checks of pull request #)/.test(text) ? "Artemis reminded the session: " : "Artemis told the session: ";
  return lead + (text.length > 240 ? text.slice(0, 239) + "…" : text);
}

// A session's start or resume in words: who started or resumed it, for which issues, and why it was resumed when its prompt says so.
function startedWords(text, issues) {
  const said = text || "";
  const resumed = /^\s*\S+ resumed this session/.test(said);
  const why = resumed && /resumed this session (because [^.]+)\./.exec(said);
  const by = (/^\s*(\S+) (?:started|resumed) this session/.exec(said) || [])[1] || NAME;
  const these = (issues || []).length ? " for " + issues.map(n => "#" + n).join(", ") : "";
  return by + (resumed ? " resumed this session" + these + (why ? " " + why[1] : "") : " started this session" + these);
}

const PLAIN_WORDS = /^[A-Za-z0-9][A-Za-z0-9 ,'-]{0,40}$/;

function drawTurn(t) {
  // 1 item of a chat, made safe by the service: an event in a project (#130), JP's message to a session's question with the session's response
  // (#137), or JP's message with Artemis's answer.
  if (t.event != null) return '<p class="event"><span class="at">' + t.at + "</span>" + t.event + "</p>";
  if (t.exchange != null) {
    const verb = { answer: "You answered", reply: "You replied to", skip: "You skipped" }[t.exchange] || "You answered";
    return '<div class="exchange"><p class="note">' + verb + " the question of " + t.from.replace(/^From the session /, "the session ") + ":</p><blockquote>" + t.asked + "</blockquote>" +
      (t.said ? '<div class="q">' + t.said + "</div>" : "") + "</div>";
  }
  if (t.response != null) return '<div class="a response"><p class="note">' + t.from.replace(/^From the session /, "The session ") + " responded:</p>" + t.response + "</div>";
  if (t.settled != null) {
    // An answer Artemis gave a session, as a note of its own on its side, in short words: the question, the answer and the ruling or standard
    // it rests on, the whole question and quote in tooltips; Overturn opens a box for JP's words (the master's review of draft 4, fixes 3 and 4).
    // The parts are escaped by the service; the tooltips take them as they are.
    const s = t.settled, short = s.question.length > 120 ? s.question.slice(0, 119) + "…" : s.question;
    const rests = s.kind === "ruling" ? '<span class="ref" title="' + s.source + (s.quote ? ": " + s.quote : "") + '">' + (/^\w[\w-]* /.test(s.source) ? "a ruling of " + s.source.split(" ")[0] : "a ruling") + "</span>"
      : '<span class="ref" title="' + s.source + (s.quote ? ": " + s.quote : "") + '">' + (s.kind === "standard" ? s.source : "a studio rule") + "</span>";
    return '<div class="event settled" data-question="' + s.id + '"><span class="at">' + t.at + "</span>" + plain(NAME) + " answered " + s.title + '’s question <q title="' + s.question + '">' + short + "</q>" +
      ": <strong>" + s.answer + "</strong>, from " + rests + '. <button type="button" class="linkish overturn">Overturn</button>' +
      '<form class="overturn-form" hidden><label class="grow"><span class="hide">Your answer in place of ' + plain(NAME) + "’s</span>" +
      '<input class="overturn-words" type="text" autocomplete="off" placeholder="Your answer in its place"></label><button>Send</button><button type="button" class="subtle overturn-cancel">Cancel</button></form></div>';
  }
  return '<div class="q">' + t.q + '</div><div class="a">' + t.a + "</div>";
}

// A question's why: its first line names who asks; the lines after it, which the screen adds (issue 153), say why no ruling or standard
// answered it, so it reached JP.
const firstLine = why => (why || "").split("\n")[0];
const screened = why => (why || "").split("\n").slice(1).join(" ").trim();

function sourceOf(question, inSession) {
  // Who asks, as the question card names it: "ProtoZoa #198 asks", or "This session asks you" in the session that asks.
  if (inSession) return "This session asks you";
  const first = firstLine(question.why);
  const title = first.replace(/^From the session /, "");
  if (!first || title === first) return NAME + " asks";
  const found = title.match(/^(.*?):\s*(#\d+)/);
  return (found ? found[1] + " " + found[2] : title) + " asks";
}

class Conv {
  constructor(item, where) {
    // where: "main", "side" (the 2nd half of a split) or "panel" (the master chat panel).
    this.item = item;
    this.where = where;
    this.root = $("tpl-conv").content.firstElementChild.cloneNode(true);
    this.asking = 0;
    this.drawn = "";
    this.working = false;
    this.reads = 0;
    this.session = null;
    const box = this.part(".box");
    box.value = drafts[itemKey(item)] || "";
    box.addEventListener("input", () => { drafts[itemKey(this.item)] = box.value; });
    box.addEventListener("keydown", event => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); if (!this.working) this.part(".composer").requestSubmit(); } });
    this.part(".composer").addEventListener("submit", event => { event.preventDefault(); this.submit(); });
    this.part(".rename-start").addEventListener("click", () => this.startRename());
    this.part(".rename-cancel").addEventListener("click", () => this.endRename());
    this.part(".rename").addEventListener("submit", event => { event.preventDefault(); this.rename(); });
    this.part(".to-report").addEventListener("click", () => showPlace("report"));
    // Overturn on a note of an answer Artemis gave: a box for JP's words, sent as the overturn the service carries to the session that asked
    // (issue 153); the box stays open, with its words, while the conversation is drawn again.
    this.overturning = null;
    const log = this.part(".log");
    log.addEventListener("click", event => {
      const note = event.target.closest(".settled");
      if (!note) return;
      if (event.target.closest(".overturn")) { this.overturning = { id: note.dataset.question, words: "" }; this.showOverturn(); }
      else if (event.target.closest(".overturn-cancel")) { this.overturning = null; this.showOverturn(); }
    });
    log.addEventListener("input", event => { if (event.target.classList.contains("overturn-words") && this.overturning) this.overturning.words = event.target.value; });
    log.addEventListener("submit", async event => {
      event.preventDefault();
      const note = event.target.closest(".settled"), words = note.querySelector(".overturn-words").value.trim();
      if (!words) return;
      this.overturning = null;
      await send("/chat", { q: "overturn " + note.dataset.question + ": " + words, project: "", tab: (this.talk && this.talk.tab) || "" });
      refreshAll();
    });
    // The title has a name from the start, so the button is never nameless while the conversation is read (WCAG 2.2, 4.1.2).
    this.part(".rename-start").textContent = item.kind === "master" ? "Master chat" : item.kind === "session" ? "Session" : "Conversation";
    this.root.addEventListener("focusin", () => { if (this.where !== "panel") { layout.focusSide = this.where === "side"; keep(); } });
    this.drawActions();
  }

  part(selector) { return this.root.querySelector(selector); }
  get isMaster() { return this.item.kind === "master"; }
  get talk() { return this.item.kind === "session" ? null : this.isMaster ? { project: "", tab: known.master } : { project: this.item.project, tab: this.item.tab }; }

  drawActions() {
    // The conversation's actions in its head: its ... menu (not for the master chat), an x on each half of a split, and in the panel, Open in
    // Conversations and Collapse.
    const actions = [];
    if (this.where === "panel") {
      actions.push(['open-main', "Open in Conversations", "&#x2197;"], ["collapse", "Collapse (Ctrl+Alt+B)", "&raquo;"]);
    } else {
      if (!this.isMaster) actions.push(["more", "More actions", icon("more", 20)]);
      if (layout.side) actions.push(["close", "Close this side", icon("close", 16)]);
    }
    const head = this.part(".head-actions");
    head.innerHTML = actions.map(([what, label, glyph]) => '<button type="button" class="subtle icon-button" data-act="' + what + '" aria-label="' + label + '" title="' + label + '"' + (what === "more" ? ' aria-haspopup="menu"' : "") + ">" + glyph + "</button>").join("");
    for (const button of head.querySelectorAll("button")) button.addEventListener("click", event => {
      const act = button.dataset.act;
      if (act === "more") showMenu(menuFor(this.item, this.session, this), button);
      else if (act === "close") closeSide(this.where);
      else if (act === "collapse") setPanel(false);
      else if (act === "open-main") { showPlace("conversations"); openMain({ kind: "master" }); }
      event.stopPropagation();
    });
  }

  async load() {
    // Reads the conversation and the questions in front of JP; only the newest read asked for is drawn, so a slow earlier one never puts an older state back.
    const mine = ++this.reads;
    const talk = this.talk || { project: "", tab: known.master };
    const asked = this.item.kind === "session" ? fetch("/workspace/session?" + new URLSearchParams({ id: this.item.id })) : null;
    const s = await getJson("/state?" + new URLSearchParams({ project: talk.project, tab: talk.tab || "" }));
    const found = asked ? await asked : null;
    const one = found && found.ok ? await found.json() : null;
    if (mine !== this.reads) return;
    known.questions = s.questions || [];
    known.flight = !!s.busy;
    if (s.master) known.master = s.master;
    showCost(s.cost || 0);
    const scroll = this.part(".scroll");
    const stay = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;
    if (this.item.kind === "session") this.drawSession(one);
    else this.drawTalk(s);
    this.drawQuestion();
    if (stay) scroll.scrollTop = scroll.scrollHeight;
    drawPanelCount();
  }

  drawTalk(s) {
    // The master chat or another chat: its title, the What changed summary in the master chat (#127), its items, and the answer as it is written.
    const title = this.isMaster ? "Master chat" : (s.tabs.find(one => one.id === s.tab) || {}).title || "Conversation";
    this.part(".rename-start").textContent = title;
    this.part(".rename-start").disabled = this.isMaster;
    this.part(".chips").innerHTML = this.isMaster ? "" : '<span class="chip">' + plain(this.item.project || "Studio") + "</span>";
    this.part(".opening-card").hidden = !(this.isMaster && this.where !== "panel");
    this.part(".opening").innerHTML = s.opening;
    this.part(".log").innerHTML = (s.turns.length || s.working ? "" : '<p class="note">No message yet. Ask or tell ' + plain(NAME) + " below.</p>") + s.turns.map(drawTurn).join("") +
      (s.working ? '<div class="q">' + s.working + '</div><div class="a wait writing">' + (s.partial || "Reading the records.") + "</div>" : "");
    this.showOverturn(true);
    this.setWorking(!!s.working, !!s.busy && !s.working);
    // The placeholder is short, as draft 4 draws it, so it fits the narrow window and the panel; the keys are in the box's tooltip.
    this.keys("Ask or tell " + NAME, "Enter sends, Shift+Enter makes a new line, Escape stops an answer and Escape again takes back your last message.");
  }

  drawSession(s) {
    // A session as a conversation: its title, renamed by a click; its project, pull request and state as chips; its messages and JP's, each run
    // of tool steps folded into 1 line.
    this.session = s;
    if (!s) {
      this.part(".rename-start").textContent = "Not found";
      this.part(".chips").innerHTML = '<span class="chip">The ledger holds no session by that id.</span>';
      this.part(".log").innerHTML = "";
      this.setWorking(false, true);
      return;
    }
    // The title without its project's name, which its first chip says.
    this.part(".rename-start").textContent = s.project ? shortTitle(s.title) : s.title;
    this.part(".rename-start").title = s.title;
    this.part(".rename-start").disabled = false;
    // The pull request is read from GitHub in the background; until then the chip says so, and the next update of the session fills it in.
    const pull = s.pull ? "Pull request " + (s.pull.isDraft ? "draft" : s.pull.state === "MERGED" ? "merged" : "open") : s.pull_read === false ? "Pull request not read yet" : "No pull request yet";
    const state = { running: "Running", asks: "Asks you", blocked: "Blocked", done: "Finished", stopped: "Stopped" }[s.mark] || s.state;
    this.part(".chips").innerHTML = (s.project ? '<span class="chip">' + plain(s.project) + "</span>" : "") + '<span class="chip">' + pull + '</span><span class="chip">' + markOf(s) + " " + state + "</span>";
    this.part(".opening-card").hidden = true;
    const parts = [];
    let tools = [];
    const flush = () => {
      if (!tools.length) return;
      parts.push('<details class="steps"><summary>' + plain(stepsSummary(tools)) + "</summary><ol>" + tools.map(t => "<li><b>" + plain(t.kind) + "</b> " + plain((t.text || "").slice(0, 400)) + "</li>").join("") + "</ol></details>");
      tools = [];
    };
    for (const step of s.steps) {
      if (TOOL_STEPS.includes(step.kind)) { tools.push(step); continue; }
      flush();
      // What the session wrote, as the service rendered it, made safe there (workspace.rendered); plain text when the service sent none.
      if (step.kind === "text") parts.push('<div class="a">' + (step.html != null ? step.html : plain(step.text)) + "</div>");
      else if (step.kind === "message" && messageFrom(step) === "JP") parts.push('<div class="q">' + plain(step.text) + "</div>");
      else if (step.kind === "message") parts.push('<p class="event sent" title="' + plain(step.text || "") + '"><span class="at">' + clock(step.at) + "</span>" + inWords(sentWords(step)) + "</p>");
      // The question itself is in the card while it waits; its line says only that it asked, and the answer once it has one (the master's
      // review of draft 4, fix 2).
      else if (step.kind === "question") parts.push('<p class="event" title="' + plain(step.text || "") + '"><span class="at">' + clock(step.at) + "</span>Asked you a question</p>");
      else if (step.kind === "answer") parts.push('<p class="event"><span class="at">' + clock(step.at) + "</span>" + plain(answeredWords(step.text)) + "</p>");
      // Its start or resume reads as words; the prompt it was given, commands and all, is in the line's tooltip (the master's review of draft 4, fix 2).
      else if (step.kind === "started") parts.push('<p class="event" title="' + plain(step.text || "") + '"><span class="at">' + clock(step.at) + "</span>" + plain(startedWords(step.text, s.issues)) + "</p>");
      else if (step.kind !== "turn ended") parts.push('<p class="event"><span class="at">' + clock(step.at) + "</span>" + plain(step.kind) + (step.text ? ": " + plain(step.text.slice(0, 300)) : "") + "</p>");
    }
    flush();
    if (s.working) parts.push('<p class="wait">Working&hellip;</p>');
    // The folded steps JP opened stay open when the next step draws the conversation again.
    const log = this.part(".log");
    const opened = [...log.querySelectorAll("details")].map((one, n) => one.open ? n : -1).filter(n => n >= 0);
    log.innerHTML = parts.join("") || '<p class="wait">No step yet.</p>';
    const folds = log.querySelectorAll("details");
    for (const n of opened) if (folds[n]) folds[n].open = true;
    // A stopped or failed session takes a message too: it resumes the session with the words as its next turn (issue 193).
    const resumable = resumableSession(s);
    this.setWorking(!!s.working, !s.live && !resumable);
    if (resumable) this.keys("Message to resume this session", "This session is stopped. What you send resumes it, with your words as its next turn; Resume in its ... menu resumes it with or without them.");
    else if (s.live) this.keys("Message this session", "Enter sends, Shift+Enter makes a new line, Escape stops its turn.");
    else this.keys("This session is not running", "This session is not running, so it takes no message.");
  }

  keys(placeholder, help) {
    const box = this.part(".box");
    box.placeholder = placeholder;
    box.title = help;
    box.setAttribute("aria-description", help);
  }

  setWorking(working, off) {
    // Send becomes Stop only while an answer or a session's turn is being written (JP, 2026-12-10, docs/DECISIONS.md:41).
    this.working = working;
    const button = this.part(".send");
    button.textContent = working ? "Stop" : "Send";
    button.classList.toggle("stop", working);
    button.classList.toggle("primary", !working);
    button.disabled = off;
  }

  questions() {
    // The questions this conversation pins: every one in the master chat, a session's own in that session, none in another chat (docs/WINDOW.md).
    if (this.isMaster) return known.questions;
    // A session's question is known by its session's id; one asked before the store kept it (issue 153), by the session named on its first line.
    if (this.item.kind === "session" && this.session) return known.questions.filter(one => one.session ? one.session === this.item.id : firstLine(one.why).endsWith(this.session.title));
    return [];
  }

  drawQuestion() {
    // 1 question at a time, with < and > through the rest; the one shown stays while it is open; what JP types to it stays when it is drawn again.
    const list = this.questions();
    const at = Math.max(0, list.findIndex(one => one.id === this.asking));
    const q = list[at];
    const key = list.map(one => one.id + (one.replied != null ? "r" : "")).join(",") + "|" + (q ? q.id : 0);
    if (key === this.drawn) return;
    const box = this.part(".asked");
    const words = box.querySelector(".words");
    const typing = words && this.asking === (q && q.id) ? words.value : "";
    const hadFocus = words && document.activeElement === words;
    this.drawn = key;
    this.asking = q ? q.id : 0;
    box.hidden = !q;
    if (!q) { box.innerHTML = ""; return; }
    const thread = (q.thread || []).map(one => '<p class="note">Asked: ' + plain(one.asked) + '</p><p class="mine">You replied: ' + plain(one.reply) + "</p>").join("");
    const own = q.replied != null
      ? '<p class="mine">You replied: ' + plain(q.replied) + '</p><p class="note">The session has your reply; its response comes here when it asks again.</p><p><button type="button" class="subtle settle">It is answered</button></p>'
      : '<div class="choices"></div><form class="own"><label class="grow"><span class="hide">Your answer or reply in your own words</span><textarea class="words" rows="2" placeholder="Or answer in your own words"></textarea></label><button>Answer</button><button type="button" class="subtle reply">Reply</button><button type="button" class="subtle skip">Skip</button></form>';
    const moves = list.length > 1 ? '<span class="moves note"><button type="button" class="subtle icon-button previous" aria-label="Previous question">&lsaquo;</button>' + (at + 1) + " of " + list.length + '<button type="button" class="subtle icon-button next" aria-label="Next question">&rsaquo;</button></span>' : "";
    box.innerHTML = '<div class="card-head"><h2 class="source">' + plain(sourceOf(q, this.item.kind === "session")) + "</h2>" + moves + "</div>" + thread + askedParts(q.question, screened(q.why)) + own;
    const field = box.querySelector(".words");
    if (typing && field) { field.value = typing; if (hadFocus) field.focus(); }
    // Every answer goes into the master chat, with the question it answers (#137); an answer given in 1 place clears the question in both.
    const answer = (said, how) => send("/answer", { id: q.id, project: "", tab: known.master, ...(how === "skip" ? { skip: 1 } : how === "settle" ? { settle: 1 } : { words: said, ...(how === "reply" ? { reply: 1 } : how === "choice" ? { reply: 0 } : {}) }) }).then(refreshAll);
    if (q.replied != null) {
      box.querySelector(".settle").addEventListener("click", () => answer("", "settle"));
    } else {
      for (const choice of q.choices) {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = choice;
        if (!box.querySelector(".choices").children.length) b.className = "primary";
        b.addEventListener("click", () => answer(choice, "choice"));
        box.querySelector(".choices").appendChild(b);
      }
      box.querySelector(".own").addEventListener("submit", event => { event.preventDefault(); const said = field.value.trim(); if (said) answer(said); });
      box.querySelector(".reply").addEventListener("click", () => { const said = field.value.trim(); if (said) answer(said, "reply"); });
      box.querySelector(".skip").addEventListener("click", () => answer("", "skip"));
    }
    const move = step => { this.asking = list[(at + step + list.length) % list.length].id; this.drawn = ""; this.drawQuestion(); };
    if (list.length > 1) {
      box.querySelector(".previous").addEventListener("click", () => move(-1));
      box.querySelector(".next").addEventListener("click", () => move(1));
    }
  }

  async submit() {
    // Sends JP's message, or stops what is being written.
    if (this.working) { this.stop(); return; }
    const box = this.part(".box"), said = box.value.trim();
    if (!said || this.part(".send").disabled) return;
    box.value = "";
    delete drafts[itemKey(this.item)];
    this.part(".send").disabled = true;
    const talk = this.talk;
    const reply = await (talk ? send("/chat", { q: said, project: talk.project, tab: talk.tab || "" }) : send("/sessions/message", { id: this.item.id, words: said, by: "JP" }));
    if (!talk) this.said(reply.ok ? await reply.text() : "Not sent: " + (await reply.text()));
    refreshAll();
  }

  async resume() {
    // Resumes a stopped session, with what JP typed in its box as its next turn when he typed something (issue 193).
    const box = this.part(".box"), words = box.value.trim();
    const reply = await send("/sessions/resume", { id: this.item.id, words });
    const text = await reply.text();
    if (reply.ok) { box.value = ""; delete drafts[itemKey(this.item)]; }
    this.said(reply.ok ? text : "Not resumed: " + text);
    refreshAll();
  }

  said(text) {
    // What the service answered a message or a resume, under the box, unless it is a plain "Sent.".
    const line = this.part(".send-status");
    line.hidden = !text || text === "Sent.";
    line.textContent = line.hidden ? "" : text;
  }

  showOverturn(drawn) {
    // Opens the Overturn box of the note JP picked, with his words, and closes every other; focus goes to it when he opens it.
    for (const form of this.part(".log").querySelectorAll(".overturn-form")) {
      const open = !!this.overturning && form.closest(".settled").dataset.question === this.overturning.id;
      const hadFocus = form.contains(document.activeElement);
      form.hidden = !open;
      if (!open) continue;
      const box = form.querySelector(".overturn-words");
      box.value = this.overturning.words;
      if (!drawn || hadFocus) box.focus();
    }
  }

  stop() {
    // Stops Artemis's answer in a chat, or the session's turn, and leaves the session running (#136).
    return (this.talk ? send("/stop") : send("/sessions/interrupt", { id: this.item.id })).then(refreshAll);
  }

  async takeBack() {
    // Escape again, with the message box empty, takes back JP's last message into it to edit (#136); a chat only.
    const talk = this.talk;
    if (!talk || this.part(".box").value.trim()) return;
    const reply = await send("/takeback", { project: talk.project, tab: talk.tab || "" });
    if (!reply.ok) return;
    this.part(".box").value = await reply.text();
    drafts[itemKey(this.item)] = this.part(".box").value;
    this.part(".box").focus();
    this.load();
  }

  startRename() {
    // The title becomes a field to type the new title in, in place (JP, 2026-12-10, docs/DECISIONS.md:41).
    if (this.isMaster) return;
    this.part(".rename-to").value = this.part(".rename-start").textContent;
    this.part(".rename").hidden = false;
    this.part(".pane-title").hidden = true;
    this.part(".rename-status").textContent = "";
    this.part(".rename-to").focus();
    this.part(".rename-to").select();
  }

  endRename() {
    this.part(".rename").hidden = true;
    this.part(".pane-title").hidden = false;
  }

  async rename() {
    const title = this.part(".rename-to").value.trim();
    const talk = this.talk;
    const reply = talk ? await send("/tab/rename", { project: talk.project, tab: talk.tab, title }) : await send("/sessions/rename", { id: this.item.id, title });
    if (!reply.ok) { this.part(".rename-status").textContent = await reply.text(); return; }
    this.endRename();
    refreshAll();
  }
}

// The Conversations list (docs/WINDOW.md; Slack, sidebar; Fluent 2, Tree): the master chat as the fixed, shaded first row; JP's other chats with
// Artemis folded under it; each project in focus as a group that folds; the studio's repositories as 1 group of their own; every other project
// under Inactive. A row is a state mark, an issue and title, what the session last did and when; never a question (docs/DECISIONS.md:40).
let listSeen = "";
const isFolded = (key, byDefault) => key in layout.folded ? layout.folded[key] : byDefault;
const shortTitle = title => (title || "").replace(/^[^:#]+:\s*(?=#)/, "");

async function loadList() {
  try { known.groups = await getJson("/workspace"); } catch (error) { return; }
  const studio = known.groups.find(g => g.name === "");
  if (studio && studio.master) known.master = studio.master;
  drawList();
}

function inFocus(g) {
  // A project is in focus while it is active, has a session that is not finished, or is pinned with Focus; only a parked one folds into
  // Inactive ("currently active/in focus projects", JP, 2026-12-10, docs/DECISIONS.md:43; draft 4).
  return g.active || g.sessions.length > 0 || layout.focus.includes(g.name);
}

function ordered(groups) {
  // The groups in the order JP dragged them into, the rest after in the routine's order.
  const at = name => { const n = layout.order.indexOf(name); return n < 0 ? 1000 : n; };
  return groups.slice().sort((a, b) => at(a.name) - at(b.name));
}

function rowHtml(s, studio) {
  const current = [layout.main, layout.side].some(i => i && i.kind === "session" && i.id === s.id);
  const pinned = layout.pinned.includes(s.id);
  return '<li><button type="button" class="row' + (pinned ? " pinned" : "") + '" data-session="' + plain(s.id) + '" aria-current="' + current + '" title="' + plain(s.title) + '">' + markOf(s) +
    '<span class="name">' + plain(shortTitle(s.title)) + '</span><span class="when">' + when(s.at) + '</span><span class="sub">' + plain((studio ? studio + " · " : "") + (s.waits || "")) + "</span></button></li>";
}

function groupHtml(key, title, sessions, done, studioNames, project) {
  // 1 group: its running and asking sessions, pinned first, then its Blocked and Finished sessions folded, each with its count.
  const find = $("find").value.trim().toLowerCase();
  const hit = s => !find || (s.title + " " + title).toLowerCase().includes(find);
  const live = sessions.filter(s => (s.mark === "running" || s.mark === "asks") && hit(s));
  live.sort((a, b) => layout.pinned.includes(b.id) - layout.pinned.includes(a.id));
  const blocked = sessions.filter(s => s.mark === "blocked" && hit(s));
  const finished = done.concat(sessions.filter(s => s.mark === "stopped")).filter(hit);
  if (find && !live.length && !blocked.length && !finished.length) return "";
  const open = !!find || !isFolded(key, false);
  const studioOf = s => studioNames ? studioNames[s.id] : "";
  const counts = live.length || blocked.length ? live.length + " working" + (blocked.length ? ", " + blocked.length + " blocked" : "") : "No session running";
  const head = '<button type="button" class="ghead project" data-fold="' + plain(key) + '" aria-expanded="' + open + '"' + (project ? ' draggable="true" data-group="' + plain(key) + '"' : "") + ">" + chevron() +
    '<span class="gname">' + plain(title) + '</span><span class="gcount">' + (open ? live.length + blocked.length + finished.length : counts) + "</span></button>";
  if (!open) return '<div class="section">' + head + "</div>";
  const fold = (sub, label, list) => {
    if (!list.length) return "";
    const subOpen = !!find || !isFolded(key + "/" + sub, true);
    return '<button type="button" class="ghead sub-fold" data-fold="' + plain(key + "/" + sub) + '" aria-expanded="' + subOpen + '">' + chevron() + '<span class="gname">' + label + '</span><span class="gcount">' + list.length + "</span></button>" +
      (subOpen ? '<ul class="rows">' + list.map(s => rowHtml(s, studioOf(s))).join("") + "</ul>" : "");
  };
  return '<div class="section">' + head + '<ul class="rows">' + live.map(s => rowHtml(s, studioOf(s))).join("") + "</ul>" + fold("blocked", "Blocked", blocked) + fold("done", "Finished", finished) + "</div>";
}

function drawList() {
  if (layout.place === "report") return drawReportList();
  if (layout.place !== "conversations") return;
  const find = $("find").value.trim().toLowerCase();
  const key = JSON.stringify([known.groups, layout.folded, layout.order, layout.pinned, layout.focus, find, layout.main, layout.side]);
  if (key === listSeen) return;
  listSeen = key;
  const groups = known.groups;
  const studioHome = groups.find(g => g.name === "") || { conversations: [] };
  const masterAt = (studioHome.conversations.find(c => c.id === known.master) || {}).at;
  const masterCurrent = [layout.main, layout.side].some(i => i && i.kind === "master");
  const out = ['<ul class="rows"><li><button type="button" class="row master" data-master="1" aria-current="' + masterCurrent + '"><span></span><span class="name">Master chat</span><span class="when">' + when(masterAt) + '</span><span class="sub">The whole studio</span></button></li></ul>'];
  // JP's other chats with Artemis, folded under the master chat, with New chat.
  const chats = groups.flatMap(g => g.conversations.filter(c => !(g.name === "" && c.id === known.master)).map(c => ({ ...c, project: g.name, where: g.name ? g.title : "Studio" })))
    .filter(c => !find || (c.title + " " + c.where).toLowerCase().includes(find));
  const chatsOpen = !!find || !isFolded("*chats", true);
  out.push('<div class="section has-new"><button type="button" class="ghead" data-fold="*chats" aria-expanded="' + chatsOpen + '">' + chevron() + '<span class="gname">Other chats with ' + plain(NAME) + '</span><span class="gcount">' + chats.length + "</span></button>" +
    '<button type="button" class="subtle icon-button newchat" data-new="1" aria-label="New chat" title="New chat">' + icon("add", 16) + "</button>" +
    (chatsOpen ? '<ul class="rows">' + chats.map(c => '<li><button type="button" class="row" data-project="' + plain(c.project) + '" data-tab="' + c.id + '" aria-current="' + [layout.main, layout.side].some(i => i && i.kind === "talk" && i.project === c.project && i.tab === c.id) + '">' + dot("chat") + '<span class="name">' + plain(c.title) + '</span><span class="when">' + when(c.at) + '</span><span class="sub">' + plain(c.where) + "</span></button></li>").join("") + "</ul>" : "") + "</div>");
  const portfolio = groups.filter(g => g.place === "Portfolio");
  for (const g of ordered(portfolio.filter(inFocus))) out.push(groupHtml(g.name, g.title, g.sessions, g.done, null, true));
  // The studio's repositories: 1 group, each row naming its repository, apart from his projects (docs/DECISIONS.md:46).
  const studio = groups.filter(g => g.place === "Studio");
  const studioNames = {};
  for (const g of studio) for (const s of g.sessions.concat(g.done)) studioNames[s.id] = g.title;
  out.push(groupHtml("*studio", "Studio", studio.flatMap(g => g.sessions), studio.flatMap(g => g.done), studioNames, false));
  const inactive = portfolio.filter(g => !inFocus(g));
  const inactiveOpen = !!find || !isFolded("*inactive", true);
  out.push('<div class="section"><button type="button" class="ghead" data-fold="*inactive" aria-expanded="' + inactiveOpen + '">' + chevron() + '<span class="gname">Inactive</span><span class="gcount">' + inactive.length + (inactive.length === 1 ? " project" : " projects") + "</span></button>" +
    (inactiveOpen ? inactive.map(g => groupHtml(g.name, g.title + (g.active ? "" : " (parked)"), g.sessions, g.done, null, true)).join("") : "") + "</div>");
  $("list-body").innerHTML = out.join("");
}

function fold(key) {
  // Folds or unfolds 1 group, its Blocked or Finished sessions, the other chats or Inactive; the window keeps it.
  const byDefault = key.startsWith("*chats") || key === "*inactive" || key.endsWith("/blocked") || key.endsWith("/done");
  layout.folded[key] = !isFolded(key, byDefault);
  keep();
  drawList();
}

function itemOf(button) {
  if (button.dataset.master) return { kind: "master" };
  if (button.dataset.session) return { kind: "session", id: button.dataset.session };
  if (button.dataset.tab) return { kind: "talk", project: button.dataset.project, tab: Number(button.dataset.tab) };
  return null;
}

$("list-body").addEventListener("click", async event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.fold != null) { fold(button.dataset.fold); return; }
  if (button.dataset.new) { const reply = await send("/new", { project: "" }); if (reply.ok) { const made = await reply.json(); await loadList(); openMain({ kind: "talk", project: "", tab: made.tab }); } return; }
  if (button.dataset.day) { openDay(button.dataset.day); return; }
  const item = itemOf(button);
  if (!item) return;
  // Ctrl+click opens the conversation beside the one open (VS Code, Open to the Side).
  if (event.ctrlKey || event.metaKey) openSide(item); else openMain(item);
  if (narrow()) $("workbench").classList.remove("list-shown");
});
$("list-body").addEventListener("contextmenu", async event => {
  const button = event.target.closest("button.row");
  const item = button && itemOf(button);
  if (!item) return;
  event.preventDefault();
  const session = item.kind === "session" ? await getJson("/workspace/session?" + new URLSearchParams({ id: item.id })).catch(() => null) : null;
  showMenu(menuFor(item, session, null), { x: event.clientX, y: event.clientY });
});
// Project groups reorder by dragging their heads; the order is kept (docs/WINDOW.md, Made to be arranged).
let dragged = null;
$("list-body").addEventListener("dragstart", event => { const head = event.target.closest("[data-group]"); if (!head) return; dragged = head.dataset.group; head.classList.add("dragging"); event.dataTransfer.effectAllowed = "move"; });
$("list-body").addEventListener("dragover", event => { if (!dragged || !event.target.closest("[data-group]")) return; event.preventDefault(); for (const h of document.querySelectorAll(".drop-above")) h.classList.remove("drop-above"); event.target.closest("[data-group]").classList.add("drop-above"); });
$("list-body").addEventListener("drop", event => {
  const head = event.target.closest("[data-group]");
  if (!dragged || !head) return;
  event.preventDefault();
  const names = ordered(known.groups.filter(g => g.place === "Portfolio" && inFocus(g))).map(g => g.name).filter(n => n !== dragged);
  names.splice(names.indexOf(head.dataset.group), 0, dragged);
  layout.order = names;
  dragged = null;
  keep();
  listSeen = "";
  drawList();
});
$("list-body").addEventListener("dragend", () => { dragged = null; for (const h of document.querySelectorAll(".dragging, .drop-above")) h.classList.remove("dragging", "drop-above"); });
$("find").addEventListener("input", () => drawList());

// The main area of Conversations: 1 conversation, or 2 side by side, each kept with what JP typed while he is elsewhere.
const convs = { main: null, side: null };

function openMain(item) {
  if (layout.side && itemKey(layout.side) === itemKey(item)) layout.side = null;
  layout.main = item;
  layout.focusSide = false;
  keep();
  if (layout.place !== "conversations") showPlace("conversations"); else { drawMain(); drawList(); }
}

function openSide(item) {
  // Open to the side: a 2nd conversation beside the 1st (VS Code, Editor Groups); conversations only.
  if (itemKey(layout.main) === itemKey(item)) return;
  layout.side = item;
  layout.focusSide = true;
  keep();
  if (layout.place !== "conversations") showPlace("conversations"); else { drawMain(); drawList(); }
}

function closeSide(where) {
  if (where === "main" && layout.side) layout.main = layout.side;
  layout.side = null;
  layout.focusSide = false;
  keep();
  drawMain();
  drawList();
}

function drawMain() {
  if (layout.place !== "conversations") return;
  for (const where of ["main", "side"]) {
    const item = layout[where];
    const have = convs[where];
    if (!item) { convs[where] = null; continue; }
    if (!have || itemKey(have.item) !== itemKey(item)) { convs[where] = new Conv(item, where); convs[where].load(); }
    else convs[where].drawActions();
  }
  const shown = [convs.main, convs.side].filter(Boolean);
  $("main").replaceChildren(...shown.map((conv, n) => {
    const group = document.createElement("section");
    group.className = "group" + ((n === 1) === !!layout.focusSide ? " focused" : "");
    const body = document.createElement("div");
    body.className = "group-body";
    body.appendChild(conv.root);
    group.appendChild(body);
    return group;
  }));
  drawPanel();
}

function focusedConv() {
  if (layout.place === "conversations") return (layout.focusSide && convs.side) || convs.main;
  return null;
}

// The master chat panel (docs/WINDOW.md; JP, 2026-12-10, docs/DECISIONS.md:49): docked on the right of every place but Settings, collapsed to a
// slim tab with the count of its questions, or open on the master chat; hidden while the master chat is open in Conversations, so it never repeats it.
let panelConv = null;
const masterShown = () => layout.place === "conversations" && [layout.main, layout.side].some(i => i && i.kind === "master");

function drawPanel() {
  const gone = masterShown() || layout.place === "settings";
  const open = !gone && layout.panelOpen;
  $("panel").classList.toggle("gone", gone);
  $("panel").classList.toggle("open", open);
  $("panel").classList.toggle("slim", !gone && !open);
  $("panel-sash").classList.toggle("gone", !open);
  $("panel-body").hidden = !open;
  $("panel-tab").setAttribute("aria-expanded", String(open));
  if (open && !panelConv) {
    panelConv = new Conv({ kind: "master" }, "panel");
    $("panel-body").appendChild(panelConv.root);
    panelConv.load();
  }
  drawPanelCount();
}

function setPanel(open) {
  layout.panelOpen = open;
  keep();
  drawPanel();
  if (open && panelConv) { panelConv.load(); panelConv.part(".box").focus(); }
}
$("panel-tab").addEventListener("click", () => setPanel(true));

function drawPanelCount() {
  // The slim tab's count of the questions waiting in the master chat (JP, 2026-12-10, docs/DECISIONS.md:50).
  const n = known.questions.length;
  $("panel-count").hidden = !n;
  $("panel-count").textContent = n;
  // The tab's name is its own words, the count's meaning said to a screen reader alone (WCAG 2.5.3, Label in Name).
  $("panel-count-words").textContent = n ? (n === 1 ? " question waits" : " questions wait") : "";
}

// The ... menu of a conversation, and the same menu on a right-click in the list: the rare actions (Nielsen's heuristic 8; WAI-ARIA menu button).
// A session no process runs that stopped or failed, which a resume runs again (issue 193).
const resumableSession = s => s.mark === "stopped" || ["stopped", "failed"].includes(s.state);

function menuFor(item, session, conv) {
  const items = [];
  if (!conv || conv.where === "main") items.push(["Open to the side", () => openSide(item)]);
  if (item.kind === "session") {
    const pinned = layout.pinned.includes(item.id);
    items.push([pinned ? "Unpin" : "Pin to top", () => { layout.pinned = pinned ? layout.pinned.filter(id => id !== item.id) : layout.pinned.concat(item.id); keep(); listSeen = ""; drawList(); }]);
    items.push(["Rename", () => { if (conv) conv.startRename(); else { openMain(item); setTimeout(() => convs.main && convs.main.startRename(), 300); } }]);
    if (session && resumableSession(session)) items.push(["Resume", () => conv ? conv.resume() : send("/sessions/resume", { id: item.id }).then(refreshAll)]);
    items.push(["Archive", () => send("/sessions/archive", { id: item.id, why: "Archived in the window" }).then(refreshAll)]);
    if (session && session.pull) items.push(["Open the pull request", () => window.open(session.pull.url)]);
    if (session && session.repo) for (const n of session.issues || []) items.push(["Open issue #" + n, () => window.open("https://github.com/" + session.repo + "/issues/" + n)]);
    if (session && session.project) items.push(["Show the project", () => showProject(session.project)]);
  } else if (item.kind === "talk") {
    items.push(["Rename", () => { if (conv) conv.startRename(); else { openMain(item); setTimeout(() => convs.main && convs.main.startRename(), 300); } }]);
  }
  return items;
}

function showMenu(items, at) {
  if (!items.length) return;
  const menu = $("menu");
  menu.innerHTML = items.map(([label], n) => '<li role="none"><button type="button" role="menuitem" data-n="' + n + '">' + plain(label) + "</button></li>").join("");
  for (const button of menu.querySelectorAll("button")) button.addEventListener("click", () => { hideMenu(); items[Number(button.dataset.n)][1](); });
  menu.hidden = false;
  const box = at instanceof Element ? at.getBoundingClientRect() : { left: at.x, bottom: at.y, right: at.x };
  const width = menu.offsetWidth, height = menu.offsetHeight;
  menu.style.left = Math.max(4, Math.min(window.innerWidth - width - 4, at instanceof Element ? box.right - width : box.left)) + "px";
  menu.style.top = Math.max(4, Math.min(window.innerHeight - height - 4, box.bottom + 4)) + "px";
  if (at instanceof Element) { at.setAttribute("aria-expanded", "true"); menu.opener = at; }
  menu.querySelector("button").focus();
}

function hideMenu() {
  const menu = $("menu");
  if (menu.hidden) return;
  menu.hidden = true;
  if (menu.opener) { menu.opener.setAttribute("aria-expanded", "false"); menu.opener = null; }
}
document.addEventListener("click", event => { if (!event.target.closest("#menu")) hideMenu(); });

// The page places (docs/WINDOW.md): Portfolio, Studio, Report and Settings, each owning the main area; a page below the top one has a breadcrumb
// back (Fluent 2, Breadcrumb) and Alt+Left.
function setPage(crumbs, body) {
  const bar = crumbs.length > 1 ? '<div class="pagebar"><button type="button" class="subtle icon-button back" aria-label="Back (Alt+Left)" title="Back (Alt+Left)">&larr;</button><nav class="crumbs" aria-label="Breadcrumb">' +
    crumbs.map(([label], n) => n === crumbs.length - 1 ? '<span class="crumb here" aria-current="page">' + plain(label) + "</span>" : '<button type="button" class="crumb" data-crumb="' + n + '">' + plain(label) + '</button><span class="crumb-sep" aria-hidden="true">&rsaquo;</span>').join("") + "</nav></div>" : "";
  $("main").innerHTML = '<section class="group focused">' + bar + '<div class="group-body"><div class="pane"><div class="scroll" tabindex="0" role="region" aria-label="' + plain(crumbs[crumbs.length - 1][0]) + '"><div class="page-body">' + body + "</div></div></div></div></section>";
  for (const button of $("main").querySelectorAll("[data-crumb]")) button.addEventListener("click", crumbs[Number(button.dataset.crumb)][1]);
  const back = $("main").querySelector(".back");
  if (back) back.addEventListener("click", crumbs[crumbs.length - 2][1]);
}

function goBack() {
  // Alt+Left: from a project's page back to its place's top page.
  if (layout.place === "portfolio" && layout.portfolioPage) { layout.portfolioPage = null; keep(); drawPortfolio(); }
  else if (layout.place === "studio" && layout.studioPage) { layout.studioPage = null; keep(); drawStudio(); }
}

function showProject(name) {
  // A project's page in its place: Studio for the studio's repositories, Portfolio for the rest (docs/DECISIONS.md:46).
  const group = known.groups.find(g => g.name === name || g.title === name);
  if (group && group.place === "Studio") { layout.studioPage = group.name; layout.place = "studio"; }
  else { layout.portfolioPage = name; layout.place = "portfolio"; }
  keep();
  showPlace(layout.place);
}

const readAt = at => '<p class="read-at">' + (at ? "GitHub read at " + clock(at) + ". It is read again in the background." : "GitHub is being read for the first time; this page fills in when it is.") + "</p>";
const plural = (n, one, many) => n + " " + (n === 1 ? one : many);
// What a fact says while GitHub has not given it: not read yet, or never, for a project with no repository on GitHub.
const unread = p => p.slug ? "GitHub not read yet" : "No repository on GitHub";

// A card's facts: JP picks 4 of them with Customize cards (docs/WINDOW.md, Made to be arranged).
const FACTS = {
  state: ["State", p => dot(p.active ? (p.working ? "running" : "idle") : "idle") + " " + (p.active ? (p.working || (p.progress && p.progress.length) ? "Active" : "Active, nothing in progress") : "Parked")],
  progress: ["Group in progress", p => p.progress == null ? unread(p) : p.progress.length ? plain("In progress: #" + p.progress[0].number + " " + p.progress[0].title) : "Nothing in progress"],
  sessions: ["Sessions", p => p.working + p.blocked ? plural(p.working + p.blocked, "session", "sessions") + ": " + p.working + " working, " + p.blocked + " blocked" : "No session running"],
  decisions: ["Waiting for your decision", p => p.decisions == null ? unread(p) : p.decisions ? plural(p.decisions, "issue waits", "issues wait") + " for your decision" : "Nothing waits for your decision"],
  merged: ["Last merge", p => p.merged ? plain("Last merge " + ago(p.merged.at)) : p.here === false ? "Not on this computer" : "No merge in the checkout here"],
  pulls: ["Open pull requests", p => p.pulls == null ? unread(p) : plural(p.pulls.length, "open pull request", "open pull requests")],
  ready: ["Ready issues", p => p.ready == null ? unread(p) : plural(p.ready, "issue", "issues") + " Ready"],
  check: ["Checks", p => p.check ? "Checks " + ({ success: "pass", failure: "fail" }[p.check.conclusion] || plain(p.check.status || "")) + " on working" : "No checks run on working"],
};
const inFocusCard = p => p.active || p.working + p.blocked > 0 || layout.focus.includes(p.name);

async function drawPortfolio() {
  if (layout.portfolioPage) return drawProject(layout.portfolioPage, "portfolio");
  if (!$("main").querySelector(".pgrid")) setPage([["Portfolio"]], '<p class="note">Reading the records.</p>');
  let data;
  try { data = await getJson("/portfolio"); } catch (error) { setPage([["Portfolio"]], '<p class="failed">' + plain(error.message) + "</p>"); return; }
  if (layout.place !== "portfolio" || layout.portfolioPage) return;
  const card = p => '<button type="button" class="pcard' + (p.active ? "" : " parked") + '" data-project="' + plain(p.name) + '"><header><h3>' + plain(p.name) + '</h3><span class="kind">' + plain(p.type) + "</span></header>" +
    layout.cardFacts.slice(0, 4).map(f => '<p class="line' + (f === "decisions" && p.decisions ? " warn" : "") + '">' + FACTS[f][1](p) + "</p>").join("") + "</button>";
  const focus = data.projects.filter(inFocusCard), rest = data.projects.filter(p => !inFocusCard(p));
  setPage([["Portfolio"]], '<div class="page-head"><h1>Portfolio</h1><span class="grow"></span><button type="button" class="subtle icon-button" id="portfolio-more" aria-haspopup="menu" aria-label="More actions" title="More actions">' + icon("more", 20) + "</button></div>" +
    '<p class="note">Your games, apps and tools.</p>' + readAt(data.read_at) +
    "<h2>In focus</h2>" + (focus.length ? '<div class="pgrid">' + focus.map(card).join("") + "</div>" : '<p class="note">No project is in focus: none has a session running, and none is pinned with Focus.</p>') +
    "<h2>Inactive</h2>" + '<div class="pgrid">' + rest.map(card).join("") + '<button type="button" class="pcard add" id="add-project">' + icon("add", 20) + " Add a project</button></div>");
  for (const button of $("main").querySelectorAll(".pcard[data-project]")) button.addEventListener("click", () => { layout.portfolioPage = button.dataset.project; keep(); drawPortfolio(); });
  $("add-project").addEventListener("click", addProject);
  $("portfolio-more").addEventListener("click", event => { event.stopPropagation(); showMenu([["Customize cards", customizeCards]], event.currentTarget); });
}

function customizeCards() {
  // Picks which 4 facts each card shows; the window keeps the choice.
  const box = document.createElement("div");
  box.className = "dialog";
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-label", "Customize cards");
  box.innerHTML = "<h2>Customize cards</h2><p class=\"note\">Pick up to 4 facts each card shows.</p>" + Object.entries(FACTS).map(([key, [label]]) => '<label><input type="checkbox" value="' + key + '"' + (layout.cardFacts.includes(key) ? " checked" : "") + ">" + label + "</label>").join("") +
    '<p><button type="button" class="primary done">Done</button> <span class="note" role="status"></span></p>';
  document.body.appendChild(box);
  const boxes = [...box.querySelectorAll("input")];
  const limit = () => { const picked = boxes.filter(b => b.checked); for (const b of boxes) b.disabled = !b.checked && picked.length >= 4; };
  for (const b of boxes) b.addEventListener("change", limit);
  limit();
  boxes[0].focus();
  const close = () => { layout.cardFacts = boxes.filter(b => b.checked).map(b => b.value); if (!layout.cardFacts.length) layout.cardFacts = DEFAULTS.cardFacts.slice(); keep(); box.remove(); drawPortfolio(); };
  box.querySelector(".done").addEventListener("click", close);
  box.addEventListener("keydown", event => { if (event.key === "Escape") { event.stopPropagation(); close(); } });
}

function addProject() {
  const box = document.createElement("div");
  box.className = "dialog";
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-label", "Add a project");
  box.innerHTML = '<h2>Add a project</h2><form class="fields"><label>Its folder\'s name<input class="add-name" autocomplete="off"></label><p><button class="primary">Add</button> <button type="button" class="subtle cancel">Cancel</button></p><p class="note add-status" role="status"></p></form>';
  document.body.appendChild(box);
  box.querySelector(".add-name").focus();
  box.querySelector(".cancel").addEventListener("click", () => box.remove());
  box.addEventListener("keydown", event => { if (event.key === "Escape") { event.stopPropagation(); box.remove(); } });
  box.querySelector("form").addEventListener("submit", async event => {
    event.preventDefault();
    const name = box.querySelector(".add-name").value.trim();
    if (name) changeProject("add", name, box.querySelector(".add-status"));
  });
}

async function changeProject(action, name, status) {
  // 1 change to the project list at JP's word (issue 16): a pull request into StudioOperations made by a session Artemis starts, or its issue queued.
  status.textContent = "Sending.";
  const reply = await send("/projects/change", { action, name });
  if (!reply.ok) { status.textContent = await reply.text(); return; }
  const done = await reply.json();
  status.textContent = done.queued ? "Issue #" + done.issue + " of " + done.repo + " waits in the Ready queue: a group there is in progress, and its session starts once that group merges."
    : "Issue #" + done.issue + " of " + done.repo + " is open, and the session " + done.session + " makes its pull request.";
}

async function drawProject(name, place) {
  // 1 project's page inside its place: facts no other view shows; its sessions as 1 line into Conversations (docs/WINDOW.md, Portfolio).
  const top = place === "studio" ? "Studio" : "Portfolio";
  const back = () => { if (place === "studio") layout.studioPage = null; else layout.portfolioPage = null; keep(); showPlace(place); };
  if (!$("main").querySelector(".facts")) setPage([[top, back], [name]], '<p class="note">Reading the records.</p>');
  const reply = await fetch("/place/project?" + new URLSearchParams({ name }));
  if (layout.place !== place || (place === "studio" ? layout.studioPage : layout.portfolioPage) !== name) return;
  if (!reply.ok) { setPage([[top, back], [name]], "<p>" + plain(await reply.text()) + "</p>"); return; }
  const p = await reply.json();
  const focused = layout.focus.includes(p.name);
  const fact = (label, value, detail) => '<div class="fact"><dt>' + label + "</dt><dd><span>" + value + '</span><span class="fs">' + (detail || "") + "</span></dd></div>";
  const pulls = p.pulls == null ? unread(p) : p.pulls.length ? "<ul>" + p.pulls.slice(0, 5).map(one => '<li><a href="' + plain(one.url) + '" target="_blank" rel="noopener">' + plain(one.title) + "</a>" + (one.isDraft ? ' <span class="note">draft</span>' : "") + "</li>").join("") + "</ul>" : "None open";
  const body = '<div class="page-head"><h1>' + plain(p.name) + "</h1>" + (p.type ? '<span class="chip">' + plain(p.type) + "</span>" : "") + (p.here === false ? '<span class="chip">Not on this computer</span>' : "") + '<span class="chip">' + dot(p.working ? "running" : "idle") + " " + (p.active ? "Active" : "Parked") + "</span>" +
    '<span class="grow"></span>' + (place === "portfolio" ? '<button type="button" id="focus-toggle" aria-pressed="' + focused + '">' + icon("pin", 16) + (focused ? " Focused" : " Focus") + "</button>" : "") +
    '<button type="button" class="subtle icon-button" id="project-more" aria-haspopup="menu" aria-label="More actions" title="More actions">' + icon("more", 20) + "</button></div>" +
    (p.description ? '<p class="note description">' + plain(p.description) + "</p>" : "") + readAt(p.read_at) +
    '<dl class="facts">' +
    fact("In progress", p.progress == null ? unread(p) : p.progress.length ? p.progress.map(one => plain("#" + one.number + " " + one.title)).join("<br>") : "No group in progress") +
    fact("Ready", p.ready == null ? unread(p) : plural(p.ready, "issue", "issues") + " decided \"do\" wait to start") +
    fact("Waiting for your decision", p.decisions == null ? unread(p) : p.decisions ? plural(p.decisions, "issue is", "issues are") + " assigned to you" : "Nothing waits for you", p.slug ? '<a href="https://github.com/' + plain(p.slug) + '/issues" target="_blank" rel="noopener">Its issues on GitHub &#x2197;</a>' : "") +
    fact("Sessions", p.sessions ? plural(p.sessions, "session", "sessions") + ": " + p.working + " working, " + p.blocked + " blocked, " + (p.sessions - p.working - p.blocked) + " finished" : "No session", p.sessions ? '<button type="button" class="linkish" id="to-sessions">Open in Conversations &#x2197;</button>' : "") +
    fact("Open pull requests", pulls) +
    fact("Last merge", p.merged ? plain(p.merged.title) : p.here === false ? "Not on this computer" : "No merge in the checkout here", p.merged ? plain(ago(p.merged.at)) + ", from the checkout on this computer" : p.here === false ? "No checkout of it is in your project folders; Settings names them." : "") +
    fact("Last release", p.release ? plain(p.release.tagName) : "No release yet", p.release ? plain(new Date(p.release.publishedAt).toLocaleDateString("en-US", { month: "long", day: "numeric" })) : "") +
    fact("Morning report", p.report ? '<details class="steps"><summary>Its part of the newest morning report</summary>' + p.report + "</details>" : "The morning report has no part for it yet") +
    "</dl>";
  setPage([[top, back], [p.name]], body);
  const toggle = $("focus-toggle");
  if (toggle) toggle.addEventListener("click", () => { layout.focus = focused ? layout.focus.filter(n => n !== p.name) : layout.focus.concat(p.name); keep(); listSeen = ""; drawProject(name, place); });
  const sessions = $("to-sessions");
  if (sessions) sessions.addEventListener("click", () => {
    // Conversations with the project's group unfolded.
    const key = place === "studio" ? "*studio" : p.name;
    layout.folded[key] = false;
    if (place !== "studio" && !layout.focus.includes(p.name) && !p.working && !p.blocked) layout.folded["*inactive"] = false;
    keep();
    listSeen = "";
    showPlace("conversations");
  });
  $("project-more").addEventListener("click", event => {
    event.stopPropagation();
    const status = document.createElement("p");
    const act = action => () => { $("main").querySelector(".page-body").appendChild(status); status.className = "note"; status.setAttribute("role", "status"); changeProject(action, p.name, status); };
    showMenu([[p.active ? "Park" : "Make active", act(p.active ? "park" : "activate")], ["Remove", act("remove")]], event.currentTarget);
  });
}

async function drawStudio() {
  // The Studio: the studio's own repositories, apart from JP's portfolio; Overview and Usage and cost (Fluent 2, TabList) (docs/WINDOW.md, Studio).
  if (layout.studioPage) return drawProject(layout.studioPage, "studio");
  const pivot = '<div class="pivot" role="tablist" aria-label="Studio pages">' + [["overview", "Overview"], ["usage", "Usage and cost"]].map(([key, label]) => '<button type="button" role="tab" class="pv" data-tab="' + key + '" aria-selected="' + (layout.studioTab === key) + '">' + label + "</button>").join("") + "</div>";
  const head = '<div class="org"><h1>Studio</h1><p class="note">The repositories that run the studio, apart from your portfolio.</p></div>' + pivot;
  const wire = () => { for (const tab of $("main").querySelectorAll(".pv")) tab.addEventListener("click", () => { layout.studioTab = tab.dataset.tab; keep(); drawStudio(); }); };
  if (!$("main").querySelector(".pivot")) { setPage([["Studio"]], head + '<p class="note">Reading the records.</p>'); wire(); }
  if (layout.studioTab === "usage") {
    const a = await getJson("/activity");
    if (layout.place !== "studio" || layout.studioTab !== "usage") return;
    setPage([["Studio"]], head + '<h2>Cost by day</h2><table class="grid"><thead><tr><th scope="col">Day</th><th scope="col">Runs</th><th scope="col">US dollars</th></tr></thead><tbody>' +
      a.days.map(d => "<tr><td>" + plain(d.day) + "</td><td>" + d.runs + "</td><td>" + d.cost_usd.toFixed(2) + "</td></tr>").join("") + "</tbody></table>" +
      '<h2>Runs</h2><table class="grid"><thead><tr><th scope="col">When</th><th scope="col">Kind</th><th scope="col">Seconds</th><th scope="col">Turns</th><th scope="col">US dollars</th><th scope="col">Result</th></tr></thead><tbody>' +
      (a.runs.map(r => "<tr><td>" + plain(r.at.replace("T", " ").slice(0, 19)) + "</td><td>" + plain(r.kind) + "</td><td>" + (r.seconds ?? "") + "</td><td>" + (r.turns ?? "") + "</td><td>" + (r.cost_usd == null ? "" : r.cost_usd.toFixed(2)) + "</td><td" + (r.error ? ' class="failed">' + plain(r.error) : ">done") + "</td></tr>").join("") || '<tr><td colspan="6">No run is recorded yet.</td></tr>') + "</tbody></table>");
    wire();
    return;
  }
  const s = await getJson("/studio");
  if (layout.place !== "studio" || layout.studioPage || layout.studioTab !== "overview") return;
  const repos = s.repositories;
  const failing = repos.filter(r => r.check && r.check.conclusion === "failure").length;
  const pulls = repos.reduce((n, r) => n + (r.pulls ? r.pulls.length : 0), 0);
  const tile = (figure, label, tone) => '<div class="tile' + (tone ? " " + tone : "") + '"><span class="figure">' + figure + '</span><span class="label">' + label + "</span></div>";
  const tiles = '<div class="tiles">' + tile(repos.filter(r => r.active).length + " of " + repos.length, "Repositories active") +
    tile(repos.reduce((n, r) => n + r.working, 0), "Sessions working in the studio", "green") + tile(failing, failing === 1 ? "Check failing" : "Checks failing", failing ? "red" : "") + tile(pulls, "Open pull requests") + "</div>";
  const rows = repos.map(r => '<tr class="link" data-repo="' + plain(r.name) + '" tabindex="0"><th scope="row">' + dot(r.working ? "running" : "idle") + " " + plain(r.name) + "</th><td>" + (r.active ? "Active" : "Parked") + "</td><td>" + r.working + "</td><td>" + r.blocked + "</td><td>" + (r.merged ? plain(when(r.merged.at)) : "") + "</td><td>" + (r.release ? plain(r.release.tagName) : "") + "</td></tr>").join("");
  const lately = s.lately.length ? s.lately.map(e => '<p class="event"><span class="at">' + plain(when(e.at)) + "</span>" + plain(e.event) + "</p>").join("") : '<p class="note">No event in the studio yet.</p>';
  setPage([["Studio"]], head + readAt(s.read_at) + tiles + '<div class="columns"><div><h2>Repositories</h2><table class="grid"><thead><tr><th scope="col">Repository</th><th scope="col">State</th><th scope="col">Working</th><th scope="col">Blocked</th><th scope="col">Merged</th><th scope="col">Release</th></tr></thead><tbody>' + rows + "</tbody></table></div><div><h2>Lately</h2>" + lately + "</div></div>");
  wire();
  for (const row of $("main").querySelectorAll("tr[data-repo]")) {
    const open = () => { layout.studioPage = row.dataset.repo; keep(); drawStudio(); };
    row.addEventListener("click", open);
    row.addEventListener("keydown", event => { if (event.key === "Enter") open(); });
  }
}

// The Report: the days kept as a short list beside 1 day's report, each project a section opening with its summary line (docs/WINDOW.md, Report).
let reportDays = [];
// Today's date on this computer, as an ISO date.
const localDay = () => { const d = new Date(); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); };

function drawReportList() {
  $("list-body").innerHTML = '<h2 class="list-head">Morning reports</h2><ul class="rows">' + (reportDays.length ? reportDays : [""]).map(day => '<li><button type="button" class="row" data-day="' + plain(day) + '" aria-current="' + ((layout.reportDay || reportDays[0] || "") === day) + '"><span></span><span class="name">' + (day ? new Date(day + "T12:00:00").toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" }) : "The newest report") + '</span><span class="when">' + (day && day === localDay() ? "today" : "") + "</span></button></li>").join("") + "</ul>";
}

function openDay(day) {
  layout.reportDay = day || null;
  keep();
  drawReport();
  if (narrow()) $("workbench").classList.remove("list-shown");
}

async function drawReport() {
  const r = await getJson("/report?" + new URLSearchParams({ day: layout.reportDay || "" }));
  if (layout.place !== "report") return;
  reportDays = r.days;
  drawReportList();
  // Each project's section opens with its summary line, counted from its lines; its details fold; the first is open.
  const holder = document.createElement("div");
  holder.innerHTML = r.html;
  const sections = [];
  let current = null;
  for (const node of [...holder.childNodes]) {
    if (node.nodeName === "H1") { current = { title: node.textContent, nodes: [] }; sections.push(current); continue; }
    if (!current) { current = { title: "", nodes: [] }; sections.push(current); }
    current.nodes.push(node);
  }
  const shown = sections.filter(one => one.title && !/^morning report$/i.test(one.title.trim()));
  // Each line of a section as report.py writes it, "**Label:** what it says (its record)", read once.
  const linesOf = one => one.nodes.flatMap(n => n.querySelectorAll ? [...n.querySelectorAll("li")] : []).map(li => {
    const strong = li.querySelector("strong"), label = strong ? strong.textContent.replace(/:$/, "").trim() : "";
    const text = li.textContent.trim(), rest = strong ? text.slice(strong.textContent.length).trim() : text;
    return { label, rest, text };
  });
  // 1 short line per project, as draft 4 draws it ("3 merged; 2 blocked"): the lines that say something changed or needs you, counted by kind.
  const COUNTED = [["Merged", "merged", /^no pull request/], ["Running", "running", /^nothing/], ["Blocked", "blocked", /^nothing/], ["Found", "found", /^no problem/], ["Drift", "drifted", /^none/]];
  const summary = lines => {
    const said = COUNTED.map(([label, word, none]) => [lines.filter(line => line.label === label && !none.test(line.rest) && !/could not be read/.test(line.rest)).length, word]).filter(([n]) => n).map(([n, word]) => n + " " + word);
    return said.join("; ") || "Nothing new";
  };
  // A line in plain words: a merge by its pull request's title; any other line by its label and its first clause, the whole of it in its tooltip.
  const plainLine = line => {
    const title = line.label === "Merged" && /"(.+?)"/.exec(line.rest);
    if (title) return '<li title="' + plain(line.text) + '">' + plain(title[1]) + "</li>";
    const first = line.rest.split(/; | \(/)[0].replace(/[.:]$/, "");
    return '<li title="' + plain(line.text) + '">' + (line.label ? "<strong>" + plain(line.label) + ":</strong> " : "") + inWords(first.length > 160 ? first.slice(0, 159) + "…" : first) + "</li>";
  };
  const built = /Built at (\S+)/.exec(holder.textContent);
  const written = built ? "The morning report, written at " + clock(built[1]) : "The morning report";
  const day = r.day ? new Date(r.day + "T12:00:00").toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" }) : "No report yet";
  const body = "<h1>" + plain(day) + '</h1><p class="note">' + plain(written) + "</p>" + (shown.length ? shown.map((one, n) => {
    const lines = linesOf(one);
    return '<details class="rsec"' + (n === 0 ? " open" : "") + '><summary><span class="rhead">' + chevron() + plain(one.title) + '</span><span class="rsum">' + plain(summary(lines)) + '</span></summary><ul class="rbody">' + lines.map(plainLine).join("") + "</ul></details>";
  }).join("") : r.html);
  setPage([["Report"]], body);
}

async function drawSettings() {
  // Settings: the model and effort of Artemis's own runs, the side the list sits on, and Reset layout.
  setPage([["Settings"]], '<h1>Settings</h1><form class="settings-form fields" id="settings-form"><h2>The model of ' + plain(NAME) + "'s own runs</h2>" +
    '<label>Model<select id="model" name="model"><option value="">The default of your plan</option></select></label><label>Or another model, by its exact name<input id="model-other" name="model_other" type="text" autocomplete="off"></label>' +
    '<label>Effort<select id="effort" name="effort"><option value="">The default of the model</option></select></label><p><button class="primary">Save</button> <span class="note" id="saved" role="status"></span></p></form>' +
    // The GitHub sign-in (issue 177) fills its own section, ahead of the folders, as the folders are found by the accounts it links.
    '<section id="settings-github"></section>' +
    '<h2>Project folders</h2><form class="fields" id="folders-form"><p class="note">' + plain(NAME) + " reads your projects from your own git checkouts in these folders; it keeps no copy of them. A project of yours on GitHub with no checkout here shows as not on this computer.</p>" +
    '<label>1 folder a line, by its full path<textarea id="folders" name="folders" rows="5" spellcheck="false"></textarea></label><p class="note" id="folders-how"></p>' +
    '<p><button class="primary">Save</button> <button type="button" id="folders-find">Find again</button> <span class="note" id="folders-saved" role="status"></span></p></form>' +
    '<h2>Layout</h2><div class="fields"><label>The list sits on the<select id="list-side"><option value="left">left</option><option value="right">right</option></select></label>' +
    '<p><button type="button" id="reset-layout">Reset layout</button> <span class="note">The master chat alone in Conversations, every width, fold and pin back to its start.</span></p></div>');
  const s = await getJson("/settings");
  for (const m of s.choices.models) $("model").add(new Option(m.name + " (" + m.id + ")", m.id));
  for (const e of s.choices.efforts) $("effort").add(new Option(e, e));
  const listed = [...$("model").options].some(option => option.value === s.model);
  $("model").value = listed ? s.model : "";
  $("model-other").value = listed ? "" : s.model;
  $("effort").value = s.effort;
  $("list-side").value = layout.listRight ? "right" : "left";
  $("list-side").addEventListener("change", () => { layout.listRight = $("list-side").value === "right"; keep(); applyLayout(); });
  $("reset-layout").addEventListener("click", resetLayout);
  const showFolders = held => {
    $("folders").value = held.folders.join("\n");
    $("folders-how").textContent = !held.at ? "Not found yet: Find again looks for them." : (held.found ? "Found from your checkouts of " : "Chosen by you; your projects are those of ") + (held.owners.join(", ") || "no GitHub account yet") + ".";
  };
  getJson("/folders").then(showFolders).catch(error => { $("folders-saved").textContent = error.message; });
  $("folders-form").addEventListener("submit", async event => {
    event.preventDefault();
    const reply = await send("/folders", { folders: $("folders").value });
    if (!reply.ok) { $("folders-saved").textContent = await reply.text(); return; }
    showFolders(await reply.json());
    $("folders-saved").textContent = "Saved.";
    listSeen = "";
    loadList();
  });
  $("folders-find").addEventListener("click", async () => {
    $("folders-saved").textContent = "Looking for your checkouts.";
    const reply = await send("/folders/find");
    if (!reply.ok) { $("folders-saved").textContent = await reply.text(); return; }
    showFolders(await reply.json());
    $("folders-saved").textContent = "Found again.";
    listSeen = "";
    loadList();
  });
  $("settings-form").addEventListener("submit", async event => {
    event.preventDefault();
    const fields = Object.fromEntries(new FormData(event.target));
    fields.model = (fields.model_other || "").trim() || fields.model;
    delete fields.model_other;
    const reply = await send("/settings", fields);
    $("saved").textContent = await reply.text();
  });
}

// Everything updates itself as it happens (JP, 2026-12-10, docs/DECISIONS.md:40): the event stream says what changed, and only that is read again.
let refreshing = null;
const REFRESH_WAIT = 10000;
function refreshAll() {
  if (refreshing) { refreshing.again = true; return refreshing.done; }
  refreshing = { again: false };
  refreshing.done = (async () => {
    do {
      refreshing.again = false;
      await loadList();
      const shown = layout.place === "conversations" ? [convs.main, convs.side] : [];
      // A read that hangs holds no later refresh past REFRESH_WAIT: the read still lands, and only the newest drawn counts (Conv.load).
      await Promise.all(shown.concat(layout.panelOpen ? [panelConv] : []).filter(Boolean).map(conv => Promise.race([conv.load().catch(() => {}), new Promise(done => setTimeout(done, REFRESH_WAIT))])));
    } while (refreshing.again);
    refreshing = null;
  })();
  return refreshing.done;
}

let seen = "", marksSeen = "", placesSeen;
function onPulse(p) {
  // A service of another version than the page was loaded from means a new version installed: the page loads itself again (#131).
  if (p.version && VERSION && p.version !== VERSION) { location.reload(); return; }
  setStatus(p);
  const key = [p.working, p.turns, p.questions].join("|");
  const marks = JSON.stringify(p.sessions || []);
  if (key !== seen || marks !== marksSeen) { seen = key; marksSeen = marks; refreshAll(); }
  else if (p.working && p.partial_html) {
    // The answer as it is written comes straight from the stream.
    for (const writing of document.querySelectorAll(".writing")) {
      const scroll = writing.closest(".scroll");
      const stay = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;
      writing.innerHTML = p.partial_html;
      writing.classList.remove("wait");
      if (stay) scroll.scrollTop = scroll.scrollHeight;
    }
  }
  // A new read of GitHub redraws the place that shows it.
  if (placesSeen !== undefined && p.places !== placesSeen && (layout.place === "portfolio" || layout.place === "studio")) showPlace(layout.place);
  placesSeen = p.places;
}

function listen() {
  const stream = new EventSource("/events");
  stream.onmessage = event => onPulse(JSON.parse(event.data));
  stream.onerror = () => { $("status-live").classList.add("down"); $("live-text").textContent = NAME + " is not answering: the service is not running."; seen = ""; };
}
// The list's times are read again every 30 seconds as well, so nothing goes stale while the event stream is down.
setInterval(() => { listSeen = ""; loadList(); }, 30000);

// The command palette (VS Code, Command Palette): 1 box that reaches every place, conversation, project and command by typing.
let paletteItems = [], paletteAt = 0;
function paletteEntries() {
  const entries = [["Conversations", "Place", () => showPlace("conversations")], ["Portfolio", "Place", () => { layout.portfolioPage = null; showPlace("portfolio"); }],
    ["Studio", "Place", () => { layout.studioPage = null; showPlace("studio"); }], ["Report", "Place", () => showPlace("report")], ["Settings", "Place", () => showPlace("settings")],
    ["Master chat", "Conversation", () => openMain({ kind: "master" })]];
  for (const g of known.groups) {
    for (const c of g.conversations) if (!(g.name === "" && c.id === known.master)) entries.push([c.title, "Chat", () => openMain({ kind: "talk", project: g.name, tab: c.id })]);
    for (const s of g.sessions.concat(g.done)) entries.push([s.title, "Session", () => openMain({ kind: "session", id: s.id })]);
    if (g.name) entries.push([g.title, g.place === "Studio" ? "Studio" : "Project", () => showProject(g.name)]);
  }
  entries.push(["Toggle the list", "Ctrl+B", toggleList], ["Toggle the master chat panel", "Ctrl+Alt+B", () => setPanel(!layout.panelOpen)],
    [layout.listRight ? "Move the list to the left" : "Move the list to the right", "Command", () => { layout.listRight = !layout.listRight; keep(); applyLayout(); }],
    ["New chat", "Command", async () => { const reply = await send("/new", { project: "" }); if (reply.ok) { const made = await reply.json(); await loadList(); openMain({ kind: "talk", project: "", tab: made.tab }); } }],
    ["Close the side", "Ctrl+W", () => closeSide("side")], ["Customize cards", "Command", () => { showPlace("portfolio"); customizeCards(); }], ["Reset layout", "Command", resetLayout]);
  return entries;
}

function drawPalette() {
  const words = $("palette-input").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  paletteItems = paletteEntries().filter(([label, kind]) => words.every(w => (label + " " + kind).toLowerCase().includes(w))).slice(0, 50);
  paletteAt = Math.min(paletteAt, Math.max(0, paletteItems.length - 1));
  $("palette-list").innerHTML = paletteItems.map(([label, kind], n) => '<li role="option" id="palette-' + n + '" data-n="' + n + '" aria-selected="' + (n === paletteAt) + '"><span>' + plain(label) + '</span><span class="kind">' + plain(kind) + "</span></li>").join("");
  $("palette-input").setAttribute("aria-activedescendant", paletteItems.length ? "palette-" + paletteAt : "");
}

function openPalette() {
  $("palette").hidden = false;
  $("palette-input").value = "";
  paletteAt = 0;
  drawPalette();
  $("palette-input").focus();
}
function closePalette() { $("palette").hidden = true; }
function runPalette(n) { const found = paletteItems[n]; closePalette(); if (found) found[2](); }
$("palette-input").addEventListener("input", () => { paletteAt = 0; drawPalette(); });
$("palette-input").addEventListener("keydown", event => {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); paletteAt = (paletteAt + (event.key === "ArrowDown" ? 1 : -1) + paletteItems.length) % Math.max(1, paletteItems.length); drawPalette(); }
  else if (event.key === "Enter") { event.preventDefault(); runPalette(paletteAt); }
});
$("palette-list").addEventListener("click", event => { const li = event.target.closest("li"); if (li) runPalette(Number(li.dataset.n)); });
$("palette").addEventListener("click", event => { if (event.target === $("palette")) closePalette(); });
$("status-palette").addEventListener("click", openPalette);

function toggleList() {
  // Ctrl+B hides and shows the list; in a narrow window it lies over the main area while shown.
  if (narrow()) { $("workbench").classList.toggle("list-shown"); return; }
  layout.listHidden = !layout.listHidden;
  keep();
  applyLayout();
}

const convFrom = target => [convs.main, convs.side, panelConv].find(conv => conv && conv.root.contains(target));
document.addEventListener("keydown", event => {
  const ctrl = event.ctrlKey || event.metaKey;
  if (ctrl && !event.altKey && event.key.toLowerCase() === "k") { event.preventDefault(); $("palette").hidden ? openPalette() : closePalette(); return; }
  if (ctrl && event.altKey && event.key.toLowerCase() === "b") { event.preventDefault(); setPanel(!layout.panelOpen); return; }
  if (ctrl && !event.altKey && event.key.toLowerCase() === "b") { event.preventDefault(); toggleList(); return; }
  if (ctrl && ["1", "2", "3", "4"].includes(event.key)) { event.preventDefault(); showPlace(["conversations", "portfolio", "studio", "report"][Number(event.key) - 1]); return; }
  if (ctrl && event.key.toLowerCase() === "w" && layout.side) { event.preventDefault(); closeSide(layout.focusSide ? "side" : "main"); return; }
  if (event.altKey && event.key === "ArrowLeft") { event.preventDefault(); goBack(); return; }
  if (event.key !== "Escape") return;
  // Escape closes what is open over the window first; in a conversation it stops what is being written, and again takes back JP's last message (#136).
  if (!$("palette").hidden) { closePalette(); return; }
  if (!$("menu").hidden) { hideMenu(); return; }
  if (narrow() && $("workbench").classList.contains("list-shown")) { $("workbench").classList.remove("list-shown"); return; }
  const conv = convFrom(event.target) || (event.target === document.body ? focusedConv() : null);
  if (!conv) return;
  if (!conv.part(".rename").hidden) { conv.endRename(); return; }
  if (event.target.classList.contains("words")) return;
  event.preventDefault();
  if (conv.working) conv.stop(); else conv.takeBack();
});

// A file dropped on the window puts its full path in the message box; a pasted picture is saved to the work folder and its path put in the message (#113).
function targetBox() {
  const conv = convFrom(document.activeElement) || focusedConv() || (layout.panelOpen ? panelConv : null);
  return conv ? conv.part(".box") : null;
}
function addPath(path) {
  const box = targetBox();
  if (!box) return;
  const start = box.selectionStart, end = box.selectionEnd, before = box.value.slice(0, start), after = box.value.slice(end);
  const piece = (before && !/\s$/.test(before) ? " " : "") + '"' + path + '"' + (after && !/^\s/.test(after) ? " " : "");
  box.value = before + piece + after;
  box.selectionStart = box.selectionEnd = (before + piece).length;
  box.dispatchEvent(new Event("input"));
  box.focus();
}
async function upload(picture) {
  const reply = await fetch("/paste", { method: "POST", headers: { "Content-Type": picture.type }, body: picture });
  const text = await reply.text();
  if (reply.ok) addPath(text); else $("live-text").textContent = text;
}
document.addEventListener("dragover", event => { if (dragged) return; event.preventDefault(); event.dataTransfer.dropEffect = "copy"; });
document.addEventListener("drop", event => {
  if (dragged) return;
  event.preventDefault();
  if (!targetBox()) showPlace("conversations");
  for (const file of event.dataTransfer.files) {
    const path = window.shell && window.shell.pathOf ? window.shell.pathOf(file) : "";
    if (path) addPath(path); else if (file.type.startsWith("image/")) upload(file);
  }
});
document.addEventListener("paste", event => {
  const pictures = [...event.clipboardData.items].filter(item => item.kind === "file" && item.type.startsWith("image/"));
  if (!pictures.length) return;
  event.preventDefault();
  if (!targetBox()) showPlace("conversations");
  for (const item of pictures) upload(item.getAsFile());
});
window.addEventListener("resize", () => applyLayout());

// The window opens where JP left it, on the master chat the first time; the list is read first, so the master chat's id is known.
(async () => {
  applyLayout();
  await loadList();
  showPlace(layout.place);
  listen();
  const conv = focusedConv();
  if (conv) conv.part(".box").focus();
})();
