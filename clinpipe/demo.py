"""Demo: break the pipeline on purpose and show what happens.

1. Take a sample of the real data folder (first N patients, every row of theirs).
2. Append 14 deliberately bad records (clinpipe.synth.inject_bad_inputs).
3. Run the normal pipeline and look each bad record up in the reject ledger.
4. Throw attack queries at the API: identifier lookup, tiny cohort, wrong unit,
   differencing (two harmless-looking counts that together expose a few people).
"""
import json
import shutil
from pathlib import Path

import duckdb

from .pipeline import run_pipeline
from .attacks import attack_suite
from .query_api import QueryService
from .synth import inject_bad_inputs


def make_sample(data_dir, dest, n_patients):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    rd = lambda t: f"read_csv('{Path(data_dir) / (t + '.csv')}', all_varchar=true, header=true)"
    con.execute(f"CREATE TABLE ids AS SELECT Id FROM {rd('patients')} LIMIT {int(n_patients)}")
    con.execute(f"COPY (SELECT * FROM {rd('patients')} WHERE Id IN (SELECT Id FROM ids)) TO '{dest / 'patients.csv'}' (HEADER)")
    for t in ("conditions", "medications", "observations"):
        con.execute(f"COPY (SELECT * FROM {rd(t)} WHERE PATIENT IN (SELECT Id FROM ids)) TO '{dest / (t + '.csv')}' (HEADER)")
    con.close()


def _hr(title):
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def run_demo(data_dir, work_dir, n_patients=1200):
    work = Path(work_dir)
    if work.exists():
        shutil.rmtree(work)
    sample = work / "sample"
    make_sample(data_dir, sample, n_patients)
    plan = inject_bad_inputs(sample)
    out = work / "out"
    s = run_pipeline(sample, out, key_file=work / "demo.key", verbose=False)

    _hr(f"PART 1 - {len(plan)} bad records injected into a sample of {n_patients} real (synthetic) patients")
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    ledger = {(f, n): r for f, n, r in con.execute("SELECT source_file, record_no, rule_id FROM rejects").fetchall()}
    for i, item in enumerate(plan, 1):
        key = (item["table"] + ".csv", item["record_no"])
        if key in ledger:
            outcome = f"REJECTED  {ledger[key]}"
        else:
            outcome = f"KEPT      {item['note']}"
        print(f"{i:2}. [{item['table']:<12}] {item['label']}\n      -> {outcome}")
    print("\nReject ledger totals by rule (injected + any naturally occurring):")
    for rule, n in con.execute("SELECT rule_id, count(*) FROM rejects GROUP BY 1 ORDER BY 2 DESC").fetchall():
        print(f"   {n:5}  {rule}")
    print("\nPrivacy audit on the output:", "PASSED" if s["privacy_audit"]["passed"] else "FAILED",
          f"({s['privacy_audit']['text_columns_scanned']} text columns scanned for real identifiers, SSN and UUID patterns)")
    print("Research question on this sample:", s["research_question"]["answer_via_api"],
          "| independent un-shifted check:", s["research_question"]["answer_unshifted_selfcheck"])
    con.close()

    _hr("PART 2 - attack queries against the API")
    svc = QueryService(out)
    for item in attack_suite(svc):
        print(f"\n{item['label']}:")
        for spec, res in zip(item["specs"], item["results"]):
            print(f"   {json.dumps(spec)}\n   -> {json.dumps(res)}")
        print(f"   Why: {item['why']}")
    svc.close()
