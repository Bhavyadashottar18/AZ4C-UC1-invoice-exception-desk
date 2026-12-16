# Architecture — Invoice Exception Desk (UC1)

```mermaid
flowchart LR
    In["Case JSON (invoice_id)"] --> Orch["Orchestrator (Planner + Router)"]
    Orch -->|"1. Screen vendor"| S1["VendorFraudScreener"]
    Orch -->|"2. If no escalation"| S2["ThreeWayMatchAuditor"]
    Orch -->|"3. Finalize + email"| S3["PolicyCommsAgent"]

    S1 <-->|"Vendor + Dup tools"| DB[("ap.sqlite")]
    S2 <-->|"PO + GRN + Agreement tools"| Data[("ap.sqlite + docs/")]
    S3 <-->|"Policy + Untrusted Email tools"| Data

    S1 -->|"Verified"| Orch
    S2 -->|"Verified"| S3
    S3 -->|"Checked + Logged"| Out["Result JSON + mock_system/ + traces/"]
```
