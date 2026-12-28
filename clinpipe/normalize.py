"""Step 2 - normalization.

Every rule has an id, a kind and a plain-English reason. Rows are never dropped
silently: a rejected row goes to `rejects_raw` (source file, record number,
rule), a repair or de-duplication is counted in the rule log. The rule log is
what the run report and the one-page design note quote.

Rule kinds:  reject   row removed, kept in the ledger
             dedup    exact repeat removed (the first copy is kept)
             repair   row kept, one field fixed or blanked
             convert  row kept, value converted to the canonical unit
"""
from collections import defaultdict

from .config import (EARLIEST_DATE, PINNED_UNITS, PLAUSIBLE_RANGES,
                     UNIT_ALIASES, UNIT_CONVERSIONS)
from .drugs import drug_name_type, generic_name

DESCRIPTIONS = {
    "X0_csv_malformed": ("reject", "Line is not valid CSV (wrong column count or quoting); never loaded."),
    "P1_missing_id": ("reject", "Patient has no Id, so nothing can be linked to it."),
    "P2_invalid_birthdate": ("reject", "Birth date blank, unparseable, impossible (e.g. 30 Feb), before 1900 or in the future."),
    "P3_invalid_deathdate": ("reject", "Death date present but unparseable or in the future."),
    "P4_death_before_birth": ("reject", "Death date earlier than birth date."),
    "P5_duplicate_patient_id": ("dedup", "Same Id appears again; first valid row kept."),
    "E1_missing_patient": ("reject", "Record has no PATIENT value."),
    "E2_unknown_patient": ("reject", "PATIENT does not match any valid patient (orphan record)."),
    "E3_missing_code": ("reject", "No clinical code (SNOMED/RxNorm/LOINC), so the record cannot be classified."),
    "E3b_missing_drug_name": ("reject", "No drug description, or no generic name could be derived from it."),
    "E4_invalid_date": ("reject", "Event date blank, unparseable or impossible (e.g. 2015-02-30)."),
    "E5_date_out_of_range": ("reject", "Event date before 1900 or after the as-of date."),
    "E6_before_birth": ("reject", "Event dated before the patient was born."),
    "E7_exact_duplicate": ("dedup", "Identical in every column to an earlier row; first copy kept."),
    "E8_blank_value": ("reject", "Observation has no value."),
    "E9_non_numeric_value": ("reject", "Observation typed numeric but value is not a finite number."),
    "E10_missing_unit": ("reject", "Numeric lab with no unit although the same lab code normally has one."),
    "E11_unconvertible_unit": ("reject", "Unit differs from the canonical unit and no safe conversion is defined."),
    "E12_implausible_value": ("reject", "Value outside the physiologically plausible range for that lab."),
    "R1_stop_date_invalid": ("repair", "STOP present but unparseable or impossible; set to blank (row kept)."),
    "R2_stop_before_start": ("repair", "STOP earlier than START; STOP set to blank (row kept)."),
    "R3_unit_converted": ("convert", "Lab value converted to the canonical unit (e.g. g/dL -> g/L, mmol/mol -> % HbA1c)."),
    "R4_unit_alias": ("convert", "Unit spelling normalised ([iU]/L -> U/L); value unchanged."),
    "R5_time_of_day_dropped": ("repair", "Informational, applies to every timestamped row: timestamp reduced to the calendar date as written (no timezone conversion)."),
    "R6_drug_generic_name": ("repair", "Informational, applies to nearly every row: drug description reduced to generic ingredient name(s); brand, strength and dose form removed. Brand/pack names that cannot be mapped to an ingredient are flagged in drug_name_type."),
}


class RuleLog:
    def __init__(self):
        self.rows = []   # (table, rule_id, count)

    def add(self, table, rule_id, count):
        if count:
            self.rows.append((table, rule_id, int(count)))

    def as_records(self):
        out = []
        for table, rid, n in self.rows:
            kind, desc = DESCRIPTIONS[rid]
            out.append({"table": table, "rule_id": rid, "kind": kind, "rows_affected": n, "description": desc})
        return out


MACROS = r"""
CREATE OR REPLACE MACRO nz(s) AS nullif(trim(s), '');
CREATE OR REPLACE MACRO parse_date(s) AS
  CASE WHEN regexp_matches(s, '^\d{4}[-/]\d{2}[-/]\d{2}([T ].*)?$')
       THEN try_cast(replace(substr(s, 1, 10), '/', '-') AS DATE) END;
CREATE OR REPLACE MACRO age_years(b, d) AS
  year(d) - year(b) - CASE WHEN month(d) * 100 + day(d) < month(b) * 100 + day(b) THEN 1 ELSE 0 END;
"""


def _mark(con, log, table, src, dst, rules, dup_rule=None, dup_cols=None, who="pid", source_file=None):
    """Tag each row of `src` with the first rule it breaks (or NULL) -> table `dst`.

    Exact duplicates are only looked for among rows that passed every other rule,
    so a bad row can never 'use up' the good copy of a record.
    """
    case = "CASE " + " ".join(f"WHEN {cond} THEN '{rid}'" for rid, cond in rules) + " END"
    con.execute(f"CREATE TEMP TABLE _m1 AS SELECT *, {case} AS _rule FROM {src}")
    if dup_rule:
        part = ", ".join(dup_cols)
        con.execute(f"""
            CREATE TABLE {dst} AS
            SELECT * EXCLUDE (_rule),
                   CASE WHEN _rule IS NOT NULL THEN _rule
                        WHEN row_number() OVER (PARTITION BY {part}, (_rule IS NULL) ORDER BY _rn) > 1
                             THEN '{dup_rule}' END AS _rule
            FROM _m1""")
    else:
        con.execute(f"CREATE TABLE {dst} AS SELECT * FROM _m1")
    con.execute("DROP TABLE _m1")
    con.execute(f"""
        INSERT INTO rejects_raw
        SELECT '{source_file or table}.csv', _rn, _rule, {who} FROM {dst} WHERE _rule IS NOT NULL""")
    for rid, n in con.execute(f"SELECT _rule, count(*) FROM {dst} WHERE _rule IS NOT NULL GROUP BY 1").fetchall():
        log.add(table, rid, n)


def normalize(con, as_of: str, log: RuleLog) -> dict:
    """Create clean tables c_patients, c_conditions, c_medications, c_observations
    (original IDs and dates; pseudonymization happens later) plus rejects_raw."""
    con.execute(MACROS)
    con.execute("CREATE TABLE rejects_raw (source_file VARCHAR, record_no BIGINT, rule_id VARCHAR, patient_raw VARCHAR)")
    asof = f"DATE '{as_of}'"
    early = f"DATE '{EARLIEST_DATE}'"

    # ---- malformed CSV lines found during ingestion (physical file line numbers) ----
    con.execute("INSERT INTO rejects_raw SELECT source_file, line, 'X0_csv_malformed', NULL FROM malformed_lines")
    for src, n in con.execute("SELECT source_file, count(*) FROM malformed_lines GROUP BY 1").fetchall():
        log.add(src.replace(".csv", ""), "X0_csv_malformed", n)

    # ---- patients ----------------------------------------------------------
    con.execute("""
        CREATE TABLE p0 AS SELECT _rn,
          nz(Id) AS id,
          nz(BIRTHDATE) AS birth_raw, parse_date(nz(BIRTHDATE)) AS birth,
          nz(DEATHDATE) AS death_raw, parse_date(nz(DEATHDATE)) AS death,
          nz(SSN) AS ssn, nz(DRIVERS) AS drivers, nz(PASSPORT) AS passport,
          nz(FIRST) AS first_name, nz(LAST) AS last_name, nz(MAIDEN) AS maiden,
          nz(ADDRESS) AS address, nz(ZIP) AS zip,
          upper(nz(GENDER)) AS gender, lower(nz(RACE)) AS race, lower(nz(ETHNICITY)) AS ethnicity
        FROM stg_patients""")
    _mark(con, log, "patients", "p0", "p1", [
        ("P1_missing_id", "id IS NULL"),
        ("P2_invalid_birthdate", f"birth IS NULL OR birth < {early} OR birth > {asof}"),
        ("P3_invalid_deathdate", f"(death_raw IS NOT NULL AND death IS NULL) OR death > {asof}"),
        ("P4_death_before_birth", "death < birth"),
    ], dup_rule="P5_duplicate_patient_id", dup_cols=["id"], who="id")
    con.execute("CREATE TABLE c_patients AS SELECT * EXCLUDE (_rule, birth_raw, death_raw) FROM p1 WHERE _rule IS NULL")

    # ---- shared event preparation -------------------------------------------
    def event_base(src, date_col, extra_cols, stop=True):
        stop_sql = "nz(STOP) AS stop_raw, parse_date(nz(STOP)) AS stop_d," if stop else ""
        return f"""
            SELECT s._rn, nz(s.PATIENT) AS pid, nz(s.{date_col}) AS date_raw,
                   parse_date(nz(s.{date_col})) AS d, {stop_sql}
                   nz(s.CODE) AS code, nz(s.DESCRIPTION) AS descr, nz(s.ENCOUNTER) AS encounter
                   {extra_cols}, p.birth AS birth
            FROM {src} s LEFT JOIN c_patients p ON p.id = nz(s.PATIENT)"""

    def common_rules(code_required=True):
        r = [("E1_missing_patient", "pid IS NULL"),
             ("E2_unknown_patient", "birth IS NULL")]
        if code_required:
            r.append(("E3_missing_code", "code IS NULL"))
        r += [("E4_invalid_date", "d IS NULL"),
              ("E5_date_out_of_range", f"d < {early} OR d > {asof}"),
              ("E6_before_birth", "d < birth")]
        return r

    def repairs(table, clean):
        n1 = con.execute(f"SELECT count(*) FROM {clean} WHERE stop_raw IS NOT NULL AND stop_d IS NULL").fetchone()[0]
        n2 = con.execute(f"SELECT count(*) FROM {clean} WHERE stop_d < d").fetchone()[0]
        n3 = con.execute(f"SELECT count(*) FROM {clean} WHERE length(date_raw) > 10").fetchone()[0]
        log.add(table, "R1_stop_date_invalid", n1)
        log.add(table, "R2_stop_before_start", n2)
        log.add(table, "R5_time_of_day_dropped", n3)

    # ---- conditions ---------------------------------------------------------
    con.execute("CREATE TABLE e_cond AS " + event_base("stg_conditions", "START", ""))
    _mark(con, log, "conditions", "e_cond", "e_cond_m", common_rules(),
          dup_rule="E7_exact_duplicate",
          dup_cols=["pid", "date_raw", "stop_raw", "code", "descr", "encounter"])
    con.execute("CREATE TABLE e_cond_ok AS SELECT * FROM e_cond_m WHERE _rule IS NULL")
    repairs("conditions", "e_cond_ok")
    con.execute("""
        CREATE TABLE c_conditions AS SELECT pid, encounter, d AS start_date,
          CASE WHEN stop_d >= d THEN stop_d END AS stop_date, code, descr AS description,
          age_years(birth, d) AS age_at_start
        FROM e_cond_ok""")

    # ---- medications --------------------------------------------------------
    con.execute("CREATE TABLE e_med AS " + event_base(
        "stg_medications", "START", ", nz(s.REASONCODE) AS reason_code, nz(s.REASONDESCRIPTION) AS reason_descr"))
    rules = common_rules(code_required=False)
    rules.insert(2, ("E3b_missing_drug_name", "descr IS NULL"))
    _mark(con, log, "medications", "e_med", "e_med_m", rules, dup_rule="E7_exact_duplicate",
          dup_cols=["pid", "date_raw", "stop_raw", "code", "descr", "encounter", "reason_code", "reason_descr"])
    con.execute("CREATE TABLE e_med_ok AS SELECT * FROM e_med_m WHERE _rule IS NULL")
    repairs("medications", "e_med_ok")
    names = [r[0] for r in con.execute("SELECT DISTINCT descr FROM e_med_ok").fetchall()]
    import pandas as pd
    drug_map = pd.DataFrame({"descr": names, "generic": [generic_name(n) for n in names],
                             "name_type": [drug_name_type(n) for n in names]})
    con.register("drug_map_df", drug_map)
    con.execute("CREATE TABLE drug_map AS SELECT * FROM drug_map_df")
    con.unregister("drug_map_df")
    con.execute("""INSERT INTO rejects_raw SELECT 'medications.csv', m._rn, 'E3b_missing_drug_name', m.pid
                   FROM e_med_ok m JOIN drug_map g USING (descr) WHERE g.generic = ''""")
    log.add("medications", "E3b_missing_drug_name",
            con.execute("SELECT count(*) FROM e_med_ok m JOIN drug_map g USING (descr) WHERE g.generic = ''").fetchone()[0])
    log.add("medications", "R6_drug_generic_name",
            con.execute("SELECT count(*) FROM e_med_ok m JOIN drug_map g USING (descr) WHERE lower(m.descr) <> g.generic").fetchone()[0])
    con.execute("""
        CREATE TABLE c_medications AS SELECT m.pid, m.encounter, m.d AS start_date,
          CASE WHEN m.stop_d >= m.d THEN m.stop_d END AS stop_date, m.code, m.descr AS description,
          g.generic AS drug_generic, g.name_type AS drug_name_type, m.reason_code, m.reason_descr AS reason_description,
          age_years(m.birth, m.d) AS age_at_start
        FROM e_med_ok m JOIN drug_map g USING (descr) WHERE g.generic <> ''""")

    # ---- observations -------------------------------------------------------
    con.execute("CREATE TABLE e_obs AS " + event_base(
        "stg_observations", "DATE",
        ", nz(s.VALUE) AS value_raw, nz(s.UNITS) AS unit_raw, lower(nz(s.TYPE)) AS type", stop=False))
    con.execute("ALTER TABLE e_obs ADD COLUMN vnum DOUBLE")
    con.execute("UPDATE e_obs SET vnum = try_cast(value_raw AS DOUBLE)")
    rules = common_rules() + [
        ("E8_blank_value", "value_raw IS NULL"),
        ("E9_non_numeric_value", "type = 'numeric' AND (vnum IS NULL OR NOT isfinite(vnum))"),
    ]
    _mark(con, log, "observations", "e_obs", "e_obs_m", rules, dup_rule="E7_exact_duplicate",
          dup_cols=["pid", "date_raw", "code", "descr", "encounter", "value_raw", "unit_raw", "type"])
    con.execute("""
        CREATE TABLE e_obs_a AS SELECT * EXCLUDE (_rule),
          CASE WHEN type = 'numeric' OR (type IS NULL AND vnum IS NOT NULL AND isfinite(vnum))
               THEN vnum END AS num,
          coalesce(unit_raw, '') AS unit_key
        FROM e_obs_m WHERE _rule IS NULL""")
    _unit_phase(con, log)
    return {"as_of": as_of}


def _norm_unit(u: str) -> str:
    return UNIT_ALIASES.get(u.strip().lower(), u.strip())


def _find_conversion(code, frm, to):
    return UNIT_CONVERSIONS.get((code, frm, to)) or UNIT_CONVERSIONS.get(("*", frm, to))


def _unit_phase(con, log):
    """Pick one canonical unit per lab code, build a conversion plan, apply it."""
    import pandas as pd
    rows = con.execute("""SELECT code, unit_key, count(*) FROM e_obs_a
                          WHERE num IS NOT NULL GROUP BY 1, 2""").fetchall()
    per_code = defaultdict(lambda: defaultdict(int))
    for code, unit_key, n in rows:
        if unit_key:
            per_code[code][_norm_unit(unit_key)] += n
    canonical = {}
    for code, units in per_code.items():
        canonical[code] = PINNED_UNITS.get(code) or sorted(units.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    for code, unit in PINNED_UNITS.items():
        canonical.setdefault(code, unit)

    plan = []
    for code, unit_key, _ in rows:
        canon = canonical.get(code)
        if not unit_key:
            plan.append((code, unit_key, canon or "", 1.0, 0.0, "missing" if canon else "keep"))
            continue
        norm = _norm_unit(unit_key)
        if canon is None or norm == canon:
            plan.append((code, unit_key, canon or norm, 1.0, 0.0, "alias" if norm != unit_key.strip() else "keep"))
        else:
            conv = _find_conversion(code, norm, canon)
            if conv:
                plan.append((code, unit_key, canon, conv[0], conv[1], "convert"))
            else:
                plan.append((code, unit_key, canon, 1.0, 0.0, "reject"))
    plan_df = pd.DataFrame(plan, columns=["code", "unit_key", "canonical", "factor", "off", "action"])
    rng_df = pd.DataFrame([(c, lo, hi) for c, (lo, hi) in PLAUSIBLE_RANGES.items()], columns=["code", "lo", "hi"])
    con.register("plan_df", plan_df)
    con.register("rng_df", rng_df)
    con.execute("CREATE TABLE unit_plan AS SELECT * FROM plan_df")
    con.execute("CREATE TABLE plaus AS SELECT * FROM rng_df")
    con.unregister("plan_df")
    con.unregister("rng_df")
    con.execute("""
        CREATE TABLE e_obs_b AS
        SELECT o.*, u.action, u.canonical, u.factor, u.off,
               CASE WHEN o.num IS NULL THEN NULL
                    WHEN u.action = 'convert' THEN round(o.num * u.factor + u.off, 4)
                    ELSE o.num END AS conv,
               r.lo, r.hi
        FROM e_obs_a o
        LEFT JOIN unit_plan u ON u.code = o.code AND u.unit_key = o.unit_key AND o.num IS NOT NULL
        LEFT JOIN plaus r ON r.code = o.code""")
    case = """CASE WHEN action = 'missing' THEN 'E10_missing_unit'
                    WHEN action = 'reject' THEN 'E11_unconvertible_unit'
                    WHEN conv IS NOT NULL AND lo IS NOT NULL AND (conv < lo OR conv > hi) THEN 'E12_implausible_value' END"""
    con.execute(f"CREATE TABLE e_obs_c AS SELECT *, {case} AS _rule FROM e_obs_b")
    con.execute("""INSERT INTO rejects_raw
                   SELECT 'observations.csv', _rn, _rule, pid FROM e_obs_c WHERE _rule IS NOT NULL""")
    for rid, n in con.execute("SELECT _rule, count(*) FROM e_obs_c WHERE _rule IS NOT NULL GROUP BY 1").fetchall():
        log.add("observations", rid, n)
    log.add("observations", "R3_unit_converted",
            con.execute("SELECT count(*) FROM e_obs_c WHERE _rule IS NULL AND action = 'convert'").fetchone()[0])
    log.add("observations", "R4_unit_alias",
            con.execute("SELECT count(*) FROM e_obs_c WHERE _rule IS NULL AND action = 'alias'").fetchone()[0])
    log.add("observations", "R5_time_of_day_dropped",
            con.execute("SELECT count(*) FROM e_obs_c WHERE _rule IS NULL AND length(date_raw) > 10").fetchone()[0])
    con.execute("""
        CREATE TABLE c_observations AS
        SELECT pid, encounter, d AS obs_date, code, descr AS description,
               conv AS value_num,
               CASE WHEN num IS NULL THEN value_raw END AS value_text,
               CASE WHEN num IS NOT NULL THEN coalesce(nullif(canonical, ''), nullif(unit_key, '')) ELSE nullif(unit_key, '') END AS unit,
               type, age_years(birth, d) AS age_at_obs
        FROM e_obs_c WHERE _rule IS NULL""")
    con.execute("""
        CREATE TABLE lab_units AS
        SELECT code, any_value(canonical) AS canonical_unit FROM unit_plan
        WHERE canonical <> '' GROUP BY code""")
