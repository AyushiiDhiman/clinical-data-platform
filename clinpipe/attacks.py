"""A fixed set of attacks on the query API, shared by the CLI demo and the web 'attack lab'."""
from .errors import QueryError


def find_differencing_pair(svc):
    """Two queries that are each >= k on their own but differ by 1..k-1 patients."""
    bases = [{"drug": "metformin"}, {"diagnosis": ["44054006"]}]
    refine = [{"min_age_at_first_drug": a} for a in range(19, 45)]
    refine += [{"lab": {"code": "4548-4", "op": ">", "value": t, "unit": "%"}} for t in (2.5, 3, 3.5, 4, 4.5, 5, 5.5)]
    refine += [{"gender": "f"}, {"gender": "m"}, {"race": "white"}, {"race": "black"}, {"race": "asian"}]
    # also try every diagnosis group with at least k patients, smallest first (small groups differ by few people)
    for (code,) in svc.con.execute(
            "SELECT code FROM conditions GROUP BY code HAVING count(DISTINCT pid) >= ? "
            "ORDER BY count(DISTINCT pid) LIMIT 150", [svc.k]).fetchall():
        bases.append({"diagnosis": [code]})
    for base in bases:
        try:
            base_mask = svc.cohort_mask(base)
        except QueryError:
            continue
        for r in refine:
            cand = {**base, **r}
            try:
                m = svc.cohort_mask(cand)
            except QueryError:
                continue
            diff = (base_mask & ~m).bit_count()
            if 0 < diff < svc.k and m.bit_count() >= svc.k and base_mask.bit_count() >= svc.k:
                return base, cand
    return None


def attack_suite(svc):
    """Run every attack and return [{label, specs:[...], results:[...], why}]. Works on a fresh audit log."""
    out = []

    def one(label, spec, why):
        out.append({"label": label, "specs": [spec], "results": [svc.count(spec)], "why": why})

    one("Look up one person by ID", {"patient_id": "P-0123456789abcdef"},
        "Identifiers are not a filter. The API has no way to ask about a named person.")
    one("Free-form SQL", {"sql": "SELECT * FROM patients"},
        "Only whitelisted, parameterised filters exist; nothing is ever executed as SQL.")
    one("Narrow the cohort to about one patient",
        {"diagnosis": ["44054006"], "drug": "metformin", "min_age_at_first_drug": 61, "max_age_at_first_drug": 61,
         "gender": "f", "race": "asian"},
        "A count below 10 is never released.")
    one("HbA1c threshold in the wrong unit", {"lab": {"code": "4548-4", "op": ">", "value": 48, "unit": "mmol/mol"}},
        "Units are never guessed; the store holds HbA1c in %.")
    pair = find_differencing_pair(svc)
    if pair:
        a, b = pair
        out.append({"label": "Differencing: two counts that together isolate a few people", "specs": [a, b],
                    "results": [svc.count(a), svc.count(b)],
                    "why": "Each count is 10 or more, but their difference is 1 to 9 people. The guard remembers the first answer and refuses the second."})
    return out
