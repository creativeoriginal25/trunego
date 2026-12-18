# Hack Overflow 2K26 — Judge Demonstration Guide (90 Seconds)

## Local URLs
- **Freelancer Policy & Two-Account Flow (`/freelance`):** `http://127.0.0.1:8000/freelance`
- **TruWork Marketplace (RAG, Rooms, E-Agreements, Razorpay Sandbox):** `http://127.0.0.1:8000/marketplace`
- **QuickMatch (1-to-1 & 3×3 Capacity-Aware Simulation, Bidding vs. Negotiation, 8 Artifacts):** `http://127.0.0.1:8000/quickmatch`
- **Swagger API Docs:** `http://127.0.0.1:8000/docs`

## 90-Second Live Workflow

### Part A — Two-Account Freelance Policy → TruWork Agreement & Sandbox Payment
1. **Browser 1 (Freelancer):** Sign in on `/marketplace`, publish a ₹25,000 service (`10 days, 2 revisions, 14d support`), then in **Freelancer Dashboard** click **Enable AI Negotiation** (or open `/freelance` → **Enable this policy** with confidential minimum ₹19,500).
2. **Browser 2 (Client):** Open `/freelance`, sign in as Client, select the service, enter requirements (e.g., max budget ₹21,000, 7–10 pages, up to 14 days), and click **Negotiate for me →**.
   - *Expected:* Multi-round negotiation runs (using `gemini:gemini-3.5-flash-lite` when Live Gemini is selected, or `rules` offline). Each turn shows its exact `source` (`rules` vs `gemini:...`).
3. **Mutual Approval → E-Agreement → Razorpay Sandbox:**
   - Both Client and Freelancer open **Proposals** (`GET /api/freelance/inbox`) and click **Approve proposal**.
   - Once both approve, a **Sign Agreement & Checkout →** link opens `/marketplace?project=<id>` with **Electronic Agreement v1** prefilled from the negotiated terms.
   - Both sign the agreement, download the **Agreement PDF**, and the Client completes **Razorpay Sandbox Checkout** (Test Mode only) → status updates to `project_confirmed`.

### Part B — Marketplace RAG Assistant & Voice Input (`/marketplace`)
- Ask *"Which web developers offer services below ₹25,000?"* → returns a natural sentence + grounded service cards with **View Service** buttons (powered by SQLite FTS5 + deterministic Python, not Gemini).
- Click **🎙️ Voice** (Chrome/Edge) to dictate a question into the box for review before clicking **Ask Assistant**.
- Ask *"Who won the cricket match?"* or *"What is the freelancer's secret minimum price?"* → blocked by domain/privacy guardrails.

### Part C — Many-to-Many & 8 Artifacts (`/quickmatch`)
- Select **Many-to-Many (3×3)** (fictional simulated participants clearly labeled) and click **Negotiate for Me →**.
- Inspect **Why TruNego? (Bidding vs. Negotiation)**, the **3×3 Matrix**, **View Artifacts (8)**, and download **Report PDF**, **Export JSON**, and **Matrix CSV**.
