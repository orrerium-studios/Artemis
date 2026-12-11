// The user's sign-in to GitHub in the window (issue 177; JP, 2026-12-10: "It should also direct people to sign into and link their github").
// ArtemisGitHub.settings(element) draws Settings' GitHub section: who is signed in with Sign out and Change, the accounts and organizations whose
// repositories Artemis shows, and while a sign-in waits, GitHub's code with the button that opens github.com/login/device. ArtemisGitHub.needed(element)
// draws, while nobody is signed in, the line that says a view needs GitHub with a Sign in button, and nothing once signed in. Each reads only
// GET /github, which answers from what the service holds, and touches nothing outside its element.
(function () {
  "use strict";
  const plain = text => String(text == null ? "" : text).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const read = async () => (await fetch("/github", { cache: "no-store" })).json();
  const post = (path, fields) => fetch(path, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(fields || {}).toString() });
  // The sections drawn now, redrawn together after each change and every 2 seconds while a sign-in waits for approval on GitHub.
  const drawn = new Set();
  let waiting = null;

  async function refresh() {
    let held;
    try { held = await read(); } catch (error) { return; }
    for (const entry of Array.from(drawn)) {
      if (entry[0].isConnected) entry[1](entry[0], held);
      else drawn.delete(entry);
    }
    clearTimeout(waiting);
    waiting = held.pending ? setTimeout(refresh, 2000) : null;
  }

  async function signIn() {
    const answer = await post("/github/start");
    const held = await answer.json();
    if (held.pending) window.open(held.pending.verification_uri, "_blank");
    refresh();
  }

  function drawSettings(element, held) {
    let body = '<h2>GitHub</h2>';
    if (held.pending) {
      body += '<p class="github-code">Enter the code <strong>' + plain(held.pending.user_code) + '</strong> at ' + plain(held.pending.verification_uri) +
        ' and approve Artemis there. It expires at ' + plain(held.pending.expires_at) + '.</p>' +
        '<p><button type="button" data-github="open">Open GitHub</button> <button type="button" data-github="again">New code</button></p>';
    } else if (held.signed_in) {
      const owners = new Set((held.owners || []).map(one => one.toLowerCase()));
      const all = owners.size === 0;
      body += '<p>Signed in to GitHub as <strong>' + plain(held.login || "an account GitHub has not named yet") + '</strong>.</p>' +
        '<p><button type="button" data-github="change">Change</button> <button type="button" data-github="signout">Sign out</button></p>' +
        '<fieldset class="github-owners"><legend>Show the repositories of</legend>' +
        (held.choices || []).map(one => '<label><input type="checkbox" name="github-owner" value="' + plain(one.login) + '"' +
          (all || owners.has(one.login.toLowerCase()) ? " checked" : "") + '> ' + plain(one.login) + (one.kind === "org" ? " (organization)" : " (account)") + '</label>').join("") +
        '</fieldset><p><button type="button" data-github="owners">Save</button></p>';
    } else {
      body += '<p>Not signed in to GitHub. Artemis shows GitHub\'s issues, pull requests and sessions once you sign in in your browser; no password or token is typed here.</p>' +
        '<p><button type="button" data-github="start">Sign in to GitHub</button></p>';
    }
    if (held.problem) body += '<p class="github-problem" role="alert">' + plain(held.problem) + '</p>';
    body += '<p class="github-said" role="status"></p>';
    element.innerHTML = body;
    const said = element.querySelector(".github-said");
    const act = { start: signIn, again: signIn, change: signIn,
      open: () => window.open(held.pending.verification_uri, "_blank"),
      signout: async () => { const answer = await post("/github/signout"); if (!answer.ok) said.textContent = await answer.text(); refresh(); },
      owners: async () => {
        const picked = Array.from(element.querySelectorAll('input[name="github-owner"]:checked')).map(box => box.value);
        const answer = await post("/github/owners", { owners: picked.join(",") });
        said.textContent = answer.ok ? "Saved." : await answer.text();
        if (answer.ok) refresh();
      } };
    element.querySelectorAll("[data-github]").forEach(button => button.addEventListener("click", () => act[button.dataset.github]()));
  }

  function drawNeeded(element, held) {
    if (held.signed_in) { element.innerHTML = ""; return; }
    element.innerHTML = '<p class="github-needed">' + (held.pending ? "Waiting for your approval on GitHub." : "Sign in to GitHub to see this view's issues, pull requests and sessions.") +
      ' <button type="button">' + (held.pending ? "Open Settings" : "Sign in") + '</button></p>';
    element.querySelector("button").addEventListener("click", () => {
      if (typeof window.showPlace === "function") window.showPlace("settings");
      if (!held.pending) signIn();
    });
  }

  function attach(element, draw) {
    if (!element) return;
    for (const entry of Array.from(drawn)) if (entry[0] === element) drawn.delete(entry);
    drawn.add([element, draw]);
    refresh();
  }

  window.ArtemisGitHub = {
    settings: element => attach(element, drawSettings),
    needed: element => attach(element, drawNeeded),
  };
})();
