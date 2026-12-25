# Walkthrough script (about 7 minutes)

**Before recording:** run `./scripts/dev.sh` and the frontend. Create the sample files with
`.venv/bin/python -m eval.generate` and `.venv/bin/python -m eval.generate --large`. They are in `eval/data`.
Log out, so that the recording starts at the login page. Start with an empty list: files that were uploaded before are refused as duplicates, so delete them in the app first.

| Time | Show | Say |
|---|---|---|
| 0:00 | Architecture diagram | The problem, and the main idea: rules first, AI only for what is unclear |
| 0:35 | Sign up with a new account | Every user sees only their own documents |
| 0:45 | Documents page: drop in `digital-classic-00.pdf`, a `scan-poor-…jpg`, `register-two-sheets.xlsx`, `corrupt.pdf` | Many formats at once, live progress, a clear reason for the broken file |
| 1:45 | Upload `digital-1000-pages.pdf` | 1,000 pages in parallel batches; other files are not held up |
| 2:30 | Open `wrong-total-0.pdf`, click the message | The value is marked on the page. Correct it, save, status turns valid, see the history |
| 3:30 | Open `no-number-0.pdf` | A missing value stays empty and is flagged. Nothing is invented |
| 4:00 | Upload `original-0.pdf` and `resent-0.pdf` | Duplicate found although the layout is different |
| 4:30 | Search "hand protection", then an invoice number, then filters | Meaning, exact words, filters |
| 5:00 | Cross-check `original-0.pdf` with `resent-0.pdf` | PDF against PDF: same invoice, different layout, everything matches |
| 5:20 | Cross-check `digital-1000-pages.pdf` with `register-1000-rows.xlsx` | PDF against Excel: ten planted differences and five missing rows |
| 6:00 | Terminal: `pytest -n 4`, then `docs/evaluation.md` | What was measured, on which data, and where it is weak |
| 6:45 | README, "Known limits" and "Next steps" | Clear invoices are read almost perfectly, doubtful ones go to a person. Next: tune on the company's own documents, compare two AI models, match a supplier list, ask for a better photo |
