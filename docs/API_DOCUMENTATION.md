# API Documentation

Interactive Swagger UI is available at `/docs`.

## Key Endpoints
- **Auth:** `POST /api/auth/signup`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/change-password`, `GET /api/auth/me`
- **QuickMatch (Freelancer-First):**
  - `GET /quickmatch` — 3-step QuickMatch UI
  - `GET /api/quickmatch/freelance/settings` — public freelancer listings & categories
  - `POST /api/quickmatch/freelance/extract` — NL requirement extraction (Pydantic validated)
  - `POST /api/quickmatch/freelance/run` — 1-to-1 or 3×3 capacity-aware negotiation + 8 artifacts
  - `POST /api/quickmatch/voice` — Gemini audio transcription fallback
- **TruWork Marketplace (`/api/marketplace/*`):**
  - `GET/POST /api/marketplace/services`, `POST /api/marketplace/services/{id}/negotiate`
  - `POST /api/marketplace/projects/{id}/join-negotiation`, `sync`, `approve-deal`
  - `POST /api/marketplace/projects/{id}/agreement/sign`, `revise`, `GET .../agreement.pdf`
  - `POST /api/marketplace/projects/{id}/payment/order`, `verify`, `sandbox-complete`, `webhooks/razorpay`
- **Artifacts & Evidence (`/api/artifacts/*`):**
  - `GET /api/artifacts/{neg_id}`, `GET /api/artifacts/{neg_id}/export.json`, `GET /api/artifacts/{neg_id}/report.pdf`
- **Service API:** `POST /api/v1/negotiate` (optional `X-API-Key`)
