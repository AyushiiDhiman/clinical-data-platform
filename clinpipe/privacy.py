"""Step 3 - privacy: keyed pseudonyms, per-patient date shifting, output audit.

* Pseudonyms are HMAC-SHA256(secret key, kind|raw id), truncated. The same real
  ID always maps to the same made-up ID (stable across files and across runs
  that use the same key), but nobody without the key can recompute or reverse it.
  The key is never written to the output folder.
* Date shift: one secret offset per patient (+/- 30..730 days, never 0), applied
  to every date of that patient in all four files. Intervals, ordering and ages
  are preserved, so cohort questions keep their answers.
* The audit scans every text column of the finished store (and the report files)
  for any real identifier and for SSN/UUID-shaped strings. If it finds anything
  the run fails and the store is deleted.
"""
import hashlib
import hmac
import os
import re
import secrets
from pathlib import Path

from .config import SHIFT_MAX_DAYS, SHIFT_MIN_DAYS
from .errors import PrivacyAuditError

PREFIX = {"patient": "P", "encounter": "E", "ref": "R"}
SSN_RE = r"\b\d{3}-\d{2}-\d{4}\b"
UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def load_or_create_key(key_file=None) -> bytes:
    """Key from $CLINPIPE_KEY (hex), else from key_file (created 0600 if missing)."""
    env = os.environ.get("CLINPIPE_KEY")
    if env:
        return bytes.fromhex(env)
    path = Path(key_file or "clinpipe.key")
    if path.exists():
        return bytes.fromhex(path.read_text().strip())
    key = secrets.token_bytes(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex() + "\n")
    return key


def _digest(key: bytes, label: str, raw: str) -> str:
    return hmac.new(key, f"{label}|{raw}".encode("utf-8"), hashlib.sha256).hexdigest()


def pseudonym(key: bytes, kind: str, raw: str) -> str:
    return f"{PREFIX[kind]}-{_digest(key, kind, raw)[:16]}"


def shift_days(key: bytes, raw_patient_id: str) -> int:
    h = int(_digest(key, "shift", raw_patient_id)[:12], 16)
    span = SHIFT_MAX_DAYS - SHIFT_MIN_DAYS + 1
    magnitude = SHIFT_MIN_DAYS + (h % span)
    return magnitude if (h >> 48) & 1 else -magnitude


def build_maps(con, key: bytes, date_shift: bool):
    """Create map_patient(raw, pseudo, shift) and map_enc(raw, pseudo) in the work DB."""
    import pandas as pd
    pids = [r[0] for r in con.execute("SELECT id FROM c_patients").fetchall()]
    pmap = pd.DataFrame({
        "raw": pids,
        "pseudo": [pseudonym(key, "patient", p) for p in pids],
        "shift": [shift_days(key, p) if date_shift else 0 for p in pids],
    })
    encs = [r[0] for r in con.execute("""
        SELECT encounter FROM c_conditions WHERE encounter IS NOT NULL UNION
        SELECT encounter FROM c_medications WHERE encounter IS NOT NULL UNION
        SELECT encounter FROM c_observations WHERE encounter IS NOT NULL""").fetchall()]
    emap = pd.DataFrame({"raw": encs, "pseudo": [pseudonym(key, "encounter", e) for e in encs]})
    con.register("pmap_df", pmap)
    con.register("emap_df", emap)
    con.execute("CREATE TABLE map_patient AS SELECT raw, pseudo, CAST(shift AS INTEGER) AS shift FROM pmap_df")
    con.execute("CREATE TABLE map_enc AS SELECT * FROM emap_df")
    con.unregister("pmap_df")
    con.unregister("emap_df")


def build_final_tables(con, final_path: str, key: bytes):
    """Write the researcher-facing store: pseudonymous, date-shifted, minimal columns."""
    import pandas as pd
    # reject ledger: raw patient values are replaced by a keyed hash
    refs = [r[0] for r in con.execute("SELECT DISTINCT patient_raw FROM rejects_raw WHERE patient_raw IS NOT NULL").fetchall()]
    con.register("ref_df", pd.DataFrame({"raw": refs, "ref": [pseudonym(key, "ref", r) for r in refs]}))
    con.execute("CREATE TABLE map_ref AS SELECT * FROM ref_df")
    con.unregister("ref_df")

    fp = str(final_path).replace("'", "''")
    con.execute(f"ATTACH '{fp}' AS final")
    con.execute("""CREATE TABLE final.patients AS
        SELECT m.pseudo AS pid, p.gender, p.race, p.ethnicity,
               p.birth + m.shift AS birth_date, p.death + m.shift AS death_date
        FROM c_patients p JOIN map_patient m ON m.raw = p.id ORDER BY m.pseudo""")
    con.execute("""CREATE TABLE final.conditions AS
        SELECT m.pseudo AS pid, e.pseudo AS encounter_id, c.start_date + m.shift AS start_date,
               c.stop_date + m.shift AS stop_date, c.code, c.description, c.age_at_start
        FROM c_conditions c JOIN map_patient m ON m.raw = c.pid
        LEFT JOIN map_enc e ON e.raw = c.encounter ORDER BY pid, start_date, code""")
    con.execute("""CREATE TABLE final.medications AS
        SELECT m.pseudo AS pid, e.pseudo AS encounter_id, c.start_date + m.shift AS start_date,
               c.stop_date + m.shift AS stop_date, c.code, c.description, c.drug_generic, c.drug_name_type,
               c.reason_code, c.reason_description, c.age_at_start
        FROM c_medications c JOIN map_patient m ON m.raw = c.pid
        LEFT JOIN map_enc e ON e.raw = c.encounter ORDER BY pid, start_date, code""")
    con.execute("""CREATE TABLE final.observations AS
        SELECT m.pseudo AS pid, e.pseudo AS encounter_id, c.obs_date + m.shift AS obs_date,
               c.code, c.description, c.value_num, c.value_text, c.unit, c.type, c.age_at_obs
        FROM c_observations c JOIN map_patient m ON m.raw = c.pid
        LEFT JOIN map_enc e ON e.raw = c.encounter ORDER BY pid, obs_date, code""")
    con.execute("""CREATE TABLE final.rejects AS
        SELECT r.source_file, r.record_no, r.rule_id, f.ref AS patient_ref
        FROM rejects_raw r LEFT JOIN map_ref f ON f.raw = r.patient_raw
        ORDER BY source_file, record_no""")
    con.execute("CREATE TABLE final.lab_units AS SELECT * FROM lab_units")


def audit_store(con, report_files=()) -> dict:
    """Search the finished store and the report files for real identifiers."""
    con.execute("""CREATE OR REPLACE TABLE sens AS
        SELECT DISTINCT v AS val FROM (
          SELECT id AS v FROM c_patients UNION ALL SELECT ssn FROM c_patients
          UNION ALL SELECT drivers FROM c_patients UNION ALL SELECT passport FROM c_patients
          UNION ALL SELECT first_name FROM c_patients UNION ALL SELECT last_name FROM c_patients
          UNION ALL SELECT maiden FROM c_patients UNION ALL SELECT address FROM c_patients
          UNION ALL SELECT raw FROM map_enc)
        WHERE v IS NOT NULL AND length(v) >= 6""")
    findings = []
    cols = con.execute("""SELECT table_name, column_name FROM information_schema.columns
                          WHERE table_catalog = 'final' AND data_type = 'VARCHAR'""").fetchall()
    for t, c in cols:
        n = con.execute(f'SELECT count(*) FROM final."{t}" WHERE "{c}" IN (SELECT val FROM sens)').fetchone()[0]
        if n:
            findings.append({"where": f"{t}.{c}", "check": "real identifier value", "rows": n})
        for label, rx in (("SSN pattern", SSN_RE), ("UUID pattern", UUID_RE)):
            n = con.execute(f'SELECT count(*) FROM final."{t}" WHERE regexp_matches("{c}", ?)', [rx]).fetchone()[0]
            if n:
                findings.append({"where": f"{t}.{c}", "check": label, "rows": n})
    sens = {r[0] for r in con.execute("SELECT val FROM sens WHERE length(val) >= 8").fetchall()}
    for f in report_files:
        text = Path(f).read_text(encoding="utf-8")
        for label, rx in (("SSN pattern", SSN_RE), ("UUID pattern", UUID_RE)):
            if re.search(rx, text):
                findings.append({"where": Path(f).name, "check": label, "rows": 1})
        if any(s in text for s in sens):
            findings.append({"where": Path(f).name, "check": "real identifier value", "rows": 1})
    return {"passed": not findings, "text_columns_scanned": len(cols), "findings": findings}


def fail_if_leaky(result: dict):
    if not result["passed"]:
        raise PrivacyAuditError(f"Privacy audit failed: {result['findings']}")
