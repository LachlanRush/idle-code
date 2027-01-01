// idle code: two panes. On the left Open tickets (Claude is waiting on me), with Queued ones (being checked, waiting to
// build, or running) and Complete (done in the last 24 hours, collapsed) under them; the selected chat on the right. A new ticket sits in Open while it's checked. The address says what's open: #/project[/id|/new].
// Sending: Enter sends (Build: for tonight; Run now on it after), Shift+Enter = new line.
// Holding the send button in Build, or on a new ticket: built now, once it's checked (one already queued: straight away). Tab in the message box switches Plan/Build.
// Ctrl+Enter does nothing.
// On a phone (touch screen) Enter is a new line: sending is the button.
const $ = (s, el = document) => el.querySelector(s);
const touchScreen = matchMedia("(pointer: coarse)");
// Enter sends in a text box: not Shift+Enter (a new line), not Ctrl+Enter (nothing), not mid-composition, not on a phone.
const enterSends = (e) => e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.isComposing && !touchScreen.matches;
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const icon = (d, box = 20) => `<svg viewBox="0 0 ${box} ${box}"><path d="${d}"/></svg>`;
// The thinking spinner: the logo's blue hourglass on its own, turning over.
const GLASS = `<span class="spark"><svg viewBox="16 10 32 44"><path d="M21 15H43M21 49H43M24 15C24 25 32 27 32 32C32 37 24 39 24 49M40 15C40 25 32 27 32 32C32 37 40 39 40 49"/></svg></span>`;
const I = {
  send: icon("M10 16V4M5 9l5-5 5 5"),
  plus: icon("M10 4.5v11M4.5 10h11"),
  minus: icon("M4.5 10h11"),
  flag: icon("M5 17V3.5M5 4h9l-2 3.5 2 3.5H5"),
  clip: icon("M15.5 9.5l-5.8 5.8a3.5 3.5 0 01-5-5l6.4-6.4a2.3 2.3 0 013.3 3.3l-6.3 6.3a1.2 1.2 0 01-1.7-1.7l5.7-5.7"),
  x: icon("M5.5 5.5l9 9M14.5 5.5l-9 9"),
  bolt: icon("M11 2.5L4.5 11H10l-1 6.5L15.5 9H10z"),
  back: icon("M12.5 4.5L7 10l5.5 5.5"),
  left: icon("M12 5l-5 5 5 5"),
  right: icon("M8 5l5 5-5 5"),
  check: icon("M4.5 10.5l3.5 3.5 7.5-8"),
  file: icon("M11 3H6.5A1.5 1.5 0 005 4.5v11A1.5 1.5 0 006.5 17h7a1.5 1.5 0 001.5-1.5V7zM11 3v4h4"),
  pause: icon("M10 3a7 7 0 110 14 7 7 0 010-14zM8.3 7.5v5M11.7 7.5v5"),
  moon: icon("M16 12.3A6.5 6.5 0 017.7 4 6.5 6.5 0 1016 12.3z"),
  open: icon("M11.5 4.5h4v4M15.5 4.5L9 11M13.5 11.5v3a1 1 0 01-1 1h-7a1 1 0 01-1-1v-7a1 1 0 011-1h3"),
  doc: icon("M11 3H6.5A1.5 1.5 0 005 4.5v11A1.5 1.5 0 006.5 17h7a1.5 1.5 0 001.5-1.5V7zM11 3v4h4M7.5 10.5h5M7.5 13.5h5"),
  spark: icon("M10 3v3M10 14v3M3 10h3M14 10h3M5.5 5.5l2 2M12.5 12.5l2 2M14.5 5.5l-2 2M7.5 12.5l-2 2"),
  quote: icon("M5 7.5h4v4H6.5L5 14zM11 7.5h4v4h-2.5L11 14"),
  sliders: icon("M3.5 6.5H5M9 6.5h7.5M3.5 13.5H11M15 13.5h1.5M7 4.5a2 2 0 110 4 2 2 0 010-4zM13 11.5a2 2 0 110 4 2 2 0 010-4z"),
  pencil: icon("M12.5 4.5l3 3M4 16l.8-3.6 8.9-8.9a1.4 1.4 0 012 0l.8.8a1.4 1.4 0 010 2l-8.9 8.9z"),
  stop: `<svg viewBox="0 0 20 20"><rect x="5.5" y="5.5" width="9" height="9" rx="1.8" fill="currentColor" stroke="none"/></svg>`,
};

let board = null;
let toBottom = false;       // after I send something: show the end of the chat, where it went
// Not sent yet, kept while this tab (or the app) is open, through a reload too: {drafts, toolPick, planPick}.
const session = (() => { try { return sessionStorage; } catch { return null; } })();
const unsent = (() => { try { return JSON.parse(session.getItem("unsent")) || {}; } catch { return {}; } })();
function keepUnsent() {
  const all = {...drafts};                 // one still on its way too: closing the page now may be what stops it arriving
  for (const s of sending) if (!s.done) all[s.to] = joined(s.text, all[s.to]);
  try { session.setItem("unsent", JSON.stringify({drafts: all, toolPick, planPick: [...planPick]})); } catch { /* no storage: as before */ }
}
const joined = (a, b) => [a, b].filter((x) => x?.trim()).join("\n\n");
const drafts = unsent.drafts || {};     // message box text, by thread id or "new:<project>"
// My replies on their way: in the chat from the moment I send them, until a board that has them is drawn (#224).
let sending = [];           // {to: thread id, text, files, after: the chat's last message then, slow, done: board loads started when it was in}
let typedAt = 0;            // when I last typed in the message box
const notices = {};         // a line above a chat's message box for a while, by thread id (e.g. "Reported")
let editing = null;         // {id, text}: one of my messages being edited, in place
let loads = 0, staleUpTo = 0; // board loads started; ones up to staleUpTo began before something I did, or before the one on screen: ignored
let completeOpen = false;   // Complete is collapsed until I open it, each time the page is opened
let seenOpen = new Set(), seenQueued = new Set();   // ids per column at the last render: one that changes column slides in

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r.json();
}
const post = (path, body) => api(path, body instanceof FormData ? {method: "POST", body}
  : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body ?? {})});

// ---------- where we are ----------
function where() {
  const [, slug, rest] = location.hash.match(/^#\/([^/]+)(?:\/(.+))?/) || [];
  return {slug: slug && decodeURIComponent(slug), sel: rest && rest !== "new" ? +rest : null, chat: !!rest};
}
function go(slug, rest) { location.hash = `#/${encodeURIComponent(slug)}${rest != null ? "/" + rest : ""}`; }

// Claude writes light markdown: **bold**, `code`, [text](url), bare links, "## " headings. Escaped first, so no HTML gets through.
function md(text) {
  const a = (href, label) => `<a href="${href}" target="_blank" rel="noopener">${label}</a>`;
  return esc(text)
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<)]+)/g, (m, label, href, bare) => href ? a(href, label) : a(bare, bare))
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[\s(])\*([^*\s][^*\n]*?)\*(?=[\s).,;:!?]|$)/g, "$1<i>$2</i>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/^#{1,4} (.+)$/gm, "<b>$1</b>");
}
// Claude's replies (and a tool's documents) as blocks, like Claude's own chat: paragraphs, bullet and numbered lists,
// headings, code blocks, quotes, tables and rules.
const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
// flow: a document's paragraphs, whose lines are wrapped at a width, run together (a reply keeps its line breaks).
function blocks(text, flow = false) {
  const out = [];
  let list = null, para = [], code = null, quote = [], table = [];
  const flushPara = () => { if (para.length) out.push(`<p>${flow ? md(para.join(" ")) : para.map(md).join("<br>")}</p>`); para = []; };
  const closeList = () => { if (list) out.push(`</${list}>`); list = null; };
  const flushQuote = () => { if (quote.length) out.push(`<blockquote>${flow ? md(quote.join(" ")) : quote.map(md).join("<br>")}</blockquote>`); quote = []; };
  const flushTable = () => {
    if (!table.length) return;
    const head = table.length > 1 && /^[\s|:-]+$/.test(table[1]) && table[1].includes("-");
    const rows = table.filter((_, i) => !(head && i === 1)).map(cells);
    const row = (r, tag) => `<tr>${r.map((c) => `<${tag}>${md(c)}</${tag}>`).join("")}</tr>`;
    out.push(`<div class="table"><table>${head ? `<thead>${row(rows[0], "th")}</thead>` : ""}<tbody>${rows.slice(head ? 1 : 0).map((r) => row(r, "td")).join("")}</tbody></table></div>`);
    table = [];
  };
  for (const raw of String(text ?? "").split("\n")) {
    const line = raw.trimEnd();
    if (code != null) {
      if (/^\s*```/.test(line)) { out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`); code = null; } else code.push(raw);
      continue;
    }
    if (/^\s*\|/.test(line)) { flushPara(); closeList(); flushQuote(); table.push(line); continue; }
    flushTable();
    const q = line.match(/^\s*> ?(.*)$/);
    if (q) { flushPara(); closeList(); quote.push(q[1]); continue; }
    flushQuote();
    if (/^\s*```/.test(line)) { flushPara(); closeList(); code = []; continue; }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { flushPara(); closeList(); out.push("<hr>"); continue; }
    const item = line.match(/^\s*(?:[-*•]|(\d+)[.)]) (.*)$/);
    if (item) {
      flushPara();
      const kind = item[1] ? "ol" : "ul";
      // A blank line, code or bullets between numbered items ends the list, so the next one carries on from its written number.
      if (list !== kind) { closeList(); out.push(item[1] && +item[1] !== 1 ? `<ol start="${+item[1]}">` : `<${kind}>`); list = kind; }
      out.push(`<li>${md(item[2])}</li>`);
      continue;
    }
    closeList();
    if (!line.trim()) { flushPara(); continue; }
    const h = line.match(/^(#{1,4}) (.+)$/);
    if (h) { flushPara(); out.push(`<p class="h h${h[1].length}">${md(h[2])}</p>`); continue; }
    para.push(line);
  }
  if (code != null) out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`);
  flushPara(); closeList(); flushQuote(); flushTable();
  return out.join("");
}

// The same text as one plain line, for the lists.
const plain = (text) => String(text ?? "").replace(/^\s*(?:[-*•]|\d+[.)]|#{1,4}) /gm, "").replace(/\[([^\]\n]+)\]\([^)]+\)/g, "$1").replace(/[*`>]/g, "").replace(/\s+/g, " ").trim();

// Until it's named (by sorting, or a Plan chat's first answer): my own first words.
const titleOf = (t) => t.title || plain(t.messages.find((m) => m.author === "me")?.text).split(" ").slice(0, 6).join(" ") || "New ticket";
// Its number, before the title, without a #: what Claude means by "#184".
const numOf = (t) => `<span class="num">${t.id}</span>`;
const isDone = (t) => t.state === "done";
const isOpen = (t) => t.state === "waiting" || t.state === "discussing" || isDone(t);   // done: writing in it opens it again
const lastBy = (t, who) => [...t.messages].reverse().find((m) => m.author === who);
function findThread(p, id) { return p && id != null ? [...p.answered, ...p.pending, ...p.complete].find((t) => t.id === id) : null; }

// ---------- the lists ----------
// Being checked, answered or built: a pulsing blue dot (the word is only its tooltip). Held up by the usage limit
// isn't busy: nothing's being done for it until the limit resets.
const busyWord = (t) => t.limit_until || t.login_hold || t.retry ? "" : t.state === "building" ? "Running" : t.state === "discussing" ? "Thinking" : t.state === "triage" ? "Checking" : "";
// What the run on it is doing, on one line that replaces itself: "Thinking… 14 min · Searching the web".
function doingText(t, word) {
  const min = Math.floor((t.doing?.for_s || 0) / 60);
  const time = min >= 60 ? `${Math.floor(min / 60)} h ${min % 60} min` : min ? `${min} min` : "";
  return [word, [time, t.doing?.step].filter(Boolean).join(" · ")].filter(Boolean).join(" ");
}
const thinkingWord = (t) => t.state === "discussing" ? "Thinking…" : t.now ? "Checking, then building…" : "Checking…";
// When the limit resets: "7:21 pm", or "Sat 2:01 pm" when that's not today.
function whenText(at) {
  const d = new Date(at * 1000), time = d.toLocaleTimeString("en-AU", { hour: "numeric", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? time : `${d.toLocaleDateString("en-AU", { weekday: "short" })} ${time}`;
}
const limitText = (t) => `Usage limit reached · carries on at ${whenText(t.limit_until)}`;
const LOGIN_TEXT = "Waiting for Claude login to be renewed";
const retryText = (t) => `Couldn't ${t.state === "triage" ? "check" : "answer"}${t.retry.error ? ": " + t.retry.error : ""} · tries again at ${whenText(t.retry.at)}`;
const renewLink = `<button class="link" data-login>Renew</button>`;
// The next build, held back by the budget: "The week has reached today's line of 63% · carries on at 10:00 pm".
const budgetText = (t) => {
  const why = t.budget_wait.why;
  return `${why[0].toUpperCase()}${why.slice(1)}` + (t.budget_wait.at ? ` · carries on at ${whenText(t.budget_wait.at)}` : "");
};
// A tab's one dot: blue if anything's unread, else pulsing blue if anything's busy, else white if Open has something.
function tabDot(q) {
  const all = [...q.answered, ...q.pending];
  const kind = all.some((t) => t.unread) ? "unread" : all.some(busyWord) ? "busy" : q.answered.length ? "open" : "";
  return kind ? `<span class="dot ${kind}"></span>` : "";
}
// One look for every list: the number and title, then one or two lines. Open and Complete: what Claude said. Queued: what I asked.
function item(t, sel, arrived) {
  const open = isOpen(t);
  const sub = open ? plain(lastBy(t, "claude")?.text) || t.ask : t.ask || plain(lastBy(t, "me")?.text);
  const subLine = t.title || lastBy(t, "claude") ? sub : "";   // untitled, unanswered: the title is already my words
  const busy = busyWord(t);
  const canNow = !open && !t.now && t.state === "queued";
  const canClose = t.state !== "building" && t.state !== "discussing" && !isDone(t);
  // Running, or cut off part-way: it stays at the top of Queued, so it isn't dragged. Nor is one in Complete.
  const fixed = t.state === "building" || isDone(t) || (!open && t.resume);
  // The dot has its own spot on the right, halfway down, so ⚡ and ✕ (top right) never move it.
  const held = t.limit_until ? limitText(t) : t.login_hold ? LOGIN_TEXT : t.retry ? retryText(t) : "";
  const dot = busy ? `<span class="dot busy" title="${busy}"></span>`
    : held ? `<span class="dot limit" title="${esc(held)}"></span>` : t.unread ? `<span class="dot unread" title="Unread"></span>` : "";
  return `<div class="item ${t.id === sel ? "on" : ""} ${arrived ? "arrived" : ""} ${dot ? "has-dot" : ""}" data-open="${t.id}" ${fixed ? "data-fixed" : ""} role="button" tabindex="0">
      ${dot}<div class="item-title">${numOf(t)}<span class="t">${esc(titleOf(t))}</span>
        ${canNow || canClose ? `<span class="acts">
          ${canNow ? `<button class="act" data-now="${t.id}" title="Run now">${I.bolt}</button>` : ""}
          ${canClose ? `<button class="act" data-close="${t.id}" title="Close">${I.x}</button>` : ""}</span>` : ""}</div>
      ${subLine ? `<div class="item-sub">${esc(subLine)}</div>` : ""}
    </div>`;
}

// ---------- the chat ----------
function message(m, slug, fresh) {
  if (m.author === "me" && editing?.id === m.id) {
    return `<form class="edit-box" data-edit-form="${m.id}"><textarea rows="2">${esc(editing.text)}</textarea>
      <div class="edit-bar"><span class="meta">Everything after it is replaced</span>
        <button type="button" class="btn ghost" data-edit-cancel>Cancel</button><button type="submit" class="btn primary">Save</button></div></form>`;
  }
  if (m.author === "me" || m.author === "claude") {
    const docs = (m.docs || []).map((d) => `<button type="button" class="file-chip doc-chip" data-doc="${esc(d)}" title="${esc(d)}">${I.doc}${esc(docName(d))}</button>`);
    const files = m.attachments?.length || docs.length ? `<div class="files-out">${docs.join("")}${(m.attachments || []).map((a) =>
      `<a class="file-chip" href="/attachments/${encodeURIComponent(slug)}/${a.split("/").map(encodeURIComponent).join("/")}" target="_blank">${I.file}${esc(a.split("/").pop())}</a>`).join("")}</div>` : "";
    // Replies are written to be as short as they can be, so all of it shows. (Older ones kept extra details apart.)
    const text = m.details ? `${m.text}\n\n${m.details}` : m.text;
    const body = m.author === "claude" ? `<div class="prose">${blocks(text)}</div>` : `<div class="body">${md(text)}</div>`;
    const bubble = `<div class="msg ${m.author} ${fresh ? "fresh" : ""}">${body}${files}</div>`;
    // Like Claude's chat: Edit under my message (on hover, or a tap on a phone). Only in Plan, since the last build.
    return m.author === "me" && m.editable ? `<div class="me-wrap">${bubble}<div class="msg-acts">
      <button type="button" class="act" data-edit="${m.id}" title="Edit">${I.pencil}</button></div></div>` : bubble;
  }
  return `<div class="msg idle">${esc(m.text)}</div>`;
}

// One of mine that's on its way: as it will look, and saying so if it's taking a while (a big file).
function onItsWay(s) {
  const files = s.files.length ? `<div class="files-out">${s.files.map((f) => `<span class="file-chip">${I.file}${esc(f.name)}</span>`).join("")}</div>` : "";
  return `<div class="msg me ${s.drawn ? "" : "fresh"}"><div class="body">${md(s.text)}</div>${files}</div>`
    + (s.slow && !s.done ? `<div class="sending">Sending…</div>` : "");
}
// A board arrived (load n): the ones it has are no longer on their way. It may have one before its own answer is back.
function settleSent(n) {
  const words = (x) => x.replace(/\r\n/g, "\n").trim(), taken = new Set();
  sending = sending.filter((s) => {
    const t = board.projects.map((p) => findThread(p, s.to)).find(Boolean);
    const m = t?.messages.find((x) => x.author === "me" && x.id > s.after && !taken.has(x.id) && words(x.text) === words(s.text));
    if (m) { taken.add(m.id); landed.add(m.id); s.landed = true; }
    return !m && !(s.done != null && n > s.done);
  });
}
const landed = new Set();   // messages that were on screen while on their way: they don't slide in again

// ---------- tools: a chat worked through stages, leaving documents in the repo ----------
const toolOf = (slug) => board?.tools?.find((x) => x.slug === slug);
// A document's name under the reply: its path inside the tool's folder (research/rust.md → rust).
function docName(path) {
  const t = (board?.tools || []).find((x) => path.startsWith(x.folder + "/"));
  return (t ? path.slice(t.folder.length + 1) : path.split("/").pop()).replace(/\.md$/, "");
}
// The stages along the top of a tool chat: done ones dim, this one bold.
function stageLine(t) {
  const tool = toolOf(t.tool);
  if (!tool) return "";
  const steps = tool.stages.map((s, i) => `<span class="${i < t.stage ? "done" : i === t.stage ? "now" : ""}">${esc(s.name)}</span>`).join(`<span class="sep">›</span>`);
  return `<div class="stage-line">${I.spark}<b>${esc(tool.label)}</b><span class="steps">${steps}</span></div>`;
}
const toolPick = unsent.toolPick || {};   // a new ticket's tool, picked in the + menu, by draft key
function syncToolPick(dk) {
  const form = $(`#dock form[data-draft="${CSS.escape(dk)}"]`);
  if (!form) return;
  const tool = toolOf(toolPick[dk]), box = $(".tool-pick", form);
  if (!box) return;
  box.innerHTML = tool ? `<span class="tool-chip">${I.spark}${esc(tool.label)}<button type="button" data-tool-unpick title="Not a ${esc(tool.label)}">${I.x}</button></span>` : "";
  $("input[name=tool]", form).value = tool ? tool.slug : "";
  $("textarea", form).placeholder = tool ? tool.ask || `${tool.label}: what's it about?` : "Describe a ticket…";
  sendTitle(form);
}

function renderThread(p, t) {
  const center = $(".center"), msgs = $("#messages");
  center.classList.toggle("welcome", !t);
  $("#greeting").hidden = !!t;
  if (!t) {
    $("#thread-head").innerHTML = `<button class="icon-btn back" data-back title="Back">${I.back}</button>
      <div class="titles"><h2>New ticket</h2><div class="sub">${esc(p.slug)}</div></div>`;
    $("#greeting").innerHTML = `${$("#brand .mark").outerHTML}What's next for ${esc(p.slug)}?`;
    msgs.innerHTML = ""; msgs.dataset.sig = "";
    return renderDock(p, null);
  }
  // Phone only: a back arrow, the number and the title. On a wide screen the selected item in its column says it all.
  $("#thread-head").innerHTML = `<button class="icon-btn back" data-back title="Back">${I.back}</button>
    <div class="titles"><h2>${numOf(t)}${esc(titleOf(t))}</h2></div>`;

  if (editing && !t.messages.some((m) => m.id === editing.id && m.editable)) editing = null;   // left it, or it went to build
  // Only redraw the chat when it changed, so scrolling and selecting text aren't disturbed by the refresh.
  const last = t.messages[t.messages.length - 1], mine = sending.filter((s) => s.to === t.id);
  const sig = [t.id, t.state, t.messages.length, last?.id, t.limit_until, t.login_hold, t.retry?.at, t.tool ?? "", t.stage,
    t.messages.map((m) => `${m.id}${m.editable ? "e" : ""}${m.text.length}f${m.attachments?.length || 0}`).join(","), editing?.id ?? "", t.now,
    mine.map((s) => `${s.after}${s.slow && !s.done ? "s" : ""}${s.text.length}`).join(",")].join(":");
  let scroll = false;
  if (msgs.dataset.sig !== sig) {
    const [prevId, , , prevLast] = (msgs.dataset.sig || "").split(":");
    const sameThread = prevId === String(t.id);
    const atBottom = msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight < 60;
    const chatting = t.state === "discussing" || t.state === "triage";
    const tail = t.limit_until && chatting ? `<div class="thinking limit">${I.pause}${esc(limitText(t))}</div>`
      : t.login_hold && chatting ? `<div class="thinking limit">${I.pause}${LOGIN_TEXT}${renewLink}</div>`
      : t.retry ? `<div class="thinking limit">${I.pause}<span>${esc(retryText(t))}</span></div>`
      : chatting ? `<div class="thinking">${GLASS}<span class="doing"></span></div>` : "";
    msgs.innerHTML = `<div class="messages-inner">${stageLine(t)}${t.messages.map((m) => message(m, p.slug, sameThread && m.id > +prevLast && !landed.has(m.id))).join("")}${mine.map(onItsWay).join("")}${tail}</div>`;
    mine.forEach((s) => { s.drawn = true; });
    msgs.dataset.sig = sig;
    scroll = !sameThread || atBottom || toBottom;
  }
  const doing = $(".thinking .doing", msgs), text = doing && doingText(t, thinkingWord(t));
  if (doing && doing.textContent !== text) doing.textContent = doing.title = text;   // on its own: the chat isn't redrawn
  renderDock(p, t);
  if (scroll) msgs.scrollTop = msgs.scrollHeight;   // after the message box settles, which can change the chat's height
  const box = editing && $(".edit-box textarea", msgs);
  if (box && document.activeElement !== box) { grow(box); box.focus(); box.setSelectionRange(box.value.length, box.value.length); }
}

// The bottom of the chat: the message box, for every ticket. A waiting one also says when it runs.
// The box is built once per ticket and kept, so a ticket moving between columns never loses what I'm typing.
function renderDock(p, t) {
  const dock = $("#dock");
  const key = `${p.slug}:${t ? t.id : "new"}`, dk = t ? t.id : `new:${p.slug}`;
  if (dock.dataset.key !== key) {
    dock.dataset.key = key;
    dock.innerHTML = `<div class="dock-status"></div>
      <form class="composer" data-draft="${esc(dk)}">
        ${t ? "" : `<div class="tool-pick"></div><input type="hidden" name="tool" value="">`}
        <div class="picked"></div>
        <textarea name="text" rows="1"></textarea>
        <div class="bar">
          <div class="plus-wrap">
            <button type="button" class="tool plus" title="Add files${t && board.reports ? " or report this chat" : t ? "" : " or use a tool"}" aria-haspopup="menu">${I.plus}</button>
            <div class="menu" role="menu" hidden>
              <button type="button" role="menuitem" data-pick-files>${I.clip}Add files</button>
              ${t && board.reports ? `<button type="button" role="menuitem" data-report>${I.flag}Report this chat</button>` : ""}
              ${t ? "" : (board.tools || []).map((x) => `<button type="button" role="menuitem" data-tool-pick="${esc(x.slug)}" title="${esc(x.description)}">${I.spark}${esc(x.label)}</button>`).join("")}
            </div>
            <input type="file" name="files" multiple hidden>
          </div>
          <span class="spacer"></span>
          ${t ? `<div class="seg"><button type="button" data-mode="ask">Plan</button><button type="button" data-mode="build">Build</button></div>` : ""}
          <button type="submit" class="send" title="Send">${I.send}</button>
        </div>
      </form>`;
    const ta = $("textarea", dock);
    ta.value = drafts[dk] || "";
    grow(ta);
    if (matchMedia("(min-width: 761px)").matches) ta.focus();
  }
  syncDock(t);
  if (!t) syncToolPick(dk);
}

// Plan or Build. Open tickets keep theirs on the server. A waiting ticket is Build until I pick Plan here; sending then
// takes it off the queue and back to Open (with a message: answered straight away).
const planPick = new Set(unsent.planPick);   // waiting tickets I've switched to Plan, not yet sent
function modeOf(t) {
  if (!t) return "new";
  if (isOpen(t)) return t.mode === "ask" ? "ask" : "build";
  return planPick.has(t.id) && t.state === "queued" ? "ask" : "build";
}

// Mode-dependent bits of the message box, updated in place so typing is never interrupted.
function syncDock(t) {
  const dock = $("#dock"), form = $("form", dock);
  if (!form) return;
  // A new ticket has no switch: sorting decides if it's a chat or a clear instruction. Nor does one being sorted.
  const sorting = t?.state === "triage", waiting = t && !isOpen(t) && !sorting;
  const mode = modeOf(t), text = $("textarea", form).value.trim();
  form.dataset.mode = mode;
  form.dataset.waiting = waiting ? "1" : "";
  const seg = $(".seg", form);
  if (seg) {
    seg.hidden = sorting;
    seg.classList.toggle("build", mode === "build");
    seg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
    const fixed = waiting && t.state !== "queued";            // running: it can't go back yet
    $("[data-mode=ask]", seg).disabled = fixed;
    $("[data-mode=ask]", seg).title = fixed ? "Running: back to Plan once it's done" : "";
  }
  if (t) $("textarea", form).placeholder = "Reply…";
  const send = $(".send", form);
  // While it's Thinking, Checking or Running, and I'm not typing: Stop. (Typing: passed on to the run, which answers it all in one reply.)
  // Switched to Build while a Plan answer is coming: Build, which drops that answer and builds instead.
  const stop = !!t?.can_stop && !text && !(t.state === "discussing" && mode === "build");
  form.dataset.stop = stop ? "1" : "";
  send.classList.toggle("stop", stop);
  // Queued for tonight and nothing typed: there's nothing to send, but holding it is Run now.
  const holdOnly = !stop && !text && mode === "build" && t?.state === "queued" && !t.now;
  form.dataset.holdOnly = holdOnly ? "1" : "";
  send.classList.toggle("hold-only", holdOnly);
  send.disabled = stop || holdOnly ? false
    : !text && (!t || sorting || isDone(t) || (mode === "ask" && !waiting) || (mode === "build" && waiting));
  sendTitle(form);
  if (hold && !canHold(send)) endHold();
  sendIcon(send);
  const status = $(".dock-status", dock);
  status.innerHTML = t && notices[t.id] ? notices[t.id] : !waiting ? nextStage(t) : t.limit_until ? `${I.pause}${esc(limitText(t))}`
    : t.login_hold ? `${I.pause}${LOGIN_TEXT}${renewLink}`
    : t.state === "building" ? `${GLASS}<span class="doing">${esc(doingText(t, "Working on it…"))}</span>`
    : t.budget_wait ? `${t.now ? I.bolt : I.moon}${esc(budgetText(t))}${t.now ? "" : `<button class="link" data-now="${t.id}">Run now</button>`}`
    : t.now ? `${I.bolt}Runs next`
    : `${I.moon}Builds tonight<button class="link" data-now="${t.id}">Run now</button>`;
}

function sendTitle(form) {
  const mode = form.dataset.mode, now = holdBuilds(form) ? " (hold: build now)" : "";
  $(".send", form).title = form.dataset.stop ? "Stop" : form.dataset.holdOnly ? "Hold: build now" : mode === "ask" && form.dataset.waiting ? "Back to Plan"
    : mode !== "build" ? "Send" + now : now ? "Build tonight" + now : "Build";
}

// A tool chat waiting on me: Next, on to its next stage (a work stage is queued like a build).
function nextStage(t) {
  const tool = t && t.state === "waiting" && t.next_stage != null && toolOf(t.tool), s = tool && tool.stages[t.next_stage];
  if (!s) return "";
  return `<button type="button" class="next-stage" data-next="${t.id}" title="${s.kind === "work" ? "Queued like a build: tonight, or ⚡ to run it now" : "Answered straight away"}">Next: ${esc(s.name)} ›</button>`
    + (s.kind === "work" ? `<span>queued for tonight</span>` : "");
}

// ---------- the document reader: a tool's document, as it is now on dev ----------
let docSel = "";              // the passage last selected in it: kept, since tapping Quote can clear the selection
async function openDoc(path) {
  const id = where().sel, sheet = $("#doc");
  sheet.hidden = false;
  docSel = ""; $("[data-quote]", sheet).disabled = true;
  $("#doc-title").textContent = docName(path);
  $("#doc-path").textContent = path;
  const body = $("#doc-body");
  body.innerHTML = `<div class="thinking">${GLASS}Loading…</div>`;
  body.scrollTop = 0;
  try {
    const d = await api(`/api/threads/${id}/doc?path=${encodeURIComponent(path)}`);
    const h = d.text.match(/^# (.+)$/m);
    if (h) $("#doc-title").textContent = plain(h[1]);
    body.innerHTML = blocks(d.text, true);
  } catch (e) { body.innerHTML = `<div class="empty">${esc(errText(e))}</div>`; }
}
function closeDoc() { $("#doc").hidden = true; }
document.addEventListener("selectionchange", () => {
  const sheet = $("#doc"), sel = getSelection();
  if (sheet.hidden || !sel || sel.isCollapsed || !$("#doc-body").contains(sel.anchorNode)) return;
  docSel = sel.toString().trim();
  $("[data-quote]", sheet).disabled = !docSel;
});
// Quote in reply: the passage goes in the message box as a quote, to say what's wrong with it.
function quoteDoc() {
  const text = docSel, ta = $("#dock textarea");
  if (!text || !ta) return;
  const q = text.split("\n").map((l) => "> " + l).join("\n");
  ta.value = (ta.value.trim() ? ta.value.trimEnd() + "\n\n" : "") + q + "\n\n";
  drafts[ta.closest("form").dataset.draft] = ta.value;
  closeDoc();
  grow(ta); ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
  const {slug, sel} = where();
  syncDock(findThread(board.projects.find((p) => p.slug === slug), sel));
}

// ---------- the page ----------
// Two meters in the top bar (#96): how full the 5-hour window is, and how much of today's own share of the week is
// used (Sunday's: from 49 % of the week to 63 %; 0 while the week is below that). The exact figures are in their tooltips.
function usageMeters(u) {
  if (!u?.reading) return "";
  const p = (x) => `${Math.round(Math.min(1, Math.max(0, x)) * 100)}%`;
  // A figure this page doesn't get (it's older or newer than the server) leaves its meter out.
  const meter = (cls, label, value, title) => !Number.isFinite(value) ? "" : `<span class="meter ${cls}" title="${esc(title)}"><span class="m-label">${label}</span>`
    + `<span class="m-bar"><i style="width:${p(value)}"></i></span><span class="m-num">${p(value)}</span></span>`;
  const r = u.reading, resets = r.five_resets && r.five_resets * 1000 > Date.now() ? ` · resets ${whenText(r.five_resets)}` : "";
  return meter(u.five_hour >= 0.8 ? "high" : "", "5h", u.five_hour, `5-hour window: ${p(u.five_hour)} used${resets}`)
    + meter(u.today_used >= 0.8 ? "high" : "", "Today", u.today_used,
      `Week at ${p(u.week_used)}, may go to ${p(u.week_line)} today`);
}
// The version this page came from (the server writes it in), so one opened from an old saved copy knows it's old (#136).
const version = document.documentElement.dataset.version;
// In the middle of something a reload would spoil: a dialog open, a message being edited, sent or dragged, files picked,
// or the message box typed in within the last minute. Text left in a message box doesn't count: it's kept (unsent).
const midway = () => !!document.querySelector(".sheet:not([hidden])") || !!editing || !!drag
  || !!$("#dock form")?.dataset.busy || sending.some((s) => !s.done) || !!$("#dock input[type=file]")?.files.length
  || (Date.now() - typedAt < 60000 && !!$("#dock textarea")?.value.trim());
// Loads the page again if idle-code now runs another version: once per version, so it can't go round in circles.
function reloadIfOld() {
  if (!version || !board.version || board.version === version || midway()) return false;
  try {
    if (session.getItem("reloaded-for") === board.version) return false;
    session.setItem("reloaded-for", board.version);
  } catch { return false; }
  keepUnsent();
  location.reload();
  return true;
}
async function loadBoard() {
  const n = ++loads;
  let b;
  try { b = await api("/api/board"); } catch (e) { $("#usage").textContent = "Can't reach idle-code: " + e.message; return; }
  if (n <= staleUpTo) return;                // asked for before Stop, an edit or a newer board, which are already on screen
  staleUpTo = n;
  board = b;
  settleSent(n);
  if (reloadIfOld()) return;
  $("#usage").innerHTML = usageMeters(board.usage);
  render();
}

// Every redraw makes new dots, and a new element starts its animation from the beginning: that's the pulse jumping.
// Pinning every pulse to the page's clock means a redrawn dot carries on exactly where the old one was.
function render() {
  try { draw(); } finally { syncPulses(); }
}
function syncPulses() {
  document.getAnimations?.().forEach((a) => { if (a.animationName === "pulse" && a.startTime !== 0) a.startTime = 0; });
}

function draw() {
  if (drag) { drag.missed = true; return; }    // not under my finger (it may become a drag): drawn when I let go
  if (!board) return;
  renderLoginBar();
  renderWallsBar();
  const slugs = board.projects.map((p) => p.slug);
  let {slug, sel, chat} = where();
  // idle-code itself has no tab: the brand opens it, and it's always built first (the server puts it first).
  const self = board.reports, tabs = slugs.filter((s) => s !== self);
  if (!slugs.includes(slug)) {
    slug = slugs.includes(localStorage.getItem("tab")) ? localStorage.getItem("tab") : tabs[0] ?? slugs[0];
    if (slug) history.replaceState(null, "", `#/${encodeURIComponent(slug)}`);
    sel = null; chat = false;
  }
  localStorage.setItem("tab", slug);
  const p = board.projects.find((q) => q.slug === slug), i = tabs.indexOf(slug), mine = board.projects.find((q) => q.slug === self);
  $("#brand").classList.toggle("on", !!self && slug === self);
  $("#brand").disabled = !mine;
  $("#brand .brand-dot").innerHTML = mine ? tabDot(mine) : "";
  $("#projects").innerHTML = board.projects.filter((q) => q.slug !== self).map((q) => `<button class="proj ${q.slug === slug ? "on" : ""}" data-tab="${esc(q.slug)}">
      ${esc(q.slug)}${tabDot(q)}</button>`).join("")
    + (tabs.length > 1 && i >= 0 ? `<button class="move" data-dir="-1" ${i ? "" : "disabled"} title="Higher priority">${I.left}</button>
      <button class="move" data-dir="1" ${i < tabs.length - 1 ? "" : "disabled"} title="Lower priority">${I.right}</button>` : "")
    + `<button class="move add-proj" data-add title="Add a project">${I.plus}</button>`
    + (i >= 0 ? `<button class="move add-proj" data-remove title="Remove ${esc(slug)} from idle-code">${I.minus}</button>` : "")
    + (p ? `<button class="move" data-settings title="${esc(slug)} settings">${I.sliders}</button>` : "");
  // Review is per project: the open tab's points only, greyed out when it has nothing to check.
  const reviews = p ? p.review : 0;
  $("#review-btn").innerHTML = "Review" + (reviews ? ` <span class="badge">${reviews}</span>` : "");
  $("#review-btn").disabled = !reviews;
  if (!p) { $("#open-list").innerHTML = `<div class="empty-list">No projects</div>`; return; }

  const t = findThread(p, sel);
  if (sel != null && !t) { follow(slug, sel); return; }
  $("#layout").classList.toggle("chat", chat);
  $("#new-btn").classList.toggle("on", !t);

  $("#open-count").textContent = p.answered.length || "";
  $("#wait-count").textContent = p.pending.length || "";
  $("#open-list").innerHTML = p.answered.map((x) => item(x, sel, seenQueued.has(x.id))).join("");
  $("#wait-list").innerHTML = p.pending.map((x) => item(x, sel, seenOpen.has(x.id))).join("");
  const showDone = completeOpen && p.complete.length > 0;
  $("#done-count").textContent = p.complete.length || "";
  $("#done-head").disabled = !p.complete.length;
  $("#done-head").setAttribute("aria-expanded", showDone);
  $("#done-list").hidden = !showDone;
  $("#done-list").innerHTML = showDone ? p.complete.map((x) => item(x, sel, seenOpen.has(x.id) || seenQueued.has(x.id))).join("") : "";
  seenOpen = new Set(p.answered.map((x) => x.id));
  seenQueued = new Set(p.pending.map((x) => x.id));

  renderThread(p, t);
  markRead(t);
}

// ---------- dragging the lists into my order ----------
// Mouse: drag one. Phone: press and hold, then drag (moving straight away scrolls). Alt+↑/↓ on a focused one.
// Queued is the order they're built in; one running or cut off stays on top. Only within its own list.
let drag = null;             // {el, list, x0, y0, y, top0, order, on, timer}
let dragEnded = 0;           // the click that ends a drag doesn't open the chat
const listIds = (list) => [...list.querySelectorAll(":scope > .item")].map((x) => +x.dataset.open);

document.addEventListener("pointerdown", (e) => {
  const it = e.target.closest(".list > .item");
  if (!it || e.button || e.target.closest(".act") || it.dataset.fixed || it.parentElement.children.length < 2) return;
  const touchy = e.pointerType !== "mouse";
  drag = {el: it, list: it.parentElement, x0: e.clientX, y0: e.clientY, y: e.clientY, touch: touchy, on: false};
  if (touchy) drag.timer = setTimeout(startDrag, 350);
});
function startDrag() {
  const d = drag;
  if (!d || d.on || !d.el.isConnected) return;
  d.on = true;
  d.top0 = d.el.getBoundingClientRect().top;
  d.order = listIds(d.list);
  d.el.classList.add("dragging");
  d.list.classList.add("sorting");
  if (d.touch) navigator.vibrate?.(10);
  requestAnimationFrame(autoScroll);
}
addEventListener("pointermove", (e) => {
  if (!drag) return;
  drag.y = e.clientY;
  if (!drag.on) {
    if (Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < (drag.touch ? 8 : 5)) return;
    if (drag.touch) return endDrag();          // a swipe before the hold: it scrolls
    startDrag();
  }
  moveDrag();
});
// Where it would go: before the first one (that can move) whose middle is below my finger. It follows the finger.
function moveDrag() {
  const {el, list, y} = drag;
  const others = [...list.querySelectorAll(":scope > .item:not([data-fixed])")].filter((x) => x !== el);
  const before = others.find((x) => { const r = x.getBoundingClientRect(); return y < r.top + r.height / 2; }) || null;
  if (el.nextElementSibling !== before) list.insertBefore(el, before);
  el.style.transform = "";
  el.style.transform = `translateY(${drag.top0 + (y - drag.y0) - el.getBoundingClientRect().top}px)`;
}
// Near the top or bottom of what scrolls (the list; the whole page on the phone): keep scrolling while held there.
function autoScroll() {
  if (!drag?.on) return;
  let box = drag.list;
  while (box && !/(auto|scroll)/.test(getComputedStyle(box).overflowY)) box = box.parentElement;
  if (box) {
    const r = box.getBoundingClientRect(), edge = 48, y = drag.y;
    const by = y < r.top + edge ? -Math.ceil((r.top + edge - y) / 4) : y > r.bottom - edge ? Math.ceil((y - r.bottom + edge) / 4) : 0;
    if (by) { const was = box.scrollTop; box.scrollTop += by; if (box.scrollTop !== was) moveDrag(); }
  }
  requestAnimationFrame(autoScroll);
}
function endDrag() {
  const d = drag;
  if (!d) return;
  drag = null;
  clearTimeout(d.timer);
  if (!d.on) return d.missed && render();
  dragEnded = Date.now();
  d.el.classList.remove("dragging");
  d.el.style.transform = "";
  d.list.classList.remove("sorting");
  const order = listIds(d.list);
  if (order.join() === d.order.join()) return render();
  placeItem(+d.el.dataset.open, order);
}
addEventListener("pointerup", endDrag);
addEventListener("pointercancel", endDrag);
// Holding still, then dragging: the page mustn't scroll instead, nor the long press open a menu or select text.
document.addEventListener("touchmove", (e) => { if (drag?.on) e.preventDefault(); }, {passive: false});
document.addEventListener("contextmenu", (e) => { if (drag) e.preventDefault(); });
addEventListener("click", (e) => {
  if (Date.now() - dragEnded < 500 && e.target.closest(".list")) { e.preventDefault(); e.stopImmediatePropagation(); }
}, true);

// Put it there on the board straight away (no jumping back until the next load), and tell idle-code.
async function placeItem(id, order) {
  const p = board.projects.find((q) => q.slug === where().slug), i = order.indexOf(id);
  for (const k of ["answered", "pending"]) {
    if (p?.[k].some((t) => t.id === id)) p[k].sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
  }
  render();
  try { await post(`/api/threads/${id}/place`, {above: order[i - 1] ?? null, below: order[i + 1] ?? null}); } catch {}
  await loadBoard();
}
function nudge(el, dir) {
  const list = el.parentElement, order = listIds(list), id = +el.dataset.open, i = order.indexOf(id), j = i + dir;
  const there = list.querySelector(`:scope > .item[data-open="${order[j]}"]`);
  if (el.dataset.fixed || !there || there.dataset.fixed) return;
  [order[i], order[j]] = [order[j], order[i]];
  placeItem(id, order).then(() => document.querySelector(`.list > .item[data-open="${id}"]`)?.focus());
  document.querySelector(`.list > .item[data-open="${id}"]`)?.focus();
}

// The open chat is on screen: what's in it has been read.
function markRead(t) {
  if (!t?.unread || document.hidden) return;
  t.unread = false;
  post(`/api/threads/${t.id}/read`, {upto: Math.max(0, ...t.messages.map((m) => m.id))}).catch(() => {});
  render();
}

// The selected ticket left the board: joined to another one (follow it there), or done over a day ago (back to New).
async function follow(slug, id) {
  let to = null;
  try {
    const t = (await api(`/api/threads/${id}`)).thread;
    if (t.project === slug && t.state !== "done" && t.state !== "merged") return void setTimeout(loadBoard, 1000);   // just sent: the next board has it
    to = t.merged_into;
  } catch {}
  if (where().sel === id) to ? go(slug, to) : go(slug);
}

function grow(ta) { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 280) + "px"; }

async function send(now) {
  const form = $("#dock form");
  if (!form || form.dataset.busy || form.dataset.stop) return;    // Stop is a click, never Enter
  const {slug, sel} = where(), ta = $("textarea", form), mode = form.dataset.mode, text = ta.value.trim();
  const waiting = !!form.dataset.waiting;
  const runNow = !!form.dataset.holdOnly;                         // already queued, nothing typed: only a hold does anything
  if ($(".send", form).disabled || (runNow && !now)) return;
  const fd = new FormData(form);
  if (now) fd.append("now", "true");
  form.dataset.busy = "1";
  const reply = sel != null && text ? showSent(form, sel, text) : null;
  if (!reply) ta.disabled = true;
  try {
    if (sel == null) {
      fd.append("project", slug);
      const {id} = await post("/api/tickets", fd);
      delete drafts[`new:${slug}`];
      staleUpTo = loads;
      await loadBoard();                  // the text stays in the box until its chat can open
      delete toolPick[`new:${slug}`]; syncToolPick(`new:${slug}`);
      form.reset(); ta.value = ""; $(".picked", form).innerHTML = "";
      return go(slug, id);                // the new ticket opens, like a new chat
    } else if (runNow) {
      await post(`/api/threads/${sel}/now`);
    } else {
      if (waiting && mode === "ask") { await post(`/api/threads/${sel}/plan`); planPick.delete(sel); }   // back to Open
      if (text) await post(`/api/threads/${sel}/messages`, fd);
      else if (!waiting && mode === "build") await post(`/api/threads/${sel}/build`, {now: !!now});   // the plan so far is enough
    }
    if (reply) { reply.done = staleUpTo = loads; render(); }       // boards asked for before it was in don't have it
    else toBottom = true;
    await loadBoard();
  } catch (err) {
    if (reply) await loadBoard();         // it may have got there, with only the answer lost
    if (!reply?.landed) {
      if (reply) takeBack(reply);
      alert("Couldn't send: " + err.message);
    }
  } finally {
    toBottom = false; delete form.dataset.busy; ta.disabled = false;
    if (reply) clearTimeout(reply.timer);
    const at = where();
    syncDock(findThread(board?.projects.find((p) => p.slug === at.slug), at.sel));
  }
}

// A reply goes from the box into the chat as I send it, without waiting for a file to upload or the next board.
function showSent(form, to, text) {
  const t = findThread(board.projects.find((p) => p.slug === where().slug), to), ta = $("textarea", form);
  const s = {to, text, files: [...$("input[type=file]", form).files], after: t?.messages.at(-1)?.id ?? 0};
  s.timer = setTimeout(() => { s.slow = true; render(); }, 600);
  sending.push(s);
  delete drafts[to];
  form.reset(); ta.value = ""; grow(ta); $(".picked", form).innerHTML = "";
  toBottom = true;
  render();
  toBottom = false;
  return s;
}
// It didn't get there: back in its box, files too, before anything I've typed since.
function takeBack(s) {
  sending = sending.filter((x) => x !== s);
  drafts[s.to] = joined(s.text, drafts[s.to]);
  const form = $(`#dock form[data-draft="${s.to}"]`);
  if (form) {
    const ta = $("textarea", form), input = $("input[type=file]", form), dt = new DataTransfer();
    [...s.files, ...input.files].forEach((f) => dt.items.add(f));
    input.files = dt.files;
    showPicked(input);
    ta.value = drafts[s.to]; grow(ta);
  }
  render();
}

// Holding the send button in Build, or on a new ticket: the arrow turns into ⚡, and letting go sends it to be built now,
// once it's checked (a new ticket that's a question is still answered in Plan). Letting go off the button sends nothing.
// One that's already queued needs no words: holding is Run now on it, and a tap does nothing.
// A tap is a click, as ever: tonight, or a new ticket for sorting to decide.
let hold = null;             // {el, x, y, on, timer}: on once held long enough
let heldAt = 0;              // the click that ends a hold doesn't send again
// Where holding means build now: Build (not while it's being checked), or a new ticket (a tool chat starts at its first stage).
function holdBuilds(form) {
  const mode = form.dataset.mode, seg = $(".seg", form);
  return mode === "new" ? !toolOf(toolPick[form.dataset.draft]) : mode === "build" && !!seg && !seg.hidden;
}
function canHold(btn) {
  const form = btn.closest("form");
  return btn.isConnected && !btn.disabled && !form.dataset.stop && !form.dataset.busy && holdBuilds(form);
}
function overHold() {
  const r = hold.el.getBoundingClientRect(), slack = 12;     // a finger is bigger than the button
  return hold.x > r.left - slack && hold.x < r.right + slack && hold.y > r.top - slack && hold.y < r.bottom + slack;
}
function sendIcon(btn) {
  const now = !!hold?.on && hold.el === btn && overHold();
  const name = btn.closest("form").dataset.stop ? "stop" : now ? "bolt" : "send";
  btn.classList.toggle("now", now);
  if (btn.dataset.icon !== name) { btn.dataset.icon = name; btn.innerHTML = I[name]; }
}
function endHold() {
  const h = hold;
  if (!h) return;
  hold = null;
  clearTimeout(h.timer);
  if (h.on) heldAt = Date.now();
  sendIcon(h.el);
}
document.addEventListener("pointerdown", (e) => {
  const btn = e.target.closest("#dock .send");
  if (!btn || e.button || !e.isPrimary || !canHold(btn)) return;
  endHold();
  hold = {el: btn, x: e.clientX, y: e.clientY, on: false};
  hold.timer = setTimeout(() => {
    if (!canHold(btn)) return endHold();
    hold.on = true;
    navigator.vibrate?.(10);
    sendIcon(btn);
  }, 500);
});
addEventListener("pointermove", (e) => {
  if (!hold || !e.isPrimary) return;
  hold.x = e.clientX; hold.y = e.clientY;
  if (hold.on) sendIcon(hold.el);
  else if (!overHold()) endHold();
});
addEventListener("pointerup", (e) => {
  if (!hold || !e.isPrimary) return;
  hold.x = e.clientX; hold.y = e.clientY;
  const go = hold.on && overHold() && canHold(hold.el);
  endHold();
  if (go) send(true);
});
addEventListener("pointercancel", endHold);
document.addEventListener("contextmenu", (e) => { if (hold) e.preventDefault(); });
addEventListener("click", (e) => {
  if (Date.now() - heldAt < 500 && e.target.closest?.("#dock .send")) { e.preventDefault(); e.stopImmediatePropagation(); }
}, true);

// Stop and an edit show straight away, as the server will have them, without waiting for it: the ticket is changed
// here and drawn, and a board load that was already on its way (from before) is ignored when it arrives.
function locally(id, change) {
  const p = board?.projects.find((q) => findThread(q, id)), t = p && findThread(p, id);
  if (!t) return;
  change(t);
  p.answered = p.answered.filter((x) => x !== t);
  p.pending = p.pending.filter((x) => x !== t);
  (isOpen(t) ? p.answered : p.pending).unshift(t);     // back in Open, at the top
  staleUpTo = loads;
  render();
}
const note = (t, text) => t.messages.push({id: (t.messages.at(-1)?.id ?? 0) + 0.5, author: "idle", text, attachments: []});

async function stopRun(id) {
  locally(id, (t) => {
    t.running = t.can_stop = false; t.retry = null; t.login_hold = false;
    if (t.state === "triage") t.mode = "ask";        // stopped while it was checked: back in Plan
    t.state = "waiting"; t.now = 0;
    note(t, "Stopped.");
  });
  try { await post(`/api/threads/${id}/stop`); } catch (err) { alert("Couldn't stop: " + errText(err)); }
  staleUpTo = loads;
  await loadBoard();
}

// ---------- editing one of my messages (Plan) ----------
const editedThread = () => findThread(board.projects.find((p) => p.slug === where().slug), where().sel);
function startEdit(id) {
  const m = editedThread()?.messages.find((x) => x.id === id);
  if (!m) return;
  editing = {id, text: m.text};
  render();
}
function cancelEdit() { editing = null; render(); }
async function saveEdit() {
  const form = $(".edit-box"), text = editing?.text.trim();
  if (!form || !text || form.dataset.busy) return;
  if (text === editedThread()?.messages.find((m) => m.id === editing.id)?.text) return cancelEdit();   // unchanged
  form.dataset.busy = "1";
  const id = editing.id, sel = where().sel;
  editing = null; toBottom = true;
  locally(sel, (t) => {                               // what came after it goes, and it's answered again
    const i = t.messages.findIndex((m) => m.id === id);
    t.messages = [...t.messages.slice(0, i), {...t.messages[i], text}];
    t.state = "discussing"; t.running = false; t.ask = text.split("\n")[0];
  });
  toBottom = false;
  try { await post(`/api/threads/${sel}/messages/${id}/edit`, {text}); } catch (err) { alert("Couldn't edit: " + errText(err)); }
  staleUpTo = loads;
  await loadBoard();
}

// ---------- review ----------
async function loadReview() {
  const slug = $("#review").dataset.project;
  const d = await api(`/api/review/${encodeURIComponent(slug)}`);
  $("#review-what").textContent = slug;
  const open = $("#review-open");          // the dev app, to try the points in
  open.hidden = !d.preview;
  if (d.preview) { open.href = d.preview; open.innerHTML = I.open; }
  $("#r-list").innerHTML = d.points.length ? "<div>" + d.points.map((p) => `<div class="point" data-id="${p.id}">
      <div class="line"><div class="text">${esc(p.point)}<div class="sub">${esc(p.title)}</div></div>
        <button class="tick" title="Works">${I.check}</button><button class="no" title="Not right">${I.x}</button></div>
      <form hidden><input type="text" placeholder="What isn't right?"><button class="btn primary">Send</button></form></div>`).join("") + "</div>"
    : `<div class="empty">Nothing to check</div>`;
}

// ---------- report: a chat that didn't go how I wanted, sent to idle-code as a ticket ----------
function closeMenus() { document.querySelectorAll(".menu").forEach((m) => { m.hidden = true; }); }
function openReport() {
  const {slug, sel} = where(), t = findThread(board.projects.find((p) => p.slug === slug), sel);
  if (!t) return;
  const sheet = $("#report");
  sheet.dataset.id = t.id;
  $("#report-what").textContent = `${slug} · ${titleOf(t)}`;
  $("#report-to").textContent = board.reports;
  $("textarea", sheet).value = "";       // a fresh box each time: text I didn't send isn't kept
  sheet.hidden = false;
  $("textarea", sheet).focus();
}
function closeReport() { $("#report").hidden = true; }
async function sendReport() {
  const sheet = $("#report"), ta = $("textarea", sheet), btn = $("button[type=submit]", sheet), id = +sheet.dataset.id;
  const text = ta.value.trim();
  if (!text || btn.disabled) return ta.focus();
  btn.disabled = true;
  try {
    const r = await post(`/api/threads/${id}/report`, {text});
    ta.value = ""; closeReport();
    notices[id] = `${I.check}Reported: <a href="#/${encodeURIComponent(r.project)}/${r.id}">${esc(r.project)} #${r.id}</a>`;
    setTimeout(() => { delete notices[id]; render(); }, 10000);
    await loadBoard();
  } catch (err) { alert("Couldn't report: " + err.message); }
  finally { btn.disabled = false; }
}

// ---------- Renew login: a sign-in for idle-code's own Claude account ----------
// A bar under the tabs when the login was refused (nothing runs until it's renewed) or runs out within two weeks.
// Renew opens a sheet: idle-code starts a sign-in and gives its link; I sign in as idle-code's account, paste the code
// the page shows, and idle-code tries the new login, saves it and carries on with everything that was waiting.
const dayText = (at) => new Date(at * 1000).toLocaleDateString("en-AU", {day: "numeric", month: "short", year: "numeric"});
function renderLoginBar() {
  const l = board.login || {}, bar = $("#login-bar");
  const text = l.needed ? `${I.pause}<span title="${esc(l.needed)}">idle-code's Claude login stopped working, so nothing runs until it's renewed.</span>`
    : l.expiring && l.expires ? `${I.pause}<span>idle-code's Claude login runs out on ${dayText(l.expires)}.</span>` : "";
  bar.hidden = !text;
  const html = text ? `${text}<button class="btn primary" data-login>Renew login</button>` : "";
  if (bar.dataset.html !== html) { bar.innerHTML = html; bar.dataset.html = html; }
}
// ---------- A proposed change to the walls (what containers can do): mine to apply or discard ----------
function renderWallsBar() {
  const bar = $("#walls-bar"), w = board.walls || [];
  bar.hidden = !w.length;
  const html = w.map((p) => `<div class="walls-item">${I.pause}<span>#${p.thread} ${esc(p.title || "")} (${esc(p.project)}) wants to change
    ${esc(p.what)}: ${p.files.map(esc).join(", ")}.</span>
    <details><summary>Change</summary><pre>${esc(p.diff)}</pre></details>
    <button class="btn" data-walls-discard="${p.thread}">Discard</button>
    <button class="btn primary" data-walls-apply="${p.thread}">Apply</button></div>`).join("");
  if (bar.dataset.html !== html) { bar.innerHTML = html; bar.dataset.html = html; }
}
async function wallsDo(id, what) {           // gone from the bar at once; the work goes on in the background
  board.walls = board.walls.filter((p) => String(p.thread) !== String(id));
  staleUpTo = loads;
  renderWallsBar();
  try { await post(`/api/walls/${id}/${what}`); } catch (err) { alert(`Couldn't ${what}: ` + errText(err)); }
  staleUpTo = loads;
  await loadBoard();
}
const L = {state: "idle", url: "", error: ""};
async function openLogin() {
  $("#login").hidden = false;
  const s = board?.login?.renewal;
  if (s && (s.state === "code" || s.state === "done")) { Object.assign(L, s); return renderLogin(); }
  startLogin();
}
async function startLogin() {
  Object.assign(L, {state: "starting", url: "", error: ""});
  renderLogin();
  try { Object.assign(L, await post("/api/login/start")); } catch (err) { Object.assign(L, {state: "failed", error: errText(err)}); }
  renderLogin();
}
async function sendCode() {
  const input = $("#login input[name=code]"), code = input?.value.trim();
  if (!code || L.state !== "code") return input?.focus();
  Object.assign(L, {state: "finishing"});
  renderLogin();
  try { Object.assign(L, await post("/api/login/code", {code})); } catch (err) { Object.assign(L, {state: "failed", error: errText(err)}); }
  renderLogin();
  if (L.state === "done") loadBoard();
}
function closeLogin() {
  if (L.state === "finishing") return;               // it's saving the new login: wait for it
  $("#login").hidden = true;
  if (L.state === "code" || L.state === "starting") post("/api/login/cancel").catch(() => {});
  L.state = "idle";
}
function renderLogin() {
  const f = $("#login form"), wait = (text) => `<div class="add-status">${GLASS}${text}</div>`;
  f.innerHTML = L.state === "starting" ? wait("Starting a sign-in…")
    : L.state === "code" ? `<ol class="login-steps">
        <li>Open the sign-in page, signed in to Claude as <b>idle-code's account</b> (a private window if this browser has yours), and press Authorize.
          <div><a class="btn ghost" href="${esc(L.url)}" target="_blank" rel="noopener">${I.open}Open sign-in page</a></div></li>
        <li>Paste the code it shows you.
          <div class="login-code"><input type="text" name="code" placeholder="Code" spellcheck="false" autocapitalize="off" autocomplete="off">
            <button type="submit" class="btn primary">Finish</button></div></li></ol>`
    : L.state === "finishing" ? wait("Signing in and trying the new login…")
    : L.state === "done" ? `<div class="add-status">${I.check}Renewed. Everything that was waiting carries on now.</div>
        <div class="report-bar"><span class="meta"></span><button type="button" class="btn primary" data-login-close>Close</button></div>`
    : `<div class="add-status bad">${esc(L.error || "The sign-in failed.")}</div>
        <div class="report-bar"><span class="meta"></span><button type="button" class="btn primary" data-login-start>Try again</button></div>`;
  if (L.state === "code" && !touch()) $("input", f).focus();
}

// ---------- −: remove a project from the page (nothing is deleted; ＋ adds it back) ----------
function openRemove(slug) {
  const s = $("#remove");
  s.dataset.slug = slug;
  $("#remove-what").textContent = slug;
  $(".add-error", s).textContent = "";
  $("[data-remove-go]", s).disabled = false;
  s.hidden = false;
}
function closeRemove() { $("#remove").hidden = true; }
async function removeProject() {
  const s = $("#remove"), b = $("[data-remove-go]", s), slug = s.dataset.slug;
  b.disabled = true;
  try {
    await post(`/api/projects/${encodeURIComponent(slug)}/remove`);
    closeRemove();
    localStorage.removeItem("tab");
    history.replaceState(null, "", "#/");
    await loadBoard();
  } catch (e) { $(".add-error", s).textContent = errText(e); b.disabled = false; }
}

// ---------- a project's settings: its phone app ----------
// Make phone app: one click, a standalone Android app onto https://<slug>.lachlanrush.com/, made and signed on the PC
// (scripts/phone-app.sh) and committed as android/. Edit changes the name or address before it's made. Once made: the
// newest APK as a download, and "How to put it online" (folded): the Cloudflare steps for its address. No Rebuild here:
// the site updates on its own, and the wrapper only changes when the template does (POST .../phone-app rebuilds).
const S = {slug: null, d: null, edit: false, busy: false, timer: null, error: ""};
async function openSettings(slug) {
  Object.assign(S, {slug, d: null, edit: false, busy: false, error: ""});
  $("#settings-what").textContent = slug;
  $("#settings").hidden = false;
  $("#phone-app").innerHTML = `<div class="thinking">${GLASS}Loading…</div>`;
  await loadPhone();
}
function closeSettings() { $("#settings").hidden = true; clearTimeout(S.timer); S.slug = null; }
async function loadPhone() {
  clearTimeout(S.timer);
  const slug = S.slug;
  if (!slug) return;
  try { S.d = await api(`/api/projects/${encodeURIComponent(slug)}/phone-app`); }
  catch (e) { S.error = errText(e); }
  if (S.slug !== slug) return;
  renderPhone();
  if (S.d?.job) S.timer = setTimeout(loadPhone, 2000);   // being built: watch it
}
function renderPhone() {
  const d = S.d, box = $("#phone-app");
  if (!d) { box.innerHTML = `<div class="add-status bad">${esc(S.error)}</div>`; return; }
  const made = d.state === "made", word = "Make phone app";
  const at = (t) => new Date(t * 1000).toLocaleString("en-AU", {day: "numeric", month: "short", hour: "numeric", minute: "2-digit"});
  let html = "";
  if (d.state === "other") {
    box.innerHTML = `<div class="add-status">This project's <code>android/</code> is an Android app of its own, so there's no phone app to make here.</div>`;
    return;
  }
  if (made) {
    html += `<div class="phone-what"><b>${esc(d.name)}</b>${d.version_name ? ` · version ${esc(d.version_name)} (${esc(d.version_code)})` : ""}
      <div class="meta">${esc(d.url)}${d.package ? ` · ${esc(d.package)}` : ""}</div></div>`;
  } else if (S.edit) {
    html += `<form class="add-form phone-edit" autocomplete="off">
      <div class="field"><label>Name</label><input type="text" name="name" value="${esc(S.name ?? d.name)}" spellcheck="false"></div>
      <div class="field"><label>Address</label><input type="text" name="url" value="${esc(S.url ?? d.url)}" spellcheck="false" autocapitalize="off" inputmode="url"></div></form>`;
  } else {
    html += `<div class="phone-what"><b>${esc(S.name ?? d.name)}</b> <button class="link" data-phone-edit>Edit</button>
      <div class="meta">${esc(S.url ?? d.url)} · icon: ${d.icon ? esc(d.icon) : "the name's first letter"}</div></div>`;
  }
  if (!d.ready) html += `<div class="add-status">Waiting for its commands (<code>scripts/phone-app.sh</code>) to be applied in the bar at the top of the page.</div>`;
  if (d.job) html += `<div class="add-status"><span class="thinking">${GLASS}${esc(d.job.step)}…</span></div>`;
  else if (d.last && !d.last.ok && (d.last.error || d.last.output)) {
    html += `<div class="phone-error"><b>${d.last.action === "rebuild" ? "Rebuild" : "Making it"} failed</b> (${at(d.last.at)})${d.last.error ? ": " + esc(d.last.error) : ""}
      ${d.last.output ? `<pre>${esc(d.last.output)}</pre>` : ""}</div>`;
  }
  if (!made || d.job || S.error) html += `<div class="add-bar"><span class="add-error">${esc(S.error)}</span>
    ${made ? "" : `<button type="button" class="btn primary" data-phone-go ${!d.ready || d.job || S.busy ? "disabled" : ""}>${word}</button>`}</div>`;
  if (d.apk) {
    html += `<a class="btn ghost phone-apk" href="/phone-app/${encodeURIComponent(S.slug)}/${encodeURIComponent(d.apk)}" download>${I.file}Download ${esc(d.apk)}</a>
      ${d.last?.ok && d.last.apk === d.apk ? `<div class="meta">Built ${at(d.last.at)}</div>` : ""}`;
  }
  if (made || d.apk) {
    html += `<div class="add-status phone-key">Its signing key is in <code>${esc(d.keys)}</code> on the PC. Back it up: without it, no update can be installed over this app.</div>`;
  }
  if (made) html += phoneHowTo(d);
  box.innerHTML = html;
}
// The Cloudflare steps for a made app's address, folded away: publish it, then make it certificate-only.
function phoneHowTo(d) {
  let host = "";
  try { host = new URL(d.url).host; } catch { host = d.url; }
  const sub = host.split(".")[0];
  const service = d.service_url || "http://100.68.159.86:<the app's port>";
  return `<details class="phone-howto"><summary>How to put it online</summary><ol>
    <li><b>Publish it:</b> go to one.dash.cloudflare.com → Networks → Tunnels → home → Routes → Add route → Published application.
      <ul><li>Subdomain: <code>${esc(sub)}</code></li><li>Domain: <code>lachlanrush.com</code></li><li>Path: leave empty</li>
      <li>Service URL: <code>${esc(service)}</code></li><li>Check that the full hostname reads <code>${esc(host)}</code>, then save.</li></ul></li>
    <li><b>Make it certificate-only:</b> in dash.cloudflare.com → lachlanrush.com, make all three changes. With only some of them made, the site is locked rather than exposed.
      <ul><li>Workers Routes → Add route: <code>${esc(host)}/*</code>, Worker None.</li>
      <li>SSL/TLS → Client Certificates → Hosts → Edit: add <code>${esc(host)}</code>.</li>
      <li>Security → WAF → Custom rules → "Require phone certificate (cert-only apps + auth)" → Edit expression: add <code>"${esc(host)}"</code> inside the <code>{ … }</code> list, then save.</li></ul></li>
  </ol></details>`;
}
async function phoneGo() {
  const body = {};
  if (S.edit) {
    const f = $(".phone-edit");
    S.name = $("[name=name]", f).value.trim(); S.url = $("[name=url]", f).value.trim();
  }
  if (S.name != null && S.name !== S.d.name) body.name = S.name;
  if (S.url != null && S.url !== S.d.url) body.url = S.url;
  S.busy = true; S.error = ""; renderPhone();
  try { S.d = await post(`/api/projects/${encodeURIComponent(S.slug)}/phone-app`, body); S.edit = false; }
  catch (e) { S.error = errText(e); }
  S.busy = false;
  renderPhone();
  if (S.d?.job) S.timer = setTimeout(loadPhone, 2000);
}

// ---------- ＋: add a project ----------
// One box: a name means a new project, a GitHub link an existing repo (found on this PC, or downloaded). The form
// grows to fit. Where and Work on are type-ahead boxes like a terminal (grey = the only match, Tab takes it; Tab with
// several lists them; the phone, with no Tab, lists them as you type), each confirmed with its button. Where is a path
// from one of the folders (Projects/…); Work on, left empty, means dev. A new project's branch needs no confirming: the
// repo is new. Create / Add first shows what will change in git or on GitHub, then does it.
const DEV = "dev";
const A = {info: null, seq: 0, wseq: 0, timer: null, where: null, ok: {where: false, branch: false}, warned: false, busy: false};
const addForm = () => $("#add form");
const touch = () => matchMedia("(hover: none), (max-width: 760px)").matches;
const errText = (e) => { try { return JSON.parse(e.message).detail || e.message; } catch { return e.message; } };

async function openAdd() {
  const f = addForm();
  f.reset(); f.dataset.kind = "";
  Object.assign(A, {info: null, where: null, ok: {where: false, branch: false}, warned: false, busy: false});
  $("#add").hidden = false;
  $(".add-text", f).focus();
  renderAdd();
  branchChanged(false);
  whereChanged();
  loadRemoved();
}
function closeAdd() { if (!A.busy) $("#add").hidden = true; }

// Projects removed earlier (− next to ＋): listed under the empty box, a tap puts it in the box to add back.
async function loadRemoved() {
  const seq = A.seq, box = $(".add-removed", addForm());
  let list = [];
  try { list = (await api("/api/projects/lookup?q=")).removed || []; } catch {}
  if (seq !== A.seq || $(".add-text", addForm()).value.trim()) return;
  box.innerHTML = list.length ? `<div class="meta">Removed earlier</div>` + list.map((r) =>
    `<button type="button" class="opt" data-again="${esc(r.slug)}" title="${esc(r.path)}">${esc(r.slug)}</button>`).join("") : "";
}

function lookupSoon() {
  clearTimeout(A.timer);
  const text = $(".add-text", addForm()).value.trim(), seq = ++A.seq;
  unwarn();
  if (!text) { A.info = null; renderAdd(); return loadRemoved(); }
  const link = /^(https?:\/\/|ssh:\/\/|git@|(www\.)?github\.com\/)/i.test(text);
  if (link) { A.info = {kind: "existing", looking: true}; renderAdd(); }
  A.timer = setTimeout(async () => {
    let info;
    try { info = await api(`/api/projects/lookup?q=${encodeURIComponent(text)}`); } catch (e) { info = {error: errText(e)}; }
    if (seq !== A.seq) return;           // something newer was typed meanwhile
    A.info = info;
    if (info.branches) { A.ok.branch = false; branchChanged(); }
    renderAdd();
  }, link ? 450 : 150);
}

function renderAdd() {
  const f = addForm(), i = A.info, st = $(".add-status", f);
  const kind = i && !i.looking && !i.error ? i.kind : "";
  f.dataset.kind = kind || "";
  if (i) $(".add-removed", f).innerHTML = "";
  st.className = "add-status" + (i?.error ? " bad" : "");
  st.innerHTML = !i ? "" : i.looking ? `${GLASS}Looking for it on this PC…`
    : i.error ? esc(i.error)
    : i.kind === "removed" ? `${I.check}<b>${esc(i.name)}</b>, removed earlier, at <b>${esc(i.found)}</b>. It comes back as it was: its settings and chats`
    : i.kind === "new" ? `New project <b>${esc(i.name)}</b>`
    : i.found ? `${I.check}Found on this PC at <b>${esc(i.found)}</b>, so it's worked on there`
    : `Not on this PC yet: <b>${esc(i.name)}</b> is downloaded into the folder you pick`;
  $(".add-more", f).hidden = !kind;
  $(".field.where", f).hidden = !!(kind === "existing" && i.found);
  if (kind === "existing") {
    const main = $("[name=main]", f), keep = main.value;
    main.innerHTML = (i.branches || []).map((b) => `<option ${b === (keep && i.branches.includes(keep) ? keep : i.main) ? "selected" : ""}>${esc(b)}</option>`).join("");
  }
  $(".add-go", f).textContent = A.warned ? "Go ahead" : goWord();
  syncAdd();
}

// The buttons' words and the Create / Add button follow what's confirmed.
const branchOf = () => $("[name=branch]", addForm()).value.trim() || DEV;
function syncAdd() {
  const f = addForm(), i = A.info, w = A.where, branch = branchOf();
  const needWhere = !(i?.kind === "existing" && i.found), isNew = i?.kind === "new";
  const pw = $("[data-pick=where]", f), pb = $("[data-pick=branch]", f);
  pw.innerHTML = (A.ok.where ? I.check : "") + (w?.root && !w.exists ? "Create path" : "Select path");
  pw.classList.toggle("on", A.ok.where);
  pw.disabled = !w?.root || !!w.in_repo || !!w.error;
  const known = (i?.branches || []).includes(branch);
  const branchBad = /[\s~^:?*\[\\]|\.\.|^[-/]|\/$|\.lock$/.test(branch);
  pb.hidden = isNew;                     // a brand-new repo: its branch is made with it, nothing to confirm
  pb.innerHTML = (A.ok.branch ? I.check : "") + (known ? "Select branch" : "Create branch");
  pb.classList.toggle("on", A.ok.branch);
  pb.disabled = branchBad;
  $(".add-go", f).disabled = A.busy || !i?.kind || !!i.error || i.looking
    || (i.kind !== "removed" && ((needWhere && !A.ok.where) || (isNew ? branchBad : !A.ok.branch)));
}

// --- the type-ahead boxes ---
// options: names, or for Where {name, repo} (folders shown name/, like zsh; repos faded: a project can't go in one)
function taShow(field, typed, rest, options, base, list) {
  const f = addForm(), box = $(`.field.${field}`, f);
  $(".ghost", box).innerHTML = rest ? `<span class="typed">${esc(typed)}</span>${esc(rest)}` : "";
  const opts = $(".opts", box);
  opts.hidden = !list || !options.length;
  opts.innerHTML = options.map((o) => {
    const name = o.name ?? o, slash = field === "where" ? "/" : "";
    return `<button type="button" class="opt${o.repo ? " repo" : ""}" data-take="${esc(base + name + slash)}" data-field="${field}"`
      + `${o.repo ? ' title="A repo: a project can\'t go inside it"' : ""}>${esc(name + slash)}</button>`;
  }).join("");
}
const commonStart = (xs) => xs.reduce((a, b) => { let n = 0; while (n < a.length && n < b.length && a[n].toLowerCase() === b[n].toLowerCase()) n++; return a.slice(0, n); });

async function whereChanged(list = touch()) {
  const f = addForm(), path = $("[name=path]", f).value, seq = ++A.wseq;
  A.ok.where = false; unwarn();
  let w;
  try { w = await api(`/api/projects/complete?path=${encodeURIComponent(path)}`); }
  catch (e) { w = {error: errText(e), options: [], base: ""}; }
  if (seq !== A.wseq) return;          // typed on since
  A.where = w;
  const prefix = path.trimStart().replace(/^~?\/+/, "").slice(w.base.length);
  const one = w.options.length === 1 ? w.options[0].name : "";
  const rest = one && one.toLowerCase().startsWith(prefix.toLowerCase()) ? one.slice(prefix.length) + "/" : "";
  taShow("where", path, rest, w.options, w.base, list && w.options.length > 0);
  const note = w.error || (w.in_repo ? `That's inside the repo ${w.in_repo}` : "");
  const box = $(".field.where .opts", f);
  if (note) { box.hidden = false; box.innerHTML = `<span class="note">${esc(note)}</span>`; }
  syncAdd();
}

function branchChanged(list = touch()) {
  const f = addForm(), typed = $("[name=branch]", f).value.trim(), all = A.info?.branches || [];
  A.ok.branch = false; unwarn();
  const options = all.filter((b) => b.toLowerCase().startsWith(typed.toLowerCase()) && b !== typed);
  const one = options.length === 1 ? options[0] : "";
  // Empty: grey dev, which is what it means (Tab takes it).
  taShow("branch", typed, !typed ? DEV : one ? one.slice(typed.length) : "", options, "", list && options.length > 0);
  syncAdd();
}

// Tab (or → at the end): take the grey part; with several matches, go as far as they agree and list them.
function taComplete(input) {
  const field = input.name === "path" ? "where" : "branch", f = addForm();
  if (field === "where") {
    const w = A.where, path = input.value;
    if (!w || !w.options.length) return false;
    const prefix = path.trimStart().replace(/^~?\/+/, "").slice(w.base.length);
    if (w.options.length === 1) input.value = w.base + w.options[0].name + "/";
    else {
      const common = commonStart(w.options.map((o) => o.name));
      if (common.length > prefix.length) input.value = w.base + common;
      else { taShow("where", path, "", w.options, w.base, true); return true; }
    }
    whereChanged(false);
    return true;
  }
  const typed = input.value.trim(), options = (A.info?.branches || []).filter((b) => b.toLowerCase().startsWith(typed.toLowerCase()) && b !== typed);
  if (!typed) { input.value = DEV; branchChanged(false); return true; }
  if (!options.length) return false;
  if (options.length === 1) input.value = options[0];
  else {
    const common = commonStart(options);
    if (common.length > typed.length) input.value = common;
    else { taShow("branch", typed, "", options, "", true); return true; }
  }
  branchChanged(false);
  $(".field.branch .opts", f).hidden = options.length === 1;
  return true;
}

function unwarn() {
  if (!A.warned) return;
  A.warned = false;
  const f = addForm();
  $(".warn", f).hidden = true; $("[data-add-back]", f).hidden = true;
  $(".add-go", f).textContent = goWord();
}
const goWord = () => ({existing: "Add", removed: "Add back"})[A.info?.kind] ?? "Create";

function addBody(confirm) {
  const f = addForm(), v = (n) => $(`[name=${n}]`, f);
  return {text: v("text").value.trim(), where: v("path").value.trim(), branch: branchOf(),
    main: v("main").value, private: !$("[data-vis=public]", f).classList.contains("on"), push: v("push").checked,
    hide_secrets: v("hide_secrets").checked, look_over: v("look_over").checked, confirm};
}

// Create / Add: first what it will change (if anything), then, on Go ahead, do it.
async function submitAdd() {
  const f = addForm(), go_ = $(".add-go", f), err = $(".add-error", f);
  if (go_.disabled) return;
  err.textContent = "";
  A.busy = true; syncAdd();
  try {
    if (A.info.kind === "removed") {
      go_.textContent = "Adding back…";
      const r = await post(`/api/projects/${encodeURIComponent(A.info.name)}/add-back`);
      A.busy = false; closeAdd();
      await loadBoard();
      return go(r.slug);
    }
    if (!A.warned) {
      const {warnings} = await post("/api/projects", addBody(false));
      if (warnings.length) {
        A.warned = true;
        $(".warn ul", f).innerHTML = warnings.map((w) => `<li>${esc(w)}</li>`).join("");
        $(".warn", f).hidden = false; $("[data-add-back]", f).hidden = false;
        go_.textContent = "Go ahead";
        return;
      }
    }
    go_.textContent = A.info.kind === "existing" ? "Adding…" : "Creating…";
    const r = await post("/api/projects", addBody(true));
    A.busy = false; closeAdd();
    await loadBoard();
    go(r.slug, r.thread ?? undefined);
  } catch (e) {
    err.textContent = errText(e);
    if (A.warned) unwarn();
    else go_.textContent = goWord();
  } finally { A.busy = false; syncAdd(); }
}

document.addEventListener("input", (e) => {
  if (!e.target.closest?.("#add")) return;
  const n = e.target.name;
  if (n === "text") return lookupSoon();
  if (n === "path") return whereChanged();
  if (n === "branch") return branchChanged();
  unwarn();
});
document.addEventListener("change", (e) => {
  if (!e.target.closest?.("#add")) return;
  unwarn();
});
document.addEventListener("keydown", (e) => {
  const input = e.target;
  if (!input.closest?.("#add .ta")) return;
  const atEnd = input.selectionStart === input.value.length;
  if ((e.key === "Tab" && !e.shiftKey) || (e.key === "ArrowRight" && atEnd)) {
    if (taComplete(input)) e.preventDefault();
  } else if (e.key === "Enter") {        // Enter in a box presses its button
    e.preventDefault();
    const pick = $(".pick", input.closest(".field"));
    if (!pick.disabled) pick.click();
  }
});

// ---------- events ----------
document.addEventListener("keydown", (e) => {
  const ta = e.target;
  if (ta.tagName !== "TEXTAREA" || !ta.closest("#dock") || e.isComposing) return;
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) return e.preventDefault();      // Ctrl+Enter: nothing
  // Tab: the Plan/Build switch, where there is one (focus stays in the box), if the other side can be picked.
  const seg = $(".seg", ta.closest("form"));
  if (e.key === "Tab" && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && seg && !seg.hidden) {
    e.preventDefault();
    const other = $("[data-mode]:not(.on)", seg);
    if (other && !other.disabled) { other.click(); ta.focus(); }
    return;
  }
  if (!enterSends(e)) return;
  e.preventDefault();
  send(false);
});
document.addEventListener("input", (e) => {
  const ta = e.target;
  if (ta.tagName !== "TEXTAREA" || !ta.closest("#dock")) return;
  typedAt = Date.now();
  drafts[ta.closest("form").dataset.draft] = ta.value;
  grow(ta);
  const {sel} = where(), p = board?.projects.find((q) => q.slug === where().slug);
  syncDock(findThread(p, sel));
});

document.addEventListener("input", (e) => {
  if (!e.target.closest?.(".edit-box") || !editing) return;
  editing.text = e.target.value;
  grow(e.target);
});

// Middle-click (or Ctrl/⌘-click) on a tab, the brand or a chat opens it in a new browser tab, like a link would.
function newTabHref(e) {
  if (e.target.closest(".act, .move")) return null;
  const tab = e.target.closest("[data-tab]"), item = e.target.closest("[data-open]"), brand = e.target.closest("#brand");
  if (tab) return `#/${encodeURIComponent(tab.dataset.tab)}`;
  if (brand) return board?.reports ? `#/${encodeURIComponent(board.reports)}` : null;
  if (item) return `#/${encodeURIComponent(where().slug)}/${item.dataset.open}`;
  return null;
}
// No autoscroll cursor from a middle press on one of them.
document.addEventListener("mousedown", (e) => { if (e.button === 1 && newTabHref(e)) e.preventDefault(); });
document.addEventListener("auxclick", (e) => {
  const href = e.button === 1 && newTabHref(e);
  if (href) { e.preventDefault(); window.open(href, "_blank"); }
});

document.addEventListener("click", async (e) => {
  const el = (s) => e.target.closest(s);
  const {slug} = where();
  if ((e.ctrlKey || e.metaKey) && newTabHref(e)) { e.preventDefault(); return void window.open(newTabHref(e), "_blank"); }
  // The + menu: Add files, Report this chat. Any other click closes it.
  if (el(".plus")) { const m = $(".menu", el(".plus-wrap")), was = m.hidden; closeMenus(); m.hidden = !was; return; }
  closeMenus();
  if (el("[data-pick-files]")) return $("input[type=file]", el(".plus-wrap")).click();
  if (el("[data-report]")) return openReport();
  if (el("[data-tool-pick]")) {
    const dk = el("form").dataset.draft;
    toolPick[dk] = el("[data-tool-pick]").dataset.toolPick;
    syncToolPick(dk);
    return $("#dock textarea")?.focus();
  }
  if (el("[data-tool-unpick]")) { const dk = el("form").dataset.draft; delete toolPick[dk]; syncToolPick(dk); return $("#dock textarea")?.focus(); }
  if (el("[data-next]")) {
    const b = el("[data-next]");
    b.disabled = true;
    try { await post(`/api/threads/${b.dataset.next}/next`); } catch (err) { alert("Couldn't go on: " + errText(err)); }
    toBottom = true;
    await loadBoard();
    toBottom = false;
    return;
  }
  if (el("[data-doc]")) return openDoc(el("[data-doc]").dataset.doc);
  if (el("[data-doc-close]") || e.target.id === "doc") return closeDoc();
  if (el("[data-quote]")) return quoteDoc();
  if (el("[data-report-cancel]") || e.target.id === "report") return closeReport();
  if (el("[data-walls-apply]")) return wallsDo(el("[data-walls-apply]").dataset.wallsApply, "apply");
  if (el("[data-walls-discard]")) return wallsDo(el("[data-walls-discard]").dataset.wallsDiscard, "discard");
  if (el("[data-login]")) return openLogin();
  if (el("[data-login-close]") || e.target.id === "login") return closeLogin();
  if (el("[data-login-start]")) return startLogin();
  if (el("[data-settings]")) return openSettings(slug);
  if (el("[data-settings-close]") || e.target.id === "settings") return closeSettings();
  if (el("[data-phone-edit]")) { S.edit = true; renderPhone(); return $(".phone-edit input")?.focus(); }
  if (el("[data-phone-go]")) return phoneGo();
  if (el("[data-add]")) return openAdd();
  if (el("[data-remove]")) return openRemove(slug);
  if (el("[data-remove-cancel]") || e.target.id === "remove") return closeRemove();
  if (el("[data-remove-go]")) return removeProject();
  if (el("[data-again]")) { const t = $(".add-text", addForm()); t.value = el("[data-again]").dataset.again; t.focus(); return lookupSoon(); }
  if (el("[data-add-cancel]") || e.target.id === "add") return closeAdd();
  if (el("[data-add-back]")) { unwarn(); return; }
  if (el("[data-pick]")) {
    const which = el("[data-pick]").dataset.pick;
    A.ok[which] = true; unwarn();
    $(`.field.${which} .opts`, addForm()).hidden = true;
    return syncAdd();
  }
  if (el("[data-take]")) {
    const b = el("[data-take]"), input = $(b.dataset.field === "where" ? "[name=path]" : "[name=branch]", addForm());
    input.value = b.dataset.take;
    input.focus();
    return b.dataset.field === "where" ? whereChanged() : branchChanged(false);
  }
  if (el("[data-vis]")) {
    const seg = el(".vis");
    seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === el("[data-vis]")));
    seg.classList.toggle("build", el("[data-vis]").dataset.vis === "public");
    return unwarn();
  }
  if (el("[data-tab]")) return go(el("[data-tab]").dataset.tab);
  if (el("#brand")) return board?.reports && go(board.reports);
  if (el(".move")) {
    const slugs = board.projects.map((p) => p.slug).filter((s) => s !== board.reports), i = slugs.indexOf(slug), j = i + +el(".move").dataset.dir;
    [slugs[i], slugs[j]] = [slugs[j], slugs[i]];
    await post("/api/projects/order", {slugs});
    return loadBoard();
  }
  if (el("[data-now]")) { await post(`/api/threads/${el("[data-now]").dataset.now}/now`); return loadBoard(); }
  if (el("[data-close]")) {
    const id = +el("[data-close]").dataset.close;
    await post(`/api/threads/${id}/close`);
    if (where().sel === id) go(slug);
    return loadBoard();
  }
  if (el("[data-open]")) return go(slug, el("[data-open]").dataset.open);
  if (el("#done-head")) { completeOpen = !completeOpen; return render(); }
  if (el("#new-btn")) return go(slug, "new");
  if (el("[data-back]")) return go(slug);
  if (el(".seg [data-mode]")) {
    const id = where().sel, mode = el("[data-mode]").dataset.mode;
    const t = findThread(board.projects.find((p) => p.slug === slug), id);
    if (!t) return;
    if (!isOpen(t)) { mode === "ask" ? planPick.add(id) : planPick.delete(id); syncDock(t); return $("#dock textarea")?.focus(); }
    if (t.mode === mode) return;
    t.mode = mode;
    syncDock(t);
    $("#dock textarea")?.focus();
    return post(`/api/threads/${id}/mode`, {mode});
  }
  if (el(".send")) {
    e.preventDefault();
    return el("form")?.dataset.stop ? stopRun(where().sel) : send(false);
  }
  if (el("[data-edit]")) return startEdit(+el("[data-edit]").dataset.edit);
  if (el("[data-edit-cancel]")) return cancelEdit();
  // A phone has no hover: a tap on my message shows its Edit button.
  if (el(".me-wrap") && touch() && !el("a")) {
    const w = el(".me-wrap"), was = w.classList.contains("show");
    document.querySelectorAll(".me-wrap.show").forEach((x) => x.classList.remove("show"));
    return w.classList.toggle("show", !was);
  }
  if (el("#review-btn")) { const r = $("#review"); r.dataset.project = where().slug; r.hidden = false; return loadReview(); }
  // Done: close the list; ticked and backend work moves to main and is released in the background.
  if (el("#review-done") || e.target.id === "review") { $("#review").hidden = true; post(`/api/review/done/${encodeURIComponent($("#review").dataset.project)}`).catch(() => {}); return loadBoard(); }
  const pt = el(".point");
  if (pt && el(".tick")) { await post(`/api/review/${pt.dataset.id}/tick`); return loadReview(); }
  if (pt && el(".no")) { const f = $("form", pt); f.hidden = false; $("input", f).focus(); return; }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { closeMenus(); closeReport(); closeDoc(); closeAdd(); closeRemove(); closeSettings(); if (!$("#login").hidden) closeLogin(); if (editing) cancelEdit(); }
  // The edit box: Enter saves, Shift+Enter is a new line (on a phone Enter is too).
  if (enterSends(e) && e.target.closest?.(".edit-box")) { e.preventDefault(); saveEdit(); }
  // The report box too: Enter sends, Shift+Enter is a new line.
  if (enterSends(e) && e.target.closest?.("#report textarea")) { e.preventDefault(); sendReport(); }
  if ((e.key === "Enter" || e.key === " ") && e.target.matches?.("[data-open]")) { e.preventDefault(); e.target.click(); }
  if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown") && e.target.matches?.(".list > .item")) {
    e.preventDefault();
    nudge(e.target, e.key === "ArrowUp" ? -1 : 1);
  }
});

document.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (e.target.closest("#dock")) return send(false);
  if (e.target.closest(".edit-box")) return saveEdit();
  if (e.target.closest("#report")) return sendReport();
  if (e.target.closest("#add")) return submitAdd();
  if (e.target.closest("#login")) return sendCode();
  if (e.target.closest("#settings")) return phoneGo();
  const pt = e.target.closest(".point");
  if (!pt) return;
  const text = $("input", e.target).value.trim();
  if (!text) return;
  await post(`/api/review/${pt.dataset.id}/comment`, {text});
  loadReview();
});

document.addEventListener("change", (e) => {
  if (e.target.type === "file") showPicked(e.target);
});
function showPicked(input) {
  const picked = $(".picked", input.closest("form"));
  if (picked) picked.innerHTML = [...input.files].map((f) => `<span class="file-chip">${I.file}${esc(f.name)}</span>`).join("");
}

// A font that didn't arrive (a dropped connection) leaves the text in the device's own font until the page is next
// loaded: the browser never asks for it again. So ask again, until it's here (#187).
const fontKey = (f) => [f.family, f.style].join().replace(/["']/g, "");
const fontTries = {};       // by font: how often it's been asked for again; "done" once it's here
function retryFonts() {
  const rules = [...document.styleSheets].flatMap((s) => [...s.cssRules]).filter((r) => r instanceof CSSFontFaceRule);
  for (const face of [...document.fonts].filter((f) => f.status === "error")) {
    const key = fontKey(face), rule = rules.find((r) => fontKey({family: r.style.fontFamily, style: r.style.fontStyle}) === key);
    if (!rule || key in fontTries) continue;
    fontTries[key] = 0;
    const again = () => setTimeout(async () => {
      const {style, weight, display} = face;
      try {
        document.fonts.add(await new FontFace(face.family.replace(/["']/g, ""), rule.style.src, {style, weight, display}).load());
        fontTries[key] = "done";
      } catch { fontTries[key]++; again(); }
    }, Math.min(60, 2 ** fontTries[key]) * 1000);      // after 1 s, 2, 4 … then every minute
    again();
  }
}
document.fonts.addEventListener("loadingerror", retryFonts);
retryFonts();               // one that failed before this ran

addEventListener("hashchange", render);
document.addEventListener("visibilitychange", render);   // a reply that came while the page was hidden is read on return
addEventListener("pagehide", keepUnsent);
document.addEventListener("visibilitychange", () => { if (document.hidden) keepUnsent(); });
loadBoard();
// Every 10 s; every 2 s while something is being answered or sorted, so Plan mode feels like a chat, or while I'm
// looking at a ticket that's being built.
let lastPoll = 0;
setInterval(() => {
  const busy = board?.projects.some((p) => [...p.answered, ...p.pending].some((t) => t.state === "discussing" || t.state === "triage"
    || (t.state === "building" && t.id === where().sel)));
  if (document.hidden || Date.now() - lastPoll < (busy ? 2000 : 10000)) return;
  lastPoll = Date.now();
  loadBoard();
}, 1000);
