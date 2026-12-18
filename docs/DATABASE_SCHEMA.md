# Database Schema (`data/trunego.db`)

```mermaid
erDiagram
  users ||--o{ sessions : has
  users ||--o| profiles : has
  users ||--o{ services : publishes
  services ||--o{ projects : starts
  projects ||--o{ agreements : generates
  agreements ||--o{ agreement_signatures : collects
  projects ||--o{ payments : tracks
  negotiation_artifacts ||--o{ negotiation_events : logs
  negotiation_artifacts ||--o{ constraint_checks : audits
```

## Tables
- **Core Auth & History (`app/store.py`):** `users`, `sessions`, `negotiations`
- **TruWork Marketplace (`app/marketplace_store.py`):** `profiles`, `services`, `projects`, `agreements`, `agreement_signatures`, `payments`, `payment_events`
- **Audit & Artifacts (`app/artifacts.py`):** `negotiation_artifacts`, `negotiation_events`, `constraint_checks`

## Notes
- SHA-256 hashes on agreements and artifacts are content consistency fingerprints, not independent proof of legal authenticity.
- On Render Free tier, `data/trunego.db` is ephemeral unless a Persistent Disk is attached.
