# How I used AI coding tools

- **Tools used:** Cursor and Antigravity.
- **What AI was used for:**
  - Analyzing the assignment brief, SQLite schema, `ap_policy.md`, and sample cases.
  - Scaffolding the multi-agent pipeline (`code/app/config.py`, `tools.py`, `llm.py`, `verifier.py`, `agents.py`, `mock_erp.py`, `__main__.py`).
  - Drafting the offline unit tests (`code/tests/test_unit.py`), 10 evaluation test cases (`code/tests/cases/`), and architecture documentation (`code/docs/architecture.md`, `code/README.md`).
- **What I checked and verified myself:**
  - Verified all policy rules in `docs/ap_policy.md` (3-way match tolerances, signed agreement effective dates, duplicate normalization/7-day window, 30-day bank change > ₹5L, precedence order, and `needs_human` threshold).
  - Verified deterministic policy matching against all 5 sample cases (`samples/`) and 10 custom cases (`tests/cases/`) via `pytest`.
  - Reviewed and ran `python -m app eval --cases ../samples` and `python -m app eval --cases tests/cases` with live API keys before submission.
