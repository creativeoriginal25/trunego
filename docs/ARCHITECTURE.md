# TruNego + TruWork Architecture

## Implemented Architecture

```mermaid
flowchart LR
  U[Browser / Judge] -->|/quickmatch| QM[QuickMatch Router]
  U -->|/marketplace| TW[TruWork Router]
  U -->|/live, /account| TN[TruNego Rooms & Auth]
  QM --> FE[Freelance Scope-Price Engine]
  FE --> LG[LangGraph Negotiation Engine]
  TW --> RM[rooms.py]
  RM --> LG
  LG --> GR[guardrails.py]
  LG --> LLM[llm.py: Gemini / Mock]
  FE --> ART[artifacts.py]
  TW --> ART
  ART --> DB[(SQLite: data/trunego.db)]
  TW --> PAY[payments.py: Razorpay Sandbox]
```

## Components
- **FastAPI Server (`app/main.py`):** Serves static UIs and mounts `/api/marketplace`, `/api/quickmatch/*`, `/api/artifacts/*`, `/api/rooms/*`, `/api/auth/*`, and `/api/v1/negotiate`.
- **LangGraph Engine (`app/graph.py`):** Runs stateful multi-round buyer–seller negotiations with `interrupt()` support for human-in-the-loop approvals.
- **Guardrails (`app/guardrails.py`):** Deterministic checks (`LIMIT_BREACH`, `SECRET_LEAK`, `OVERPAY`, `EARLY_ACCEPT`, `CONSTRAINT_BREACH`).
- **Persistence (`app/store.py`, `app/marketplace_store.py`, `app/artifacts.py`):** SQLite database storing users, hashed sessions, marketplace entities, append-only negotiation events, constraint checks, and 8-part artifact records.

## Planned Future Improvements
- Migrate in-memory `rooms.ROOMS` to Redis/PostgreSQL for multi-worker horizontal scaling.
- Add real-time WebSockets alongside HTTP polling.
