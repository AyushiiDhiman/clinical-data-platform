"""The 'bad-input lab': build a small made-up dataset, break it on purpose, run the real pipeline."""
import shutil
import tempfile
import threading
from pathlib import Path

import duckdb

from ..pipeline import run_pipeline
from ..synth import inject_bad_inputs, make_dataset

_lock = threading.Lock()
_cache = {}


def run_bad_input_lab(force=False) -> list:
    """Returns one row per injected bad record: what it was, what the pipeline should do, what it did."""
    with _lock:
        if _cache.get("rows") and not force:
            return _cache["rows"]
        tmp = Path(tempfile.mkdtemp(prefix="clinpipe_lab_"))
        try:
            make_dataset(tmp / "data", n=400, seed=7)
            plan = inject_bad_inputs(tmp / "data")
            run_pipeline(tmp / "data", tmp / "out", key_file=tmp / "lab.key", verbose=False)
            con = duckdb.connect(str(tmp / "out" / "clinical.duckdb"), read_only=True)
            ledger = {(f, n): r for f, n, r in con.execute(
                "SELECT source_file, record_no, rule_id FROM rejects").fetchall()}
            con.close()
            rows = []
            for item in plan:
                got = ledger.get((item["table"] + ".csv", item["record_no"]))
                expected = item["rule"]
                outcome = f"Rejected: {got}" if got else "Kept: " + (item["note"] or "no rule fired")
                rows.append({"file": item["table"] + ".csv", "line": item["record_no"], "label": item["label"],
                             "expected": expected or "kept and converted", "outcome": outcome,
                             "ok": (got == expected) if expected else (got is None)})
            _cache["rows"] = rows
            return rows
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
