"""Step 4 - the query API: counts only, never records.

Safety rules, in the order they are applied:
  1. Whitelisted, parameterised filters only. No SQL, no identifiers, no free text.
  2. Small-cell suppression: a count below k (>= 10) is refused.
  3. Complement suppression: refused if the patients *outside* the cohort number
     between 1 and k-1 (total - count would expose a small group).
  4. Differencing guard (our own feature): every answered cohort is remembered
     (persistently, as a bitmask). A new query is refused if its patient set
     differs from any earlier answered set by 1..k-1 people, because the two
     counts together would reveal who those few people are.
  5. Query budget per store.
Everything (answered or refused) is written to an audit log without any patient data.
"""
import json
import re
import sqlite3
import time
from pathlib import Path

import duckdb

from .config import MAX_ANSWERED_QUERIES, MIN_K
from .errors import QueryError

OPS = {">", ">=", "<", "<=", "=", "!="}
TOP_KEYS = {"diagnosis", "drug", "min_age_at_first_drug", "max_age_at_first_drug",
            "lab", "gender", "race", "ethnicity"}
LAB_KEYS = {"code", "op", "value", "unit", "after_first_drug"}
CODE_RE = re.compile(r"^[A-Za-z0-9.\-]{1,32}$")
TEXT_RE = re.compile(r"^[a-z0-9 ,./\-]{1,80}$")


def _code(x, what):
    if not isinstance(x, str) or not CODE_RE.match(x):
        raise QueryError(f"{what}: expected a code like '44054006' or '4548-4', got {x!r}")
    return x


def validate_spec(spec) -> dict:
    if not isinstance(spec, dict) or not spec:
        raise QueryError("Query must be a non-empty JSON object of filters.")
    bad = set(spec) - TOP_KEYS
    if bad:
        raise QueryError(f"Unsupported filter(s): {sorted(bad)}. Allowed: {sorted(TOP_KEYS)}. "
                         "Individual identifiers can never be queried.")
    out = {}
    if "diagnosis" in spec:
        dx = spec["diagnosis"]
        dx = [dx] if isinstance(dx, str) else dx
        if not isinstance(dx, list) or not dx or len(dx) > 20:
            raise QueryError("diagnosis: give 1-20 SNOMED codes")
        out["diagnosis"] = [_code(c, "diagnosis") for c in dx]
    if "drug" in spec:
        d = str(spec["drug"]).strip().lower()
        if not TEXT_RE.match(d):
            raise QueryError("drug: expected a generic ingredient name such as 'metformin'")
        out["drug"] = d
    for key in ("min_age_at_first_drug", "max_age_at_first_drug"):
        if key in spec:
            v = spec[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 130:
                raise QueryError(f"{key}: expected an age between 0 and 130")
            if "drug" not in spec:
                raise QueryError(f"{key} needs 'drug'")
            out[key] = v
    for key in ("gender", "race", "ethnicity"):
        if key in spec:
            v = str(spec[key]).strip().lower()
            if not TEXT_RE.match(v):
                raise QueryError(f"{key}: invalid value")
            out[key] = v
    if "lab" in spec:
        labs = spec["lab"] if isinstance(spec["lab"], list) else [spec["lab"]]
        if not labs or len(labs) > 5:
            raise QueryError("lab: give 1-5 lab conditions")
        clean = []
        for lab in labs:
            if not isinstance(lab, dict) or set(lab) - LAB_KEYS or not {"code", "op", "value"} <= set(lab):
                raise QueryError(f"lab: needs code, op, value (optional unit, after_first_drug); got {lab!r}")
            if lab["op"] not in OPS:
                raise QueryError(f"lab.op must be one of {sorted(OPS)}")
            v = lab["value"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) > 1e9:
                raise QueryError("lab.value must be a finite number")
            if lab.get("after_first_drug") and "drug" not in spec:
                raise QueryError("lab.after_first_drug needs 'drug'")
            clean.append({"code": _code(lab["code"], "lab.code"), "op": lab["op"], "value": float(v),
                          "unit": lab.get("unit"), "after_first_drug": bool(lab.get("after_first_drug"))})
        out["lab"] = clean
    return out


class QueryService:
    def __init__(self, store_dir, k=None, max_answered=MAX_ANSWERED_QUERIES, audit_path=None):
        store_dir = Path(store_dir)
        self.con = duckdb.connect(str(store_dir / "clinical.duckdb"), read_only=True)
        info = self.con.execute("SELECT k, store_id FROM run_info").fetchone()
        self.k = max(MIN_K, int(k if k is not None else info[0]))
        self.store_id = info[1]
        self.max_answered = max_answered
        pids = [r[0] for r in self.con.execute("SELECT pid FROM patients ORDER BY pid").fetchall()]
        self.index = {p: i for i, p in enumerate(pids)}
        self.total = len(pids)
        self.audit = sqlite3.connect(str(audit_path or store_dir / "query_audit.sqlite"))
        self.audit.execute("CREATE TABLE IF NOT EXISTS answered (store_id TEXT, mask_hex TEXT, n INTEGER, ts REAL)")
        self.audit.execute("CREATE TABLE IF NOT EXISTS log (ts REAL, spec TEXT, outcome TEXT, reason TEXT)")
        self.lab_units = dict(self.con.execute("SELECT code, canonical_unit FROM lab_units").fetchall())

    def close(self):
        self.con.close()
        self.audit.close()

    # -- public ---------------------------------------------------------------
    def count(self, spec) -> dict:
        try:
            clean = validate_spec(spec)
            mask = self._cohort_mask(clean)
        except QueryError as e:
            return self._log(spec, {"status": "error", "message": str(e)})
        n = mask.bit_count()
        if n < self.k:
            return self._log(spec, {"status": "refused", "reason": f"small cell: fewer than {self.k} patients match"})
        outside = self.total - n
        if 0 < outside < self.k:
            return self._log(spec, {"status": "refused", "reason": f"complement too small: fewer than {self.k} patients fall outside this cohort"})
        answered = self.audit.execute("SELECT mask_hex FROM answered WHERE store_id=?", (self.store_id,)).fetchall()
        if len(answered) >= self.max_answered:
            return self._log(spec, {"status": "refused", "reason": "query budget for this store is used up"})
        for (hx,) in answered:
            prev = int(hx, 16)
            for diff in ((mask & ~prev).bit_count(), (prev & ~mask).bit_count()):
                if 0 < diff < self.k:
                    return self._log(spec, {"status": "refused", "reason": (
                        f"differencing risk: this cohort differs from an earlier answered query by only {diff} "
                        f"patient(s) (< {self.k}); releasing both counts could expose them")})
        if format(mask, "x") not in {hx for (hx,) in answered}:      # asking the same cohort again costs nothing
            self.audit.execute("INSERT INTO answered VALUES (?,?,?,?)", (self.store_id, format(mask, "x"), n, time.time()))
        return self._log(spec, {"status": "ok", "count": n})

    def recent_log(self, limit=15):
        """Last queries (spec, outcome, reason). Contains no patient data."""
        return self.audit.execute("SELECT ts, spec, outcome, reason FROM log ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()

    def cohort_mask(self, spec) -> int:
        """Patient-set bitmask for a spec, without logging or releasing anything (used by the attack lab)."""
        return self._cohort_mask(validate_spec(spec))

    def research_question(self) -> dict:
        spec = json.loads((Path(__file__).parent / "research_question.json").read_text())
        return self.count(spec)

    # -- internals -------------------------------------------------------------
    def _log(self, spec, result):
        self.audit.execute("INSERT INTO log VALUES (?,?,?,?)",
                           (time.time(), json.dumps(spec, default=str)[:2000], result["status"],
                            result.get("reason") or result.get("message")))
        self.audit.commit()
        return result

    def _cohort_mask(self, s) -> int:
        where, params = [], []
        ctes = []
        if "drug" in s:
            ctes.append("""first_drug AS (SELECT pid, min(start_date) AS d0, arg_min(age_at_start, start_date) AS age0
                           FROM medications WHERE list_contains(string_split(drug_generic, ' / '), ?) GROUP BY pid)""")
            params.append(s["drug"])
            where.append("p.pid IN (SELECT pid FROM first_drug)")
        for key, op in (("min_age_at_first_drug", ">="), ("max_age_at_first_drug", "<=")):
            if key in s:
                where.append(f"p.pid IN (SELECT pid FROM first_drug WHERE age0 {op} ?)")
                params.append(s[key])
        if "diagnosis" in s:
            ph = ",".join("?" * len(s["diagnosis"]))
            where.append(f"p.pid IN (SELECT pid FROM conditions WHERE code IN ({ph}))")
            params += s["diagnosis"]
        for lab in s.get("lab", []):
            canon = self.lab_units.get(lab["code"])
            if lab["unit"] is not None and canon is not None and lab["unit"] != canon:
                raise QueryError(f"lab {lab['code']} is stored in '{canon}'; query used '{lab['unit']}'. "
                                 "Convert the threshold first - units are never guessed.")
            join = "JOIN first_drug f ON f.pid = o.pid" if lab["after_first_drug"] else ""
            after = "AND o.obs_date > f.d0" if lab["after_first_drug"] else ""
            where.append(f"p.pid IN (SELECT o.pid FROM observations o {join} "
                         f"WHERE o.code = ? AND o.value_num {lab['op']} ? {after})")
            params += [lab["code"], lab["value"]]
        for col in ("gender", "race", "ethnicity"):
            if col in s:
                where.append(f"lower(p.{col}) = ?")
                params.append(s[col])
        sql = ("WITH " + ", ".join(ctes) + " " if ctes else "") + \
              "SELECT p.pid FROM patients p" + (" WHERE " + " AND ".join(where) if where else "")
        mask = 0
        for (pid,) in self.con.execute(sql, params).fetchall():
            mask |= 1 << self.index[pid]
        return mask
