import ctypes
import ctypes.wintypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

from playwright.sync_api import Error as PlaywrightError, sync_playwright

# Usage: py -3.13 tests/test_producer_app.py, after `npm ci` and `npm run build` in app\
# Starts the real packaged window program, app\dist\win-unpacked\Artemis.exe, against the real service with a stand-in for the agent run, and drives
# its real window through the browser engine's own debugging port (Chrome DevTools Protocol): the page it opens with, a typed message, the window's
# thread answering, close to the tray, a second start, and the page it shows while the service is down.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import producer, producer_store

APP = os.path.join(HERE, "..", "app")
EXE = os.path.join(APP, "dist", "win-unpacked", "Artemis.exe")
REPORT = "# Morning report\nBuilt at 2026-12-10T08:00:00-08:00 from the records.\n\n# Beam\n- **Merged:** pull request #30 \"Moth wings locked\" (`approved/LEDGER.md:30`)\n"
user = ctypes.windll.user32
user.IsWindowVisible.argtypes = [ctypes.c_void_p]
user.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
user.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
ctypes.windll.kernel32.OpenProcess.restype = ctypes.c_void_p
# The setting that has the app put its window off the screen, out of the taskbar and the tray (issue 170): every start in this file carries it, so the
# sessions that run the suite on JP's PC never show him a window.
TEST_WINDOW = {"ARTEMIS_TEST_WINDOW": "offscreen"}
# The seconds a start of the app may take to open its debugging port and its page, Playwright's own default for a browser's start (180 s, the
# timeout of browserType.launch). Issue 187: in a full run on JP's PC a start at times waits on its own files, with the processor idle, for over
# 20 s: measured 2026-12-11, 12.9 s before its main script ran and 23.6 s to its page in 1 start, 52.5 s to its page in another.
START = 180


def agent(prompt, resume=None):
    # Stands in for the agent run.
    return {"text": "Aimia stands at **step 2**.", "cost_usd": 0.5, "usage": {"input_tokens": 10}, "turns": 2, "session": "run-1"}


# True when this test runs in a signed-in session with a desktop; the check's runner is a service in session 0 and has none.
SESSION = ctypes.c_ulong()
ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(SESSION))
DESKTOP = SESSION.value != 0
WINDOWS = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)


def window_state(pid):
    # Whether the app's window exists, shows, and has a thread that answers a message within 2 seconds.
    found = window_of(pid)
    if not found:
        return False, False, False
    result = ctypes.c_size_t()
    return True, bool(user.IsWindowVisible(found)), bool(user.SendMessageTimeoutW(found, 0, 0, 0, 2, 2000, ctypes.byref(result)))


def window_of(pid):
    # The window titled with the app's name that the started program owns. It is found by its program and not by its title alone, so a window of the same name that JP has open is never taken for it.
    found = []

    def each(handle, _):
        owner, title = ctypes.c_ulong(), ctypes.create_unicode_buffer(64)
        user.GetWindowThreadProcessId(ctypes.c_void_p(handle), ctypes.byref(owner))
        user.GetWindowTextW(ctypes.c_void_p(handle), title, 64)
        if owner.value == pid and title.value == "Artemis":
            found.append(handle)
        return True

    user.EnumWindows(WINDOWS(each), None)
    return found[0] if found else None


def cpu_seconds(pid):
    # The processor time a process has used, kernel and user, in seconds, or None when it cannot be read: near 0 while it waits, more while it works.
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    times = (ctypes.c_ulonglong * 4)()
    try:
        if not ctypes.windll.kernel32.GetProcessTimes(ctypes.c_void_p(handle), *[ctypes.byref(times, 8 * index) for index in range(4)]):
            return None
        return round((times[2] + times[3]) / 1e7, 2)
    finally:
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))


def children(pid):
    # The ids of the processes a process started, as Windows lists them now.
    listed = subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"(Get-CimInstance Win32_Process -Filter 'ParentProcessId={int(pid)}').ProcessId"], capture_output=True, text=True)
    return [line.strip() for line in listed.stdout.splitlines() if line.strip()]


def on_screen(handle):
    # The part of the window that lies on the screen JP sees, as left, top, right, bottom, or None. The screen is every monitor together (the virtual
    # screen) and always the point (0, 0), so a desktop that reports no monitor, as on the check's runner, still has the place a window opens by default.
    rect = (ctypes.c_long * 4)()
    user.GetWindowRect(ctypes.c_void_p(handle), rect)
    left, top = user.GetSystemMetrics(76), user.GetSystemMetrics(77)
    screen = (min(left, 0), min(top, 0), max(left + user.GetSystemMetrics(78), 1), max(top + user.GetSystemMetrics(79), 1))
    shared = (max(rect[0], screen[0]), max(rect[1], screen[1]), min(rect[2], screen[2]), min(rect[3], screen[3]))
    return shared if shared[0] < shared[2] and shared[1] < shared[3] else None


def present(page, selector, seconds=30):
    # Waits until the page holds the element, asking the page at intervals. With no screen, as on the check's runner, the engine draws no frames, and a wait that follows the drawing never ends.
    ends = time.time() + seconds
    while time.time() < ends:
        try:
            if page.evaluate("selector => !!document.querySelector(selector)", selector):
                return page
        except PlaywrightError:
            pass  # The window moved to another address while it was asked; the next ask reaches the new page.
        time.sleep(0.2)
    held = page.evaluate("[document.hasFocus(), document.activeElement && document.activeElement.className, document.querySelector('#main .conv .box')?.value, document.querySelector('#main .conv .send')?.disabled, document.getElementById('live-text')?.textContent, document.querySelector('#main .conv .log')?.innerHTML]")
    raise AssertionError(f"the page never held {selector}; focus, active element, message box, send off, status and log: {held}")


def wait_for(check, seconds=20):
    ends = time.time() + seconds
    while time.time() < ends:
        if check():
            return True
        time.sleep(0.25)
    return False


class AppCase(unittest.TestCase):
    def setUp(self):
        self.assertTrue(os.path.isfile(EXE), f"{EXE} is not built: run npm ci and npm run build in app")
        data, producer.DATA = producer.DATA, os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", data)
        self.addCleanup(producer.WORKING.clear)
        producer.write_atomic(producer.file("report.md"), REPORT)
        # Issue 187: no port is picked free and let go for a program to take later, since in a full run another test file's server can take it in
        # between, and then the app cannot open its debugging port and goes on without it. The service's socket is bound here and held, answering
        # nothing until serve() runs it, and the app picks its own debugging port and names it in its profile (debug_port()).
        self.server = producer.serve(agent, port=0)
        self.port, self.profile = self.server.server_address[1], tempfile.mkdtemp()
        self.procs, self.last = [], None
        self.play = sync_playwright().start()
        self.addCleanup(self.stop)

    def serve(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def launch(self, *extra):
        # The program's window opens off the screen, out of the taskbar and the tray, so no test shows a window on JP's screen.
        env = {**os.environ, "ARTEMIS_URL": f"http://127.0.0.1:{self.port}/", **TEST_WINDOW}
        # The program's own output goes to a file in its profile, so a test that fails to reach it can say what the program reported.
        with open(os.path.join(self.profile, f"output-{len(self.procs)}.txt"), "wb") as output:
            # The browser engine's own log, with its time stamps, goes there too (16 lines for a whole start), so a stall shows the last step it reached (issue 187).
            proc = subprocess.Popen([EXE, "--remote-debugging-port=0", f"--user-data-dir={self.profile}", "--enable-logging=stderr", "--v=1", *extra], env=env, stdout=output, stderr=output)
        self.procs.append(proc)
        return proc

    def said(self):
        # Each started program's exit code (None while it runs) and the last lines it wrote, for a failure message.
        told = []
        for number, proc in enumerate(self.procs):
            with open(os.path.join(self.profile, f"output-{number}.txt"), "rb") as output:
                lines = [line for line in output.read().decode("utf-8", "replace").splitlines() if line.strip()]
            told.append(f"program {number}: exit {proc.poll()}, processor seconds {cpu_seconds(proc.pid)}, processes under it {len(children(proc.pid))}, output: {' | '.join(line[:200] for line in lines[-12:])}")
        return "; ".join(told)

    def debug_port(self):
        # The debugging port the app opened, from the first line of the file DevToolsActivePort the browser engine writes into its profile once the
        # port is open; None before then.
        try:
            with open(os.path.join(self.profile, "DevToolsActivePort"), encoding="utf-8") as f:
                first = f.readline().strip()
        except OSError:
            return None
        return int(first) if first.isdigit() else None

    def page(self):
        # The real window's page, reached through the app's debugging port.
        def ready():
            try:
                return bool(self.debug_port() and json.loads(urllib.request.urlopen(f"http://127.0.0.1:{self.debug_port()}/json", timeout=2).read()))
            except OSError:
                return False
        self.assertTrue(wait_for(ready, START), f"the app did not open its debugging port with its page in {START} s; {self.said()}")
        found = []

        def listed():
            # The port can answer before the window's page exists, and a connection lists only the pages that existed when it was made, so each look connects anew.
            # The connection gets the same bound as the start: on the check's runner, under load, the browser engine took over Playwright's default of 30 s to answer it (issue 187).
            browser = self.play.chromium.connect_over_cdp(f"http://127.0.0.1:{self.debug_port()}", timeout=START * 1000)
            if browser.contexts and browser.contexts[0].pages:
                found.append(browser.contexts[0].pages[0])
                return True
            browser.close()
            return False
        self.assertTrue(wait_for(listed, START), f"the app listed no page in {START} s; {self.said()}")
        self.last = found[0]
        return self.last

    def state(self, pid):
        # Whether the app's window exists, shows and answers. With no desktop, as on the check's runner, Windows reports no window as showing, so there a window that exists counts as showing; the 2 tests of hiding and showing run only where a desktop is.
        # Each look also fails the test when the window lies on the screen (issue 170).
        exists, visible, answers = window_state(pid)
        if exists:
            self.assertIsNone(on_screen(window_of(pid)), "the app's window lies on the screen")
        return exists, visible if DESKTOP else exists, answers

    def stop(self):
        for proc in self.procs:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/pid", str(proc.pid), "/t", "/f"], capture_output=True)
        self.play.stop()
        self.server.shutdown()
        self.server.server_close()

    def test_the_real_window_opens_on_the_report_takes_a_typed_message_and_keeps_answering(self):
        self.serve()
        pid = self.launch().pid
        page = self.page()
        present(page, "#main .conv .opening h1")
        self.assertEqual(page.title(), "Artemis")
        # The conversation opens with the short summary of the report (issue 127).
        self.assertIn("Beam: 1 merged", page.inner_text("#main .conv .opening"))
        self.assertTrue(wait_for(lambda: self.state(pid) == (True, True, True)), self.state(pid))
        # The test's window is off the screen, so JP never sees it.
        rect = ctypes.wintypes.RECT()
        user.GetWindowRect(ctypes.c_void_p(window_of(pid)), ctypes.byref(rect))
        self.assertLess(rect.right, 0, "the test's window is on the screen")
        page.fill("#main .conv .box", "Where is Aimia?")
        # With no desktop, as on the check's runner, a key press sent to the window is at times lost, so Enter is pressed until the page takes the message.
        for _ in range(10):
            page.keyboard.press("Enter")
            if wait_for(lambda: page.input_value("#main .conv .box") == "", seconds=2):
                break
        present(page, "#main .conv .log .a strong")
        self.assertEqual(page.inner_text("#main .conv .log .a"), "Aimia stands at step 2.")
        box = page.evaluate("(() => { const r = document.querySelector('#main .conv .box').getBoundingClientRect(); return [r.top > 0, r.bottom <= window.innerHeight]; })()")
        self.assertEqual(box, [True, True])
        # The page cannot reach Node, and the shell hands it 2 calls only: start the service, and the path of a dropped file (issue 113).
        self.assertEqual(page.evaluate("[typeof require, typeof process, Object.keys(window.shell).join()]"), ["undefined", "undefined", "startService,pathOf"])
        for _ in range(3):
            self.assertEqual(self.state(pid), (True, True, True))
            time.sleep(1)

    def test_every_window_the_file_starts_is_shown_off_the_screen_and_never_takes_the_focus(self):
        # Issue 170: a start of the app in this file never shows JP a window, and Windows still counts the window as shown, so the tests of hiding and showing judge it.
        self.serve()
        pid = self.launch().pid
        present(self.page(), "#main .conv .opening h1")
        self.assertTrue(wait_for(lambda: window_state(pid)[:2] == (True, DESKTOP)), window_state(pid))
        handle = window_of(pid)
        self.assertIsNone(on_screen(handle))
        self.assertNotEqual(user.GetForegroundWindow(), handle)

    def test_a_pasted_or_dropped_picture_lands_in_the_message_and_no_file_address_replaces_the_page(self):
        # Issue 113. A picture made in the page has no path on disk, so the shell gives none and the page saves it through the service, as it does a paste.
        self.serve()
        self.launch()
        page = self.page()
        present(page, "#main .conv .opening h1")
        picture = "new File([new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10])], 'shot.png', { type: 'image/png' })"
        page.evaluate(f"(() => {{ const dt = new DataTransfer(); dt.items.add({picture}); document.querySelector('#main .conv .box').dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }})); }})()")
        self.assertTrue(wait_for(lambda: "pasted-" in page.input_value("#main .conv .box")), page.input_value("#main .conv .box"))
        pasted = page.input_value("#main .conv .box").strip().strip('"')
        self.assertEqual(os.path.dirname(pasted), producer.file("work"))
        self.assertTrue(os.path.isfile(pasted))
        page.evaluate(f"(() => {{ const dt = new DataTransfer(); dt.items.add({picture}); document.body.dispatchEvent(new DragEvent('drop', {{ dataTransfer: dt, bubbles: true, cancelable: true }})); }})()")
        self.assertTrue(wait_for(lambda: page.input_value("#main .conv .box").count("pasted-") == 2), page.input_value("#main .conv .box"))
        self.assertEqual(len(os.listdir(producer.file("work"))), 2)
        page.evaluate("location.href = 'file:///C:/Windows/win.ini'")
        time.sleep(2)
        self.assertTrue(page.url.startswith(f"http://127.0.0.1:{self.port}/"), page.url)
        self.assertIn("pasted-", page.input_value("#main .conv .box"))

    @unittest.skipUnless(DESKTOP, "hiding and showing a window can be seen only in a session with a desktop")
    def test_closing_keeps_it_in_the_tray_and_a_second_start_brings_the_same_window_back(self):
        self.serve()
        first = self.launch()
        present(self.page(), "#main .conv .opening h1")
        self.assertTrue(wait_for(lambda: self.state(first.pid)[1]))
        user.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        user.PostMessageW(ctypes.c_void_p(window_of(first.pid)), 0x0010, 0, 0)
        self.assertTrue(wait_for(lambda: self.state(first.pid)[:2] == (True, False)), self.state(first.pid))
        self.assertIsNone(first.poll())
        second = self.launch()
        self.assertEqual(second.wait(START), 0)
        self.assertTrue(wait_for(lambda: self.state(first.pid) == (True, True, True)), self.state(first.pid))
        self.assertIsNone(first.poll())

    @unittest.skipUnless(DESKTOP, "hiding and showing a window can be seen only in a session with a desktop")
    def test_started_hidden_it_sits_in_the_tray_and_opens_when_started_again(self):
        self.serve()
        first = self.launch("--hidden")
        present(self.page(), "#main .conv .opening h1")
        time.sleep(1)
        # Each check names the step and the first window's state (exists, shows, answers) when it fails, so a failure keeps its evidence (issue 144).
        seen = self.state(first.pid)
        self.assertEqual(seen[:2], (True, False), f"started hidden, the window exists and does not show; it was {seen}")
        second = self.launch()
        try:
            code = second.wait(START)
        except subprocess.TimeoutExpired:
            code = f"still running after {START} seconds"
        self.assertEqual(code, 0, f"the second start hands over to the first and ends with 0; the first window was {self.state(first.pid)}, the first program's exit {first.poll()}; {self.said()}")
        self.assertTrue(wait_for(lambda: self.state(first.pid)[1]), f"the second start shows the first window; it was {self.state(first.pid)}")
        self.assertIsNone(first.poll(), f"the first program ended with {first.poll()}")

    def test_a_new_question_is_fetched_within_1_second_from_the_event_stream(self):
        # Issue 69: a session's question reaches JP in the same second. The fallback poll is set to 10 minutes, so only the event stream can make the app fetch the question that fast; the app's fetch is what raises the notification.
        seen = []
        real = producer.next_asked

        def watched():
            found = real()
            seen.append((time.monotonic(), found and found["id"]))
            return found

        producer.next_asked = watched
        self.addCleanup(setattr, producer, "next_asked", real)
        self.serve()
        os.environ["ARTEMIS_LOOK_MS"] = "600000"
        self.addCleanup(os.environ.pop, "ARTEMIS_LOOK_MS", None)
        self.launch("--hidden")
        present(self.page(), "#main .conv .opening h1")
        self.assertTrue(wait_for(lambda: len(seen) >= 1), "the app never asked for the question at its start")
        time.sleep(2)
        put = time.monotonic()
        one = producer_store.ask_for_session(producer.store(), "s-1", "Artemis: #7 A session", "May I push?", ["Allow", "Deny"], producer.stamp())
        self.assertTrue(wait_for(lambda: any(found == one for _, found in seen), 5), seen)
        fetched = min(at for at, found in seen if found == one)
        self.assertLess(fetched - put, 1.0)

    def test_with_the_service_down_it_says_so_and_shows_the_page_once_the_service_answers(self):
        pid = self.launch().pid
        page = self.page()
        present(page, "#start")
        self.assertIn("service is not running", page.inner_text("h1"))
        self.assertTrue(wait_for(lambda: self.state(pid) == (True, True, True)), self.state(pid))
        self.serve()
        present(page, "#main .conv .opening h1")
        self.assertTrue(page.url.startswith(f"http://127.0.0.1:{self.port}/"))

    def junction(self, link, target):
        # A junction, as install_release.ps1 makes `current`; removed after the test without touching what it names.
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", link, target], check=True, capture_output=True)
        self.addCleanup(subprocess.run, ["cmd.exe", "/c", "rmdir", link], capture_output=True)

    def restarted(self):
        # The window programs started again for version 9.9.9 from this test's profile, by their process ids.
        found = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='Artemis.exe'\" | Where-Object { $_.CommandLine -like '*restarted-for=9.9.9*' -and $_.CommandLine -like '*" + self.profile.replace("'", "''") + "*' } | ForEach-Object { $_.ProcessId }"], capture_output=True, text=True)
        return [int(one) for one in found.stdout.split()]

    def test_known_bad_the_window_program_restarts_onto_a_newer_installed_version(self):
        # Issue 131. Known bad: until issue 131 an open window kept its own version until JP quit it from the tray and started it again.
        with open(os.path.join(APP, "package.json"), encoding="utf-8") as f:
            own = json.load(f)["version"]
        built, folders = os.path.dirname(os.path.abspath(EXE)), tempfile.mkdtemp()
        self.junction(os.path.join(folders, own), built)
        self.junction(os.path.join(folders, "same"), os.path.join(folders, own))
        self.junction(os.path.join(folders, "9.9.9"), built)
        self.junction(os.path.join(folders, "current"), os.path.join(folders, "9.9.9"))
        self.serve()
        for name, value in (("ARTEMIS_UPDATE_MS", "500"), ("ARTEMIS_CURRENT", os.path.join(folders, "same"))):
            os.environ[name] = value
            self.addCleanup(os.environ.pop, name, None)
        # The control: while `current` names the program's own version, it stays as it is.
        first = self.launch()
        present(self.page(), "#main .conv .opening h1")
        time.sleep(3)
        self.assertIsNone(first.poll(), "the program ended with no newer version installed")
        subprocess.run(["taskkill", "/pid", str(first.pid), "/t", "/f"], capture_output=True)
        first.wait(20)
        # An install points `current` at a newer version: the open program starts again from it and ends.
        os.environ["ARTEMIS_CURRENT"] = os.path.join(folders, "current")
        second = self.launch()
        self.assertEqual(second.wait(30), 0)
        self.assertTrue(wait_for(lambda: self.restarted(), 30), "no program started again for 9.9.9")
        for pid in self.restarted():
            self.addCleanup(subprocess.run, ["taskkill", "/pid", str(pid), "/t", "/f"], capture_output=True)
        present(self.page(), "#main .conv .opening h1")
        # It starts only once for that version: the program started again is still running after its own looks.
        time.sleep(3)
        self.assertEqual(len(self.restarted()), 1)

    def test_the_app_carries_the_name_jp_gave_and_pinned_versions(self):
        with open(os.path.join(APP, "package.json"), encoding="utf-8") as f:
            package = json.load(f)
        self.assertEqual(package["build"]["productName"], producer.CONFIG["name"])
        for name, version in package["devDependencies"].items():
            self.assertRegex(version, r"^\d+\.\d+\.\d+$", name)
        self.assertTrue(os.path.isfile(os.path.join(APP, "package-lock.json")))


if __name__ == "__main__":
    unittest.main(verbosity=1)
