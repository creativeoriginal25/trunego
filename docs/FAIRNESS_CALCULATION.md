# Fairness & Efficiency Calculation

## Internal Evaluator (`app/agents/evaluator.py`)
- Computes ZOPA `[seller_min, buyer_max]`, Nash bargaining point `(buyer_max + seller_min) / 2`, and surplus shares internally.
- `speed_score` measures rounds saved: `round(100 * (1 - (rounds_used - 1) / max_rounds), 1)`.

## Public & Judge Redaction (`app/marketplace.py`, `app/artifacts.py`)
To prevent any party from reconstructing confidential limits (`buyer_max`, `seller_min`):
- Exact `fairness_score`, `nash_point`, `distance_from_nash`, `buyer_surplus`, `seller_surplus`, and `zopa` bounds are **removed**.
- Public reports expose only a coarse `fairness_band`:
  - `High balance` (`score >= 75`)
  - `Moderate balance` (`45 <= score < 75`)
  - `Asymmetric` (`score < 45`)
- Whenever optional scope was reduced (`scope_changes` non-empty), `comparable_savings` is set to `None` so misleading savings are never fabricated.
