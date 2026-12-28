"""Correctness: the research answer, ages, normalization, reusability."""
import duckdb
import pytest

from clinpipe.drugs import generic_name
from clinpipe.errors import PipelineInputError
from clinpipe.pipeline import run_pipeline
from clinpipe.synth import age_at, make_dataset


def test_research_answer_matches_independent_bruteforce(run_plain):
    _, summary, info = run_plain
    assert info["expected"] >= 20, "test data must exercise the question"
    assert summary["research_question"]["answer_via_api"]["count"] == info["expected"]
    assert summary["research_question"]["answer_unshifted_selfcheck"] == info["expected"]


def test_clean_synthetic_data_has_no_rejections(run_plain):
    _, summary, _ = run_plain
    assert summary["rejected_or_deduplicated_rows"] == {}


def test_ages_match_python_definition(run_plain, clean_data):
    out, _, info = run_plain
    birth = {p["id"]: p["birth"] for p in info["patients"]}
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    # no date shift in this run and pseudonyms differ, so compare via patients table
    rows = con.execute("""SELECT p.birth_date, m.start_date, m.age_at_start
                          FROM medications m JOIN patients p USING (pid)""").fetchall()
    assert rows
    for b, d, a in rows:
        assert a == age_at(b, d)


def test_output_has_one_date_format_and_generic_names(run_plain):
    out, _, _ = run_plain
    con = duckdb.connect(str(out / "clinical.duckdb"), read_only=True)
    types = dict(con.execute("""SELECT column_name, data_type FROM information_schema.columns
                                WHERE table_name = 'medications'""").fetchall())
    assert types["start_date"] == "DATE" and types["stop_date"] == "DATE"
    names = {r[0] for r in con.execute("SELECT DISTINCT drug_generic FROM medications").fetchall()}
    assert "metformin" in names and "metformin / glipizide" in names
    assert not any("MG" in n or "[" in n for n in names)


@pytest.mark.parametrize("desc,expected", [
    ("24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet", "metformin"),
    ("Amoxicillin 250 MG / Clavulanate 125 MG Oral Tablet", "amoxicillin / clavulanate"),
    ("Insulin Lispro 100 UNT/ML Injectable Solution [Humalog]", "insulin lispro"),
    ("Vitamin B 12 5 MG/ML Injectable Solution", "vitamin b 12"),
    ("Seasonique 91 Day Pack", "seasonique"),
    ("Sodium Chloride 9 MG/ML Injectable Solution", "sodium chloride"),
    ("NDA020800 0.3 ML Epinephrine 1 MG/ML Auto-Injector", "epinephrine"),
    ("Warfarin Sodium 5 MG Oral Tablet", "warfarin"),
])
def test_generic_names(desc, expected):
    assert generic_name(desc) == expected


def test_runs_on_a_second_folder_with_no_code_change(tmp_path, key_file):
    info = make_dataset(tmp_path / "other", n=300, seed=99)       # different patients
    s = run_pipeline(tmp_path / "other", tmp_path / "out", key_file=key_file, verbose=False)
    assert s["research_question"]["answer_via_api"]["count"] == info["expected"]


def test_missing_file_and_missing_column_give_clear_errors(tmp_path, key_file):
    info = make_dataset(tmp_path / "d", n=50, seed=1)
    (tmp_path / "d" / "conditions.csv").unlink()
    with pytest.raises(PipelineInputError, match="conditions.csv"):
        run_pipeline(tmp_path / "d", tmp_path / "o", key_file=key_file, verbose=False)
    make_dataset(tmp_path / "e", n=50, seed=1)
    p = tmp_path / "e" / "observations.csv"
    p.write_text(p.read_text().replace("VALUE", "VAL", 1))
    with pytest.raises(PipelineInputError, match="VALUE"):
        run_pipeline(tmp_path / "e", tmp_path / "o2", key_file=key_file, verbose=False)


# ---- drug names: real descriptions that were wrong in the first version ----------------
@pytest.mark.parametrize("desc,expected", [
    ("120 ACTUAT Fluticasone propionate 0.044 MG/ACTUAT Metered Dose Inhaler", "fluticasone"),
    ("NDA020503 200 ACTUAT Albuterol 0.09 MG/ACTUAT Metered Dose Inhaler", "albuterol"),
    ("Abuse-Deterrent 12 HR Oxycodone Hydrochloride 15 MG Extended Release Oral Tablet", "oxycodone"),
    ("Acetaminophen/Hydrocodone", "acetaminophen / hydrocodone"),
    ("1 ML heparin sodium  porcine 5000 UNT/ML Injection", "heparin"),
    ("ferrous sulfate 325 MG Oral Tablet", "ferrous sulfate"),
    ("24hr nicotine transdermal patch", "nicotine"),
    ("Pulmozyme (Dornase Alfa)", "dornase alfa"),
    ("cycloSPORINE  modified 100 MG Oral Capsule", "cyclosporine"),
    ("Penicillin G 375 MG/ML Injectable Solution", "penicillin g"),
])
def test_generic_names_regressions(desc, expected):
    assert generic_name(desc) == expected


def test_brand_and_pack_names_are_flagged_not_passed_off_as_generic():
    from clinpipe.drugs import drug_name_type
    assert drug_name_type("Yaz 28 Day Pack") == "brand_or_pack"
    assert drug_name_type("Mirena 52 MG Intrauterine System") == "brand_or_pack"
    assert drug_name_type("Insulin Lispro 100 UNT/ML Injectable Solution [Humalog]") == "ingredient"
    assert drug_name_type("Warfarin Sodium 5 MG Oral Tablet") == "ingredient"


# ---- ingestion -------------------------------------------------------------------------
def _data_lines(path):
    with open(path, encoding="utf-8") as f:
        return sum(1 for _ in f) - 1


def test_every_file_row_is_loaded_or_ledgered(run_plain, clean_data):
    _, summary, _ = run_plain
    d, _ = clean_data
    for t, n in summary["input_rows"].items():
        assert n == _data_lines(d / f"{t}.csv")


def test_ledger_line_numbers_stay_correct_after_a_malformed_line_in_the_middle(tmp_path, key_file):
    import csv
    make_dataset(tmp_path / "d", n=60, seed=3)
    p = tmp_path / "d" / "observations.csv"
    lines = p.read_text().splitlines()
    pid = lines[1].split(",")[1]
    bad_blank = f"2015-01-01T00:00:00Z,{pid},e,4548-4,HbA1c,,%,numeric"
    lines.insert(5, "garbage-line-with-one-field")          # malformed, early in the file
    lines.insert(9, bad_blank)                                # a normal bad row AFTER it
    p.write_text("\n".join(lines) + "\n")
    run_pipeline(tmp_path / "d", tmp_path / "o", key_file=key_file, verbose=False)
    con = duckdb.connect(str(tmp_path / "o" / "clinical.duckdb"), read_only=True)
    ledger = dict(((f, n), r) for f, n, r in con.execute("SELECT source_file, record_no, rule_id FROM rejects").fetchall())
    assert ledger[("observations.csv", 6)] == "X0_csv_malformed"           # physical line 6
    assert ledger[("observations.csv", 10)] == "E8_blank_value"            # physical line 10, not 9
    assert len(ledger) == 2


def test_quoted_commas_and_quotes_survive_ingestion(tmp_path, key_file):
    make_dataset(tmp_path / "d", n=60, seed=4)
    p = tmp_path / "d" / "conditions.csv"
    first = p.read_text().splitlines()[1].split(",")
    row = f'2001-01-01,,{first[2]},{first[3]},123456,"Chronic, ""complex"" condition"'
    p.write_text(p.read_text() + row + "\n")
    run_pipeline(tmp_path / "d", tmp_path / "o", key_file=key_file, verbose=False)
    con = duckdb.connect(str(tmp_path / "o" / "clinical.duckdb"), read_only=True)
    assert con.execute("SELECT description FROM conditions WHERE code = '123456'").fetchone()[0] == 'Chronic, "complex" condition'


def test_non_utf8_and_duplicate_header_give_clear_errors(tmp_path, key_file):
    make_dataset(tmp_path / "a", n=20, seed=5)
    p = tmp_path / "a" / "patients.csv"
    p.write_bytes(p.read_bytes().replace(b"Fn1x", b"Fn\xe91x", 1))
    with pytest.raises(PipelineInputError, match="UTF-8|could not be read"):
        run_pipeline(tmp_path / "a", tmp_path / "oa", key_file=key_file, verbose=False)
    make_dataset(tmp_path / "b", n=20, seed=5)
    p = tmp_path / "b" / "conditions.csv"
    p.write_text(p.read_text().replace("START,STOP", "START,START", 1))
    with pytest.raises(PipelineInputError, match="duplicate column"):
        run_pipeline(tmp_path / "b", tmp_path / "ob", key_file=key_file, verbose=False)


def test_ledger_lines_are_right_even_with_mixed_line_endings(tmp_path, key_file):
    make_dataset(tmp_path / "d", n=60, seed=6)                  # written with \r\n
    p = tmp_path / "d" / "observations.csv"
    raw = p.read_bytes().split(b"\r\n")
    raw.insert(4, b"bad-line")                                    # then mix in plain \n endings
    p.write_bytes(b"\r\n".join(raw[:6]) + b"\n" + b"\n".join(raw[6:]))
    expected_line = 5                                             # 4 lines before it + header... line 5
    run_pipeline(tmp_path / "d", tmp_path / "o", key_file=key_file, verbose=False)
    con = duckdb.connect(str(tmp_path / "o" / "clinical.duckdb"), read_only=True)
    assert con.execute("SELECT record_no FROM rejects WHERE rule_id = 'X0_csv_malformed'").fetchall() == [(expected_line,)]
