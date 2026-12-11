// The associate producer's page. It listens to the service's event stream: the answer in flight is drawn from the stream as it is written,
// and the page reads its whole state again only when the stream says something else changed.
const $ = id => document.getElementById(id);
const plain = text => { const e = document.createElement("span"); e.textContent = text; return e.innerHTML; };
const send = (path, fields) => fetch(path, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(fields || {}) });
// talking: the project whose own conversation the Conversation view shows, or "" for the studio's (issue 4).
let seen = "", asking = 0, drawn = "", view = "talk", settingsLoaded = false, reads = 0, sessionsSeen = "", project = "", talking = "";
// tab: the conversation of the project the view shows, 0 for the one open (issue 129); working: whether an answer is being written in it (issue 136).
let tab = 0, working = false;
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
  list = list || [];
  const at = Math.max(0, list.findIndex(one => one.id === asking));
  const q = list[at];
  const key = list.map(one => one.id + (one.replied != null ? "r" : "")).join(",") + "|" + (q ? q.id : 0);
  if (key === drawn) return;
  drawn = key;
  asking = q ? q.id : 0;
  const box = $("asked");
  box.hidden = !q;
  if (!q) { box.innerHTML = ""; return; }
  const count = list.length > 1 ? ", " + (at + 1) + " of " + list.length : "";
  // The thread so far: each earlier question of the session and JP's reply to it, then the question as it stands (issue 135).
  const thread = (q.thread || []).map(one => '<p class="wait">Asked: ' + plain(one.asked) + '</p><p class="mine">You replied: ' + plain(one.reply) + "</p>").join("");
  const own = q.replied != null
    ? '<p class="mine">You replied: ' + plain(q.replied) + '</p><p class="wait">The session has your reply; its response comes here when it asks again.</p><p><button type="button" class="plain" id="settle">It is answered</button></p>'
    : '<p id="choices"></p><form id="own"><label class="hide" for="words">Your answer or reply in your own words</label><textarea id="words" placeholder="Or answer in your own words. A question back is sent as a reply and the question stays here."></textarea><button>Answer</button><button type="button" class="plain" id="reply">Reply</button><button type="button" class="plain" id="skip">Skip</button></form>';
  box.innerHTML = "<h2>A question for you" + count + "</h2>" + thread + "<p>" + plain(q.question) + "</p>" + (q.why ? '<p class="wait">' + plain(q.why) + "</p>" : "") + own +
    (list.length > 1 ? '<p><button type="button" class="plain" id="previous">Previous</button><button type="button" class="plain" id="next">Next</button></p>' : "");
  // Each message to a question goes into the conversation JP is in, with the question it answers (issue 137).
  const where = { project: talking, tab: tab || "" };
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

function drawTabs(list, open) {
  // The project's conversations as tabs, each kept after a new one starts; 1 click opens one (issue 129).
  const key = JSON.stringify([list, open, talking]);
  const box = $("tabs");
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.innerHTML = list.map(one => '<button type="button" class="tab" data-tab="' + one.id + '"' + (one.id === open ? ' aria-current="true"' : "") + ">" + plain(one.title) + "</button>").join("") +
    '<button type="button" class="plain" id="fresh">New conversation</button>';
  for (const button of box.querySelectorAll("button.tab")) button.addEventListener("click", () => openTab(Number(button.dataset.tab)));
  $("fresh").addEventListener("click", async () => { const reply = await send("/new", { project: talking }); if (reply.ok) { tab = (await reply.json()).tab; load().then(() => $("q").focus()); } });
}

async function openTab(number) {
  tab = number;
  await send("/tab", { project: talking, tab: number });
  load().then(toEnd);
}

async function load() {
  // Reads of the state can cross: only the newest one asked for is drawn, so a slow earlier read never puts an older state back on the page.
  const mine = ++reads;
  const s = await (await fetch("/state?" + new URLSearchParams({ project: talking, tab: tab || "" }))).json();
  if (mine !== reads) return;
  const stay = atEnd();
  $("meta").textContent = s.meta;
  $("opening").innerHTML = s.opening;
  drawQuestion(s.questions || (s.question ? [s.question] : []));
  tab = s.tab;
  drawTabs(s.tabs, s.tab);
  $("log").innerHTML = s.turns.map(drawTurn).join("") +
    (s.working ? '<div class="q">' + s.working + '</div><div class="a wait" id="writing">' + (s.partial || "Reading the records.") + "</div>" : "");
  working = !!s.working;
  $("send").disabled = !!s.busy;
  if ((s.turns.length || s.working) && stay) toEnd();
  if (view === "activity") loadActivity();
}

function pulse(p) {
  // The answer in flight comes straight from the stream; anything else that changed is read with the whole state.
  // A service of another version than the page was loaded from means a new version installed: the page loads itself again (issue 131).
  if (p.version && VERSION && p.version !== VERSION) { location.reload(); return; }
  const key = [p.working, p.turns, p.questions].join("|");
  const marks = JSON.stringify(p.sessions || []);
  if (marks !== sessionsSeen) { sessionsSeen = marks; if (view === "sessions") loadSessions(); }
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

async function loadSessions() {
  // Every session Artemis runs (issue 69): its title, its live state, its newest steps, and a message, a stop, an archive or a new title from JP (issue 3).
  const list = await (await fetch("/sessions")).json();
  const body = $("sessions-body");
  if (!list.length) { body.innerHTML = "<p>" + plain(document.title) + " runs no session.</p>"; return; }
  body.innerHTML = list.map(one =>
    '<article class="card" data-id="' + plain(one.id) + '"><h2>' + plain(one.name) + '</h2><p class="wait">' + plain(one.state) + " in " + plain(one.folder) + "</p>" +
    "<ol>" + one.steps.slice(-12).map(s => "<li><b>" + plain(s.kind) + "</b> " + plain(s.text).slice(0, 400) + "</li>").join("") + "</ol>" +
    '<form class="tell"><label class="hide" for="m-' + plain(one.id) + '">Message to this session</label><textarea id="m-' + plain(one.id) + '" placeholder="Tell this session."></textarea><button>Send</button><button type="button" class="plain stop">Stop</button><button type="button" class="plain archive">Archive</button></form>' +
    '<form class="rename"><label for="r-' + plain(one.id) + '">New title</label><input id="r-' + plain(one.id) + '" type="text" autocomplete="off" value="' + plain(one.name) + '"><button>Rename</button><span class="wait" role="status"></span></form></article>'
  ).join("");
  for (const card of body.querySelectorAll("article")) {
    const id = card.dataset.id;
    card.querySelector("form").addEventListener("submit", event => { event.preventDefault(); const words = card.querySelector("textarea").value.trim(); if (words) send("/sessions/message", { id, words }).then(loadSessions); });
    card.querySelector(".stop").addEventListener("click", () => send("/sessions/stop", { id }).then(loadSessions));
    card.querySelector(".archive").addEventListener("click", () => send("/sessions/archive", { id, why: "JP archived it in the window" }).then(loadSessions));
    card.querySelector(".rename").addEventListener("submit", async event => {
      event.preventDefault();
      const reply = await send("/sessions/rename", { id, title: card.querySelector(".rename input").value.trim() });
      if (reply.ok) loadSessions(); else card.querySelector(".rename [role=status]").textContent = await reply.text();
    });
  }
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
  const state = p => !p.read ? (p.slug ? "GitHub could not be read" : "no GitHub origin")
    : (p.progress.length ? "group " + p.progress.map(n => "#" + n).join(", ") + " in progress" : "no group in progress") + "; " + p.open + " open issues, " + p.bugs + " labeled bug, " + p.ready + " Ready";
  const types = c.types.map(t => "<h3>" + plain(t.type) + "</h3><ul>" + t.projects.map(p => "<li><b>" + plain(p.name) + "</b>" + (p.active ? "" : " (parked)") + ": " + plain(state(p)) + "</li>").join("") + "</ul>").join("");
  const questions = w.questions.length ? "<ul>" + w.questions.map(q => "<li>" + plain(q.question) + ' <span class="wait">' + plain(q.why) + "</span></li>").join("") + "</ul>" : "<p>No question waits for you.</p>";
  const issues = w.issues == null ? "<p>GitHub could not be read for the issues assigned to you.</p>" : w.issues.length ? "<ul>" + w.issues.map(i => "<li>" + plain(i.repo) + " #" + i.number + " " + plain(i.title) + "</li>").join("") + "</ul>" : "<p>No open issue is assigned to " + plain(w.owner || "you") + ".</p>";
  $("company-body").innerHTML = "<h1>" + plain(org.name) + "</h1><p class=\"wait\">GitHub organization " + plain(org.login) + "</p>" +
    "<h2>Projects by type</h2>" + types +
    "<h2>Waiting for you</h2><h3>Questions</h3>" + questions + "<h3>Issues assigned to you</h3>" + issues +
    "<h2>Sessions</h2><p>" + s.live.length + " running in " + plain(document.title) + "; the ledger holds " + s.ledger_running + " as running.</p>" + (s.live.length ? "<ul>" + s.live.map(one => "<li>" + plain(one.name) + ": " + plain(one.state) + "</li>").join("") + "</ul>" : "") +
    "<h2>Today's usage</h2><p>" + u.runs + " runs of " + plain(document.title) + ", " + u.runs_usd.toFixed(2) + " US dollars; " + u.session_turns + " session turns, " + u.session_usd.toFixed(2) + " US dollars, as the SDK counts them.</p>" +
    "<h2>Service</h2><p>" + (h.functioning ? "Working" : "Not functioning") + ": its last pass " + (h.polled ? "at " + plain(h.polled) : "is not recorded") + " (not functioning after " + h.stale_minutes + " minutes). Version " + plain(h.version || "not installed") +
    "; the morning report was built " + (h.report_built ? "at " + plain(h.report_built) : "never") + ".</p>";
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
  if (name === "sessions") loadSessions();
  if (name === "projects") loadProjects();
  if (name === "settings" && !settingsLoaded) loadSettings();
}

for (const button of document.querySelectorAll("header nav button")) button.addEventListener("click", () => show(button.dataset.view));
$("form").addEventListener("submit", event => {
  event.preventDefault();
  const q = $("q").value.trim();
  if (q && !$("send").disabled) { $("q").value = ""; $("send").disabled = true; send("/chat", { q, project: talking, tab: tab || "" }).then(() => { load().then(toEnd); }); }
});
$("q").addEventListener("keydown", event => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("form").requestSubmit(); } });
// Escape stops the answer being written, and Escape again, with the message box empty, takes back JP's last message into the box to edit, as the
// assistant's own command line does (issue 136).
document.addEventListener("keydown", async event => {
  if (event.key !== "Escape" || view !== "talk" || event.target.id === "words") return;
  event.preventDefault();
  if (working) { await send("/stop"); load(); return; }
  if ($("q").value.trim()) return;
  const reply = await send("/takeback", { project: talking, tab: tab || "" });
  if (!reply.ok) return;
  $("q").value = await reply.text();
  $("q").focus();
  load();
});
function talkAbout(name) {
  // Moves the Conversation view to 1 project's own conversation, or back to the studio's.
  talking = name;
  tab = 0;
  $("about-text").textContent = name ? "The conversation about " + name : "The studio's conversation";
  $("studio-talk").hidden = !name;
  show("talk");
  load();
}
$("studio-talk").addEventListener("click", () => talkAbout(""));
$("to-report").addEventListener("click", () => show("report"));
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
load().then(listen);
$("q").focus();
