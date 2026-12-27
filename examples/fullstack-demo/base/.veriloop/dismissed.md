# Dismissed False Positives Ledger

### DISM-0001 | Ignore local dev seed credential in `scripts/dev_seed.py`
- **Scope**: `scripts/dev_seed.py`
- **Category**: `security/hardcoded-secret`
- **Reason**: Used strictly for local Docker seed data; excluded from production builds.
- **Expires**: `2027-12-31`
