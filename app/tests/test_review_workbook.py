"""Stage and outcome rules and the sheets of the review workbook (no database)."""

from datetime import datetime
from io import BytesIO
from uuid import uuid4

from openpyxl import load_workbook

from app.modules.reporting.review_workbook import (
    A1_SHEET,
    A2_SHEET,
    QUOTE_HEADERS,
    build_workbook_from_runs,
    evaluate,
    latest_run_per_quote,
    quote_rows,
)

T0 = datetime(2026, 11, 6, 6, 0)
A3 = QUOTE_HEADERS.index("A3 Evaluate Inventory, BOM & AKA")
OUTCOME = QUOTE_HEADERS.index("Business Rule Outcome")
COMMENT = QUOTE_HEADERS.index("Comments")


def _run(lines=2, exceptions=(), reviews=(), created_at=T0, quote_id="65150-003", initiated_by=None):
    """exceptions: (agent_name, line_index or None[, code[, message]]); reviews: (area, status, line_index)."""
    processing_id = uuid4()
    line_rows = [
        {
            "line_item_id": uuid4(), "processing_id": processing_id, "line_number": n + 1,
            "mold_number": "M1", "evco_part_id": "E1", "bom_id": "B1", "customer_part_number": "C1",
            "description": "Part", "parts": 25, "moq": 10, "price": 1.5,
        }
        for n in range(lines)
    ]
    run = {
        "processing_id": processing_id, "quote_id": quote_id, "filename": "q.pdf",
        "created_at": created_at, "completed_at": None, "scan_started_at": None, "initiated_by": initiated_by,
        "customer_name": "Acme", "customer_no": "11515", "effective_date": None,
        "lines": line_rows, "exceptions": [], "reviews": [],
    }
    for exc in exceptions:
        agent, line_index = exc[0], exc[1]
        code = exc[2] if len(exc) > 2 else "EX-001"
        message = exc[3] if len(exc) > 3 else "msg"
        run["exceptions"].append({
            "processing_id": processing_id,
            "line_item_id": None if line_index is None else line_rows[line_index]["line_item_id"],
            "agent_name": agent, "exception_code": code, "exception_message": message, "created_at": T0,
        })
    for area, status, line_index in reviews:
        run["reviews"].append({
            "processing_id": processing_id, "line_item_id": line_rows[line_index]["line_item_id"],
            "line_number": line_index + 1, "review_area": area, "rule_code": "VR-001",
            "check_name": "check", "status": status, "message": "m", "field": "f",
            "quote_value": "q", "system_value": "s", "proposed_value": "p",
            "sales_order_id": None, "sales_order_detail_id": None, "release_id": None, "created_at": T0,
        })
    return run


def _cells(run, row=0):
    return quote_rows(run)[row][A3:A3 + 3]


def test_extraction_failure_stops_at_a1():
    run = evaluate(_run(exceptions=[("ExtractionAgent", None)]))
    assert run["outcome_text"] == "Stopped - A1"
    assert [run["stage_results"][s] for s in ("A1", "A2", "A3", "A4", "A5")] == [
        "Fail", "Not run", "Not run", "Not run", "Not run"]


def test_customer_not_found_stops_at_a2():
    run = evaluate(_run(exceptions=[("CustomerAgent", None)]))
    assert run["outcome_text"] == "Stopped - A2"
    assert run["stage_results"]["A1"] == "Pass" and run["stage_results"]["A2"] == "Fail"


def test_all_validated_is_pass_and_other_agents_are_na():
    run = evaluate(_run(reviews=[("AKA", "NO_ACTION", 0), ("PRICING", "NO_ACTION", 0),
                                 ("SALES_ORDER", "NO_ACTION", 1)]))
    assert run["outcome_text"] == "Pass"
    assert _cells(run, 0) == ["Pass", "N/A", "N/A"]
    assert _cells(run, 1) == ["N/A", "Pass", "N/A"]
    assert [run["stage_results"][s] for s in ("A3", "A4", "A5")] == ["Pass", "Pass", "Pass"]


def test_action_required_shows_in_agent_column_and_outcome():
    run = evaluate(_run(reviews=[("AKA", "UPDATE_REQUIRED", 0), ("SALES_ORDER", "UPDATE_REQUIRED", 1),
                                 ("PRICING", "NO_ACTION", 1)]))
    assert _cells(run, 0) == ["Action Required", "N/A", "N/A"]
    assert quote_rows(run)[0][OUTCOME] == "Action Required"
    assert run["outcome_text"] == "Action Required – A3, A5"
    assert run["stage_results"]["A3"] == "Action Required"
    assert run["lines_needing_attention"] == 2 and run["action_count"] == 2


def test_not_verifiable_and_warning_need_no_change():
    run = evaluate(_run(reviews=[("PRICING", "NOT_VERIFIABLE", 0), ("SALES_ORDER", "WARNING", 1)]))
    assert run["outcome_text"] == "Pass"
    assert _cells(run, 0) == ["N/A", "Not verifiable", "N/A"]
    assert _cells(run, 1) == ["N/A", "N/A", "Warning"]
    assert run["stage_results"]["A5"] == "Warning" and run["warning_count"] == 1


def test_a3_business_exception_stops_the_line():
    run = evaluate(_run(lines=1, exceptions=[("AKAReviewAgent", 0, "AKA_NOT_FOUND", "No AKA record")],
                        reviews=[("AKA", "NO_ACTION", 0)]))
    rows = quote_rows(run)
    exception_row = next(r for r in rows if r[OUTCOME] == "Exception")
    assert exception_row[A3:A3 + 3] == ["Fail", "Not run", "Not run"]
    assert run["outcome_text"] == "Stopped - A3"
    assert run["stage_results"]["A3"] == "Fail"


def test_agent_failure_codes_are_errors_not_exceptions():
    run = evaluate(_run(lines=1, exceptions=[("PricingReviewAgent", 0, "PRICING_REVIEW_FAILED", "timeout")]))
    row = quote_rows(run)[0]
    assert row[OUTCOME] == "Not validated" and row[A3:A3 + 3] == ["N/A", "Error", "N/A"]
    assert run["outcome_text"] == "Error – A4"


def test_outcome_combines_every_part():
    run = evaluate(_run(
        lines=2,
        exceptions=[("AKAReviewAgent", 1, "AKA_NOT_FOUND"), ("SalesOrderReviewAgent", 0, "EX-011")],
        reviews=[("AKA", "UPDATE_REQUIRED", 0), ("PRICING", "UPDATE_REQUIRED", 0)]))
    assert run["outcome_text"] == "Stopped - A3; Exception – A5; Action Required – A3, A4"


def test_new_review_statuses_are_labelled():
    run = evaluate(_run(lines=1, reviews=[("AKA", s, 0) for s in
                                          ("NO_ACTION", "UPDATE_REQUIRED", "EXCEPTION", "WARNING",
                                           "NOT_VERIFIABLE", "ERROR")]))
    assert [row[OUTCOME] for row in quote_rows(run)] == [
        "Validated", "Action Required", "Exception", "Warning", "Not verifiable", "Not validated"]


def test_line_without_results_is_not_run():
    run = evaluate(_run(lines=1))
    row = quote_rows(run)[0]
    assert row[A3:A3 + 3] == ["Not run"] * 3 and len(row) == len(QUOTE_HEADERS)
    assert run["outcome_text"] == "Not run – A3, A4, A5"


def test_agent_with_no_rows_of_its_own_is_na():
    run = evaluate(_run(lines=1, reviews=[("AKA", "NO_ACTION", 0), ("PRICING", "NO_ACTION", 0)]))
    assert run["stage_results"]["A5"] == "N/A" and run["outcome_text"] == "Pass"


def test_retried_exceptions_are_counted_once():
    run = evaluate(_run(exceptions=[("CustomerAgent", None, "EX-005_CUSTOMER_NOT_FOUND", "m")] * 3))
    assert run["exception_count"] == 1


def test_sales_order_comment_starts_with_order_line():
    run = _run(lines=1, reviews=[("SALES_ORDER", "UPDATE_REQUIRED", 0)])
    run["reviews"][0].update(sales_order_id="406002-OSH", sales_order_detail_id="52002", release_id="3480002",
                             message="Update this order line to 11.90.")
    row = quote_rows(evaluate(run))[0]
    assert row[COMMENT] == "SO 406002-OSH / detail 52002 / release 3480002: Update this order line to 11.90."


def test_unset_iqms_value_is_shown_as_not_set():
    run = _run(lines=1, reviews=[("AKA", "UPDATE_REQUIRED", 0)])
    run["reviews"][0]["system_value"] = None
    row = quote_rows(evaluate(run))[0]
    assert row[QUOTE_HEADERS.index("Value in IQMS")] == "(not set)"


def test_field_names_are_normalized():
    from app.modules.reporting.review_workbook import _field_label

    assert _field_label("customer_part_number", None) == "Customer part number"
    assert _field_label(None, "AKA customer part number") == "Customer part number"
    assert _field_label("rev", None) == _field_label(None, "AKA revision") == "Revision"
    assert _field_label("minimum_selling_qty", None) == "Minimum selling quantity (MOQ)"
    assert _field_label("None", "AKA selling multiple") == "Selling multiples (box quantity)"
    assert _field_label("some_new_field", None) == "Some new field"
    assert _field_label("(none)", None) == ""


def test_workbook_sheets_links_and_username():
    stopped_a2 = _run(quote_id="64400-002", initiated_by="jdoe", exceptions=[(
        "CustomerAgent", None, "EX-006",
        "Customer 'Polaris' is ambiguous: multiple possible customers or divisions were found "
        "(11510 POLARIS INDUSTRIES; 11511 POLARIS - SPIRIT LAKE); manual review is required.")])
    stopped_a1 = _run(quote_id="62942-015A", initiated_by="jdoe", exceptions=[(
        "ExtractionAgent", None, "EXTRACTION_EX-002",
        "Extraction REJECT for file a.pdf: required column(s) missing from this document's Part Pricing "
        "table header: Mold Number, Box Quantity (Parts/Box). | codes: ['EX-002']")])
    validated = _run(quote_id="60215-015", initiated_by="asmith", reviews=[("AKA", "UPDATE_REQUIRED", 0)])
    runs = [evaluate(r) for r in (stopped_a2, stopped_a1, validated)]

    content, names = build_workbook_from_runs(runs, generated_at=T0)
    assert names == ["Read Me", "Dashboard", "Processing Audit", "Quotes Requiring Attention",
                     A1_SHEET, A2_SHEET, "60215-015", "Business Rules and Requirements"]
    wb = load_workbook(BytesIO(content))

    dashboard = wb["Dashboard"]
    assert dashboard["B8"].value == "jdoe, asmith"
    assert dashboard["I12"].hyperlink.location == f"'{A2_SHEET}'!A1"
    assert dashboard["I14"].value == "Go to 60215-015"

    a1 = wb[A1_SHEET]
    assert a1["C3"].value == "EX-002"
    assert a1["D3"].value == "Mold Number, Box Quantity (Parts/Box)"

    a2 = wb[A2_SHEET]
    assert a2["E3"].value == "Ambiguous"
    assert a2["F3"].value == "11510 POLARIS INDUSTRIES · 11511 POLARIS - SPIRIT LAKE"

    quote = wb["60215-015"]
    assert quote["G8"].value == "Action Required – A3"
    assert [quote.cell(row=12, column=c).value for c in range(1, len(QUOTE_HEADERS) + 1)] == QUOTE_HEADERS
    assert wb["Processing Audit"]["H5"].value == "asmith"


def test_timestamped_report_file_name(monkeypatch):
    from app.core.config import settings
    from app.modules.reporting.service import timestamped_file_name

    monkeypatch.setattr(settings, "ENVIRONMENT", "DEV")
    stamp = datetime(2026, 11, 27, 13, 40, 5)
    assert timestamped_file_name("EVCO_Review_Per_Quote.xlsx", stamp) == "DEV_EVCO_Review_Per_Quote_11-27-2026_134005.xlsx"
    assert timestamped_file_name("Report", stamp) == "DEV_Report_11-27-2026_134005.xlsx"
    # Date already in the name: not repeated.
    assert (timestamped_file_name("Agentic AI Quote Validation Report 11-27-2026.xlsx", stamp)
            == "DEV_Agentic AI Quote Validation Report 11-27-2026_134005.xlsx")
    # Prefix already present: not repeated.
    assert timestamped_file_name("DEV_Report.xlsx", stamp) == "DEV_Report_11-27-2026_134005.xlsx"
    monkeypatch.setattr(settings, "ENVIRONMENT", "PROD")
    assert timestamped_file_name("Report.xlsx", stamp) == "PROD_Report_11-27-2026_134005.xlsx"


def test_rules_reference_has_active_rule_status():
    from app.modules.reporting.rule_reference import RULE_REFERENCE, RULE_REFERENCE_HEADERS

    column = RULE_REFERENCE_HEADERS.index("Rule Status")
    assert all(len(entry) == len(RULE_REFERENCE_HEADERS) for entry in RULE_REFERENCE)
    assert {entry[column] for entry in RULE_REFERENCE} <= {"Active", "Inactive"}


def test_latest_run_per_quote_keeps_newest():
    older = _run(created_at=datetime(2026, 11, 1))
    newer = _run(created_at=datetime(2026, 11, 2))
    other = _run(quote_id="99999-001", created_at=datetime(2026, 11, 1))
    kept = latest_run_per_quote([older, newer, other])
    assert [run["processing_id"] for run in kept] == [newer["processing_id"], other["processing_id"]]


def test_iso_dates_in_text_become_mm_dd_yyyy():
    from app.modules.reporting.review_workbook import _clean

    assert _clean("effective 2026-07-06, comment 65150-003") == "effective 07-06-2026, comment 65150-003"
    assert _clean("65150-003") == "65150-003"


def test_price_effective_date_is_date_only():
    from app.modules.reporting.review_workbook import _date_only

    assert _date_only(datetime(2026, 7, 6, 0, 0)) == datetime(2026, 7, 6, 0, 0).date()


def test_comment_cleanup_keeps_slashes_and_removes_api_codes():
    from app.modules.reporting.client_report import _readable_comment

    assert _readable_comment("the quote has '6429/9481662'.") == "the quote has '6429/9481662'."
    assert _readable_comment("SO 302139-AMP / detail 78841: hold") == "SO 302139-AMP / detail 78841: hold"
    assert _readable_comment("Add a new price break; PRICE_BREAK_WRITE_GAP") == "Add a new price break"
