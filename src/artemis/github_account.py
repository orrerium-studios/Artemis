import datetime
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

# The user's own sign-in to GitHub (issue 177; JP, 2026-12-10: "It should also direct people to sign into and link their github"): GitHub's
# device flow for apps (OAuth 2.0 Device Authorization Grant, RFC 8628, as GitHub's "Authorizing OAuth apps" gives it). Artemis shows a code and
# opens github.com/login/device, the user approves there, and no password or token is typed into Artemis. The token lives only in the operating
# system's credential store, read at run time and never printed or written to a file (C132; StudioPolicy docs/AI_POLICY.md rule 1). The user picks
# the accounts and organizations whose repositories the views show. What the views read (GET /github) is only what the service holds: GitHub is
# asked by the service's own loop and right after a sign-in, never while a view opens (JP, docs/DECISIONS.md:51; RFC 5861 stale-while-revalidate).
from artemis import producer

SPEC = producer.AUDIT["github"]
GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# GitHub's own words for the end of a device flow that is not an approval, as the user reads them.
ENDED = {
    "access_denied": "The sign-in was denied on GitHub. Sign in again to link your account.",
    "expired_token": "The code expired before it was approved on GitHub. Sign in again for a new code.",
    "device_flow_disabled": "Artemis's GitHub app does not have Device Flow enabled, so it cannot sign anyone in yet.",
    "incorrect_client_credentials": "GitHub does not know Artemis's GitHub app (its client ID), so it cannot sign anyone in yet.",
    "unsupported_grant_type": "GitHub refused the sign-in's grant type.",
    "incorrect_device_code": "GitHub does not know the sign-in's code. Sign in again for a new code.",
}
NO_APP = "Artemis's GitHub app is not registered yet (artemis.json, github.client_id), so it cannot sign anyone in to GitHub."
REVOKED = "GitHub no longer accepts Artemis's sign-in: the token was revoked or has expired. Sign in again to link your account."
LOCK = threading.RLock()
# What the service holds of the sign-in: the flow waiting for approval, the account and its choices once GitHub was last asked, when that was, and
# the last problem the user should read.
HELD = {"pending": None, "login": "", "choices": [], "checked": 0.0, "problem": ""}


class VaultError(RuntimeError):
    pass


class WindowsVault:
    # Generic credentials of Windows Credential Manager, kept for this Windows account on this PC (the store StudioPolicy's
    # scripts/github_app_token.py keeps the studio's GitHub App key in).
    TYPE_GENERIC, PERSIST_LOCAL_MACHINE, NOT_FOUND = 1, 2, 1168

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class Credential(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

        self.ctypes, self.Credential = ctypes, Credential
        self.advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        self.advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
        self.advapi.CredReadW.restype = wintypes.BOOL
        self.advapi.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
        self.advapi.CredWriteW.restype = wintypes.BOOL
        self.advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self.advapi.CredDeleteW.restype = wintypes.BOOL
        self.advapi.CredFree.argtypes = [ctypes.c_void_p]
        self.advapi.CredFree.restype = None

    def read(self, target):
        # The credential's user name and secret, or None when there is none.
        ctypes = self.ctypes
        found = ctypes.POINTER(self.Credential)()
        if not self.advapi.CredReadW(target, self.TYPE_GENERIC, 0, ctypes.byref(found)):
            code = ctypes.get_last_error()
            if code == self.NOT_FOUND:
                return None
            raise VaultError(f"Windows Credential Manager could not read {target}: error {code}.")
        try:
            entry = found.contents
            return entry.UserName or "", bytes(entry.CredentialBlob[:entry.CredentialBlobSize]).decode("utf-8")
        finally:
            self.advapi.CredFree(found)

    def write(self, target, user, secret):
        ctypes = self.ctypes
        data = secret.encode("utf-8")
        blob = (ctypes.c_ubyte * max(len(data), 1)).from_buffer_copy(data or b"\0")
        entry = self.Credential(Type=self.TYPE_GENERIC, TargetName=target, CredentialBlobSize=len(data), CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)), Persist=self.PERSIST_LOCAL_MACHINE, UserName=user)
        if not self.advapi.CredWriteW(ctypes.byref(entry), 0):
            raise VaultError(f"Windows Credential Manager could not write {target}: error {ctypes.get_last_error()}.")

    def delete(self, target):
        if not self.advapi.CredDeleteW(target, self.TYPE_GENERIC, 0) and self.ctypes.get_last_error() != self.NOT_FOUND:
            raise VaultError(f"Windows Credential Manager could not delete {target}: error {self.ctypes.get_last_error()}.")


class NoVault:
    # Where the operating system has no credential store Artemis can use, nobody is signed in and a sign-in says why.
    def read(self, target):
        return None

    def write(self, target, user, secret):
        raise VaultError("This operating system has no credential store Artemis can keep a GitHub sign-in in.")

    def delete(self, target):
        return None


VAULT = WindowsVault() if sys.platform == "win32" else NoVault()


def send(method, url, fields=None, token=None):
    # 1 request to GitHub: the HTTP status and the JSON it answered with, or status 0 and the reason when GitHub could not be reached. A token
    # goes only in the Authorization header; nothing here prints or keeps it.
    headers = {"Accept": "application/json", "User-Agent": "Artemis", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = urllib.parse.urlencode(fields).encode() if fields is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=SPEC["timeout_seconds"]) as answer:
            return answer.status, json.loads(answer.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8") or "null")
        except ValueError:
            return error.code, None
    except (OSError, ValueError) as error:
        return 0, {"error": "unreachable", "error_description": str(error)}


# What the module calls to reach GitHub, to wait and to wait for an approval in a thread of its own; the tests put stand-ins in their place.
SEND = send
SLEEP = time.sleep
LAUNCH = lambda flow: threading.Thread(target=finish, args=(flow,), daemon=True).start()


def stored():
    # The signed-in account and its token, or None. The token is returned to the caller only, to put in a request or a program's environment.
    try:
        return VAULT.read(SPEC["credential"])
    except VaultError as error:
        with LOCK:
            HELD["problem"] = str(error)
        return None


def owners():
    return list(producer.load("github_owners", []))


def shows(slug):
    # Whether the views show the GitHub records of a repository: every one until the user picks, then those of the accounts and organizations picked.
    picked = {one.lower() for one in owners()}
    return not picked or (slug or "").split("/")[0].lower() in picked


def state():
    # What the views read, from what the service holds alone: no request to GitHub is made here.
    held = stored()
    with LOCK:
        pending = HELD["pending"]
        return {
            "signed_in": held is not None,
            "login": (held[0] if held else "") or HELD["login"],
            "owners": owners(),
            "choices": list(HELD["choices"]) if held else [],
            "pending": {key: pending[key] for key in ("user_code", "verification_uri", "expires_at")} if pending else None,
            "problem": HELD["problem"],
            "registered": bool(SPEC["client_id"]),
        }


def env():
    # The environment for a gh command that reads GitHub for the views: the user's token as GH_TOKEN once signed in, or None for gh's own sign-in.
    held = stored()
    return {**os.environ, "GH_TOKEN": held[1]} if held else None


def start(opener=None):
    # Begins a device flow: asks GitHub for a code, holds it and waits for the user's approval in a thread of its own. Returns the state, with the
    # code to show while it waits, or the problem.
    if not SPEC["client_id"]:
        with LOCK:
            HELD["problem"] = NO_APP
        return state()
    status, answer = SEND("POST", SPEC["device_code_url"], {"client_id": SPEC["client_id"], "scope": SPEC["scopes"]})
    if status != 200 or not isinstance(answer, dict) or "device_code" not in answer:
        error = (answer or {}).get("error", "") if isinstance(answer, dict) else ""
        with LOCK:
            HELD["problem"] = ENDED.get(error) or f"GitHub did not give a sign-in code (HTTP {status}{', ' + error if error else ''})."
        producer.journal([{"at": producer.stamp(), "kind": "github_signin_failed", "status": status, "error": error}])
        return state()
    flow = {
        "device_code": answer["device_code"],
        "user_code": answer["user_code"],
        "verification_uri": answer.get("verification_uri") or "https://github.com/login/device",
        "interval": int(answer.get("interval") or 5),
        "deadline": time.time() + int(answer.get("expires_in") or 900),
    }
    flow["expires_at"] = producer.stamp(producer.now() + datetime.timedelta(seconds=int(answer.get("expires_in") or 900)))
    with LOCK:
        HELD["pending"], HELD["problem"] = flow, ""
    producer.journal([{"at": producer.stamp(), "kind": "github_signin_started"}])
    if opener:
        opener(flow["verification_uri"])
    LAUNCH(flow)
    return state()


def finish(flow):
    # Asks GitHub at the interval it set whether the user approved, until they approve or deny or the code expires (RFC 8628, section 3.5).
    # Returns how it ended: "approved", the error GitHub gave, or "replaced" when a newer sign-in or a sign-out took its place.
    while True:
        SLEEP(flow["interval"])
        with LOCK:
            if HELD["pending"] is not flow:
                return "replaced"
        if time.time() > flow["deadline"]:
            return end(flow, "expired_token")
        status, answer = SEND("POST", SPEC["token_url"], {"client_id": SPEC["client_id"], "device_code": flow["device_code"], "grant_type": GRANT})
        answer = answer if isinstance(answer, dict) else {}
        if answer.get("access_token"):
            return approved(flow, answer["access_token"])
        error = answer.get("error", "")
        if error == "authorization_pending" or status == 0:
            continue
        if error == "slow_down":
            flow["interval"] = int(answer.get("interval") or flow["interval"] + 5)
            continue
        return end(flow, error or f"http_{status}")


def end(flow, error):
    with LOCK:
        if HELD["pending"] is not flow:
            return "replaced"
        HELD["pending"] = None
        HELD["problem"] = ENDED.get(error) or f"GitHub ended the sign-in ({error})."
    producer.journal([{"at": producer.stamp(), "kind": "github_signin_ended", "error": error}])
    return error


def approved(flow, token):
    # Keeps the token in the credential store under the account it belongs to, then reads the account's choices.
    status, user = SEND("GET", SPEC["api"] + "/user", token=token)
    login = user.get("login", "") if status == 200 and isinstance(user, dict) else ""
    with LOCK:
        if HELD["pending"] is not flow:
            return "replaced"
        HELD["pending"] = None
        try:
            VAULT.write(SPEC["credential"], login, token)
        except VaultError as error:
            HELD["problem"] = str(error)
            return "vault"
        HELD["login"], HELD["problem"] = login, ""
    producer.journal([{"at": producer.stamp(), "kind": "github_signed_in", "login": login}])
    check(force=True)
    return "approved"


def check(force=False):
    # Asks GitHub, at most once in check_seconds unless forced, whether the token still holds, and reads the account and the organizations it
    # can choose from. A token GitHub refuses (HTTP 401) is dropped and the user is told to sign in again; GitHub out of reach changes nothing.
    held = stored()
    if held is None:
        return False
    with LOCK:
        if not force and time.time() - HELD["checked"] < SPEC["check_seconds"]:
            return True
        HELD["checked"] = time.time()
    status, user = SEND("GET", SPEC["api"] + "/user", token=held[1])
    if status == 401:
        try:
            VAULT.delete(SPEC["credential"])
        except VaultError:
            pass
        with LOCK:
            HELD.update(login="", choices=[], problem=REVOKED)
        producer.journal([{"at": producer.stamp(), "kind": "github_token_refused", "login": held[0]}])
        return False
    if status != 200 or not isinstance(user, dict):
        return True
    status, orgs = SEND("GET", SPEC["api"] + "/user/orgs?per_page=100", token=held[1])
    choices = [{"login": user.get("login", ""), "kind": "user"}]
    choices += [{"login": one.get("login", ""), "kind": "org"} for one in (orgs if status == 200 and isinstance(orgs, list) else []) if one.get("login")]
    with LOCK:
        HELD.update(login=user.get("login", ""), choices=choices)
    return True


def pick(chosen):
    # Keeps the accounts and organizations whose repositories the views show; each must be 1 of the signed-in account's choices. Returns the
    # reason when one is not, and nothing is kept then.
    with LOCK:
        known = {one["login"].lower(): one["login"] for one in HELD["choices"]}
    names = [one.strip() for one in chosen if one.strip()]
    stray = [one for one in names if one.lower() not in known]
    if stored() is None:
        return "Sign in to GitHub before picking accounts and organizations."
    if stray:
        return f"{', '.join(stray)} {'is' if len(stray) == 1 else 'are'} not among the signed-in account's accounts and organizations."
    kept = [known[one.lower()] for one in names]
    producer.save("github_owners", kept)
    producer.journal([{"at": producer.stamp(), "kind": "github_owners", "owners": kept}])
    return ""


def sign_out():
    # Drops the token from the credential store and what the service holds of the account; the picks stay for the next sign-in. Revoking
    # Artemis's access on GitHub itself is done in GitHub's Settings > Applications.
    held = stored()
    try:
        VAULT.delete(SPEC["credential"])
    except VaultError as error:
        return str(error)
    with LOCK:
        HELD.update(pending=None, login="", choices=[], checked=0.0, problem="")
    producer.journal([{"at": producer.stamp(), "kind": "github_signed_out", "login": held[0] if held else ""}])
    return ""


def sign_in_here(ask=input, say=print, opener=webbrowser.open):
    # `artemis setup`'s sign-in, in the terminal: the code, GitHub's page opened in the browser, the wait for approval, then the user's picks.
    held = stored()
    if held is not None and check(force=True):
        return f"Signed in to GitHub as {HELD['login'] or held[0]}."
    if not SPEC["client_id"]:
        return NO_APP

    def show(uri):
        # The code, then GitHub's page in the browser, before the wait for approval begins.
        say(f"Sign in to GitHub: enter the code {HELD['pending']['user_code']} at {uri}, which opens in your browser now.")
        opener(uri)

    start(opener=show)
    while True:
        with LOCK:
            if HELD["pending"] is None:
                break
        SLEEP(1)
    if stored() is None:
        return HELD["problem"]
    choices = state()["choices"]
    say("Accounts and organizations whose repositories Artemis can show: " + ", ".join(one["login"] for one in choices))
    try:
        words = ask("Type the ones to show, separated by commas, or press Enter for all of them: ").strip()
    except EOFError:
        # With no one at the terminal, every one is shown; Settings > GitHub changes it.
        words = ""
    problem = pick([one for one in words.split(",")]) if words else pick([one["login"] for one in choices])
    return problem or f"Signed in to GitHub as {HELD['login']}; Artemis shows the repositories of {', '.join(owners())}."
