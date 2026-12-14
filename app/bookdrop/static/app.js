const $ = (sel) => document.querySelector(sel);
let jobsTimer = null;
let INFO = {};
const QUIET = ["done", "error", "wished", "unavailable"]; // nothing happening right now

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    credentials: "same-origin",
  });
  // Signed out (or removed from the list): reload, and the sign-in screen appears.
  if (res.status === 401 && path !== "/api/login") { location.reload(); throw new Error("login"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "Something went wrong");
  return data;
}

function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 4500);
}

function showView(name) {
  for (const v of document.querySelectorAll(".view")) v.hidden = v.id !== `view-${name}`;
  for (const t of document.querySelectorAll(".tab")) {
    const on = t.dataset.view === name;
    t.classList.toggle("active", on);
    t.setAttribute("aria-selected", on);
  }
  $(".tabs").hidden = name === "login";
  if (name === "mine") refreshJobs();
}

const prettySize = (b) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`);

/* ---------- search ---------- */

$("#search-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#q").value.trim();
  if (q) runSearch(q);
});

function quoted(text) {
  const b = document.createElement("b");
  b.textContent = `“${text}”`;
  return b;
}

let searchSeq = 0;

async function runSearch(q, exact = false) {
  const seq = ++searchSeq; // only the newest search may fill the page
  hideSuggestions();
  $("#q").value = q;
  $("#q").blur();
  $("#results").innerHTML = "";
  $("#other").innerHTML = "";
  $("#other-wrap").hidden = true;
  $("#didyoumean").hidden = true;
  $("#didyoumean").innerHTML = "";
  $("#status").textContent = "Looking… this can take up to a minute.";
  try {
    const data = await api(`/api/search?q=${encodeURIComponent(q)}${exact ? "&exact=1" : ""}`);
    if (seq !== searchSeq) return;
    data.ready.forEach((c) => $("#results").append(card(c)));
    data.other.forEach((c) => $("#other").append(card(c)));
    if (data.other.length) {
      $("#other-wrap").hidden = false;
      $("#other-wrap").open = data.ready.length === 0;
      $("#other-count").textContent = data.other.length;
    }
    if (data.ready.length) {
      $("#status").textContent = data.ready.length === 1 ? "1 book ready to listen:" : `${data.ready.length} books ready to listen:`;
    } else if (data.other_count) {
      $("#status").textContent = data.other.length
        ? "Found it, but it isn't ready right away. Tap “Ask for it” and it'll be added for you."
        : "Found it, but it isn't ready to download right now. Try another title, or check back in a few days.";
    } else if (data.suggestions && data.suggestions.length) {
      $("#status").replaceChildren("Couldn't find ", quoted(q), ". Did you mean:");
      showDidYouMean(data.suggestions);
    } else {
      $("#status").textContent = "Couldn't find that one. Try just the title, or just the author's last name.";
    }
    if (data.corrected) {
      // Searched for what she most likely meant; say so, and offer the original spelling.
      $("#q").value = data.corrected;
      const again = document.createElement("button");
      again.type = "button";
      again.className = "linkish";
      again.textContent = `search for “${q}” instead`;
      again.addEventListener("click", () => runSearch(q, true));
      const p = document.createElement("span");
      p.append("Showing results for ", quoted(data.corrected), " (", again, "). ");
      $("#status").prepend(p);
    }
  } catch (err) {
    if (err.message !== "login" && seq === searchSeq) $("#status").textContent = err.message;
  }
}

function showDidYouMean(books) {
  const box = $("#didyoumean");
  for (const b of books) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = b.title;
    if (b.author) {
      const by = document.createElement("small");
      by.textContent = ` by ${b.author}`;
      btn.append(by);
    }
    btn.addEventListener("click", () => runSearch(b.title));
    box.append(btn);
  }
  box.hidden = false;
}

/* ---------- type-ahead suggestions ---------- */

let suggestTimer = null;
let suggestSeq = 0;
let suggestActive = -1;

function hideSuggestions() {
  clearTimeout(suggestTimer);
  suggestSeq++; // ignore answers still on their way
  suggestActive = -1;
  $("#suggest").hidden = true;
  $("#suggest").innerHTML = "";
}

$("#q").addEventListener("input", () => {
  clearTimeout(suggestTimer);
  const q = $("#q").value.trim();
  if (q.length < 3) return hideSuggestions();
  suggestTimer = setTimeout(async () => {
    const seq = ++suggestSeq;
    let books = [];
    try { books = (await api(`/api/suggest?q=${encodeURIComponent(q)}`)).books; } catch { return; }
    if (seq !== suggestSeq || document.activeElement !== $("#q")) return;
    const list = $("#suggest");
    list.innerHTML = "";
    suggestActive = -1;
    for (const b of books) {
      const li = document.createElement("li");
      li.setAttribute("role", "option");
      const img = document.createElement("img");
      img.alt = "";
      img.loading = "lazy";
      if (b.cover) img.src = b.cover;
      const text = document.createElement("div");
      const t = document.createElement("div");
      t.className = "s-title";
      t.textContent = b.title;
      const a = document.createElement("div");
      a.className = "s-author";
      a.textContent = b.author ? `by ${b.author}` : "";
      text.append(t, a);
      li.append(img, text);
      // pointerdown, not click: fires before the box loses focus and the list closes
      li.addEventListener("pointerdown", (e) => { e.preventDefault(); runSearch(b.title); });
      list.append(li);
    }
    list.hidden = books.length === 0;
  }, 300);
});

$("#q").addEventListener("keydown", (e) => {
  const items = [...document.querySelectorAll("#suggest li")];
  if (!items.length || $("#suggest").hidden) return;
  if (e.key === "Escape") {
    e.preventDefault(); // close the list, but keep what she typed
    return hideSuggestions();
  }
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    suggestActive = (suggestActive + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
    items.forEach((li, i) => li.classList.toggle("active", i === suggestActive));
  } else if (e.key === "Enter" && suggestActive >= 0) {
    e.preventDefault();
    runSearch(items[suggestActive].querySelector(".s-title").textContent);
  }
});

$("#q").addEventListener("blur", () => setTimeout(hideSuggestions, 150));

function card(c) {
  const el = $("#card-tpl").content.firstElementChild.cloneNode(true);
  const meta = { title: "", author: "", cover: "" };
  el.querySelector(".title").textContent = c.name;
  el.querySelector(".cover-fallback").textContent = c.name;

  const badges = el.querySelector(".badges");
  if (c.cached) badges.innerHTML = '<span class="badge">Ready now</span>';
  const fmt = c.best.format ? c.best.format.toUpperCase() + " · " : "";
  badges.append(`${fmt}${prettySize(c.best.size)}`);

  // Cover + clean title/author, loaded after the card is on screen.
  // Falls back to the cover from the search source if Apple Books / Open Library have none.
  const useSourceCover = () => { if (c.cover) el.querySelector(".cover img").src = c.cover; };
  api(`/api/meta?title=${encodeURIComponent(c.release_title)}`).then((m) => {
    if (!m || !m.title) return useSourceCover();
    Object.assign(meta, m);
    el.querySelector(".title").textContent = m.title;
    el.querySelector(".author").textContent = m.author ? `by ${m.author}` : "";
    if (m.cover) el.querySelector(".cover img").src = m.cover; else useSourceCover();
  }).catch(useSourceCover);

  const btn = el.querySelector(".get");
  if (!c.cached) btn.textContent = INFO.allow_uncached ? "Try to get it" : "Ask for it";
  btn.addEventListener("click", () => request(c.best.id, btn, meta, c.name));

  if (c.others.length) {
    const details = el.querySelector(".versions");
    details.hidden = false;
    for (const r of c.others) {
      const li = document.createElement("li");
      const label = document.createElement("span");
      label.textContent = `${r.format ? r.format.toUpperCase() + " · " : ""}${prettySize(r.size)} — ${r.title}`;
      const b = document.createElement("button");
      b.textContent = "Get";
      b.addEventListener("click", () => request(r.id, b, meta, c.name));
      li.append(label, b);
      details.querySelector("ul").append(li);
    }
  }
  return el;
}

async function request(releaseId, btn, meta, fallbackName) {
  btn.disabled = true;
  const label = btn.textContent;
  btn.textContent = "Asking…";
  try {
    const job = await api("/api/get", {
      method: "POST",
      body: JSON.stringify({ release_id: releaseId, title: meta.title || "", author: meta.author || "", cover: meta.cover || "" }),
    });
    btn.classList.add("done");
    if (job.status === "wished") {
      btn.textContent = "✓ Asked for it";
      toast(`We've asked for “${meta.title || fallbackName}”. It'll show up in “My books” when it's ready.`);
    } else {
      btn.textContent = "✓ On its way";
      toast(`“${meta.title || fallbackName}” is on its way. Check “My books”.`);
    }
    $("#busy-dot").hidden = false;
    pollJobs();
  } catch (err) {
    btn.disabled = false;
    btn.textContent = label;
    if (err.message !== "login") toast(err.message);
  }
}

/* ---------- my books ---------- */

async function refreshJobs() {
  let jobs;
  try { jobs = await api("/api/jobs"); } catch { return; }
  const list = $("#jobs");
  list.innerHTML = "";
  $("#jobs-empty").hidden = jobs.length > 0;
  let busy = false;
  for (const j of jobs) {
    const active = !QUIET.includes(j.status);
    busy ||= active;
    const li = document.createElement("li");
    li.className = `job ${j.status}`;
    const img = document.createElement(j.cover ? "img" : "div");
    if (j.cover) { img.src = j.cover; img.alt = ""; } else img.className = "thumb";
    const body = document.createElement("div");
    const h = document.createElement("h3"); h.textContent = j.title;
    const a = document.createElement("p"); a.textContent = j.author || "";
    const m = document.createElement("p"); m.className = "msg";
    m.textContent = j.status === "done" ? "✓ Ready — open AudioBooth" : j.message;
    body.append(h, a, m);
    if (active) {
      const bar = document.createElement("div"); bar.className = "bar";
      const fill = document.createElement("span"); fill.style.width = `${Math.max(4, j.progress * 100)}%`;
      bar.append(fill); body.append(bar);
    }
    const rm = document.createElement("button");
    rm.className = "remove"; rm.textContent = "×"; rm.title = "Remove from this list"; rm.hidden = active;
    rm.setAttribute("aria-label", `Remove ${j.title} from this list`);
    rm.addEventListener("click", async () => { await api(`/api/jobs/${j.id}`, { method: "DELETE" }).catch(() => {}); refreshJobs(); });
    li.append(img, body, rm);
    list.append(li);
  }
  $("#busy-dot").hidden = !busy;
  if (busy) pollJobs(); else { clearTimeout(jobsTimer); jobsTimer = null; }
}

function pollJobs() {
  clearTimeout(jobsTimer);
  jobsTimer = setTimeout(refreshJobs, 3000);
}

/* ---------- start ---------- */

for (const t of document.querySelectorAll(".tab")) t.addEventListener("click", () => showView(t.dataset.view));

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/login", { method: "POST", body: JSON.stringify({ password: $("#password").value }) });
    location.reload();
  } catch (err) {
    $("#login-error").hidden = false;
    $("#login-error").textContent = err.message;
  }
});

$("#sign-out").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" }).catch(() => {});
  location.reload();
});

const LOGIN_ERRORS = {
  not_allowed: "That Google account isn't on the list. Ask whoever set this up to add it, or try a different account.",
  cancelled: "Sign-in was cancelled. Tap the button to try again.",
  expired: "That took a little too long. Tap the button to try again.",
  failed: "Google sign-in didn't work. Please try again.",
};

(async () => {
  const info = await api("/api/info");
  INFO = info;
  document.title = info.name;
  $("#app-name").textContent = info.name;
  $("#demo-banner").hidden = !info.demo;

  const params = new URLSearchParams(location.search);
  const loginError = params.get("login_error");
  if (loginError) history.replaceState(null, "", "/");

  if (info.needs_login) {
    $("#google-btn").hidden = info.auth !== "google";
    $("#login-form").hidden = info.auth !== "password";
    if (loginError) {
      $("#login-error").hidden = false;
      $("#login-error").textContent = LOGIN_ERRORS[loginError] || LOGIN_ERRORS.failed;
    }
    return showView("login");
  }
  if (info.user && info.auth !== "none") {
    $("#whoami").hidden = false;
    $("#whoami span").textContent = info.user.email ? `Signed in as ${info.user.email}` : "Signed in";
  }
  showView("find");
  refreshJobs();
})();
