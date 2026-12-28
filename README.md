# clinpipe - Mini Clinical Data Platform (Dumroo Hackathon, Problem 3)

Raw patient CSVs -> one clean, private DuckDB store -> a counts-only query API.

**Research question answer on the provided data: 66 patients** (checked three ways: the API on the
pseudonymised, date-shifted store; an independent query on the un-shifted data inside every run; and a
separate pandas script during development).

## Setup (Python 3.10+)

```bash
pip install -r requirements.txt
```

## One command

```bash
python -m clinpipe run --data /path/to/coherent-clinical-data-csv --out clinpipe_out
```

`--data` is any folder with `patients.csv`, `conditions.csv`, `medications.csv`, `observations.csv`.
No patient IDs or answers are in the code. About 20 s for the real data. It prints the answer and writes:

| path | what |
|---|---|
| `clinpipe_out/clinical.duckdb` | the researcher-facing store (pseudonymous, date-shifted) |
| `clinpipe_out/reports/normalization_report.md` | every rule, rows read / kept / rejected, rows affected per rule |
| `clinpipe_out/reports/run_report.json` | same, machine-readable, plus the privacy audit result |
| `clinpipe_out/query_audit.sqlite` | audit log of API queries (no patient data) |

Options: `--key-file F` (secret key, default `../clinpipe.key`, created on first use), `--k 10`
(minimum cell size, cannot go below 10), `--no-date-shift`, `--as-of YYYY-MM-DD`.

**Keep `clinpipe.key` secret and do not submit it.** It is the only way to recompute pseudonyms and
date shifts. Delete it and re-run for an unlinkable fresh release.

## Query API

```bash
python -m clinpipe answer --out clinpipe_out                       # the research question
python -m clinpipe query  --out clinpipe_out --spec '{"diagnosis":["44054006"],"drug":"metformin"}'
```

Filters (all optional, combined with AND): `diagnosis` (SNOMED codes), `drug` (generic ingredient),
`min_age_at_first_drug`, `max_age_at_first_drug`, `lab` (`code`, `op`, `value`, `unit`,
`after_first_drug`), `gender`, `race`, `ethnicity`. Returns only `{"status":"ok","count":N}`,
a refusal with a reason, or an error. The research question is `clinpipe/research_question.json`.

## Web interface (optional layer over the same API)

```bash
python -m clinpipe web --out clinpipe_out      # then open http://127.0.0.1:5000
```

Pages: dashboard (the answer and what the pipeline did), ask a question (query builder with examples),
cleaning report (every rule, rows affected, reject ledger), privacy (what is removed, store columns,
audit result), attack lab (tries to identify one person, five ways), bad-input lab (breaks the pipeline
on purpose and checks each outcome). The web layer contains no analysis logic and never shows a record.

### Deploying (Render, Railway or any host that runs a Procfile)
1. Push this folder to GitHub. `.gitignore` already excludes the data, the key and every generated store.
   **Never push the real CSVs or `clinpipe_out`.**
2. Create a web service from the repo. Build command: `pip install -r requirements.txt`.
   Start command (also in `Procfile`): `gunicorn "clinpipe.web:create_app()" --workers 1 --threads 4 --timeout 180`.
   Set the environment variable `PYTHON_VERSION=3.12.7`.
3. On start the deployed site builds its own store from an invented dataset (about 10 s), so it hosts
   no real or downloaded data. A yellow "Demo store" banner says so. To serve a different store set `CLINPIPE_STORE`.

## Break-your-own-pipeline demo

```bash
python -m clinpipe demo-bad-inputs --data /path/to/coherent-clinical-data-csv
```

Samples 1,200 patients, injects 14 bad records, runs the pipeline, shows what happened to each one,
then fires attack queries at the API. Captured output: `docs/DEMO_OUTPUT.txt`.

## Tests

```bash
python -m pytest -q        # 74 tests, ~6 s, synthetic data only
```

Covers: answer vs an independent brute-force implementation, ages, one date format, generic names (real descriptions that once failed), ingestion row counts, ledger line numbers after a malformed line and with mixed line endings, quoted commas, non-UTF-8 and duplicate headers,
no real identifier in any output, key never written, stable pseudonyms, same shift for all four files,
shift does not change the answer, every bad input, small cells, singling-out queries, differencing
attacks (also across sessions), complement suppression, query budget.

## Layout

```
clinpipe/ingest.py      step 1  load 4 CSVs -> staging (allow-listed columns, malformed lines captured)
clinpipe/normalize.py   step 2  rules with ids, reject ledger, unit conversion, drug generic names
clinpipe/privacy.py     step 3  HMAC pseudonyms, per-patient date shift, output audit
clinpipe/query_api.py   step 4  counts only, k>=10, complement + differencing guards
clinpipe/selfcheck.py           independent re-computation of the answer on un-shifted data
clinpipe/synth.py               synthetic data + bad-input injector (tests, demo, web)
clinpipe/attacks.py             fixed attack suite on the query API (demo and web)
clinpipe/web/                   Flask interface (templates + routes), thin layer over the API
DESIGN.md                       the one-pager (design, limits, left out, AI log pointer)
AI_LOG.md                       AI usage log (draft - edit it, see note inside)
```
