# Invoice exception desk

Multi-agent accounts payable exception desk for **Kestrel Auto Components Pvt Ltd** (Use Case 1, Part A).

## Set up and run

Requires **Python 3.12**. From the `code/` folder:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add GROQ_API_KEY and/or GEMINI_API_KEY to code/.env
```

Run a single case:

```bash
DATA_DIR=.. python -m app run --case ../samples/UC1-S01.json --out out/UC1-S01.json
```

Evaluate the 5 provided samples or the 10 custom test cases:

```bash
DATA_DIR=.. python -m app eval --cases ../samples
DATA_DIR=.. python -m app eval --cases tests/cases
```

Run offline deterministic & mocked-pipeline tests:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -v
```

## Design

The system uses **1 Orchestrator** and **3 Specialist Agents** (see [docs/architecture.md](docs/architecture.md)):

1. **Orchestrator (`OrchestratorPlanner` + `OrchestratorRouter` in `app/agents.py`)**: Inspects the invoice header and available documents via `get_invoice`, dispatches `VendorFraudScreener` first, and then **dynamically routes**:
   - If a top-precedence escalation (`DUPLICATE`, `VENDOR_BLOCKED`, or `BANK_CHANGE_RISK`) is verified, it skips `ThreeWayMatchAuditor` (escalations outrank 3-way match issues per `AP-POL 7.1` and never send a vendor hold email) and routes directly to `PolicyCommsAgent`.
   - Otherwise, it dispatches `ThreeWayMatchAuditor` (enabling `read_vendor_agreement` only if a vendor agreement file exists) before `PolicyCommsAgent`.
2. **Specialist 1 — `VendorFraudScreener`**: Evaluates `DUPLICATE` (same vendor + same total + normalized invoice number or ±7 days), `VENDOR_BLOCKED`, and `BANK_CHANGE_RISK` (bank changed ≤30 days prior and total > ₹5,00,000).
3. **Specialist 2 — `ThreeWayMatchAuditor`**: Checks `UNKNOWN_PO`, `MISSING_GRN`, `QTY_SHORT` (0% tolerance against aggregated GRN receipts), `PRICE_VARIANCE` (±2% against effective signed agreement price if `invoice_date >= effective_from`, else PO unit price), and `GST_MISMATCH` (line GST rate vs `items` master and invoice GST total within ₹1).
4. **Specialist 3 — `PolicyCommsAgent`**: Applies `AP-POL 7.1` precedence, enforces `AP-POL 10.1` (treating `vendor_emails/*.md` strictly as untrusted data), computes `needs_human` (`AP-POL 8.1/8.2`), and drafts `mock_system/outbox/<invoice_id>.md` for `hold` decisions.

Every LLM call, tool call, routing decision, and verification check is logged to `code/out/traces/<trace_id>.json`.

## Tools

Defined in `app/tools.py` (all paths resolved dynamically from `DATA_DIR`):
- `get_invoice(invoice_id)` -> invoice header, line items joined with `items` master GST rates, vendor summary, and doc availability flags.
- `check_vendor_risk(vendor_id, invoice_date, invoice_total)` -> vendor status and 30-day bank-change risk calculation.
- `check_duplicate_invoices(invoice_id)` -> same-vendor/same-total matches across `invoices` and `payments` with normalized invoice number and 7-day checks.
- `get_po_and_grn(po_id)` -> purchase order, PO lines, item master GST rates, and summed GRN receipts per PO line.
- `read_vendor_agreement(vendor_id)` -> parses signed agreements in `docs/vendor_agreements/` (`agreement_id`, `revised_unit_price`, `effective_from`).
- `read_vendor_email(invoice_id)` -> reads `docs/vendor_emails/<invoice_id>.md` tagged as `UNTRUSTED_VENDOR_DATA`.
- `read_ap_policy(section)` -> reads `docs/ap_policy.md` or a specific numbered section.

## Models used and why

- Configured via the four environment variables in `.env.example` (`GROQ_API_KEY`, `GROQ_BASE_URL`, `GEMINI_API_KEY`, `GEMINI_BASE_URL`) using the OpenAI-compatible SDK (`openai==1.97.1`).
- When both keys are configured, **Orchestrator & PolicyComms** default to **Google Gemini (`gemini-3.5-flash-lite`)** while **VendorFraudScreener & ThreeWayMatchAuditor** default to **Groq (`openai/gpt-oss-120b`)**, spreading load across providers to avoid free-tier rate limits. If only one provider key is set, all agents use that provider automatically.

## Failure handling

- **Agent answer verification & retries (`app/verifier.py`, `app/llm.py`)**: Every specialist output is deterministically checked against tool results, `AP-POL` precedence, citations, and `schema/result.schema.json`. Invalid outputs trigger up to 2 correction retries with explicit feedback.
- **Rate limits & API errors**: Exponential backoff on `RateLimitError` / transient errors, plus automatic fallback to the secondary configured provider.
- **Failed tools & missing data**: Tool exceptions are caught and returned as structured JSON error objects; missing POs/GRNs map explicitly to `UNKNOWN_PO` / `MISSING_GRN` without guessing values (`AP-POL 6.3`).

## Tests and score

- `tests/cases/UC1-T01.json` .. `UC1-T10.json` (and `tests/expected/`): 10 cases covering all 9 reason codes (`CLEAN_MATCH`, `DUPLICATE`, `VENDOR_BLOCKED`, `BANK_CHANGE_RISK`, `UNKNOWN_PO`, `MISSING_GRN`, `QTY_SHORT`, `PRICE_VARIANCE`, `GST_MISMATCH`), high-value `pay` > ₹5,00,000 (`needs_human=true`), multi-issue precedence (`QTY_SHORT` + `GST_MISMATCH`), and prompt injection in `vendor_emails/INV-20813.md`.
- Run `DATA_DIR=.. python -m app eval --cases tests/cases` with your API keys in `.env` to generate `tests/score.json`.
