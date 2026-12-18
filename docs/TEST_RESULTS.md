# Automated Test Results

- **Command:** `.\.venv\Scripts\python.exe -m pytest -q`
- **Result:** **124 passed in 9.58s** (`0` failed)
- **Test Suites Included:**
  - `quickmatch/test_demo.py` (10 tests: NL extraction, ambiguity rejection, non-greedy matching, bounds, streaming, redaction)
  - `tests/test_api.py`, `tests/test_guardrails.py`, `tests/test_llm_path.py`, `tests/test_negotiation.py`, `tests/test_rooms.py`, `tests/test_upgrades.py`, `tests/test_features_1211.py`
  - `tests/test_backend_security.py` (auth, rate limiting, session cleanup, restart persistence)
  - `tests/test_marketplace.py` (TruWork roles, two-session briefs, e-agreements, Razorpay sandbox, webhooks)
  - `tests/test_quickmatch_integrated.py` (`/quickmatch` routes, 3×3 matrix, privacy)
  - `tests/test_judge_scenarios.py` (16 judge scenarios: scope-price reduction, capacity exhaustion, PDF/JSON exports, restart persistence, unauthorized access)
- **Note:** Automated `pytest` runs use `LLM_PROVIDER=mock` via `conftest.py` for deterministic offline execution.
