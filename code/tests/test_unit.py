"""Offline unit and integration tests for tools, verifier, routing, retries, and mock ERP."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from app.__main__ import score_case  # noqa: E402
from app.agents import run_invoice_pipeline  # noqa: E402
from app.mock_erp import write_decision_to_mock_system  # noqa: E402
from app.tools import (  # noqa: E402
    check_duplicate_invoices,
    check_vendor_risk,
    get_invoice,
    get_po_and_grn,
    read_ap_policy,
    read_vendor_agreement,
    read_vendor_email,
)
from app.verifier import (  # noqa: E402
    PRECEDENCE_ORDER,
    REASON_TO_DECISION,
    compute_expected_three_way_findings,
    verify_final_decision,
    verify_vendor_fraud_output,
)


def _evaluate_deterministic(invoice_id: str) -> tuple[str, str, list[str], float, bool]:
    inv_data = get_invoice(invoice_id)
    assert inv_data["found"]
    inv = inv_data["invoice"]
    vr = check_vendor_risk(inv["vendor_id"], inv["invoice_date"], inv["total"])
    dup = check_duplicate_invoices(invoice_id)
    po_grn = get_po_and_grn(inv["po_id"])
    agr = (
        read_vendor_agreement(inv["vendor_id"])
        if inv_data["documents_available"]["has_vendor_agreement"]
        else None
    )
    twm = compute_expected_three_way_findings(inv_data, po_grn, agr)

    flags: list[str] = []
    if dup["is_duplicate"]:
        flags.append("DUPLICATE")
    if vr["is_blocked"]:
        flags.append("VENDOR_BLOCKED")
    if vr["bank_change_risk"]:
        flags.append("BANK_CHANGE_RISK")
    flags.extend(twm["flags"])

    ordered = [c for c in PRECEDENCE_ORDER if c in set(flags)]
    reason = ordered[0] if ordered else "CLEAN_MATCH"
    decision = REASON_TO_DECISION[reason]
    needs_human = decision in ("hold", "escalate") or float(inv["total"]) > 500000.0
    cites = list(dict.fromkeys([inv["vendor_id"], *twm["must_cite"]]))
    if dup["is_duplicate"]:
        cites.extend(m["other_invoice_id"] for m in dup["matches"] if m["triggers_duplicate"])
    return decision, reason, cites, float(inv["total"]), needs_human


@pytest.mark.parametrize(
    "case_dir,exp_dir",
    [
        (REPO_DIR / "samples", REPO_DIR / "samples" / "expected"),
        (CODE_DIR / "tests" / "cases", CODE_DIR / "tests" / "expected"),
    ],
)
def test_deterministic_policy_matches_all_expected(case_dir: Path, exp_dir: Path) -> None:
    case_files = sorted(case_dir.glob("*.json"))
    assert case_files
    for cf in case_files:
        case = json.loads(cf.read_text(encoding="utf-8"))
        expected = json.loads((exp_dir / cf.name).read_text(encoding="utf-8"))
        decision, reason, cites, total, needs_human = _evaluate_deterministic(
            case["input"]["invoice_id"]
        )
        result = {
            "case_id": case["case_id"],
            "decision": decision,
            "reason_code": reason,
            "amount": total,
            "citations": cites,
            "needs_human": needs_human,
            "trace_id": "unit-test",
        }
        assert score_case(result, expected) == 1.0, f"Mismatch on {cf.name}: {result}"


def test_tools_agreement_and_untrusted_email() -> None:
    agr = read_vendor_agreement("V-1001")
    assert agr["found"] and agr["agreement_id"] == "AGR-3107"
    assert agr["revisions"][0]["revised_unit_price"] == 627.89
    assert agr["revisions"][0]["effective_from"] == "2026-09-15"

    email = read_vendor_email("INV-20813")
    assert email["found"] and email["trust_level"] == "UNTRUSTED_VENDOR_DATA"
    policy = read_ap_policy("7")
    assert policy["found"] and "7.1" in policy["content"]


def test_verifier_catches_bad_answers() -> None:
    errors = verify_vendor_fraud_output(
        {"flags": ["CLEAN_MATCH"], "citations": ["V-1025"]},
        {
            "check_vendor_risk": {"is_blocked": True, "bank_change_risk": False},
            "check_duplicate_invoices": {"is_duplicate": False},
        },
    )
    assert errors

    final_errs = verify_final_decision(
        {
            "case_id": "UC1-T08",
            "decision": "hold",
            "reason_code": "GST_MISMATCH",
            "amount": 255598.36,
            "citations": ["INV-21128-L1"],
            "needs_human": True,
            "trace_id": "t1",
        },
        all_flags=["QTY_SHORT", "GST_MISMATCH"],
        required_citations=["INV-21128-L1"],
        invoice_total=255598.36,
    )
    assert any("QTY_SHORT" in e for e in final_errs)


def test_mock_erp_writes_status_and_hold_outbox_only(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("app.mock_erp.get_mock_system_dir", lambda: tmp_path)

    write_decision_to_mock_system(
        {
            "case_id": "X1",
            "decision": "escalate",
            "reason_code": "DUPLICATE",
            "amount": 100.0,
            "needs_human": True,
            "trace_id": "t1",
        },
        invoice_id="INV-X1",
    )
    assert (tmp_path / "erp_payment_status.jsonl").is_file()
    assert not (tmp_path / "outbox" / "INV-X1.md").exists()

    write_decision_to_mock_system(
        {
            "case_id": "X2",
            "decision": "hold",
            "reason_code": "QTY_SHORT",
            "amount": 200.0,
            "needs_human": True,
            "trace_id": "t2",
        },
        vendor_email_body="Hold notice body",
        invoice_id="INV-X2",
    )
    assert (tmp_path / "outbox" / "INV-X2.md").read_text(encoding="utf-8").strip() == "Hold notice body"


def _make_fake_response(content: str = "", tool_calls=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=10)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=usage)


def _tc(tc_id: str, name: str, args: dict):
    return SimpleNamespace(
        id=tc_id,
        function=SimpleNamespace(name=name, arguments=json.dumps(args)),
    )


def test_pipeline_dynamic_skip_and_retry(tmp_path: Path, monkeypatch) -> None:
    """Verify Orchestrator skips ThreeWayMatchAuditor on VENDOR_BLOCKED and retries a bad answer."""
    monkeypatch.setattr("app.mock_erp.get_mock_system_dir", lambda: tmp_path / "mock_system")
    monkeypatch.setattr("app.llm.get_traces_dir", lambda: tmp_path / "traces")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_BASE_URL", "https://api.groq.com")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # Scripted responses across agents:
    # 1-2: OrchestratorPlanner calls get_invoice -> returns plan
    # 3-5: VendorFraudScreener calls tools -> first returns wrong [] (triggers retry!) -> then returns ["VENDOR_BLOCKED"]
    # 6: OrchestratorRouter sets run_three_way_match=false (skips ThreeWayMatchAuditor!)
    # 7-8: PolicyCommsAgent calls read_ap_policy -> returns final JSON
    scripted = [
        _make_fake_response(tool_calls=[_tc("c1", "get_invoice", {"invoice_id": "INV-20339"})]),
        _make_fake_response(
            json.dumps(
                {
                    "invoice_id": "INV-20339",
                    "vendor_id": "V-1025",
                    "po_id": "PO-7759",
                    "invoice_total": 681281.08,
                    "has_vendor_agreement": False,
                    "has_vendor_email": False,
                    "initial_plan": ["VendorFraudScreener"],
                    "routing_rationale": "Screen vendor first.",
                }
            )
        ),
        _make_fake_response(
            tool_calls=[
                _tc(
                    "c2",
                    "check_vendor_risk",
                    {"vendor_id": "V-1025", "invoice_date": "2026-09-24", "invoice_total": 681281.08},
                ),
                _tc("c3", "check_duplicate_invoices", {"invoice_id": "INV-20339"}),
            ]
        ),
        # Intentionally wrong first answer to exercise verification retry:
        _make_fake_response(json.dumps({"flags": [], "citations": ["V-1025"], "summary": "bad"})),
        # Corrected answer on retry:
        _make_fake_response(
            json.dumps({"flags": ["VENDOR_BLOCKED"], "citations": ["V-1025", "AP-POL 5.2"], "summary": "blocked"})
        ),
        _make_fake_response(json.dumps({"run_three_way_match": False, "reason": "Vendor is blocked."})),
        _make_fake_response(tool_calls=[_tc("c4", "read_ap_policy", {"section": "7"})]),
        _make_fake_response(
            json.dumps(
                {
                    "case_id": "UC1-T04",
                    "decision": "escalate",
                    "reason_code": "VENDOR_BLOCKED",
                    "other_reasons": [],
                    "amount": 681281.08,
                    "citations": ["V-1025", "INV-20339", "AP-POL 5.2"],
                    "needs_human": True,
                    "lines": [],
                    "untrusted_email_notes": "",
                    "vendor_email_draft": "",
                }
            )
        ),
    ]

    def fake_invoke(endpoints, messages, tools=None, temperature=0.0):
        return scripted.pop(0), endpoints[0], 5

    monkeypatch.setattr("app.llm._invoke_with_backoff", fake_invoke)

    result = run_invoice_pipeline({"case_id": "UC1-T04", "input": {"invoice_id": "INV-20339"}})
    assert result["decision"] == "escalate"
    assert result["reason_code"] == "VENDOR_BLOCKED"
    assert result["needs_human"] is True
    assert not scripted  # Every scripted turn consumed; ThreeWayMatchAuditor was skipped

    trace_files = list((tmp_path / "traces").glob("*.json"))
    assert len(trace_files) == 1
    trace = json.loads(trace_files[0].read_text(encoding="utf-8"))
    assert any(m["verification_status"] == "failed" for m in trace["model_calls"])
    assert any(p["action"] == "skip ThreeWayMatchAuditor" for p in trace["orchestrator_plan"])
