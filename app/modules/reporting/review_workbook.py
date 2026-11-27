"""
Quote validation workbook in the "Agentic AI Quote Validation" report layout:

    Read Me, Dashboard, Processing Audit, Quotes Requiring Attention,
    Extraction Exceptions (A1), Customer Exceptions (A2), one sheet per quote that reached
    line validation, and Business Rules and Requirements.

Every value comes from the database (quote_processing, quote_audit, quote_line_items,
quote_scans, quote_scan_files, exception_logs, review_rows), read with SELECT statements only.

Vocabulary (one colour per label, used on every sheet):
- Business Rule Outcome of a row: Validated, Action Required, Exception, Warning,
  Not verifiable, Not validated, N/A.
- Agent cell of a row: Pass, Action Required, Fail, Warning, Not verifiable, Error, N/A, Not run.
  The agent that owns the row (AKA -> A3, PRICING -> A4, SALES_ORDER -> A5) shows the row's result;
  the other agents show N/A, or Not run when A3 failed the line (A4 and A5 do not run after an A3 Fail).

Rules:
- review_rows.status: NO_ACTION -> Validated, UPDATE_REQUIRED -> Action Required,
  EXCEPTION -> Exception, WARNING -> Warning, NOT_VERIFIABLE -> Not verifiable, ERROR -> Not validated.
- Line exceptions (exception_logs with a line_item_id): codes ending in _FAILED or _SKIPPED mean our
  agent could not complete the check (Error / Not validated); any other code is a business exception
  (Fail / Exception).
- A1 fails when extraction rejected the quote; A2 fails when the customer was not found or is
  ambiguous (A2 is Not run after an A1 Fail). A quote stopped at A1 or A2 is listed on the A1 / A2
  sheet and gets no quote sheet; A3-A5 are Not run.
- Quote outcome: "Stopped - A1" / "Stopped - A2", otherwise the parts that apply, joined by "; ":
  "Stopped - A3" (a line failed at A3), "Exception – A4, A5", "Error – A<n>",
  "Action Required – A3, A4, A5", "Not run – A<n>" (an agent recorded nothing for the quote).
  No part -> "Pass" (warnings and not-verifiable rows need no change).
- Quote Validation End: the latest agent timestamp of the run (exception_logs and review_rows),
  falling back to quote_processing.completed_at.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from io import BytesIO
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from uuid import UUID

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink

from app.database.connection import DatabaseConnection
from app.modules.reporting.client_report import BLOCKED_BY_IQMS, BLOCKED_CODE_MARKER, _readable_comment
from app.modules.reporting.rule_reference import (
    RULE_REFERENCE,
    RULE_REFERENCE_HEADERS,
    RULE_REFERENCE_SHEET,
)

TITLE_PREFIX = "Agentic AI Quote Validation – "
STAGES = ("A1", "A2", "A3", "A4", "A5")
LINE_STAGES = ("A3", "A4", "A5")
# Agent names used by runs processed before the standard names were introduced.
LEGACY_AGENT_STAGE = {
    "ExtractionAgent": "A1", "extraction": "A1",
    "CustomerAgent": "A2", "customer_resolution": "A2",
    "InventoryAgent": "A3", "inventory": "A3", "AKAReviewAgent": "A3",
    "PricingAgent": "A4", "pricing": "A4", "PricingReviewAgent": "A4",
    "SalesOrderAgent": "A5", "SalesOrderReviewAgent": "A5",
}
AREA_STAGE = {"AKA": "A3", "PRICING": "A4", "SALES_ORDER": "A5"}
STAGE_CONTEXT = {"A3": "Inventory / AKA", "A4": "Pricing", "A5": "Sales Order"}

# review_rows.status -> Business Rule Outcome
STATUS_LABELS = {
    "NO_ACTION": "Validated",
    "UPDATE_REQUIRED": "Action Required",
    "EXCEPTION": "Exception",
    "WARNING": "Warning",
    "NOT_VERIFIABLE": "Not verifiable",
    "ERROR": "Not validated",
}
# Business Rule Outcome -> agent cell
OUTCOME_AGENT_CELL = {
    "Validated": "Pass",
    "Action Required": "Action Required",
    "Exception": "Fail",
    "Warning": "Warning",
    "Not verifiable": "Not verifiable",
    "Not validated": "Error",
    "N/A": "N/A",
}
# Whole-quote result of one agent: the first of these found in its cells wins.
AGENT_PRIORITY = ("Fail", "Error", "Action Required", "Warning", "Pass", "Not verifiable", "N/A", "Not run")

DASHBOARD_SHEET = "Dashboard"
README_SHEET = "Read Me"
AUDIT_SHEET = "Processing Audit"
ATTENTION_SHEET = "Quotes Requiring Attention"
A1_SHEET = "Extraction Exceptions (A1)"
A2_SHEET = "Customer Exceptions (A2)"
FIXED_SHEETS = {README_SHEET, DASHBOARD_SHEET, AUDIT_SHEET, ATTENTION_SHEET, A1_SHEET, A2_SHEET, RULE_REFERENCE_SHEET}
MAX_SHEET_NAME = 31

# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------
def _fill(rgb: str) -> PatternFill:
    return PatternFill("solid", fgColor=rgb)


HEADER_FILL = _fill("5947BA")
LILAC_FILL = _fill("F4F2FC")
WHITE_FILL = _fill("FFFFFF")
HEADER_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=14, color="5947BA")
SECTION_FONT = Font(bold=True, size=12, color="5947BA")
BOLD = Font(bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")
CENTER = Alignment(horizontal="center", vertical="top", wrap_text=True)
LINE_BREAK = Border(top=Side(style="medium", color="5947BA"))
EXCEPTION_TAB = "C00000"
ATTENTION_TAB = "ED7D31"
DATE_FORMAT = "mm-dd-yyyy h:mm AM/PM"
DATE_ONLY_FORMAT = "mm-dd-yyyy"
PRICE_FORMAT = "0.00##"

STATUS_FILLS = {
    "Pass": "E6F4EA", "Validated": "E6F4EA",
    "Action Required": "FFD8A8",
    "Fail": "F8D7DA", "Exception": "F8D7DA",
    "Warning": "FFF3CD",
    "Not verifiable": "EDEDED",
    "Error": "3F3F46", "Not validated": "3F3F46",
    "N/A": "DDE3EA",
    "Not run": "F2F2F2",
}
# Text colour for each status: a darker shade of its own fill, so the label reads in its colour.
STATUS_FONTS = {
    "Pass": "1E7B34", "Validated": "1E7B34",
    "Action Required": "B54708",
    "Fail": "B42318", "Exception": "B42318",
    "Warning": "8A6100",
    "Not verifiable": "595959",
    "Error": "FFFFFF", "Not validated": "FFFFFF",
    "N/A": "44546A",
    "Not run": "7F7F7F",
}

# Dates written as YYYY-MM-DD inside text (messages, values) are shown as MM-DD-YYYY.
ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_ILLEGAL_SHEET_CHARS = re.compile("[" + re.escape("[]:*?/" + chr(92)) + "]")
_EX_CODE_RE = re.compile(r"EX-\d+[a-z]?", re.IGNORECASE)

QUOTE_HEADERS = [
    "Line No.", "Mold No.", "EVCO Part No.", "Manufacturing / BOM No.", "Customer Part No.", "Description",
    "Box Qty", "MOQ", "Price",
    "A3 Evaluate Inventory, BOM & AKA", "A4 Determine Pricing & Confirm Actions", "A5 Sales Order Evaluation",
    "IQMS Context", "Field", "Business Rule(s)", "Business Rule Outcome",
    "Quote Value", "Value in IQMS", "Value to be applied to IQMS", "Comments",
]
QUOTE_WIDTHS = [9, 9, 11, 15, 13, 20, 7, 9, 10, 14, 13, 14, 15, 24, 14, 15, 18, 28, 21, 64]
QUOTE_HEADER_ROW = 12
AGENT_COLUMNS = (10, 11, 12)            # A3, A4, A5
OUTCOME_COLUMN = 16                      # Business Rule Outcome
PRICE_COLUMN = 9

AUDIT_HEADERS = [
    "Quote ID", "PDF Filename", "Customer", "Final Outcome", "Process ID",
    "Quote Validation Start", "Quote Validation End", "Initiated By",
]
ATTENTION_HEADERS = [
    "Quote ID", "PDF Filename", "Customer", "Processing Outcome", "Lines", "Lines Needing Attention",
    "Action Required", "Exceptions", "Warnings", "Open Sheet",
]
A1_HEADERS = [
    "Quote No.", "PDF Filename", "Exception Code", "Missing / Invalid Item(s)", "Details", "Process ID",
    "Quote Validation Start", "Quote Validation End",
]
A2_HEADERS = [
    "Quote No.", "PDF Filename", "Customer Name on Quote", "Exception Code", "Customer Resolution Status",
    "Possible Matches in IQMS", "Details", "Process ID", "Quote Validation Start", "Quote Validation End",
]
DASHBOARD_HEADERS = [
    "Quote", "Customer", "A1 Extraction", "A2 Customer", "A3 Inventory", "A4 Pricing", "A5 Sales Order",
    "Processing Outcome", "Open Sheet",
]


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
def _fetch(cursor, sql: str, params: Tuple[Any, ...]) -> List[Dict[str, Any]]:
    cursor.execute(sql, params)
    if cursor.description is None:
        return []
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def load_runs(processing_ids: Sequence[UUID]) -> List[Dict[str, Any]]:
    """Every value the workbook needs, read with SELECT statements only."""
    ids = [str(pid) for pid in processing_ids]
    with DatabaseConnection().connect() as db, db.cursor() as cursor:
        runs = _fetch(cursor, """
            SELECT qp.processing_id, qp.quote_id, qp.filename, qp.created_at, qp.completed_at,
                   qs.scan_started_at, qs.initiated_by, qa.customer_name, qa.customer_no, qa.effective_date,
                   qp.raw_extracted_json
            FROM quote_processing qp
            LEFT JOIN quote_audit qa ON qa.processing_id = qp.processing_id
            LEFT JOIN quote_scan_files qsf ON qsf.scan_file_id = qp.scan_file_id
            LEFT JOIN quote_scans qs ON qs.scan_id = qsf.scan_id
            WHERE qp.processing_id = ANY(%s::uuid[])
        """, (ids,))
        for run in runs:
            raw = run.pop("raw_extracted_json", None)
            if isinstance(raw, str):
                raw = json.loads(raw) if raw else None
            run["type"] = raw.get("type") if isinstance(raw, dict) else None
        lines = _fetch(cursor, """
            SELECT line_item_id, processing_id, line_number, mold_number, evco_part_id, bom_id,
                   customer_part_number, description, parts, moq, price
            FROM quote_line_items
            WHERE processing_id = ANY(%s::uuid[])
            ORDER BY line_number, created_at
        """, (ids,))
        exceptions = _fetch(cursor, """
            SELECT processing_id, line_item_id, agent_name, exception_code, exception_message, created_at
            FROM exception_logs
            WHERE processing_id = ANY(%s::uuid[])
            ORDER BY created_at
        """, (ids,))
        reviews = _fetch(cursor, """
            SELECT processing_id, line_item_id, line_number, review_area, rule_code, check_name,
                   status, message, field, quote_value, system_value, proposed_value,
                   sales_order_id, sales_order_detail_id, release_id, created_at
            FROM review_rows
            WHERE processing_id = ANY(%s::uuid[])
            ORDER BY line_number, review_area, sort_order
        """, (ids,))
    return _assemble(runs, lines, exceptions, reviews)


def _assemble(runs, lines, exceptions, reviews) -> List[Dict[str, Any]]:
    by_run = {r["processing_id"]: dict(r, lines=[], exceptions=[], reviews=[]) for r in runs}
    for key, rows in (("lines", lines), ("exceptions", exceptions), ("reviews", reviews)):
        for row in rows:
            if row["processing_id"] in by_run:
                by_run[row["processing_id"]][key].append(row)
    return list(by_run.values())


def latest_run_per_quote(runs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One run per quote number: the latest one. Order of first appearance is kept."""
    latest: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for run in runs:
        key = run["quote_id"] or str(run["processing_id"])
        if key not in latest:
            order.append(key)
            latest[key] = run
        elif (run["created_at"] or datetime.min) > (latest[key]["created_at"] or datetime.min):
            latest[key] = run
    return [latest[key] for key in order]


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------
def _clean(value: Any) -> Any:
    """Makes a value Excel can store: UUIDs become text, timezone-aware datetimes lose their zone,
    and ISO dates inside text are written as MM-DD-YYYY."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.replace(tzinfo=None)
    if isinstance(value, str):
        return ISO_DATE_RE.sub(lambda m: f"{m.group(2)}-{m.group(3)}-{m.group(1)}", value)
    return value


def _date_only(value: Any) -> Any:
    """Price Effective Date is a date, not a timestamp."""
    return value.date() if isinstance(value, datetime) else value


# The agents name a field either with its API name (field) or a sentence (check_name). Every variant
# seen in review_rows maps to one display label; keys are lower case.
FIELD_LABELS = {
    "Customer number, customer name": ("customer", "aka customer"),
    "Customer part number": ("customer_part_number", "aka customer part number",
                             "sales order customer part number"),
    "Description": ("part_description", "aka description"),
    "Inventory description": ("inventory description",),
    "Revision": ("rev", "aka revision"),
    "Currency": ("currency", "aka currency"),
    "Manufacturing / BOM number": ("manufacturing_bom_number", "aka manufacturing/bom",
                                   "aka manufacturing/bom number"),
    "Minimum selling quantity (MOQ)": ("minimum_selling_qty", "aka_moq", "aka minimum sell quantity",
                                       "aka minimum sell quantity (duplicate rule)", "minimum sell quantity"),
    "Selling multiples (box quantity)": ("selling_multiples_of", "aka selling multiple", "selling multiple"),
    "Parts per box": ("box_quantity", "parts_per_box", "parts per box"),
    "SO item number (mold number)": ("mold_number", "so_item_number", "aka mold number (so item info)",
                                     "mold number on sales order item information", "mold number"),
    "AKA record (all AKA fields)": ("aka_record", "aka record exists", "aka check", "aka review",
                                    "aka review note"),
    "EVCO part number": ("evco part in inventory",),
    "MOQ vs box quantity": ("moq vs box quantity",),
    "Quantity break of 1": ("quantity break of 1", "quantity break of 1 warning", "quantity break warning"),
    "Open sales orders": ("open sales orders", "scope open sales orders", "open releases"),
    "Price break": ("price_break", "price break for this quote"),
    "Effective date": ("effective_date", "price break effective date"),
    "Inactive date": ("inactive_date", "price break inactive date", "previous price inactive date"),
    "Price date": ("price_date", "price break price date"),
    "Comment": ("comment", "price break comment"),
    "Quantity (MOQ tier)": ("quantity", "price break quantity"),
    "MOQ": ("moq",),
    "Unit price": ("price", "price break unit price"),
    "Unit price (next release)": ("sales order unit price", "sales order price for next release"),
    "Pricing review": ("pricing check", "pricing review", "pricing review note"),
    "On hold": ("on_hold", "manufacturing hold"),
    "Ship hold": ("ship_hold", "ship hold"),
    "Release quantity vs MOQ": ("qty_vs_moq", "release quantity vs moq"),
    "Sales order review": ("sales_order check", "sales_order review", "sales_order review note",
                           "sales order review", "sales order agent validation"),
}
_FIELD_LOOKUP = {alias: label for label, aliases in FIELD_LABELS.items() for alias in aliases}
_NO_FIELD = {"", "none", "(none)", "null", "—"}
_UPPER_WORDS = {"aka", "moq", "bom", "so", "evco", "iqms"}


def _field_label(field: Any, check_name: Any) -> str:
    """One display name per field, whichever way the agent named it. Unknown names are written
    in sentence case."""
    for raw in (field, check_name):
        text = str(raw or "").strip()
        if text.lower() in _NO_FIELD or not any(ch.isalnum() for ch in text):
            continue
        label = _FIELD_LOOKUP.get(text.lower())
        if label:
            return label
        words = text.replace("_", " ").split()
        return " ".join(
            w.upper() if w.lower() in _UPPER_WORDS
            else (w[:1].upper() + w[1:]) if i == 0
            else w
            for i, w in enumerate(words))
    return ""


def _so_prefix(rev: Dict[str, Any]) -> str:
    parts = []
    if rev.get("sales_order_id"):
        parts.append(f"SO {rev['sales_order_id']}")
    if rev.get("sales_order_detail_id"):
        parts.append(f"detail {rev['sales_order_detail_id']}")
    if rev.get("release_id"):
        parts.append(f"release {rev['release_id']}")
    return " / ".join(parts)


def _comment(rev: Dict[str, Any]) -> str:
    """API codes removed, 'Blocked by IQMS' where it applies, and Sales Order comments start with the
    order line they are about."""
    text = rev.get("message") or ""
    readable = _readable_comment(text)
    if BLOCKED_CODE_MARKER in text:
        readable = f"{readable}; {BLOCKED_BY_IQMS}" if readable else BLOCKED_BY_IQMS
    prefix = _so_prefix(rev) if rev.get("review_area") == "SALES_ORDER" else ""
    if prefix and not readable.startswith("SO "):
        readable = f"{prefix}: {readable}" if readable else prefix
    return readable


def _exception_code(code: Any) -> str:
    """'EXTRACTION_EX-002' -> 'EX-002'; codes without an EX number are kept as they are."""
    text = str(code or "")
    match = _EX_CODE_RE.search(text)
    return match.group(0).upper() if match else text


def _is_error_code(code: Any) -> bool:
    """Our agent could not complete the check (as opposed to a business exception)."""
    text = str(code or "").upper()
    return text.endswith("_FAILED") or text.endswith("_SKIPPED")


def _unique_exceptions(excs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The same exception logged again by a retry is shown once."""
    seen: Set[Tuple[Any, ...]] = set()
    unique = []
    for exc in excs:
        key = (exc["line_item_id"], exc["agent_name"], exc["exception_code"], exc["exception_message"])
        if key not in seen:
            seen.add(key)
            unique.append(exc)
    return unique


# ---------------------------------------------------------------------------
# Stage and outcome rules
# ---------------------------------------------------------------------------
def _review_entry(rev: Dict[str, Any]) -> Dict[str, Any]:
    stage = AREA_STAGE.get(rev["review_area"], "")
    outcome = STATUS_LABELS.get(rev["status"], str(rev["status"] or ""))
    system, proposed = rev.get("system_value"), rev.get("proposed_value")
    if system in (None, "") and proposed not in (None, "") and outcome == "Action Required":
        system = "(not set)"
    return {
        "stage": stage, "context": STAGE_CONTEXT.get(stage, ""),
        "field": _field_label(rev.get("field"), rev.get("check_name")),
        "rule": rev.get("rule_code") or "", "outcome": outcome,
        "quote": rev.get("quote_value"), "system": system, "proposed": proposed,
        "comment": _comment(rev),
    }


def _exception_entry(exc: Dict[str, Any], stage: str) -> Dict[str, Any]:
    outcome = "Not validated" if _is_error_code(exc["exception_code"]) else "Exception"
    return {
        "stage": stage, "context": STAGE_CONTEXT.get(stage, ""), "field": "",
        "rule": _exception_code(exc["exception_code"]), "outcome": outcome,
        "quote": None, "system": None, "proposed": None,
        "comment": _readable_comment(exc["exception_message"] or ""),
    }


def _join_stages(stages: Set[str]) -> str:
    return ", ".join(s for s in STAGES if s in stages)


def evaluate(run: Dict[str, Any]) -> Dict[str, Any]:
    """Adds per-line entries and agent cells, the A1-A5 results, the outcome, counts, start and end
    (rules in the module docstring)."""
    exceptions = _unique_exceptions(run["exceptions"])
    quote_excs: Dict[str, List[Dict[str, Any]]] = {"A1": [], "A2": []}
    line_ids = [line["line_item_id"] for line in run["lines"]]
    entries: Dict[Any, List[Dict[str, Any]]] = {lid: [] for lid in line_ids}

    for exc in exceptions:
        stage = LEGACY_AGENT_STAGE.get(exc["agent_name"] or "")
        if stage is None:
            continue
        if exc["line_item_id"] is None:
            if stage in quote_excs:
                quote_excs[stage].append(exc)
        elif exc["line_item_id"] in entries and stage in LINE_STAGES:
            entries[exc["line_item_id"]].append(_exception_entry(exc, stage))
    for rev in run["reviews"]:
        if rev["line_item_id"] in entries and rev["review_area"] in AREA_STAGE:
            entries[rev["line_item_id"]].append(_review_entry(rev))
    for lid in line_ids:
        entries[lid].sort(key=lambda e: LINE_STAGES.index(e["stage"]))   # stable: keeps agent order

    a1 = "Fail" if quote_excs["A1"] else "Pass"
    a2 = "Not run" if quote_excs["A1"] else ("Fail" if quote_excs["A2"] else "Pass")
    quote_stop = "A1" if quote_excs["A1"] else "A2" if quote_excs["A2"] else None

    # Agent cells per entry.
    line_stopped: Dict[Any, bool] = {}
    for lid in line_ids:
        stopped = any(e["stage"] == "A3" and e["outcome"] == "Exception" for e in entries[lid])
        line_stopped[lid] = stopped
        for entry in entries[lid]:
            entry["cells"] = {
                stage: (OUTCOME_AGENT_CELL.get(entry["outcome"], "N/A") if stage == entry["stage"]
                        else "Not run" if stopped and stage in ("A4", "A5") and entry["stage"] == "A3"
                        else "N/A")
                for stage in LINE_STAGES
            }

    all_entries = [e for lid in line_ids for e in entries[lid]]
    stage_results: Dict[str, str] = {"A1": a1, "A2": a2}
    for stage in LINE_STAGES:
        if quote_stop:
            stage_results[stage] = "Not run"
            continue
        cells = {e["cells"][stage] for e in all_entries}
        stage_results[stage] = next((c for c in AGENT_PRIORITY if c in cells), "Not run")

    def stages_with(outcome: str, skip: Optional[Set[str]] = None) -> Set[str]:
        return {e["stage"] for e in all_entries if e["outcome"] == outcome} - (skip or set())

    if quote_stop:
        parts = [f"Stopped - {quote_stop}"]
        category = "Fail"
    else:
        parts = []
        stopped_a3 = any(line_stopped.values())
        if stopped_a3:
            parts.append("Stopped - A3")
        exc_stages = stages_with("Exception", {"A3"} if stopped_a3 else set())
        if exc_stages:
            parts.append(f"Exception – {_join_stages(exc_stages)}")
        err_stages = stages_with("Not validated")
        if err_stages:
            parts.append(f"Error – {_join_stages(err_stages)}")
        act_stages = stages_with("Action Required")
        if act_stages:
            parts.append(f"Action Required – {_join_stages(act_stages)}")
        not_run = {s for s in LINE_STAGES if stage_results[s] == "Not run"}
        if not_run and not stopped_a3:
            parts.append(f"Not run – {_join_stages(not_run)}")
        category = ("Fail" if stopped_a3 or exc_stages else "Error" if err_stages
                    else "Action Required" if act_stages else "Not run" if parts else "Pass")
    outcome_text = "; ".join(parts) if parts else "Pass"

    lines_needing_attention = sum(
        1 for lid in line_ids if any(e["outcome"] in ("Action Required", "Exception") for e in entries[lid]))

    # Exception timestamps are naive and review timestamps are timezone-aware; compare them as naive local time.
    timestamps = [row["created_at"].replace(tzinfo=None) for row in run["exceptions"] + run["reviews"]
                  if row["created_at"]]

    run.update({
        "quote_exceptions": quote_excs,
        "entries": entries,
        "line_stopped": line_stopped,
        "stage_results": stage_results,
        "quote_stop": quote_stop,
        "outcome": "Pass" if outcome_text == "Pass" else category,
        "outcome_text": outcome_text,
        "line_count": len(line_ids),
        "lines_needing_attention": lines_needing_attention,
        "action_count": sum(1 for e in all_entries if e["outcome"] == "Action Required"),
        "exception_count": (len(quote_excs["A1"]) + len(quote_excs["A2"])
                            + sum(1 for e in all_entries if e["outcome"] == "Exception")),
        "warning_count": sum(1 for e in all_entries if e["outcome"] == "Warning"),
        "start": run.get("scan_started_at") or run["created_at"],
        "end": max(timestamps) if timestamps else run["completed_at"],
    })
    return run


def quote_rows(run: Dict[str, Any]) -> List[List[Any]]:
    """Table rows of one quote sheet (QUOTE_HEADERS order): every checked field, line by line.
    A line with nothing recorded gets one row with every agent Not run."""
    rows: List[List[Any]] = []
    for line in run["lines"]:
        base = [line["line_number"], line["mold_number"], line["evco_part_id"], line["bom_id"],
                line["customer_part_number"], line["description"], line["parts"], line["moq"], line["price"]]
        line_entries = run["entries"].get(line["line_item_id"], [])
        if not line_entries:
            rows.append(base + ["Not run"] * 3 + [None, None, None, "Not run", None, None, None,
                                                  "No agent results were recorded for this line."])
            continue
        for entry in line_entries:
            rows.append(base + [entry["cells"][s] for s in LINE_STAGES] + [
                entry["context"], entry["field"], entry["rule"], entry["outcome"],
                entry["quote"], entry["system"], entry["proposed"], entry["comment"]])
    return rows


# ---------------------------------------------------------------------------
# Sheet helpers
# ---------------------------------------------------------------------------
def _title(sheet, text: str) -> None:
    sheet["A1"] = TITLE_PREFIX + text
    sheet["A1"].font = TITLE_FONT


def _header(sheet, row: int, headers: Sequence[str]) -> None:
    for column, text in enumerate(headers, start=1):
        cell = sheet.cell(row=row, column=column, value=text)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)


def _status_style(cell, status: Any) -> None:
    """Colours a status cell. Outcome texts such as 'Action Required – A3' are coloured by their first part."""
    text = str(status or "")
    key = text if text in STATUS_FILLS else None
    if key is None:
        if text.startswith("Stopped") or text.startswith("Exception"):
            key = "Fail"
        elif text.startswith("Error"):
            key = "Error"
        elif text.startswith("Action Required"):
            key = "Action Required"
        elif text.startswith("Not run"):
            key = "Not run"
    if key:
        cell.fill = _fill(STATUS_FILLS[key])
        cell.font = Font(color=STATUS_FONTS[key], bold=True)


def _put(sheet, row: int, column: int, value: Any, fill: Optional[PatternFill] = None):
    cell = sheet.cell(row=row, column=column, value=_clean(value))
    cell.alignment = WRAP
    if isinstance(value, datetime):
        cell.number_format = DATE_FORMAT
    elif isinstance(value, date):
        cell.number_format = DATE_ONLY_FORMAT
    if fill is not None:
        cell.fill = fill
    return cell


def _link(cell, sheet_name: str) -> None:
    cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{sheet_name}'!A1")
    cell.font = Font(color="0563C1", underline="single")


def _widths(sheet, widths: Sequence[float]) -> None:
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width


def _table(sheet, header_row: int, headers: Sequence[str], rows: List[List[Any]],
           status_columns: Sequence[int] = (), link_column: Optional[int] = None,
           links: Sequence[Optional[str]] = ()) -> None:
    """Header plus banded rows (white / lilac). status_columns (1-based) are coloured by status."""
    _header(sheet, header_row, headers)
    for index, values in enumerate(rows):
        row = header_row + 1 + index
        band = WHITE_FILL if index % 2 == 0 else LILAC_FILL
        for column, value in enumerate(values, start=1):
            cell = _put(sheet, row, column, value, band)
            if column in status_columns:
                _status_style(cell, value)
            target = links[index] if link_column == column and index < len(links) else None
            if target:
                _link(cell, target)
    if rows:
        sheet.auto_filter.ref = f"A{header_row}:{get_column_letter(len(headers))}{header_row + len(rows)}"


def _sheet_name(raw: str, used: Set[str]) -> str:
    base = _ILLEGAL_SHEET_CHARS.sub("-", raw).strip()[:MAX_SHEET_NAME] or "Quote"
    name, counter = base, 2
    while name in used:
        suffix = f" ({counter})"
        name = base[: MAX_SHEET_NAME - len(suffix)] + suffix
        counter += 1
    return name


def _initiated_by(runs: List[Dict[str, Any]]) -> str:
    names = list(dict.fromkeys(str(r["initiated_by"]).strip() for r in runs if r.get("initiated_by")))
    return ", ".join(n for n in names if n) or "Unknown"


# ---------------------------------------------------------------------------
# Sheets
# ---------------------------------------------------------------------------
README_TEXT: List[Tuple[str, Optional[str]]] = [
    ("#What this report is", None),
    ("In one sentence", "The AI agents read the new quotes found in the shared network drive and check what is in "
                        "IQMS against each quote. Nothing in IQMS is changed: this report tells you what matches, "
                        "what needs changing, and what needs a decision."),
    ("The five agents", "A1 reads the quote PDF · A2 finds the customer in IQMS · A3 checks the inventory item and "
                        "the customer's AKA record · A4 checks the price breaks · A5 checks the customer's open "
                        "Sales Orders."),
    ("", None),
    ("#How to use it – start here", None),
    ("1. Dashboard", "One row per quote and one coloured cell per agent. Red and orange cells show where to look."),
    ("2. Open the quote", 'Click "Go to …" next to the quote. Each quote sheet has a summary at the top and one row '
                          "per checked field below."),
    ("3. Work by colour", "Red first (a decision is needed), then orange (enter the value shown), then amber (have "
                          "a look). Dark grey means our system had a problem: tell Support, nothing to fix in IQMS."),
    ("4. Order of changes", 'Changes can be made in any order. When changing a price break in IQMS, never use the '
                            '"update all Sales Orders" option: change only the order line named in the comment '
                            "(BR-006 / EX-013)."),
    ("5. After fixing", "Re-add the quote to the folder; the next run checks it again and should show green."),
    ("", None),
    ("#What is on a quote sheet", None),
    ("Summary at the top", "Quote number, type, price effective date, customer, PDF file, process ID, start and end "
                           "time, the Quote Outcome, and the results of A1 (reading the PDF) and A2 (finding the "
                           "customer)."),
    ("One row per field", "Below the summary, every field that was checked, line by line, grouped by IQMS context: "
                          "Inventory / AKA (A3), Pricing (A4) and Sales Order (A5). Each row is checked by its "
                          "relevant agent; the other agent columns show N/A. Price checks have one row per price "
                          "tier; Sales Order checks one set of rows per order line."),
    ("Business Rule Outcome", "The result for that field (same colours as below) after the validation according to "
                              "the business rules and requirements."),
    ("Quote Value · Value in IQMS · Value to be applied to IQMS",
     "What the quote says, what IQMS holds today, and – when something must change – exactly what to enter in IQMS."),
    ("Comments", "What was found and what to do, in one or two sentences. Sales Order comments start with the order "
                 'line they are about, e.g. "SO 406002-OSH / detail 52002 / release 3480002: …".'),
    ("Line items", "Each quote line is one coloured block (white / lilac, alternating), with a heavy line where the "
                   "next line item starts."),
    ("", None),
    ("#Colour key", None),
    ("@The same colours are used everywhere: Agent Columns, Business Rule Outcome, the Summary at the top of each "
     "quote, and the Dashboard.", None),
    ("!Colour / label", "What it means"),
    ("Pass / Validated", "Checked, and IQMS matches the quote."),
    ("Action Required", 'A value in IQMS must be changed. "Value to be applied to IQMS" says exactly what to enter.'),
    ("Fail / Exception", "A business problem a person has to decide on – not just a value to type in. When it "
                         "happens at A1, A2 or A3 the agents after it do not run."),
    ("Warning", "Nothing has to change in IQMS, but something looks unusual."),
    ("Not verifiable", "The check applies, but IQMS does not hold the data needed to do it."),
    ("Error / Not validated", "Our agents could not complete this check (for example, an agent timed out or "
                              "returned an unusable answer). It says nothing about the quote or IQMS. \"Error\" "
                              "appears in the agent column, \"Not validated\" as the outcome; the comment says what "
                              "failed."),
    ("N/A", "This agent does not check this field, or there was nothing to check."),
    ("Not run", "The agent did not run for this line or quote, because an earlier step stopped it."),
    ("", None),
    ("#Tabs", None),
    ("Dashboard", "Run totals, then every quote once with a coloured cell per agent."),
    ("Processing Audit", "Every quote in the run with its outcome, process ID, times and who started the run."),
    ("Quotes Requiring Attention", "Only the quotes that need work, with counts of lines, changes, exceptions and "
                                   "warnings."),
    ("Extraction Exceptions (A1)", "Quotes whose PDF could not be read or is missing information, with what is "
                                   "missing."),
    ("Customer Exceptions (A2)", "Quotes whose customer was not found in IQMS or matches more than one customer, "
                                 "with what to do."),
    ("<Quote No.>", "One sheet per quote that reached line validation: summary at the top, every checked field "
                    "below."),
    ("Business Rules and Requirements", 'The approved rules each check refers to (the codes in "Business Rule(s)").'),
]
README_KEY_FILLS = {
    "Pass / Validated": "Pass", "Action Required": "Action Required", "Fail / Exception": "Fail",
    "Warning": "Warning", "Not verifiable": "Not verifiable", "Error / Not validated": "Error",
    "N/A": "N/A", "Not run": "Not run",
}


def _readme_sheet(sheet) -> None:
    _title(sheet, "Read Me")
    row = 3
    for label, text in README_TEXT:
        if label.startswith("#"):
            sheet.cell(row=row, column=1, value=label[1:]).font = SECTION_FONT
        elif label.startswith("@"):
            _put(sheet, row, 1, label[1:])
            sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
        elif label.startswith("!"):
            for column, value in ((1, label[1:]), (2, text)):
                cell = sheet.cell(row=row, column=column, value=value)
                cell.fill = HEADER_FILL
                cell.font = HEADER_FONT
        elif label:
            label_cell = _put(sheet, row, 1, label)
            label_cell.font = BOLD
            if label in README_KEY_FILLS:
                _status_style(label_cell, README_KEY_FILLS[label])
            _put(sheet, row, 2, text)
            sheet.merge_cells(start_row=row, start_column=2, end_row=row, end_column=4)
        row += 1
    _widths(sheet, [30, 62, 23, 14])


def _target_sheet(run: Dict[str, Any], quote_sheets: Dict[Any, str]) -> str:
    if run["quote_stop"] == "A1":
        return A1_SHEET
    if run["quote_stop"] == "A2":
        return A2_SHEET
    return quote_sheets.get(run["processing_id"], DASHBOARD_SHEET)


def _dashboard_sheet(sheet, runs, quote_sheets, generated_at: datetime) -> None:
    _title(sheet, "Process Summary")
    starts = [run["start"] for run in runs if run["start"]]
    ends = [_clean(run["end"]) for run in runs if run["end"]]
    passed = sum(1 for run in runs if run["outcome_text"] == "Pass")
    summary = [
        ("Process Start", _clean(min(starts)) if starts else None),
        ("Process End", max(ends) if ends else generated_at),
        ("Total Quotes Processed", len(runs)),
        ("Valid Quotes / No Action Required", passed),
        ("Quotes Requiring Attention", len(runs) - passed),
        ("Initiated By", _initiated_by(runs)),
    ]
    for offset, (label, value) in enumerate(summary, start=3):
        sheet.cell(row=offset, column=1, value=label).font = BOLD
        cell = _put(sheet, offset, 2, value)
        cell.alignment = Alignment(horizontal="left", vertical="top")
    sheet.cell(row=10, column=1, value="Quotes in this run").font = SECTION_FONT

    rows, links = [], []
    for run in runs:
        target = _target_sheet(run, quote_sheets)
        results = run["stage_results"]
        rows.append([run["quote_id"], run["customer_name"], *[results[s] for s in STAGES],
                     run["outcome_text"], f"Go to {target}"])
        links.append(target)
    _table(sheet, 11, DASHBOARD_HEADERS, rows, status_columns=(8,), link_column=9, links=links)
    _widths(sheet, [30, 30, 14, 14, 15, 14, 15, 36, 30])


def _audit_sheet(sheet, runs) -> None:
    _title(sheet, "Processing Audit")
    rows = [[r["quote_id"], r["filename"], r["customer_name"], r["outcome_text"], r["processing_id"],
             r["start"], r["end"], r.get("initiated_by") or "Unknown"] for r in runs]
    _table(sheet, 2, AUDIT_HEADERS, rows, status_columns=(4,))
    _widths(sheet, [16, 30, 32, 34, 38, 20, 20, 20])


def _attention_sheet(sheet, runs, quote_sheets) -> None:
    _title(sheet, "Quotes Requiring Attention")
    sheet.sheet_properties.tabColor = ATTENTION_TAB
    rows, links = [], []
    for r in runs:
        if r["outcome_text"] == "Pass":
            continue
        target = _target_sheet(r, quote_sheets)
        early = r["quote_stop"] is not None
        rows.append([
            r["quote_id"], r["filename"], r["customer_name"], r["outcome_text"],
            None if early else r["line_count"], None if early else r["lines_needing_attention"],
            None if early else r["action_count"], r["exception_count"],
            None if early else r["warning_count"], f"Go to {target}",
        ])
        links.append(target)
    _table(sheet, 2, ATTENTION_HEADERS, rows, status_columns=(4,), link_column=10, links=links)
    _widths(sheet, [16, 30, 30, 34, 7, 12, 11, 11, 10, 30])


_MISSING_PATTERNS = (
    re.compile(r"table header: ([^.|]+)\."),
    re.compile(r"header field\(s\): ([^.|]+)\."),
    re.compile(r"required column '([^']+)'"),
)


def _missing_items(message: str, code: str) -> str:
    """The missing / invalid items named in an extraction message, e.g. 'Mold Number, Box Quantity'."""
    found: List[str] = []
    for pattern in _MISSING_PATTERNS:
        for match in pattern.findall(message or ""):
            for item in str(match).split(","):
                item = item.strip()
                if item and item not in found:
                    found.append(item)
    if found:
        return ", ".join(found)
    if code == "EX-001":
        return "Quote Type = Inactive"
    if "image" in (message or "").lower():
        return "Pricing table is an image"
    return ""


def _extraction_details(message: str) -> str:
    text = re.sub(r"^Extraction (REJECT|STOP) for file [^:]+:\s*", "", message or "")
    text = re.sub(r"\s*\|\s*codes:.*$", "", text)
    text = re.sub(r"\bEX-\d+[a-z]?:\s*", "", text)
    return text.replace(" | ", " ").strip()


def _a1_sheet(sheet, runs) -> None:
    _title(sheet, "Quotes Stopped at A1: PDF Extraction / Field Validation")
    sheet.sheet_properties.tabColor = EXCEPTION_TAB
    rows = []
    for r in runs:
        seen: Set[Tuple[str, str]] = set()
        for exc in r["quote_exceptions"]["A1"]:
            code = _exception_code(exc["exception_code"])
            message = exc["exception_message"] or ""
            details = _extraction_details(message)
            key = (code, _missing_items(message, code) or details)
            if key in seen:   # the same rejection logged by two agent names
                continue
            seen.add(key)
            rows.append([r["quote_id"], r["filename"], code, _missing_items(message, code),
                         details, r["processing_id"], r["start"], r["end"]])
    _table(sheet, 2, A1_HEADERS, rows, status_columns=())
    for index in range(len(rows)):
        _status_style(sheet.cell(row=3 + index, column=3), "Exception")
    _widths(sheet, [14, 30, 14, 30, 60, 38, 20, 20])


_CANDIDATES_RE = re.compile(r"were found \((.+)\)")


def _customer_status(code: str, message: str) -> str:
    text = f"{code} {message}".upper()
    if "AMBIGUOUS" in text or code == "EX-006":
        return "Ambiguous"
    if "NOT_FOUND" in text or "NOT FOUND" in text or code == "EX-005":
        return "Not found"
    return ""


def _customer_details(status: str, name: str) -> str:
    if status == "Not found":
        return (f"Customer {name} was not found in IQMS. Check the customer name on the quote, or set the "
                "customer up in IQMS, then resubmit the quote.")
    if status == "Ambiguous":
        return (f'Customer "{name}" matches more than one IQMS customer. Confirm which customer the quote is for, '
                "then resubmit the quote.")
    return ""


def _a2_sheet(sheet, runs) -> None:
    _title(sheet, "Quotes Stopped at A2: Customer Resolution")
    sheet.sheet_properties.tabColor = EXCEPTION_TAB
    rows = []
    for r in runs:
        if r["quote_exceptions"]["A1"]:
            continue
        seen: Set[Tuple[str, str]] = set()
        for exc in r["quote_exceptions"]["A2"]:
            code = _exception_code(exc["exception_code"])
            message = exc["exception_message"] or ""
            status = _customer_status(code, message)
            if (code, status) in seen:
                continue
            seen.add((code, status))
            match = _CANDIDATES_RE.search(message)
            matches = " · ".join(m.strip() for m in match.group(1).split(";")) if match else (
                "(no match)" if status == "Not found" else "")
            name = r["customer_name"] or ""
            rows.append([r["quote_id"], r["filename"], name, code, status, matches,
                         _customer_details(status, name) or _readable_comment(message),
                         r["processing_id"], r["start"], r["end"]])
    _table(sheet, 2, A2_HEADERS, rows, status_columns=())
    for index in range(len(rows)):
        for column in (3, 4, 5):
            _status_style(sheet.cell(row=3 + index, column=column), "Exception")
    _widths(sheet, [14, 30, 26, 14, 16, 40, 50, 38, 20, 20])


def _quote_sheet(sheet, run: Dict[str, Any]) -> None:
    _title(sheet, f"Quote {run['quote_id'] or ''}".strip())
    left = [
        ("Quote No.", run["quote_id"]), ("Type", run.get("type")),
        ("Price Effective Date", _date_only(run["effective_date"])),
        ("Customer Name", run["customer_name"]), ("Customer No.", run["customer_no"]),
        ("A1 PDF Extraction", run["stage_results"]["A1"]), ("A2 Customer Validation", run["stage_results"]["A2"]),
    ]
    right = [
        ("PDF Filename", run["filename"]), ("Process ID", run["processing_id"]),
        ("Quote Validation Start", run["start"]), ("Quote Validation End", run["end"]),
        ("Quote Outcome", run["outcome_text"]),
    ]
    for pairs, label_col, value_col, last_col in ((left, 1, 2, 5), (right, 6, 7, 12)):
        for offset, (label, value) in enumerate(pairs):
            row = 4 + offset
            label_cell = sheet.cell(row=row, column=label_col, value=label)
            label_cell.font = BOLD
            label_cell.fill = LILAC_FILL
            value_cell = _put(sheet, row, value_col, value, LILAC_FILL)
            value_cell.alignment = Alignment(horizontal="left", vertical="top")
            if label in ("A1 PDF Extraction", "A2 Customer Validation", "Quote Outcome"):
                _status_style(value_cell, value)
            sheet.merge_cells(start_row=row, start_column=value_col, end_row=row, end_column=last_col)

    _header(sheet, QUOTE_HEADER_ROW, QUOTE_HEADERS)
    rows = quote_rows(run)
    previous_line, band_index = object(), -1
    for index, values in enumerate(rows):
        row = QUOTE_HEADER_ROW + 1 + index
        new_line = values[0] != previous_line
        if new_line:
            band_index += 1
            previous_line = values[0]
        band = WHITE_FILL if band_index % 2 == 0 else LILAC_FILL
        for column, value in enumerate(values, start=1):
            cell = _put(sheet, row, column, value, band)
            if column in AGENT_COLUMNS or column == OUTCOME_COLUMN:
                _status_style(cell, value)
                cell.alignment = CENTER
            if column == PRICE_COLUMN and isinstance(value, (int, float)):
                cell.number_format = PRICE_FORMAT
            if new_line and index > 0:
                cell.border = LINE_BREAK
    if rows:
        sheet.auto_filter.ref = (f"A{QUOTE_HEADER_ROW}:{get_column_letter(len(QUOTE_HEADERS))}"
                                 f"{QUOTE_HEADER_ROW + len(rows)}")
    sheet.freeze_panes = f"A{QUOTE_HEADER_ROW + 1}"
    _widths(sheet, QUOTE_WIDTHS)


def _rules_sheet(sheet) -> None:
    _title(sheet, "Business Rules and Requirements")
    sheet["A2"] = "EVCO Quote Validation: Business Rules and Requirements"
    sheet["A2"].font = BOLD
    _header(sheet, 3, RULE_REFERENCE_HEADERS)
    for offset, entry in enumerate(RULE_REFERENCE, start=4):
        for column, value in enumerate(entry, start=1):
            sheet.cell(row=offset, column=column, value=value).alignment = WRAP
    _widths(sheet, [16, 12, 12, 40, 44, 70, 18, 30, 46])
    sheet.freeze_panes = "A4"
    sheet.auto_filter.ref = f"A3:{get_column_letter(len(RULE_REFERENCE_HEADERS))}{len(RULE_REFERENCE) + 3}"


# ---------------------------------------------------------------------------
# Workbook
# ---------------------------------------------------------------------------
def build_workbook_from_runs(runs: List[Dict[str, Any]], generated_at: datetime) -> Tuple[bytes, List[str]]:
    """Builds the workbook from evaluated runs. Returns (xlsx bytes, sheet names in tab order)."""
    used = set(FIXED_SHEETS)
    quote_sheets: Dict[Any, str] = {}
    for run in runs:
        if run["quote_stop"] is None:
            name = _sheet_name(run["quote_id"] or "Quote", used)
            used.add(name)
            quote_sheets[run["processing_id"]] = name

    workbook = Workbook()
    readme = workbook.worksheets[0]
    readme.title = README_SHEET
    _readme_sheet(readme)
    _dashboard_sheet(workbook.create_sheet(DASHBOARD_SHEET), runs, quote_sheets, generated_at)
    _audit_sheet(workbook.create_sheet(AUDIT_SHEET), runs)
    _attention_sheet(workbook.create_sheet(ATTENTION_SHEET), runs, quote_sheets)
    _a1_sheet(workbook.create_sheet(A1_SHEET), runs)
    _a2_sheet(workbook.create_sheet(A2_SHEET), runs)
    for run in runs:
        name = quote_sheets.get(run["processing_id"])
        if name:
            _quote_sheet(workbook.create_sheet(name), run)
    _rules_sheet(workbook.create_sheet(RULE_REFERENCE_SHEET))
    workbook.active = 1   # open on the Dashboard

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue(), list(workbook.sheetnames)


def build_review_workbook(processing_ids: Sequence[UUID], generated_at: datetime) -> Tuple[bytes, List[str]]:
    """Builds the workbook for the given processing IDs. Returns (xlsx bytes, sheet names)."""
    runs = [evaluate(run) for run in latest_run_per_quote(load_runs(processing_ids))]
    return build_workbook_from_runs(runs, generated_at)
