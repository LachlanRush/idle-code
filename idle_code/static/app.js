// idle code: the board (a column per project), a thread, the review list.
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const STATE = {waiting: "Waiting on you", building: "Building", discussing: "Replying", triage: "Sorting", queued: "Queued"};
let board = null, openThread = null;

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
    parts.push(u.night ? "night: building" : `builds from ${u.night_start}`);
  }
  if (s.build && s.build !== "idle") parts.push(s.build);
  else if (s.gate && !s.gate.startsWith("ok")) parts.push(s.gate);
  if (s.chat && s.chat !== "idle") parts.push(s.chat);
  return parts.join(" · ");
}

async function loadBoard() {
  try { board = await api("/api/board"); } catch (e) { $("#usage").textContent = "Can't reach idle-code: " + e.message; return; }
  $("#usage").textContent = usageLine(board);
  const reviews = board.projects.reduce((n, p) => n + p.review, 0);
  $("#review-btn").innerHTML = "Review" + (reviews ? `<span class="badge">${reviews}</span>` : "");
  renderBoard();
  if (openThread && !$("#thread").hidden) loadThread(openThread, false);
}

function renderBoard() {
  const el = $("#board");
  const drafts = {};
  el.querySelectorAll(".new textarea").forEach((t) => (drafts[t.dataset.project] = t.value));
  const focused = document.activeElement?.dataset?.project;
  el.innerHTML = board.projects.map((p, i) => `
    <section class="col">
      <div class="col-head"><h2>${esc(p.slug)}</h2>
        ${p.review ? `<span class="badge" title="To review">${p.review}</span>` : ""}
        <button class="ghost move" data-move="${i}" data-dir="-1" ${i ? "" : "disabled"} title="Higher priority">‹</button>
        <button class="ghost move" data-move="${i}" data-dir="1" ${i < board.projects.length - 1 ? "" : "disabled"} title="Lower priority">›</button>
      </div>
      <div class="col-body">
        <form class="new" data-project="${esc(p.slug)}">
          <textarea name="text" rows="2" placeholder="New ticket…" data-project="${esc(p.slug)}"></textarea>
          <div class="row"><label class="file">📎<input type="file" name="files" multiple></label><span class="files"></span>
            <button type="submit">Send</button></div>
        </form>
        ${p.threads.length ? p.threads.map(card).join("") : `<div class="empty">Nothing open</div>`}
      </div>
    </section>`).join("");
  el.querySelectorAll(".new textarea").forEach((t) => { t.value = drafts[t.dataset.project] || ""; if (t.dataset.project === focused) t.focus(); });
}

const plain = (s) => String(s).replace(/\[([^\]\n]+)\]\([^)\s]+\)/g, "$1").replace(/\*\*|`|^#+ /gm, "");

function card(t) {
  const last = t.last ? `${t.last.author === "me" ? "You: " : ""}${plain(t.last.text)}` : "";
  const chip = STATE[t.state] + (t.now && t.state === "queued" ? " · now" : "") + (t.resume ? " · carrying on" : "");
  return `<div class="card ${t.state}" data-thread="${t.id}">
    <div class="chip ${t.state}">${esc(chip)}</div>
    <div class="title">#${t.id} ${esc(t.title || "New ticket")}</div>
    ${last ? `<div class="snippet">${esc(last)}</div>` : ""}</div>`;
}

// Claude writes light markdown: **bold**, `code`, [text](url), bare links, "## " headings. Escaped first, so no HTML gets through.
function linkify(text) {
  const a = (href, label) => `<a href="${href}" target="_blank" rel="noopener">${label}</a>`;
  return esc(text)
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<)]+)/g, (m, label, href, bare) => href ? a(href, label) : a(bare, bare))
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/^#{1,4} (.+)$/gm, "<b>$1</b>");
}

async function loadThread(id, scroll = true) {
  openThread = id;
  const d = await api(`/api/threads/${id}`), t = d.thread;
  $("#t-title").textContent = `#${t.id} ${t.title || "New ticket"}`;
  $("#t-meta").textContent = `${t.project} · ${STATE[t.state] || "Done"}` + (d.commits.length ? ` · ${d.commits.map((c) => c.sha).join(", ")}` : "");
  const nowBtn = $("#t-now");
  nowBtn.hidden = !["queued", "building"].includes(t.state);
  nowBtn.textContent = t.now ? "Tonight instead" : "Now";
  nowBtn.disabled = t.state === "building";
  $("#t-close").hidden = t.state === "done";
  const box = $("#t-messages"), atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 20;
  box.innerHTML = d.messages.map((m) => `<div class="msg ${m.author}">
      <div class="who">${{me: "You", claude: "Claude", idle: "idle-code"}[m.author]} · ${new Date(m.created_at * 1000).toLocaleString("en-AU", {dateStyle: "short", timeStyle: "short"})}</div>
      <div class="body">${linkify(m.text)}</div>${(m.attachments || []).map((a) => `<div>📎 <a href="/attachments/${esc(t.project)}/${esc(a)}" target="_blank">${esc(a.split("/").pop())}</a></div>`).join("")}
    </div>`).join("");
  if (scroll || atBottom) box.scrollTop = box.scrollHeight;
}

function show(id) { $("#thread").hidden = id !== "thread"; $("#review").hidden = id !== "review"; }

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

document.addEventListener("click", async (e) => {
  const c = e.target.closest("[data-thread]");
  if (c) { show("thread"); $("#t-reply").reset(); $("#t-reply .files").textContent = ""; return loadThread(+c.dataset.thread); }
  if (e.target.closest("[data-close]")) { show(null); openThread = null; return loadBoard(); }
  const mv = e.target.closest("[data-move]");
  if (mv) {
    const slugs = board.projects.map((p) => p.slug), i = +mv.dataset.move, j = i + +mv.dataset.dir;
    [slugs[i], slugs[j]] = [slugs[j], slugs[i]];
    await post("/api/projects/order", {slugs});
    return loadBoard();
  }
  if (e.target.id === "review-btn" || e.target.closest("#review-btn")) { show("review"); return loadReview(); }
  if (e.target.id === "t-now") { await post(`/api/threads/${openThread}/now`); return loadThread(openThread, false); }
  if (e.target.id === "t-close") { if (!confirm("End this ticket? It will leave the board.")) return; await post(`/api/threads/${openThread}/close`); show(null); return loadBoard(); }
  const pt = e.target.closest(".point");
  if (pt && e.target.closest(".tick")) { await post(`/api/review/${pt.dataset.id}/tick`); return loadReview(); }
  if (pt && e.target.closest(".no")) { const f = $("form", pt); f.hidden = false; $("input", f).focus(); return; }
  const fin = e.target.closest(".finish");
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
  const f = e.target, btn = $("button[type=submit], button", f);
  if (f.classList.contains("new") || f.id === "t-reply") {
    const fd = new FormData(f);
    if (!String(fd.get("text")).trim()) return;
    btn.disabled = true;
    try {
      if (f.id === "t-reply") { await post(`/api/threads/${openThread}/messages`, fd); f.reset(); $(".files", f).textContent = ""; await loadThread(openThread); }
      else { fd.append("project", f.dataset.project); await post("/api/tickets", fd); f.reset(); await loadBoard(); }
    } catch (err) { alert("Couldn't send: " + err.message); }
    btn.disabled = false;
    return;
  }
  const pt = f.closest(".point");
  if (pt) {
    const text = $("input", f).value.trim();
    if (!text) return;
    await post(`/api/review/${pt.dataset.id}/comment`, {text});
    loadReview();
  }
});

document.addEventListener("change", (e) => {
  if (e.target.type === "file") $(".files", e.target.closest("form")).textContent = [...e.target.files].map((f) => f.name).join(", ");
});

loadBoard();
setInterval(() => { if (!document.hidden && !document.activeElement?.matches?.("textarea, input")) loadBoard(); }, 10000);
