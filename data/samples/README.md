# Sample files

A few small files from `scripts/generate_dataset.py --n 60 --seed 42`, committed so the system can be
tried without generating the dataset. Their ground truth is in `../ground_truth.json` (same file names
under `files/`). Run the generator to get the full dataset (scanned PDFs, JPG/PNG/TIFF at four noise
levels, XLS, duplicates and corrupted files).

| File | Contents |
|---|---|
| `g047_digital.pdf` | one digital invoice (text layer) |
| `multi_invoice.pdf` | six invoices in one 6-page PDF |
| `invoices_register.xlsx` | several sheets, one-row-per-invoice and one-row-per-line-item layouts; one planted line-item error |
| `invoices_eu.csv` | semicolon-separated, European number format; one planted total error |
| `bad_truncated.pdf` | deliberately corrupted (cut-off) PDF: must end as FAILED with a readable error |

`docs/walkthrough_script.md` uses these files for the demo recording.
