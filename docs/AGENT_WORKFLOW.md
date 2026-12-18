# Agent Workflow

```mermaid
sequenceDiagram
  participant C as Client Agent
  participant G as Guardrails
  participant S as Freelancer Agent
  participant E as Evaluator
  Note over C,S: Hard constraints checked before utility scoring
  C->>G: Draft offer (price + scope/delivery/revisions)
  G-->>C: Block & redraft if LIMIT_BREACH / SECRET_LEAK / CONSTRAINT_BREACH
  G->>S: Validated public offer
  S->>G: Counteroffer (or optional scope reduction)
  G->>C: Validated public counteroffer
  C->>S: Accept (when price & mandatory terms agree)
  S->>E: Compute internal fairness & redact for public report
```

## Implemented
- Buyer (`client`) and Seller (`freelancer`) agents share `app/agents/negotiator.py` with isolated `TurnContext`s.
- Neither agent prompt ever contains the opponent's private limit or brief.

## Planned Future Improvements
- Asynchronous multi-round streaming directly inside `/quickmatch` UI for 3×3 runs.
