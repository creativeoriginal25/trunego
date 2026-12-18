# Negotiation Algorithm

## 1. Hard Constraint Eligibility Gate
Before any negotiation or utility scoring, each `(client, freelancer)` pair checks:
- Service category match
- `client.max_delivery_days >= freelancer.min_delivery_days`
- `client.min_revisions <= freelancer.max_revisions`
- `client.min_support_days >= freelancer.support_days`
- All `client.mandatory_deliverables` are available

## 2. Scope-Price Trade-off
If `client.max_budget < freelancer.min_price`, optional deliverables (never mandatory ones) are dropped in order to reduce the effective floor/ask. Any scope reduction is recorded in `scope_changes`.

## 3. Dynamic Concession Strategy (`app/agents/negotiator.py`)
- Uses persona curves (`friendly`, `tough`, `deadline`) and adapts from round 4 onward based on opponent concession step, gap, deadlock stalls, and `must`/`important`/`flexible` term priorities.
- Strictly bounded by `ctx.limit` and `ctx.list_price`.

## 4. Capacity-Aware 3×3 Matching (`quickmatch/freelance.py`)
Exhaustive search over feasible bilateral deals maximizing:
1. Total matched deals (respecting `freelancer.capacity` so no freelancer is double-booked)
2. Total normalized multi-attribute utility (`price`, `delivery`, `scope`, `quality`)
3. Lower total cost, then fewer rounds.
