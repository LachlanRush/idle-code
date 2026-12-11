// idle code: a tab per project, each with its pending and answered tickets; the review list.
// Sending: Enter = tonight, Ctrl+Enter = now, Shift+Enter = new line.
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
let board = null, tab = localStorage.getItem("tab");

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r.json();
}
const post = (path, body) => api(path, body instanceof FormData ? {method: "POST", body}
  : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body ?? {})});

function pct(x) { return x == null ? "?" : `${Math.round(x * 100)}%`; }

function usageLine(b) {
  const u = b.usage, s = b.status, parts = [];
  if (u.reading) {
    parts.push(`Today ${pct(u.used_today)} of ${pct(u.daily_share)} · 5-hour ${pct(u.reading.five_hour)}`);
    parts.push(u.night ? "night: running tickets" : `tonight from ${u.night_start}`);
  }
  if (s.build && s.build !== "idle") parts.push(s.build.replace("building", "running"));
  else if (s.gate && !s.gate.startsWith("ok")) parts.push(s.gate);
  if (s.chat && s.chat !== "idle") parts.push(s.chat);
  return parts.join(" · ");
}

// Claude writes light markdown: **bold**, `code`, [text](url), bare links, "## " headings. Escaped first, so no HTML gets through.
function md(text) {
  const a = (href, label) => `<a href="${href}" target="_blank" rel="noopener">${label}</a>`;
  return esc(text)
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<)]+)/g, (m, label, href, bare) => href ? a(href, label) : a(bare, bare))
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/^#{1,4} (.+)$/gm, "<b>$1</b>");
}


// A card: the title (main idea, ≤5 words), what I'm asking now, and Claude's latest reply. Nothing else.
// Open cards have an Ask / Build switch: Ask answers straight away; Build sends for tonight (Ctrl+Enter: now).
function card(t, project) {
  const open = t.state === "waiting" || t.state === "discussing", answering = t.state === "discussing";
  const ms = t.messages, reply = [...ms].reverse().find((m) => m.author === "claude");
  const mine = ms.filter((m) => m.author === "me").map((m) => m.text).pop() || "";
  const title = t.title || "New ticket", ask = t.ask || mine, asking = t.mode === "ask";
  const head = `<div class="top">
      <span class="title">${esc(title)}</span>
      ${t.state === "building" || answering ? `<span class="chip building">Running</span>` : ""}
      ${!open && !t.now && t.state !== "building" ? `<button class="icon" data-now="${t.id}" title="Run now">⚡</button>` : ""}
      ${!open && t.state !== "building" ? `<button class="icon" data-close="${t.id}" title="Throw away">✕</button>` : ""}
    </div>`;
  // Open cards look the same in both modes: the chat, and a message box with the Plan / Build switch by the send arrow.
  // Plan: answered straight away, read-only. Build: sent to be built (Enter or ➤: tonight, Ctrl: now), text optional.
  const body = !open ? "" : chat(t, answering ? `<div class="reply thinking">Thinking…</div>` : "");
  const form = !open ? "" : `
    <form class="send" data-thread="${t.id}" data-key="t${t.id}" data-mode="${asking ? "ask" : "build"}">
      <textarea name="text" rows="1" placeholder="${asking ? "Message · Enter to send" : "Optional message · builds tonight (Ctrl: now)"}"></textarea>
      <div class="row"><label class="file">📎<input type="file" name="files" multiple></label><span class="files"></span>
        <button type="button" class="ghost small" data-close="${t.id}" title="Nothing more to do: take it off the board">Resolve</button>
        <span class="switch" data-id="${t.id}"><button type="button" class="${asking ? "on" : ""}" data-mode="ask">Plan</button><button type="button" class="${asking ? "" : "on"}" data-mode="build">Build</button></span>
        <button type="button" class="send-btn" title="${asking ? "Send" : "Send to build (Ctrl: now)"}">➤</button></div>
    </form>`;
  const askLine = ask && !open ? `<div class="ask">${esc(ask)}</div>` : "";
  return `<div class="card ${t.state}">${head}${askLine}${body}${form}</div>`;
}

// The chat: my messages in bubbles on the right, Claude's replies as plain text, newest at the bottom.
const chatScroll = {};   // thread id → distance from the bottom, kept across refreshes
function chat(t, tail) {
  const items = t.messages.map((m) => m.author === "me" ? `<div class="bubble me"><div class="body">${md(m.text)}</div></div>`
    : m.author === "claude" ? `<div class="bubble claude"><div class="body">${md(m.text)}</div></div>`
    : `<div class="bubble idle">${esc(m.text)}</div>`).join("");
  return `<div class="chat" data-id="${t.id}">${items}${tail}</div>`;
}
function placeChats() {
  document.querySelectorAll(".chat").forEach((c) => { c.scrollTop = c.scrollHeight - c.clientHeight - (chatScroll[c.dataset.id] || 0); });
}
document.addEventListener("scroll", (e) => {
  const c = e.target;
  if (c.classList?.contains("chat")) chatScroll[c.dataset.id] = c.scrollHeight - c.clientHeight - c.scrollTop;
}, true);

function saveForms() {
  const s = {drafts: {}, focus: null};
  document.querySelectorAll("form[data-key] textarea").forEach((ta) => {
    const k = ta.closest("form").dataset.key;
    s.drafts[k] = ta.value;
    if (ta === document.activeElement) s.focus = [k, ta.selectionStart, ta.selectionEnd];
  });
  return s;
}
function restoreForms(s) {
  document.querySelectorAll("form[data-key] textarea").forEach((ta) => {
    const k = ta.closest("form").dataset.key;
    if (s.drafts[k]) { ta.value = s.drafts[k]; grow(ta); }
    if (s.focus && s.focus[0] === k) { ta.focus(); ta.setSelectionRange(s.focus[1], s.focus[2]); }
  });
}

async function loadBoard() {
  try { board = await api("/api/board"); } catch (e) { $("#usage").textContent = "Can't reach idle-code: " + e.message; return; }
  $("#usage").textContent = usageLine(board);
  const reviews = board.projects.reduce((n, p) => n + p.review, 0);
  $("#review-btn").innerHTML = "Review" + (reviews ? `<span class="badge">${reviews}</span>` : "");
  render();
}

function render() {
  const slugs = board.projects.map((p) => p.slug);
  if (!slugs.includes(tab)) tab = slugs[0];
  const i = slugs.indexOf(tab), p = board.projects[i];
  $("#tabs").innerHTML = board.projects.map((q) => `<button class="tab ${q.slug === tab ? "on" : ""}" data-tab="${esc(q.slug)}">
      ${esc(q.slug)}${q.answered.length ? `<span class="badge">${q.answered.length}</span>` : ""}</button>`).join("")
    + (slugs.length > 1 ? `<span class="spacer"></span>
      <button class="ghost move" data-dir="-1" ${i ? "" : "disabled"} title="Higher priority">‹</button>
      <button class="ghost move" data-dir="1" ${i < slugs.length - 1 ? "" : "disabled"} title="Lower priority">›</button>` : "");
  if (!p) { $("#board").innerHTML = `<div class="empty">No projects</div>`; return; }
  const saved = saveForms();
  $("#board").innerHTML = `
    <form class="send new" data-key="new:${esc(p.slug)}">
      <textarea name="text" rows="2" placeholder="New ticket for ${esc(p.slug)} · Enter: tonight · Ctrl+Enter: now"></textarea>
      <div class="row"><label class="file">📎<input type="file" name="files" multiple></label><span class="files"></span></div>
    </form>
    <div class="cols">
      <section class="col"><h2>Open <span class="count">${p.answered.length || ""}</span></h2>
        ${p.answered.map((t) => card(t, p.slug)).join("") || `<div class="empty">Nothing open</div>`}</section>
      <section class="col"><h2>Waiting <span class="count">${p.pending.length || ""}</span></h2>
        ${p.pending.map((t) => card(t, p.slug)).join("") || `<div class="empty">Nothing waiting</div>`}</section>
    </div>`;
  restoreForms(saved);
  placeChats();
}

function grow(ta) { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight + 2, 300) + "px"; }

async function send(form, now) {
  const fd = new FormData(form), ta = $("textarea", form);
  if (!String(fd.get("text")).trim()) {
    // Build mode needs no text: the plan so far is enough. Plan mode needs something to answer.
    if (form.dataset.thread && form.dataset.mode === "build") {
      await post(`/api/threads/${form.dataset.thread}/build`, {now: !!now});
      return loadBoard();
    }
    return;
  }
  if (now) fd.append("now", "true");
  ta.disabled = true;
  try {
    if (form.dataset.thread) { await post(`/api/threads/${form.dataset.thread}/messages`, fd); delete chatScroll[form.dataset.thread]; }
    else { fd.append("project", tab); await post("/api/tickets", fd); }
    form.reset(); ta.style.height = ""; $(".files", form).textContent = "";
    ta.disabled = false; ta.blur();
    await loadBoard();
  } catch (err) { ta.disabled = false; alert("Couldn't send: " + err.message); }
}

async function loadReview() {
  const d = await api("/api/review");
  const slugs = Object.keys(d.projects);
  $("#r-list").innerHTML = slugs.length ? slugs.map((slug) => `
    <div>
      <h3><span>${esc(slug)}</span></h3>
      ${d.projects[slug].map((p) => `<div class="point" data-id="${p.id}">
        <div class="line"><div class="text">${esc(p.point)}<div class="sub">${esc(p.title)}</div></div>
          <button class="tick" title="Works">✓</button><button class="ghost no" title="Not right">✗</button></div>
        <form hidden><input type="text" placeholder="What isn't right?"><button>Send</button></form></div>`).join("")}
    </div>`).join("") : `<div class="empty">Nothing to check</div>`;
}

document.addEventListener("keydown", (e) => {
  const ta = e.target;
  if (ta.tagName !== "TEXTAREA" || e.key !== "Enter" || e.shiftKey || e.isComposing) return;
  e.preventDefault();
  send(ta.closest("form"), e.ctrlKey || e.metaKey);
});
document.addEventListener("input", (e) => { if (e.target.tagName === "TEXTAREA") grow(e.target); });

document.addEventListener("click", async (e) => {
  const el = (s) => e.target.closest(s);
  if (el("[data-tab]")) { tab = el("[data-tab]").dataset.tab; localStorage.setItem("tab", tab); return render(); }
  if (el(".move")) {
    const slugs = board.projects.map((p) => p.slug), i = slugs.indexOf(tab), j = i + +el(".move").dataset.dir;
    [slugs[i], slugs[j]] = [slugs[j], slugs[i]];
    await post("/api/projects/order", {slugs});
    return loadBoard();
  }
  if (el("[data-now]")) { await post(`/api/threads/${el("[data-now]").dataset.now}/now`); return loadBoard(); }
  if (el("button[data-close]")) { await post(`/api/threads/${el("button[data-close]").dataset.close}/close`); return loadBoard(); }
  if (el(".switch [data-mode]")) {
    const sw = el(".switch"), mode = el("[data-mode]").dataset.mode;
    board.projects.forEach((p) => p.answered.forEach((t) => { if (t.id === +sw.dataset.id) t.mode = mode; }));
    render();
    return post(`/api/threads/${sw.dataset.id}/mode`, {mode});
  }
  if (el(".send-btn")) return send(el("form"), e.ctrlKey || e.metaKey);
  if (el("#review-btn")) { $("#review").hidden = false; return loadReview(); }
  // Done: close the list; ticked and backend work moves to main and is released in the background.
  if (el("#review-done")) { $("#review").hidden = true; post("/api/review/done").catch(() => {}); return loadBoard(); }
  const pt = el(".point");
  if (pt && el(".tick")) { await post(`/api/review/${pt.dataset.id}/tick`); return loadReview(); }
  if (pt && el(".no")) { const f = $("form", pt); f.hidden = false; $("input", f).focus(); return; }
});

document.addEventListener("submit", async (e) => {
  e.preventDefault();
  const pt = e.target.closest(".point");
  if (!pt) return;
  const text = $("input", e.target).value.trim();
  if (!text) return;
  await post(`/api/review/${pt.dataset.id}/comment`, {text});
  loadReview();
});

document.addEventListener("change", (e) => {
  if (e.target.type === "file") $(".files", e.target.closest("form")).textContent = [...e.target.files].map((f) => f.name).join(", ");
});

loadBoard();
// Every 10 s; every 2 s while something is being answered, so ask mode feels like a chat.
let lastPoll = 0;
setInterval(() => {
  const busy = board?.projects.some((p) => p.answered.some((t) => t.state === "discussing") || p.pending.some((t) => t.state === "triage"));
  if (document.hidden || document.activeElement?.matches?.("textarea, input") || Date.now() - lastPoll < (busy ? 2000 : 10000)) return;
  lastPoll = Date.now();
  loadBoard();
}, 1000);
