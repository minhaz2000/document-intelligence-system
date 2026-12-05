"""Evaluate the real pipeline against the generated ground truth.

    python scripts/evaluate.py --mode rules|llm|both

For each mode, every file in ``data/ground_truth.json`` is uploaded through the REST API (FastAPI test
client, a fresh SQLite database under ``backend/var/eval/<mode>``) in ground-truth order, then the
worker processes the queue one job at a time (timed), and the results are read back through the API.
``rules`` runs fully offline (no Gemini key: rule-based extraction, hashing embeddings); ``llm`` uses
the Gemini settings from ``.env``.

Writes ``reports/evaluation.json`` and ``reports/evaluation.md`` and copies the summary table into
README.md between the ``EVALUATION`` markers. Every number in those files comes from this run.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import platform
import shutil
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.extraction.normalize import normalize_text  # noqa: E402
from app.ingestion.ocr import OcrEngine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.worker import build_worker  # noqa: E402

API = "/api/v1"
SCALAR_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency")
MONEY_FIELDS = ("subtotal", "tax", "total")
TOLERANCE = Decimal("0.01")
CODE_ONLY = {"LINE_ITEM_MISMATCH", "SUBTOTAL_MISMATCH", "TOTAL_MISMATCH", "INVALID_DATE", "DUPLICATE_INVOICE", "DUPLICATE_FILE"}
MIME = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png", "tiff": "image/tiff", "csv": "text/csv",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xls": "application/vnd.ms-excel"}
README_START, README_END = "<!-- EVALUATION:START -->", "<!-- EVALUATION:END -->"

# --- comparison helpers ---------------------------------------------------------------------------


def _decimal(value: Any) -> Decimal | None:
    try:
        return None if value is None else Decimal(str(value))
    except InvalidOperation:
        return None


def field_equal(name: str, expected: Any, actual: Any) -> bool:
    """Exact match after normalisation; amounts within 0.01; an absent value must stay null."""
    if expected is None:
        return actual is None
    if actual is None:
        return False
    if name in MONEY_FIELDS or name in ("quantity", "unit_price", "amount"):
        a, b = _decimal(expected), _decimal(actual)
        return a is not None and b is not None and abs(a - b) <= TOLERANCE
    if name in ("invoice_date", "currency"):
        return str(expected).upper() == str(actual).upper()
    return normalize_text(str(expected)) == normalize_text(str(actual))


def item_equal(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    """A line item matches when description, quantity, unit price and amount all match."""
    return all(field_equal(k, expected.get(k), actual.get(k)) for k in ("description", "quantity", "unit_price", "amount"))


def _number_key(value: str | None) -> str | None:
    return "".join(ch for ch in value.upper() if ch.isalnum()) if value else None


def match_invoices(truth: list[dict[str, Any]], predicted: list[dict[str, Any]]) -> tuple[list[tuple[dict, dict | None]], list[dict]]:
    """Pair ground-truth and extracted invoices of one document: by invoice number first, then by order."""
    pairs: dict[int, int] = {}
    used: set[int] = set()
    for gi, gt in enumerate(truth):
        key = _number_key(gt["invoice_number"])
        for pi, pred in enumerate(predicted):
            if key and pi not in used and _number_key(pred["invoice_number"]) == key:
                pairs[gi] = pi
                used.add(pi)
                break
    free = [pi for pi in range(len(predicted)) if pi not in used]
    for gi in range(len(truth)):
        if gi not in pairs and free:
            pairs[gi] = free.pop(0)
            used.add(pairs[gi])
    matched = [(gt, predicted[pairs[gi]] if gi in pairs else None) for gi, gt in enumerate(truth)]
    return matched, [p for pi, p in enumerate(predicted) if pi not in used]


def issue_keys(issues: list[dict[str, Any]], scored: set[str]) -> set[tuple[str, str]]:
    """(code, field) keys of the scored issue codes; mismatch codes are compared by code only."""
    return {(i["code"], "" if i["code"] in CODE_ONLY else (i.get("field") or "")) for i in issues if i["code"] in scored}


# --- running the pipeline -------------------------------------------------------------------------


def eval_settings(mode: str, workdir: Path) -> Settings:
    """Settings for one evaluation run: fresh SQLite + uploads, LLM on or off by mode."""
    overrides: dict[str, Any] = {
        "database_url": f"sqlite:///{(workdir / 'eval.db').as_posix()}",
        "upload_dir": workdir / "uploads",
        "queue_backend": "db",
        "api_key": None,
        "job_retry_base_seconds": 0,
    }
    if mode == "rules":
        overrides["gemini_api_key"] = None
    settings = Settings(**overrides)
    if mode == "llm" and not settings.llm_enabled:
        raise SystemExit("--mode llm needs GEMINI_API_KEY and LLM_MODEL in .env")
    return settings


def run_pipeline(mode: str, truth: dict[str, Any], data_dir: Path) -> list[dict[str, Any]]:
    """Upload every ground-truth file, process the queue, and collect per-file results from the API."""
    workdir = REPO_ROOT / "backend" / "var" / "eval" / mode
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    settings = eval_settings(mode, workdir)
    records: list[dict[str, Any]] = []
    with TestClient(create_app(settings)) as client:
        logging.getLogger().setLevel(logging.WARNING)
        for entry in sorted(truth["files"], key=lambda f: f["upload_order"]):
            path = data_dir / entry["file"]
            ext = path.suffix.lower().lstrip(".")
            response = client.post(f"{API}/documents", files=[("files", (path.name, path.read_bytes(), MIME.get(ext, "application/octet-stream")))])
            body = response.json()
            item = body["items"][0] if response.status_code == 202 else body["error"]["details"][0]
            records.append({"entry": entry, "upload": item, "document_id": item.get("document_id"), "seconds": 0.0, "attempts": 0})

        worker = build_worker(settings)
        by_document = {r["document_id"]: r for r in records if r["document_id"]}
        while True:
            worker.queue.recover_stale()
            job = worker.queue.claim_next(worker.worker_id)
            if job is None:
                break
            started = time.perf_counter()
            worker.run_job(job)
            record = by_document[job.document_id]
            record["seconds"] += time.perf_counter() - started
            record["attempts"] += 1
            print(f"  [{mode}] {record['entry']['file']}: {record['seconds']:.1f}s", flush=True)

        for record in records:
            if not record["document_id"]:
                continue
            doc_id = record["document_id"]
            record["document"] = client.get(f"{API}/documents/{doc_id}").json()
            record["results"] = client.get(f"{API}/documents/{doc_id}/results").json()
        worker.processor.session_factory.kw["bind"].dispose()
    return records


# --- metrics --------------------------------------------------------------------------------------


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    precision, recall = _rate(tp, tp + fp), _rate(tp, tp + fn)
    f1 = round(2 * precision * recall / (precision + recall), 4) if precision and recall else (0.0 if precision is not None and recall is not None else None)
    return {"precision": precision, "recall": recall, "f1": f1, "tp": tp, "fp": fp, "fn": fn}


def fp_cause(code: str, field: str | None, gt: dict[str, Any] | None, pred: dict[str, Any]) -> str:
    """Why an issue was raised that the ground truth does not expect, judged from the extracted values."""
    if gt is None:
        return "issue on an invoice that does not exist in the ground truth"
    if code == "MISSING_FIELD":
        printed = field in SCALAR_FIELDS and gt.get(field) is not None
        return "MISSING_FIELD: value is printed but was not extracted" if printed and pred.get(field) is None else "MISSING_FIELD: other"
    misread = [name for name in ("subtotal", "tax", "total") if not field_equal(name, gt[name], pred[name])]
    if code == "TOTAL_MISMATCH":
        return "TOTAL_MISMATCH: subtotal, tax or total misread" if misread else "TOTAL_MISMATCH: other"
    if code == "SUBTOTAL_MISMATCH":
        if "subtotal" in misread:
            return "SUBTOTAL_MISMATCH: subtotal misread"
        items_ok = len(gt["line_items"]) == len(pred["line_items"]) and all(item_equal(g, a) for g, a in zip(gt["line_items"], pred["line_items"]))
        return "SUBTOTAL_MISMATCH: line items missing or misread" if not items_ok else "SUBTOTAL_MISMATCH: other"
    if code == "LINE_ITEM_MISMATCH":
        return "LINE_ITEM_MISMATCH: quantity, price or amount misread"
    if code == "INVALID_DATE":
        return "INVALID_DATE: date misread" if not field_equal("invoice_date", gt["invoice_date"], pred["invoice_date"]) else "INVALID_DATE: other"
    return f"{code}: other"


def _timing(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"mean": None, "p50": None, "p95": None, "n": 0}
    arr = np.array(values)
    return {"mean": round(float(arr.mean()), 3), "p50": round(float(np.percentile(arr, 50)), 3), "p95": round(float(np.percentile(arr, 95)), 3), "n": len(values)}


def compute_metrics(records: list[dict[str, Any]], scored_codes: list[str]) -> dict[str, Any]:
    """All evaluation metrics for one run."""
    scored = set(scored_codes)
    field_hits: dict[str, list[int]] = {name: [0, 0] for name in SCALAR_FIELDS}
    group_hits: dict[str, dict[str, list[int]]] = {"file_type": defaultdict(lambda: [0, 0]), "noise": defaultdict(lambda: [0, 0])}
    group_invoices: dict[str, Counter[str]] = {"file_type": Counter(), "noise": Counter()}
    items = [0, 0, 0]  # tp, predicted, expected
    issue_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])  # tp, fp, fn per code
    review = Counter()
    methods = Counter()
    field_errors: list[dict[str, Any]] = []
    unmatched_truth = spurious = 0
    statuses = []
    doc_seconds, page_seconds = [], []
    other_issues = Counter()
    false_positives: list[dict[str, Any]] = []

    def score_issues(expected: set[tuple[str, str]], predicted: set[tuple[str, str]], context: tuple[dict, dict | None, dict] | None = None) -> None:
        for code, _ in expected & predicted:
            issue_counts[code][0] += 1
        for code, key in predicted - expected:
            issue_counts[code][1] += 1
            if context is not None:
                entry, gt, pred = context
                false_positives.append({"invoice": gt["id"] if gt else None, "file": entry["file"], "code": code, "field": key or None,
                                        "cause": fp_cause(code, key or None, gt, pred), "input": f"OCR ({entry['noise']})" if entry["noise"] else "text layer / spreadsheet"})
        for code, _ in expected - predicted:
            issue_counts[code][2] += 1

    for record in records:
        entry = record["entry"]
        document = record.get("document") or {}
        status = document.get("status") or record["upload"].get("status")
        error = document.get("error_message") or (record["upload"].get("error") or {}).get("message")
        statuses.append({"file": entry["file"], "carrier": entry["carrier"], "expected": entry["expect_status"], "actual": status,
                         "error_message": error, "seconds": round(record["seconds"], 3), "attempts": record["attempts"],
                         "pages": document.get("page_count")})
        if status == "COMPLETED":
            doc_seconds.append(record["seconds"])
            if document.get("page_count"):
                page_seconds.append(record["seconds"] / document["page_count"])
        if entry["expect_status"] != "COMPLETED":
            continue

        results = record.get("results") or {"invoices": [], "document_issues": []}
        predicted = sorted(results["invoices"], key=lambda inv: inv["segment_index"])
        matched, extra = match_invoices(entry["invoices"], predicted)
        spurious += len(extra)
        doc_expected = {(code, "") for code in entry["expected_document_issues"]}
        doc_predicted = issue_keys(results["document_issues"], scored)
        score_issues(doc_expected, doc_predicted)
        noise = entry["noise"] or "none (digital/spreadsheet)"
        for gt, pred in matched:
            if pred is None:
                unmatched_truth += 1
            else:
                methods[pred["extraction_method"] or "none"] += 1
            for name in SCALAR_FIELDS:
                ok = pred is not None and field_equal(name, gt[name], pred[name])
                for counter in (field_hits[name], group_hits["file_type"][entry["carrier"]], group_hits["noise"][noise]):
                    counter[0] += ok
                    counter[1] += 1
                if not ok:
                    field_errors.append({"invoice": gt["id"], "file": entry["file"], "field": name, "expected": gt[name], "actual": None if pred is None else pred[name]})
            group_invoices["file_type"][entry["carrier"]] += 1
            group_invoices["noise"][noise] += 1

            pred_items = [] if pred is None else pred["line_items"]
            remaining = list(gt["line_items"])
            for item in pred_items:
                hit = next((g for g in remaining if item_equal(g, item)), None)
                if hit is not None:
                    remaining.remove(hit)
                    items[0] += 1
            items[1] += len(pred_items)
            items[2] += len(gt["line_items"])

            expected = issue_keys(gt["expected_issues"], scored)
            score_issues(expected, issue_keys([] if pred is None else pred["issues"], scored), (entry, gt, pred) if pred is not None else None)
            if pred is not None:
                other_issues.update(i["code"] for i in pred["issues"] if i["code"] not in scored)
                planted = bool(gt["planted"])
                review["planted_flagged" if planted and pred["needs_review"] else "planted_missed" if planted else "clean_flagged" if pred["needs_review"] else "clean_passed"] += 1
        for pred in extra:
            items[1] += len(pred["line_items"])
            score_issues(set(), issue_keys(pred["issues"], scored), (entry, None, pred))

    total_hits = [sum(v[0] for v in field_hits.values()), sum(v[1] for v in field_hits.values())]
    expected_ok = [s for s in statuses if s["expected"] == "COMPLETED"]
    expected_bad = [s for s in statuses if s["expected"] != "COMPLETED"]
    all_tp, all_fp, all_fn = (sum(v[i] for v in issue_counts.values()) for i in range(3))
    return {
        "invoices_expected": sum(group_invoices["file_type"].values()),
        "invoices_not_found": unmatched_truth,
        "spurious_invoices": spurious,
        "field_accuracy": {name: _rate(*v) for name, v in field_hits.items()},
        "overall_field_accuracy": _rate(*total_hits),
        "fields_scored": total_hits[1],
        "line_items": _prf(items[0], items[1] - items[0], items[2] - items[0]),
        "accuracy_by_file_type": {k: {"field_accuracy": _rate(*v), "invoices": group_invoices["file_type"][k]} for k, v in sorted(group_hits["file_type"].items())},
        "accuracy_by_noise": {k: {"field_accuracy": _rate(*v), "invoices": group_invoices["noise"][k]} for k, v in sorted(group_hits["noise"].items())},
        "validation_issues": {"overall": _prf(all_tp, all_fp, all_fn), "by_code": {code: _prf(*issue_counts[code]) for code in scored_codes}},
        "unscored_issue_counts": dict(sorted(other_issues.items())),
        "false_positive_causes": dict(Counter(fp["cause"] for fp in false_positives).most_common()),
        "false_positive_inputs": dict(Counter(fp["input"] for fp in false_positives).most_common()),
        "false_positives": false_positives,
        "needs_review": {"planted_error_invoices_flagged": _rate(review["planted_flagged"], review["planted_flagged"] + review["planted_missed"]),
                         "clean_invoices_flagged": _rate(review["clean_flagged"], review["clean_flagged"] + review["clean_passed"]), **review},
        "extraction_methods": dict(methods),
        "documents": {
            "total": len(statuses),
            "success_rate": _rate(sum(s["actual"] == "COMPLETED" for s in expected_ok), len(expected_ok)),
            "failure_rate": _rate(sum(s["actual"] in ("FAILED", "REJECTED") for s in statuses), len(statuses)),
            "bad_files_rejected_rate": _rate(sum(s["actual"] in ("FAILED", "REJECTED") and bool(s["error_message"]) for s in expected_bad), len(expected_bad)),
            "statuses": statuses,
        },
        "timing_seconds": {"per_document": _timing(doc_seconds), "per_page": _timing(page_seconds)},
        "field_errors": field_errors,
    }


# --- report ---------------------------------------------------------------------------------------


def machine_info(settings: Settings) -> dict[str, Any]:
    """Platform, CPU, RAM and Tesseract version of the machine that ran the evaluation."""
    ram = None
    if sys.platform == "win32":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            ram = round(status.ullTotalPhys / 2**30, 1)
    elif hasattr(os, "sysconf"):
        ram = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    tesseract = None
    if OcrEngine(settings.tesseract_cmd).available:
        import pytesseract

        tesseract = str(pytesseract.get_tesseract_version())
    return {"platform": platform.platform(), "processor": platform.processor() or platform.machine(), "cpu_count": os.cpu_count(),
            "ram_gb": ram, "python": platform.python_version(), "tesseract": tesseract}


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _sec(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f} s"


def summary_rows(runs: dict[str, dict[str, Any]]) -> list[tuple[str, list[str]]]:
    """Headline metrics, one value per mode."""
    def row(label: str, getter: Any) -> tuple[str, list[str]]:
        return label, [getter(run["metrics"]) for run in runs.values()]

    return [
        row("Overall field accuracy", lambda m: f"{_pct(m['overall_field_accuracy'])} ({m['fields_scored']} fields)"),
        row("Line items precision / recall / F1", lambda m: " / ".join(_pct(m["line_items"][k]) for k in ("precision", "recall", "f1"))),
        row("Validation issues precision / recall", lambda m: f"{_pct(m['validation_issues']['overall']['precision'])} / {_pct(m['validation_issues']['overall']['recall'])}"),
        row("Invoices found", lambda m: f"{m['invoices_expected'] - m['invoices_not_found']} / {m['invoices_expected']} (+{m['spurious_invoices']} spurious)"),
        row("Document success rate", lambda m: _pct(m["documents"]["success_rate"])),
        row("Document failure rate (all files)", lambda m: _pct(m["documents"]["failure_rate"])),
        row("Bad files failed with a message", lambda m: _pct(m["documents"]["bad_files_rejected_rate"])),
        row("Time per document mean / p50 / p95", lambda m: " / ".join(_sec(m["timing_seconds"]["per_document"][k]) for k in ("mean", "p50", "p95"))),
        row("Time per page mean / p50 / p95", lambda m: " / ".join(_sec(m["timing_seconds"]["per_page"][k]) for k in ("mean", "p50", "p95"))),
    ]


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(header) + " |", "|" + "---|" * len(header), *("| " + " | ".join(r) + " |" for r in rows)]


def limitations(runs: dict[str, dict[str, Any]]) -> list[str]:
    """Bullet points generated from the worst-performing categories of each run."""
    lines = []
    for mode, run in runs.items():
        m = run["metrics"]
        fields = sorted(((v, k) for k, v in m["field_accuracy"].items() if v is not None))[:3]
        types = sorted(((v["field_accuracy"], k) for k, v in m["accuracy_by_file_type"].items() if v["field_accuracy"] is not None))[:2]
        noise = sorted(((v["field_accuracy"], k) for k, v in m["accuracy_by_noise"].items() if v["field_accuracy"] is not None))[:2]
        codes = [(k, v) for k, v in m["validation_issues"]["by_code"].items() if (v["recall"] is not None and v["recall"] < 1) or (v["precision"] is not None and v["precision"] < 1)]
        lines.append(f"- **{mode}** - weakest fields: " + ", ".join(f"`{k}` {_pct(v)}" for v, k in fields) + ".")
        lines.append(f"- **{mode}** - weakest carriers: " + ", ".join(f"{k} {_pct(v)}" for v, k in types) + "; weakest noise levels: " + ", ".join(f"{k} {_pct(v)}" for v, k in noise) + ".")
        if codes:
            lines.append(f"- **{mode}** - imperfect issue detection: " + ", ".join(f"{k} (P {_pct(v['precision'])}, R {_pct(v['recall'])})" for k, v in codes)
                         + ". Missed fields surface as extra MISSING_FIELD issues; misread amounts as extra mismatch issues.")
        fps = m["false_positives"]
        if fps:
            top = ", ".join(f"{cause} ({count})" for cause, count in list(m["false_positive_causes"].items())[:3])
            ocr = sum(fp["input"].startswith("OCR") for fp in fps)
            explained = sum(not fp["cause"].endswith(": other") and fp["invoice"] is not None for fp in fps)
            lines.append(f"- **{mode}** - validation precision: {explained} of {len(fps)} unexpected issues trace to wrongly extracted or missed values (the rule was right about what was extracted). "
                         f"Main causes: {top}. {ocr} of {len(fps)} come from OCR'd inputs. The validation rules were not changed for this dataset.")
        if m["invoices_not_found"] or m["spurious_invoices"]:
            lines.append(f"- **{mode}** - segmentation: {m['invoices_not_found']} ground-truth invoice(s) had no extracted counterpart and {m['spurious_invoices']} extra invoice(s) were produced.")
        llm_share = m["extraction_methods"].get("llm", 0)
        if mode == "llm":
            text_invoices = sum(v for k, v in m["extraction_methods"].items() if k != "spreadsheet")
            lines.append(f"- **{mode}** - {llm_share} of {text_invoices} non-spreadsheet invoices kept the LLM as extraction method; the rest fell back to rules (LLM error or timeout).")
    lines += [
        "- The dataset is synthetic: three layout templates, one font family, generated noise. Real supplier invoices vary far more (logos, stamps, handwriting, skewed phone photos), so these numbers are an upper bound for real-world accuracy.",
        "- Disclosure: after the first rules-mode run on this dataset, two generic rule-extractor bugs it exposed were fixed (a following label such as 'Invoice Date:' leaking into the customer value; the supplier fallback taking the 'Bill To:' line or a table row). Both have unit tests on hand-written text. No other change was made in response to these results, so this run is not fully blind.",
        "- Issue detection is scored only for codes whose ground truth is known by construction (see the per-code table); LOW_CONFIDENCE and UNGROUNDED_VALUE are counted but not scored.",
        "- Timing is single-process on the machine listed above, including OCR and (llm mode) network latency to the Gemini API and any backoff waits after rate-limit (429) or overload (503) responses; it is not a throughput benchmark.",
    ]
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    """The human-readable report."""
    runs = report["runs"]
    modes = list(runs)
    out = ["# Evaluation report", "", "Generated by `scripts/evaluate.py` from a real pipeline run; do not edit by hand.", ""]
    info = report["machine"]
    out += ["## Run", "", f"- Timestamp (UTC): {report['timestamp']}", f"- Modes: {', '.join(modes)}",
            f"- LLM model: {report['llm_model'] or 'n/a'} (used in llm mode only)", f"- Embedding model: {report['embedding_model'] or 'n/a'} (llm mode; rules mode uses the offline hashing vectorizer)",
            f"- LLM retries: {report['llm_retry'] or 'n/a'} (exponential backoff; raised for this run when the API key is on a per-minute request quota)",
            f"- Dataset: `data/ground_truth.json` (n={report['dataset']['n']}, seed={report['dataset']['seed']}, {report['dataset']['files']} files, {report['dataset']['invoices']} ground-truth invoices)",
            f"- Machine: {info['platform']}, {info['processor']}, {info['cpu_count']} logical CPUs, {info['ram_gb']} GB RAM, Python {info['python']}, Tesseract {info['tesseract']}", ""]
    for mode in modes:
        out.append(f"- {mode} run wall time: {_sec(runs[mode]['wall_seconds'])}")
    out += ["", "## Summary", "", *_table(["Metric", *modes], [[label, *values] for label, values in summary_rows(runs)]), ""]
    out += ["## Per-field accuracy", "", "Exact match after normalisation (case, whitespace, punctuation); amounts within 0.01; a field the document does not print must be null.", ""]
    out += _table(["Field", *modes], [[f, *(_pct(runs[m]["metrics"]["field_accuracy"][f]) for m in modes)] for f in SCALAR_FIELDS]) + [""]
    for title, key in (("Accuracy by file type", "accuracy_by_file_type"), ("Accuracy by noise level", "accuracy_by_noise")):
        groups = sorted({g for m in modes for g in runs[m]["metrics"][key]})
        rows = [[g, str(runs[modes[0]]["metrics"][key].get(g, {}).get("invoices", 0)), *(_pct(runs[m]["metrics"][key].get(g, {}).get("field_accuracy")) for m in modes)] for g in groups]
        out += [f"## {title}", "", "Field accuracy over all scalar fields of the invoices in each group.", "", *_table(["Group", "Invoices", *modes], rows), ""]
    out += ["## Validation issue detection", "", "Planted errors with known expected issues. MISSING_FIELD is compared by (code, field), the other codes by code per invoice.", ""]
    codes = list(runs[modes[0]]["metrics"]["validation_issues"]["by_code"])
    rows = []
    for code in [*codes, "overall"]:
        cells = []
        for m in modes:
            v = runs[m]["metrics"]["validation_issues"]["overall" if code == "overall" else "by_code"]
            v = v if code == "overall" else v[code]
            cells.append(f"P {_pct(v['precision'])} / R {_pct(v['recall'])} (tp {v['tp']}, fp {v['fp']}, fn {v['fn']})")
        rows.append([f"**{code}**" if code == "overall" else code, *cells])
    out += _table(["Code", *modes], rows) + [""]
    out += _table(["needs_review", *modes], [
        ["Invoices with a planted error flagged", *(_pct(runs[m]["metrics"]["needs_review"]["planted_error_invoices_flagged"]) for m in modes)],
        ["Clean invoices flagged (false alarms + low-confidence OCR)", *(_pct(runs[m]["metrics"]["needs_review"]["clean_invoices_flagged"]) for m in modes)],
        ["Unscored issues raised", *(", ".join(f"{k} {v}" for k, v in runs[m]["metrics"]["unscored_issue_counts"].items()) or "none" for m in modes)],
        ["Extraction methods (matched invoices)", *(", ".join(f"{k} {v}" for k, v in sorted(runs[m]["metrics"]["extraction_methods"].items())) for m in modes)],
    ]) + [""]
    causes = sorted({c for m in modes for c in runs[m]["metrics"]["false_positive_causes"]})
    inputs = sorted({c for m in modes for c in runs[m]["metrics"]["false_positive_inputs"]})
    out += ["### Why issues were raised that the ground truth does not expect", "",
            "Each false-positive issue classified by comparing the extracted values with the ground truth, and by the kind of input.", "",
            *_table(["Cause", *modes], [[c, *(str(runs[m]["metrics"]["false_positive_causes"].get(c, 0)) for m in modes)] for c in causes]), "",
            *_table(["Input", *modes], [[c, *(str(runs[m]["metrics"]["false_positive_inputs"].get(c, 0)) for m in modes)] for c in inputs]), ""]
    out += ["## Documents", "", f"Statuses and errors from the last mode ({modes[-1]}); expected FAILED/REJECTED files are the deliberately broken ones.", ""]
    statuses = runs[modes[-1]]["metrics"]["documents"]["statuses"]
    out += _table(["File", "Carrier", "Expected", "Actual", "Pages", "Seconds", "Error message"],
                  [[s["file"].split("/")[-1], s["carrier"], s["expected"], s["actual"] or "", str(s["pages"] or ""), f"{s['seconds']:.2f}", (s["error_message"] or "").replace("|", "/")] for s in statuses]) + [""]
    for m in modes:
        errors = runs[m]["metrics"]["field_errors"]
        out += [f"<details><summary>Field errors in {m} mode ({len(errors)})</summary>", "",
                *_table(["Invoice", "File", "Field", "Expected", "Extracted"], [[e["invoice"], e["file"].split("/")[-1], e["field"], str(e["expected"]), str(e["actual"])] for e in errors]), "", "</details>", ""]
    out += ["## Limitations", "", "Generated from the weakest categories above.", "", *limitations(runs), ""]
    return "\n".join(out)


def update_readme(report: dict[str, Any]) -> bool:
    """Replace the README block between the EVALUATION markers with the summary table."""
    readme = REPO_ROOT / "README.md"
    text = readme.read_text(encoding="utf-8")
    if README_START not in text or README_END not in text:
        return False
    runs = report["runs"]
    block = [README_START, f"_Copied by `scripts/evaluate.py` on {report['timestamp']} (UTC); full report: [reports/evaluation.md](reports/evaluation.md)._", "",
             *_table(["Metric", *runs], [[label, *values] for label, values in summary_rows(runs)]), README_END]
    head, rest = text.split(README_START, 1)
    readme.write_text(head + "\n".join(block) + rest.split(README_END, 1)[1], encoding="utf-8")
    return True


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description="Evaluate the pipeline against data/ground_truth.json")
    parser.add_argument("--mode", choices=("rules", "llm", "both"), default="rules")
    parser.add_argument("--data", type=Path, default=REPO_ROOT / "data")
    parser.add_argument("--reports", type=Path, default=REPO_ROOT / "reports")
    args = parser.parse_args()
    truth = json.loads((args.data / "ground_truth.json").read_text(encoding="utf-8"))
    modes = ["rules", "llm"] if args.mode == "both" else [args.mode]
    settings = Settings()
    runs = {}
    for mode in modes:
        print(f"Running {mode} mode ...", flush=True)
        started = time.perf_counter()
        records = run_pipeline(mode, truth, args.data)
        runs[mode] = {"wall_seconds": round(time.perf_counter() - started, 2), "metrics": compute_metrics(records, truth["issue_codes_scored"])}
    report = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "mode": args.mode,
        "llm_model": settings.llm_model if "llm" in modes else None,
        "embedding_model": settings.embedding_model if "llm" in modes else None,
        "llm_retry": {"max_retries": settings.llm_max_retries, "base_seconds": settings.llm_retry_base_seconds} if "llm" in modes else None,
        "dataset": {"n": truth["generator"]["n"], "seed": truth["generator"]["seed"], "files": len(truth["files"]), "invoices": sum(len(f["invoices"]) for f in truth["files"])},
        "machine": machine_info(settings),
        "runs": runs,
    }
    args.reports.mkdir(parents=True, exist_ok=True)
    (args.reports / "evaluation.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    (args.reports / "evaluation.md").write_text(render_markdown(report), encoding="utf-8")
    copied = update_readme(report)
    for label, values in summary_rows(runs):
        print(f"{label}: " + " | ".join(f"{m}={v}" for m, v in zip(runs, values)))
    print(f"Wrote {args.reports / 'evaluation.md'} and evaluation.json" + ("; README table updated" if copied else ""))


if __name__ == "__main__":
    main()
