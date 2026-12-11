// The associate producer's window (docs/DECISIONS.md, 2026-12-02 rebuild rows): an Electron shell around the page the service serves on this PC.
// The framework gives it what a desktop app has: its own program and icon, 1 window, an entry in the tray, and a start at sign-in.
// The shell holds no state and runs no model; the service does both and goes on when the window is closed.
const { app, BrowserWindow, Menu, Notification, Tray, ipcMain, shell, session } = require("electron");
const { execFile, spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

// The service's address on this PC; a test names another through the environment.
const SERVICE = process.env.ARTEMIS_URL || "http://127.0.0.1:8765/";
const ORIGIN = new URL(SERVICE).origin;
const ICON = path.join(__dirname, "assets", "icon.ico");
const TASK = "\\Orrerium\\Associate producer";
let window = null, tray = null, quitting = false, retry = null, told = null;
// How often the app asks the service for the question waiting for JP, in milliseconds (issue 55): the fallback while the event stream below is down.
const LOOK = Number(process.env.ARTEMIS_LOOK_MS) || 5000;

function atSignIn() {
  // How the app is started at sign-in: hidden in the tray, through the folder that always names the newest installed version, so the entry holds across releases.
  const stable = path.join(path.dirname(path.dirname(process.execPath)), "current", path.basename(process.execPath));
  return { path: fs.existsSync(stable) ? stable : process.execPath, args: ["--hidden"] };
}

// A test's run of the real program puts its window off the screen, out of the taskbar and the tray, never takes the focus and raises no
// notification, so the tests the studio's sessions run never show a window on JP's screen; Windows still counts the window as shown.
const OFFSCREEN = process.env.ARTEMIS_TEST_WINDOW === "offscreen";
// A test's run also writes each step of its start, with the time, to its output, so a start that stalls shows the step it stalled after (issue 187).
const step = OFFSCREEN ? name => console.error(`[artemis ${new Date().toISOString()}] ${name}`) : () => {};
step("main script runs");

// How often the app looks for a newer installed version of itself, in milliseconds (issue 131).
const UPDATE = Number(process.env.ARTEMIS_UPDATE_MS) || 5000;

function currentFolder() {
  // The folder install_release.ps1 points at the newest installed version, a junction named `current` beside the version folders; a test names another through the environment.
  return process.env.ARTEMIS_CURRENT || path.join(path.dirname(path.dirname(process.execPath)), "current");
}

function installedVersion() {
  // The version `current` leads to: the name of the version folder its junction names, or null where there is no such junction, as in a build run from its own folder.
  try {
    const named = path.basename(fs.readlinkSync(currentFolder()));
    return /^\d+\.\d+\.\d+$/.test(named) ? named : null;
  } catch {
    return null;
  }
}

function restartIfNewer() {
  // An open window never shows a new version on its own (issue 131): once the install points `current` at a version other than this program's, the
  // program starts again from it, hidden when its window was hidden, and ends. The mark it starts with stops a second restart for the same version.
  const installed = installedVersion();
  if (!installed || installed === app.getVersion() || process.argv.includes(`--restarted-for=${installed}`)) return false;
  const program = path.join(currentFolder(), path.basename(process.execPath));
  if (!fs.existsSync(program)) return false;
  const args = process.argv.slice(1).filter(one => one !== "--hidden" && !one.startsWith("--restarted-for="));
  if (!(window && window.isVisible())) args.push("--hidden");
  args.push(`--restarted-for=${installed}`);
  app.relaunch({ execPath: program, args });
  quitting = true;
  app.exit(0);
  return true;
}

function firstRun() {
  // On its first run for a user the app sets itself to start at sign-in, once; the tray's checkbox turns that off and it stays off. A test's run, which names its own service, sets nothing.
  const mark = path.join(app.getPath("userData"), "sign-in-set");
  if (process.env.ARTEMIS_URL || fs.existsSync(mark)) return;
  app.setLoginItemSettings({ openAtLogin: true, ...atSignIn() });
  fs.writeFileSync(mark, new Date().toISOString());
}

// 1 window per sign-in: a second start brings the first to the front and ends.
if (!app.requestSingleInstanceLock()) {
  step("another start holds the lock; this one ends");
  app.quit();
} else {
  step("holds the 1-window lock");
  app.on("second-instance", show);
  app.whenReady().then(start);
}

function show() {
  if (!window) return;
  if (window.isMinimized()) window.restore();
  if (OFFSCREEN) { window.showInactive(); return; }
  window.show();
  window.focus();
}

async function answers() {
  // True when the service answers on this PC.
  try {
    const reply = await fetch(SERVICE + "state", { signal: AbortSignal.timeout(3000) });
    return reply.ok;
  } catch {
    return false;
  }
}

function startService() {
  // Starts the service the way sign-in does, through its scheduled task; where the task is missing, as a process of its own that outlives this window.
  if (process.env.ARTEMIS_URL) return;
  execFile("schtasks.exe", ["/run", "/tn", TASK], { windowsHide: true }, error => {
    if (error) spawn("pyw.exe", ["-3.13", "-m", "artemis", "service"], { detached: true, stdio: "ignore", windowsHide: true }).on("error", () => {}).unref();
  });
}

async function look() {
  // Tells JP a question arrived, once per question: a Windows notification, whose click opens the window, and the taskbar button flashing until the window has focus (issue 55). A session's question reaches the window through StudioPolicy's guard and waits there for his answer.
  try {
    const reply = await fetch(SERVICE + "question", { signal: AbortSignal.timeout(3000) });
    const asked = reply.ok ? await reply.json() : null;
    if (!asked || asked.id === told) return;
    told = asked.id;
    if (OFFSCREEN || (window && window.isVisible() && window.isFocused())) return;
    if (Notification.isSupported()) {
      const note = new Notification({ title: `${app.getName()}: a question for you`, body: `${asked.why ? asked.why + ": " : ""}${asked.question}`.slice(0, 250), icon: ICON });
      note.on("click", show);
      note.show();
    }
    if (window) window.flashFrame(true);
  } catch {
    // The service is not answering; load() shows that, and the next look tries again.
  }
}

async function listen() {
  // Reads the service's event stream, whose pulse carries the count of open questions every quarter second, and looks for the question the moment the count changes, so a session's question reaches JP in the same second (issue 69). A dropped stream is read again after 1 second.
  let questions = null;
  try {
    const reply = await fetch(SERVICE + "events");
    const reader = reply.body.getReader();
    const text = new TextDecoder();
    let held = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      held += text.decode(value, { stream: true });
      const parts = held.split("\n\n");
      held = parts.pop();
      for (const part of parts) {
        const line = part.split("\n").find(one => one.startsWith("data: "));
        if (!line) continue;
        const beat = JSON.parse(line.slice(6));
        if (beat.questions !== questions) { questions = beat.questions; look(); }
      }
    }
  } catch {
    // The service is not answering; the poll goes on, and the stream is read again below.
  }
  setTimeout(listen, 1000);
}

async function load() {
  // Shows the service's page, or the page that says the service is not running and keeps trying until it is. The page reloads itself when the
  // service runs a version other than the one it was loaded from (issue 131).
  clearTimeout(retry);
  if (!window) return;
  if (await answers()) {
    if (!window.webContents.getURL().startsWith(ORIGIN)) await window.loadURL(SERVICE).catch(() => {});
    return;
  }
  if (!window.webContents.getURL().startsWith("file:")) await window.loadFile(path.join(__dirname, "offline.html")).catch(() => {});
  retry = setTimeout(load, 2000);
}

async function start() {
  step("ready");
  app.setAppUserModelId("OrreriumStudios.AssociateProducer");
  firstRun();
  // The page asks for no camera, microphone, location or notification, so every such request is refused.
  session.defaultSession.setPermissionRequestHandler((contents, permission, done) => done(false));
  const hidden = process.argv.includes("--hidden");
  window = new BrowserWindow({
    width: 1100, height: 860, minWidth: 520, minHeight: 480, show: !hidden && !OFFSCREEN, backgroundColor: "#16181c", icon: ICON, title: app.getName(), autoHideMenuBar: true,
    ...(OFFSCREEN ? { x: -32000, y: -32000, skipTaskbar: true } : {}),
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, preload: path.join(__dirname, "preload.js") },
  });
  step("window made");
  if (OFFSCREEN && !hidden) window.showInactive();
  window.setMenu(null);
  // The window shows the service's page and its own offline page and nothing else: a link elsewhere opens in the browser, and no page opens a window.
  // The shell loads the offline page itself, so no navigation goes to a file: address; a file dropped where the page does not take it would replace the chat page, and is refused (issue 113).
  window.webContents.on("will-navigate", (event, url) => {
    if (new URL(url).origin !== ORIGIN) {
      event.preventDefault();
      if (/^https?:/.test(url)) shell.openExternal(url);
    }
  });
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });
  window.webContents.on("did-fail-load", (event, code, text, url, main) => { if (main) retry = setTimeout(load, 500); });
  // Closing keeps the window in the tray; Quit in the tray ends it.
  window.on("focus", () => window.flashFrame(false));
  window.on("close", event => {
    if (!quitting) {
      event.preventDefault();
      window.hide();
    }
  });

  if (!OFFSCREEN) {
    tray = new Tray(ICON);
    tray.setToolTip(app.getName());
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: "Open", click: show },
      { label: "Start at sign-in", type: "checkbox", checked: app.getLoginItemSettings(atSignIn()).openAtLogin, click: item => app.setLoginItemSettings({ openAtLogin: item.checked, ...atSignIn() }) },
      { type: "separator" },
      { label: "Quit", click: () => { quitting = true; app.quit(); } },
    ]));
    tray.on("click", show);
  }

  ipcMain.handle("start-service", () => { startService(); load(); });
  if (restartIfNewer()) return;
  setInterval(restartIfNewer, UPDATE);
  if (!(await answers())) startService();
  await load();
  setInterval(look, LOOK);
  look();
  listen();
}

app.on("before-quit", () => { quitting = true; });
// With its window hidden the app stays in the tray.
app.on("window-all-closed", () => {});
