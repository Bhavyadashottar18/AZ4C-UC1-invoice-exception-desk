# Architecture Diagram — Invoice Exception Desk (UC1)

```mermaid
flowchart TD
    Case["Case JSON (case_id, invoice_id)"] --> OrchPlan["OrchestratorPlanner (Gemini / Groq)"]
    OrchPlan -->|"get_invoice"| SQLite["DATA_DIR/data/ap.sqlite"]
    OrchPlan -->|"1. Screen vendor and duplicates"| S1["Specialist 1: VendorFraudScreener"]

    S1 -->|"check_vendor_risk + check_duplicate_invoices"| SQLite
    S1 --> V1{"Verifier + Retry (max 2)"}
    V1 --> OrchRoute["OrchestratorRouter"]

    OrchRoute -->|"DUPLICATE or VENDOR_BLOCKED or BANK_CHANGE_RISK (skip 3-way match)"| S3["Specialist 3: PolicyCommsAgent"]
    OrchRoute -->|"No top-precedence escalation"| S2["Specialist 2: ThreeWayMatchAuditor"]

    S2 -->|"get_po_and_grn"| SQLite
    S2 -->|"read_vendor_agreement (if exists)"| Docs["DATA_DIR/docs (ap_policy, agreements, emails)"]
    S2 --> V2{"Verifier + Retry (max 2)"}
    V2 --> S3

    S3 -->|"read_ap_policy + read_vendor_email (untrusted)"| Docs
    S3 --> V3{"Schema + Precedence Verifier + Retry"}
    V3 --> Out["Result JSON (schema/result.schema.json)"]
    V3 --> MockERP["mock_system/erp_payment_status.jsonl + outbox/invoice_id.md (hold only)"]
    V3 --> Trace["code/out/traces/trace_id.json (all model calls + plan)"]
```
