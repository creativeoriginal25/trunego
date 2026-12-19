# TruNego + TruWork — Round 3 Qualifier Demo Guide

**Problem Statement:** PS-009 — Human-Controlled Multi-Agent Negotiation System  
**Local Application URL:** `http://127.0.0.1:8000/marketplace`

---

## 1. Quick Demo Setup (2 Browser Windows)

- **Browser Window A (Freelancer):** Normal browser at `http://127.0.0.1:8000/marketplace`
- **Browser Window B (Client):** Incognito / Private browser at `http://127.0.0.1:8000/marketplace`

---

## 2. Step-by-Step Round 3 Judge Demonstration

### Feature 1 — Editable Requirement & Service Forms (Client & Freelancer)
1. **Freelancer (Browser A):** Sign in / create a Freelancer account.
2. In **Describe with AI** (or click **Enter Manually**), type:
   `"I build websites for ₹25,000. My minimum acceptable fee is ₹19,000, and I deliver within 10 days."`
3. Editable fields auto-populate (`Service Title`, `Listed Price`, `Private Min Fee`, `Delivery Time`). Manually change **Listed Price** from `25000` to `26000` and confirm `Private Min Fee` (`19000`) stays confidential. Click **Save & Activate AI Agent**.
4. **Client (Browser B):** Sign in / create a Client account.
5. In **Describe with AI** (or **Enter Manually**), type:
   `"I need a 10-page e-commerce website within ₹25,000, delivered in 14 days with payment integration."`
6. Under **Review your requirements**, manually change **Maximum Budget (₹)** from `25000` to `22000`. Open **Advanced fields & priorities** to adjust **Target/Min Pages**, **Revisions**, **Support Period**, or **Negotiation Priority** (`Balanced outcome`, `Lowest price`, `Faster delivery`, `Maximum scope`).

### Feature 2 — Direct Client–Freelancer Messaging
1. **Client (Browser B):** Open **Explore Freelancers**, click **Message Freelancer** on the service card.
2. Send: `"Can you include payment integration?"` (Press `Enter`).
3. **Freelancer (Browser A):** Click the **Messages** icon in the top navbar (unread badge updates) and reply:
   `"Yes, I can include it with two revisions."`
4. **Client (Browser B):** Receives the reply automatically in-drawer without refreshing, then clicks **Start AI Negotiation** (or returns to the homepage and clicks **Negotiate for Me**).

### Feature 4 — Live Human Intervention During AI Negotiation
1. Watch **How the negotiation is happening** live round-by-round inside the simulator.
2. Click **Intervene** in the top bar (safely pauses the engine and increments `instruction_revision`).
3. Update **Maximum Budget** / **Priority** or type an instruction (`"Do not increase my budget. Try reducing optional pages."`) and click **Save & Resume Negotiation**.
4. Freelancer can similarly click **Intervene** to adjust their permitted terms and resume.

### Feature 3 — Mutually Editable, Versioned Electronic Agreement & PDF
1. Once the proposal reaches **Review Deal**, both Client and Freelancer click **Approve Deal** / **Approve Project**.
2. **Agreement v1** is generated (`POST /api/marketplace/projects/{id}/agreement`).
3. **Freelancer (Browser A):** Clicks **Edit Agreement**, changes **Final Agreed Amount** (`23000`), **Delivery Deadline** (`16 days`), **Support Period** (`30 days post-delivery`), and clicks **Propose Changes**.
4. **Client (Browser B):** Sees `"proposed changes to your agreement (v2)"` with a field-by-field **Previous vs Proposed** comparison table, proposes a counter-revision (**v3**), or clicks **Approve Changes**.
5. After both approve the same version, both type their full name, tick consent, and click **Sign Electronic Agreement** (`v1` signatures never authorize `v2`/`v3`).
6. Both click **Download PDF** to inspect the finalized signed agreement with SHA-256 hash.
7. **Client (Browser B):** Completes **Razorpay Sandbox Checkout** (`Test Mode Only`).

---

## 3. 90-Second Judge Presentation Script

> "In Round 2 we showed TruNego's autonomous multi-agent negotiation inside TruWork. Judges asked a critical question: *how do humans stay in control?*  
> Today we upgraded TruNego + TruWork into a **human-controlled AI negotiation system** with three capabilities:  
> First, **Editable Requirement Forms** — both clients and freelancers can dictate or type naturally, or switch to manual mode, edit any extracted field like budget or scope, and AI never overwrites manual edits.  
> Second, **Direct Client–Freelancer Messaging** — clients and freelancers can chat human-to-human before or during negotiation, stored in SQLite with unread badges and incremental sync, completely isolated from private AI limits.  
> Third, **Live Intervention & Mutually Editable Versioned Agreements** — either owner can pause and update AI instructions mid-negotiation with revision locking so stale AI turns cannot publish, and once a deal is approved, both parties can propose immutable agreement revisions with side-by-side diffs, requiring mutual approval, fresh signatures, and agreement-version-locked sandbox payment before project confirmation."
