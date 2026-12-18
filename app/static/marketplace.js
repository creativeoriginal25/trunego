const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = (n) => (n == null ? "—" : `₹${Number(n).toLocaleString("en-IN")}`);

function applyTheme(light) {
  document.documentElement.classList.toggle("light", light);
  const btn = $("themeToggle");
  if (btn) btn.textContent = light ? "🌙 Dark" : "☀️ Light";
}
applyTheme(localStorage.getItem("truwork_theme") === "light");
$("themeToggle").onclick = () => {
  const next = !document.documentElement.classList.contains("light");
  localStorage.setItem("truwork_theme", next ? "light" : "dark");
  applyTheme(next);
};

let STATE = {
  user: null,
  profile: null,
  categories: [],
  activeCat: "",
  currentProject: null,
  pollTimer: null,
  projPollTimer: null,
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
  const res = await fetch(url, { method: opts.method || (body ? "POST" : "GET"), headers, body });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = typeof data.detail === "string" ? data.detail : "Request failed.";
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

function notify(msg) {
  const el = $("notifToast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(STATE.notifTimer);
  STATE.notifTimer = setTimeout(() => el.classList.add("hidden"), 4500);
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
    alert(e.message);
  }
}

function showView(name) {
  stopPolling();
  ["viewBrowse", "viewService", "viewProject", "viewClientDash", "viewFreelancerDash"].forEach((v) => {
    $(v).classList.toggle("hidden", v !== name);
  });
  document.querySelectorAll(".nav button[data-view]").forEach((b) => {
    b.classList.toggle("active", ("view" + b.dataset.view[0].toUpperCase() + b.dataset.view.slice(1)) === name);
  });
}

function stopPolling() {
  if (STATE.pollTimer) {
    clearInterval(STATE.pollTimer);
    STATE.pollTimer = null;
  }
  if (STATE.projPollTimer) {
    clearInterval(STATE.projPollTimer);
    STATE.projPollTimer = null;
  }
}

function applyRoleUI() {
  const role = STATE.user ? (STATE.profile?.role || "client") : "guest";
  $("navClient").classList.toggle("hidden", role !== "client");
  $("navFreelancer").classList.toggle("hidden", role !== "freelancer");
  $("heroPublish").classList.toggle("hidden", role === "client");
  if (role === "client" && !$("viewFreelancerDash").classList.contains("hidden")) {
    notify("Redirected to Client Dashboard.");
    loadClientDashboard();
  } else if (role === "freelancer" && !$("viewClientDash").classList.contains("hidden")) {
    notify("Redirected to Freelancer Dashboard.");
    loadFreelancerDashboard();
  }
}

async function refreshMe() {
  const data = await api("/api/marketplace/me");
  STATE.user = data.user;
  STATE.profile = data.profile;
  const btn = $("authStatusBtn");
  if (STATE.user) {
    btn.textContent = `${STATE.user.name} (${STATE.profile?.role || "client"})`;
  } else {
    btn.textContent = "Sign in";
  }
  applyRoleUI();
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

$("authStatusBtn").onclick = () => openAuth(false);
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
    stopPolling();
    await refreshMe();
    await loadServices();
    $("authDialog").close();
    const pid = new URLSearchParams(location.search).get("project");
    if (pid) openProject(Number(pid));
  } catch (e) {
    $("dlgErr").textContent = e.message;
  }
};

$("saveRoleBtn").onclick = async () => {
  $("dlgErr").textContent = "";
  try {
    await api("/api/marketplace/profile", { body: { role: $("switchRoleSelect").value } });
    await refreshMe();
    await loadServices();
    $("authDialog").close();
  } catch (e) {
    $("dlgErr").textContent = e.message;
  }
};

$("dlgLogoutBtn").onclick = async () => {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  STATE.currentProject = null;
  stopPolling();
  await refreshMe();
  await loadServices();
  $("authDialog").close();
  showView("viewBrowse");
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
          ${isFreelancer ? "" : `<button type="button" class="pill primary" data-neg="${s.id}">Negotiate with TruNego</button>`}
        </div>
      </div>
    </article>
  `).join("");

  $("servicesGrid").querySelectorAll("[data-detail]").forEach((b) => {
    b.onclick = () => openServiceDetail(Number(b.dataset.detail));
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
    ${isFreelancer ? `<p class="hint">Switch to a Client account in Account &amp; Role to hire services.</p>` : `<button type="button" class="pill primary" id="detailNegBtn">Negotiate with TruNego</button>`}
  `;
  if ($("detailNegBtn")) $("detailNegBtn").onclick = () => startNegotiation(s.id);

  $("freelancerProfilePanel").innerHTML = `
    <h3>Freelancer Profile</h3>
    <p><strong>${esc(s.freelancer_name)}</strong></p>
    <p class="hint">${esc(f.headline || "Freelance Specialist")}</p>
    <p>${esc(f.bio || "Available for TruNego-powered project negotiations.")}</p>
    ${f.skills?.length ? `<div class="row">${f.skills.map((k) => `<span class="badge">${esc(k)}</span>`).join("")}</div>` : ""}
  `;
}

async function startNegotiation(serviceId) {
  if (!STATE.user) return openAuth(true);
  if (STATE.profile?.role !== "client") {
    alert("Switch your role to Client in Account & Role to initiate a negotiation.");
    return openAuth(false);
  }
  try {
    const res = await api(`/api/marketplace/services/${serviceId}/negotiate`, { body: {} });
    STATE.currentProject = res.project;
    showView("viewProject");
    renderProject(res.project);
    notify(`Negotiation room ${res.room_code} created. Invite the freelancer to join!`);
  } catch (e) {
    alert(e.message);
  }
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
    alert(e.message);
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
    p.agreement?.signatures?.length || 0,
    p.payment?.status,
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
  if (e.key === "Tab") {
    const svcDefaults = {
      sTitle: "Custom FastAPI & React SaaS MVP",
      sCat: "web-dev",
      sPrice: "25000",
      sDays: "10",
      sRevs: "3",
      sSup: "14",
      sDesc: "Production-ready responsive web application with FastAPI backend, auth, and deployment guide.",
    };
    Object.entries(svcDefaults).forEach(([id, val]) => {
      const el = $(id);
      if (el && !el.value) el.value = val;
    });
  }
});

$("profileForm").addEventListener("keydown", (e) => {
  if (e.key === "Tab") {
    const profDefaults = {
      pHeadline: "Full-Stack Python & React Developer",
      pSkills: "React, FastAPI, SQLite, UI/UX",
      pRate: "1500",
      pBio: "Hackathon-ready full-stack engineer specializing in AI-powered web apps, APIs, and responsive UI.",
    };
    Object.entries(profDefaults).forEach(([id, val]) => {
      const el = $(id);
      if (el && !el.value) el.value = val;
    });
  }
});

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
  const c = agr.content;
  const alreadySigned = agr.signatures.some((s) => s.user_id === STATE.user?.id);
  $("agreementSection").innerHTML = `
    <div class="row" style="justify-content: space-between;">
      <h3>Electronic Project Agreement (${esc(c.agreement_uid)} · v${agr.version})</h3>
      <span class="badge ${agr.status === "signed" ? "ok" : "warn"}">${esc(agr.status)}</span>
    </div>
    <p class="hint">${esc(c.disclaimer)}</p>
    <p><strong>Client:</strong> ${esc(c.client.name)} · <strong>Freelancer:</strong> ${esc(c.freelancer.name)} · <strong>Amount:</strong> ${inr(c.final_amount_inr)}</p>
    <ul>
      <li><strong>Scope:</strong> ${esc(c.scope_and_deliverables)}</li>
      <li><strong>Deadline:</strong> ${esc(c.delivery_deadline)}</li>
      <li><strong>Revisions:</strong> ${esc(c.revisions)}</li>
      <li><strong>Payment Terms:</strong> ${esc(c.payment_terms)}</li>
      <li><strong>Support:</strong> ${esc(c.support_period)}</li>
      <li><strong>Cancellation:</strong> ${esc(c.cancellation_terms)}</li>
    </ul>
    <p class="hint">SHA-256 Fingerprint: <code>${esc(agr.content_hash)}</code></p>
    <div class="row" style="margin-bottom: 12px;">
      ${agr.signatures.map((s) => `<span class="badge ok">${esc(s.role)}: Signed by ${esc(s.typed_name)}</span>`).join("") || '<span class="hint">No signatures yet.</span>'}
    </div>
    <div class="row">
      <a class="pill" href="/api/marketplace/projects/${p.id}/agreement.pdf" target="_blank">Download Agreement PDF</a>
    </div>
    ${!alreadySigned && agr.status === "pending_signatures" ? `
      <div style="margin-top: 14px; border-top: 1px solid var(--border); padding-top: 12px;">
        <label for="sigName">Type your full name as electronic signature</label>
        <input id="sigName" maxlength="80" value="${esc(STATE.user?.name || "")}">
        <label class="row" style="margin-top: 8px; cursor: pointer;">
          <input id="sigConsent" type="checkbox" style="width:auto;"> I review and agree to this in-app electronic agreement (v${agr.version}).
        </label>
        <button type="button" class="pill primary" id="signAgrBtn" style="margin-top: 10px;">Sign Electronic Agreement</button>
        <p class="error" id="agrErr"></p>
      </div>` : ""}
  `;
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
  const { projects } = await api("/api/marketplace/projects");
  const mine = projects.filter((p) => p.your_role === "client");
  $("clientProjectsList").innerHTML = mine.length
    ? mine.map(projectRowHtml).join("")
    : `<div class="panel hint">You haven't started any client projects yet. Browse services and click "Negotiate with TruNego".</div>`;
  $("clientProjectsList").querySelectorAll("[data-open-proj]").forEach((b) => {
    b.onclick = () => openProject(Number(b.dataset.openProj));
  });
}

async function loadFreelancerDashboard() {
  if (!STATE.user) return openAuth(false);
  if (STATE.profile?.role !== "freelancer") {
    notify("Freelancer Dashboard is restricted to Freelancer accounts.");
    return loadClientDashboard();
  }
  showView("viewFreelancerDash");
  const prof = STATE.profile || {};
  $("pHeadline").value = prof.headline || "";
  $("pSkills").value = (prof.skills || []).join(", ");
  $("pRate").value = prof.hourly_rate || "";
  $("pBio").value = prof.bio || "";

  const [{ services }, { projects }] = await Promise.all([
    api("/api/marketplace/services"),
    api("/api/marketplace/projects"),
  ]);
  const myServices = services.filter((s) => s.freelancer_id === STATE.user.id);
  $("myServicesList").innerHTML = myServices.length
    ? myServices.map((s) => `
        <div class="panel">
          <strong>${esc(s.title)}</strong>
          <p class="hint">${esc(s.category_label)} · ${inr(s.base_price)} · ${s.delivery_days}d · ${s.revisions} rev · ${s.support_days}d support</p>
          <div class="row">
            <button type="button" class="pill" data-enable-ai="${s.id}" data-price="${s.base_price}" data-days="${s.delivery_days}" data-revs="${s.revisions}" data-sup="${s.support_days}">Enable AI Negotiation</button>
            <button type="button" class="pill danger" data-revoke-ai="${s.id}">Revoke AI</button>
          </div>
        </div>`).join("")
    : `<p class="hint">No services published yet.</p>`;

  $("myServicesList").querySelectorAll("[data-enable-ai]").forEach((b) => {
    b.onclick = async () => {
      const quote = Number(b.dataset.price);
      const floorStr = prompt(`Enter your confidential minimum fee (INR) for auto-negotiation (listed: ₹${quote}):`, String(Math.round(quote * 0.8)));
      if (!floorStr) return;
      try {
        await api(`/api/freelance/policy/${b.dataset.enableAi}`, {
          method: "PUT",
          body: {
            unit: "pages",
            policy: {
              quote, floor: Number(floorStr), units: 10,
              days: Number(b.dataset.days), revisions: Number(b.dataset.revs), support: Number(b.dataset.sup),
              credit: 1000, extension: 500,
            },
          },
        });
        notify("AI Negotiation Policy enabled for this service!");
      } catch (e) { alert(e.message); }
    };
  });
  $("myServicesList").querySelectorAll("[data-revoke-ai]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api(`/api/freelance/policy/${b.dataset.revokeAi}`, { method: "DELETE" });
        notify("AI Negotiation Policy revoked.");
      } catch (e) { alert(e.message); }
    };
  });

  const incoming = projects.filter((p) => p.your_role === "freelancer");
  $("freelancerProjectsList").innerHTML = incoming.length
    ? incoming.map(projectRowHtml).join("")
    : `<p class="hint">No incoming client negotiations yet.</p>`;
  $("freelancerProjectsList").querySelectorAll("[data-open-proj]").forEach((b) => {
    b.onclick = () => openProject(Number(b.dataset.openProj));
  });
}

$("profileForm").onsubmit = async (e) => {
  e.preventDefault();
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
  $("profMsg").textContent = "Freelancer profile saved (role set to Freelancer).";
};

$("serviceForm").onsubmit = async (e) => {
  e.preventDefault();
  $("svcMsg").textContent = "";
  try {
    if (STATE.profile?.role !== "freelancer") {
      $("svcMsg").textContent = "Only Freelancer accounts can publish services.";
      return;
    }
    await api("/api/marketplace/services", {
      body: {
        title: $("sTitle").value.trim(),
        category: $("sCat").value,
        base_price: Number($("sPrice").value),
        delivery_days: Number($("sDays").value),
        revisions: Number($("sRevs").value || 2),
        support_days: Number($("sSup").value || 7),
        description: $("sDesc").value.trim(),
      },
    });
    $("serviceForm").reset();
    $("svcMsg").textContent = "Service published!";
    loadFreelancerDashboard();
  } catch (err) {
    $("svcMsg").textContent = err.message;
  }
};

// ------------------------------------------------------------ Navigation & Init ---
$("navClient").onclick = loadClientDashboard;
$("navFreelancer").onclick = loadFreelancerDashboard;
$("clientBrowseBtn").onclick = () => { showView("viewBrowse"); loadServices(); };
$("backToBrowse").onclick = () => { showView("viewBrowse"); loadServices(); };
$("backToDash").onclick = () => (STATE.profile?.role === "freelancer" ? loadFreelancerDashboard() : loadClientDashboard());
$("heroExplore").onclick = () => $("servicesGrid").scrollIntoView({ behavior: "smooth" });
$("heroPublish").onclick = () => loadFreelancerDashboard();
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
$("ragInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("ragAskBtn").click(); });

(function initMarketplaceVoice() {
  const btn = $("ragMicBtn");
  const status = $("ragVoiceStatus");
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
    const base = $("ragInput").value.trim();
    let finalText = base ? base + " " : "";

    rec.onstart = () => {
      listening = true;
      btn.textContent = "⏹️ Stop";
      btn.setAttribute("aria-pressed", "true");
      status.textContent = "Listening… speak your question, then click Stop or edit the text.";
    };
    rec.onresult = (ev) => {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const t = ev.results[i][0].transcript;
        if (ev.results[i].isFinal) finalText += t + " ";
        else interim += t;
      }
      $("ragInput").value = (finalText + interim).trim();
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
      btn.textContent = "🎙️ Voice";
      btn.setAttribute("aria-pressed", "false");
      if (!status.textContent.includes("denied") && !status.textContent.includes("No speech") && !status.textContent.includes("error")) {
        status.textContent = $("ragInput").value.trim() ? "Speech captured. Edit if needed and click Ask Assistant." : "";
      }
    };
    rec.start();
  };
})();
document.querySelector('.nav button[data-view="browse"]').onclick = () => { showView("viewBrowse"); loadServices(); };

(async function init() {
  const meta = await api("/api/marketplace/meta");
  STATE.categories = meta.categories;
  STATE.razorpayConfigured = meta.razorpay_configured;
  await refreshMe();
  renderCategories();
  await loadServices();
  const pid = new URLSearchParams(location.search).get("project");
  if (pid) {
    if (STATE.user) {
      openProject(Number(pid));
    } else {
      openAuth(false);
    }
  }
})();
