"""'Break your own pipeline': every injected bad input has a defined, logged outcome."""
from collections import Counter

import duckdb
import pytest

from clinpipe.pipeline import run_pipeline
from clinpipe.synth import inject_bad_inputs, make_dataset


@pytest.fixture(scope="module")
def tainted(tmp_path_factory, key_file):
    d = tmp_path_factory.mktemp("tainted")
    info = make_dataset(d, n=400, seed=7)
    plan = inject_bad_inputs(d)
    out = tmp_path_factory.mktemp("tainted_out")
    summary = run_pipeline(d, out, key_file=key_file, date_shift=False, verbose=False, as_of="2026-01-01")
    return out, summary, info, plan


def test_each_injected_row_is_rejected_for_the_expected_reason(tainted):
    out, _, _, plan = tainted
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    ledger = {(f, n): r for f, n, r in con.execute(
        "SELECT source_file, record_no, rule_id FROM rejects").fetchall()}
    for item in plan:
        key = (item["table"] + ".csv", item["record_no"])
        if item["rule"] is None:
            assert key not in ledger, item["label"]
        else:
            assert ledger.get(key) == item["rule"], item["label"]


def test_nothing_is_dropped_silently(tainted):
    out, summary, _, plan = tainted
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    ledger = Counter(r for (r,) in con.execute("SELECT rule_id FROM rejects").fetchall())
    expected = Counter(i["rule"] for i in plan if i["rule"])
    assert ledger == expected
    for table, n_in in summary["input_rows"].items():
        removed = summary["rejected_or_deduplicated_rows"].get(table + ".csv", 0)
        malformed = sum(1 for i in plan if i["table"] == table and i["rule"] == "X0_csv_malformed")
        assert n_in - (removed - malformed) == summary["clean_rows"][table]


def test_wrong_unit_hba1c_is_converted_not_dropped(tainted):
    out, _, _, _ = tainted
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    v = con.execute("""SELECT value_num FROM observations WHERE code='4548-4'
                       AND obs_date = DATE '2015-03-01'""").fetchall()
    assert [round(x[0], 3) for x in v] == [6.543]


def test_bad_inputs_do_not_change_the_research_answer_unexpectedly(tainted):
    _, summary, info, _ = tainted
    # the injected rows are all rejected (or a converted 6.5% on a 2015 date); the answer is
    # allowed to differ only through that single converted value, never by more than one patient
    assert abs(summary["research_question"]["answer_via_api"]["count"] - info["expected"]) <= 1


def test_ledger_contains_no_raw_patient_ids(tainted):
    out, _, info, _ = tainted
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    refs = [r[0] for r in con.execute("SELECT patient_ref FROM rejects WHERE patient_ref IS NOT NULL").fetchall()]
    assert refs and all(r.startswith("R-") for r in refs)
