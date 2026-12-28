"""Query API: suppression, refusal of individual-level queries, differencing guard."""
import shutil

import pytest

from clinpipe.query_api import QueryService, validate_spec
from clinpipe.errors import QueryError


@pytest.fixture()
def svc(run_shifted, tmp_path):
    out, _, info = run_shifted
    work = tmp_path / "store"
    work.mkdir()
    shutil.copy(out / "clinical.duckdb", work / "clinical.duckdb")   # fresh, empty audit log
    s = QueryService(work)
    yield s, info
    s.close()


def test_small_counts_are_refused(svc):
    s, info = svc
    r = s.count({"diagnosis": [info["rare_code"]]})                  # 4 patients
    assert r["status"] == "refused" and "small cell" in r["reason"]


def test_k_cannot_be_lowered_below_ten(run_shifted, tmp_path):
    out, _, _ = run_shifted
    work = tmp_path / "s"
    work.mkdir()
    shutil.copy(out / "clinical.duckdb", work / "clinical.duckdb")
    s = QueryService(work, k=3)
    assert s.k == 10
    s.close()


def test_query_built_to_single_out_one_patient_is_refused(svc):
    s, _ = svc
    narrow = {"diagnosis": ["44054006"], "drug": "metformin", "min_age_at_first_drug": 60,
              "max_age_at_first_drug": 60, "gender": "f", "race": "asian",
              "lab": {"code": "4548-4", "op": ">", "value": 9.5, "unit": "%"}}
    assert s.count(narrow)["status"] == "refused"


@pytest.mark.parametrize("bad", [
    {"patient_id": "P-123"}, {"pid": "x"}, {"ssn": "1"}, {"sql": "SELECT * FROM patients"},
    {}, {"diagnosis": ["44054006; DROP TABLE patients"]}, {"lab": {"code": "4548-4", "op": "LIKE", "value": 1}},
    {"min_age_at_first_drug": 18},                                   # age needs a drug
])
def test_individual_level_or_malformed_queries_are_rejected(svc, bad):
    s, _ = svc
    assert s.count(bad)["status"] == "error"


def test_wrong_unit_in_query_is_refused_not_guessed(svc):
    s, _ = svc
    r = s.count({"lab": {"code": "4548-4", "op": ">", "value": 48, "unit": "mmol/mol"}})
    assert r["status"] == "error" and "never guessed" in r["message"]


def test_differencing_attack_is_blocked(svc):
    s, info = svc
    first = s.count({"diagnosis": [info["diff_code"]]})              # 30 patients: allowed
    assert first == {"status": "ok", "count": 30}
    second = s.count({"diagnosis": [info["diff_code"]], "gender": "f"})   # 26: differs by 4 people
    assert second["status"] == "refused" and "differencing" in second["reason"]


def test_differencing_memory_survives_a_new_session(run_shifted, tmp_path):
    out, _, info = run_shifted
    work = tmp_path / "s2"
    work.mkdir()
    shutil.copy(out / "clinical.duckdb", work / "clinical.duckdb")
    s1 = QueryService(work)
    assert s1.count({"diagnosis": [info["diff_code"]]})["status"] == "ok"
    s1.close()
    s2 = QueryService(work)                                          # attacker reconnects
    assert s2.count({"diagnosis": [info["diff_code"]], "gender": "f"})["status"] == "refused"
    s2.close()


def test_complement_of_a_small_group_is_refused(svc):
    s, info = svc
    r = s.count({"diagnosis": [info["common_code"]]})                # all but 4 patients
    assert r["status"] == "refused" and "complement" in r["reason"]


def test_repeating_the_same_query_is_allowed(svc):
    s, info = svc
    spec = {"diagnosis": ["44054006"]}
    assert s.count(spec)["status"] == "ok" and s.count(spec)["status"] == "ok"


def test_budget_is_enforced(run_shifted, tmp_path):
    out, _, _ = run_shifted
    work = tmp_path / "s3"
    work.mkdir()
    shutil.copy(out / "clinical.duckdb", work / "clinical.duckdb")
    s = QueryService(work, max_answered=1)
    assert s.count({"diagnosis": ["44054006"]})["status"] == "ok"
    assert "budget" in s.count({"gender": "m"})["reason"]
    s.close()


def test_results_never_contain_records(svc):
    s, _ = svc
    r = s.count({"diagnosis": ["44054006"]})
    assert set(r) == {"status", "count"} and isinstance(r["count"], int)
