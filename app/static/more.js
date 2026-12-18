// TruNego extras on the live page, after app.js (they share its helpers: $, api, me, view, ask, flash...).
// Accounts (required for rooms) and the dashboard, the signed agreement, documents for your agent,
// the document assistant and voice commands.

let USER = null;  // the signed-in account, or null

function needSignIn() {  // rooms need an account: sign in, then come back to this page
  if (location.pathname !== "/account") sessionStorage.setItem("trunego.after", location.href);
  location.assign("/account");
}

async function jx(path, body) {  // JSON call for account and assistant endpoints (no room token needed)
  const res = await fetch(path, { method: body === undefined ? "GET" : "POST", cache: "no-store",
    headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(60000) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    throw Object.assign(new Error(Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || `Error ${res.status}`), { status: res.status });
  }
  return data;
}

async function download(path, headers, name) {
  const res = await fetch(path, { headers, cache: "no-store" });
  if (!res.ok) throw new Error("Couldn't make the PDF. Please try again.");
  const url = URL.createObjectURL(await res.blob());
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function readFile(input) {  // -> {name, data(base64)} for a file input, max 2 MB
  const f = input.files[0];
  if (!f) throw new Error("Choose a file first.");
  if (f.size > 2 * 1024 * 1024) throw new Error("That file is larger than 2 MB.");
  return new Promise((done, fail) => {
    const r = new FileReader();
    r.onload = () => done({ name: f.name, data: String(r.result).split(",")[1] || "" });
    r.onerror = () => fail(new Error("The file could not be read."));
    r.readAsDataURL(f);
  });
}

const dateText = (t) => new Date(t * 1000).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

// ------------------------------------------------------------ accounts
async function refreshUser() {
  try { USER = (await jx("/api/auth/me")).user; } catch { USER = null; }
  $("acctLink").textContent = USER ? "Dashboard" : "Sign in";
}

let signingUp = false;
function authMode(up) {
  signingUp = up;
  $("authTitle").textContent = up ? "Create an account" : "Sign in";
  $("authBtn").textContent = up ? "Create account" : "Sign in";
  $("authSwitch").textContent = up ? "Already have an account? Sign in ↗" : "New here? Create an account ↗";
  $("nameField").hidden = $("passHint").hidden = !up;
  $("authPass").autocomplete = up ? "new-password" : "current-password";
  $("authErr").textContent = "";
}

function openAccount() {
  if (USER) return openDash();
  authMode(false);
  show("sAuth");
  $("authEmail").focus({ preventScroll: true });
}

$("acctLink").addEventListener("click", (e) => {
  if (location.pathname !== "/account" && me) sessionStorage.setItem("trunego.after", location.href);  // come back to this room
});
$("authSwitch").onclick = () => authMode(!signingUp);
["authName", "authEmail", "authPass"].forEach((id) => {
  $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("authBtn").click(); } });
});
$("authBtn").onclick = async () => {
  $("authErr").textContent = "";
  const body = { email: $("authEmail").value.trim(), password: $("authPass").value };
  if (signingUp) body.name = $("authName").value.trim();
  if (!body.email || !body.password || (signingUp && !body.name)) { $("authErr").textContent = "Fill in every field."; return; }
  try {
    USER = (await jx(signingUp ? "/api/auth/signup" : "/api/auth/login", body)).user;
    $("authPass").value = "";
    await refreshUser();
    const back = sessionStorage.getItem("trunego.after");
    sessionStorage.removeItem("trunego.after");
    if (back) location.assign(back); else openDash();
  } catch (e) { $("authErr").textContent = e.message; }
};

$("logoutBtn").onclick = async () => {
  await jx("/api/auth/logout", {}).catch(() => {});
  USER = null; await refreshUser(); openAccount();
};
$("logoutAllBtn").onclick = async () => {
  await jx("/api/auth/logout-all", {}).catch(() => {});
  USER = null; await refreshUser(); openAccount();
};
$("pwBtn").onclick = async () => {
  $("dashErr").textContent = $("pwMsg").textContent = "";
  const current_password = $("curPass").value, new_password = $("newPass").value;
  if (!current_password || !new_password) { $("dashErr").textContent = "Enter both current and new password."; return; }
  try {
    await jx("/api/auth/change-password", { current_password, new_password });
    $("curPass").value = $("newPass").value = "";
    $("pwMsg").textContent = "Password updated. Other devices were signed out.";
  } catch (e) { $("dashErr").textContent = e.message; }
};
$("deleteAcct").onclick = async () => {
  if (!await ask("Delete your account?", "This deletes your account, your saved negotiations and their agreements. It can't be undone.", "Delete")) return;
  try { await jx("/api/auth/delete", {}); USER = null; await refreshUser(); openAccount(); }
  catch (e) { $("dashErr").textContent = e.message; }
};

const OUTCOME = { deal: "Deal", walk_away: "No deal: walked away", no_deal: "No deal: out of rounds",
  deadlock: "No deal: deadlock", stopped: "Stopped" };

function recLine(n) {
  const labels = n.labels || {}, side = labels[n.role] || cap(n.role);
  const state = n.outcome === "deal" ? `Deal at ${inr(n.final_price)}` : n.outcome ? OUTCOME[n.outcome] || n.outcome
    : n.status === "running" ? "In progress" : n.status === "lobby" ? "Waiting to start" : n.live ? "Open" : "Ended before a result";
  const tag = n.agreement_status === "signed" ? '<i class="tag ok">Signed</i>' : n.agreement_status ? '<i class="tag wait">Sign pending</i>' : "";
  return `<li><button type="button" data-rec="${n.id}"><b>${esc(n.item || "Negotiation")}${tag}</b>
    <span>You: ${esc(side)} · ${esc(state)} · ${dateText(n.updated)}${n.live ? " · room " + esc(n.code) : ""}</span></button></li>`;
}

let RECS = [];
async function openDash() {
  show("sDash");
  $("dashName").textContent = USER.name.split(" ")[0];
  $("dashEmail").textContent = `Signed in as ${USER.email}`;
  $("dashErr").textContent = "";
  $("dashLive").innerHTML = $("dashPast").innerHTML = '<li class="empty">Loading…</li>';
  try {
    RECS = (await jx("/api/me/negotiations")).negotiations;
  } catch (e) {
    if (e.status === 401) { USER = null; await refreshUser(); return openAccount(); }
    $("dashErr").textContent = e.message; return;
  }
  const ongoing = RECS.filter((n) => n.live && ["lobby", "running"].includes(n.status));
  const past = RECS.filter((n) => !ongoing.includes(n));
  $("dashLive").innerHTML = ongoing.map(recLine).join("") || '<li class="empty">No negotiation in progress.</li>';
  $("dashPast").innerHTML = past.map(recLine).join("") || '<li class="empty">Finished negotiations appear here.</li>';
}

document.querySelectorAll("#dashLive, #dashPast").forEach((list) => list.addEventListener("click", (e) => {
  const b = e.target.closest("[data-rec]");
  if (!b) return;
  const n = RECS.find((x) => String(x.id) === b.dataset.rec);
  if (n?.live && n.token) {  // still open on the server: go back into the room as this side
    sessionStorage.setItem(storeKey(n.code), JSON.stringify({ code: n.code, token: n.token, role: n.role }));
    location.assign(`/?room=${n.code}`);
  } else if (n) openRecord(n.id);
}));

let recId = null;
async function openRecord(id) {
  recId = id;
  $("recErr").textContent = "";
  let n;
  try { n = await jx(`/api/me/negotiations/${id}`); } catch (e) { $("dashErr").textContent = e.message; return; }
  show("sRecord");
  const r = n.report, labels = n.labels || {};
  $("recTitle").textContent = n.item || "Negotiation";
  $("recMeta").textContent = `You were the ${labels[n.role] || n.role} · room ${n.code} · ${dateText(n.updated)}`;
  $("recSummary").textContent = r ? r.summary : "This room closed before the negotiation finished, so there is no report.";
  const stat = (k, v) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div></div>`;
  $("recStats").innerHTML = r ? stat("Outcome", esc(OUTCOME[r.outcome] || r.outcome)) +
    stat(`Final ${esc((r.price_label || "price").toLowerCase())}`, r.outcome === "deal" ? inr(r.final_price) : "–") +
    stat("Fairness", r.fairness_score == null ? "n/a" : `${r.fairness_score} / 100`) +
    stat("Rounds", `${r.rounds_used} / ${r.max_rounds}`) : "";
  $("recAgree").innerHTML = n.agreement ? agreementHTML(n.agreement) : "";
  $("recPdf").hidden = !n.agreement;
}
$("recPdf").onclick = () => download(`/api/me/negotiations/${recId}/agreement.pdf`, {}, `TruNego-agreement.pdf`)
  .catch((e) => { $("recErr").textContent = e.message; });
$("recBack").onclick = $("recClose").onclick = () => openDash();

function renderSaveLine() {
  const line = $("saveLine"), key = `${!!view.you.saved}|${USER?.id || ""}`;
  if (line.dataset.key === key) return;  // the lobby re-renders every poll: keep the links stable
  line.dataset.key = key;
  line.hidden = false;
  if (view.you.saved) line.textContent = "Saved to your dashboard.";
  else if (USER) line.innerHTML = `Signed in as ${esc(USER.name)}. <button class="plain" id="saveRoom" type="button">Save this room to my dashboard</button>`;
  else line.hidden = true;
  $("saveRoom")?.addEventListener("click", async () => {
    try { await api(`/api/rooms/${me.code}/save`, { method: "POST" }); view.you.saved = true; renderSaveLine(); }
    catch (e) { $("lobbyErr").textContent = e.message; }
  });
}

// ------------------------------------------------------------ the agreement
function agreementHTML(a) {
  const P = a.parties || {};
  const sig = (role) => {
    const s = (a.signatures || {})[role];
    return `<div>${s ? `<i>${esc(s.name)}</i>${esc(P[role])}: signed ${new Date(s.at * 1000).toLocaleString("en-IN")}`
      : `<i>&nbsp;</i>${esc(P[role])}: not signed yet`}</div>`;
  };
  return `<div class="doc"><small>Agreement · ${a.status === "signed" ? "signed by both" : "awaiting signatures"}</small>
    <h3>${esc(a.title)}</h3><p class="hint">Room ${esc(a.code)} · ${esc(a.date)}</p>
    <p class="sum">${esc(a.summary)}${a.summary_by_ai ? ' <span class="tag">AI summary</span>' : ""}</p>
    <ol>${a.clauses.map((c) => `<li>${esc(c)}</li>`).join("")}</ol>
    <div class="sigs">${sig("buyer")}${sig("seller")}</div>
    <p class="fp">Document fingerprint (SHA-256): ${esc(a.hash)}</p></div>`;
}

function renderAgreement() {
  const a = view?.agreement;
  if (!a) return;
  const html = agreementHTML(a);
  if ($("agreeDoc").dataset.html !== html) { $("agreeDoc").innerHTML = html; $("agreeDoc").dataset.html = html; }
  $("signRow").hidden = !!(a.signatures || {})[me.role];
  if (!$("signName").value && USER) $("signName").value = USER.name;
}
$("agreeBtn").onclick = () => drawer("agreeCard");
$("signBtn").onclick = async () => {
  $("agreeErr").textContent = "";
  const name = $("signName").value.trim();
  if (name.length < 2) { $("agreeErr").textContent = "Type your full name to sign."; $("signName").focus(); return; }
  if (!$("signOk").checked) { $("agreeErr").textContent = "Tick the box to confirm you agree."; return; }
  try {
    const r = await api(`/api/rooms/${me.code}/sign`, { method: "POST", body: { name, agree: true } });
    view.agreement = r.agreement;
    renderAgreement(); renderStatus(); poll();
  } catch (e) { $("agreeErr").textContent = e.message; }
};
$("agreePdf").onclick = () => download(`/api/rooms/${me.code}/agreement.pdf`, { "X-Player-Token": me.token }, `TruNego-agreement-${me.code}.pdf`)
  .catch((e) => { $("agreeErr").textContent = e.message; });

// ------------------------------------------------------------ documents for your agent
function renderDocs() {
  const docs = view.you.documents || [], key = JSON.stringify(docs);
  $("docCount").textContent = docs.length ? `(${docs.length})` : "";
  $("docMock").hidden = (view.provider || META.provider) !== "mock";
  $("docFile").disabled = docs.length >= 3;
  if ($("docList").dataset.key === key) return;
  $("docList").dataset.key = key;
  $("docList").innerHTML = docs.map((d, i) => `<li><span>${esc(d.name)} <span class="hint">· ${d.chars.toLocaleString("en-IN")} characters read</span></span>
    <button type="button" class="plain" data-doc="${i}">Remove</button></li>`).join("");
}
$("docFile").addEventListener("change", async () => {
  $("docErr").textContent = "";
  try {
    const file = await readFile($("docFile"));
    const r = await api(`/api/rooms/${me.code}/documents`, { method: "POST", body: file });
    view.you.documents = r.documents; renderDocs();
  } catch (e) { $("docErr").textContent = e.message; }
  $("docFile").value = "";
});
$("docList").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-doc]");
  if (!b) return;
  try {
    const r = await api(`/api/rooms/${me.code}/documents/remove`, { method: "POST", body: { index: +b.dataset.doc } });
    view.you.documents = r.documents; renderDocs();
  } catch (err) { $("docErr").textContent = err.message; }
});

// ------------------------------------------------------------ document assistant
document.querySelectorAll("[data-assist]").forEach((b) => { b.onclick = () => { $("assistErr").textContent = ""; $("assistBox").showModal(); }; });
$("assistClose").onclick = () => $("assistBox").close();
$("assistGo").onclick = async () => {
  $("assistErr").textContent = "";
  const out = $("assistOut");
  try {
    const file = await readFile($("assistFile"));
    out.innerHTML = '<p class="hint">Reading the document. This can take up to 20 seconds…</p>';
    $("assistGo").disabled = true;
    const r = await jx("/api/assistant", { ...file, question: $("assistQ").value.trim() || null });
    const list = (title, items) => items?.length ? `<h3>${title}</h3><ul>${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
    out.innerHTML = `<h3>In plain words</h3><p>${esc(r.summary)}</p>`
      + (r.answer ? `<h3>Your question</h3><p>${esc(r.answer)}</p>` : "")
      + list("Key points", r.key_points) + list("Payments", r.payments)
      + list("Who must do what", r.obligations) + list("Worth checking carefully", r.concerns)
      + `<p class="hint">${r.by_ai ? "Written by an AI from your document. Check the original before you rely on it." : "Basic keyword scan, without AI."} Not legal advice.</p>`;
  } catch (e) { out.innerHTML = ""; $("assistErr").textContent = e.message; }
  $("assistGo").disabled = false;
};

// ------------------------------------------------------------ voice commands
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
const VOICE = !!SpeechRec;
let listener = null;

function spokenAmount(t) {
  const m = t.replace(/,/g, "").match(/(\d+(?:\.\d+)?)\s*(k\b|thousand|lakhs?|lacs?)?/i);
  if (!m) return null;
  const unit = (m[2] || "").toLowerCase(), n = parseFloat(m[1]);
  return Math.round(n * (unit.startsWith("la") ? 100000 : unit === "k" || unit === "thousand" ? 1000 : 1));
}

function onVoice(said) {
  const t = said.toLowerCase().trim(), amount = spokenAmount(t);
  const deciding = view.status === "running" && !!view.approval, myMove = view.status === "running" && view.your_turn;
  flash(`Heard: “${said}”`);
  if (deciding) {
    if (/counter/.test(t) && amount) { $("apprOffer").value = amount; return decide("counter"); }
    if (/\b(approve|accept|yes)\b/.test(t)) return decide("approve");
    if (/\b(decline|reject|no|keep negotiating)\b/.test(t)) return decide("decline");
  }
  if (myMove) {
    if (/walk away/.test(t)) return $("moveBar").querySelector('[data-act="walk_away"]').click();
    if (/\baccept\b/.test(t)) return $("acceptBtn").click();
    if (amount) { $("moveOffer").value = amount; return $("moveBar").querySelector('[data-act="offer"]').click(); }
  }
  if (/^(pause|hold on|wait)\b/.test(t)) return view.paused_by || view.pause_requested_by ? null : control("pause");
  if (/\b(resume|continue|carry on)\b/.test(t)) return view.paused_by === me.role || view.pause_requested_by === me.role ? control("resume") : null;
  if (/^stop\b|stop the negotiation/.test(t)) return $("stopBtn").click();
  if (view.you.mode === "ai") return control("instruct", { note: said.slice(0, 300) });
  flash(`No command matched “${said}”. Try “pause”, “accept”, or a price like “offer 35,000”.`);
}

$("voiceBtn").onclick = () => {
  if (listener) { listener.stop(); return; }
  listener = new SpeechRec();
  listener.lang = "en-IN"; listener.interimResults = false; listener.maxAlternatives = 1;
  listener.onresult = (e) => onVoice(e.results[0][0].transcript);
  listener.onerror = (e) => flash(e.error === "not-allowed" ? "Voice: the microphone permission was refused." : "Voice: I didn't catch that. Press Voice and try again.");
  listener.onend = () => { listener = null; $("voiceBtn").setAttribute("aria-pressed", "false"); };
  $("voiceBtn").setAttribute("aria-pressed", "true");
  flash("Listening… say “pause”, “approve”, “counter 35,000”, or anything to tell your agent.");
  listener.start();
};
