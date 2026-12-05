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
| `g015_jpg_clean.jpg` | clean scanned invoice (image, OCR path); 162 KB |
| `g021_png_medium.png` | medium-noise scan (blur, noise, low contrast); OCR misreads two amounts, caught by validation; 3.2 MB because noise does not compress |
| `bad_truncated.pdf` | deliberately corrupted (cut-off) PDF: must end as FAILED with a readable error |

Ground truth for every file here is the entry with the same name in `../ground_truth.json`
(invoice ids G047, G001–G006, G033–G040, G041–G044, G015, G021). The files are copied unchanged from
the generator output, so they are byte-identical to what `scripts/evaluate.py` measured.

`docs/walkthrough_script.md` uses these files for the demo recording.
