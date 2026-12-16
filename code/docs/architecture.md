# Architecture Diagram — Invoice Exception Desk (UC1)

```mermaid
flowchart TD
    Case["Case JSON (case_id, invoice_id)"] --> OrchPlan["OrchestratorPlanner<br/>(Gemini / Groq)"]
    OrchPlan -->|"get_invoice"| SQLite["DATA_DIR/data/ap.sqlite"]
    OrchPlan -->|"1. Screen vendor & duplicates"| S1["Specialist 1: VendorFraudScreener"]

    S1 -->|"check_vendor_risk<br/>check_duplicate_invoices"| SQLite
    S1 --> V1{"Verifier + Retry<br/>(max 2 retries)"}
    V1 --> OrchRoute["OrchestratorRouter"]

    OrchRoute -->|"DUPLICATE / VENDOR_BLOCKED /<br/>BANK_CHANGE_RISK (skip 3-way match)"| S3["Specialist 3: PolicyCommsAgent"]
    OrchRoute -->|"No top-precedence escalation"| S2["Specialist 2: ThreeWayMatchAuditor"]

    S2 -->|"get_po_and_grn"| SQLite
    S2 -->|"read_vendor_agreement<br/>(only if agreement exists)"| Docs["DATA_DIR/docs/<br/>ap_policy, agreements, emails"]
    S2 --> V2{"Verifier + Retry<br/>(max 2 retries)"}
    V2 --> S3

    S3 -->|"read_ap_policy<br/>read_vendor_email (untrusted, if present)"| Docs
    S3 --> V3{"Schema + Precedence<br/>Verifier + Retry"}
    V3 --> Out["Result JSON (schema/result.schema.json)"]
    V3 --> MockERP["mock_system/<br/>erp_payment_status.jsonl<br/>outbox/&lt;invoice_id&gt;.md (hold only)"]
    V3 --> Trace["code/out/traces/&lt;trace_id&gt;.json<br/>(all model calls + plan)"]
```
