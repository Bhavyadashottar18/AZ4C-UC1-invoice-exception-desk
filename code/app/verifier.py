"""Deterministic verification checks for specialist and final agent outputs."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import jsonschema

from app.config import get_data_dir

PRECEDENCE_ORDER = [
    "DUPLICATE",
    "VENDOR_BLOCKED",
    "BANK_CHANGE_RISK",
    "UNKNOWN_PO",
    "MISSING_GRN",
    "QTY_SHORT",
    "PRICE_VARIANCE",
    "GST_MISMATCH",
]

REASON_TO_DECISION = {
    "CLEAN_MATCH": "pay",
    "QTY_SHORT": "hold",
    "PRICE_VARIANCE": "hold",
    "GST_MISMATCH": "hold",
    "MISSING_GRN": "hold",
    "DUPLICATE": "escalate",
    "VENDOR_BLOCKED": "escalate",
    "BANK_CHANGE_RISK": "escalate",
    "UNKNOWN_PO": "escalate",
}


def compute_expected_three_way_findings(
    invoice_data: dict[str, Any],
    po_grn_data: dict[str, Any],
    agreement_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Compute exact deterministic three-way match findings from tool outputs."""
    inv = invoice_data["invoice"]
    inv_lines = invoice_data["lines"]
    inv_date = inv["invoice_date"]

    if not po_grn_data.get("po_found"):
        return {
            "flags": ["UNKNOWN_PO"],
            "must_cite": [inv["po_id"], inv["invoice_id"]],
            "affected_lines": [],
        }

    if not po_grn_data.get("grn_found"):
        return {
            "flags": ["MISSING_GRN"],
            "must_cite": [inv["po_id"], inv["invoice_id"]],
            "affected_lines": [],
        }

    po_lines_by_no = {int(pl["line_no"]): pl for pl in po_grn_data["po_lines"]}
    qty_rec_by_no = {int(k): int(v) for k, v in po_grn_data["qty_received_by_po_line"].items()}
    grn_ids = [g["grn_id"] for g in po_grn_data["goods_receipts"]]

    revisions_by_item: dict[str, dict[str, Any]] = {}
    agreement_id = None
    if agreement_data and agreement_data.get("found") and agreement_data.get("is_signed"):
        agreement_id = agreement_data.get("agreement_id")
        for rev in agreement_data.get("revisions", []):
            revisions_by_item[rev["item_code"]] = rev

    flags: list[str] = []
    must_cite: list[str] = [inv["po_id"], *grn_ids]
    affected_lines: list[dict[str, Any]] = []

    line_gst_sum = 0.0
    for line in inv_lines:
        po_line_no = int(line["po_line_no"])
        po_line = po_lines_by_no.get(po_line_no)
        line_id = line["line_id"]
        item_code = line["item_code"]
        line_gst_sum += float(line["gst_amount"])

        # 1. Quantity check (AP-POL 3.2: no tolerance)
        qty_rec = qty_rec_by_no.get(po_line_no, 0)
        if int(line["qty"]) > qty_rec:
            if "QTY_SHORT" not in flags:
                flags.append("QTY_SHORT")
            must_cite.append(line_id)
            affected_lines.append(
                {
                    "line_id": line_id,
                    "issue": "QTY_SHORT",
                    "expected_qty": qty_rec,
                    "invoiced_qty": int(line["qty"]),
                }
            )

        # 2. Price check (AP-POL 3.3 & 3.4: +/- 2% against agreement if effective, else PO)
        if po_line is not None:
            expected_price = float(po_line["unit_price"])
            rev = revisions_by_item.get(item_code)
            if rev and rev.get("revised_unit_price") is not None:
                eff = rev.get("effective_from")
                if eff and _date_ge(inv_date, eff):
                    expected_price = float(rev["revised_unit_price"])
                    if agreement_id and agreement_id not in must_cite:
                        must_cite.append(agreement_id)
                    if line_id not in must_cite:
                        must_cite.append(line_id)
            inv_price = float(line["unit_price"])
            diff_ratio = abs(inv_price - expected_price) / expected_price if expected_price else 0.0
            if diff_ratio > 0.02 + 1e-9:
                if "PRICE_VARIANCE" not in flags:
                    flags.append("PRICE_VARIANCE")
                if line_id not in must_cite:
                    must_cite.append(line_id)
                affected_lines.append(
                    {
                        "line_id": line_id,
                        "issue": "PRICE_VARIANCE",
                        "expected_unit_price": expected_price,
                        "invoiced_unit_price": inv_price,
                    }
                )

        # 3. Line GST check (AP-POL 3.5)
        master_gst = line.get("master_gst_rate")
        if master_gst is not None and int(line["gst_rate"]) != int(master_gst):
            if "GST_MISMATCH" not in flags:
                flags.append("GST_MISMATCH")
            if line_id not in must_cite:
                must_cite.append(line_id)
            affected_lines.append(
                {
                    "line_id": line_id,
                    "issue": "GST_MISMATCH",
                    "expected_gst_rate": int(master_gst),
                    "invoiced_gst_rate": int(line["gst_rate"]),
                }
            )

    # Total GST check within ₹1 (AP-POL 3.5)
    if abs(float(inv["gst_amount"]) - line_gst_sum) > 1.0 + 1e-6:
        if "GST_MISMATCH" not in flags:
            flags.append("GST_MISMATCH")
        if inv["invoice_id"] not in must_cite:
            must_cite.append(inv["invoice_id"])

    return {
        "flags": flags,
        "must_cite": list(dict.fromkeys(must_cite)),
        "affected_lines": affected_lines,
    }


def _date_ge(d1: str, d2: str) -> bool:
    return datetime.strptime(d1, "%Y-%m-%d") >= datetime.strptime(d2, "%Y-%m-%d")


def verify_vendor_fraud_output(parsed: dict[str, Any], tools_used: dict[str, Any]) -> list[str]:
    """Verify VendorFraudScreener's JSON output against its tool results."""
    errors: list[str] = []
    if "check_vendor_risk" not in tools_used:
        errors.append("Must call check_vendor_risk tool.")
    if "check_duplicate_invoices" not in tools_used:
        errors.append("Must call check_duplicate_invoices tool.")
    if errors:
        return errors

    vr = tools_used["check_vendor_risk"]
    dup = tools_used["check_duplicate_invoices"]

    expected_flags: list[str] = []
    if dup.get("is_duplicate"):
        expected_flags.append("DUPLICATE")
    if vr.get("is_blocked"):
        expected_flags.append("VENDOR_BLOCKED")
    if vr.get("bank_change_risk"):
        expected_flags.append("BANK_CHANGE_RISK")

    reported_flags = parsed.get("flags")
    if not isinstance(reported_flags, list):
        return ["'flags' must be a list of reason codes."]

    if set(reported_flags) != set(expected_flags):
        errors.append(
            f"Reported fraud/vendor flags {reported_flags} do not match tool-verified flags {expected_flags}."
        )

    citations = parsed.get("citations")
    if not isinstance(citations, list) or not citations:
        errors.append("'citations' must be a non-empty list of IDs/policy sections.")
        return errors

    if dup.get("is_duplicate"):
        for m in dup.get("matches", []):
            if m.get("triggers_duplicate") and m.get("other_invoice_id") not in citations:
                errors.append(
                    f"Duplicate matched '{m.get('other_invoice_id')}'; include it in 'citations'."
                )
    return errors


def verify_three_way_match_output(
    parsed: dict[str, Any],
    tools_used: dict[str, Any],
    invoice_data: dict[str, Any],
) -> list[str]:
    """Verify ThreeWayMatchAuditor's JSON output against PO, GRN, Item Master, and Agreement tools."""
    errors: list[str] = []
    if "get_po_and_grn" not in tools_used:
        return ["Must call get_po_and_grn tool."]

    po_grn_data = tools_used["get_po_and_grn"]
    agr_data = tools_used.get("read_vendor_agreement")

    if (
        invoice_data.get("documents_available", {}).get("has_vendor_agreement")
        and "read_vendor_agreement" not in tools_used
    ):
        return ["A vendor price agreement exists for this vendor; must call read_vendor_agreement tool."]

    expected = compute_expected_three_way_findings(invoice_data, po_grn_data, agr_data)
    reported_flags = parsed.get("flags")
    if not isinstance(reported_flags, list):
        return ["'flags' must be a list."]

    if set(reported_flags) != set(expected["flags"]):
        errors.append(
            f"Reported 3-way match flags {reported_flags} do not match verified flags {expected['flags']}."
        )

    citations = parsed.get("citations")
    if not isinstance(citations, list):
        return ["'citations' must be a list."]
    for req_id in expected["must_cite"]:
        if req_id not in citations:
            errors.append(f"Missing required citation '{req_id}' in citations.")

    return errors


def verify_final_decision(
    result: dict[str, Any],
    all_flags: list[str],
    required_citations: list[str],
    invoice_total: float,
) -> list[str]:
    """Verify final decision payload against AP policy precedence, approval rules, and JSON schema."""
    errors: list[str] = []

    ordered_flags = [code for code in PRECEDENCE_ORDER if code in set(all_flags)]
    expected_reason = ordered_flags[0] if ordered_flags else "CLEAN_MATCH"
    expected_others = ordered_flags[1:] if len(ordered_flags) > 1 else []
    expected_decision = REASON_TO_DECISION[expected_reason]
    expected_needs_human = (
        expected_decision in ("hold", "escalate") or float(invoice_total) > 500000.0
    )

    if result.get("reason_code") != expected_reason:
        errors.append(
            f"reason_code must be '{expected_reason}' per AP-POL 7.1 precedence, got '{result.get('reason_code')}'."
        )
    if result.get("decision") != expected_decision:
        errors.append(
            f"decision must be '{expected_decision}' for reason '{expected_reason}', got '{result.get('decision')}'."
        )
    if expected_others and set(result.get("other_reasons", [])) != set(expected_others):
        errors.append(
            f"other_reasons must be {expected_others}, got {result.get('other_reasons')}."
        )
    if result.get("needs_human") is not expected_needs_human:
        errors.append(
            f"needs_human must be {expected_needs_human} per AP-POL 8.1/8.2."
        )
    if result.get("amount") is None or abs(float(result["amount"]) - float(invoice_total)) > 0.01:
        errors.append(f"amount must equal invoice total {invoice_total}.")

    citations = result.get("citations", [])
    for cid in required_citations:
        if cid not in citations:
            errors.append(f"citations missing required ID '{cid}'.")

    if expected_decision == "hold" and not str(result.get("vendor_email_draft", "")).strip():
        errors.append("decision is 'hold'; must include non-empty 'vendor_email_draft' per AP-POL 9.1.")

    schema_path = get_data_dir() / "schema" / "result.schema.json"
    if schema_path.is_file():
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        candidate = dict(result)
        candidate.setdefault("trace_id", "pending")
        try:
            jsonschema.validate(instance=candidate, schema=schema)
        except jsonschema.ValidationError as exc:
            errors.append(f"Schema validation error: {exc.message}")

    return errors
