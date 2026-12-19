# TruNego — Hybrid AI–Human Negotiation Demo Guide

**Local URL:** `http://127.0.0.1:8000/marketplace`  
**Problem Statement:** PS-009 — Autonomous Multi-Agent Negotiation with Live Human Takeover

---

## Architecture Overview

Each negotiation session (`trunego_sessions`) persists independent participant control modes (`client_control_mode`, `freelancer_control_mode` in `{'AI', 'HUMAN'}`), `turn_owner`, `offer_version`, `latest_offer_json`, `control_revision`, `instruction_revision`, and `control_history_json`.

- **Mode 1 (`AI ↔ AI`):** Both agents negotiate autonomously through Gemini / deterministic guardrails.
- **Mode 2 (`Human ↔ AI`):** Client takes control (`Take Control` or `Esc`), sends conversational questions or structured counteroffers, and Freelancer AI evaluates & responds dynamically.
- **Mode 3 (`AI ↔ Human`):** Freelancer takes control and counters manually while Client AI evaluates against client private bounds.
- **Mode 4 (`Human ↔ Human`):** Both participants negotiate directly inside the same session; zero AI turns are generated while both are manual; explicit `Accept Offer` creates a proposal using the same mutually editable Agreement & Sandbox Payment workflow.
- **Concurrency Protection:** Every AI turn captures `(instruction_revision, control_revision, offer_version)` before invoking Gemini and atomically re-verifies them under `store._lock` before committing—discarding any stale in-flight AI output after a human takeover or instruction edit.

---

## Two-Browser Live Demo Walkthrough

- **Browser A (Normal Window):** Freelancer account at `http://127.0.0.1:8000/marketplace`
- **Browser B (Incognito Window):** Client account at `http://127.0.0.1:8000/marketplace`

1. **Freelancer (Browser A):** Enter `"I develop e-commerce websites with payment integration for ₹25,000. My minimum fee is ₹19,000. I deliver within 10 days with three revisions."` and click **Activate My AI Agent**.
2. **Client (Browser B):** Enter `"I need an e-commerce website with payment integration. My budget is ₹24,000 and delivery within 14 days."` and click **Negotiate for Me**.
3. **AI ↔ AI:** Observe the initial AI rounds in the conversation stream (`Client AI` / `Freelancer AI` badges).
4. **Client Takeover (`Human ↔ AI`):** Press **`Esc`** (or click **Take Control**). Status switches to `"You are now negotiating manually. Your AI is paused."` while Freelancer receives `"Client took manual control."` via SSE.
5. **Conversational Question:** Client types `"Can you also include deployment?"` and hits `Enter`. Freelancer AI replies without consuming a negotiation round.
6. **Structured Counteroffer:** Client clicks **Make Offer**, sets Price `₹22,000`, Delivery `14` days, and clicks **Send Counteroffer**. Freelancer AI evaluates and responds.
7. **Freelancer Takeover (`Human ↔ Human`):** Freelancer clicks **Take Control**, exchanges a message with Client, and submits a structured counteroffer (`₹22,500`, `13` days).
8. **Hand Back to AI:** Client clicks **Hand Back to AI** (or uses **Edit Instructions** -> **Save & Resume AI**). Client AI evaluates the freelancer's latest offer cleanly without restarting from scratch.
9. **Deal -> Editable Agreement -> Sandbox Payment:** When a proposal is reached (or via **Accept Latest Offer**), both approve the deal, review/edit Agreement versions if desired, sign electronically, download the PDF, and verify Razorpay sandbox checkout.
10. **Evidence:** Expand **Evidence & reports** -> **View All 8 Artifacts** to inspect AI vs Human turn counts, `manual_takeovers`, `control_history`, and `human_wait_seconds`.
