# Security & Privacy

## Implemented Controls
- **Passwords:** Salted PBKDF2-SHA256 (200,000 rounds, 16-byte random salt) verified with `hmac.compare_digest`.
- **Sessions:** 32-byte random `HttpOnly`, `SameSite=Lax` cookies; only SHA-256 hashes are stored in SQLite; expired sessions are pruned automatically.
- **Rate Limiting:** 15 attempts / 60s per IP on `/api/auth/login`, `/api/auth/signup`, and `/api/auth/change-password`.
- **Room Isolation:** `X-Player-Token` checked via `secrets.compare_digest`; `_visible()` strips opponent limits, briefs, and blocked drafts.
- **Artifact Authorization:** `TW-PROJ-*` artifacts require authenticated participation (`401`/`403`). Public QuickMatch artifacts redact `maximum_budget` and `min_price`.
- **Payments:** Razorpay Test Mode / Sandbox verifies HMAC-SHA256 signatures on backend and deduplicates webhooks by `event_id`.
- **Secrets:** `.env` and `data/trunego.db` are excluded in `.gitignore`.
