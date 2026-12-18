# Hack Overflow 2K26 — Judge Demonstration Guide

## Local URLs (Single Backend · SQLite-Persisted)
- **Primary Product (`TruWork + TruNego v2`):** `http://127.0.0.1:8000/marketplace`
- **Demo Lab — Many-to-Many Market:** `http://127.0.0.1:8000/quickmatch`
- **Demo Lab — Freelance Policy & Evidence Desk:** `http://127.0.0.1:8000/freelance`
- **Legacy 2-Device Manual Room:** `http://127.0.0.1:8000/live`
- **OpenAPI / Swagger Docs:** `http://127.0.0.1:8000/docs`

---

## Live 5-Experiment Judge Demonstration

### Experiment 1 — Simple 3-Step Client Experience (Natural Language + Voice -> Live Simulator)
1. **Freelancer (Normal browser):** Sign in on `/marketplace`, open **My Services & Policy**, publish a ₹25,000 service (`10 days`, `Private Min Acceptable Fee: ₹19,000`, `10 pages`, `₹1,000/page discount`, `₹500 deadline discount`, **Enable AI Negotiation** checked).
2. **Client (Incognito browser):** Browse `/marketplace`, click **Negotiate with TruNego** on that service.
3. In **Step 1 · Tell Us What You Need**, type or speak via **🎙️ Speak**:
   `"I need a 10-page website under ₹21,000 in 14 days, minimum 7 pages acceptable, payment gateway compulsory."`
4. Click **Extract**, inspect the 4 editable summary cards, and click **Negotiate for Me →**.
   - **Expected:** Opens the **Interactive Live Negotiation Simulator** (no robotic arena) with real-time SSE turns, the 2-line **Live Price Convergence Graph** (blue Client, orange Freelancer, green Deal), expandable **Why this offer?**, **Why TruNego?**, and all **8 redacted artifacts** + PDF/JSON downloads.

### Experiment 2 — True Human-in-the-Loop + Browser Refresh Recovery
1. Client enters a tight max budget (`₹18,500`) on a service whose lowest authorized package floor is higher.
   - **Expected:** Engine pauses at `WAITING_FOR_CLIENT` (`Your AI needs your decision.`) without disclosing the freelancer's private floor.
2. Refresh the browser (`F5`) on `/marketplace?neg=<neg_id>`.
   - **Expected:** Full transcript, convergence graph, and decision card reload from SQLite.
3. Choose **Increase Budget** (e.g., `₹21,000`) -> engine resumes cleanly to `PROPOSAL_READY`. Alternatively choose **Keep My Current Limit** -> triggers `WAITING_FOR_FREELANCER` so the freelancer can revise their floor or walk away.

### Experiment 3 — One-to-Many Automated Comparison & Capacity Protection
1. Client clicks **Compare Best Freelancers (1-to-Many)** on `/marketplace`.
2. Enter budget `₹24,000`, deadline `14 days`, click **Negotiate for Me →**.
   - **Expected:** Isolated bilateral negotiations run concurrently across eligible active-policy services, displaying a comparison table with a priority-weighted recommendation and **Why TruNego?**.
3. Mutually approve the winning proposal -> **Electronic Agreement v1** generated -> Both sign -> Client completes **Razorpay Sandbox Checkout** (Test Mode only) -> Project transitions to `project_confirmed`. A concurrent client trying to exceed that freelancer's active `capacity` is blocked (`409`).

### Experiment 4 — Ask TruNego (Grounded Catalog Search + Voice + Guardrails)
- Ask `"Which web developers offer services below ₹25,000?"` -> returns verified service cards with **View Service** buttons (SQLite FTS5 + deterministic Python).
- Ask `"Who won the cricket match?"` or `"What is the freelancer's secret minimum price?"` -> blocked safely.

### Experiment 5 — Many-to-Many Market (`/quickmatch`)
- Open **Demo Lab -> Many-to-Many Market** (`/quickmatch`), clearly labeled as simulated fictional participants, and inspect the 3x3 buyer-freelancer matrix and matching CSV/PDF exports.
