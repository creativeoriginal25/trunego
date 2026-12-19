const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = (n) => (n == null ? "—" : `₹${Number(n).toLocaleString("en-IN")}`);

function applyTheme(light) {
  document.documentElement.classList.toggle("light", light);
  const btn = $("themeToggle");
  if (btn) {
    btn.setAttribute("aria-label", light ? "Switch to dark mode" : "Switch to light mode");
    btn.setAttribute("title", light ? "Switch to dark mode" : "Switch to light mode");
  }
}
applyTheme(localStorage.getItem("truwork_theme") === "light");
$("themeToggle").onclick = () => {
  const next = !document.documentElement.classList.contains("light");
  localStorage.setItem("truwork_theme", next ? "light" : "dark");
  applyTheme(next);
};

const V2_TERMINAL_STATUSES = new Set([
  "PROPOSAL_READY", "NO_DEAL", "CANCELLED", "APPROVED", "AGREEMENT_GENERATED", "SIGNED", "PAYMENT_PENDING", "PROJECT_CONFIRMED",
]);
const V2_STREAM_STOP_STATUSES = new Set(["NO_DEAL", "CANCELLED", "PROJECT_CONFIRMED"]);

let STATE = {
  user: null,
  profile: null,
  authResolved: false,
  categories: [],
  activeCat: "",
  currentProject: null,
  currentNegId: null,
  currentNegStatus: null,
  lastAlternatives: [],
  lastSuitableCount: 1,
  pendingAutoInstruction: null,
  v2BriefServiceId: null,
  v2BriefMode: "one_to_one",
  pollTimer: null,
  projPollTimer: null,
  v2EventSource: null,
  v2PollTimer: null,
  v2ReconnectTimer: null,
  v2StreamGen: 0,
  hilSubmitting: false,
  hilSubmittingNegId: null,
  hilSubmittingApprovalId: null,
  simInlineNotice: null,
  simChatExpanded: false,
  simLastClientPrice: null,
  simLastFreelancerPrice: null,
  simLastChatKey: "",
  simLastResultKey: "",
  simLastAccKey: "",
  simProjectSnapshot: null,
  flSummary: null,
  handlingPopState: false,
  signingUp: false,
  razorpayConfigured: false,
};

async function api(url, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  let body = opts.body;
  if (body && typeof body === "object") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const res = await fetch(url, { method: opts.method || (body ? "POST" : "GET"), headers, body, signal: opts.signal });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = typeof data.detail === "string" ? data.detail : "Request failed.";
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

function notify(msg, kind = "ok") {
  const el = $("notifToast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden", "err", "warn", "info");
  if (kind === "error" || kind === "err") el.classList.add("err");
  else if (kind === "warn") el.classList.add("warn");
  else if (kind === "info") el.classList.add("info");
  clearTimeout(STATE.notifTimer);
  STATE.notifTimer = setTimeout(() => el.classList.add("hidden"), 4800);
}

$("closeArtifactsDlg").onclick = () => $("artifactsDialog").close();

async function openArtifactsModal(negId) {
  try {
    const data = await api(`/api/artifacts/${encodeURIComponent(negId)}`);
    $("artifactsExportRow").innerHTML = `
      <a class="pill primary" href="/api/artifacts/${encodeURIComponent(negId)}/report.pdf" target="_blank">Download Negotiation Report PDF</a>
      <a class="pill" href="/api/artifacts/${encodeURIComponent(negId)}/export.json" target="_blank">Export Negotiation JSON</a>
      <a class="pill" href="/api/artifacts/${encodeURIComponent(negId)}/matrix.csv" target="_blank">Matching Matrix CSV</a>
    `;
    const sections = [
      ["1. Requirement Extraction", data.artifact_1_requirement_extraction],
      ["2. Agent Configuration", data.artifact_2_agent_configuration],
      ["3. Complete Transcript", data.artifact_3_transcript],
      ["4. Decision Timeline", data.artifact_4_decision_timeline],
      ["5. Guardrail Validation", data.artifact_5_guardrail_validation],
      ["6. Fairness & Efficiency", data.artifact_6_fairness_and_efficiency],
      ["7. Matching Report", data.artifact_7_matching_report],
      ["8. Electronic Agreement", data.artifact_8_electronic_agreement],
    ];
    $("artifactsBody").innerHTML = sections.map(([title, obj]) => `
      <details open style="margin-bottom:10px; border:1px solid var(--border); border-radius:10px; padding:10px;">
        <summary style="cursor:pointer; font-weight:700;">${esc(title)}</summary>
        <pre style="white-space:pre-wrap; margin:8px 0 0; font-size:12px;">${esc(JSON.stringify(obj, null, 2))}</pre>
      </details>
    `).join("");
    $("artifactsDialog").showModal();
  } catch (e) {
    notify(e.message, "error");
  }
}

const ALL_VIEWS = [
  "viewLoading", "viewGuestHome", "viewBrowse", "viewService", "viewSimulator",
  "viewOneToMany", "viewNotifications", "viewProject", "viewClientDash", "viewFreelancerDash",
];
const CLIENT_ONLY_VIEWS = new Set(["viewBrowse", "viewOneToMany", "viewClientDash"]);
const FREELANCER_ONLY_VIEWS = new Set(["viewFreelancerDash"]);
const AUTH_ONLY_VIEWS = new Set(["viewSimulator", "viewNotifications", "viewProject"]);

function isViewAllowedForRole(name) {
  if (!STATE.authResolved) return name === "viewLoading";
  const role = STATE.user ? (STATE.profile?.role || "client") : "guest";
  if (CLIENT_ONLY_VIEWS.has(name)) return role === "client";
  if (FREELANCER_ONLY_VIEWS.has(name)) return role === "freelancer";
  if (AUTH_ONLY_VIEWS.has(name)) return Boolean(STATE.user);
  return true;
}

function showView(name, opts = {}) {
  const { push = true, navKey = null } = opts;
  if (STATE.authResolved && !isViewAllowedForRole(name)) {
    return openRoleHome({ push: false });
  }
  stopPolling();
  ALL_VIEWS.forEach((v) => {
    const el = $(v);
    if (el) el.classList.toggle("hidden", v !== name);
  });
  const activeKey = navKey || (
    name === "viewBrowse" || name === "viewGuestHome" ? "home" :
    name === "viewClientDash" ? "clientDash" :
    name === "viewFreelancerDash" ? "freelancerDash" :
    name === "viewNotifications" ? "notifications" : ""
  );
  document.querySelectorAll(".nav button[data-view]").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === activeKey);
  });
  if (push && !STATE.handlingPopState && window.history?.pushState) {
    try {
      const targetUrl = location.pathname + location.search + (name === "viewGuestHome" ? "" : `#${activeKey || name}`);
      window.history.pushState({ view: name, navKey: activeKey }, "", targetUrl);
    } catch { /* ignore */ }
  }
}

function openRoleHome(opts = {}) {
  const { push = true } = opts;
  if (!STATE.user) {
    return showView("viewGuestHome", { push, navKey: "home" });
  }
  if (STATE.profile?.role === "freelancer") {
    return loadFreelancerDashboard({ push, navKey: "home" });
  }
  showView("viewBrowse", { push, navKey: "home" });
  setTriStep(1);
  loadServices();
}

function routeAfterAuth(opts = {}) {
  const { push = false } = opts;
  const params = new URLSearchParams(location.search);
  const pid = params.get("project");
  const nid = params.get("neg");
  if (nid) {
    if (STATE.user) return openV2Simulation(nid);
    showView("viewGuestHome", { push, navKey: "home" });
    return openAuth(false);
  }
  if (pid) {
    if (STATE.user) return openProject(Number(pid));
    showView("viewGuestHome", { push, navKey: "home" });
    return openAuth(false);
  }
  if (STATE.pendingAutoInstruction && STATE.user && STATE.profile?.role === "client") {
    const instr = STATE.pendingAutoInstruction;
    STATE.pendingAutoInstruction = null;
    showView("viewBrowse", { push, navKey: "home" });
    setTriStep(1);
    if ($("homeNlInput")) $("homeNlInput").value = instr;
    $("homeGoBtn")?.click();
    return;
  }
  return openRoleHome({ push });
}

function stopPolling() {
  STATE.v2StreamGen += 1;
  if (STATE.pollTimer) {
    clearInterval(STATE.pollTimer);
    STATE.pollTimer = null;
  }
  if (STATE.projPollTimer) {
    clearInterval(STATE.projPollTimer);
    STATE.projPollTimer = null;
  }
  if (STATE.v2EventSource) {
    try { STATE.v2EventSource.close(); } catch { /* ignore */ }
    STATE.v2EventSource = null;
  }
  if (STATE.v2PollTimer) {
    clearInterval(STATE.v2PollTimer);
    STATE.v2PollTimer = null;
  }
  if (STATE.v2ReconnectTimer) {
    clearTimeout(STATE.v2ReconnectTimer);
    STATE.v2ReconnectTimer = null;
  }
}

function setTriStep(stepNum) {
  const checkSvg = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`;
  document.querySelectorAll(".tri-stepper .tri-step").forEach((el) => {
    const n = Number(el.dataset.step);
    const done = n < stepNum;
    el.classList.toggle("active", n === stepNum);
    el.classList.toggle("done", done);
    const numEl = el.querySelector(".tri-num");
    if (numEl) {
      numEl.innerHTML = done ? checkSvg : `0${n}`;
    }
  });
}

function applyRoleUI() {
  const role = STATE.user ? (STATE.profile?.role || "client") : "guest";
  $("navClient").classList.toggle("hidden", role !== "client");
  $("navFreelancer").classList.toggle("hidden", role !== "freelancer");
  if ($("navIncomingNegs")) $("navIncomingNegs").classList.toggle("hidden", role !== "freelancer");
  if ($("navHomeBtn")) $("navHomeBtn").classList.toggle("hidden", !STATE.user);
  if ($("navMessagesBtn")) $("navMessagesBtn").classList.toggle("hidden", !STATE.user);
  if ($("navNotifs")) $("navNotifs").classList.toggle("hidden", !STATE.user);
  if ($("heroCompareBtn")) $("heroCompareBtn").classList.toggle("hidden", role !== "client");
  if ($("heroPublish")) $("heroPublish").classList.toggle("hidden", role !== "freelancer");
  if ($("navBrowseOpt")) $("navBrowseOpt").classList.toggle("hidden", role === "freelancer");

  if (!STATE.authResolved) return;
  if (role === "client" && !$("viewFreelancerDash").classList.contains("hidden")) {
    notify("Redirected to Client Dashboard.");
    loadClientDashboard();
  } else if (role === "freelancer" && (!$("viewClientDash").classList.contains("hidden") || !$("viewBrowse").classList.contains("hidden") || !$("viewOneToMany").classList.contains("hidden"))) {
    notify("Redirected to Freelancer Dashboard.");
    loadFreelancerDashboard();
  } else if (role === "guest") {
    const activeForbidden = ALL_VIEWS.some((v) => (CLIENT_ONLY_VIEWS.has(v) || FREELANCER_ONLY_VIEWS.has(v) || AUTH_ONLY_VIEWS.has(v)) && $(v) && !$(v).classList.contains("hidden"));
    if (activeForbidden) showView("viewGuestHome", { push: false });
  }
}

async function refreshNotificationsBadge() {
  if (!STATE.user || !$("notifCount")) return;
  try {
    const [data, notifs] = await Promise.all([
      api("/api/v2/negotiations"),
      api("/api/notifications").catch(() => ({ unread_count: 0 })),
    ]);
    const total = (data.notifications || []).length + Number(notifs.unread_count || 0);
    $("notifCount").textContent = String(total);
  } catch { /* ignore */ }
  refreshUnreadMessagesBadge();
}

async function refreshMe() {
  const data = await api("/api/marketplace/me");
  STATE.user = data.user;
  STATE.profile = data.profile;
  STATE.authResolved = true;
  const btn = $("authStatusBtn");
  const av = $("navAvatar");
  if (STATE.user) {
    btn.textContent = `${STATE.user.name} (${STATE.profile?.role || "client"})`;
    if (av) av.textContent = (STATE.user.name || "U").trim().slice(0, 1).toUpperCase();
  } else {
    btn.textContent = "Account";
    if (av) av.textContent = "T";
  }
  applyRoleUI();
  refreshNotificationsBadge();
}

// ------------------------------------------------------------ Auth Dialog ---
function openAuth(signup = false) {
  STATE.signingUp = signup;
  $("dlgErr").textContent = "";
  if (STATE.user) {
    $("authSignedOut").classList.add("hidden");
    $("authSignedIn").classList.remove("hidden");
    $("authDlgTitle").textContent = "Account & Role";
    $("dlgUserSummary").textContent = `Signed in as ${STATE.user.name} (${STATE.user.email})`;
    $("switchRoleSelect").value = STATE.profile?.role || "client";
  } else {
    $("authSignedOut").classList.remove("hidden");
    $("authSignedIn").classList.add("hidden");
    $("authDlgTitle").textContent = signup ? "Create TruWork Account" : "Sign in to TruWork";
    $("dlgNameWrap").classList.toggle("hidden", !signup);
    $("dlgSubmit").textContent = signup ? "Create account" : "Sign in";
    $("dlgSwitch").textContent = signup ? "Already have an account? Sign in" : "New here? Create account";
  }
  $("authDialog").showModal();
}

if ($("openAccountMenuBtn")) {
  $("openAccountMenuBtn").onclick = () => {
    if ($("profileMenu")) $("profileMenu").open = false;
    openAuth(false);
  };
}
$("closeAuthDlg").onclick = () => $("authDialog").close();
$("dlgSwitch").onclick = () => openAuth(!STATE.signingUp);

$("dlgSubmit").onclick = async () => {
  $("dlgErr").textContent = "";
  const email = $("dlgEmail").value.trim();
  const password = $("dlgPass").value;
  try {
    if (STATE.signingUp) {
      const name = $("dlgName").value.trim();
      await api("/api/auth/signup", { body: { email, name, password } });
      await api("/api/marketplace/profile", { body: { role: $("dlgRole").value } });
    } else {
      await api("/api/auth/login", { body: { email, password } });
    }
    $("dlgPass").value = "";
    STATE.currentProject = null;
    STATE.flSummary = null;
    stopPolling();
    await refreshMe();
    $("authDialog").close();
    await routeAfterAuth({ push: true });
  } catch (e) {
    $("dlgErr").textContent = e.message;
  }
};

$("saveRoleBtn").onclick = async () => {
  $("dlgErr").textContent = "";
  try {
    await api("/api/marketplace/profile", { body: { role: $("switchRoleSelect").value } });
    STATE.flSummary = null;
    await refreshMe();
    $("authDialog").close();
    await openRoleHome({ push: true });
  } catch (e) {
    $("dlgErr").textContent = e.message;
  }
};

$("dlgLogoutBtn").onclick = async () => {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  STATE.currentProject = null;
  STATE.currentNegId = null;
  STATE.flSummary = null;
  stopPolling();
  await refreshMe();
  $("authDialog").close();
  showView("viewGuestHome", { push: true, navKey: "home" });
};

// ------------------------------------------------------------ Browse Services ---
function renderCategories() {
  const chips = [{ key: "", label: "All Categories" }, ...STATE.categories];
  $("catChips").innerHTML = chips.map((c) =>
    `<button type="button" class="cat-chip ${STATE.activeCat === c.key ? "active" : ""}" data-cat="${esc(c.key)}">${esc(c.label)}</button>`
  ).join("");
  $("catChips").querySelectorAll(".cat-chip").forEach((b) => {
    b.onclick = () => {
      STATE.activeCat = b.dataset.cat;
      renderCategories();
      loadServices();
    };
  });
}

async function loadServices() {
  const q = $("searchInput").value.trim();
  const params = new URLSearchParams();
  if (STATE.activeCat) params.set("category", STATE.activeCat);
  if (q) params.set("q", q);
  const { services } = await api(`/api/marketplace/services?${params.toString()}`);
  if (!services.length) {
    $("servicesGrid").innerHTML = `<div class="panel">No matching services found. Try another search or category.</div>`;
    return;
  }
  const isFreelancer = STATE.user && STATE.profile?.role === "freelancer";
  $("servicesGrid").innerHTML = services.map((s) => `
    <article class="card">
      <div class="thumb" data-cat="${esc(s.category)}">
        <span class="thumb-tag">${esc(s.category_label)}</span>
        <strong>${inr(s.base_price)} · ${s.delivery_days}d delivery</strong>
      </div>
      <div class="card-body">
        <h3 class="card-title">${esc(s.title)}</h3>
        <div class="card-meta">
          <span>by ${esc(s.freelancer_name)}</span>
          <span>${s.revisions} revisions</span>
        </div>
        <p class="hint" style="margin:0;">${esc(s.description.slice(0, 105))}${s.description.length > 105 ? "..." : ""}</p>
        <div class="card-actions">
          <button type="button" class="pill" data-detail="${s.id}">Details</button>
          ${isFreelancer ? "" : `<button type="button" class="pill" data-msg-svc="${s.id}">Message Freelancer</button>`}
          ${isFreelancer ? "" : `<button type="button" class="pill primary" data-neg="${s.id}">Negotiate with TruNego</button>`}
        </div>
      </div>
    </article>
  `).join("");

  $("servicesGrid").querySelectorAll("[data-detail]").forEach((b) => {
    b.onclick = () => openServiceDetail(Number(b.dataset.detail));
  });
  $("servicesGrid").querySelectorAll("[data-msg-svc]").forEach((b) => {
    b.onclick = () => openDirectChat({ serviceId: Number(b.dataset.msgSvc) });
  });
  $("servicesGrid").querySelectorAll("[data-neg]").forEach((b) => {
    b.onclick = () => startNegotiation(Number(b.dataset.neg));
  });
}

async function openServiceDetail(serviceId) {
  const { service: s, freelancer: f } = await api(`/api/marketplace/services/${serviceId}`);
  showView("viewService");
  const isFreelancer = STATE.user && STATE.profile?.role === "freelancer";
  $("serviceDetailPanel").innerHTML = `
    <span class="badge">${esc(s.category_label)}</span>
    <h2>${esc(s.title)}</h2>
    <p>${esc(s.description)}</p>
    <p><strong>Listed Price:</strong> ${inr(s.base_price)} · <strong>Delivery:</strong> ${s.delivery_days} days · <strong>Revisions:</strong> ${s.revisions} · <strong>Support:</strong> ${s.support_days} days</p>
    ${s.deliverables.length ? `<h4>Deliverables</h4><ul>${s.deliverables.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>` : ""}
    <div class="row" style="margin-top:12px;">
      ${isFreelancer ? `<p class="hint" style="margin:0;">Switch to a Client account in Account &amp; Role to hire services.</p>` : `<button type="button" class="pill" id="detailMsgBtn">Message Freelancer</button><button type="button" class="pill primary" id="detailNegBtn">Negotiate with TruNego</button>`}
    </div>
  `;
  if ($("detailMsgBtn")) $("detailMsgBtn").onclick = () => openDirectChat({ serviceId: s.id });
  if ($("detailNegBtn")) $("detailNegBtn").onclick = () => startNegotiation(s.id);

  $("freelancerProfilePanel").innerHTML = `
    <h3>Freelancer Profile</h3>
    <p><strong>${esc(s.freelancer_name)}</strong></p>
    <p class="hint">${esc(f.headline || "Freelance Specialist")}</p>
    <p>${esc(f.bio || "Available for TruNego-powered project negotiations.")}</p>
    ${f.skills?.length ? `<div class="row">${f.skills.map((k) => `<span class="badge">${esc(k)}</span>`).join("")}</div>` : ""}
  `;
}

async function startNegotiation(serviceId, mode = "one_to_one") {
  if (!STATE.user) return openAuth(true);
  if (STATE.profile?.role !== "client") {
    notify("Switch your role to Client in Account & Role to initiate a negotiation.", "warn");
    return openAuth(false);
  }
  STATE.v2BriefServiceId = serviceId;
  STATE.v2BriefMode = mode;
  $("v2BriefErr").textContent = "";
  $("nlBriefStatus").textContent = "";
  $("v2BriefTitle").textContent = mode === "one_to_many"
    ? "Step 1 · Compare Best Freelancers (1-to-Many)"
    : "Step 1 · Tell Us What You Need";

  if (serviceId) {
    try {
      const { service: s } = await api(`/api/marketplace/services/${serviceId}`);
      $("c2Work").value = s.title;
      $("c2Budget").value = Math.max(1000, Math.round(s.base_price * 0.9));
      $("c2Days").value = Math.max(1, s.delivery_days);
      $("c2Compromise").value = "Minimum 7 pages, flexible deadline";
      $("v2LegacyLink").classList.remove("hidden");
      $("v2LegacyLink").onclick = async (ev) => {
        ev.preventDefault();
        $("v2BriefDialog").close();
        try {
          const res = await api(`/api/marketplace/services/${serviceId}/negotiate`, { body: {} });
          STATE.currentProject = res.project;
          showView("viewProject");
          renderProject(res.project);
          notify(`Negotiation room ${res.room_code} created. Invite the freelancer to join!`);
        } catch (err) { notify(err.message, "error"); }
      };
    } catch { /* fallback defaults */ }
  } else {
    $("c2Work").value = "Responsive custom web project";
    $("c2Budget").value = 22000;
    $("c2Days").value = 14;
    $("c2Compromise").value = "Minimum 7 pages acceptable";
    $("v2LegacyLink").classList.add("hidden");
  }
  $("v2BriefDialog").showModal();
}

function renderConvergenceSvg(view) {
  const cPts = view.convergence?.client || [];
  const fPts = view.convergence?.freelancer || [];
  const allPts = [...cPts, ...fPts].filter((p) => p.price != null);
  if (!allPts.length) {
    return `<div class="hint" style="padding:70px 12px; text-align:center;">Waiting for public opening offers...</div>`;
  }
  const prices = allPts.map((p) => p.price);
  const minP = Math.min(...prices) * 0.92;
  const maxP = Math.max(...prices) * 1.06;
  const span = Math.max(1, maxP - minP);
  const maxR = Math.max(view.max_rounds || 5, ...allPts.map((p) => p.round), 2);
  const W = 440, H = 200, PX = 48, PY = 22;
  const sx = (r) => PX + ((r - 1) / Math.max(1, maxR - 1)) * (W - PX * 2);
  const sy = (p) => H - PY - ((p - minP) / span) * (H - PY * 2);

  const line = (pts, color, labelOffset) => {
    if (!pts.length) return "";
    const coords = pts.map((p) => `${sx(p.round).toFixed(1)},${sy(p.price).toFixed(1)}`).join(" ");
    const dots = pts.map((p, idx) => {
      const prev = idx > 0 ? pts[idx - 1] : null;
      const scopeTag = prev && prev.units !== p.units ? ` (${p.units}p)` : "";
      return `
        <circle cx="${sx(p.round).toFixed(1)}" cy="${sy(p.price).toFixed(1)}" r="4.5" fill="${color}" />
        <text x="${sx(p.round).toFixed(1)}" y="${(sy(p.price) + labelOffset).toFixed(1)}" text-anchor="middle" font-size="10" fill="${color}">₹${Math.round(p.price / 1000)}k${esc(scopeTag)}</text>
      `;
    }).join("");
    return `<polyline fill="none" stroke="${color}" stroke-width="2.5" points="${coords}" />${dots}`;
  };

  let dealMark = "";
  if (view.proposal && allPts.length) {
    const lastR = Math.max(...allPts.map((p) => p.round));
    const dx = sx(lastR);
    const dy = sy(view.proposal.price);
    dealMark = `<circle cx="${dx.toFixed(1)}" cy="${dy.toFixed(1)}" r="8" fill="none" stroke="var(--won)" stroke-width="2.5" />`;
  }

  return `
    <svg viewBox="0 0 ${W} ${H}" style="width:100%; height:200px; display:block;">
      <line x1="${PX}" y1="${H - PY}" x2="${W - 14}" y2="${H - PY}" stroke="var(--border)" />
      <line x1="${PX}" y1="10" x2="${PX}" y2="${H - PY}" stroke="var(--border)" />
      <text x="${PX - 6}" y="${PY + 4}" text-anchor="end" font-size="10" fill="var(--muted)">₹${Math.round(maxP / 1000)}k</text>
      <text x="${PX - 6}" y="${H - PY}" text-anchor="end" font-size="10" fill="var(--muted)">₹${Math.round(minP / 1000)}k</text>
      ${line(fPts, "var(--seller)", -9)}
      ${line(cPts, "var(--buyer)", 14)}
      ${dealMark}
    </svg>
  `;
}

function renderFairnessHtml(view) {
  const f = view?.fairness;
  if (!f) {
    return `<p class="hint" style="margin:0;">Deal fairness and efficiency will be evaluated once both agents reach a proposal.</p>`;
  }
  const bandCls = f.fairness_band === "High balance" ? "ok" : (f.fairness_band === "Moderate balance" ? "warn" : "");
  const scopeNote = f.scope_changed
    ? "Optional scope or delivery was adjusted to meet your budget, and fairness evaluates that final agreed package rather than claiming unadjusted savings."
    : "Full original scope was preserved without dropping deliverables.";
  return `
    <div class="sim-fairness-head">
      <strong>Deal Fairness &amp; Efficiency</strong>
      <span class="badge ${bandCls}">${esc(f.fairness_band)}</span>
    </div>
    <div class="sim-tech-grid">
      <div class="sim-tech-item"><span>Fairness band</span><strong>${esc(f.fairness_band)}</strong></div>
      <div class="sim-tech-item"><span>Efficiency score</span><strong>${f.efficiency_score}%</strong></div>
      <div class="sim-tech-item"><span>Rounds used</span><strong>${f.rounds_used} of ${view.max_rounds}</strong></div>
    </div>
    <div class="sim-fairness-formula">
      <strong>How fairness is calculated (without exposing private limits):</strong>
      <ul>
        <li><strong>ZOPA Midpoint Balance:</strong> Measures where the final fee sits between the client's confidential maximum budget and the freelancer's confidential floor (<code>share = (price - floor) / (max_budget - floor)</code>), then scores closeness to an even 50/50 split (<code>balance = (1 - |share - 0.5| × 2) × 100</code>). Scores &ge; 75% rate <em>High balance</em>, &ge; 45% rate <em>Moderate balance</em>, and below 45% rate <em>Asymmetric</em>.</li>
        <li><strong>Round Efficiency:</strong> Computed as <code>100 × (1 - (rounds_used - 1) / max_rounds)</code> — closing in fewer rounds yields a higher efficiency score.</li>
        <li><strong>Scope Integrity:</strong> ${esc(scopeNote)}</li>
      </ul>
    </div>
  `;
}

function renderWhyTruNegoHtml(why, viewerRole = "client") {
  if (!why) return "";
  const a = why.option_a_lowest_fixed;
  const b = why.option_b_lowest_compliant;
  const c = why.option_c_negotiated;
  const isFl = viewerRole === "freelancer";
  const cExplain = c
    ? (isFl
      ? `Agreed at ${inr(c.price)} for ${c.scope_units} pages delivered in ${c.delivery_days} days.`
      : c.explanation)
    : "Authorized limits were protected on both sides.";
  const headline = isFl
    ? (c ? `Proposed project fee: ${inr(c.price)}` : "Fixed listings vs negotiated outcome")
    : (why.headline || "Comparison");
  return `
    <div class="row" style="justify-content:space-between; margin-bottom:8px;">
      <h4 style="margin:0;">Fixed listings vs negotiated outcome</h4>
      <span class="hint">${esc(headline)}</span>
    </div>
    <div class="grid" style="grid-template-columns:repeat(auto-fit, minmax(220px, 1fr));">
      <div class="rag-card">
        <strong>Lowest Fixed Price</strong>
        <div>${a ? `${esc(a.service_title)} (${inr(a.price)} · ${a.delivery_days}d)` : "—"}</div>
        <span class="hint">${a ? (a.meets_brief_without_negotiation ? "Meets requirements initially" : "Did not meet every requirement without negotiation") : ""}</span>
      </div>
      <div class="rag-card">
        <strong>Lowest Initially Compliant</strong>
        <div>${b ? `${esc(b.service_title)} (${inr(b.price)} · ${b.delivery_days}d)` : "None without negotiation"}</div>
        <span class="hint">${b ? "Matched all requirements as-is" : "No fixed listing matched every requirement initially"}</span>
      </div>
      <div class="rag-card" style="border-color:var(--won);">
        <strong>TruNego Negotiated Proposal</strong>
        <div>${c ? `${inr(c.price)} · ${c.scope_units} pages · ${c.delivery_days}d · ${c.revisions} rev` : "No agreement reached"}</div>
        <span class="hint">${esc(cExplain)}</span>
      </div>
    </div>
  `;
}

function humanStatusText(status, paused, viewerRole) {
  if (paused) return "Negotiation paused";
  switch (status) {
    case "CREATED":
    case "VALIDATING":
      return "Preparing your AI agent";
    case "RESUMING":
      return "Resuming negotiation";
    case "NEGOTIATING":
      return "Your AI is negotiating";
    case "WAITING_FOR_CLIENT":
      return viewerRole === "client" ? "Waiting for your decision" : "Waiting for the client's decision";
    case "WAITING_FOR_FREELANCER":
      return viewerRole === "freelancer" ? "Waiting for your decision" : "Waiting for the freelancer's decision";
    case "PROPOSAL_READY":
      return "Your proposal is ready";
    case "APPROVED":
      return "Approval received";
    case "AGREEMENT_GENERATED":
      return "Agreement ready to sign";
    case "SIGNED":
      return "Agreement signed";
    case "PAYMENT_PENDING":
      return "Payment pending";
    case "PROJECT_CONFIRMED":
      return "Your project is confirmed";
    case "NO_DEAL":
      return "No agreement reached";
    case "CANCELLED":
      return "Negotiation stopped";
    default:
      return "AI agents are negotiating";
  }
}

function humanStrategyText(strategy) {
  const map = {
    multi_issue_negotiation: "Balancing price and project requirements",
    progressive_concession: "Adjusting the offer gradually",
    reciprocal_concession: "Responding to the other agent's offer",
    scope_price_tradeoff: "Adjusting optional work to reduce the price",
    deadline_concession: "Adjusting delivery timeline",
    conditional_offer: "Proposing flexible terms",
    human_in_the_loop: "Requesting human authorization",
    walk_away: "Respecting authorized limits",
  };
  return map[String(strategy || "").toLowerCase()] || "Evaluating available options";
}

function humanProviderLabel(view) {
  const turns = view.turns || [];
  const used = String(view.provider_used || "");
  if (turns.some((t) => t.execution_mode === "live_gemini")) return "Live AI · Gemini";
  if (turns.some((t) => t.execution_mode === "rule_fallback") || used.includes("fallback")) return "Rule-based fallback";
  if (used === "mock" || used.includes("mock") || turns.every((t) => t.execution_mode === "offline_simulation")) {
    return "Offline · Rule-based";
  }
  if (used.startsWith("gemini")) return "Live AI · Gemini";
  return "Offline · Rule-based";
}

function humanActivityLine(view) {
  if (view.paused) return "Negotiation paused by participant.";
  if (view.status === "WAITING_FOR_CLIENT") {
    return view.viewer_role === "client"
      ? "Paused — waiting for your permission to proceed."
      : "Waiting for the client's decision...";
  }
  if (view.status === "WAITING_FOR_FREELANCER") {
    return view.viewer_role === "freelancer"
      ? "Paused — waiting for your authorization to proceed."
      : "Waiting for the freelancer's response...";
  }
  const myRole = view.viewer_role || "client";
  const myMode = myRole === "client" ? view.client_control_mode : view.freelancer_control_mode;
  const oppRole = myRole === "client" ? "freelancer" : "client";
  const oppMode = oppRole === "client" ? view.client_control_mode : view.freelancer_control_mode;
  const turnOwner = view.turn_owner || "client";
  if (myMode === "HUMAN" && oppMode === "HUMAN") {
    return turnOwner === myRole
      ? "Human-to-Human mode — waiting for your message or counteroffer."
      : `Human-to-Human mode — waiting for the ${oppRole}...`;
  }
  if (myMode === "HUMAN") {
    return turnOwner === myRole
      ? "You have taken control. Send a message or counteroffer."
      : `Waiting for ${oppRole} AI response...`;
  }
  if (oppMode === "HUMAN" && turnOwner === oppRole) {
    return `The ${oppRole} has taken manual control — waiting for their response...`;
  }
  if (view.status === "RESUMING") return "Owner decision recorded — resuming negotiation...";
  const lastAct = (view.activities || []).slice(-1)[0]?.label || "";
  if (lastAct.includes("Evaluating latest offer (client)")) return "Your agent is reviewing the freelancer's offer...";
  if (lastAct.includes("Evaluating latest offer (freelancer)")) return "Waiting for the freelancer's response...";
  if (lastAct.includes("Checking owner constraints")) return "Checking the delivery and scope requirements...";
  if (lastAct.includes("Applying concession")) return "Comparing available packages and pricing...";
  if (lastAct.includes("Understanding client")) return "Reviewing project requirements...";
  if (lastAct.includes("Retrieving authorized")) return "Loading service policy and delivery options...";
  return "Your AI is exploring a fair agreement...";
}

function buildFactualDealBullets(view) {
  const prop = view.proposal;
  if (!prop) return [];
  const turns = view.turns || [];
  const firstFl = turns.find((t) => t.role === "freelancer");
  const origPrice = Number(view.listed_price || firstFl?.offer_price || prop.price);
  const origUnits = Number(firstFl?.scope_units || prop.units);
  const origDays = Number(firstFl?.delivery_days || prop.days);
  const isFl = view.viewer_role === "freelancer";

  const bullets = [];
  const scopeChanged = prop.units < origUnits;
  const daysExtended = prop.days > origDays;
  const priceDiff = origPrice - prop.price;

  if (scopeChanged) {
    bullets.push(
      isFl
        ? `Adjusted deliverables from ${origUnits} pages to ${prop.units} pages to align with the offer.`
        : `Reduced the scope from ${origUnits} pages to ${prop.units} pages to fit your budget.`
    );
  }
  if (daysExtended) {
    bullets.push(`Extended delivery timeline from ${origDays} days to ${prop.days} days.`);
  }
  if (!scopeChanged && !daysExtended && priceDiff > 0) {
    bullets.push(
      isFl
        ? `Agreed at ${inr(prop.price)} (${inr(priceDiff)} below listed quote).`
        : `Reduced the listed price by ${inr(priceDiff)}.`
    );
  } else if (priceDiff > 0 && (scopeChanged || daysExtended)) {
    bullets.push(`Adjusted total fee to ${inr(prop.price)} alongside the updated package terms.`);
  } else if (priceDiff === 0) {
    bullets.push(`Matched the listed fee of ${inr(prop.price)}.`);
  }

  if (!scopeChanged) {
    bullets.push(`Kept the full ${prop.units}-page scope intact.`);
  }
  const roundsUsed = Math.max(1, Number(view.round || 1));
  bullets.push(`Reached a proposal in ${roundsUsed} ${roundsUsed === 1 ? "round" : "rounds"}.`);
  return bullets.slice(0, 3);
}

function buildSafeNoDealReasons(view) {
  const raw = String(view.reason || "").toLowerCase();
  const reasons = [];
  if (raw.includes("deadline") || raw.includes("delivery")) reasons.push("The delivery deadline could not be met.");
  if (raw.includes("scope") || raw.includes("mandatory") || raw.includes("revision") || raw.includes("support")) {
    reasons.push("The required project scope or commitments were incompatible.");
  }
  if (raw.includes("walk away") || raw.includes("limit") || raw.includes("round") || !reasons.length) {
    reasons.push("No authorized price agreement was possible within both parties' limits.");
  }
  return reasons;
}

function humanActionLabel(action) {
  const map = {
    OFFER: "Opening Offer",
    COUNTER_OFFER: "Counteroffer",
    ACCEPT: "Accepted Deal",
    REJECT: "Rejected Offer",
    REQUEST_CLARIFICATION: "Requested Clarification",
    WALK_AWAY: "Walked Away",
  };
  return map[String(action || "").toUpperCase()] || "Update";
}

function renderLiveHowHtml(view) {
  const turns = view.turns || [];
  const acts = (view.activities || []).slice(-3);
  if (!turns.length && !acts.length) return "";
  const execLabel = humanProviderLabel(view);
  const stepsHtml = turns.map((t) => {
    const isClient = t.role === "client";
    const who = isClient ? "Client Agent" : "Freelancer Agent";
    const changed = Array.isArray(t.changed_terms) && t.changed_terms.length
      ? ` · Adjusted: ${t.changed_terms.join(", ")}`
      : "";
    const reason = t.decision_summary || humanStrategyText(t.strategy);
    return `
      <div class="sim-live-step ${isClient ? "client" : "freelancer"}">
        <div class="sim-live-step-top">
          <strong>Round ${t.round} · ${who} · ${esc(humanActionLabel(t.action))}</strong>
          <span>${inr(t.offer_price)} · ${t.scope_units} pages · ${t.delivery_days}d · ${t.revisions} rev</span>
        </div>
        <div class="sim-live-step-reason">
          <strong>How it moved:</strong> ${esc(humanStrategyText(t.strategy))}${esc(changed)} — ${esc(reason)}
        </div>
      </div>
    `;
  }).join("");
  const actHtml = acts.length
    ? `<div class="hint" style="margin-top:8px;">Current step: ${esc(acts[acts.length - 1].label)}${acts[acts.length - 1].detail ? ` (${esc(acts[acts.length - 1].detail)})` : ""}</div>`
    : "";
  return `
    <div class="sim-live-how-head">
      <strong>How the negotiation is happening</strong>
      <span class="badge">${esc(execLabel)}</span>
    </div>
    ${stepsHtml ? `<div class="sim-live-how-steps">${stepsHtml}</div>` : `<div class="hint">Agents are evaluating owner constraints and preparing the first offer…</div>`}
    ${actHtml}
  `;
}

function renderChatBubbleHtml(t, isFull = false) {
  const isClient = t.role === "client";
  const isHuman = t.execution_mode === "human";
  const who = isClient
    ? (isHuman ? "Client (Human)" : "Client AI")
    : (isHuman ? "Freelancer (Human)" : "Freelancer AI");
  const when = t.created ? new Date(t.created * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  const changed = Array.isArray(t.changed_terms) && t.changed_terms.length
    ? ` · Adjusted: ${t.changed_terms.join(", ")}`
    : "";
  const whyLine = isHuman
    ? (t.decision_summary || "Human counteroffer")
    : `${humanStrategyText(t.strategy)}${changed}${t.decision_summary ? ` — ${t.decision_summary}` : ""}`;
  return `
    <div class="sim-bubble-row ${isClient ? "client" : "freelancer"}" data-turn-key="${t.round}-${t.role}-${t.id || ''}">
      <div class="sim-bubble-meta ${isClient ? "client" : "freelancer"}">${who} · Round ${t.round} · ${esc(humanActionLabel(t.action))}${when ? ` · ${when}` : ""}</div>
      <div class="sim-bubble">
        <div>${esc(t.public_message)}</div>
        <div class="sim-bubble-terms">${inr(t.offer_price)} · ${t.scope_units} pages · ${t.delivery_days} days · ${t.revisions} rev</div>
        <div class="sim-bubble-why">${esc(whyLine)}</div>
      </div>
    </div>
  `;
}

function renderHybridMsgItemHtml(m) {
  if (m.msg_type === "system") {
    return `<div class="sim-sys-notice">${esc(m.content)}</div>`;
  }
  const isClient = m.role === "client";
  const isHuman = m.sender_mode === "HUMAN";
  const who = isClient
    ? (isHuman ? "Client (Human)" : "Client AI")
    : (isHuman ? "Freelancer (Human)" : "Freelancer AI");
  const when = m.created ? new Date(m.created * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  const off = m.offer;
  return `
    <div class="sim-bubble-row ${isClient ? "client" : "freelancer"}">
      <div class="sim-bubble-meta ${isClient ? "client" : "freelancer"}">${who}${when ? ` · ${when}` : ""}</div>
      <div class="sim-bubble">
        <div>${esc(m.content)}</div>
        ${off ? `<div class="sim-bubble-terms">Offer v${off.version}: ${inr(off.price)} · ${off.units} pages · ${off.days}d · ${off.revisions} rev</div>` : ""}
      </div>
    </div>
  `;
}

async function syncSimulatorProjectDetail(projectId, expectedNegId) {
  if (!projectId) return;
  try {
    const { project } = await api(`/api/marketplace/projects/${projectId}`);
    if (STATE.currentNegId !== expectedNegId) return;
    const prevKey = STATE.simProjectSnapshot ? `${STATE.simProjectSnapshot.id}:${STATE.simProjectSnapshot.status}:${STATE.simProjectSnapshot.agreement?.status}` : "";
    const nextKey = `${project.id}:${project.status}:${project.agreement?.status}`;
    STATE.simProjectSnapshot = project;
    if (prevKey !== nextKey) {
      const freshView = await api(`/api/v2/negotiations/${encodeURIComponent(expectedNegId)}`);
      if (STATE.currentNegId === expectedNegId) renderV2Simulator(freshView);
    }
  } catch { /* ignore */ }
}

function renderV2Simulator(view) {
  const switchingNeg = STATE.currentNegId !== view.neg_id;
  if (switchingNeg) {
    STATE.simChatExpanded = false;
    STATE.simLastClientPrice = null;
    STATE.simLastFreelancerPrice = null;
    STATE.simLastChatKey = "";
    STATE.simLastLiveHowKey = "";
    STATE.simLastResultKey = "";
    STATE.simLastAccKey = "";
    STATE.simProjectSnapshot = null;
  }
  STATE.currentNegId = view.neg_id;
  STATE.currentNegStatus = view.status;

  const isProposalStage = ["PROPOSAL_READY", "APPROVED", "AGREEMENT_GENERATED", "SIGNED", "PAYMENT_PENDING", "PROJECT_CONFIRMED"].includes(view.status);
  const isNoDealStage = view.status === "NO_DEAL" || view.status === "CANCELLED";
  const isProjectConfirmed = view.status === "PROJECT_CONFIRMED" || STATE.simProjectSnapshot?.status === "project_confirmed";

  setTriStep(isProjectConfirmed ? 4 : (isProposalStage ? 3 : 2));

  $("simTitle").textContent = view.service_title || "Project Negotiation";
  $("simProviderBadge").textContent = humanProviderLabel(view);

  // Stage visibility: proposal / no-deal cleanly replaces the active negotiation workspace
  if ($("simActiveStage")) $("simActiveStage").classList.toggle("hidden", isProposalStage || isNoDealStage);
  if ($("simProposalBox")) $("simProposalBox").classList.toggle("hidden", !isProposalStage);
  if ($("simNoDealBox")) $("simNoDealBox").classList.toggle("hidden", !isNoDealStage);

  const waitingHil = view.status === "WAITING_FOR_CLIENT" || view.status === "WAITING_FOR_FREELANCER";
  const terminal = V2_TERMINAL_STATUSES.has(view.status);

  // Header status dot, human label, round progress, and controls
  const dotEl = $("simStatusDot");
  if (dotEl) {
    dotEl.className = "sim-status-dot " + (
      view.paused ? "paused" :
      waitingHil ? "waiting" :
      isNoDealStage ? "err" : "live"
    );
  }
  $("simStatusBadge").textContent = humanStatusText(view.status, view.paused, view.viewer_role);
  $("simRoundBadge").textContent = view.round > 0 ? `· Round ${view.round} of ${view.max_rounds}` : "";

  const myRole = view.viewer_role || "client";
  const cCtrlMode = view.client_control_mode || "AI";
  const fCtrlMode = view.freelancer_control_mode || "AI";
  const myCtrlMode = myRole === "client" ? cCtrlMode : fCtrlMode;
  const turnOwner = view.turn_owner || "client";
  const turnCtrlMode = turnOwner === "client" ? cCtrlMode : fCtrlMode;
  STATE.simLastView = view;

  if ($("simClientCtrlBadge")) {
    $("simClientCtrlBadge").textContent = cCtrlMode === "HUMAN" ? "Manual Control" : "AI Active";
    $("simClientCtrlBadge").className = `badge ${cCtrlMode === "HUMAN" ? "warn" : "ok"}`;
  }
  if ($("simFreelancerCtrlBadge")) {
    $("simFreelancerCtrlBadge").textContent = fCtrlMode === "HUMAN" ? "Manual Control" : "AI Active";
    $("simFreelancerCtrlBadge").className = `badge ${fCtrlMode === "HUMAN" ? "warn" : "ok"}`;
  }

  $("simPauseBtn").classList.toggle("hidden", terminal || waitingHil || view.paused);
  if ($("simTakeControlBtn")) $("simTakeControlBtn").classList.toggle("hidden", terminal || waitingHil || myCtrlMode === "HUMAN");
  if ($("simInterveneBtn")) $("simInterveneBtn").classList.toggle("hidden", terminal);
  $("simResumeBtn").classList.toggle("hidden", terminal || waitingHil || !view.paused);
  $("simStopBtn").classList.toggle("hidden", terminal);

  const hybridDock = $("simHybridDock");
  if (hybridDock) {
    hybridDock.classList.toggle("hidden", terminal || waitingHil);
    if ($("simAiDock")) $("simAiDock").classList.toggle("hidden", myCtrlMode === "HUMAN");
    if ($("simManualDock")) $("simManualDock").classList.toggle("hidden", myCtrlMode !== "HUMAN");
    const oppOffer = view.latest_offer && view.latest_offer.by_role !== myRole ? view.latest_offer : null;
    if ($("simAcceptOfferBtn")) {
      $("simAcceptOfferBtn").classList.toggle("hidden", !oppOffer);
      if (oppOffer) $("simAcceptOfferBtn").textContent = `Accept Offer (${inr(oppOffer.price)})`;
    }
  }

  if ($("simDetailsJumpBtn")) {
    $("simDetailsJumpBtn").onclick = () => {
      const acc = $("accHowNegotiated");
      if (acc) {
        acc.open = true;
        acc.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    };
  }

  // Unified Offer Comparison
  const turns = view.turns || [];
  const lastClient = [...turns].reverse().find((t) => t.role === "client");
  const lastFl = [...turns].reverse().find((t) => t.role === "freelancer");

  const cPrice = lastClient ? lastClient.offer_price : null;
  const fPrice = lastFl ? lastFl.offer_price : view.listed_price;

  const cPriceEl = $("simClientOffer");
  if (cPriceEl) {
    cPriceEl.textContent = cPrice != null ? inr(cPrice) : "—";
    if (cPrice != null && STATE.simLastClientPrice !== null && STATE.simLastClientPrice !== cPrice) {
      cPriceEl.classList.remove("flash");
      void cPriceEl.offsetWidth;
      cPriceEl.classList.add("flash");
    }
    STATE.simLastClientPrice = cPrice;
  }
  if ($("simClientSub")) $("simClientSub").textContent = lastClient ? "Current offer" : "Preparing offer";
  $("simClientTerms").textContent = lastClient
    ? `${lastClient.scope_units} pages · ${lastClient.delivery_days} days`
    : "Reviewing your requirements";

  const fPriceEl = $("simFreelancerAsk");
  if (fPriceEl) {
    fPriceEl.textContent = fPrice != null ? inr(fPrice) : "—";
    if (fPrice != null && STATE.simLastFreelancerPrice !== null && STATE.simLastFreelancerPrice !== fPrice) {
      fPriceEl.classList.remove("flash");
      void fPriceEl.offsetWidth;
      fPriceEl.classList.add("flash");
    }
    STATE.simLastFreelancerPrice = fPrice;
  }
  if ($("simFreelancerSub")) $("simFreelancerSub").textContent = lastFl ? "Current asking price" : "Listed starting price";
  $("simFreelancerTerms").textContent = lastFl
    ? `${lastFl.scope_units} pages · ${lastFl.delivery_days} days`
    : "Reviewing service terms";

  const gap = view.convergence?.comparable_gap;
  if ($("simGapBadge")) {
    if (!lastClient || !lastFl) {
      $("simGapBadge").textContent = "Exchanging offers";
    } else if (gap == null) {
      $("simGapBadge").textContent = "Different packages under discussion";
    } else if (gap <= 0) {
      $("simGapBadge").textContent = "Offers aligned";
    } else {
      $("simGapBadge").textContent = `${inr(gap)} apart`;
    }
  }
  if ($("simConvFill")) {
    let pct = 18;
    if (lastClient && lastFl) {
      if (gap == null) pct = 50;
      else if (gap <= 0) pct = 100;
      else {
        const ref = Math.max(1, Number(view.listed_price || fPrice || 25000));
        pct = Math.max(18, Math.min(96, Math.round((1 - Math.min(gap, ref) / ref) * 100)));
      }
    }
    $("simConvFill").style.width = `${pct}%`;
  }

  // Human-in-the-Loop Authorization Panel
  const awaitingMyDecision =
    (view.status === "WAITING_FOR_CLIENT" && view.viewer_role === "client") ||
    (view.status === "WAITING_FOR_FREELANCER" && view.viewer_role === "freelancer");
  const pend = (
    awaitingMyDecision
    && view.pending_approval
    && view.pending_approval.for_role === view.viewer_role
  ) ? view.pending_approval : null;

  if (!pend) {
    STATE.hilSubmitting = false;
    STATE.hilSubmittingNegId = null;
    STATE.hilSubmittingApprovalId = null;
  }

  const inlineEl = $("simInlineStatus");
  if (inlineEl) {
    let noticeText = "";
    let noticeKind = "";
    if (STATE.simInlineNotice && STATE.simInlineNotice.negId === view.neg_id) {
      noticeText = STATE.simInlineNotice.text;
      noticeKind = STATE.simInlineNotice.kind || "";
      if (view.status === "NEGOTIATING" || isProposalStage) {
        STATE.simInlineNotice = null;
      }
    } else if (view.status === "WAITING_FOR_CLIENT" && view.viewer_role !== "client") {
      noticeText = "Waiting for the client's decision before continuing.";
    } else if (view.status === "WAITING_FOR_FREELANCER" && view.viewer_role !== "freelancer") {
      noticeText = "Waiting for the freelancer's decision before continuing.";
    } else if (view.status === "RESUMING") {
      noticeText = "Decision recorded — resuming negotiation…";
    }
    if (noticeText) {
      inlineEl.textContent = noticeText;
      inlineEl.className = `sim-inline-status${noticeKind ? ` ${noticeKind}` : ""}`;
      inlineEl.classList.remove("hidden");
    } else {
      inlineEl.textContent = "";
      inlineEl.classList.add("hidden");
    }
  }

  const hilBox = $("simHilBox");
  if (pend) {
    hilBox.classList.remove("hidden");
    const isClientHil = pend.for_role === "client";
    const isSubmittingThis = STATE.hilSubmitting && STATE.hilSubmittingNegId === view.neg_id && STATE.hilSubmittingApprovalId === pend.approval_id;
    const sameCard = hilBox.dataset.approvalId === pend.approval_id && hilBox.dataset.negId === view.neg_id;

    if (!sameCard) {
      hilBox.dataset.approvalId = pend.approval_id;
      hilBox.dataset.negId = view.neg_id;
      const hilTitle = isClientHil ? "Your AI needs your permission" : "A client is interested in your service";
      const hilDesc = isClientHil
        ? (pend.over_by > 0
          ? `The current offer is ${inr(pend.over_by)} above your approved budget. How would you like to proceed?`
          : `The closest available package (${pend.scope_units} pages, ${pend.delivery_days} days) is ${inr(pend.offer_price)}. How would you like to proceed?`)
        : "The requested package requires a change to your authorized pricing. Would you like to adjust it?";

      hilBox.innerHTML = `
        <h3 class="sim-hil-title">${esc(hilTitle)}</h3>
        <p class="sim-hil-desc">${esc(hilDesc)}</p>
        <div class="sim-hil-actions">
          ${isClientHil ? `
            <button type="button" class="sim-btn-primary" id="hilRevealIncreaseBtn">Increase Budget</button>
            <button type="button" class="sim-btn-ghost" id="hilScopeBtn">Adjust Optional Scope</button>
            <button type="button" class="sim-btn-ghost" id="hilKeepBtn">Keep My Budget</button>
          ` : `
            <button type="button" class="sim-btn-primary" id="hilRevealFloorBtn">Revise Minimum Fee</button>
            <button type="button" class="sim-btn-ghost" id="hilKeepBtn">Keep My Current Rate</button>
          `}
          <button type="button" class="sim-btn-ghost" style="border-color:rgba(248,113,113,0.4); color:var(--err);" id="hilWalkBtn">Walk Away</button>
        </div>
        ${isClientHil ? `
          <div id="hilBudgetInputWrap" class="sim-hil-inline-input hidden">
            <label for="hilNewBudget" style="margin:0; font-size:13px; color:var(--muted);">New maximum budget (INR)</label>
            <input id="hilNewBudget" type="number" min="500" value="${esc(pend.offer_price || "")}" aria-label="New budget">
            <button type="button" class="sim-btn-primary" id="hilIncreaseBtn">Confirm Budget</button>
            <button type="button" class="sim-btn-ghost" id="hilCancelAmtBtn">Cancel</button>
          </div>
        ` : `
          <div id="hilFloorInputWrap" class="sim-hil-inline-input hidden">
            <label for="hilNewFloor" style="margin:0; font-size:13px; color:var(--muted);">New minimum fee (INR)</label>
            <input id="hilNewFloor" type="number" min="500" value="${esc(Math.max(500, (pend.offer_price || 15000) - 1000))}" aria-label="New minimum fee">
            <button type="button" class="sim-btn-primary" id="hilFloorBtn">Confirm Minimum Fee</button>
            <button type="button" class="sim-btn-ghost" id="hilCancelAmtBtn">Cancel</button>
          </div>
        `}
        <div id="hilActionStatus" class="sim-hil-status hidden" role="status" aria-live="polite"></div>
      `;

      const setHilBusy = (busy, statusMsg = "", isError = false) => {
        hilBox.querySelectorAll("button, input").forEach((el) => { el.disabled = busy; });
        const stEl = $("hilActionStatus");
        if (stEl) {
          if (statusMsg) {
            stEl.textContent = statusMsg;
            stEl.className = `sim-hil-status${isError ? " error" : ""}`;
            stEl.classList.remove("hidden");
          } else {
            stEl.textContent = "";
            stEl.classList.add("hidden");
          }
        }
      };

      const sendHil = async (decision, extra = {}) => {
        if (STATE.hilSubmitting) return;
        if (decision === "increase_budget" || decision === "revise_floor") {
          const amt = Number(extra.new_amount);
          if (!Number.isFinite(amt) || amt < 500) {
            setHilBusy(false, "Enter a valid amount of at least ₹500.", true);
            return;
          }
        }

        STATE.hilSubmitting = true;
        STATE.hilSubmittingNegId = view.neg_id;
        STATE.hilSubmittingApprovalId = pend.approval_id;
        setHilBusy(true, "Processing your decision...", false);

        try {
          const updated = await api(`/api/v2/negotiations/${encodeURIComponent(view.neg_id)}/decision`, {
            body: { approval_id: pend.approval_id, decision, ...extra, sync: false },
          });
          STATE.hilSubmitting = false;
          STATE.hilSubmittingNegId = null;
          STATE.hilSubmittingApprovalId = null;
          if (STATE.currentNegId !== view.neg_id) return;
          STATE.simInlineNotice = updated.status === "RESUMING"
            ? { negId: updated.neg_id, text: "Decision saved — resuming negotiation…", kind: "info" }
            : null;
          renderV2Simulator(updated);
          if (!V2_STREAM_STOP_STATUSES.has(updated.status)) {
            startV2Stream(updated.neg_id);
          }
          refreshNotificationsBadge();
        } catch (e) {
          STATE.hilSubmitting = false;
          STATE.hilSubmittingNegId = null;
          STATE.hilSubmittingApprovalId = null;
          if (e.status === 403 || e.status === 409) {
            try {
              const latest = await api(`/api/v2/negotiations/${encodeURIComponent(view.neg_id)}`);
              if (STATE.currentNegId !== view.neg_id) return;
              const infoMsg = e.message || "This decision has already been processed. Showing the latest state.";
              STATE.simInlineNotice = { negId: view.neg_id, text: infoMsg, kind: "warn" };
              renderV2Simulator(latest);
              if (!V2_STREAM_STOP_STATUSES.has(latest.status)) {
                startV2Stream(latest.neg_id);
              }
              notify(infoMsg, "warn");
              refreshNotificationsBadge();
              return;
            } catch { /* fall through */ }
          }
          setHilBusy(false, e.message || "Could not process decision.", true);
          notify(e.message || "Could not process decision.", "error");
        }
      };

      if ($("hilRevealIncreaseBtn")) {
        $("hilRevealIncreaseBtn").onclick = () => {
          $("hilBudgetInputWrap")?.classList.remove("hidden");
          $("hilNewBudget")?.focus();
        };
      }
      if ($("hilRevealFloorBtn")) {
        $("hilRevealFloorBtn").onclick = () => {
          $("hilFloorInputWrap")?.classList.remove("hidden");
          $("hilNewFloor")?.focus();
        };
      }
      if ($("hilCancelAmtBtn")) {
        $("hilCancelAmtBtn").onclick = () => {
          $("hilBudgetInputWrap")?.classList.add("hidden");
          $("hilFloorInputWrap")?.classList.add("hidden");
        };
      }
      if ($("hilIncreaseBtn")) $("hilIncreaseBtn").onclick = () => sendHil("increase_budget", { new_amount: Number($("hilNewBudget").value) });
      if ($("hilScopeBtn")) $("hilScopeBtn").onclick = () => sendHil("adjust_scope");
      if ($("hilFloorBtn")) $("hilFloorBtn").onclick = () => sendHil("revise_floor", { new_amount: Number($("hilNewFloor").value) });
      if ($("hilKeepBtn")) $("hilKeepBtn").onclick = () => sendHil("keep_limit");
      if ($("hilWalkBtn")) $("hilWalkBtn").onclick = () => sendHil("walk_away");
    }

    if (isSubmittingThis) {
      hilBox.querySelectorAll("button, input").forEach((el) => { el.disabled = true; });
      const stEl = $("hilActionStatus");
      if (stEl) {
        stEl.textContent = "Processing your decision...";
        stEl.className = "sim-hil-status";
        stEl.classList.remove("hidden");
      }
    }
  } else {
    hilBox.dataset.approvalId = "";
    hilBox.dataset.negId = "";
    hilBox.innerHTML = "";
    hilBox.classList.add("hidden");
  }

  // Live activity line + subtle typing indicator (only when an AI turn is actively running)
  const isActivelyProcessing = !view.paused && ["CREATED", "VALIDATING", "RESUMING", "NEGOTIATING"].includes(view.status) && turnCtrlMode === "AI";
  if ($("simTypingDots")) $("simTypingDots").classList.toggle("hidden", !isActivelyProcessing);
  if ($("simLiveActivityText")) $("simLiveActivityText").textContent = humanActivityLine(view);

  // Live "How the negotiation is happening" breakdown + Merged Conversational Stream
  const msgs = view.messages || [];
  const liveHowEl = $("simLiveHowWrap");
  const liveHowKey = `${view.neg_id}:${turns.length}:${(view.activities || []).length}:${view.status}:${cCtrlMode}:${fCtrlMode}`;
  if (liveHowEl && liveHowKey !== STATE.simLastLiveHowKey) {
    STATE.simLastLiveHowKey = liveHowKey;
    const html = renderLiveHowHtml(view);
    liveHowEl.innerHTML = html;
    liveHowEl.classList.toggle("hidden", !html);
  }

  // Merged chronological stream of negotiation turns + conversational/system messages
  const chatKey = `${view.neg_id}:${turns.length}:${msgs.length}:${STATE.simChatExpanded ? 1 : 0}`;
  if (chatKey !== STATE.simLastChatKey && $("simChatStream")) {
    STATE.simLastChatKey = chatKey;
    const merged = [
      ...turns.map((t) => ({ kind: "turn", ts: t.created || 0, data: t })),
      ...msgs.filter((m) => m.msg_type !== "offer").map((m) => ({ kind: "msg", ts: m.created || 0, data: m })),
    ].sort((a, b) => a.ts - b.ts);
    if (!merged.length) {
      $("simChatStream").innerHTML = `<div class="hint" style="padding:8px 0;">Messages will appear here as the negotiation progresses.</div>`;
      $("simChatToggleWrap")?.classList.add("hidden");
    } else {
      const visibleItems = STATE.simChatExpanded ? merged : merged.slice(-5);
      $("simChatStream").innerHTML = visibleItems.map((it) =>
        it.kind === "turn" ? renderChatBubbleHtml(it.data, true) : renderHybridMsgItemHtml(it.data)
      ).join("");
      const hiddenCount = merged.length - visibleItems.length;
      if ($("simChatToggleWrap") && $("simExpandChatBtn")) {
        if (merged.length > 5) {
          $("simChatToggleWrap").classList.remove("hidden");
          $("simExpandChatBtn").textContent = STATE.simChatExpanded
            ? "Show latest messages"
            : `View full conversation (${hiddenCount} earlier)`;
          $("simExpandChatBtn").onclick = () => {
            STATE.simChatExpanded = !STATE.simChatExpanded;
            STATE.simLastChatKey = "";
            renderV2Simulator(view);
          };
        } else {
          $("simChatToggleWrap").classList.add("hidden");
        }
      }
    }
  }

  // Step 3: Proposal & Mutual Approval Result Screen
  if (isProposalStage && view.proposal) {
    if (view.project_id && (!STATE.simProjectSnapshot || STATE.simProjectSnapshot.id !== view.project_id)) {
      syncSimulatorProjectDetail(view.project_id, view.neg_id);
    }
    const pSnap = STATE.simProjectSnapshot;
    const pStatus = pSnap?.status || (
      view.status === "PROJECT_CONFIRMED" ? "project_confirmed" :
      view.status === "PAYMENT_PENDING" ? "payment_pending" :
      view.status === "SIGNED" ? "agreement_signed" :
      view.project_id ? "agreement_generated" : ""
    );
    const appr = view.approvals || {};
    const myApproved = Boolean(appr[view.viewer_role]);
    const bothApproved = Boolean((appr.client && appr.freelancer) || view.project_id);
    const isFl = view.viewer_role === "freelancer";
    const prop = view.proposal;
    const hasAlts = !isFl && Array.isArray(STATE.lastAlternatives) && STATE.lastAlternatives.length > 1;
    const resultKey = `${view.neg_id}:${view.status}:${prop.price}:${prop.units}:${prop.days}:${appr.client}:${appr.freelancer}:${view.project_id}:${pStatus}:${hasAlts}`;

    if (resultKey !== STATE.simLastResultKey) {
      STATE.simLastResultKey = resultKey;
      const firstFl = turns.find((t) => t.role === "freelancer");
      const origUnits = Number(firstFl?.scope_units || prop.units);
      const origDays = Number(firstFl?.delivery_days || prop.days);
      const listed = Number(view.listed_price || prop.price);
      const diff = listed - prop.price;
      const termsUnchanged = prop.units >= origUnits && prop.days <= origDays;

      const subPriceNote = isFl
        ? `Proposed project fee: ${inr(prop.price)}`
        : (diff > 0 && termsUnchanged
          ? `Original listing: ${inr(listed)} · ${inr(diff)} below the listed price`
          : `Original listing: ${inr(listed)}`);

      const bullets = buildFactualDealBullets(view);
      const checkSvg = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`;
      const clockSvg = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>`;

      let actionsHtml = "";
      let statusBanner = "";
      if (pStatus === "project_confirmed") {
        statusBanner = `<p class="hint" style="color:var(--won); margin:0 0 12px;">Your project is confirmed. Agreement signed and payment verified.</p>`;
        actionsHtml = `<button type="button" class="sim-btn-primary" id="simOpenProjBtn">View Confirmed Project →</button>`;
      } else if (pStatus === "agreement_signed" || pStatus === "payment_pending") {
        if (isFl) {
          statusBanner = `<p class="hint" style="color:var(--warn); margin:0 0 12px;">Both parties signed the agreement. Waiting for client payment.</p>`;
          actionsHtml = `<button type="button" class="sim-btn-ghost" id="simOpenProjBtn">View Agreement Status</button>`;
        } else {
          statusBanner = `<p class="hint" style="color:var(--won); margin:0 0 12px;">Agreement signed by both parties.</p>`;
          actionsHtml = `<button type="button" class="sim-btn-primary" id="simOpenProjBtn">Proceed to Payment →</button>`;
        }
      } else if (bothApproved && view.project_id) {
        statusBanner = `<p class="hint" style="color:var(--won); margin:0 0 12px;">Both parties have approved the deal.</p>`;
        actionsHtml = `<button type="button" class="sim-btn-primary" id="simOpenProjBtn">Review &amp; Sign Agreement →</button>`;
      } else if (myApproved) {
        statusBanner = `<p class="hint" style="margin:0 0 12px;">Your approval has been received. Waiting for the other participant.</p>`;
        actionsHtml = hasAlts ? `<button type="button" class="sim-btn-ghost" id="simAltsBtn">View Alternatives</button>` : "";
      } else {
        actionsHtml = `
          <button type="button" class="sim-btn-primary" id="simApproveDealBtn">${isFl ? "Approve Project" : "Approve Deal"}</button>
          <button type="button" class="sim-btn-ghost" style="border-color:rgba(248,113,113,0.35); color:var(--err);" id="simRejectDealBtn">Decline</button>
          ${hasAlts ? `<button type="button" class="sim-btn-ghost" id="simAltsBtn">View Alternatives</button>` : ""}
        `;
      }

      $("simProposalBox").innerHTML = `
        <div class="sim-result-card">
          <div class="sim-result-kicker">${checkSvg}<span>${esc(isFl ? "Your AI negotiated a project!" : "Your AI found a deal!")}</span></div>
          <div class="sim-result-price">${inr(prop.price)}</div>
          <div class="sim-result-meta">
            <span>${esc(subPriceNote)}</span>
            <span>·</span>
            <span>Project: <strong>${esc(view.service_title)}</strong></span>
            <span>·</span>
            <span>${isFl ? "Client" : "Freelancer"}: <strong>${esc(isFl ? view.client_name : view.freelancer_name)}</strong></span>
          </div>

          <div class="sim-terms-grid">
            <div class="sim-term-item">
              <span class="sim-term-label">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>
                ${isFl ? "Workload" : "Deliverables"}
              </span>
              <span class="sim-term-val">${prop.units} pages</span>
            </div>
            <div class="sim-term-item">
              <span class="sim-term-label">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                Delivery
              </span>
              <span class="sim-term-val">${prop.days} days</span>
            </div>
            <div class="sim-term-item">
              <span class="sim-term-label">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
                Revisions
              </span>
              <span class="sim-term-val">${prop.revisions} rounds</span>
            </div>
            <div class="sim-term-item">
              <span class="sim-term-label">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                Support
              </span>
              <span class="sim-term-val">${prop.support} days</span>
            </div>
          </div>

          <div class="sim-bullets-box">
            <h3>What did your AI negotiate?</h3>
            <ul>${bullets.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>
          </div>

          <div class="sim-fairness-card">${renderFairnessHtml(view)}</div>

          <div class="sim-approval-tracker">
            <div class="sim-approval-row">
              <span>Client</span>
              <span class="sim-approval-state ${appr.client || bothApproved ? "ok" : "wait"}">
                ${appr.client || bothApproved ? `${checkSvg} Approved` : `${clockSvg} Waiting for approval`}
              </span>
            </div>
            <div class="sim-approval-row">
              <span>Freelancer</span>
              <span class="sim-approval-state ${appr.freelancer || bothApproved ? "ok" : "wait"}">
                ${appr.freelancer || bothApproved ? `${checkSvg} Approved` : `${clockSvg} Waiting for approval`}
              </span>
            </div>
          </div>

          ${statusBanner}
          <div class="sim-result-actions">
            ${actionsHtml}
            <button type="button" class="sim-btn-ghost" id="simMsgOtherBtn">Message ${isFl ? "Client" : "Freelancer"}</button>
          </div>
        </div>
      `;

      if ($("simMsgOtherBtn")) {
        $("simMsgOtherBtn").onclick = () => openDirectChat({
          serviceId: view.service_id,
          projectId: view.project_id,
          negId: view.neg_id,
          targetUserId: isFl ? view.client_id : view.freelancer_id,
        });
      }
      if ($("simOpenProjBtn")) $("simOpenProjBtn").onclick = () => openProject(view.project_id);
      if ($("simAltsBtn")) $("simAltsBtn").onclick = () => renderOneToManyModal(STATE.lastAlternatives, view.neg_id);
      if ($("simApproveDealBtn")) {
        $("simApproveDealBtn").onclick = async () => {
          $("simApproveDealBtn").disabled = true;
          $("simApproveDealBtn").textContent = "Saving approval…";
          try {
            const updated = await api(`/api/v2/negotiations/${encodeURIComponent(view.neg_id)}/approve-deal`, { body: { approved: true } });
            STATE.simLastResultKey = "";
            renderV2Simulator(updated);
            if (updated.project_id) {
              notify("Both parties approved! Electronic agreement is ready.");
            } else {
              notify("Your approval is saved. Waiting for the other party to confirm.");
            }
          } catch (e) {
            STATE.simLastResultKey = "";
            renderV2Simulator(view);
            notify(e.message, "error");
          }
        };
      }
      if ($("simRejectDealBtn")) {
        $("simRejectDealBtn").onclick = async () => {
          $("simRejectDealBtn").disabled = true;
          try {
            const updated = await api(`/api/v2/negotiations/${encodeURIComponent(view.neg_id)}/approve-deal`, { body: { approved: false } });
            STATE.simLastResultKey = "";
            renderV2Simulator(updated);
          } catch (e) {
            STATE.simLastResultKey = "";
            renderV2Simulator(view);
            notify(e.message, "error");
          }
        };
      }
    }
  } else {
    STATE.simLastResultKey = "";
    if ($("simProposalBox")) $("simProposalBox").innerHTML = "";
  }

  // No-Deal / Cancelled Screen
  if (isNoDealStage && $("simNoDealBox")) {
    const isFl = view.viewer_role === "freelancer";
    const safeReasons = buildSafeNoDealReasons(view);
    $("simNoDealBox").innerHTML = `
      <div class="sim-nodeal-card">
        <h2>${view.status === "CANCELLED" ? "Negotiation stopped." : "We couldn't reach an agreement."}</h2>
        <p class="hint" style="margin:0 0 14px;">${view.status === "CANCELLED" ? "This negotiation was stopped before a proposal was finalized." : "The available offers did not satisfy your authorized requirements."}</p>
        <ul style="margin:0 0 20px; padding-left:18px; color:var(--muted); font-size:14px;">
          ${safeReasons.map((r) => `<li>${esc(r)}</li>`).join("")}
        </ul>
        <div class="sim-result-actions">
          ${isFl ? `
            <button type="button" class="sim-btn-primary" id="ndFlEditBtn">Adjust Agent Preferences</button>
            <button type="button" class="sim-btn-ghost" id="ndFlDashBtn">Back to Workspace</button>
          ` : `
            <button type="button" class="sim-btn-primary" id="ndModifyBtn">Modify Requirements</button>
            <button type="button" class="sim-btn-ghost" id="ndExploreBtn">Explore Other Freelancers</button>
          `}
          <button type="button" class="sim-btn-ghost" id="ndDetailsBtn">View Negotiation Details</button>
        </div>
      </div>
    `;
    if ($("ndModifyBtn")) $("ndModifyBtn").onclick = () => openRoleHome();
    if ($("ndExploreBtn")) {
      $("ndExploreBtn").onclick = () => {
        openRoleHome();
        setTimeout(() => {
          const det = $("browseDiscoveryBox");
          if (det) { det.open = true; det.scrollIntoView({ behavior: "smooth" }); }
        }, 80);
      };
    }
    if ($("ndFlEditBtn")) $("ndFlEditBtn").onclick = () => loadFreelancerDashboard({ editServiceId: view.service_id });
    if ($("ndFlDashBtn")) $("ndFlDashBtn").onclick = () => loadFreelancerDashboard();
    if ($("ndDetailsBtn")) {
      $("ndDetailsBtn").onclick = () => {
        const acc = $("accHowNegotiated");
        if (acc) { acc.open = true; acc.scrollIntoView({ behavior: "smooth" }); }
      };
    }
  } else if ($("simNoDealBox")) {
    $("simNoDealBox").innerHTML = "";
  }

  // Progressive Disclosure Accordions (preserve user-selected <details open> state!)
  const accKey = `${view.neg_id}:${view.status}:${turns.length}:${(view.activities || []).length}:${(view.guardrail_events || []).length}:${(view.human_history || []).length}:${Boolean(view.proposal)}:${Boolean(view.why_trunego)}`;
  if (accKey !== STATE.simLastAccKey) {
    STATE.simLastAccKey = accKey;

    if ($("simFairnessOverview")) $("simFairnessOverview").innerHTML = renderFairnessHtml(view);

    if ($("simRoundsTableWrap")) {
      $("simRoundsTableWrap").innerHTML = turns.length
        ? `<table class="sim-rounds-table">
            <thead><tr><th>Round</th><th>Agent</th><th>Offer</th><th>Package</th><th>Approach</th></tr></thead>
            <tbody>
              ${turns.map((t) => `
                <tr>
                  <td>${t.round}</td>
                  <td>${t.role === "client" ? "Client" : "Freelancer"}</td>
                  <td><strong>${inr(t.offer_price)}</strong></td>
                  <td>${t.scope_units}p · ${t.delivery_days}d</td>
                  <td>${esc(humanStrategyText(t.strategy))}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>`
        : `<p class="hint" style="margin:0;">No rounds recorded yet.</p>`;
    }

    if ($("simTimeline")) {
      $("simTimeline").innerHTML = turns.length
        ? turns.map((t) => renderChatBubbleHtml(t, true)).join("")
        : `<div class="hint">No conversation messages yet.</div>`;
    }

    const humanHist = view.human_history || [];
    if ($("simHumanInterventionsWrap") && $("simHumanInterventions")) {
      $("simHumanInterventionsWrap").classList.toggle("hidden", !humanHist.length);
      $("simHumanInterventions").innerHTML = humanHist.map((h) =>
        `<div>${esc(h.role === "client" ? "Client" : "Freelancer")} selected <strong>${esc(h.decision.replaceAll("_", " "))}</strong></div>`
      ).join("");
    }

    if ($("simTermsCompare")) {
      if (view.proposal) {
        $("simTermsCompare").innerHTML = `
          <div class="sim-tech-grid">
            <div class="sim-tech-item"><span>Listed price</span><strong>${inr(view.listed_price)}</strong></div>
            <div class="sim-tech-item"><span>Negotiated fee</span><strong>${inr(view.proposal.price)}</strong></div>
            <div class="sim-tech-item"><span>Final package</span><strong>${view.proposal.units} pages · ${view.proposal.days} days</strong></div>
            <div class="sim-tech-item"><span>Commitments</span><strong>${view.proposal.revisions} rev · ${view.proposal.support}d support</strong></div>
          </div>
        `;
      } else {
        $("simTermsCompare").innerHTML = `<p class="hint" style="margin:0;">Original vs final terms comparison will appear once a proposal is ready.</p>`;
      }
    }

    if ($("simWhyBox")) {
      if (view.why_trunego) {
        $("simWhyBox").classList.remove("hidden");
        $("simWhyBox").innerHTML = renderWhyTruNegoHtml(view.why_trunego, view.viewer_role);
      } else {
        $("simWhyBox").classList.add("hidden");
      }
    }

    if ($("simFairnessBox")) {
      $("simFairnessBox").innerHTML = renderFairnessHtml(view);
    }

    if ($("simEvidenceBtns")) {
      $("simEvidenceBtns").innerHTML = `
        <button type="button" class="sim-btn-ghost" id="simViewArtsBtn">View All 8 Artifacts</button>
        <a class="sim-btn-ghost" style="display:inline-flex; align-items:center;" href="/api/artifacts/${encodeURIComponent(view.neg_id)}/report.pdf" target="_blank">PDF Report</a>
        <a class="sim-btn-ghost" style="display:inline-flex; align-items:center;" href="/api/artifacts/${encodeURIComponent(view.neg_id)}/export.json" target="_blank">JSON</a>
        <a class="sim-btn-ghost" style="display:inline-flex; align-items:center;" href="/api/artifacts/${encodeURIComponent(view.neg_id)}/matrix.csv" target="_blank">CSV</a>
      `;
      $("simViewArtsBtn").onclick = () => openArtifactsModal(view.neg_id);
    }

    if ($("simTechMetaGrid")) {
      const elapsedS = view.fairness?.elapsed_ms ? `${(view.fairness.elapsed_ms / 1000).toFixed(2)}s` : "Live";
      $("simTechMetaGrid").innerHTML = `
        <div class="sim-tech-item"><span>Negotiation ID</span><strong>${esc(view.neg_id)}</strong></div>
        <div class="sim-tech-item"><span>Mode</span><strong>${esc(view.mode)}</strong></div>
        <div class="sim-tech-item"><span>Execution</span><strong>${esc(humanProviderLabel(view))} (${esc(view.provider_used)})</strong></div>
        <div class="sim-tech-item"><span>Duration</span><strong>${esc(elapsedS)}</strong></div>
      `;
    }

    if ($("simGuardrails")) {
      $("simGuardrails").innerHTML = (view.guardrail_events || []).length
        ? view.guardrail_events.map((g) => `<div class="badge warn">R${g.round} ${esc(g.role)}: ${esc(g.category)} — ${esc(g.safe_reason)}</div>`).join(" ")
        : "All published offers verified inside authorized owner limits; zero confidential leaks.";
    }

    if ($("simActivities")) {
      $("simActivities").innerHTML = (view.activities || []).slice().reverse().map((a) => `
        <div class="sim-act-item">
          <strong>${esc(a.label)}</strong>
          ${a.detail ? `<div class="hint">${esc(a.detail)}</div>` : ""}
        </div>
      `).join("") || `<div class="hint">Waiting for engine events...</div>`;
    }
  }
}

function renderOneToManyModal(comparison, recNegId) {
  showView("viewOneToMany");
  $("o2mHeader").innerHTML = `
    <h2 style="margin:0 0 6px;">Alternative Freelancer Proposals (${comparison.length})</h2>
    <p class="hint" style="margin:0;">Isolated bilateral negotiations run across eligible freelancers.</p>
  `;
  $("o2mWhyBox").innerHTML = "";
  $("o2mTableWrap").innerHTML = `
    <table class="o2m-table">
      <thead><tr><th>Service &amp; Freelancer</th><th>Initial Quote</th><th>Negotiated</th><th>Scope</th><th>Delivery</th><th>Status</th><th></th></tr></thead>
      <tbody>
        ${comparison.map((c) => `
          <tr class="${c.neg_id === recNegId ? "o2m-row-rec" : ""}">
            <td><strong>${esc(c.service_title)}</strong><div class="hint">by ${esc(c.freelancer_name)} ${c.neg_id === recNegId ? "· Recommended" : ""}</div></td>
            <td>${inr(c.initial_quote)}</td>
            <td><strong>${c.negotiated_price ? inr(c.negotiated_price) : "—"}</strong></td>
            <td>${c.scope_units ? `${c.scope_units} pages` : "—"}</td>
            <td>${c.delivery_days ? `${c.delivery_days}d` : "—"}</td>
            <td><span class="badge">${esc(humanStatusText(c.status, false, "client"))}</span></td>
            <td><button type="button" class="pill" data-open-sim="${esc(c.neg_id)}">Review</button></td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
  $("o2mTableWrap").querySelectorAll("[data-open-sim]").forEach((b) => {
    b.onclick = () => openV2Simulation(b.dataset.openSim);
  });
}

function startV2Stream(negId) {
  stopPolling();
  const gen = STATE.v2StreamGen;
  const terminal = (s) => V2_STREAM_STOP_STATUSES.has(s);
  if (window.EventSource) {
    const es = new EventSource(`/api/v2/negotiations/${encodeURIComponent(negId)}/events`);
    STATE.v2EventSource = es;
    es.onmessage = (ev) => {
      if (gen !== STATE.v2StreamGen || STATE.currentNegId !== negId) {
        es.close();
        return;
      }
      try {
        const view = JSON.parse(ev.data);
        if (view.neg_id !== negId || STATE.currentNegId !== negId) return;
        renderV2Simulator(view);
        refreshNotificationsBadge();
        if (terminal(view.status)) {
          es.close();
          if (STATE.v2EventSource === es) STATE.v2EventSource = null;
        }
      } catch { /* ignore */ }
    };
    es.onerror = () => {
      es.close();
      if (STATE.v2EventSource === es) STATE.v2EventSource = null;
      if (gen !== STATE.v2StreamGen || STATE.currentNegId !== negId) return;
      if (terminal(STATE.currentNegStatus)) return;
      if ($("viewSimulator")?.classList.contains("hidden")) return;
      STATE.v2ReconnectTimer = setTimeout(async () => {
        if (gen !== STATE.v2StreamGen || STATE.currentNegId !== negId || $("viewSimulator")?.classList.contains("hidden")) return;
        try {
          const fresh = await api(`/api/v2/negotiations/${encodeURIComponent(negId)}`);
          if (gen !== STATE.v2StreamGen || STATE.currentNegId !== negId) return;
          renderV2Simulator(fresh);
          if (!terminal(fresh.status)) startV2Stream(negId);
        } catch { /* ignore */ }
      }, 1200);
    };
  } else {
    STATE.v2PollTimer = setInterval(async () => {
      if (gen !== STATE.v2StreamGen || STATE.currentNegId !== negId) {
        stopPolling();
        return;
      }
      try {
        const view = await api(`/api/v2/negotiations/${encodeURIComponent(negId)}`);
        if (gen !== STATE.v2StreamGen || STATE.currentNegId !== negId) return;
        renderV2Simulator(view);
        if (terminal(view.status)) stopPolling();
      } catch { stopPolling(); }
    }, 900);
  }
}

async function openV2Simulation(negId) {
  STATE.currentNegId = negId;
  STATE.hilSubmitting = false;
  STATE.hilSubmittingNegId = null;
  STATE.hilSubmittingApprovalId = null;
  STATE.simInlineNotice = null;
  STATE.simChatExpanded = false;
  STATE.simLastChatKey = "";
  STATE.simLastResultKey = "";
  STATE.simLastAccKey = "";
  STATE.simProjectSnapshot = null;
  ["accHowNegotiated", "accWhyDeal", "accEvidence"].forEach((id) => {
    if ($(id)) $(id).open = false;
  });
  showView("viewSimulator");
  const view = await api(`/api/v2/negotiations/${encodeURIComponent(negId)}`);
  if (STATE.currentNegId !== negId) return;
  renderV2Simulator(view);
  if (!V2_STREAM_STOP_STATUSES.has(view.status)) {
    startV2Stream(negId);
  }
}

$("closeV2BriefDlg").onclick = () => $("v2BriefDialog").close();

$("nlExtractBtn").onclick = async () => {
  const txt = $("nlBriefInput").value.trim();
  if (!txt) return;
  $("nlBriefStatus").textContent = "Extracting structured requirements...";
  try {
    const { extracted, method, clarification_needed } = await api("/api/v2/brief/extract", { body: { text: txt, use_llm: true } });
    if (extracted.work_summary) $("c2Work").value = extracted.work_summary;
    if (extracted.max_budget) $("c2Budget").value = extracted.max_budget;
    if (extracted.max_days) $("c2Days").value = extracted.max_days;
    if (extracted.target_units) $("c2TargetUnits").value = extracted.target_units;
    if (extracted.min_units) $("c2MinUnits").value = extracted.min_units;
    if (extracted.mandatory_deliverables?.length) $("c2Mandatory").value = extracted.mandatory_deliverables.join(", ");
    $("c2Compromise").value = `Min ${extracted.min_units} pages · ${extracted.priority} priority`;
    $("nlBriefStatus").textContent = clarification_needed || `Extracted cleanly via ${method}. Review the 4 cards and click Negotiate for Me.`;
  } catch (e) {
    $("nlBriefStatus").textContent = e.message;
  }
};

$("v2StartBtn").onclick = async () => {
  $("v2BriefErr").textContent = "";
  const mandatory = $("c2Mandatory").value.split(",").map((s) => s.trim()).filter(Boolean);
  const payload = {
    work_summary: $("c2Work").value.trim() || "Custom freelance project",
    max_budget: Number($("c2Budget").value),
    max_days: Number($("c2Days").value || 14),
    target_units: Number($("c2TargetUnits").value || 10),
    min_units: Number($("c2MinUnits").value || 7),
    revisions: Number($("c2Revs").value || 2),
    support_days: Number($("c2Sup").value || 7),
    priority: $("c2Priority").value || "scope",
    mandatory_deliverables: mandatory,
    compromise_notes: $("c2Compromise").value.trim(),
    provider: $("c2Provider").value || "auto",
  };
  if (!payload.max_budget || payload.max_budget < 500) {
    $("v2BriefErr").textContent = "Enter your maximum budget (INR) before starting.";
    return;
  }
  try {
    $("v2BriefDialog").close();
    if (STATE.v2BriefMode === "one_to_many") {
      const res = await api("/api/v2/negotiations/one-to-many", { body: payload });
      showView("viewOneToMany");
      $("o2mHeader").innerHTML = `
        <h2 style="margin:0 0 6px;">One-to-Many Comparison (${esc(res.batch_id)})</h2>
        <p class="hint" style="margin:0;">Ran isolated autonomous negotiations across eligible services using your private limits.</p>
      `;
      $("o2mWhyBox").innerHTML = renderWhyTruNegoHtml(res.why_trunego);
      $("o2mTableWrap").innerHTML = `
        <table class="o2m-table">
          <thead><tr><th>Service &amp; Freelancer</th><th>Initial Quote</th><th>Negotiated</th><th>Scope</th><th>Delivery</th><th>Status</th><th></th></tr></thead>
          <tbody>
            ${res.comparison.map((c) => `
              <tr class="${c.neg_id === res.recommended_neg_id ? "o2m-row-rec" : ""}">
                <td><strong>${esc(c.service_title)}</strong><div class="hint">by ${esc(c.freelancer_name)} ${c.neg_id === res.recommended_neg_id ? "· Recommended" : ""}</div></td>
                <td>${inr(c.initial_quote)}</td>
                <td><strong>${c.negotiated_price ? inr(c.negotiated_price) : "—"}</strong></td>
                <td>${c.scope_units ? `${c.scope_units} pages` : "—"}</td>
                <td>${c.delivery_days ? `${c.delivery_days}d` : "—"}</td>
                <td><span class="badge">${esc(humanStatusText(c.status, false, "client"))}</span></td>
                <td><button type="button" class="pill" data-open-sim="${esc(c.neg_id)}">Inspect Live Run</button></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
      $("o2mTableWrap").querySelectorAll("[data-open-sim]").forEach((b) => {
        b.onclick = () => openV2Simulation(b.dataset.openSim);
      });
    } else {
      payload.service_id = STATE.v2BriefServiceId;
      const view = await api("/api/v2/negotiations", { body: payload });
      openV2Simulation(view.neg_id);
    }
  } catch (e) {
    $("v2BriefDialog").showModal();
    $("v2BriefErr").textContent = e.message;
  }
};

$("simBackBtn").onclick = () => (STATE.profile?.role === "freelancer" ? loadFreelancerDashboard() : loadClientDashboard());
$("o2mBackBtn").onclick = () => { showView("viewBrowse"); loadServices(); };
$("simPauseBtn").onclick = async () => {
  if (!STATE.currentNegId) return;
  const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/pause`, { method: "POST" });
  renderV2Simulator(view);
};
if ($("simInterveneBtn")) {
  $("simInterveneBtn").onclick = async () => {
    if (!STATE.currentNegId) return;
    const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/pause`, { method: "POST" });
    renderV2Simulator(view);
    const box = $("simInterveneBox");
    if (!box) return;
    const b = view.your_private_bounds || {};
    const isClient = view.viewer_role === "client";
    box.innerHTML = isClient ? `
      <h3 style="margin:0 0 6px;">Intervene &amp; Update Your AI Instructions (Client)</h3>
      <p class="hint" style="margin:0 0 10px;">Your private limits are never shared with the freelancer.</p>
      <div class="two-col">
        <div><label for="ivBudget">Maximum Budget (INR)</label><input id="ivBudget" type="number" min="500" value="${Number(b.max_budget || 25000)}"></div>
        <div><label for="ivDays">Max Delivery Days</label><input id="ivDays" type="number" min="1" max="365" value="${Number(b.max_days || 14)}"></div>
      </div>
      <div class="two-col">
        <div><label for="ivMinUnits">Min Acceptable Pages</label><input id="ivMinUnits" type="number" min="1" max="200" value="${Number(b.min_units || 7)}"></div>
        <div><label for="ivPriority">Priority</label>
          <select id="ivPriority">
            <option value="balanced" ${b.priority === "balanced" ? "selected" : ""}>Balanced outcome</option>
            <option value="price" ${b.priority === "price" ? "selected" : ""}>Lowest price</option>
            <option value="speed" ${b.priority === "speed" ? "selected" : ""}>Faster delivery</option>
            <option value="scope" ${b.priority === "scope" ? "selected" : ""}>Maximum scope</option>
          </select>
        </div>
      </div>
      <label for="ivText">Tell your AI what to do differently…</label>
      <input id="ivText" maxlength="300" value="${esc(b.human_instruction || "")}" placeholder="e.g. Do not increase my budget. Try reducing optional pages.">
      <div class="row" style="margin-top:10px;">
        <button type="button" class="pill primary" id="ivSaveResumeBtn">Save &amp; Resume AI</button>
        <button type="button" class="pill" id="ivSaveManualBtn">Save &amp; Continue Manually</button>
        <button type="button" class="pill" id="ivCancelBtn">Cancel Changes</button>
      </div>
      <p class="error" id="ivErr"></p>
    ` : `
      <h3 style="margin:0 0 6px;">Intervene &amp; Update Your AI Instructions (Freelancer)</h3>
      <p class="hint" style="margin:0 0 10px;">Your minimum acceptable fee remains private and guardrail-enforced.</p>
      <div class="two-col">
        <div><label for="ivQuote">Proposed Price (INR)</label><input id="ivQuote" type="number" min="500" value="${Number(b.quote || 25000)}"></div>
        <div><label for="ivFloor">Private Minimum Fee (INR)</label><input id="ivFloor" type="number" min="500" value="${Number(b.floor || 19000)}"></div>
      </div>
      <div class="two-col">
        <div><label for="ivFlDays">Minimum Delivery Days</label><input id="ivFlDays" type="number" min="1" max="365" value="${Number(b.min_days || 10)}"></div>
        <div><label for="ivFlSupport">Support Period (days)</label><input id="ivFlSupport" type="number" min="0" max="365" value="${Number(b.support || 14)}"></div>
      </div>
      <label for="ivText">Tell your AI what to do differently…</label>
      <input id="ivText" maxlength="300" value="${esc(b.human_instruction || "")}" placeholder="e.g. Offer longer delivery instead of reducing my fee.">
      <div class="row" style="margin-top:10px;">
        <button type="button" class="pill primary" id="ivSaveResumeBtn">Save &amp; Resume AI</button>
        <button type="button" class="pill" id="ivSaveManualBtn">Save &amp; Continue Manually</button>
        <button type="button" class="pill" id="ivCancelBtn">Cancel Changes</button>
      </div>
      <p class="error" id="ivErr"></p>
    `;
    box.classList.remove("hidden");
    $("ivCancelBtn").onclick = async () => {
      box.classList.add("hidden");
      const resView = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/resume`, { method: "POST" });
      renderV2Simulator(resView);
      startV2Stream(STATE.currentNegId);
    };
    const submitIntervene = async (resumeAi) => {
      $("ivErr").textContent = "";
      try {
        const body = isClient ? {
          max_budget: Number($("ivBudget").value),
          max_days: Number($("ivDays").value),
          min_units: Number($("ivMinUnits").value),
          priority: $("ivPriority").value,
          instruction_text: $("ivText").value,
          resume_ai: resumeAi,
        } : {
          quote: Number($("ivQuote").value),
          floor: Number($("ivFloor").value),
          days: Number($("ivFlDays").value),
          support: Number($("ivFlSupport").value),
          instruction_text: $("ivText").value,
          resume_ai: resumeAi,
        };
        const updated = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/intervene`, { body });
        box.classList.add("hidden");
        STATE.simLastLiveHowKey = "";
        renderV2Simulator(updated);
        startV2Stream(STATE.currentNegId);
        notify(resumeAi ? "Updated instructions saved & AI resumed." : "Instructions saved; continuing manually.");
      } catch (e) {
        $("ivErr").textContent = e.message;
      }
    };
    $("ivSaveResumeBtn").onclick = () => submitIntervene(true);
    $("ivSaveManualBtn").onclick = () => submitIntervene(false);
  };
}

let _takingControlLock = false;
async function triggerTakeControl() {
  if (!STATE.currentNegId || _takingControlLock) return;
  const v = STATE.simLastView;
  if (!v) return;
  const myRole = v.viewer_role || "client";
  const myMode = myRole === "client" ? v.client_control_mode : v.freelancer_control_mode;
  if (myMode === "HUMAN" || V2_TERMINAL_STATUSES.has(v.status) || ["PROPOSAL_READY", "APPROVED", "AGREEMENT_GENERATED", "SIGNED", "PAYMENT_PENDING", "PROJECT_CONFIRMED", "WAITING_FOR_CLIENT", "WAITING_FOR_FREELANCER"].includes(v.status)) {
    return;
  }
  _takingControlLock = true;
  try {
    const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/take-control`, { method: "POST" });
    STATE.simLastLiveHowKey = "";
    STATE.simLastChatKey = "";
    renderV2Simulator(view);
    notify("You are now negotiating manually. Your AI is paused.");
    $("simManualMsgInput")?.focus();
  } catch (e) {
    notify(e.message || "Could not take manual control.", "warn");
  } finally {
    _takingControlLock = false;
  }
}

if ($("simTakeControlBtn")) $("simTakeControlBtn").onclick = triggerTakeControl;
if ($("simDockTakeControlBtn")) $("simDockTakeControlBtn").onclick = triggerTakeControl;
if ($("simDockEditInstBtn")) $("simDockEditInstBtn").onclick = () => $("simInterveneBtn")?.click();
if ($("simDockMsgOtherBtn")) {
  $("simDockMsgOtherBtn").onclick = () => {
    const v = STATE.simLastView;
    if (!v) return;
    openDirectChat({ serviceId: v.service_id, projectId: v.project_id, negId: v.neg_id });
  };
}

if ($("simHandBackBtn")) {
  $("simHandBackBtn").onclick = async () => {
    if (!STATE.currentNegId) return;
    $("simHandBackBtn").disabled = true;
    try {
      const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/hand-back`, { body: { sync: false } });
      $("simOfferBuilder")?.classList.add("hidden");
      STATE.simLastLiveHowKey = "";
      STATE.simLastChatKey = "";
      renderV2Simulator(view);
      startV2Stream(STATE.currentNegId);
      notify("Your AI agent has resumed negotiation.");
    } catch (e) {
      notify(e.message || "Could not hand back to AI.", "warn");
    } finally {
      $("simHandBackBtn").disabled = false;
    }
  };
}

if ($("simMakeOfferBtn")) {
  $("simMakeOfferBtn").onclick = () => {
    const b = $("simOfferBuilder");
    if (!b) return;
    const isOpening = b.classList.contains("hidden");
    b.classList.toggle("hidden");
    if (isOpening && STATE.simLastView) {
      const v = STATE.simLastView;
      const off = v.latest_offer || {};
      if ($("moPrice")) $("moPrice").value = off.price || v.listed_price || 22000;
      if ($("moDays")) $("moDays").value = off.days || 14;
      if ($("moUnits")) $("moUnits").value = off.units || 10;
      if ($("moRevs")) $("moRevs").value = off.revisions ?? 2;
      if ($("moSupport")) $("moSupport").value = off.support ?? 14;
      if ($("moScopeNote")) $("moScopeNote").value = off.scope_note || v.service_title || "";
      if ($("moErr")) $("moErr").textContent = "";
      $("moPrice")?.focus();
    }
  };
}
if ($("moCancelOfferBtn")) {
  $("moCancelOfferBtn").onclick = () => $("simOfferBuilder")?.classList.add("hidden");
}

if ($("moSendOfferBtn")) {
  $("moSendOfferBtn").onclick = async () => {
    if (!STATE.currentNegId) return;
    $("moErr").textContent = "";
    $("moSendOfferBtn").disabled = true;
    try {
      const cid = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/manual-offer`, {
        body: {
          offer_price: Number($("moPrice").value),
          delivery_days: Number($("moDays").value),
          scope_units: Number($("moUnits").value),
          revisions: Number($("moRevs").value),
          support_days: Number($("moSupport").value),
          scope_note: $("moScopeNote").value,
          conditions: $("moConditions").value,
          message: $("moMessage").value,
          client_msg_id: cid,
          sync: false,
        },
      });
      $("simOfferBuilder")?.classList.add("hidden");
      if ($("moMessage")) $("moMessage").value = "";
      STATE.simLastLiveHowKey = "";
      STATE.simLastChatKey = "";
      renderV2Simulator(view);
      startV2Stream(STATE.currentNegId);
      notify("Counteroffer submitted.");
    } catch (e) {
      $("moErr").textContent = e.message;
    } finally {
      $("moSendOfferBtn").disabled = false;
    }
  };
}

if ($("simManualMsgInput")) {
  $("simManualMsgInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("simManualMsgForm")?.requestSubmit();
    }
  });
}
if ($("simManualMsgForm")) {
  $("simManualMsgForm").onsubmit = async (e) => {
    e.preventDefault();
    if (!STATE.currentNegId) return;
    const txt = ($("simManualMsgInput")?.value || "").trim();
    if (!txt) return;
    $("simManualErr").textContent = "";
    $("simManualSendBtn").disabled = true;
    try {
      const cid = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/manual-message`, {
        body: { message: txt, client_msg_id: cid },
      });
      $("simManualMsgInput").value = "";
      STATE.simLastChatKey = "";
      renderV2Simulator(view);
    } catch (err) {
      $("simManualErr").textContent = err.message;
    } finally {
      $("simManualSendBtn").disabled = false;
    }
  };
}

if ($("simAcceptOfferBtn")) {
  $("simAcceptOfferBtn").onclick = async () => {
    if (!STATE.currentNegId || !STATE.simLastView) return;
    $("simManualErr").textContent = "";
    $("simAcceptOfferBtn").disabled = true;
    try {
      const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/accept-offer`, {
        body: { offer_version: STATE.simLastView.offer_version },
      });
      STATE.simLastLiveHowKey = "";
      STATE.simLastChatKey = "";
      renderV2Simulator(view);
      notify("Offer accepted! Proposal is ready for approval.");
    } catch (e) {
      $("simManualErr").textContent = e.message;
      try {
        const fresh = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}`);
        renderV2Simulator(fresh);
      } catch { /* ignore */ }
    } finally {
      $("simAcceptOfferBtn").disabled = false;
    }
  };
}

if ($("simWalkAwayBtn")) {
  $("simWalkAwayBtn").onclick = async () => {
    if (!STATE.currentNegId) return;
    try {
      const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/walk-away`, { body: {} });
      renderV2Simulator(view);
    } catch (e) {
      $("simManualErr").textContent = e.message;
    }
  };
}

// Escape -> Take Control (only when simulator active, AI mode, no dialog/dropdown/input focused, no IME)
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.isComposing) return;
  const simEl = $("viewSimulator");
  if (!simEl || simEl.classList.contains("hidden")) return;
  if (document.querySelector("dialog[open], details[open].nav-more")) return;
  const ae = document.activeElement;
  if (ae && ["INPUT", "TEXTAREA", "SELECT"].includes(ae.tagName)) return;
  const v = STATE.simLastView;
  if (!v) return;
  const myRole = v.viewer_role || "client";
  const myMode = myRole === "client" ? v.client_control_mode : v.freelancer_control_mode;
  if (myMode === "AI" && !V2_TERMINAL_STATUSES.has(v.status) && !["PROPOSAL_READY", "APPROVED", "AGREEMENT_GENERATED", "SIGNED", "PAYMENT_PENDING", "PROJECT_CONFIRMED", "WAITING_FOR_CLIENT", "WAITING_FOR_FREELANCER"].includes(v.status)) {
    e.preventDefault();
    triggerTakeControl();
  }
});
$("simResumeBtn").onclick = async () => {
  if (!STATE.currentNegId) return;
  const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/resume`, { method: "POST" });
  renderV2Simulator(view);
  startV2Stream(STATE.currentNegId);
};
$("simStopBtn").onclick = async () => {
  if (!STATE.currentNegId) return;
  const view = await api(`/api/v2/negotiations/${encodeURIComponent(STATE.currentNegId)}/cancel`, { method: "POST" });
  renderV2Simulator(view);
};

async function loadNotifications() {
  if (!STATE.user) return openAuth(false);
  showView("viewNotifications");
  const [data, pers] = await Promise.all([
    api("/api/v2/negotiations"),
    api("/api/notifications").catch(() => ({ notifications: [] })),
  ]);
  const liveNotifs = (data.notifications || []).map((n) => ({
    label: n.text,
    btnText: "Open Simulator",
    targetType: "negotiation",
    targetId: n.neg_id,
    unread: true,
  }));
  const persNotifs = (pers.notifications || []).map((n) => ({
    id: n.id,
    label: `${n.title}: ${n.body}`,
    btnText: n.target_type === "conversation" ? "Open Chat" : (n.target_type === "project" ? "Open Agreement" : "Open Simulator"),
    targetType: n.target_type,
    targetId: n.target_id,
    unread: !n.read_at,
  }));
  const all = [...persNotifs, ...liveNotifs];
  $("notifsList").innerHTML = all.length
    ? all.map((n, idx) => `
      <div class="panel row" style="justify-content:space-between; ${n.unread ? "border-color:rgba(147,197,253,0.45);" : ""}">
        <span>${n.unread ? `<span class="badge warn" style="margin-right:6px;">New</span>` : ""}${esc(n.label)}</span>
        <button type="button" class="pill primary" data-notif-idx="${idx}">${esc(n.btnText)}</button>
      </div>
    `).join("")
    : `<p class="hint">No pending alerts right now.</p>`;
  $("notifsList").querySelectorAll("[data-notif-idx]").forEach((b) => {
    const item = all[Number(b.dataset.notifIdx)];
    b.onclick = async () => {
      if (item.id) {
        await api("/api/notifications/read", { body: { notification_id: item.id } }).catch(() => {});
        refreshNotificationsBadge();
      }
      if (item.targetType === "conversation") return openDirectChat({ convId: Number(item.targetId) });
      if (item.targetType === "project") return openProject(Number(item.targetId));
      if (item.targetType === "negotiation") return openV2Simulation(item.targetId);
    };
  });
}

// ------------------------------------------------------------ Project Workspace ---
const LIFECYCLE_STEPS = [
  ["negotiation_initiated", "1. Negotiation"],
  ["negotiation_completed", "2. Deal Summary"],
  ["agreement_generated", "3. E-Agreement"],
  ["agreement_signed", "4. Signed"],
  ["payment_pending", "5. Payment"],
  ["project_confirmed", "6. Confirmed"],
];

function renderStepper(status) {
  const order = ["negotiation_initiated", "negotiation_completed", "deal_approved", "agreement_generated", "agreement_signed", "payment_pending", "payment_verified", "project_confirmed"];
  const idx = order.indexOf(status);
  $("projectStepper").innerHTML = LIFECYCLE_STEPS.map(([key, label]) => {
    const sIdx = order.indexOf(key);
    const cls = status === key ? "current" : (idx > sIdx ? "done" : "");
    return `<span class="step ${cls}">${esc(label)}</span>`;
  }).join("") + `<span class="badge ${status.includes("failed") || status.includes("rejected") || status.includes("cancelled") ? "err" : "ok"}">${esc(status)}</span>`;
}

async function openProject(projectId) {
  try {
    const { project: p } = await api(`/api/marketplace/projects/${projectId}`);
    STATE.currentProject = p;
    showView("viewProject");
    renderProject(p);
  } catch (e) {
    notify(e.message, "error");
  }
}

function renderProject(p) {
  renderStepper(p.status);
  const inviteUrl = `${location.origin}/marketplace?project=${p.id}`;
  $("projectHeader").innerHTML = `
    <div class="row" style="justify-content: space-between;">
      <div>
        <h2 style="margin:0;">${esc(p.title)}</h2>
        <p class="hint" style="margin:4px 0 0;">Client: <strong>${esc(p.client_name)}</strong> · Freelancer: <strong>${esc(p.freelancer_name)}</strong> · Room: <code>${esc(p.room_code)}</code></p>
      </div>
      <div class="row">
        <button type="button" class="pill" id="viewProjArtifacts">View Artifacts</button>
        <span class="badge">${esc(p.your_role.toUpperCase())}</span>
      </div>
    </div>
  `;
  $("viewProjArtifacts").onclick = () => openArtifactsModal(`TW-PROJ-${p.id}`);

  $("inviteLine").innerHTML = p.your_role === "client"
    ? `Share this link with the freelancer to join &amp; negotiate: <code>${esc(inviteUrl)}</code>`
    : `You are invited as the Freelancer. Join the room to submit your private minimum rate &amp; terms.`;

  const inNeg = p.status === "negotiation_initiated";
  $("negSection").classList.toggle("hidden", !inNeg);
  if (inNeg) {
    $("bLimitLabel").textContent = p.your_role === "client"
      ? "Your Secret Max Budget (INR) — never shared"
      : "Your Secret Minimum Rate (INR) — never shared";
    const needsJoin = p.your_role === "freelancer" && !p.your_room_token;
    $("joinBox").classList.toggle("hidden", !needsJoin);
    $("briefForm").classList.toggle("hidden", needsJoin || !p.your_room_token);
    $("readyBtn").disabled = false;
    $("readyBtn").textContent = "Submit Private Brief & Ready";
    if (p.your_room_token) startRoomPoll(p);
  } else {
    stopPolling();
  }

  renderDealSection(p);
  renderAgreementSection(p);
  renderPaymentSection(p);
  startProjectStatusPoll(p);
}

function _projSig(p) {
  return [
    p.status,
    p.client_deal_approved,
    p.freelancer_deal_approved,
    p.agreement?.version,
    p.agreement?.status,
    p.agreement?.client_approved,
    p.agreement?.freelancer_approved,
    p.agreement?.signatures?.length || 0,
    p.last_accepted_agreement?.version,
    p.payment?.status,
    (p.payment_history || []).length,
  ].join("|");
}

function startProjectStatusPoll(p) {
  if (STATE.projPollTimer) {
    clearInterval(STATE.projPollTimer);
    STATE.projPollTimer = null;
  }
  const terminal = ["project_confirmed", "negotiation_failed", "agreement_rejected"];
  if (!p || p.status === "negotiation_initiated" || terminal.includes(p.status)) return;
  const projectId = p.id;
  const prevSig = _projSig(p);
  STATE.projPollTimer = setInterval(async () => {
    if (!STATE.currentProject || STATE.currentProject.id !== projectId || $("viewProject").classList.contains("hidden")) {
      clearInterval(STATE.projPollTimer);
      STATE.projPollTimer = null;
      return;
    }
    try {
      const { project: fresh } = await api(`/api/marketplace/projects/${projectId}`);
      if (_projSig(fresh) !== prevSig) {
        STATE.currentProject = fresh;
        renderProject(fresh);
        if (fresh.status === "agreement_generated") notify("Both approved! Electronic Agreement is ready.");
        else if (fresh.status === "agreement_signed") notify("Both signed! Ready for Razorpay sandbox payment.");
        else if (fresh.status === "project_confirmed") notify("Payment verified! Project is confirmed.");
      }
    } catch {
      clearInterval(STATE.projPollTimer);
      STATE.projPollTimer = null;
    }
  }, 2500);
}

$("joinNegBtn").onclick = async () => {
  const p = STATE.currentProject;
  if (!p) return;
  try {
    const res = await api(`/api/marketplace/projects/${p.id}/join-negotiation`, { method: "POST" });
    STATE.currentProject = res.project;
    renderProject(res.project);
    notify("Joined negotiation room as Freelancer.");
  } catch (e) {
    $("negErr").textContent = e.message;
  }
};

function autofillBrief(role) {
  const isClient = role === "client";
  const defaults = isClient
    ? {
        bMode: "ai",
        bPersona: "friendly",
        bLimit: "26000",
        bOpening: "20000",
        bTarget: "23000",
        bScope: "Full responsive web app + deployment",
        bScopePrio: "must",
        bDeadline: "10 days",
        bDeadlinePrio: "important",
        bRevisions: "3 revision rounds",
        bRevisionsPrio: "flexible",
        bPayTerms: "100% upon mutual agreement",
        bPayTermsPrio: "important",
        bSupport: "14 days post-delivery",
        bSupportPrio: "flexible",
        bMaxDays: "12",
        bMinRevs: "2",
        bMinSup: "7",
      }
    : {
        bMode: "ai",
        bPersona: "friendly",
        bLimit: "22000",
        bOpening: "25000",
        bTarget: "24500",
        bScope: "Full responsive web app + deployment",
        bScopePrio: "must",
        bDeadline: "10 days",
        bDeadlinePrio: "important",
        bRevisions: "3 revision rounds",
        bRevisionsPrio: "flexible",
        bPayTerms: "100% upon mutual agreement",
        bPayTermsPrio: "important",
        bSupport: "14 days post-delivery",
        bSupportPrio: "flexible",
        bMaxDays: "",
        bMinRevs: "",
        bMinSup: "",
      };
  Object.entries(defaults).forEach(([id, val]) => {
    const el = $(id);
    if (!el) return;
    if (el.tagName === "SELECT" || !el.value) el.value = val;
  });
}

$("briefForm").addEventListener("keydown", (e) => {
  if (e.key === "Tab" && STATE.currentProject) {
    autofillBrief(STATE.currentProject.your_role);
  }
});

$("serviceForm").addEventListener("keydown", (e) => {
  if (e.key !== "Tab") return;
  if (e.target === $("flNlInput") && !$("flNlInput").value.trim()) {
    e.preventDefault();
    $("flNlInput").value = "I build e-commerce websites for ₹25,000. My minimum acceptable fee is ₹19,000, and I deliver within 10 days.";
    autoExtractFreelancerNl();
    return;
  }
  const svcDefaults = {
    sTitle: "E-Commerce Websites",
    sCat: "web-dev",
    sPrice: "25000",
    sFloor: "19000",
    sDays: "10",
    sUnits: "10",
    sRevs: "2",
    sSup: "14",
    sCredit: "1000",
    sExtension: "500",
    sCapacity: "2",
    sPayPref: "50% upfront, 50% on delivery",
    sDesc: "Production-ready responsive e-commerce website with payment integration and tests.",
    pHeadline: "Full-Stack Python & React Developer",
    pSkills: "React, FastAPI, SQLite, UI/UX",
    pRate: "1500",
    pBio: "Full-stack engineer specializing in AI-powered web apps, APIs, and responsive UI.",
  };
  Object.entries(svcDefaults).forEach(([id, val]) => {
    const el = $(id);
    if (el && !el.value) el.value = val;
  });
});

if ($("v2BriefDialog")) {
  $("v2BriefDialog").addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    if (e.target === $("nlBriefInput") && !$("nlBriefInput").value.trim()) {
      e.preventDefault();
      $("nlBriefInput").value = "I need a 10-page website under ₹21,000 in 14 days, 7 pages ok, payment gateway compulsory";
      $("nlExtractBtn")?.click();
      return;
    }
    const v2Defaults = {
      c2Work: "Responsive e-commerce website",
      c2Budget: "21000",
      c2Days: "14",
      c2Compromise: "Minimum 7 pages acceptable, flexible deadline",
      c2TargetUnits: "10",
      c2MinUnits: "7",
      c2Revs: "2",
      c2Sup: "7",
      c2Mandatory: "Payment integration, deployment",
    };
    Object.entries(v2Defaults).forEach(([id, val]) => {
      const el = $(id);
      if (el && !el.value) el.value = val;
    });
  });
}

$("briefForm").onsubmit = async (e) => {
  e.preventDefault();
  $("negErr").textContent = "";
  let p = STATE.currentProject;
  if (!p) {
    const pid = new URLSearchParams(location.search).get("project");
    if (pid) {
      try {
        const res = await api(`/api/marketplace/projects/${Number(pid)}`);
        p = STATE.currentProject = res.project;
      } catch (err) {
        $("negErr").textContent = err.message;
        return;
      }
    }
  }
  if (!p || !p.room_code || !p.your_room_token) {
    $("negErr").textContent = "Project room is not ready yet. Please refresh or join the negotiation first.";
    return;
  }
  const terms = {};
  if ($("bScope").value.trim()) terms["Scope"] = { want: $("bScope").value.trim(), priority: $("bScopePrio").value };
  if ($("bDeadline").value.trim()) terms["Delivery deadline"] = { want: $("bDeadline").value.trim(), priority: $("bDeadlinePrio").value };
  if ($("bRevisions").value.trim()) terms["Revisions"] = { want: $("bRevisions").value.trim(), priority: $("bRevisionsPrio").value };
  if ($("bPayTerms").value.trim()) terms["Payment terms"] = { want: $("bPayTerms").value.trim(), priority: $("bPayTermsPrio").value };
  if ($("bSupport").value.trim()) terms["Support period"] = { want: $("bSupport").value.trim(), priority: $("bSupportPrio").value };

  const brief = {
    opening: $("bOpening").value ? Number($("bOpening").value) : null,
    target: $("bTarget").value ? Number($("bTarget").value) : null,
    terms,
  };
  if ($("bMaxDays").value) brief.max_delivery_days = Number($("bMaxDays").value);
  if ($("bMinRevs").value !== "") brief.min_revisions = Number($("bMinRevs").value);
  if ($("bMinSup").value !== "") brief.min_support_days = Number($("bMinSup").value);

  try {
    await api(`/api/rooms/${p.room_code}/setup`, {
      headers: { "X-Player-Token": p.your_room_token },
      body: {
        mode: $("bMode").value,
        limit: Number($("bLimit").value),
        persona: $("bPersona").value,
        ready: true,
        brief,
      },
    });
    $("readyBtn").disabled = true;
    $("readyBtn").textContent = "Private Brief Submitted ✓";
    notify("Private requirements & constraints saved. Waiting for arena...");
    startRoomPoll(p);
  } catch (err) {
    $("negErr").textContent = err.message;
  }
};

function startRoomPoll(p) {
  stopPolling();
  const projectId = p.id;
  const roomCode = p.room_code;
  const roomToken = p.your_room_token;
  if (!roomCode || !roomToken) return;
  let finishing = false;

  const finalizeSync = async () => {
    const synced = await api(`/api/marketplace/projects/${projectId}/sync`, { method: "POST" });
    if (STATE.currentProject && STATE.currentProject.id === projectId) {
      STATE.currentProject = synced.project;
      renderProject(synced.project);
      notify(synced.project.negotiation_outcome === "deal"
        ? "Negotiation succeeded! Review the Deal Summary & approve."
        : "Negotiation ended without a deal.");
    }
  };

  const poll = async () => {
    if (!STATE.currentProject || STATE.currentProject.id !== projectId) {
      stopPolling();
      return;
    }
    try {
      const v = await api(`/api/rooms/${roomCode}?since=0`, {
        headers: { "X-Player-Token": roomToken },
      });
      if (!STATE.currentProject || STATE.currentProject.id !== projectId) return;
      $("roomStatusBadge").textContent = v.status;
      const events = v.events || [];
      const turns = events.filter((e) => e.type === "turn").map((e) => e.entry);
      const repEv = events.find((e) => e.type === "report");
      const maxR = v.max_rounds || 6;
      const curR = turns.length ? turns[turns.length - 1].round : 0;
      $("roundProgress").textContent = `Round ${curR} / ${maxR}`;
      if ($("agentStatusBadge")) {
        $("agentStatusBadge").textContent = v.busy ? "Negotiating..." : (v.status === "finished" ? "Completed" : "Waiting");
      }
      $("strategyNote").textContent = v.busy
        ? "Agents are evaluating opponent offers and owner constraints..."
        : turns.length
          ? `Last move: ${turns[turns.length - 1].role === "buyer" ? "Client AI Agent" : "Freelancer AI Agent"} (${turns[turns.length - 1].action}). Hard constraints & limits protected.`
          : "Waiting for both parties to submit their private requirements...";

      renderChat(events);
      $("humanMoveBox").classList.toggle("hidden", !v.your_turn);

      if ((v.status === "finished" || v.status === "error") && !finishing) {
        finishing = true;
        stopPolling();
        await finalizeSync();
      }
    } catch {
      stopPolling();
    }
  };
  poll();
  STATE.pollTimer = setInterval(poll, 1400);
}

function renderChat(events) {
  const html = events.map((ev) => {
    if (ev.type === "turn") {
      const t = ev.entry;
      return `<div class="msg ${esc(t.role)}"><strong>R${t.round} ${esc(t.role === "buyer" ? "Client" : "Freelancer")}</strong> (${esc(t.action)} ${t.offer ? inr(t.offer) : ""})<br>${esc(t.message)}</div>`;
    }
    if (ev.type === "blocked") {
      return `<div class="msg sys">🛡️ Guardrail blocked draft #${ev.attempt}: ${esc((ev.violations || []).join(", "))}</div>`;
    }
    if (ev.type === "report") {
      return `<div class="msg sys">📊 Negotiation finished: ${esc(ev.report?.outcome)}</div>`;
    }
    return "";
  }).join("");
  $("negChat").innerHTML = html || `<p class="hint">Waiting for both parties to submit their private requirements...</p>`;
  $("negChat").scrollTop = $("negChat").scrollHeight;
}

$("hmSendOffer").onclick = async () => {
  const p = STATE.currentProject;
  try {
    await api(`/api/rooms/${p.room_code}/move`, {
      headers: { "X-Player-Token": p.your_room_token },
      body: { action: "offer", offer: Number($("hmOffer").value), message: $("hmMsg").value.trim() || "Here is my offer." },
    });
    $("hmMsg").value = "";
  } catch (e) { $("negErr").textContent = e.message; }
};

$("hmAccept").onclick = async () => {
  const p = STATE.currentProject;
  try {
    await api(`/api/rooms/${p.room_code}/move`, {
      headers: { "X-Player-Token": p.your_room_token },
      body: { action: "accept", message: "I accept this offer." },
    });
  } catch (e) { $("negErr").textContent = e.message; }
};

function renderDealSection(p) {
  const show = p.status !== "negotiation_initiated";
  $("dealSection").classList.toggle("hidden", !show);
  if (!show) return;

  const f = p.fairness_summary || {};
  const termsRows = Object.entries(p.agreed_terms || {}).map(([k, v]) => `<li><strong>${esc(k)}:</strong> ${esc(v)}</li>`).join("");
  const canApprove = p.status === "negotiation_completed";
  $("dealSection").innerHTML = `
    <h3>Deal Summary &amp; TruNego Fairness Report</h3>
    <p><strong>Outcome:</strong> ${esc(p.negotiation_outcome || p.status)} · <strong>Agreed Price:</strong> ${inr(p.agreed_price)} · <strong>Balance:</strong> ${esc(f.fairness_band || "N/A")} · <strong>Rounds:</strong> ${f.rounds_used ?? "—"}</p>
    <p class="hint">${esc(f.summary || "")}</p>
    <p class="hint"><em>${esc(f.note || "")}</em></p>
    ${termsRows ? `<ul>${termsRows}</ul>` : ""}
    <div class="row">
      <span class="badge ${p.client_deal_approved ? "ok" : ""}">Client: ${p.client_deal_approved ? "Approved ✓" : "Pending"}</span>
      <span class="badge ${p.freelancer_deal_approved ? "ok" : ""}">Freelancer: ${p.freelancer_deal_approved ? "Approved ✓" : "Pending"}</span>
    </div>
    ${canApprove ? `
      <div class="row" style="margin-top: 12px;">
        <button type="button" class="pill ok" id="approveDealBtn">Approve Final Deal</button>
        <button type="button" class="pill danger" id="rejectDealBtn">Reject Deal</button>
      </div>` : ""}
  `;
  if (canApprove) {
    $("approveDealBtn").onclick = async () => {
      const r = await api(`/api/marketplace/projects/${p.id}/approve-deal`, { body: { approved: true } });
      STATE.currentProject = r.project;
      renderProject(r.project);
      notify(r.project.status === "agreement_generated"
        ? "Both approved! Electronic Agreement v1 generated."
        : "Deal approved. Waiting for the other party.");
    };
    $("rejectDealBtn").onclick = async () => {
      const r = await api(`/api/marketplace/projects/${p.id}/approve-deal`, { body: { approved: false } });
      STATE.currentProject = r.project;
      renderProject(r.project);
    };
  }
}

function renderAgreementSection(p) {
  const agr = p.agreement;
  $("agreementSection").classList.toggle("hidden", !agr);
  if (!agr) return;

  const wasHistoryOpen = Boolean($("accAgrHistory")?.open);
  const wasTechOpen = Boolean($("accAgrTech")?.open);

  const c = agr.content;
  const myRole = p.your_role;
  const isPaid = ["payment_verified", "project_confirmed"].includes(p.status);
  const myApproved = myRole === "client" ? agr.client_approved !== false : agr.freelancer_approved !== false;
  const bothApproved = (agr.client_approved !== false) && (agr.freelancer_approved !== false);
  const alreadySigned = agr.signatures.some((s) => s.user_id === STATE.user?.id);
  const diffs = Array.isArray(agr.diff) ? agr.diff : [];
  const resp = c.responsibilities || {};
  const customClauses = Array.isArray(c.custom_clauses) ? c.custom_clauses.filter((x) => String(x || "").trim()) : [];
  const lastAccepted = p.last_accepted_agreement || null;
  const paymentHist = Array.isArray(p.payment_history) ? p.payment_history : [];

  const statusBadge =
    agr.status === "signed" ? { cls: "ok", text: "Signed by both parties" } :
    agr.status === "pending_approval" ? { cls: "warn", text: "Revision awaiting approval" } :
    agr.status === "rejected" ? { cls: "err", text: "Proposed revision declined" } :
    { cls: "warn", text: "Ready to approve & sign" };

  const editBaseContent = (agr.status === "rejected" && lastAccepted?.content) ? lastAccepted.content : c;
  const editBaseResp = editBaseContent.responsibilities || {};
  const editBaseClauses = Array.isArray(editBaseContent.custom_clauses)
    ? editBaseContent.custom_clauses.filter((x) => String(x || "").trim())
    : [];

  $("agreementSection").innerHTML = `
    <div class="row" style="justify-content: space-between; align-items:flex-start;">
      <div>
        <h3 style="margin:0;">Electronic Project Agreement</h3>
        <p class="hint" style="margin:4px 0 0;">Version ${agr.version} · ${esc(statusBadge.text)}${agr.proposed_by_name ? ` · Proposed by ${esc(agr.proposed_by_name)}` : ""}</p>
      </div>
      <span class="badge ${statusBadge.cls}">${esc(statusBadge.text)}</span>
    </div>

    <div class="agr-summary-grid">
      <div class="agr-summary-item"><span class="lbl">Agreed Price</span><strong>${inr(c.final_amount_inr)}</strong></div>
      <div class="agr-summary-item"><span class="lbl">Parties</span><strong>${esc(c.client.name)} &amp; ${esc(c.freelancer.name)}</strong></div>
      <div class="agr-summary-item"><span class="lbl">Delivery Deadline</span><strong>${esc(c.delivery_deadline)}</strong></div>
      <div class="agr-summary-item"><span class="lbl">Start Date</span><strong>${esc(c.start_date || "Upon signing")}</strong></div>
      <div class="agr-summary-item"><span class="lbl">Revisions</span><strong>${esc(c.revisions)}</strong></div>
      <div class="agr-summary-item"><span class="lbl">Support Period</span><strong>${esc(c.support_period)}</strong></div>
    </div>

    <div class="agr-summary-grid" style="grid-template-columns:1fr;">
      <div class="agr-summary-item"><span class="lbl">Project &amp; Scope</span><div><strong>${esc(c.project_title)}</strong> — ${esc(c.scope_of_work || c.scope_and_deliverables)}</div></div>
      <div class="agr-summary-item"><span class="lbl">Deliverables</span><div>${esc(c.deliverables || c.scope_and_deliverables)}</div></div>
      <div class="agr-summary-item"><span class="lbl">Milestones &amp; Payment Terms</span><div>${esc(c.payment_milestones || c.payment_terms)} · <span class="hint">${esc(c.payment_terms)}</span></div></div>
      <div class="agr-summary-item"><span class="lbl">Responsibilities</span><div><strong>Client:</strong> ${esc(resp.client || "")}<br><strong>Freelancer:</strong> ${esc(resp.freelancer || "")}</div></div>
      <div class="agr-summary-item"><span class="lbl">Cancellation &amp; Conditions</span><div>${esc(c.cancellation_terms)}${c.additional_conditions && c.additional_conditions !== "None" ? `<br><strong>Additional Conditions:</strong> ${esc(c.additional_conditions)}` : ""}</div></div>
      ${customClauses.length ? `
        <div class="agr-summary-item">
          <span class="lbl">Additional Custom Clauses</span>
          <ul style="margin:4px 0 0; padding-left:18px;">
            ${customClauses.map((cl) => `<li>${esc(cl)}</li>`).join("")}
          </ul>
        </div>
      ` : ""}
    </div>

    ${agr.status === "pending_approval" ? `
      <div class="agr-diff-box">
        <strong>${esc(agr.proposed_by_name || "Other party")} proposed changes to your agreement (v${agr.version}):</strong>
        ${diffs.length ? `
          <table class="sim-rounds-table" style="margin-top:8px;">
            <thead><tr><th>Term</th><th>Previous</th><th>Proposed</th></tr></thead>
            <tbody>
              ${diffs.map((d) => `
                <tr>
                  <td><strong>${esc(d.label)}</strong></td>
                  <td style="color:var(--subtle);">${esc(d.previous)}</td>
                  <td style="color:var(--won); font-weight:600;">${esc(d.proposed)}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        ` : `<p class="hint" style="margin:6px 0 0;">Review the proposed terms above.</p>`}
        ${!myApproved ? `
          <div class="row" style="margin-top:12px; gap:8px;">
            <button type="button" class="pill primary" id="agrApproveRevBtn">Approve Changes (v${agr.version})</button>
            <button type="button" class="pill" id="agrCounterRevBtn">Counter Changes</button>
            <button type="button" class="pill danger" id="agrRejectRevBtn">Reject Changes</button>
          </div>
        ` : `<p class="hint" style="margin:8px 0 0;">You approved v${agr.version}. Waiting for the other party to approve or counter.</p>`}
      </div>
    ` : ""}

    ${agr.status === "rejected" ? `
      <div class="agr-diff-box" style="border-color:rgba(248,113,113,0.45);">
        <strong>Proposed revision v${agr.version} was declined.</strong>
        <p class="hint" style="margin:4px 0 0;">${esc(agr.rejection_reason || "Changes declined.")}${lastAccepted ? ` Version ${lastAccepted.version} (${inr(lastAccepted.content.final_amount_inr)}) remains your last accepted agreement.` : ""}</p>
      </div>
    ` : ""}

    <div class="row" style="margin: 12px 0;">
      <span class="badge ${agr.client_approved !== false ? "ok" : "warn"}">Client Review: ${agr.client_approved !== false ? "Approved" : "Pending"}</span>
      <span class="badge ${agr.freelancer_approved !== false ? "ok" : "warn"}">Freelancer Review: ${agr.freelancer_approved !== false ? "Approved" : "Pending"}</span>
      ${agr.signatures.map((s) => `<span class="badge ok">${esc(s.role)} Signed: ${esc(s.typed_name)}</span>`).join("")}
    </div>

    ${bothApproved && !alreadySigned && agr.status === "pending_signatures" ? `
      <div style="margin: 14px 0; padding: 16px; border-radius:14px; background:var(--surface-2); border: 1px solid var(--border-strong);">
        <label for="sigName" style="margin-top:0;">Type your full name to sign electronically</label>
        <input id="sigName" maxlength="80" value="${esc(STATE.user?.name || "")}">
        <label class="row" style="margin-top: 8px; cursor: pointer;">
          <input id="sigConsent" type="checkbox" style="width:auto;"> I review and agree to this in-app electronic agreement (v${agr.version}).
        </label>
        <div class="row" style="margin-top: 12px; gap:10px;">
          <button type="button" class="pill primary" id="signAgrBtn">Approve &amp; Sign Agreement</button>
          ${!isPaid ? `<button type="button" class="pill" id="agrEditToggleBtn">Customize Agreement</button>` : ""}
          <button type="button" class="pill" id="agrMsgOtherBtn">Message Other Party</button>
          <a class="pill" href="/api/marketplace/projects/${p.id}/agreement.pdf" target="_blank">Download PDF</a>
        </div>
        <p class="error" id="agrErr"></p>
      </div>
    ` : `
      <div class="row" style="gap:8px; flex-wrap:wrap; margin-top:12px;">
        ${agr.status === "signed" ? `<span class="badge ok">Finalized &amp; signed by both parties</span>` : ""}
        ${alreadySigned && agr.status === "pending_signatures" ? `<span class="hint">Your signature is recorded. Waiting for the other participant to sign.</span>` : ""}
        ${agr.status === "pending_approval" ? `<span class="hint">Signing is locked until both participants approve v${agr.version}.</span>` : ""}
        ${!isPaid ? `<button type="button" class="pill" id="agrEditToggleBtn">Customize Agreement</button>` : ""}
        <button type="button" class="pill" id="agrMsgOtherBtn">Message Other Party</button>
        <a class="pill" href="/api/marketplace/projects/${p.id}/agreement.pdf" target="_blank">${agr.status === "signed" ? "Download Signed PDF" : "Download PDF"}</a>
      </div>
    `}
    <p class="error" id="agrRevErr"></p>

    <form id="agrEditForm" class="agr-custom-panel hidden">
      <div class="row" style="justify-content:space-between; margin-bottom:10px;">
        <h4 style="margin:0;">Customize Agreement (Proposes v${agr.version + 1} for mutual approval)</h4>
        <button type="button" class="pill" id="agrCancelEditBtn">Close</button>
      </div>
      <div class="two-col">
        <div><label for="agrFTitle">Project Title</label><input id="agrFTitle" value="${esc(editBaseContent.project_title)}"></div>
        <div><label for="agrFAmount">Project Price (INR)</label><input id="agrFAmount" type="number" min="500" value="${Number(editBaseContent.final_amount_inr || 0)}"></div>
      </div>
      <label for="agrFDesc">Project Description</label>
      <input id="agrFDesc" value="${esc(editBaseContent.project_description)}">
      <div class="two-col">
        <div><label for="agrFScope">Scope of Work</label><input id="agrFScope" value="${esc(editBaseContent.scope_of_work || editBaseContent.scope_and_deliverables)}"></div>
        <div><label for="agrFDeliv">Deliverables</label><input id="agrFDeliv" value="${esc(editBaseContent.deliverables || editBaseContent.scope_and_deliverables)}"></div>
      </div>
      <div class="two-col">
        <div><label for="agrFStart">Start Date</label><input id="agrFStart" value="${esc(editBaseContent.start_date || "")}"></div>
        <div><label for="agrFDeadline">Delivery Deadline</label><input id="agrFDeadline" value="${esc(editBaseContent.delivery_deadline)}"></div>
      </div>
      <div class="two-col">
        <div><label for="agrFRevs">Revisions</label><input id="agrFRevs" value="${esc(editBaseContent.revisions)}"></div>
        <div><label for="agrFSup">Support Period</label><input id="agrFSup" value="${esc(editBaseContent.support_period)}"></div>
      </div>
      <div class="two-col">
        <div><label for="agrFPay">Payment Terms</label><input id="agrFPay" value="${esc(editBaseContent.payment_terms)}"></div>
        <div><label for="agrFMiles">Milestones</label><input id="agrFMiles" value="${esc(editBaseContent.payment_milestones || "")}"></div>
      </div>
      <div class="two-col">
        <div><label for="agrFCResp">Client Responsibilities</label><input id="agrFCResp" value="${esc(editBaseResp.client || "")}"></div>
        <div><label for="agrFFResp">Freelancer Responsibilities</label><input id="agrFFResp" value="${esc(editBaseResp.freelancer || "")}"></div>
      </div>
      <div class="two-col">
        <div><label for="agrFCancel">Cancellation Terms</label><input id="agrFCancel" value="${esc(editBaseContent.cancellation_terms)}"></div>
        <div><label for="agrFCond">Additional Conditions</label><input id="agrFCond" value="${esc(editBaseContent.additional_conditions || "None")}"></div>
      </div>

      <div class="agr-clauses-wrap">
        <div class="row" style="justify-content:space-between; margin-bottom:8px;">
          <strong>Additional Custom Clauses</strong>
          <button type="button" class="pill" id="agrAddClauseBtn">+ Add Clause</button>
        </div>
        <div id="agrClausesList"></div>
      </div>

      <div class="row" style="margin-top:12px;">
        <button type="submit" class="pill primary" id="agrProposeBtn">Propose Changes (v${agr.version + 1})</button>
        <button type="button" class="pill" id="agrCancelEditBtn2">Cancel</button>
      </div>
    </form>

    <div class="sim-accordions" style="margin-top:16px; margin-bottom:0;">
      <details class="sim-acc" id="accAgrHistory" ${wasHistoryOpen ? "open" : ""}>
        <summary>Version history &amp; payment records</summary>
        <div class="sim-acc-body" id="agrHistoryWrap">
          <div class="hint">Expand to load immutable version history…</div>
        </div>
      </details>
      <details class="sim-acc" id="accAgrTech" ${wasTechOpen ? "open" : ""}>
        <summary>Verification hash &amp; technical evidence</summary>
        <div class="sim-acc-body">
          <div class="hint">Agreement ID: <code>${esc(c.agreement_uid)}</code></div>
          <div class="hint">SHA-256 Content Hash: <code>${esc(agr.content_hash)}</code></div>
          <div class="hint">${esc(c.disclaimer)}</div>
        </div>
      </details>
    </div>
  `;

  // Dynamic Custom Clauses editor (Add / Edit / Remove)
  let clauseItems = [...editBaseClauses];
  const renderClausesEditor = () => {
    const listEl = $("agrClausesList");
    if (!listEl) return;
    listEl.innerHTML = clauseItems.length
      ? clauseItems.map((val, idx) => `
        <div class="agr-clause-row">
          <input type="text" maxlength="400" class="agr-clause-input" data-clause-idx="${idx}" value="${esc(val)}" placeholder="Enter optional clause (e.g. Source code IP transfers upon payment)">
          <button type="button" class="pill danger" data-remove-clause="${idx}">Remove</button>
        </div>
      `).join("")
      : `<p class="hint" style="margin:0;">No custom clauses added yet. Click "+ Add Clause" to include one.</p>`;
    listEl.querySelectorAll(".agr-clause-input").forEach((inp) => {
      inp.oninput = () => { clauseItems[Number(inp.dataset.clauseIdx)] = inp.value; };
    });
    listEl.querySelectorAll("[data-remove-clause]").forEach((btn) => {
      btn.onclick = () => {
        clauseItems.splice(Number(btn.dataset.removeClause), 1);
        renderClausesEditor();
      };
    });
  };
  renderClausesEditor();
  if ($("agrAddClauseBtn")) {
    $("agrAddClauseBtn").onclick = () => {
      clauseItems.push("");
      renderClausesEditor();
      const inputs = $("agrClausesList")?.querySelectorAll(".agr-clause-input");
      if (inputs?.length) inputs[inputs.length - 1].focus();
    };
  }

  const openCustomizeForm = () => {
    const form = $("agrEditForm");
    if (!form) return;
    form.classList.remove("hidden");
    form.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };
  if ($("agrEditToggleBtn")) {
    $("agrEditToggleBtn").onclick = () => $("agrEditForm")?.classList.toggle("hidden");
  }
  if ($("agrCounterRevBtn")) {
    $("agrCounterRevBtn").onclick = openCustomizeForm;
  }
  if ($("agrCancelEditBtn")) $("agrCancelEditBtn").onclick = () => $("agrEditForm")?.classList.add("hidden");
  if ($("agrCancelEditBtn2")) $("agrCancelEditBtn2").onclick = () => $("agrEditForm")?.classList.add("hidden");

  if ($("agrMsgOtherBtn")) {
    $("agrMsgOtherBtn").onclick = () => openDirectChat({
      projectId: p.id,
      serviceId: p.service_id,
      targetUserId: myRole === "client" ? p.freelancer_id : p.client_id,
    });
  }
  if ($("agrApproveRevBtn")) {
    $("agrApproveRevBtn").onclick = async () => {
      $("agrRevErr").textContent = "";
      try {
        const res = await api(`/api/marketplace/projects/${p.id}/agreement/approve`, { body: { version: agr.version } });
        STATE.currentProject = res.project;
        renderProject(res.project);
        notify("Agreement changes approved. You can now approve & sign.");
      } catch (e) {
        $("agrRevErr").textContent = e.message;
      }
    };
  }
  if ($("agrRejectRevBtn")) {
    $("agrRejectRevBtn").onclick = async () => {
      $("agrRevErr").textContent = "";
      try {
        await api(`/api/marketplace/projects/${p.id}/agreement/reject`, { body: { version: agr.version, reason: "Requested different terms" } });
        await openProject(p.id);
        notify("Proposed changes declined; last accepted terms remain preserved.");
      } catch (e) {
        $("agrRevErr").textContent = e.message;
      }
    };
  }

  const loadHistoryIntoAccordion = async () => {
    const box = $("agrHistoryWrap");
    if (!box) return;
    try {
      const h = await api(`/api/marketplace/projects/${p.id}/agreement/history`);
      const vHtml = (h.versions || []).map((v) => `
        <div class="sim-act-item" style="margin-bottom:6px;">
          <div class="row" style="justify-content:space-between;">
            <strong>v${v.version} (${esc(v.status)}) · ${inr(v.content.final_amount_inr)}</strong>
            <a class="sim-link-subtle" href="/api/marketplace/projects/${p.id}/agreement.pdf?version=${v.version}" target="_blank">PDF v${v.version}</a>
          </div>
          <div class="hint">${esc(v.content.delivery_deadline)} · ${esc(v.content.support_period)}${v.proposed_by_name ? ` · Proposed by ${esc(v.proposed_by_name)}` : ""}</div>
          ${v.signatures?.length ? `<div class="hint">Signatures: ${v.signatures.map((s) => `${esc(s.role)} (${esc(s.typed_name)})`).join(", ")}</div>` : ""}
        </div>
      `).join("");
      const pHtml = paymentHist.length
        ? `<h4 style="margin:10px 0 6px;">Payment History</h4>` + paymentHist.map((pm) => `
            <div class="sim-act-item" style="margin-bottom:6px;">
              <strong>${esc(pm.receipt_id)}</strong> · ${inr((pm.amount_paise || 0) / 100)} · <span class="badge">${esc(pm.status)}</span>
              <div class="hint">Order: <code>${esc(pm.razorpay_order_id)}</code></div>
            </div>
          `).join("")
        : "";
      box.innerHTML = vHtml + pHtml || `<div class="hint">No version history yet.</div>`;
    } catch (e) {
      box.innerHTML = `<div class="error">${esc(e.message)}</div>`;
    }
  };
  if ($("accAgrHistory")) {
    $("accAgrHistory").addEventListener("toggle", () => {
      if ($("accAgrHistory").open) loadHistoryIntoAccordion();
    });
    if (wasHistoryOpen) loadHistoryIntoAccordion();
  }

  if ($("agrEditForm")) {
    $("agrEditForm").onsubmit = async (ev) => {
      ev.preventDefault();
      $("agrRevErr").textContent = "";
      const cleanedClauses = clauseItems.map((x) => String(x || "").trim()).filter(Boolean);
      try {
        const res = await api(`/api/marketplace/projects/${p.id}/agreement/revise`, {
          body: {
            base_version: agr.version,
            project_title: $("agrFTitle").value,
            project_description: $("agrFDesc").value,
            scope_of_work: $("agrFScope").value,
            deliverables: $("agrFDeliv").value,
            final_amount_inr: Number($("agrFAmount").value),
            start_date: $("agrFStart").value,
            delivery_deadline: $("agrFDeadline").value,
            revisions: $("agrFRevs").value,
            support_period: $("agrFSup").value,
            payment_terms: $("agrFPay").value,
            payment_milestones: $("agrFMiles").value,
            client_responsibilities: $("agrFCResp").value,
            freelancer_responsibilities: $("agrFFResp").value,
            cancellation_terms: $("agrFCancel").value,
            additional_conditions: $("agrFCond").value,
            custom_clauses: cleanedClauses,
          },
        });
        STATE.currentProject = res.project;
        renderProject(res.project);
        notify(`Proposed Agreement v${res.agreement.version} sent for approval.`);
      } catch (e) {
        $("agrRevErr").textContent = e.message;
      }
    };
  }
  if ($("signAgrBtn")) {
    $("signAgrBtn").onclick = async () => {
      $("agrErr").textContent = "";
      try {
        const res = await api(`/api/marketplace/projects/${p.id}/agreement/sign`, {
          body: { typed_name: $("sigName").value, consent: $("sigConsent").checked, version: agr.version },
        });
        STATE.currentProject = res.project;
        renderProject(res.project);
        notify(res.project.status === "agreement_signed"
          ? "Both parties signed! Ready for Razorpay sandbox checkout."
          : "Electronic signature recorded.");
      } catch (e) {
        $("agrErr").textContent = e.message;
      }
    };
  }
}

function renderPaymentSection(p) {
  const canSee = ["agreement_signed", "payment_pending", "payment_failed", "payment_cancelled", "payment_verified", "project_confirmed"].includes(p.status);
  $("paymentSection").classList.toggle("hidden", !canSee);
  if (!canSee) return;

  const pay = p.payment;
  if (p.status === "project_confirmed" || p.status === "payment_verified") {
    $("paymentSection").innerHTML = `
      <div class="row" style="justify-content: space-between;">
        <h3>Payment Verified — Project Confirmed 🎉</h3>
        <span class="badge ok">SANDBOX PAID</span>
      </div>
      <p><strong>Receipt:</strong> ${esc(pay?.receipt_id)} · <strong>Order ID:</strong> <code>${esc(pay?.razorpay_order_id)}</code> · <strong>Payment ID:</strong> <code>${esc(pay?.razorpay_payment_id)}</code> · <strong>Amount:</strong> ${inr((pay?.amount_paise || 0) / 100)}</p>
      <p class="hint">Sandbox Test Payment only — no real money was charged.</p>
      <button type="button" class="pill primary" id="viewReceiptBtn">View Printable Receipt</button>
      <pre id="receiptBox" class="hidden" style="background:var(--bg); padding:14px; border-radius:10px; overflow:auto;"></pre>
    `;
    $("viewReceiptBtn").onclick = async () => {
      const r = await api(`/api/marketplace/projects/${p.id}/receipt`);
      $("receiptBox").textContent = JSON.stringify(r, null, 2);
      $("receiptBox").classList.remove("hidden");
    };
    return;
  }

  $("paymentSection").innerHTML = `
    <div class="row" style="justify-content: space-between;">
      <h3>Razorpay Sandbox Checkout</h3>
      <span class="badge warn">Test Mode Only</span>
    </div>
    <p>Agreed Amount: <strong>${inr(p.agreed_price)}</strong> (converted on backend to <code>${Math.round((p.agreed_price || 0) * 100)}</code> paise).</p>
    ${p.your_role === "client" ? `
      <div class="row">
        <button type="button" class="pill primary" id="payNowBtn">Pay ${inr(p.agreed_price)} (Sandbox Checkout)</button>
      </div>
      <p class="error" id="payErr"></p>
    ` : `<p class="hint">Waiting for the client to complete Razorpay sandbox payment.</p>`}
  `;

  if ($("payNowBtn")) {
    $("payNowBtn").onclick = async () => {
      $("payErr").textContent = "";
      try {
        const order = await api(`/api/marketplace/projects/${p.id}/payment/order`, { method: "POST" });
        if (order.mode === "razorpay_test" && window.Razorpay) {
          const rzp = new window.Razorpay({
            key: order.key_id,
            amount: order.amount_paise,
            currency: order.currency,
            name: "TruWork (Sandbox)",
            description: p.title,
            order_id: order.order_id,
            prefill: order.prefill,
            handler: async (resp) => {
              const verified = await api(`/api/marketplace/projects/${p.id}/payment/verify`, { body: resp });
              STATE.currentProject = verified.project;
              renderProject(verified.project);
              notify("Sandbox payment verified! Project is now confirmed.");
            },
            modal: {
              ondismiss: async () => {
                const res = await api(`/api/marketplace/projects/${p.id}/payment/fail`, {
                  body: { order_id: order.order_id, reason: "cancelled" },
                });
                STATE.currentProject = res.project;
                renderProject(res.project);
              },
            },
          });
          rzp.on("payment.failed", async () => {
            await api(`/api/marketplace/projects/${p.id}/payment/fail`, {
              body: { order_id: order.order_id, reason: "failed" },
            });
          });
          rzp.open();
        } else {
          // Local sandbox fallback when Razorpay keys are not configured
          const ok = confirm(`Sandbox Payment Confirmation\n\nPay ${inr(order.amount_paise / 100)} for "${p.title}"?\n(Test mode only — no real money is collected.)`);
          if (ok) {
            const res = await api(`/api/marketplace/projects/${p.id}/payment/sandbox-complete`, { method: "POST" });
            STATE.currentProject = res.project;
            renderProject(res.project);
            notify("Sandbox payment verified! Project is now confirmed.");
          } else {
            const res = await api(`/api/marketplace/projects/${p.id}/payment/fail`, {
              body: { order_id: order.order_id, reason: "cancelled" },
            });
            STATE.currentProject = res.project;
            renderProject(res.project);
          }
        }
      } catch (e) {
        $("payErr").textContent = e.message;
      }
    };
  }
}

// ------------------------------------------------------------ Dashboards ---
function projectRowHtml(p) {
  return `
    <div class="panel row" style="justify-content: space-between;">
      <div>
        <strong>${esc(p.title)}</strong>
        <div class="hint">Role: ${esc(p.your_role)} · Room ${esc(p.room_code)} · ${p.agreed_price ? inr(p.agreed_price) : "Negotiating"}</div>
      </div>
      <div class="row">
        <span class="badge">${esc(p.status)}</span>
        <button type="button" class="pill primary" data-open-proj="${p.id}">Open Project</button>
      </div>
    </div>
  `;
}

async function loadClientDashboard() {
  if (!STATE.user) return openAuth(false);
  if (STATE.profile?.role !== "client") {
    notify("Client Dashboard is restricted to Client accounts.");
    return loadFreelancerDashboard();
  }
  showView("viewClientDash");
  const [{ projects }, v2Data] = await Promise.all([
    api("/api/marketplace/projects"),
    api("/api/v2/negotiations").catch(() => ({ negotiations: [] })),
  ]);
  const v2Mine = (v2Data.negotiations || []).filter((n) => n.your_role === "client");
  if ($("clientV2List")) {
    $("clientV2List").innerHTML = v2Mine.length
      ? v2Mine.map((n) => `
        <div class="panel row" style="justify-content:space-between;">
          <div>
            <strong>${esc(n.service_title)}</strong>
            <div class="hint">Round ${n.round}/${n.max_rounds} · ${n.proposed_price ? inr(n.proposed_price) : "In progress"}</div>
          </div>
          <div class="row">
            <span class="badge">${esc(humanStatusText(n.status, n.paused, "client"))}</span>
            <button type="button" class="pill primary" data-open-v2="${esc(n.neg_id)}">Open</button>
          </div>
        </div>
      `).join("")
      : `<p class="hint">No TruNego AI negotiations yet. Pick a service and click "Negotiate with TruNego".</p>`;
    $("clientV2List").querySelectorAll("[data-open-v2]").forEach((b) => {
      b.onclick = () => openV2Simulation(b.dataset.openV2);
    });
  }

  const mine = projects.filter((p) => p.your_role === "client");
  $("clientProjectsList").innerHTML = mine.length
    ? mine.map(projectRowHtml).join("")
    : `<div class="panel hint">No confirmed agreements/projects yet.</div>`;
  $("clientProjectsList").querySelectorAll("[data-open-proj]").forEach((b) => {
    b.onclick = () => openProject(Number(b.dataset.openProj));
  });
}

function populateFreelancerForm(svc = null) {
  if ($("sEditingServiceId")) $("sEditingServiceId").value = svc ? String(svc.id) : "";
  if ($("flNlInput")) $("flNlInput").value = "";
  if ($("flClarify")) $("flClarify").textContent = "";
  if ($("svcMsg")) $("svcMsg").textContent = "";
  if ($("flActivateLabel")) $("flActivateLabel").textContent = svc ? "Save Agent Preferences" : "Activate My AI Agent";
  if ($("flCancelEditBtn")) $("flCancelEditBtn").classList.toggle("hidden", !(STATE.flSummary?.services?.length));
  if (!svc) {
    $("serviceForm").reset();
    return;
  }
  const pol = svc.policy || {};
  $("sTitle").value = svc.title || "";
  $("sPrice").value = pol.quote || Math.round(svc.base_price) || "";
  $("sFloor").value = pol.floor || "";
  $("sDays").value = pol.days || svc.delivery_days || 10;
  if ($("sDesc")) $("sDesc").value = svc.description || "";
  if ($("sCat")) $("sCat").value = svc.category || "web-dev";
  if ($("sCapacity")) $("sCapacity").value = pol.capacity ?? 2;
  if ($("sUnits")) $("sUnits").value = pol.units ?? 10;
  if ($("sRevs")) $("sRevs").value = pol.revisions ?? svc.revisions ?? 2;
  if ($("sSup")) $("sSup").value = pol.support ?? svc.support_days ?? 14;
  if ($("sCredit")) $("sCredit").value = pol.credit ?? 1000;
  if ($("sExtension")) $("sExtension").value = pol.extension ?? 500;
  if ($("sStrat")) $("sStrat").value = pol.strategy_preference || "balanced";
  if ($("sPayPref")) $("sPayPref").value = pol.payment_terms || "50% upfront, 50% on delivery";
}

function setFreelancerOnboardingOpen(open, svc = null) {
  const wrap = $("flOnboardingWrap");
  if (!wrap) return;
  wrap.classList.toggle("hidden", !open);
  if (open) {
    populateFreelancerForm(svc);
    if ($("flAdvBox")) $("flAdvBox").open = false;
  }
}

async function loadFreelancerDashboard(opts = {}) {
  const { focusInbox = false, showComposer = false, editServiceId = null, push = true, navKey = "freelancerDash" } = opts;
  if (!STATE.user) return openAuth(false);
  if (STATE.profile?.role !== "freelancer") {
    notify("Freelancer Dashboard is restricted to Freelancer accounts.");
    return loadClientDashboard();
  }
  showView("viewFreelancerDash", { push, navKey });
  const prof = STATE.profile || {};
  $("pHeadline").value = prof.headline || "";
  $("pSkills").value = (prof.skills || []).join(", ");
  $("pRate").value = prof.hourly_rate || "";
  $("pBio").value = prof.bio || "";

  const summary = await api("/api/v2/freelancer/summary");
  STATE.flSummary = summary;
  const myServices = summary.services || [];
  const counts = summary.counts || {};
  const hasServices = myServices.length > 0;
  const activeSvc = myServices.find((s) => s.enabled) || myServices[0] || null;

  if ($("flReturningDash")) $("flReturningDash").classList.toggle("hidden", !hasServices);
  if ($("flServicesPanel")) $("flServicesPanel").classList.toggle("hidden", !hasServices);
  if ($("flStatServices")) $("flStatServices").textContent = String(counts.published_services ?? myServices.length);
  if ($("flStatActiveNegs")) $("flStatActiveNegs").textContent = String(counts.active_negotiations ?? 0);
  if ($("flStatPendingHil")) $("flStatPendingHil").textContent = String(counts.pending_approvals ?? 0);
  if ($("flStatProposed")) $("flStatProposed").textContent = String(counts.proposed_agreements ?? 0);
  if ($("flStatConfirmed")) $("flStatConfirmed").textContent = String(counts.confirmed_projects ?? 0);

  const anyActive = summary.agent_status === "active";
  if ($("flActiveStatus")) $("flActiveStatus").classList.toggle("hidden", !anyActive);
  if ($("flAgentBadge")) {
    const label = summary.agent_status === "active"
      ? "AI Agent Active"
      : (summary.agent_status === "suspended" ? "AI Agent Suspended" : "AI Agent Inactive");
    $("flAgentBadge").textContent = label;
    $("flAgentBadge").className = `badge ${anyActive ? "ok" : "warn"}`;
  }
  if ($("flToggleAiBtn") && activeSvc) {
    $("flToggleAiBtn").classList.remove("hidden");
    $("flToggleAiBtn").textContent = anyActive ? "Suspend AI" : "Resume AI";
    $("flToggleAiBtn").onclick = async () => {
      try {
        const action = anyActive ? "suspend" : "enable";
        await api(`/api/v2/services/${activeSvc.id}/policy/status?action=${action}`, { method: "POST" });
        notify(anyActive ? "AI Policy suspended (your settings are kept for 1-click resume)." : "AI Negotiation Policy enabled for this service!");
        loadFreelancerDashboard({ push: false, navKey });
      } catch (e) { notify(e.message, "error"); }
    };
  } else if ($("flToggleAiBtn")) {
    $("flToggleAiBtn").classList.add("hidden");
  }

  if ($("flAddServiceBtn")) {
    $("flAddServiceBtn").onclick = () => {
      setFreelancerOnboardingOpen(true, null);
      $("flOnboardingWrap")?.scrollIntoView({ behavior: "smooth" });
    };
  }
  if ($("flEditPrefsBtn")) {
    $("flEditPrefsBtn").onclick = () => {
      if (!activeSvc) return;
      setFreelancerOnboardingOpen(true, activeSvc);
      $("flOnboardingWrap")?.scrollIntoView({ behavior: "smooth" });
    };
  }
  if ($("flCancelEditBtn")) {
    $("flCancelEditBtn").onclick = () => setFreelancerOnboardingOpen(false);
  }

  if (editServiceId) {
    const targetSvc = myServices.find((s) => s.id === editServiceId) || activeSvc;
    setFreelancerOnboardingOpen(true, targetSvc);
  } else if (showComposer || !hasServices) {
    setFreelancerOnboardingOpen(true, null);
  } else {
    setFreelancerOnboardingOpen(false);
  }

  $("myServicesList").innerHTML = myServices.length
    ? myServices.map((s) => {
      const badgeCls = s.enabled ? "ok" : (s.policy_status === "suspended" ? "warn" : "");
      return `
        <div class="panel">
          <div class="row" style="justify-content:space-between;">
            <strong>${esc(s.title)}</strong>
            <span class="badge ${badgeCls}">${s.enabled ? "AI Active" : esc(s.policy_status || "Disabled")}</span>
          </div>
          <p class="hint">${esc(s.category_label)} · ${inr(s.base_price)} · ${s.delivery_days}d · ${s.revisions} rev · ${s.support_days}d support</p>
          <div class="row">
            <button type="button" class="pill primary" data-edit-svc="${s.id}">Edit Agent Preferences</button>
            ${s.enabled
              ? `<button type="button" class="pill" data-suspend-ai="${s.id}">Suspend AI</button>`
              : `<button type="button" class="pill" data-resume-ai="${s.id}">Resume AI</button>`}
            <button type="button" class="pill danger" data-revoke-ai="${s.id}">Revoke AI</button>
          </div>
        </div>`;
    }).join("")
    : `<p class="hint">No services published yet.</p>`;

  $("myServicesList").querySelectorAll("[data-edit-svc]").forEach((b) => {
    b.onclick = () => {
      const sid = Number(b.dataset.editSvc);
      const svc = myServices.find((s) => s.id === sid);
      setFreelancerOnboardingOpen(true, svc);
      $("flOnboardingWrap")?.scrollIntoView({ behavior: "smooth" });
    };
  });
  $("myServicesList").querySelectorAll("[data-suspend-ai]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api(`/api/v2/services/${b.dataset.suspendAi}/policy/status?action=suspend`, { method: "POST" });
        notify("AI Policy suspended (your settings are kept for 1-click resume).");
        loadFreelancerDashboard({ push: false, navKey });
      } catch (e) { notify(e.message, "error"); }
    };
  });
  $("myServicesList").querySelectorAll("[data-resume-ai]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api(`/api/v2/services/${b.dataset.resumeAi}/policy/status?action=enable`, { method: "POST" });
        notify("AI Negotiation Policy enabled for this service!");
        loadFreelancerDashboard({ push: false, navKey });
      } catch (e) { notify(e.message, "error"); }
    };
  });
  $("myServicesList").querySelectorAll("[data-revoke-ai]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api(`/api/v2/services/${b.dataset.revokeAi}/policy/status?action=revoke`, { method: "POST" });
        notify("AI Negotiation Policy revoked.");
        loadFreelancerDashboard({ push: false, navKey });
      } catch (e) { notify(e.message, "error"); }
    };
  });

  const v2Incoming = summary.negotiations || [];
  if ($("freelancerV2List")) {
    $("freelancerV2List").innerHTML = v2Incoming.length
      ? v2Incoming.map((n) => `
        <div class="panel row" style="justify-content:space-between;">
          <div>
            <strong>${esc(n.service_title)} · ${esc(n.client_name)}</strong>
            <div class="hint">Round ${n.round}/${n.max_rounds} · ${n.proposed_price ? inr(n.proposed_price) : "In progress"}</div>
          </div>
          <div class="row">
            <span class="badge">${esc(humanStatusText(n.status, n.paused, "freelancer"))}</span>
            <button type="button" class="pill primary" data-open-v2-fl="${esc(n.neg_id)}">Open</button>
          </div>
        </div>
      `).join("")
      : `<p class="hint">No incoming automated negotiations yet.</p>`;
    $("freelancerV2List").querySelectorAll("[data-open-v2-fl]").forEach((b) => {
      b.onclick = () => openV2Simulation(b.dataset.openV2Fl);
    });
  }

  const incoming = summary.projects || [];
  $("freelancerProjectsList").innerHTML = incoming.length
    ? incoming.map(projectRowHtml).join("")
    : `<p class="hint">No incoming client agreements yet.</p>`;
  $("freelancerProjectsList").querySelectorAll("[data-open-proj]").forEach((b) => {
    b.onclick = () => openProject(Number(b.dataset.openProj));
  });

  if (focusInbox) {
    $("flInboxSection")?.scrollIntoView({ behavior: "smooth" });
  }
}

if ($("saveProfileBtn")) {
  $("saveProfileBtn").onclick = async () => {
    $("profMsg").textContent = "";
    const skills = $("pSkills").value.split(",").map((s) => s.trim()).filter(Boolean);
    await api("/api/marketplace/profile", {
      body: {
        role: "freelancer",
        headline: $("pHeadline").value,
        skills,
        hourly_rate: $("pRate").value ? Number($("pRate").value) : null,
        bio: $("pBio").value,
      },
    });
    await refreshMe();
    $("profMsg").textContent = "Public profile saved.";
  };
}

const _dirtyFlFields = new Set();
["sTitle", "sDesc", "sCat", "sPrice", "sFloor", "sDays", "sUnits", "sRevs", "sSup", "sCredit", "sExtension", "sCapacity", "sPayPref", "sStrat", "sDeliverables", "sOptDeliverables"].forEach((fid) => {
  const el = $(fid);
  if (el) {
    el.addEventListener("input", () => _dirtyFlFields.add(fid));
    el.addEventListener("change", () => _dirtyFlFields.add(fid));
  }
});

if ($("flModeAiBtn") && $("flModeManualBtn")) {
  $("flModeAiBtn").onclick = () => {
    $("flModeAiBtn").classList.add("active");
    $("flModeManualBtn").classList.remove("active");
    $("flAiComposer")?.classList.remove("hidden");
    $("flNlInput")?.focus();
  };
  $("flModeManualBtn").onclick = () => {
    $("flModeManualBtn").classList.add("active");
    $("flModeAiBtn").classList.remove("active");
    $("flAiComposer")?.classList.add("hidden");
    $("sTitle")?.focus();
  };
}

async function autoExtractFreelancerNl(forceAll = false) {
  const txt = ($("flNlInput")?.value || "").trim();
  if (!txt || STATE.profile?.role !== "freelancer") return null;
  try {
    const ex = await api("/api/v2/freelancer/extract", { body: { text: txt } });
    if (ex.title && (forceAll || !_dirtyFlFields.has("sTitle"))) $("sTitle").value = ex.title;
    if (ex.public_description && $("sDesc") && (forceAll || !_dirtyFlFields.has("sDesc"))) $("sDesc").value = ex.public_description;
    if (ex.category && $("sCat") && (forceAll || !_dirtyFlFields.has("sCat"))) $("sCat").value = ex.category;
    if (ex.listed_price && (forceAll || !_dirtyFlFields.has("sPrice"))) $("sPrice").value = ex.listed_price;
    if (ex.private_min_fee && (forceAll || !_dirtyFlFields.has("sFloor"))) $("sFloor").value = ex.private_min_fee;
    if (ex.delivery_days && (forceAll || !_dirtyFlFields.has("sDays"))) $("sDays").value = ex.delivery_days;
    $("flClarify").textContent = ex.clarification_prompt || "Extracted service details — review or edit below, then click Save & Activate AI Agent.";
    return ex;
  } catch (e) {
    $("flClarify").textContent = e.message;
    return null;
  }
}

if ($("flNlInput")) {
  let flTimer = null;
  $("flNlInput").addEventListener("input", () => {
    clearTimeout(flTimer);
    flTimer = setTimeout(autoExtractFreelancerNl, 400);
  });
  $("flNlInput").addEventListener("blur", autoExtractFreelancerNl);
}

$("serviceForm").onsubmit = async (e) => {
  e.preventDefault();
  $("svcMsg").textContent = "";
  try {
    if (STATE.profile?.role !== "freelancer") {
      $("svcMsg").textContent = "Only Freelancer accounts can activate a service agent.";
      return;
    }
    const nlTxt = ($("flNlInput")?.value || "").trim();
    if (nlTxt && (!$("sTitle").value.trim() || !$("sPrice").value || !$("sFloor").value || !$("sDays").value)) {
      await autoExtractFreelancerNl();
    }
    const title = $("sTitle").value.trim();
    const listedPrice = Number($("sPrice").value);
    const floorVal = Number($("sFloor").value);
    const daysVal = Number($("sDays").value);
    if (!title || !listedPrice || !floorVal || !daysVal) {
      $("svcMsg").textContent = "Fill all 4 fields: service, listed price, private minimum fee, and delivery days.";
      return;
    }
    const editingId = ($("sEditingServiceId")?.value || "").trim();
    const descVal = ($("sDesc")?.value || "").trim() || `${title} — responsive implementation, testing, and support.`;
    const delivs = ($("sDeliverables")?.value || "").split(",").map((x) => x.trim()).filter(Boolean);
    const optDelivs = ($("sOptDeliverables")?.value || "").split(",").map((x) => x.trim()).filter(Boolean);
    const payload = {
      title,
      description: descVal,
      category: $("sCat")?.value || "web-dev",
      listed_price: listedPrice,
      private_min_fee: floorVal,
      delivery_days: daysVal,
      units: Number($("sUnits")?.value || 10),
      revisions: Number($("sRevs")?.value || 2),
      support_days: Number($("sSup")?.value || 14),
      credit: Number($("sCredit")?.value || 1000),
      extension: Number($("sExtension")?.value || 500),
      capacity: Number($("sCapacity")?.value || 2),
      payment_terms: $("sPayPref")?.value || "50% upfront, 50% on delivery",
      strategy_preference: $("sStrat")?.value || "balanced",
      deliverables: delivs,
      optional_deliverables: optDelivs,
    };
    if (editingId) payload.service_id = Number(editingId);
    await api("/api/v2/freelancer/activate", { body: payload });
    $("serviceForm").reset();
    _dirtyFlFields.clear();
    if ($("sEditingServiceId")) $("sEditingServiceId").value = "";
    if ($("flActivateLabel")) $("flActivateLabel").textContent = "Save & Activate AI Agent";
    if ($("flNlInput")) $("flNlInput").value = "";
    if ($("flActiveStatus")) $("flActiveStatus").classList.remove("hidden");
    $("svcMsg").textContent = "Your AI agent is active.";
    notify("Your AI agent is active.");
    loadFreelancerDashboard({ push: false });
  } catch (err) {
    $("svcMsg").textContent = err.message;
  }
};

// ------------------------------------------------------------ Step 1 Home Auto-Negotiate & Live Match Preview ---
let _extractSeq = 0;
let _extractTimer = null;
let _previewAbort = null;
let _previewStageTimer = null;
let _isStartingNegotiation = false;
const _dirtyChips = new Set();

function setHomeInputStatus(mode, text) {
  const ind = $("homeStatusIndicator");
  const txt = $("homeNlStatus");
  if (!txt) return;
  txt.textContent = text || "";
  txt.className = "ai-status-text";
  if (mode === "processing") txt.classList.add("shimmer");
  else if (mode === "success") txt.classList.add("success");
  else if (mode === "warn") txt.classList.add("warn");
  else if (mode === "listening") txt.classList.add("listening");

  if (!ind) return;
  ind.innerHTML = "";
  ind.className = "ai-status-ind";
  if (mode === "processing") {
    ind.classList.add("dots");
    ind.innerHTML = "<span></span><span></span><span></span>";
  } else if (mode === "success") {
    ind.classList.add("success");
  } else if (mode === "warn") {
    ind.classList.add("warn");
  } else {
    ind.classList.add("hidden");
  }
}

[
  "chipProject", "chipBudget", "chipDeadline", "chipFlex",
  "chipTargetUnits", "chipMinUnits", "chipRevisions", "chipSupport",
  "chipOptional", "chipPayPref", "chipPriority",
  "prioPrice", "prioDelivery", "prioScope", "prioRevisions", "prioSupport"
].forEach((cid) => {
  const el = $(cid);
  if (el) {
    el.addEventListener("input", () => {
      _dirtyChips.add(cid);
      if (["chipProject", "chipBudget", "chipDeadline", "chipFlex"].includes(cid)) {
        scheduleMatchPreview(700);
      }
    });
    el.addEventListener("change", () => _dirtyChips.add(cid));
  }
});

let _clientManualMode = false;
if ($("clientModeAiBtn") && $("clientModeManualBtn")) {
  $("clientModeAiBtn").onclick = () => {
    _clientManualMode = false;
    $("clientModeAiBtn").classList.add("active");
    $("clientModeManualBtn").classList.remove("active");
    $("aiComposer")?.classList.remove("hidden");
    $("homeNlInput")?.focus();
  };
  $("clientModeManualBtn").onclick = () => {
    _clientManualMode = true;
    $("clientModeManualBtn").classList.add("active");
    $("clientModeAiBtn").classList.remove("active");
    $("liveChipsBar")?.classList.remove("hidden");
    $("chipProject")?.focus();
  };
}
if ($("clientReExtractBtn")) {
  $("clientReExtractBtn").onclick = () => {
    _dirtyChips.clear();
    runLiveExtraction();
  };
}
if ($("clientResetFormBtn")) {
  $("clientResetFormBtn").onclick = () => {
    _dirtyChips.clear();
    ["homeNlInput", "chipProject", "chipBudget", "chipDeadline", "chipFlex", "chipOptional"].forEach((id) => {
      if ($(id)) $(id).value = "";
    });
    if ($("chipTargetUnits")) $("chipTargetUnits").value = "10";
    if ($("chipMinUnits")) $("chipMinUnits").value = "7";
    if ($("chipRevisions")) $("chipRevisions").value = "2";
    if ($("chipSupport")) $("chipSupport").value = "7";
    if ($("chipPayPref")) $("chipPayPref").value = "50% upfront, 50% on delivery";
    if ($("chipPriority")) $("chipPriority").value = "balanced";
    if (!_clientManualMode) $("liveChipsBar")?.classList.add("hidden");
    setHomeInputStatus("idle", "Describe your project or use voice input.");
  };
}

function autoResizeHomeInput() {
  const ta = $("homeNlInput");
  if (!ta) return;
  ta.style.height = "auto";
  ta.style.height = `${Math.min(180, Math.max(54, ta.scrollHeight))}px`;
}

function cancelPendingPreview() {
  clearTimeout(_extractTimer);
  clearTimeout(_previewStageTimer);
  if (_previewAbort) {
    try { _previewAbort.abort(); } catch { /* ignore */ }
    _previewAbort = null;
  }
}

function scheduleMatchPreview(delayMs = 700) {
  cancelPendingPreview();
  const ta = $("homeNlInput");
  if (!ta) return;
  const snapshot = ta.value.trim();
  const chipBudget = Number($("chipBudget")?.value || 0) || null;
  if (!snapshot && !chipBudget) {
    if ($("liveChipsBar")) $("liveChipsBar").classList.add("hidden");
    if ($("homeClarify")) $("homeClarify").classList.add("hidden");
    setHomeInputStatus("idle", "Describe your project or use voice input.");
    return;
  }
  if (snapshot.length < 5 && !chipBudget) {
    setHomeInputStatus("idle", "Describe your project or use voice input.");
    return;
  }
  _extractTimer = setTimeout(() => runLiveExtraction(), delayMs);
}

async function runLiveExtraction() {
  const ta = $("homeNlInput");
  if (!ta) return;
  const snapshot = ta.value.trim();
  const chipBudget = _dirtyChips.has("chipBudget") ? (Number($("chipBudget")?.value || 0) || null) : null;
  const chipDays = _dirtyChips.has("chipDeadline") ? (Number($("chipDeadline")?.value || 0) || null) : null;
  const chipProject = _dirtyChips.has("chipProject") ? (($("chipProject")?.value || "").trim() || null) : null;

  if (snapshot.length < 5 && !chipBudget) {
    if ($("liveChipsBar")) $("liveChipsBar").classList.add("hidden");
    setHomeInputStatus("idle", "Describe your project or use voice input.");
    return;
  }

  cancelPendingPreview();
  const seq = ++_extractSeq;
  const ctrl = new AbortController();
  _previewAbort = ctrl;

  const stageMessages = [
    "Understanding your requirements...",
    "Analyzing your project...",
    "Checking available freelancers...",
    "Matching your budget and timeline...",
  ];
  let stageIdx = 0;
  setHomeInputStatus("processing", stageMessages[0]);
  const advanceStage = () => {
    if (seq !== _extractSeq || ctrl.signal.aborted) return;
    stageIdx = (stageIdx + 1) % stageMessages.length;
    setHomeInputStatus("processing", stageMessages[stageIdx]);
    _previewStageTimer = setTimeout(advanceStage, 420);
  };
  _previewStageTimer = setTimeout(advanceStage, 260);

  try {
    const payload = { text: snapshot };
    if (chipBudget) payload.max_budget = chipBudget;
    if (chipDays) payload.max_days = chipDays;
    if (chipProject) payload.work_summary = chipProject;

    let res;
    try {
      res = await api("/api/v2/match-preview", { body: payload, signal: ctrl.signal });
    } catch (previewErr) {
      if (previewErr?.name === "AbortError" || ctrl.signal.aborted) throw previewErr;
      const ext = await api("/api/v2/brief/extract", { body: { text: snapshot }, signal: ctrl.signal });
      const extracted = ext.extracted || {};
      const finalBudget = chipBudget || extracted.max_budget;
      res = {
        extracted,
        ready: Boolean(finalBudget),
        missing_fields: finalBudget ? [] : ["budget"],
        matches_count: null,
      };
    }
    clearTimeout(_previewStageTimer);
    if (seq !== _extractSeq || ctrl.signal.aborted || ta.value.trim() !== snapshot) return;
    _previewAbort = null;

    const ex = res.extracted || {};
    if ($("liveChipsBar")) $("liveChipsBar").classList.remove("hidden");
    if ($("homeClarify")) $("homeClarify").classList.add("hidden");
    if (!_dirtyChips.has("chipProject") && $("chipProject")) $("chipProject").value = ex.work_summary || "";
    if (!_dirtyChips.has("chipBudget") && $("chipBudget")) $("chipBudget").value = ex.max_budget || "";
    if (!_dirtyChips.has("chipDeadline") && $("chipDeadline")) $("chipDeadline").value = ex.max_days || "";
    if (!_dirtyChips.has("chipFlex") && $("chipFlex")) {
      const mList = (ex.mandatory_deliverables || []).join(", ");
      $("chipFlex").value = mList || ex.flexible_summary || "";
    }
    if (!_dirtyChips.has("chipTargetUnits") && $("chipTargetUnits") && ex.target_units) $("chipTargetUnits").value = ex.target_units;
    if (!_dirtyChips.has("chipMinUnits") && $("chipMinUnits") && ex.min_units) $("chipMinUnits").value = ex.min_units;
    if (!_dirtyChips.has("chipRevisions") && $("chipRevisions") && ex.revisions != null) $("chipRevisions").value = ex.revisions;
    if (!_dirtyChips.has("chipSupport") && $("chipSupport") && ex.support_days != null) $("chipSupport").value = ex.support_days;
    if (!_dirtyChips.has("chipPriority") && $("chipPriority") && ex.priority) $("chipPriority").value = ex.priority;

    if (!res.ready && (res.missing_fields || []).includes("budget")) {
      setHomeInputStatus("warn", "Add your budget or click Negotiate for Me to continue.");
    } else {
      setHomeInputStatus("success", "Click Negotiate for Me to match freelancers and start negotiating.");
    }
  } catch (e) {
    clearTimeout(_previewStageTimer);
    if (e?.name === "AbortError" || ctrl.signal.aborted) return;
    if (seq !== _extractSeq || ta.value.trim() !== snapshot) return;
    setHomeInputStatus("success", "Click Negotiate for Me to match freelancers and start negotiating.");
  }
}

if ($("homeNlInput")) {
  $("homeNlInput").addEventListener("input", () => {
    autoResizeHomeInput();
    scheduleMatchPreview(700);
  });
  $("homeNlInput").addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !$("homeNlInput").value.trim()) {
      e.preventDefault();
      $("homeNlInput").value = "I need an e-commerce website within ₹21,000, delivered in 14 days with payment integration.";
      autoResizeHomeInput();
      runLiveExtraction();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      $("homeGoBtn")?.click();
    }
  });
}

if ($("liveChipsBar")) {
  $("liveChipsBar").addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    const chipDefaults = {
      chipProject: "E-commerce website",
      chipBudget: "21000",
      chipDeadline: "14",
      chipFlex: "Payment integration required",
    };
    Object.entries(chipDefaults).forEach(([id, val]) => {
      const el = $(id);
      if (el && !el.value) el.value = val;
    });
    scheduleMatchPreview(150);
  });
}

document.querySelectorAll("#exampleChips .example-pill").forEach((btn) => {
  btn.onclick = () => {
    _dirtyChips.clear();
    if ($("homeNlInput")) {
      $("homeNlInput").value = btn.dataset.sample || "";
      autoResizeHomeInput();
      runLiveExtraction();
      $("homeNlInput").focus();
    }
  };
});

async function runHomeNegotiateAuto(extraBudget = null) {
  if (_isStartingNegotiation) return;
  const instr = ($("homeNlInput")?.value || "").trim();
  const chipBudget = Number($("chipBudget")?.value || 0) || null;
  const chipDays = Number($("chipDeadline")?.value || 0) || null;
  const chipProject = ($("chipProject")?.value || "").trim() || null;
  const chipFlex = ($("chipFlex")?.value || "").trim() || null;
  const finalBudget = extraBudget ? Number(extraBudget) : chipBudget;

  if (!instr && (!finalBudget || !chipProject)) {
    setHomeInputStatus("warn", "Enter your project title and maximum budget, or describe it above.");
    $("liveChipsBar")?.classList.remove("hidden");
    return;
  }
  const targetUnitsVal = Number($("chipTargetUnits")?.value || 0) || null;
  const minUnitsVal = Number($("chipMinUnits")?.value || 0) || null;
  if (targetUnitsVal && minUnitsVal && minUnitsVal > targetUnitsVal) {
    setHomeInputStatus("warn", "Minimum acceptable pages cannot exceed target pages.");
    $("liveChipsBar")?.classList.remove("hidden");
    if ($("clientAdvBox")) $("clientAdvBox").open = true;
    return;
  }
  if (!STATE.user) {
    STATE.pendingAutoInstruction = instr;
    return openAuth(true);
  }
  if (STATE.profile?.role !== "client") {
    notify("Switch to a Client account to hire freelancers.");
    return openAuth(false);
  }

  _isStartingNegotiation = true;
  cancelPendingPreview();
  $("homeClarify").classList.add("hidden");
  setHomeInputStatus("processing", "Starting negotiation...");
  if ($("homeGoBtn")) $("homeGoBtn").disabled = true;
  if ($("homeGoSpinner")) $("homeGoSpinner").classList.remove("hidden");
  if ($("homeGoArrow")) $("homeGoArrow").classList.add("hidden");
  if ($("homeGoLabel")) $("homeGoLabel").textContent = "Starting negotiation...";
  try {
    const payload = { instruction: instr, provider: "auto", sync: false };
    if (finalBudget) payload.max_budget = finalBudget;
    if (chipDays) payload.max_days = chipDays;
    if (chipProject) payload.work_summary = chipProject;
    if (chipFlex) {
      payload.compromise_notes = chipFlex;
      payload.mandatory_deliverables = chipFlex.split(",").map((x) => x.trim()).filter(Boolean);
    }
    if (targetUnitsVal) payload.target_units = targetUnitsVal;
    if (minUnitsVal) payload.min_units = minUnitsVal;
    if (_dirtyChips.has("chipRevisions") && $("chipRevisions")?.value !== "") payload.revisions = Number($("chipRevisions").value);
    if (_dirtyChips.has("chipSupport") && $("chipSupport")?.value !== "") payload.support_days = Number($("chipSupport").value);
    if ($("chipOptional")?.value.trim()) {
      payload.optional_deliverables = $("chipOptional").value.split(",").map((x) => x.trim()).filter(Boolean);
    }
    if ($("chipPayPref")?.value.trim()) payload.payment_terms = $("chipPayPref").value.trim();
    if ($("chipPriority")?.value) payload.priority = $("chipPriority").value;
    payload.requirement_priorities = {
      price: $("prioPrice")?.value || "must",
      delivery: $("prioDelivery")?.value || "important",
      scope: $("prioScope")?.value || "important",
      revisions: $("prioRevisions")?.value || "flexible",
      support: $("prioSupport")?.value || "flexible",
    };

    const res = await api("/api/v2/negotiate-auto", { body: payload });
    STATE.lastAlternatives = res.alternatives || [];
    STATE.lastSuitableCount = res.suitable_count || 1;
    setHomeInputStatus("idle", "Describe your project or use voice input.");
    showView("viewSimulator");
    renderV2Simulator(res.view);
    if (!V2_STREAM_STOP_STATUSES.has(res.view.status)) {
      startV2Stream(res.view.neg_id);
    }
  } catch (e) {
    setHomeInputStatus("warn", "Add your budget to find better matches.");
    $("homeClarify").classList.remove("hidden");
    $("homeClarify").innerHTML = `
      <strong>One quick detail needed:</strong>
      <p style="margin:6px 0;">${esc(e.message)}</p>
      <div class="row">
        <input id="homeClarifyBudget" type="number" min="500" placeholder="Max budget (INR), e.g. 21000" style="width:220px; margin:0;">
        <button type="button" class="pill primary" id="homeClarifyGo">Negotiate for Me</button>
      </div>
    `;
    $("homeClarifyGo").onclick = () => runHomeNegotiateAuto($("homeClarifyBudget").value);
  } finally {
    _isStartingNegotiation = false;
    if ($("homeGoBtn")) $("homeGoBtn").disabled = false;
    if ($("homeGoSpinner")) $("homeGoSpinner").classList.add("hidden");
    if ($("homeGoArrow")) $("homeGoArrow").classList.remove("hidden");
    if ($("homeGoLabel")) $("homeGoLabel").textContent = "Negotiate for Me";
  }
}

if ($("homeGoBtn")) $("homeGoBtn").onclick = () => runHomeNegotiateAuto(null);

// ------------------------------------------------------------ Direct Client-Freelancer Messaging ---
let _msgConvs = [];
let _activeConvId = null;
let _activeConvMeta = null;
let _lastMsgId = 0;
let _msgPollTimer = null;

function stopMessagesPoll() {
  if (_msgPollTimer) {
    clearInterval(_msgPollTimer);
    _msgPollTimer = null;
  }
}

async function refreshUnreadMessagesBadge() {
  if (!STATE.user) {
    if ($("msgUnreadBadge")) $("msgUnreadBadge").classList.add("hidden");
    return;
  }
  try {
    const res = await api("/api/messages/unread-count");
    const cnt = Number(res.unread_count || 0);
    if ($("msgUnreadBadge")) {
      $("msgUnreadBadge").textContent = String(cnt);
      $("msgUnreadBadge").classList.toggle("hidden", cnt === 0);
    }
  } catch { /* ignore */ }
}

function renderMsgBubbleEl(m) {
  const mine = STATE.user && m.sender_id === STATE.user.id;
  const when = new Date((m.created_at || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const wrap = document.createElement("div");
  wrap.className = `msg-bubble-wrap ${mine ? "mine" : "theirs"}`;
  wrap.dataset.msgId = String(m.id);

  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";
  bubble.textContent = m.message;

  const meta = document.createElement("div");
  meta.className = "msg-bubble-time";
  const status = mine ? (m.read_at ? " · Read" : " · Sent") : "";
  meta.textContent = `${m.sender_name || ""} · ${when}${status}`;

  wrap.appendChild(bubble);
  wrap.appendChild(meta);
  return wrap;
}

function renderConversationList() {
  const listEl = $("msgConvList");
  if (!listEl) return;
  if (!_msgConvs.length) {
    listEl.innerHTML = `<p class="hint" style="padding:14px;">No conversations yet.</p>`;
    return;
  }
  listEl.innerHTML = _msgConvs.map((c) => {
    const peer = STATE.user && c.client_id === STATE.user.id ? c.freelancer_name : c.client_name;
    const unread = Number(c.unread_count || 0);
    const active = c.id === _activeConvId ? "active" : "";
    return `
      <button type="button" class="msg-conv-item ${active}" data-conv-id="${c.id}">
        <div class="row" style="justify-content:space-between;">
          <strong style="font-size:13px;">${esc(peer)}</strong>
          ${unread ? `<span class="badge warn">${unread}</span>` : ""}
        </div>
        <div class="hint" style="font-size:12px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(c.service_title || "Direct Inquiry")}</div>
      </button>
    `;
  }).join("");
  listEl.querySelectorAll("[data-conv-id]").forEach((btn) => {
    btn.onclick = () => selectConversation(Number(btn.dataset.convId));
  });
}

async function selectConversation(convId, incremental = false) {
  _activeConvId = convId;
  renderConversationList();
  try {
    const afterId = incremental ? _lastMsgId : 0;
    const data = await api(`/api/messages/conversations/${convId}?after_id=${afterId}`);
    const conv = data.conversation;
    _activeConvMeta = conv;
    const peer = STATE.user && conv.client_id === STATE.user.id ? conv.freelancer_name : conv.client_name;
    if ($("msgPeerAvatar")) $("msgPeerAvatar").textContent = (peer || "?").slice(0, 1).toUpperCase();
    if ($("msgPeerName")) $("msgPeerName").textContent = peer || "Participant";
    if ($("msgPeerSub")) $("msgPeerSub").textContent = `${conv.service_title || "Direct Inquiry"} · Private human chat`;

    const ctxBtn = $("msgContextNegBtn");
    if (ctxBtn) {
      if (conv.neg_id) {
        ctxBtn.classList.remove("hidden");
        ctxBtn.textContent = "Return to Negotiation";
        ctxBtn.onclick = () => {
          $("messagesDialog")?.close();
          stopMessagesPoll();
          openV2Simulation(conv.neg_id);
        };
      } else if (conv.service_id && STATE.profile?.role === "client") {
        ctxBtn.classList.remove("hidden");
        ctxBtn.textContent = "Start AI Negotiation";
        ctxBtn.onclick = () => {
          $("messagesDialog")?.close();
          stopMessagesPoll();
          startNegotiation(conv.service_id);
        };
      } else {
        ctxBtn.classList.add("hidden");
      }
    }

    const thread = $("msgThread");
    if (thread) {
      if (!incremental) {
        thread.innerHTML = "";
        _lastMsgId = 0;
      }
      const msgs = data.messages || [];
      if (!msgs.length && !incremental) {
        thread.innerHTML = `<p class="hint" style="margin:auto;">No messages yet. Say hello to start discussing scope or terms.</p>`;
      } else if (msgs.length) {
        if (!incremental && thread.querySelector("p.hint")) thread.innerHTML = "";
        const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80;
        msgs.forEach((m) => {
          if (!thread.querySelector(`[data-msg-id="${m.id}"]`)) {
            thread.appendChild(renderMsgBubbleEl(m));
          }
          _lastMsgId = Math.max(_lastMsgId, Number(m.id));
        });
        if (!incremental || nearBottom) {
          thread.scrollTop = thread.scrollHeight;
        }
      }
    }
    await api(`/api/messages/conversations/${convId}/read`, { method: "POST" });
    refreshUnreadMessagesBadge();
  } catch (e) {
    if ($("msgStatusLine")) $("msgStatusLine").textContent = e.message || "Could not load conversation.";
  }
}

async function openDirectChat(opts = {}) {
  if (!STATE.user) return openAuth(true);
  const dlg = $("messagesDialog");
  if (!dlg) return;
  try {
    if (opts.convId) {
      _activeConvId = Number(opts.convId);
    } else if (opts.serviceId || opts.projectId || opts.targetUserId) {
      const created = await api("/api/messages/conversations", {
        body: {
          service_id: opts.serviceId || null,
          project_id: opts.projectId || null,
          neg_id: opts.negId || null,
          target_user_id: opts.targetUserId || null,
        },
      });
      _activeConvId = created.conversation.id;
    }
    const listRes = await api("/api/messages/conversations");
    _msgConvs = listRes.conversations || [];
    if (!_activeConvId && _msgConvs.length) _activeConvId = _msgConvs[0].id;
    renderConversationList();
    if (!dlg.open) dlg.showModal();
    if (_activeConvId) await selectConversation(_activeConvId, false);
    stopMessagesPoll();
    _msgPollTimer = setInterval(async () => {
      if (!dlg.open) { stopMessagesPoll(); return; }
      if (_activeConvId) await selectConversation(_activeConvId, true);
    }, 2000);
  } catch (e) {
    notify(e.message || "Could not open messages.", "error");
  }
}

if ($("navMessagesBtn")) $("navMessagesBtn").onclick = () => openDirectChat({});
if ($("closeMessagesDlg")) {
  $("closeMessagesDlg").onclick = () => {
    stopMessagesPoll();
    $("messagesDialog")?.close();
  };
}
if ($("msgRefreshBtn")) {
  $("msgRefreshBtn").onclick = async () => {
    const res = await api("/api/messages/conversations");
    _msgConvs = res.conversations || [];
    renderConversationList();
    if (_activeConvId) await selectConversation(_activeConvId, true);
  };
}
if ($("msgInput")) {
  $("msgInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("msgComposeForm")?.requestSubmit();
    }
  });
}
if ($("msgComposeForm")) {
  $("msgComposeForm").onsubmit = async (e) => {
    e.preventDefault();
    if (!_activeConvId) {
      if ($("msgStatusLine")) $("msgStatusLine").textContent = "Select a conversation first.";
      return;
    }
    const txt = ($("msgInput")?.value || "").trim();
    if (!txt) return;
    const clientMsgId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    $("msgSendBtn").disabled = true;
    if ($("msgStatusLine")) $("msgStatusLine").textContent = "Sending...";
    try {
      await api(`/api/messages/conversations/${_activeConvId}/messages`, {
        body: { message: txt, client_message_id: clientMsgId },
      });
      $("msgInput").value = "";
      if ($("msgStatusLine")) $("msgStatusLine").textContent = "Delivered";
      await selectConversation(_activeConvId, true);
    } catch (err) {
      if ($("msgStatusLine")) $("msgStatusLine").textContent = `Send failed (${err.message}). Press Send to retry.`;
    } finally {
      $("msgSendBtn").disabled = false;
    }
  };
}
if ($("navBrowseOpt")) {
  $("navBrowseOpt").onclick = (ev) => {
    ev.preventDefault();
    if ($("profileMenu")) $("profileMenu").open = false;
    if (!STATE.user) return openAuth(true);
    if (STATE.profile?.role !== "client") {
      notify("Freelancer Dashboard is restricted to Freelancer accounts.");
      return openRoleHome();
    }
    showView("viewBrowse", { navKey: "home" });
    setTriStep(1);
    const det = $("browseDiscoveryBox");
    if (det) { det.open = true; det.scrollIntoView({ behavior: "smooth" }); }
  };
}

// ------------------------------------------------------------ Navigation & Init ---
if ($("brandHome")) {
  $("brandHome").onclick = (e) => {
    e.preventDefault();
    openRoleHome();
  };
}
if ($("navHomeBtn")) $("navHomeBtn").onclick = () => openRoleHome();
$("navClient").onclick = loadClientDashboard;
$("navFreelancer").onclick = () => loadFreelancerDashboard({ navKey: "freelancerDash" });
if ($("navIncomingNegs")) $("navIncomingNegs").onclick = () => loadFreelancerDashboard({ focusInbox: true, navKey: "freelancerInbox" });
if ($("navNotifs")) $("navNotifs").onclick = loadNotifications;
if ($("guestSignInBtn")) $("guestSignInBtn").onclick = () => openAuth(false);
if ($("guestClientBtn")) {
  $("guestClientBtn").onclick = () => {
    openAuth(true);
    setTimeout(() => { if ($("dlgRole")) $("dlgRole").value = "client"; }, 20);
  };
}
if ($("guestFreelancerBtn")) {
  $("guestFreelancerBtn").onclick = () => {
    openAuth(true);
    setTimeout(() => { if ($("dlgRole")) $("dlgRole").value = "freelancer"; }, 20);
  };
}
if ($("heroCompareBtn")) $("heroCompareBtn").onclick = () => startNegotiation(null, "one_to_many");
if ($("clientCompareBtn")) $("clientCompareBtn").onclick = () => startNegotiation(null, "one_to_many");
$("clientBrowseBtn").onclick = () => openRoleHome();
$("backToBrowse").onclick = () => openRoleHome();
$("backToDash").onclick = () => (STATE.profile?.role === "freelancer" ? loadFreelancerDashboard() : loadClientDashboard());
if ($("heroExplore")) $("heroExplore").onclick = () => $("servicesGrid").scrollIntoView({ behavior: "smooth" });
$("heroPublish").onclick = () => {
  if (!STATE.user) {
    openAuth(true);
    setTimeout(() => { if ($("dlgRole")) $("dlgRole").value = "freelancer"; }, 20);
  } else {
    loadFreelancerDashboard();
  }
};
$("searchBtn").onclick = loadServices;
$("searchInput").addEventListener("keydown", (e) => { if (e.key === "Enter") loadServices(); });
$("ragAskBtn").onclick = async () => {
  const q = $("ragInput").value.trim();
  if (!q) return;
  $("ragFilter").textContent = "";
  $("ragAnswer").textContent = "Searching TruWork catalog...";
  $("ragCards").innerHTML = "";
  try {
    const res = await api("/api/marketplace/ask", { body: { question: q } });
    $("ragFilter").textContent = res.filter_applied ? `Interpreted filter: ${res.filter_applied}` : "";
    $("ragAnswer").textContent = res.answer;
    if (res.clarification?.options?.length) {
      $("ragCards").innerHTML = res.clarification.options.map((opt) =>
        `<button type="button" class="pill" data-clarify="${esc(opt)}">${esc(opt)}</button>`
      ).join("");
      $("ragCards").querySelectorAll("[data-clarify]").forEach((b) => {
        b.onclick = () => {
          $("ragInput").value = `${q.replace(/\d[\d,\s]*/g, "").trim()} ${b.dataset.clarify}`.trim();
          $("ragAskBtn").click();
        };
      });
      return;
    }
    const sources = res.sources || [];
    if (sources.length) {
      $("ragCards").innerHTML = sources.map((s) => `
        <article class="rag-card">
          <strong>${esc(s.title)}</strong>
          <span class="hint">by ${esc(s.freelancer_name)}</span>
          <div class="hint">${inr(s.base_price)} · ${esc(s.delivery_days)} days · ${esc(s.revisions)} revisions</div>
          <span class="badge">Source: Service #${esc(s.service_id)}</span>
          <button type="button" class="pill" data-rag-svc="${esc(s.service_id)}" style="margin-top:4px;">View Service</button>
        </article>
      `).join("");
      $("ragCards").querySelectorAll("[data-rag-svc]").forEach((b) => {
        b.onclick = () => openServiceDetail(Number(b.dataset.ragSvc));
      });
    }
  } catch (e) {
    $("ragAnswer").textContent = e.message;
  }
};
$("ragInput").addEventListener("keydown", (e) => {
  if (e.key === "Tab" && !$("ragInput").value.trim()) {
    e.preventDefault();
    $("ragInput").value = "Which web developers offer services below ₹25,000?";
    return;
  }
  if (e.key === "Enter") $("ragAskBtn").click();
});

(function initVoice(btnId, inputId, statusId) {
  const btn = $(btnId);
  const status = $(statusId);
  if (!btn || !status) return;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    btn.disabled = true;
    status.textContent = "Voice input is not supported in this browser. Type your question instead.";
    return;
  }
  let rec = null;
  let listening = false;
  const stopListening = () => {
    if (rec && listening) {
      try { rec.stop(); } catch { /* ignore */ }
    }
  };
  window.addEventListener("pagehide", stopListening);
  window.addEventListener("beforeunload", stopListening);

  btn.onclick = () => {
    if (listening) {
      stopListening();
      return;
    }
    rec = new SR();
    rec.lang = "en-IN";
    rec.interimResults = true;
    rec.continuous = false;
    const base = $(inputId).value.trim();
    let finalText = base ? base + " " : "";

    rec.onstart = () => {
      listening = true;
      btn.textContent = "⏹️ Stop";
      btn.setAttribute("aria-pressed", "true");
      status.textContent = "Listening… speak clearly, then click Stop or edit the text.";
    };
    rec.onresult = (ev) => {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const t = ev.results[i][0].transcript;
        if (ev.results[i].isFinal) finalText += t + " ";
        else interim += t;
      }
      $(inputId).value = (finalText + interim).trim();
    };
    rec.onerror = (ev) => {
      if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
        status.textContent = "Microphone permission denied. You can still type your question.";
      } else if (ev.error === "no-speech") {
        status.textContent = "No speech detected. Try again or type your question.";
      } else {
        status.textContent = `Voice input error (${ev.error}). You can still type your question.`;
      }
    };
    rec.onend = () => {
      listening = false;
      btn.textContent = btnId === "ragMicBtn" ? "🎙️ Voice" : "🎙️ Speak";
      btn.setAttribute("aria-pressed", "false");
      if (!status.textContent.includes("denied") && !status.textContent.includes("No speech") && !status.textContent.includes("error")) {
        status.textContent = $(inputId).value.trim() ? "Speech captured. Edit if needed before submitting." : "";
      }
    };
    rec.start();
  };
})("ragMicBtn", "ragInput", "ragVoiceStatus");
(function wireBriefVoice() {
  const homeBtn = $("homeNlMicBtn");
  const homeLabel = $("homeMicLabel");
  const homeWave = $("homeWave");
  const homeStatus = $("homeNlStatus");
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;

  if (homeBtn && homeStatus) {
    if (!SR) {
      homeBtn.disabled = true;
      homeStatus.textContent = "Voice unavailable in this browser.";
    } else {
      let rec = null;
      let listening = false;
      const stop = () => { if (rec && listening) try { rec.stop(); } catch { /* ignore */ } };
      window.addEventListener("pagehide", stop);
      homeBtn.onclick = () => {
        if (listening) { stop(); return; }
        rec = new SR();
        rec.lang = "en-IN";
        rec.interimResults = true;
        const base = $("homeNlInput").value.trim();
        let finalText = base ? base + " " : "";
        rec.onstart = () => {
          listening = true;
          cancelPendingPreview();
          homeBtn.classList.add("recording");
          homeBtn.setAttribute("aria-pressed", "true");
          if (homeLabel) homeLabel.textContent = "Stop";
          if (homeWave) homeWave.classList.remove("hidden");
          setHomeInputStatus("listening", "Listening...");
        };
        rec.onresult = (ev) => {
          let interim = "";
          for (let i = ev.resultIndex; i < ev.results.length; i++) {
            const t = ev.results[i][0].transcript;
            if (ev.results[i].isFinal) finalText += t + " ";
            else interim += t;
          }
          $("homeNlInput").value = (finalText + interim).trim();
          autoResizeHomeInput();
        };
        rec.onerror = (ev) => {
          setHomeInputStatus(
            "warn",
            ev.error === "not-allowed"
              ? "Microphone permission denied. Type your requirement instead."
              : (ev.error === "no-speech" ? "No speech detected." : `Voice error: ${ev.error}`)
          );
        };
        rec.onend = () => {
          listening = false;
          homeBtn.classList.remove("recording");
          homeBtn.setAttribute("aria-pressed", "false");
          if (homeLabel) homeLabel.textContent = "Speak";
          if (homeWave) homeWave.classList.add("hidden");
          if ($("homeNlInput").value.trim()) {
            runLiveExtraction();
          } else {
            setHomeInputStatus("idle", "Describe your project or use voice input.");
          }
        };
        rec.start();
      };
    }
  }

  const wireSimpleVoice = (btnId, inputId, statusId, onDone) => {
    const btn = $(btnId);
    const status = $(statusId);
    if (!btn || !status) return;
    if (!SR) { btn.disabled = true; return; }
    btn.onclick = () => {
      const rec = new SR();
      rec.lang = "en-IN";
      status.textContent = "Listening...";
      rec.onresult = (ev) => {
        $(inputId).value = Array.from(ev.results).map((r) => r[0].transcript).join(" ").trim();
        status.textContent = "Speech captured.";
        if (onDone) onDone();
      };
      rec.onerror = (ev) => { status.textContent = `Voice error: ${ev.error}`; };
      rec.start();
    };
  };
  wireSimpleVoice("nlBriefMicBtn", "nlBriefInput", "nlBriefStatus");
  wireSimpleVoice("flNlMicBtn", "flNlInput", "flClarify", autoExtractFreelancerNl);
})();
window.addEventListener("popstate", (ev) => {
  if (!STATE.authResolved) return;
  STATE.handlingPopState = true;
  try {
    const st = ev.state || {};
    const target = st.view;
    if (target && isViewAllowedForRole(target)) {
      if (target === "viewClientDash") loadClientDashboard();
      else if (target === "viewFreelancerDash") loadFreelancerDashboard({ push: false, navKey: st.navKey || "home" });
      else if (target === "viewNotifications") loadNotifications();
      else if (target === "viewBrowse") { showView("viewBrowse", { push: false, navKey: "home" }); setTriStep(1); loadServices(); }
      else showView(target, { push: false, navKey: st.navKey || "home" });
    } else {
      openRoleHome({ push: false });
    }
  } finally {
    STATE.handlingPopState = false;
  }
});

(async function init() {
  try {
    const meta = await api("/api/marketplace/meta");
    STATE.categories = meta.categories;
    STATE.razorpayConfigured = meta.razorpay_configured;
    renderCategories();
    await refreshMe();
    await routeAfterAuth({ push: false });
  } catch {
    STATE.authResolved = true;
    showView("viewGuestHome", { push: false, navKey: "home" });
  }
})();
