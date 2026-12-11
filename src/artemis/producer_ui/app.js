// The associate producer's page. It listens to the service's event stream: the answer in flight is drawn from the stream as it is written,
// and the page reads its whole state again only when the stream says something else changed.
const $ = id => document.getElementById(id);
const plain = text => { const e = document.createElement("span"); e.textContent = text; return e.innerHTML; };
const send = (path, fields) => fetch(path, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(fields || {}) });
// The Workspace (issues 139 and 140; docs/DECISIONS.md, the Workspace picture JP approved): a list of every project with its conversations and
// sessions beside 1 pane. open: what the pane holds, a conversation {kind: "talk", project, tab} or a session {kind: "session", id}.
let seen = "", asking = 0, drawn = "", view = "talk", settingsLoaded = false, reads = 0, sessionsSeen = "", project = "", treeSeen = "";
let open = { kind: "talk", project: "", tab: 0 };
// talking and tab: the project and conversation the pane shows while it holds a conversation (issues 4 and 129); working: whether an answer or a
// session's turn is being written in the pane (issue 136); shownSession: the session the pane holds, as the service last gave it.
let talking = "", tab = 0, working = false, shownSession = null;
// The projects JP unfolded in the list, kept by the window between starts; by default the studio and the first project are open.
const UNFOLD = "artemis.unfolded";
let unfolded = new Set(JSON.parse(localStorage.getItem(UNFOLD) || "null") || ["", "*first"]);
// What JP typed in the message box for each conversation and session, so moving between them or an update never erases it (issue 139).
const drafts = {};
// The version of Artemis this page was loaded from; the page reloads itself once the service runs another (issue 131).
const VERSION = (document.querySelector('meta[name="artemis-version"]') || {}).content || "";

function atEnd() {
  const box = $("scroll");
  return box.scrollHeight - box.scrollTop - box.clientHeight < 80;
}

function toEnd() {
  const box = $("scroll");
  box.scrollTop = box.scrollHeight;
}

function drawQuestion(list) {
  // Every open question is reachable: the card shows 1 of them, the one shown stays while it is open, and Previous and Next move through the rest (issue 84).
  // The questions live only here, at the top of whatever the pane holds; the open session's own questions come first (Workspace picture, 9).
  list = (list || []).slice();
  if (open.kind === "session" && shownSession) {
    const mine = one => (one.why || "").endsWith(shownSession.title) ? 0 : 1;
    list.sort((a, b) => mine(a) - mine(b));
  }
  const at = Math.max(0, list.findIndex(one => one.id === asking));
  const q = list[at];
  const key = list.map(one => one.id + (one.replied != null ? "r" : "")).join(",") + "|" + (q ? q.id : 0);
  if (key === drawn) return;
  // Words JP is typing to the question shown stay when the card is drawn again (issue 139).
  const typing = $("words") && asking === (q && q.id) ? $("words").value : "";
  const hadFocus = document.activeElement && document.activeElement.id === "words";
  drawn = key;
  asking = q ? q.id : 0;
  const box = $("asked");
  box.hidden = !q;
  if (!q) { box.innerHTML = ""; return; }
  // The thread so far: each earlier question of the session and JP's reply to it, then the question as it stands (issue 135).
  const thread = (q.thread || []).map(one => '<p class="wait">Asked: ' + plain(one.asked) + '</p><p class="mine">You replied: ' + plain(one.reply) + "</p>").join("");
  const own = q.replied != null
    ? '<p class="mine">You replied: ' + plain(q.replied) + '</p><p class="wait">The session has your reply; its response comes here when it asks again.</p><p><button type="button" class="plain" id="settle">It is answered</button></p>'
    : '<p id="choices"></p><form id="own"><label class="hide" for="words">Your answer or reply in your own words</label><textarea id="words" placeholder="Or answer in your own words. A question back is sent as a reply and the question stays here."></textarea><button>Answer</button><button type="button" class="plain" id="reply">Reply</button><button type="button" class="plain" id="skip">Skip</button></form>';
  const heading = list.length > 1 ? list.length + " questions wait for you" : "A question waits for you";
  const moves = list.length > 1 ? '<span class="moves"><span class="wait">' + (at + 1) + " of " + list.length + '</span> <button type="button" class="plain small" id="previous" aria-label="Previous question">&lt;</button> <button type="button" class="plain small" id="next" aria-label="Next question">&gt;</button></span>' : "";
  box.innerHTML = '<div class="card-head"><h2>' + heading + "</h2>" + moves + "</div>" + (q.why ? '<p class="wait">' + plain(q.why.replace(/^From the session /, "")) + " asks:</p>" : "") + thread + '<p class="asks">' + plain(q.question) + "</p>" + own;
  if (typing && $("words")) { $("words").value = typing; if (hadFocus) $("words").focus(); }
  // Each message to a question goes into the conversation of the project JP is in, with the question it answers (issue 137).
  const where = open.kind === "session" ? { project: shownSession ? shownSession.project : "" } : { project: talking, tab: tab || "" };
  const answer = (words, how) => send("/answer", { id: q.id, ...where, ...(how === "skip" ? { skip: 1 } : how === "settle" ? { settle: 1 } : { words, ...(how === "reply" ? { reply: 1 } : how === "choice" ? { reply: 0 } : {}) }) }).then(load);
  if (q.replied != null) {
    $("settle").addEventListener("click", () => answer("", "settle"));
  } else {
    for (const choice of q.choices) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "plain"; b.textContent = choice;
      b.addEventListener("click", () => answer(choice, "choice"));
      $("choices").appendChild(b);
    }
    $("own").addEventListener("submit", event => { event.preventDefault(); const words = $("words").value.trim(); if (words) answer(words); });
    $("reply").addEventListener("click", () => { const words = $("words").value.trim(); if (words) answer(words, "reply"); });
    $("skip").addEventListener("click", () => answer("", "skip"));
  }
  const move = step => { asking = list[(at + step + list.length) % list.length].id; drawn = ""; drawQuestion(list); };
  if (list.length > 1) {
    $("previous").addEventListener("click", () => move(-1));
    $("next").addEventListener("click", () => move(1));
  }
}

function drawTurn(t) {
  // 1 item of the conversation, already made safe by the service: an event in a project (issue 130), JP's message to a session's question with
  // the question it answers and the session's response (issue 137), or JP's message with Artemis's answer.
  if (t.event != null) return '<p class="event"><span class="wait">' + t.at + "</span> " + t.event + "</p>";
  if (t.exchange != null) {
    const verb = { answer: "You answered", reply: "You replied to", skip: "You skipped" }[t.exchange] || "You answered";
    return '<div class="exchange"><p class="wait">' + verb + " the question of " + t.from.replace(/^From the session /, "the session ") + ":</p><blockquote>" + t.asked + "</blockquote>" +
      (t.said ? '<div class="q">' + t.said + "</div>" : "") + "</div>";
  }
  if (t.response != null) return '<div class="a response"><p class="wait">' + t.from.replace(/^From the session /, "The session ") + " responded:</p>" + t.response + "</div>";
  return '<div class="q">' + t.q + '</div><div class="a">' + t.a + "</div>";
}

// The state marks of the list (Workspace picture, 5): the sign, its words for a screen reader, and its class for the color.
const MARKS = { running: ["(o)", "running"], asks: ["(!)", "waiting on you"], blocked: ["(x)", "blocked"], stopped: ["(-)", "stopped"], done: ["(-)", "done"] };

function when(at) {
  // A time as the list shows it: the hour today, else the day.
  if (!at) return "";
  const moment = new Date(at), now = new Date();
  return moment.toDateString() === now.toDateString() ? moment.toTimeString().slice(0, 5) : moment.toLocaleDateString(undefined, { weekday: "short" });
}

function isOpen(name) {
  return unfolded.has(name);
}

function drawTree(groups) {
  // The list (Workspace picture, 3 to 6): each project folds on its own, any number open at once, remembered by the window; a folded project shows
  // its running and asking counts; each session shows its mark, title and the time of its last step; the done sessions and the parked projects stay
  // folded until opened. Drawn again only when something in it changed, and never while JP types in Find (WAI-ARIA tree view pattern).
  const find = $("find").value.trim().toLowerCase();
  const key = JSON.stringify([groups, [...unfolded], find, open]);
  if (key === treeSeen) return;
  treeSeen = key;
  const hit = text => !find || text.toLowerCase().includes(find);
  const item = (kind, attrs, label, extra, current) => '<li role="treeitem" aria-level="2"' + (current ? ' aria-current="true"' : "") + '><button type="button" class="item ' + kind + '" ' + attrs + ">" + label + "</button>" + (extra || "") + "</li>";
  const sessionItem = s => {
    const [sign, words] = MARKS[s.mark] || MARKS.running;
    // Under its project, a session is named by its issue and title, without the project's name its title starts with; the whole title shows on hover.
    return item("session", 'data-session="' + plain(s.id) + '" title="' + plain(s.title) + '"', '<span class="mark ' + s.mark + '" aria-label="' + words + '">' + sign + "</span> " + '<span class="name">' + plain(s.title.replace(/^[^:#]+:\s*(?=#)/, "")) + '</span><span class="at">' + (s.mark === "blocked" ? "blocked" : when(s.at)) + "</span>", "", open.kind === "session" && open.id === s.id);
  };
  const active = groups.filter(g => g.active), parked = groups.filter(g => !g.active);
  const draw = g => {
    const talks = g.conversations.filter(c => hit(c.title) || hit(g.title));
    const live = g.sessions.filter(s => hit(s.title) || hit(g.title));
    const done = g.done.filter(s => hit(s.title) || hit(g.title));
    if (find && !talks.length && !live.length && !done.length) return "";
    const unfoldedHere = !!find || isOpen(g.name);
    const running = g.sessions.filter(s => s.mark === "running").length, asks = g.sessions.filter(s => s.mark === "asks").length;
    const counts = (running ? '<span class="mark running" aria-label="' + running + ' running">(o)' + running + "</span>" : "") + (asks ? ' <span class="mark asks" aria-label="' + asks + ' waiting on you">(!)' + asks + "</span>" : "");
    const doneKey = g.name + "/done";
    const inner = talks.map(c => item("talk", 'data-project="' + plain(g.name) + '" data-tab="' + c.id + '"', '<span class="name">' + plain(c.title) + '</span><span class="at">' + when(c.at) + "</span>", "", open.kind === "talk" && open.project === g.name && tab === c.id)).join("") +
      live.map(sessionItem).join("") +
      item("new", 'data-new="' + plain(g.name) + '"', "+ New conversation") +
      (done.length ? '<li role="treeitem" aria-level="2" aria-expanded="' + (unfolded.has(doneKey) || !!find) + '"><button type="button" class="fold" data-fold="' + plain(doneKey) + '">' + (unfolded.has(doneKey) || find ? "v" : ">") + " Done (" + done.length + ')</button><ul role="group"' + (unfolded.has(doneKey) || find ? "" : " hidden") + ">" + done.map(sessionItem).join("") + "</ul></li>" : "");
    return '<li role="treeitem" aria-level="1" aria-expanded="' + unfoldedHere + '"><button type="button" class="fold group" data-fold="' + plain(g.name) + '"><span aria-hidden="true">' + (unfoldedHere ? "v" : ">") + "</span> " + plain(g.title) + (unfoldedHere ? "" : " " + counts) + '</button><ul role="group"' + (unfoldedHere ? "" : " hidden") + ">" + inner + "</ul></li>";
  };
  const parkedOpen = unfolded.has("*parked") || !!find;
  $("tree").innerHTML = active.map(draw).join("") +
    (parked.length ? '<li role="treeitem" aria-level="1" aria-expanded="' + parkedOpen + '"><button type="button" class="fold group" data-fold="*parked"><span aria-hidden="true">' + (parkedOpen ? "v" : ">") + "</span> Parked (" + parked.length + ')</button><ul role="group"' + (parkedOpen ? "" : " hidden") + ">" + parked.map(draw).join("") + "</ul></li>" : "");
}

async function loadTree() {
  const groups = await (await fetch("/workspace")).json();
  window.workspaceGroups = groups;
  // The default of a window that has folded nothing yet: the studio and the first project open.
  if (unfolded.delete("*first") && groups[1]) { unfolded.add(groups[1].name); localStorage.setItem(UNFOLD, JSON.stringify([...unfolded])); }
  drawTree(groups);
}

function fold(name) {
  // Folds or unfolds 1 project, the parked ones or a project's done sessions, and the window remembers it.
  if (!unfolded.delete(name)) unfolded.add(name);
  localStorage.setItem(UNFOLD, JSON.stringify([...unfolded]));
  treeSeen = "";
  drawTree(window.workspaceGroups || []);
}

function keepDraft() {
  drafts[JSON.stringify(open)] = $("q").value;
}

function openItem(next) {
  // Opens a conversation or a session in the pane, keeping what JP typed for the one he leaves and putting back what he typed for the one he opens.
  keepDraft();
  open = next;
  if (next.kind === "talk") { talking = next.project; tab = next.tab || 0; shownSession = null; }
  $("q").value = drafts[JSON.stringify(open)] || "";
  document.body.classList.remove("side-open");
  $("show-side").setAttribute("aria-expanded", "false");
  treeSeen = "";
  drawTree(window.workspaceGroups || []);
  if (next.kind === "talk" && next.tab) send("/tab", { project: next.project, tab: next.tab });
  return load().then(toEnd);
}

async function load() {
  // Reads of the state can cross: only the newest one asked for is drawn, so a slow earlier read never puts an older state back on the page.
  const mine = ++reads;
  const asked = open.kind === "session" ? fetch("/workspace/session?" + new URLSearchParams({ id: open.id })) : null;
  const s = await (await fetch("/state?" + new URLSearchParams({ project: talking, tab: tab || "" }))).json();
  const one = asked ? await asked : null;
  const found = one && one.ok ? await one.json() : null;
  if (mine !== reads) return;
  const stay = atEnd();
  $("meta").textContent = s.meta;
  if (open.kind === "session") {
    shownSession = found;
    drawSession(found);
  } else {
    // The studio's conversation opens with the short summary of what changed (issue 127); a project's does not.
    $("opening-card").hidden = !!talking;
    $("opening").innerHTML = s.opening;
    tab = s.tab;
    open.tab = s.tab;
    const title = (s.tabs.find(one => one.id === s.tab) || {}).title || "Conversation";
    drawHead(title, plain(talking || "Studio") + " - conversation with " + plain(document.title), true);
    $("log").innerHTML = s.turns.map(drawTurn).join("") +
      (s.working ? '<div class="q">' + s.working + '</div><div class="a wait" id="writing">' + (s.partial || "Reading the records.") + "</div>" : "");
    working = !!s.working;
    sendButton(working, !!s.busy && !working);
    $("q").placeholder = "Ask or tell " + document.title + ". Enter sends, Shift+Enter makes a new line, Escape stops an answer and Escape again takes back your last message.";
  }
  drawQuestion(s.questions || (s.question ? [s.question] : []));
  if (stay) toEnd();
  if (view === "activity") loadActivity();
}

function sendButton(stopping, off) {
  // Send becomes Stop while an answer or a session's turn is being written (Workspace picture, 11).
  $("send").textContent = stopping ? "Stop" : "Send";
  $("send").classList.toggle("stop", stopping);
  $("send").disabled = off;
}

function drawHead(title, sub, renamable) {
  // The pane's title (Workspace picture, 7): renamed in place by a click where it can be, and the line under it.
  $("rename-start").textContent = title;
  $("rename-start").disabled = !renamable;
  $("pane-sub").innerHTML = sub;
  $("menu-button").hidden = !renamable;
}

// The steps a session takes with tools, folded into 1 line between its messages (Workspace picture, 10).
const TOOL_STEPS = ["tool", "allowed", "denied", "permission", "ruling"];

function drawSession(s) {
  if (!s) { drawHead("Not found", "The ledger holds no session by that id.", false); $("log").innerHTML = ""; sendButton(false, true); return; }
  $("opening-card").hidden = true;
  const [sign, words] = MARKS[s.mark] || MARKS.running;
  const pull = s.pull ? ' - <a href="' + plain(s.pull.url) + '">pull request #' + s.pull.number + "</a>" + (s.pull.isDraft ? " draft" : s.pull.state === "MERGED" ? " merged" : "") : "";
  const last = s.steps.length ? s.steps[s.steps.length - 1].at : null;
  drawHead(s.title, plain(s.project || s.repo || "") + (s.branch ? " - branch " + plain(s.branch) : "") + pull + '<br><span class="mark ' + s.mark + '">' + sign + "</span> " + words + (s.blocked ? ": " + plain(s.blocked) : "") + (last ? " - last step " + when(last) : ""), true);
  const parts = [];
  let tools = [];
  const flush = () => {
    if (!tools.length) return;
    parts.push('<details class="steps"><summary><span class="wait">' + when(tools[0].at) + "</span> " + tools.length + (tools.length === 1 ? " step: " : " steps: ") + plain(tools.slice(0, 2).map(t => t.text.slice(0, 60)).join("; ")) + "</summary><ol>" + tools.map(t => "<li><b>" + plain(t.kind) + "</b> " + plain(t.text.slice(0, 400)) + "</li>").join("") + "</ol></details>");
    tools = [];
  };
  for (const step of s.steps) {
    if (TOOL_STEPS.includes(step.kind)) { tools.push(step); continue; }
    flush();
    const at = '<span class="wait">' + when(step.at) + "</span> ";
    if (step.kind === "text") parts.push('<div class="a">' + at + plain(step.text) + "</div>");
    else if (step.kind === "message") parts.push('<div class="q mine-right">' + plain(step.text) + ' <span class="wait">' + when(step.at) + "</span></div>");
    else if (step.kind === "question") parts.push('<p class="event">' + at + "Asked you: " + plain(step.text) + "</p>");
    else if (step.kind === "answer") parts.push('<p class="event">' + at + "Your answer reached it.</p>");
    else if (step.kind !== "turn ended") parts.push('<p class="event">' + at + plain(step.kind) + (step.text ? ": " + plain(step.text.slice(0, 300)) : "") + "</p>");
  }
  flush();
  // The folded steps JP opened stay open when the session's next step draws the pane again.
  const opened = [...$("log").querySelectorAll("details")].map((one, n) => one.open ? n : -1).filter(n => n >= 0);
  $("log").innerHTML = parts.join("") || '<p class="wait">No step yet.</p>';
  const folds = $("log").querySelectorAll("details");
  for (const n of opened) if (folds[n]) folds[n].open = true;
  working = s.working;
  sendButton(working, !s.live);
  $("q").placeholder = s.live ? "Tell this session. Enter sends; Escape stops its turn." : "This session is not running, so it takes no message.";
}

function pulse(p) {
  // The answer in flight comes straight from the stream; anything else that changed is read with the whole state.
  // A service of another version than the page was loaded from means a new version installed: the page loads itself again (issue 131).
  if (p.version && VERSION && p.version !== VERSION) { location.reload(); return; }
  // Everything updates itself as it happens (JP, 2026-12-10, "it should also constantly be updating itself so it doesn't become stale"): a change
  // in any session, conversation or question draws the list again, and the pane when it shows what changed.
  const key = [p.working, p.turns, p.questions].join("|");
  const marks = JSON.stringify(p.sessions || []);
  const sessionsChanged = marks !== sessionsSeen;
  if (sessionsChanged || key !== seen) loadTree();
  if (sessionsChanged) { sessionsSeen = marks; if (open.kind === "session" && key === seen) load(); }
  if (key !== seen) { seen = key; load(); return; }
  const writing = $("writing");
  if (writing && p.working && p.partial_html) {
    const stay = atEnd();
    writing.innerHTML = p.partial_html;
    writing.classList.remove("wait");
    if (stay) toEnd();
  }
}

function listen() {
  const stream = new EventSource("/events");
  stream.onmessage = event => pulse(JSON.parse(event.data));
  stream.onerror = () => { $("meta").textContent = document.title + " is not answering: the service is not running."; seen = ""; };
}

function menuItems(target) {
  // The rare actions of a session or conversation, in its ... menu and on a right-click of it in the list (Workspace picture, 8; WAI-ARIA menu button).
  if (target.kind === "session") {
    const s = target.session || {};
    return [["Rename", () => startRename()], ["Archive", () => send("/sessions/archive", { id: target.id, why: "JP archived it in the window" }).then(() => { loadTree(); load(); })],
      ...(s.pull ? [["Open the pull request", () => window.open(s.pull.url)]] : []),
      ...(s.repo && s.issues && s.issues.length ? s.issues.map(n => ["Open issue #" + n, () => window.open("https://github.com/" + s.repo + "/issues/" + n)]) : [])];
  }
  return [["Rename", () => startRename()]];
}

function showMenu(target, x, y) {
  const menu = $("menu");
  const items = menuItems(target);
  menu.innerHTML = items.map(([label], n) => '<li role="none"><button type="button" role="menuitem" data-n="' + n + '">' + plain(label) + "</button></li>").join("");
  menu.querySelectorAll("button").forEach(button => button.addEventListener("click", () => { hideMenu(); items[Number(button.dataset.n)][1](); }));
  menu.style.left = x == null ? "" : x + "px";
  menu.style.top = y == null ? "" : y + "px";
  menu.classList.toggle("floating", x != null);
  menu.hidden = false;
  $("menu-button").setAttribute("aria-expanded", "true");
  menu.querySelector("button").focus();
}

function hideMenu() {
  $("menu").hidden = true;
  $("menu-button").setAttribute("aria-expanded", "false");
}

function startRename() {
  // The pane's title becomes a field to type the new title in (Workspace picture, 7).
  $("rename-to").value = $("rename-start").textContent;
  $("rename").hidden = false;
  $("pane-title").hidden = true;
  $("rename-status").textContent = "";
  $("rename-to").focus();
  $("rename-to").select();
}

function endRename() {
  $("rename").hidden = true;
  $("pane-title").hidden = false;
}

async function loadProjects() {
  // The catalog of the projects Artemis attends to (issues 4 and 16): 1 click moves to a project's own view, and the one chosen stays chosen.
  const list = await (await fetch("/projects")).json();
  const box = $("catalog");
  if (!list.length) { box.innerHTML = "<p>The routine covers no project.</p>"; return; }
  if (!list.some(one => one.name === project)) project = list[0].name;
  box.innerHTML = list.map(one => '<button type="button" class="plain' + (one.active ? "" : " parked") + '" data-name="' + plain(one.name) + '">' + plain(one.name) + (one.active ? "" : " (parked)") + "</button>").join("");
  for (const button of box.querySelectorAll("button")) button.addEventListener("click", () => { project = button.dataset.name; loadProject(); });
  loadProject();
}

async function loadProject() {
  for (const button of $("catalog").querySelectorAll("button")) button.dataset.name === project ? button.setAttribute("aria-current", "true") : button.removeAttribute("aria-current");
  const chosen = project;
  const reply = await fetch("/projects/one?" + new URLSearchParams({ name: chosen }));
  if (chosen !== project) return;
  const body = $("project");
  if (!reply.ok) { body.innerHTML = "<p>" + plain(await reply.text()) + "</p>"; return; }
  const p = await reply.json();
  const sessions = p.sessions.length ? "<ul>" + p.sessions.map(s => "<li><b>" + plain(s.title || s.id) + "</b>: " + plain(s.state || s.ledger) + (s.blocked ? ", blocked: " + plain(s.blocked) : "") + "</li>").join("") + "</ul>" : "<p>Artemis started no session here.</p>";
  const issues = p.issues.length ? "<ul>" + p.issues.map(i => "<li>#" + i.number + " " + plain(i.title) + (i.labels.length ? ' <span class="wait">' + plain(i.labels.join(", ")) + "</span>" : "") + "</li>").join("") + "</ul>" : "<p>No open issue.</p>";
  body.innerHTML = "<h1>" + plain(p.name) + (p.active ? "" : " (parked)") + "</h1>" + (p.slug ? '<p class="wait">' + plain(p.slug) + "</p>" : "") +
    "<h2>State</h2><ul>" + p.state.map(line => "<li>" + plain(line) + "</li>").join("") + "</ul>" +
    "<h2>Sessions</h2>" + sessions + "<h2>Open issues</h2>" + issues +
    '<h2>Morning report</h2><div class="card">' + (p.report || "<p>The morning report has no section for this project yet.</p>") + "</div>" +
    '<p><button type="button" id="talk-about">Talk with ' + plain(document.title) + " about " + plain(p.name) + "</button></p>" +
    '<h2>Change</h2><p>A change is a pull request into StudioOperations, made by a session ' + plain(document.title) + " starts; it takes effect once it merges and installs.</p>" +
    '<p><button type="button" class="change" data-action="' + (p.active ? "park" : "activate") + '">' + (p.active ? "Park" : "Make active") + "</button> " +
    '<button type="button" class="change" data-action="remove">Remove</button></p><p role="status" id="change-status"></p>';
  $("talk-about").addEventListener("click", () => talkAbout(p.name));
  for (const button of body.querySelectorAll("button.change")) button.addEventListener("click", () => changeProject(button.dataset.action, p.name, $("change-status")));
}

async function changeProject(action, name, status) {
  // 1 change to the project list at JP's word (issue 16): the service starts the session that makes its pull request, or queues its issue.
  status.textContent = "Sending.";
  const reply = await send("/projects/change", { action, name });
  if (!reply.ok) { status.textContent = await reply.text(); return false; }
  const done = await reply.json();
  status.textContent = done.queued
    ? "Issue #" + done.issue + " of " + done.repo + " waits in the Ready queue: a group there is in progress, and its session starts once that group merges."
    : "Issue #" + done.issue + " of " + done.repo + " is open, and the session " + done.session + " makes its pull request.";
  return true;
}

async function loadReport() {
  // The morning report, whole, on its own page; the conversation opens with its short summary (issue 127).
  const r = await (await fetch("/report")).json();
  $("report-body").innerHTML = r.html;
}

async function loadCompany() {
  // The studio overview (issue 128): the studio and its organization, its projects by type with each one's state, what waits for JP, the sessions, today's usage and the service's health.
  const c = await (await fetch("/company")).json();
  const org = c.organization, w = c.waiting, h = c.health, u = c.usage, s = c.sessions;
  // An executive dashboard: the figures first as tiles, then each type's projects as a table, then what waits for JP, then the service.
  const projectsAll = c.types.flatMap(t => t.projects);
  const tile = (figure, label, tone) => '<div class="tile' + (tone ? " " + tone : "") + '"><span class="figure">' + figure + '</span><span class="label">' + label + "</span></div>";
  const asks = w.questions.length + (w.issues ? w.issues.length : 0);
  const tiles = '<div class="tiles">' +
    tile(projectsAll.filter(p => p.active).length, "active projects, " + projectsAll.filter(p => !p.active).length + " parked") +
    tile(s.live.length, "sessions running in " + plain(document.title)) +
    tile(asks, "waiting for you", asks ? "amber" : "") +
    tile("$" + (u.runs_usd + u.session_usd).toFixed(2), "today: " + u.runs + " runs, " + u.session_turns + " session turns") +
    tile(h.functioning ? "Working" : "Down", "the service" + (h.polled ? ", last pass " + when(h.polled) : ""), h.functioning ? "green" : "red") + "</div>";
  const cell = p => !p.read ? '<td colspan="4" class="wait">' + (p.slug ? "GitHub could not be read" : "no GitHub origin") + "</td>"
    : "<td>" + (p.progress.length ? p.progress.map(n => "#" + n).join(", ") : '<span class="wait">none</span>') + "</td><td>" + p.open + "</td><td>" + p.bugs + "</td><td>" + p.ready + "</td>";
  const types = c.types.map(t => "<h3>" + plain(t.type) + '</h3><table class="grid"><thead><tr><th scope="col">Project</th><th scope="col">Group in progress</th><th scope="col">Open issues</th><th scope="col">Bugs</th><th scope="col">Ready</th></tr></thead><tbody>' +
    t.projects.map(p => "<tr><th scope=\"row\">" + plain(p.name) + (p.active ? "" : ' <span class="wait">parked</span>') + "</th>" + cell(p) + "</tr>").join("") + "</tbody></table>").join("");
  const questions = w.questions.length ? "<ul>" + w.questions.map(q => "<li>" + plain(q.question) + ' <span class="wait">' + plain(q.why) + "</span></li>").join("") + "</ul>" : "<p>No question waits for you.</p>";
  const issues = w.issues == null ? "<p>GitHub could not be read for the issues assigned to you.</p>" : w.issues.length ? "<ul>" + w.issues.map(i => "<li>" + plain(i.repo) + " #" + i.number + " " + plain(i.title) + "</li>").join("") + "</ul>" : "<p>No open issue is assigned to " + plain(w.owner || "you") + ".</p>";
  $("company-body").innerHTML = '<div class="org"><h1>' + plain(org.name) + '</h1><p class="wait">GitHub organization ' + plain(org.login) + "</p></div>" + tiles +
    "<h2>Projects by type</h2>" + types +
    '<div class="columns"><section aria-label="Questions"><h2>Questions waiting for you</h2>' + questions + '</section><section aria-label="Issues"><h2>Issues assigned to you</h2>' + issues + "</section></div>" +
    "<h2>Sessions</h2><p>" + s.live.length + " running in " + plain(document.title) + "; the ledger holds " + s.ledger_running + " as running.</p>" + (s.live.length ? "<ul>" + s.live.map(one => "<li>" + plain(one.name) + ": " + plain(one.state) + "</li>").join("") + "</ul>" : "") +
    "<h2>Service</h2><p>" + (h.functioning ? "Working" : "Not functioning") + ": its last pass " + (h.polled ? "at " + plain(h.polled) : "is not recorded") + " (not functioning after " + h.stale_minutes + " minutes). Version " + plain(h.version || "not installed") +
    "; the morning report was built " + (h.report_built ? "at " + plain(h.report_built) : "never") + ". Today: " + u.runs + " runs of " + plain(document.title) + ", " + u.runs_usd.toFixed(2) + " US dollars; " + u.session_turns + " session turns, " + u.session_usd.toFixed(2) + " US dollars, as the SDK counts them.</p>";
}

async function loadActivity() {
  const a = await (await fetch("/activity")).json();
  $("days").tBodies[0].innerHTML = a.days.map(d => "<tr><td>" + plain(d.day) + "</td><td>" + d.runs + "</td><td>" + d.cost_usd.toFixed(2) + "</td></tr>").join("");
  $("runs").tBodies[0].innerHTML = a.runs.map(r => "<tr><td>" + plain(r.at.replace("T", " ").slice(0, 19)) + "</td><td>" + plain(r.kind) + "</td><td>" + (r.seconds ?? "") + "</td><td>" + (r.turns ?? "") + "</td><td>" +
    (r.cost_usd == null ? "" : r.cost_usd.toFixed(2)) + "</td><td" + (r.error ? ' class="failed">' + plain(r.error) : ">done") + "</td></tr>").join("") || '<tr><td colspan="6">No run is recorded yet.</td></tr>';
}

async function loadSettings() {
  const s = await (await fetch("/settings")).json();
  // Each model by its name and exact ID, and each effort level, from the service; the first option of each list is the default.
  $("model").length = 1;
  for (const m of s.choices.models) $("model").add(new Option(m.name + " (" + m.id + ")", m.id));
  $("effort").length = 1;
  for (const e of s.choices.efforts) $("effort").add(new Option(e, e));
  const known = [...$("model").options].some(option => option.value === s.model);
  $("model").value = known ? s.model : "";
  $("model-other").value = known ? "" : s.model;
  $("effort").value = s.effort;
  settingsLoaded = true;
}

function show(name) {
  view = name;
  for (const section of document.querySelectorAll("main > section")) section.hidden = section.id !== name;
  for (const button of document.querySelectorAll("header nav button")) button.dataset.view === name ? button.setAttribute("aria-current", "page") : button.removeAttribute("aria-current");
  if (name === "activity") loadActivity();
  if (name === "company") loadCompany();
  if (name === "report") loadReport();
  if (name === "projects") loadProjects();
  if (name === "settings" && !settingsLoaded) loadSettings();
}

for (const button of document.querySelectorAll("header nav button")) button.addEventListener("click", () => show(button.dataset.view));
function stopWriting() {
  // Stops what the pane is writing: Artemis's answer in a conversation, or the session's turn (issue 136; Workspace picture, 11).
  return (open.kind === "session" ? send("/sessions/interrupt", { id: open.id }) : send("/stop")).then(load);
}
$("form").addEventListener("submit", event => {
  event.preventDefault();
  if (working) { stopWriting(); return; }
  const q = $("q").value.trim();
  if (!q || $("send").disabled) return;
  $("q").value = "";
  delete drafts[JSON.stringify(open)];
  $("send").disabled = true;
  const sent = open.kind === "session" ? send("/sessions/message", { id: open.id, words: q }) : send("/chat", { q, project: talking, tab: tab || "" });
  sent.then(() => { loadTree(); load().then(toEnd); });
});
$("q").addEventListener("keydown", event => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); if (!working) $("form").requestSubmit(); } });
$("q").addEventListener("input", keepDraft);
// Escape stops the answer being written, and Escape again, with the message box empty, takes back JP's last message into the box to edit, as the
// assistant's own command line does (issue 136). In the menu or the rename field, Escape closes it.
document.addEventListener("keydown", async event => {
  if (event.key !== "Escape" || view !== "talk") return;
  if (!$("menu").hidden) { hideMenu(); $("menu-button").focus(); return; }
  if (!$("rename").hidden) { endRename(); return; }
  if (event.target.id === "words" || event.target.id === "find") return;
  event.preventDefault();
  if (working) { stopWriting(); return; }
  if ($("q").value.trim() || open.kind !== "talk") return;
  const reply = await send("/takeback", { project: talking, tab: tab || "" });
  if (!reply.ok) return;
  $("q").value = await reply.text();
  keepDraft();
  $("q").focus();
  load();
});
function talkAbout(name) {
  // Opens a project's own conversation in the Workspace, its group unfolded (issue 4).
  unfolded.add(name);
  localStorage.setItem(UNFOLD, JSON.stringify([...unfolded]));
  show("talk");
  openItem({ kind: "talk", project: name, tab: 0 });
}
// The list: a click opens a conversation or a session, folds a project or starts a conversation; a right-click on a session or conversation opens its menu.
$("tree").addEventListener("click", async event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.fold != null) fold(button.dataset.fold);
  else if (button.dataset.session) openItem({ kind: "session", id: button.dataset.session });
  else if (button.dataset.tab) openItem({ kind: "talk", project: button.dataset.project, tab: Number(button.dataset.tab) });
  else if (button.dataset.new != null) {
    const reply = await send("/new", { project: button.dataset.new });
    if (reply.ok) { await loadTree(); await openItem({ kind: "talk", project: button.dataset.new, tab: (await reply.json()).tab }); $("q").focus(); }
  }
});
$("tree").addEventListener("contextmenu", async event => {
  const button = event.target.closest("button.session, button.talk");
  if (!button) return;
  event.preventDefault();
  if (button.dataset.session) await openItem({ kind: "session", id: button.dataset.session });
  else await openItem({ kind: "talk", project: button.dataset.project, tab: Number(button.dataset.tab) });
  showMenu({ kind: open.kind, id: open.id, session: shownSession }, event.clientX, event.clientY);
});
$("find").addEventListener("input", () => drawTree(window.workspaceGroups || []));
$("unfold-all").addEventListener("click", () => { for (const g of window.workspaceGroups || []) unfolded.add(g.name); unfolded.add("*parked"); localStorage.setItem(UNFOLD, JSON.stringify([...unfolded])); treeSeen = ""; drawTree(window.workspaceGroups || []); });
$("fold-all").addEventListener("click", () => { unfolded.clear(); localStorage.setItem(UNFOLD, "[]"); treeSeen = ""; drawTree(window.workspaceGroups || []); });
$("show-side").addEventListener("click", () => { const on = document.body.classList.toggle("side-open"); $("show-side").setAttribute("aria-expanded", String(on)); });
$("menu-button").addEventListener("click", () => $("menu").hidden ? showMenu({ kind: open.kind, id: open.id, session: shownSession }) : hideMenu());
document.addEventListener("click", event => { if (!$("menu").hidden && !event.target.closest(".menu-wrap, #menu")) hideMenu(); });
$("rename-start").addEventListener("click", startRename);
$("rename-cancel").addEventListener("click", endRename);
$("rename").addEventListener("submit", async event => {
  event.preventDefault();
  const title = $("rename-to").value.trim();
  const reply = open.kind === "session" ? await send("/sessions/rename", { id: open.id, title }) : await send("/tab/rename", { project: talking, tab, title });
  if (!reply.ok) { $("rename-status").textContent = await reply.text(); return; }
  endRename();
  loadTree();
  load();
});
$("to-report").addEventListener("click", () => show("report"));
// The list and the pane are read again every 30 seconds as well, so nothing goes stale while the event stream is down.
setInterval(() => { if (view === "talk") { loadTree(); if (open.kind === "session") load(); } }, 30000);
$("add-project").addEventListener("submit", event => {
  event.preventDefault();
  const name = $("add-name").value.trim();
  if (name) changeProject("add", name, $("add-status")).then(ok => { if (ok) $("add-name").value = ""; });
});
// A file dropped anywhere on the window puts its full path in the message box; a pasted picture is saved to the work folder and its path is put in the message (issue 113).
function addPath(path) {
  const box = $("q"), start = box.selectionStart, end = box.selectionEnd;
  const before = box.value.slice(0, start), after = box.value.slice(end);
  const piece = (before && !/\s$/.test(before) ? " " : "") + '"' + path + '"' + (after && !/^\s/.test(after) ? " " : "");
  box.value = before + piece + after;
  box.selectionStart = box.selectionEnd = (before + piece).length;
  box.focus();
}
async function upload(picture) {
  const reply = await fetch("/paste", { method: "POST", headers: { "Content-Type": picture.type }, body: picture });
  const text = await reply.text();
  if (reply.ok) addPath(text); else $("meta").textContent = text;
}
document.addEventListener("dragover", event => { event.preventDefault(); event.dataTransfer.dropEffect = "copy"; });
document.addEventListener("drop", event => {
  event.preventDefault();
  if (view !== "talk") show("talk");
  for (const file of event.dataTransfer.files) {
    const path = window.shell && window.shell.pathOf ? window.shell.pathOf(file) : "";
    if (path) addPath(path); else if (file.type.startsWith("image/")) upload(file);
  }
});
document.addEventListener("paste", event => {
  const pictures = [...event.clipboardData.items].filter(item => item.kind === "file" && item.type.startsWith("image/"));
  if (!pictures.length) return;
  event.preventDefault();
  if (view !== "talk") show("talk");
  for (const item of pictures) upload(item.getAsFile());
});
$("settings-form").addEventListener("submit", async event => {
  event.preventDefault();
  const fields = Object.fromEntries(new FormData(event.target));
  fields.model = (fields.model_other || "").trim() || fields.model;
  delete fields.model_other;
  const reply = await send("/settings", fields);
  $("saved").textContent = await reply.text();
});
loadTree();
load().then(listen);
$("q").focus();
