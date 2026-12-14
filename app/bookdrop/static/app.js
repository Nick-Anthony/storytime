const $ = (sel) => document.querySelector(sel);
let jobsTimer = null;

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

$("#search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("#q").value.trim();
  if (!q) return;
  $("#q").blur();
  $("#results").innerHTML = "";
  $("#other").innerHTML = "";
  $("#other-wrap").hidden = true;
  $("#status").textContent = "Looking… this can take up to a minute.";
  try {
    const data = await api(`/api/search?q=${encodeURIComponent(q)}`);
    data.ready.forEach((c) => $("#results").append(card(c)));
    data.other.forEach((c) => $("#other").append(card(c)));
    if (data.other.length) {
      $("#other-wrap").hidden = false;
      $("#other-count").textContent = data.other.length;
    }
    if (data.ready.length) {
      $("#status").textContent = data.ready.length === 1 ? "1 book ready to listen:" : `${data.ready.length} books ready to listen:`;
    } else if (data.other_count) {
      $("#status").textContent = "Found it, but it isn't ready to download right now. Try another title, or check back in a few days.";
    } else {
      $("#status").textContent = "Couldn't find that one. Try just the title, or just the author's last name.";
    }
  } catch (err) {
    if (err.message !== "login") $("#status").textContent = err.message;
  }
});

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
  if (!c.cached) btn.textContent = "Try to get it";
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
    await api("/api/get", {
      method: "POST",
      body: JSON.stringify({ release_id: releaseId, title: meta.title || "", author: meta.author || "", cover: meta.cover || "" }),
    });
    btn.textContent = "✓ On its way";
    btn.classList.add("done");
    toast(`“${meta.title || fallbackName}” is on its way. Check “My books”.`);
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
    const active = !["done", "error"].includes(j.status);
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
