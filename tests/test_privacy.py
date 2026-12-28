"""Privacy: pseudonyms, date shifting, no identifier in any output."""
import duckdb

from clinpipe.pipeline import run_pipeline
from clinpipe.privacy import pseudonym, shift_days


def _all_text(out):
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    chunks = []
    for (t,) in con.execute("SELECT table_name FROM information_schema.tables").fetchall():
        for row in con.execute(f"SELECT * FROM {t}").fetchall():
            chunks.append(" ".join("" if v is None else str(v) for v in row))
    for f in (out / "reports").iterdir():
        chunks.append(f.read_text())
    return "\n".join(chunks)


def test_no_real_identifier_anywhere_in_output(run_shifted):
    out, summary, info = run_shifted
    text = _all_text(out)
    leaked = [s for s in info["sensitive"] if s in text]
    assert leaked == []
    assert summary["privacy_audit"]["passed"]


def test_identifying_columns_are_not_in_the_store(run_shifted):
    out, _, _ = run_shifted
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    cols = {c.lower() for (c,) in con.execute("SELECT column_name FROM information_schema.columns").fetchall()}
    for banned in ("ssn", "drivers", "passport", "first", "last", "maiden", "address", "zip", "lat", "lon", "city"):
        assert banned not in cols


def test_key_never_written_to_output(run_shifted, key_file):
    out, _, _ = run_shifted
    key_hex = key_file.read_text().strip()
    for f in out.rglob("*"):
        if f.is_file():
            assert key_hex.encode() not in f.read_bytes()


def test_pseudonyms_are_stable_across_runs_and_files(run_shifted, run_plain):
    a = duckdb.connect(str(run_shifted[0] / "clinical.duckdb"), read_only=True)
    b = duckdb.connect(str(run_plain[0] / "clinical.duckdb"), read_only=True)
    pa = {r[0] for r in a.execute("SELECT pid FROM patients").fetchall()}
    pb = {r[0] for r in b.execute("SELECT pid FROM patients").fetchall()}
    assert pa == pb                                   # same key -> same made-up IDs
    for t in ("conditions", "medications", "observations"):
        assert {r[0] for r in a.execute(f"SELECT DISTINCT pid FROM {t}").fetchall()} <= pa


def test_different_key_gives_different_pseudonyms():
    assert pseudonym(b"k1" * 16, "patient", "abc") != pseudonym(b"k2" * 16, "patient", "abc")
    assert pseudonym(b"k1" * 16, "patient", "abc") == pseudonym(b"k1" * 16, "patient", "abc")


def test_shift_is_nonzero_bounded_and_per_patient():
    key = b"x" * 32
    shifts = {shift_days(key, f"p{i}") for i in range(500)}
    assert 0 not in shifts and all(30 <= abs(s) <= 730 for s in shifts) and len(shifts) > 100


def test_every_date_of_a_patient_moves_by_the_same_amount_in_all_four_files(run_shifted, run_plain):
    s = duckdb.connect(str(run_shifted[0] / "clinical.duckdb"), read_only=True)
    p = duckdb.connect(str(run_plain[0] / "clinical.duckdb"), read_only=True)
    q = {
        "patients": "SELECT pid, birth_date AS d FROM patients",
        "conditions": "SELECT pid, start_date AS d FROM conditions",
        "medications": "SELECT pid, start_date AS d FROM medications",
        "observations": "SELECT pid, obs_date AS d FROM observations",
    }
    per_patient = {}
    for t, sql in q.items():
        # Compare the multiset of dates per patient: shifted = plain + one constant
        plain = {}
        for pid, d in p.execute(sql).fetchall():
            plain.setdefault(pid, []).append(d)
        shifted = {}
        for pid, d in s.execute(sql).fetchall():
            shifted.setdefault(pid, []).append(d)
        for pid in plain:
            a, b = sorted(plain[pid]), sorted(shifted[pid])
            deltas = {(y - x).days for x, y in zip(a, b)}
            assert len(deltas) == 1, (t, pid)
            per_patient.setdefault(pid, set()).update(deltas)
    assert all(len(v) == 1 and 0 not in v for v in per_patient.values())


def test_date_shifting_does_not_change_the_research_answer(run_shifted, run_plain):
    assert (run_shifted[1]["research_question"]["answer_via_api"]["count"]
            == run_plain[1]["research_question"]["answer_via_api"]["count"]
            == run_shifted[2]["expected"])
