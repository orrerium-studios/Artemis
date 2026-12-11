# The PC's processor load as the supervisor reads it (issue 245): 1 reading of Windows' system times every cpu_sample_seconds, kept for
# cpu_average_seconds, so a start or resume is held on the average of the last 60 seconds and not on 1 second of it (a moving average, as
# the load average of Unix is). When the average stays at or over cpu_target for cpu_over_minutes, the journal records the measurement
# once and the status line shows it until the average falls under the target again.
import collections
import ctypes
import threading
import time

from artemis import producer

SPEC = producer.AUDIT["supervisor"]


def times():
    # Windows' idle and total processor time so far, in 100-nanosecond units (GetSystemTimes, whose kernel time holds the idle time).
    from ctypes import wintypes
    idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    try:
        read = ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    except AttributeError as error:
        raise OSError("GetSystemTimes is not on this system") from error
    if not read:
        raise OSError("GetSystemTimes failed")
    idle, kernel, user = [one.dwHighDateTime << 32 | one.dwLowDateTime for one in (idle, kernel, user)]
    return idle, kernel + user


def share(first, last):
    # The share of the processors in use between 2 readings, in percent; None when no time passed between them.
    idle, total = last[0] - first[0], last[1] - first[1]
    return round(100 * (total - idle) / total) if total > 0 else None


class Meter:
    # The readings of the last cpu_average_seconds and how long their average has stayed at or over the target.
    def __init__(self, reader=None, clock=None, journal=None):
        self.reader, self.clock, self.journal = reader or times, clock or time.monotonic, journal or producer.journal
        self.samples, self.lock = collections.deque(), threading.Lock()
        self.over_since, self.told = None, False

    def sample(self):
        # Takes 1 reading, drops each reading older than the window but the newest of them, which the average starts from, and returns the average.
        try:
            reading = self.reader()
        except OSError:
            return None
        at = self.clock()
        with self.lock:
            self.samples.append((at, reading))
            while len(self.samples) > 2 and self.samples[1][0] <= at - SPEC["cpu_average_seconds"]:
                self.samples.popleft()
        value = self.average()
        self.watch(value, at)
        return value

    def average(self):
        # The share of the processors in use over the readings kept, the last cpu_average_seconds once that long was read; None before 2 readings.
        with self.lock:
            if len(self.samples) < 2:
                return None
            return share(self.samples[0][1], self.samples[-1][1])

    def watch(self, value, at):
        # Journals once when the average has stayed at or over the target for cpu_over_minutes, and once when it falls under it again.
        if value is not None and value >= SPEC["cpu_target"]:
            self.over_since = at if self.over_since is None else self.over_since
            if not self.told and at - self.over_since >= 60 * SPEC["cpu_over_minutes"]:
                self.told = True
                self.journal([{"at": producer.stamp(), "kind": "processors over target", "percent": value, "target": SPEC["cpu_target"], "minutes": SPEC["cpu_over_minutes"],
                               "why": "Artemis starts and resumes no session until the average falls under the target"}])
            return
        if self.told and value is not None:
            self.journal([{"at": producer.stamp(), "kind": "processors under target", "percent": value, "target": SPEC["cpu_target"]}])
        if value is not None:
            self.over_since, self.told = None, False

    def over(self):
        # (the average, the whole minutes it has stayed at or over the target) once that is cpu_over_minutes or more, else None.
        value = self.average()
        if not self.told or value is None or self.over_since is None:
            return None
        return value, int((self.clock() - self.over_since) // 60)


METER = Meter()
THREAD = None
START = threading.Lock()


def start():
    # Starts the readings on a thread of their own, once in a process.
    global THREAD
    with START:
        if THREAD is None or not THREAD.is_alive():
            THREAD = threading.Thread(target=run, name="processor load", daemon=True)
            THREAD.start()


def run():
    while True:
        try:
            METER.sample()
        except Exception as error:  # A reading that fails leaves the next one to come.
            try:
                producer.journal([{"at": producer.stamp(), "kind": "load_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
            except Exception:
                pass
        time.sleep(SPEC["cpu_sample_seconds"])


def cpu_load(seconds=1.0):
    # The share of the processors in use over the last cpu_average_seconds, in percent. Before the readings cover 2 moments, as in the first
    # seconds of the service, it is the share over 1 second; 0 when Windows cannot be read.
    start()
    value = METER.average()
    if value is not None:
        return value
    try:
        first = times()
        time.sleep(seconds)
        return share(first, times()) or 0
    except OSError:
        return 0


def status():
    # What the status line says while the processors have stayed over the target, or "" (issue 245).
    found = METER.over()
    if not found:
        return ""
    return f"Processors: {found[0]}% in use over the last {SPEC['cpu_average_seconds']} seconds, at or over the {SPEC['cpu_target']}% target for {found[1]} minutes, so Artemis starts and resumes no session."
