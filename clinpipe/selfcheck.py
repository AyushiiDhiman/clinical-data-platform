"""Independent cross-check of the research question.

Written separately from the query API (different code path, different tables:
the *un-shifted, un-pseudonymized* work tables). If the API's answer on the
shifted, pseudonymous store differs from this number, the run fails - that is
the "date shifting must not change the answer" requirement, checked on every run.
"""


def research_count_unshifted(con, drug="metformin", dx_code="44054006",
                             lab_code="4548-4", lab_min_exclusive=5.7, min_age=18) -> int:
    return con.execute("""
        WITH first_drug AS (
            SELECT pid, min(start_date) AS d0
            FROM c_medications
            WHERE list_contains(string_split(drug_generic, ' / '), ?)
            GROUP BY pid),
        eligible AS (
            SELECT f.pid, f.d0
            FROM first_drug f
            JOIN c_patients p ON p.id = f.pid
            WHERE age_years(p.birth, f.d0) >= ?
              AND EXISTS (SELECT 1 FROM c_conditions c WHERE c.pid = f.pid AND c.code = ?))
        SELECT count(DISTINCT e.pid)
        FROM eligible e
        JOIN c_observations o ON o.pid = e.pid
        WHERE o.code = ? AND o.value_num > ? AND o.obs_date > e.d0
    """, [drug, min_age, dx_code, lab_code, lab_min_exclusive]).fetchone()[0]
