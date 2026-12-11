// idle code: a tab per project, each with its pending and answered tickets; the review list.
// Sending: Enter = tonight, Ctrl+Enter = now, Shift+Enter = new line.
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
let board = null, tab = localStorage.getItem("tab");
const expanded = new Set();   // tickets showing their earlier messages
const more = new Set();       // replies showing their details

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

function msg(m, project) {
  const who = {me: "You", claude: "Claude", idle: "idle-code"}[m.author];
  const when = new Date(m.created_at * 1000).toLocaleString("en-AU", {dateStyle: "short", timeStyle: "short"});
  const files = (m.attachments || []).map((a) =>
    `<a class="file-link" href="/attachments/${esc(project)}/${esc(a)}" target="_blank">📎 ${esc(a.split("/").pop())}</a>`).join("");
  const open = more.has(m.id);
  const details = !m.details ? "" : open
    ? `<div class="details body">${md(m.details)}</div><button class="link" data-details="${m.id}">Less</button>`
    : `<button class="link" data-details="${m.id}">More</button>`;
  return `<div class="msg ${m.author}"><div class="who">${who} · ${when}</div><div class="body">${md(m.text)}</div>${details}${files}</div>`;
}

// What a card shows: the latest exchange. The rest is behind "Earlier".
function split(t) {
  const ms = t.messages, lastClaude = ms.map((m) => m.author).lastIndexOf("claude");
  let from;
  if (t.state === "waiting") {             // answered: what I sent before Claude's reply, and the reply
    from = lastClaude;
    while (from > 0 && ms[from - 1].author !== "claude") from--;
  } else {                                 // pending: what I've sent since Claude last replied
    from = lastClaude + 1;
  }
  return {earlier: ms.slice(0, from), shown: ms.slice(from)};
}

const CHIP = {triage: "Sorting", building: "Running", queued: "Tonight"};

function card(t, project) {
  const {earlier, shown} = split(t), open = expanded.has(t.id);
  const pending = t.state !== "waiting";
  const chip = t.state === "queued" && t.now ? "Now" : CHIP[t.state] || "";
  const head = `<div class="top">
      <span class="title">#${t.id} ${esc(t.title || "New ticket")}</span>
      ${pending ? `<span class="chip ${t.state} ${t.now ? "now" : ""}">${chip}${t.resume ? " · carrying on" : ""}</span>` : ""}
      ${pending && !t.now && t.state !== "building" ? `<button class="icon" data-now="${t.id}" title="Run now">⚡</button>` : ""}
      ${pending && t.state !== "building" ? `<button class="icon" data-close="${t.id}" title="Close">✕</button>` : ""}
    </div>`;
  const older = earlier.length ? `<button class="link" data-more="${t.id}">${open ? "Hide earlier" : `Earlier (${earlier.length})`}</button>` : "";
  const history = open ? earlier.map((m) => msg(m, project)).join("") : "";
  const reply = pending ? "" : `
    <form class="send" data-thread="${t.id}" data-key="t${t.id}">
      <textarea name="text" rows="1" placeholder="Reply · Enter: tonight · Ctrl+Enter: now"></textarea>
      <div class="row"><label class="file">📎<input type="file" name="files" multiple></label><span class="files"></span>
        <button type="button" class="ghost" data-close="${t.id}">Close</button></div>
    </form>`;
  return `<div class="card ${t.state}">${head}${older}${history}${shown.map((m) => msg(m, project)).join("")}${reply}</div>`;
}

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
      <section class="col"><h2>Pending <span class="count">${p.pending.length || ""}</span></h2>
        ${p.pending.map((t) => card(t, p.slug)).join("") || `<div class="empty">Nothing pending</div>`}</section>
      <section class="col"><h2>Answered <span class="count">${p.answered.length || ""}</span></h2>
        ${p.answered.map((t) => card(t, p.slug)).join("") || `<div class="empty">Nothing to read</div>`}</section>
    </div>`;
  restoreForms(saved);
}

function grow(ta) { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight + 2, 300) + "px"; }

async function send(form, now) {
  const fd = new FormData(form), ta = $("textarea", form);
  if (!String(fd.get("text")).trim()) return;
  if (now) fd.append("now", "true");
  ta.disabled = true;
  try {
    if (form.dataset.thread) await post(`/api/threads/${form.dataset.thread}/messages`, fd);
    else { fd.append("project", tab); await post("/api/tickets", fd); }
    form.reset(); ta.style.height = ""; $(".files", form).textContent = "";
    ta.disabled = false; ta.blur();
    await loadBoard();
  } catch (err) { ta.disabled = false; alert("Couldn't send: " + err.message); }
}

async function loadReview() {
  const d = await api("/api/review");
  const slugs = [...new Set([...Object.keys(d.projects), ...Object.keys(d.ready_for_main).filter((s) => d.ready_for_main[s])])];
  $("#r-list").innerHTML = slugs.length ? slugs.map((slug) => `
    <div data-project="${esc(slug)}">
      <h3><span>${esc(slug)}</span>
        ${d.ready_for_main[slug] ? `<button class="finish" data-project="${esc(slug)}">Move ${d.ready_for_main[slug]} to main</button>` : ""}</h3>
      ${(d.projects[slug] || []).map((p) => `<div class="point" data-id="${p.id}">
        <div class="line"><div class="text">${esc(p.point)}<div class="sub">#${p.id} ${esc(p.title)}</div></div>
          <button class="tick" title="Works">✓</button><button class="ghost no" title="Not right">✗</button></div>
        <form hidden><input type="text" placeholder="What isn't right?"><button>Send</button></form></div>`).join("")
        || `<div class="meta">Nothing to check. Approved and backend work is ready for main.</div>`}
      <div class="result"></div>
    </div>`).join("") : `<div class="empty">Nothing to review</div>`;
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
  if (el("[data-details]")) { const id = +el("[data-details]").dataset.details; more.has(id) ? more.delete(id) : more.add(id); return render(); }
  if (el("[data-more]")) { const id = +el("[data-more]").dataset.more; expanded.has(id) ? expanded.delete(id) : expanded.add(id); return render(); }
  if (el("#review-btn")) { $("#review").hidden = false; return loadReview(); }
  if (el(".back")) { $("#review").hidden = true; return loadBoard(); }
  const pt = el(".point");
  if (pt && el(".tick")) { await post(`/api/review/${pt.dataset.id}/tick`); return loadReview(); }
  if (pt && el(".no")) { const f = $("form", pt); f.hidden = false; $("input", f).focus(); return; }
  const fin = el(".finish");
  if (fin) {
    fin.disabled = true; fin.textContent = "Moving to main…";
    const box = $(".result", fin.closest("[data-project]"));
    try {
      const r = await post(`/api/review/finish/${fin.dataset.project}`);
      box.textContent = `Moved to main: ${r.moved.map((i) => "#" + i).join(", ") || "nothing"}`
        + Object.entries(r.held).map(([i, why]) => `\nHeld back #${i}: ${why}`).join("")
        + (r.release ? `\n\nRelease:\n${r.release.trim()}` : "");
    } catch (err) { box.textContent = "Failed: " + err.message; }
    fin.remove();
  }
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
setInterval(() => { if (!document.hidden && !document.activeElement?.matches?.("textarea, input")) loadBoard(); }, 10000);
