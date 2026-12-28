"""Synthetic test data in the same layout as the real files, plus a bad-input injector.

Everything here is invented (random names, SSNs, IDs). The generator also computes
the correct research-question answer by brute force, with plain Python loops and no
SQL, so the pipeline's answer can be checked against an independent implementation.
"""
import csv
import random
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

P_HDR = ["Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "PREFIX", "FIRST", "LAST", "SUFFIX",
         "MAIDEN", "MARITAL", "RACE", "ETHNICITY", "GENDER", "BIRTHPLACE", "ADDRESS", "CITY", "STATE",
         "COUNTY", "ZIP", "LAT", "LON", "HEALTHCARE_EXPENSES", "HEALTHCARE_COVERAGE"]
C_HDR = ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"]
M_HDR = ["START", "STOP", "PATIENT", "PAYER", "ENCOUNTER", "CODE", "DESCRIPTION", "BASE_COST",
         "PAYER_COVERAGE", "DISPENSES", "TOTALCOST", "REASONCODE", "REASONDESCRIPTION"]
O_HDR = ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"]

MET = ("860975", "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet")
MET_COMBO = ("861004", "Metformin hydrochloride 500 MG / Glipizide 5 MG Oral Tablet")
OTHER_MEDS = [("308136", "amLODIPine 2.5 MG Oral Tablet"), ("197361", "Lisinopril 10 MG Oral Tablet"),
              ("1000126", "Insulin Lispro 100 UNT/ML Injectable Solution [Humalog]")]


def age_at(birth: date, d: date) -> int:
    return d.year - birth.year - ((d.month, d.day) < (birth.month, birth.day))


def _rid(rng):
    return str(uuid.UUID(int=rng.getrandbits(128)))


def _ts(d: date, rng):
    return f"{d.isoformat()}T{rng.randrange(24):02d}:{rng.randrange(60):02d}:{rng.randrange(60):02d}Z"


def make_dataset(folder, n=400, seed=7) -> dict:
    rng = random.Random(seed)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    P, C, M, O = [], [], [], []
    sensitive, patients = set(), []
    for i in range(n):
        pid = _rid(rng)
        birth = date(1925, 1, 1) + timedelta(days=rng.randrange(0, 365 * 50))
        gender = rng.choice("MF")
        first, last = f"Fn{i}x{rng.randrange(999)}", f"Ln{i}y{rng.randrange(999)}"
        ssn = f"999-{rng.randrange(10,99)}-{rng.randrange(1000,9999)}"
        addr = f"{rng.randrange(1,999)} Testing Lane {i}"
        P.append([pid, birth.isoformat(), "", ssn, f"S{rng.randrange(10**8)}", f"X{rng.randrange(10**8)}X", "Mr.",
                  first, last, "", "", "M", rng.choice(["white", "asian", "black"]), "nonhispanic", gender,
                  "Somewhere", addr, "Town", "State", "County", f"0{rng.randrange(1000,9999)}", "42.1", "-71.2", "1000.0", "50.0"])
        sensitive |= {pid, ssn, first, last, addr}
        rec = {"id": pid, "birth": birth, "gender": gender, "dx": False, "met_dates": [], "a1c": [], "enc": None}
        enc = _rid(rng)
        sensitive.add(enc)
        rec["enc"] = enc
        if rng.random() < 0.55:                                    # type 2 diabetes
            rec["dx"] = True
            d = birth + timedelta(days=rng.randrange(365 * 10, 365 * 45))
            C.append([d.isoformat(), "", pid, enc, "44054006", "Diabetes"])
        if rng.random() < 0.25:                                    # decoys that must NOT count
            C.append([(birth + timedelta(days=9000)).isoformat(), "", pid, enc, "15777000", "Prediabetes"])
            C.append([(birth + timedelta(days=9100)).isoformat(), "", pid, enc, "127013003", "Diabetic renal disease (disorder)"])
        if rng.random() < 0.7:                                     # metformin; some start as minors
            age_days = rng.choice([rng.randrange(365 * 8, 365 * 18), rng.randrange(365 * 18, 365 * 44),
                                   rng.randrange(365 * 18, 365 * 44)])
            d0 = birth + timedelta(days=age_days)
            for j in range(rng.choice([1, 2, 3])):
                dd = d0 + timedelta(days=j * rng.randrange(30, 200))
                code, desc = rng.choice([MET, MET, MET_COMBO]) if j else MET
                M.append([_ts(dd, rng), "", pid, "PAYER", enc, code, desc, "1", "0", "1", "1", "", ""])
                rec["met_dates"].append(dd)
        for code, desc in rng.sample(OTHER_MEDS, rng.randrange(0, 3)):
            dd = birth + timedelta(days=rng.randrange(365 * 20, 365 * 45))
            M.append([_ts(dd, rng), _ts(dd + timedelta(days=30), rng), pid, "PAYER", enc, code, desc, "1", "0", "1", "1", "", ""])
        O.append([_ts(birth + timedelta(days=365 * 30), rng), pid, enc, "8302-2", "Body Height", f"{rng.uniform(150, 195):.1f}", "cm", "numeric"])
        anchor = min(rec["met_dates"]) if rec["met_dates"] else birth + timedelta(days=365 * 40)
        for _ in range(rng.randrange(0, 6)):
            dd = anchor + timedelta(days=rng.randrange(-300, 600))
            v = rng.choice([5.6, 5.7, 5.8, 6.4, 7.9, 4.9, round(rng.uniform(4.5, 9.5), 1)])
            O.append([_ts(dd, rng), pid, enc, "4548-4", "Hemoglobin A1c/Hemoglobin.total in Blood", str(v), "%", "numeric"])
            rec["a1c"].append((dd, v))
        if rec["met_dates"] and rng.random() < 0.4:                # same-day test, must NOT count
            dd = min(rec["met_dates"])
            O.append([_ts(dd, rng), pid, enc, "4548-4", "Hemoglobin A1c/Hemoglobin.total in Blood", "9.9", "%", "numeric"])
            rec["a1c"].append((dd, 9.9))
        patients.append(rec)

    # groups used by the query-safety tests
    females = [p for p in patients if p["gender"] == "F"]
    males = [p for p in patients if p["gender"] == "M"]
    group = females[:26] + males[:4]
    for p in group:
        C.append(["2000-01-01", "", p["id"], p["enc"], "77777777", "Differencing test condition"])
    for p in patients[:4]:
        C.append(["2000-01-01", "", p["id"], p["enc"], "88888888", "Rare condition (4 patients)"])
    for p in patients[4:]:
        C.append(["2000-01-01", "", p["id"], p["enc"], "55555555", "Common condition (all but 4)"])

    for name, hdr, rows in (("patients", P_HDR, P), ("conditions", C_HDR, C),
                            ("medications", M_HDR, M), ("observations", O_HDR, O)):
        with open(folder / f"{name}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(hdr)
            w.writerows(rows)

    # independent brute-force answer
    expected = 0
    for p in patients:
        if p["dx"] and p["met_dates"]:
            d0 = min(p["met_dates"])
            if age_at(p["birth"], d0) >= 18 and any(d > d0 and v > 5.7 for d, v in p["a1c"]):
                expected += 1
    return {"expected": expected, "sensitive": sensitive, "patients": patients,
            "diff_code": "77777777", "rare_code": "88888888", "common_code": "55555555", "n": n}


# ---------------------------------------------------------------------------
# Bad-input injector: works on any folder with the standard layout (synthetic or
# a sample of the real data). Returns {(file, rule_id): expected_rows}.
# ---------------------------------------------------------------------------
def _header(path):
    with open(path, newline="", encoding="utf-8") as f:
        return next(csv.reader(f))


def _data_rows(path):
    with open(path, encoding="utf-8") as f:
        return sum(1 for _ in f) - 1


def _append_dict(folder, table, values: dict):
    path = Path(folder) / f"{table}.csv"
    hdr = _header(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow([values.get(h, "") for h in hdr])


def inject_bad_inputs(folder) -> list:
    """Append deliberately bad records. Returns a list of dicts describing each one."""
    folder = Path(folder)
    with open(folder / "patients.csv", newline="", encoding="utf-8") as f:
        first = next(csv.DictReader(f))
    pid, birth = first["Id"], first["BIRTHDATE"]
    plan = []

    def add(table, label, rule, values=None, raw_line=None, note=""):
        rec_no = _data_rows(folder / f"{table}.csv") + 2     # physical file line of the appended row (header = line 1)
        if raw_line is not None:
            with open(folder / f"{table}.csv", "a", encoding="utf-8") as f:
                f.write(raw_line + "\n")
        else:
            _append_dict(folder, table, values)
        plan.append({"table": table, "record_no": rec_no, "label": label, "rule": rule, "note": note})

    obs = lambda **kw: {"PATIENT": pid, "ENCOUNTER": "enc-bad", "CODE": "4548-4",
                        "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood", "TYPE": "numeric", **kw}
    add("observations", "HbA1c reported in the wrong unit (48 mmol/mol)", None,
        obs(DATE="2015-03-01T10:00:00Z", VALUE="48", UNITS="mmol/mol"),
        note="converted to 6.543 % and kept (IFCC->NGSP formula)")
    add("observations", "HbA1c of 53 % (decimal slip / impossible)", "E12_implausible_value",
        obs(DATE="2015-03-02T10:00:00Z", VALUE="53", UNITS="%"))
    add("observations", "Height recorded in inches, no safe conversion defined", "E11_unconvertible_unit",
        {"DATE": "2015-03-03T10:00:00Z", "PATIENT": pid, "CODE": "8302-2", "DESCRIPTION": "Body Height",
         "VALUE": "70", "UNITS": "in", "TYPE": "numeric"})
    add("observations", "Lab result for a patient that does not exist", "E2_unknown_patient",
        obs(DATE="2015-03-04T10:00:00Z", PATIENT="00000000-dead-beef-0000-000000000000", VALUE="6.1", UNITS="%"))
    add("observations", "Blank lab value", "E8_blank_value", obs(DATE="2015-03-05T10:00:00Z", VALUE="", UNITS="%"))
    add("observations", "Non-numeric text in a numeric lab", "E9_non_numeric_value",
        obs(DATE="2015-03-06T10:00:00Z", VALUE="six point one", UNITS="%"))
    with open(folder / "observations.csv", encoding="utf-8") as f:
        f.readline()
        raw_dup = f.readline().rstrip("\n")
    add("observations", "Exact duplicate of an existing row", "E7_exact_duplicate", raw_line=raw_dup)
    add("conditions", "Impossible calendar date (30 Feb 2015)", "E4_invalid_date",
        {"START": "2015-02-30", "PATIENT": pid, "ENCOUNTER": "enc-bad", "CODE": "44054006", "DESCRIPTION": "Diabetes"})
    born = int(birth[:4])
    add("conditions", "Diagnosis dated before the patient was born", "E6_before_birth",
        {"START": f"{max(1901, born - 5)}-01-01", "PATIENT": pid, "ENCOUNTER": "enc-bad", "CODE": "44054006", "DESCRIPTION": "Diabetes"})
    add("conditions", "Malformed CSV line (one field only)", "X0_csv_malformed", raw_line="just-one-field")
    add("medications", "Impossible month in a prescription timestamp", "E4_invalid_date",
        {"START": "2015-13-45T00:00:00Z", "PATIENT": pid, "ENCOUNTER": "enc-bad", "CODE": "860975",
         "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"})
    add("medications", "Prescription for an unknown patient", "E2_unknown_patient",
        {"START": "2015-03-07T00:00:00Z", "PATIENT": "ffffffff-0000-0000-0000-000000000000", "ENCOUNTER": "enc-bad",
         "CODE": "860975", "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"})
    add("patients", "Patient row repeated (same Id)", "P5_duplicate_patient_id", {**first})
    add("patients", "Birth date in an ambiguous DD/MM/YYYY format", "P2_invalid_birthdate",
        {**first, "Id": "bad-patient-1", "BIRTHDATE": "31/12/1990", "SSN": "000-00-0000"})
    return plan
