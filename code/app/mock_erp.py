"""Writers for the mock ERP system and vendor outbox."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import get_mock_system_dir


def write_decision_to_mock_system(
    result: dict[str, Any],
    vendor_email_body: str | None = None,
    invoice_id: str | None = None,
) -> dict[str, str]:
    """Persist the final decision to mock_system/erp_payment_status.jsonl and outbox/ for holds."""
    mock_dir = get_mock_system_dir()
    mock_dir.mkdir(parents=True, exist_ok=True)

    inv_id = invoice_id or result.get("invoice_id") or "UNKNOWN"
    status_path = mock_dir / "erp_payment_status.jsonl"

    record = {
        "invoice_id": inv_id,
        "case_id": result["case_id"],
        "status": result["decision"],
        "reason_code": result["reason_code"],
        "other_reasons": result.get("other_reasons", []),
        "amount": result["amount"],
        "needs_human": result["needs_human"],
        "trace_id": result["trace_id"],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    with status_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    written: dict[str, str] = {"erp_payment_status": str(status_path)}

    if result["decision"] == "hold":
        outbox_dir = mock_dir / "outbox"
        outbox_dir.mkdir(parents=True, exist_ok=True)
        outbox_path = outbox_dir / f"{inv_id}.md"
        body = vendor_email_body.strip() if vendor_email_body else _default_hold_email(inv_id, result)
        outbox_path.write_text(body + "\n", encoding="utf-8")
        written["vendor_outbox_email"] = str(outbox_path)

    return written


def _default_hold_email(invoice_id: str, result: dict[str, Any]) -> str:
    lines = [
        f"# Hold Notice: Invoice {invoice_id}",
        "",
        f"Dear Supplier,",
        "",
        f"Your invoice **{invoice_id}** (total ₹{result.get('amount')}) has been placed on **hold**.",
        f"**Primary Reason:** `{result['reason_code']}`",
        "",
    ]
    if result.get("lines"):
        lines.append("## Affected Line Details")
        for item in result["lines"]:
            lines.append(f"- {json.dumps(item, ensure_ascii=False)}")
        lines.append("")
    lines.append(
        "Please provide the required supporting document (credit note, corrected tax invoice, or proof of delivery)."
    )
    return "\n".join(lines)
