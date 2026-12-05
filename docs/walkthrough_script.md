# Walkthrough script (about 6 minutes)

A screen-recording plan: what to prepare, what to click, and what to say. The spoken lines are
suggestions in plain English; say them in your own words.

All files come from `data/samples/` (committed to the repository):

| File | What it shows |
|---|---|
| `g047_digital.pdf` | a normal digital PDF invoice (text layer) |
| `multi_invoice.pdf` | one 6-page PDF that contains 6 different invoices (segmentation) |
| `invoices_register.xlsx` | a workbook with several sheets and both layouts; one invoice has a planted line-item error |
| `invoices_eu.csv` | semicolon CSV with European number format (`1.234,56`); one invoice has a planted total error |
| `g015_jpg_clean.jpg` | a clean scanned invoice photo/scan (no text layer, OCR) |
| `g021_png_medium.png` | a medium-noise scan (blur, noise, low contrast) where OCR misreads two amounts |
| `bad_truncated.pdf` | a corrupted (cut-off) PDF |

The outcomes below were checked by uploading exactly these seven files (and `g047_digital.pdf` a
second time) to a fresh database, once offline (rules) and once with Gemini, on 2026-12-05. With
Gemini the digital PDFs and the clean JPG have no warnings; offline, the rule extractor marks some
supplier names as low confidence, so those invoices also show "needs review". Both are fine for the
demo. The two images take longest because of OCR (in the evaluation run, about 7 s for the JPG and
15 s for the PNG with Gemini); everything else finishes in a few seconds.

## Before recording (not filmed)

1. Stop the API and the worker if they are running (Ctrl+C in their windows).
2. Delete the old database and uploads for a clean demo, from the repository root in PowerShell:

   ```powershell
   Remove-Item backend\var\app.db* -ErrorAction SilentlyContinue
   Remove-Item backend\var\uploads -Recurse -ErrorAction SilentlyContinue
   ```

   (`app.db*` also removes the SQLite `-wal` / `-shm` files.) Both are recreated on the next start.
3. Check `.env`: `TESSERACT_CMD` set, and `GEMINI_API_KEY` set if you want to show the LLM path.
4. Start the three processes, each in its own window (see the README quick start): API, worker, `npm run dev`.
5. Open three browser tabs: <http://localhost:3000>, <http://localhost:3000/documents>,
   <http://localhost:8000/docs>. Open File Explorer at `data\samples`.
6. Make the browser zoom about 110% so text is readable in the recording. Close other notifications.

## 0:00 – 0:25 Introduction

Show: the Upload page.

Say: "Hi, I'm Minhaz. This is my document intelligence system for the Care Guide assessment. It takes
invoices as PDFs, scanned images or spreadsheets, extracts the fields with Gemini or with a rule-based
fallback, checks the numbers, and makes everything searchable. The backend is FastAPI with a separate
worker process; the frontend is Next.js."

## 0:25 – 1:05 Upload (Task 1)

Do: drag all seven files from `data\samples` onto the drop zone at once (`g047_digital.pdf`,
`multi_invoice.pdf`, `invoices_register.xlsx`, `invoices_eu.csv`, `g015_jpg_clean.jpg`,
`g021_png_medium.png`, `bad_truncated.pdf`).

Point at: each file gets its own row and upload state, then a processing progress bar.

Say: "I upload seven files at once: PDFs, scanned images, a spreadsheet, a CSV and one broken file. The API checks each file's real type from its first bytes, not
from the extension, stores it under a random ID, and records a SHA-256 hash for duplicate detection.
It answers right away with a job ID. The heavy work, OCR and the LLM calls, runs in the worker,
never in the web request."

## 1:05 – 1:35 Documents list and the corrupted file

Do: click "Documents" in the navigation. Wait until the progress bars finish (polling every 2 seconds).

Point at: six documents COMPLETED (the two images finish last), `bad_truncated.pdf` FAILED with the
message "PDF is corrupted or truncated: Unexpected EOF". `invoices_register.xlsx`, `invoices_eu.csv`
and `g021_png_medium.png` show "needs review".

Say: "The list refreshes every two seconds while something is processing. One file is broken on
purpose: it is a PDF that was cut off. It does not crash anything; it ends as FAILED with a clear
reason. Encrypted, empty or wrongly named files are handled the same way."

Optional: tick the "needs review" filter to show only documents that need a human.

## 1:35 – 2:10 Multi-invoice PDF (segmentation, extraction)

Do: open `multi_invoice.pdf`.

Point at: six invoice cards from one file, each with its page range, fields with a confidence score
and a source (`llm` or `rules`), and the line items.

Say: "This single PDF holds six different invoices. The system reads it page by page, notices where a
new invoice starts, and extracts each one separately. Every value has a confidence and a source.
After the LLM answers, a grounding check makes sure every value really appears in the page text; if
the model made something up, the value is removed and flagged. Dates become ISO dates and money is
stored as exact decimals."

Do: click the "History" tab.

Say: "History shows every processing step the worker logged, page by page."

## 2:10 – 3:10 Scanned images: OCR (Task 1) and validation catching an OCR error

Do: go back to Documents and open `g015_jpg_clean.jpg`. Click the "Extracted text" tab.

Point at: page 1 shows "OCR, confidence 95%"; then the "Extracted data" tab: invoice
`INV-2025-1015` from Bluepeak Software LLC, total 12,185.83 EUR, four line items.

Say: "This is a scanned invoice: an image with no text layer. The worker cleans the image first,
grayscale, contrast, noise removal, binarisation and rotation fix, runs Tesseract OCR on both the
original and the cleaned version, and keeps the more confident result. On this clean scan every
field and line item is correct."

Do: open `g021_png_medium.png`. Show the "Extracted text" tab briefly, then "Extracted data".

Point at: invoice `BL/26/321`: subtotal 416,612.88 and total 126,358.86, with a TOTAL_MISMATCH error
(subtotal + tax should be 425,358.85). With Gemini there is also a SUBTOTAL_MISMATCH, because only one
of the invoice's two line items was extracted.

Say: "This scan is noisy on purpose. OCR misread two amounts: the real subtotal is 116,612.88 and the
real total 125,358.85. Because the numbers no longer add up, validation catches it and flags the
invoice for a human. Not every OCR mistake breaks the arithmetic, so the evaluation report lists the
ones that slip through."

Optional (if time allows): click "Edit", set subtotal `116612.88` and total `125358.85`, "Save
correction". The TOTAL_MISMATCH disappears; the invoice stays in review because of the remaining
issue (offline: low-confidence supplier name; with Gemini: the missing line item), which is right.

## 3:10 – 4:00 Validation and manual correction (Tasks 2 and 3)

Do: go back to Documents and open `invoices_eu.csv`.

Point at: invoice `TI255294` (Copperfield Hardware Co) with a TOTAL_MISMATCH error: subtotal
9,588.68 + tax 1,917.74 should be 11,506.42, but the file says 11,501.92.

Say: "Spreadsheets skip the LLM: columns are mapped by name, for example 'Inv No' to invoice number
and 'Grand Total' to total. This CSV uses semicolons and European number format. Validation found
that subtotal plus tax does not equal the total, so the invoice needs review."

Do: click "Edit" on that invoice card, change the total to `11506.42`, click "Save correction".

Point at: the issue disappears, the document leaves review, and "Correction history" shows the old
and new value; the total's source is now `manual`.

Say: "A reviewer can fix a value here. The old and new values are saved for audit, validation runs
again, and the error is gone. If I reprocess this document later, my correction is applied again."

Optional (10 s): open `invoices_register.xlsx` and point at invoice `TI255273`, LINE_ITEM_MISMATCH on
line 1: 7 × 199.64 is 1,397.48, not 1,437.48.

## 4:00 – 4:45 Duplicates and cross-verification

Do: go to Upload and drop `g047_digital.pdf` again. Open the new document when it completes.

Point at: a document-level DUPLICATE_FILE issue and a DUPLICATE_INVOICE error on the invoice.

Say: "If the same file is uploaded twice, the hash catches it. If the same supplier and invoice
number come in again, even as a different file, that is flagged too."

Do: switch to the `/docs` tab, open `POST /api/v1/cross-verify`, "Try it out". Paste the two
`g047_digital.pdf` document IDs (copy them from the address bar of each detail page) as `document_a`
and `document_b`, click Execute.

Point at: one matched invoice, no differences, `"consistent": true`.

Say: "Cross-verification compares two documents, for example a PDF against an Excel export. It
matches invoices by invoice number and lists every field that differs. Here both copies agree."

## 4:45 – 5:30 Search (Task 4 and 5)

Do: click "Search". Type `Copperfield`, mode Keyword, search. Then type `hardware invoice in euros`,
mode Hybrid, search.

Point at: keyword finds the four Copperfield Hardware invoices from the PDF and the CSV; hybrid ranks
the Copperfield Hardware invoices first.

Say: "Keyword search uses SQLite full-text search over the invoice fields and page text. Semantic
search compares embeddings, Gemini embeddings when a key is set and an offline fallback otherwise.
Hybrid merges both rankings. Filters for supplier, date, amount and review status work in every mode."

## 5:30 – 6:00 API, tests, wrap-up

Do: scroll the `/docs` page briefly. Then show `reports/evaluation.md` (or the results table in the
README).

Say: "Every feature is a REST endpoint under /api/v1, documented here. There are over 300 automated
tests. I also generated 60 synthetic invoices with known answers, including scanned and noisy images,
and the evaluation script measures accuracy on them. The numbers in the report come only from that
script. Weak spots, like heavily noisy scans, are listed honestly under Limitations. Thank you for
watching."

## If something goes wrong while recording

- A document stays QUEUED: the worker is not running. Start `python -m app.worker`.
- Upload fails with a network error: the API is not on port 8000, or `CORS_ORIGINS` does not include
  `http://localhost:3000`.
- Gemini rate limit (429): the worker retries with backoff and falls back to the rule extractor, so the
  document still completes; it may just take longer.
