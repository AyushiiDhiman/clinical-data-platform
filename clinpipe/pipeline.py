"""Orchestrates one run: ingest -> normalize -> pseudonymize -> audit -> report."""
import json
import shutil
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import duckdb

from . import __version__
from .config import MIN_K
from .errors import PrivacyAuditError
from .ingest import ingest
from .normalize import RuleLog, normalize
from .privacy import (audit_store, build_final_tables, build_maps, fail_if_leaky,
                      load_or_create_key)
from .selfcheck import research_count_unshifted

STORE_NAME = "clinical.duckdb"


def _say(msg, verbose):
    if verbose:
        print(msg, file=sys.stderr, flush=True)


def run_pipeline(data_dir, out_dir, key_file=None, k=MIN_K, date_shift=True,
                 as_of=None, verbose=True) -> dict:
    t0 = time.time()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    reports = out / "reports"
    reports.mkdir(exist_ok=True)
    store = out / STORE_NAME
    for stale in (store, out / (STORE_NAME + ".wal"), out / "query_audit.sqlite"):
        if stale.exists():
            stale.unlink()
    k = max(int(k), MIN_K)
    as_of = as_of or date.today().isoformat()
    key = load_or_create_key(key_file or (out.parent / "clinpipe.key"))

    work_dir = Path(tempfile.mkdtemp(prefix="clinpipe_work_"))   # holds raw PII; deleted below
    con = duckdb.connect(str(work_dir / "work.duckdb"))
    try:
        _say("1/5 ingest ...", verbose)
        in_counts = ingest(con, data_dir)
        log = RuleLog()
        _say("2/5 normalize ...", verbose)
        normalize(con, as_of, log)
        clean_counts = {t: con.execute(f"SELECT count(*) FROM c_{t}").fetchone()[0]
                        for t in ("patients", "conditions", "medications", "observations")}
        expected = con.execute("SELECT count(*) FROM c_patients").fetchone()[0]
        if expected == 0:
            raise RuntimeError("No valid patients after normalization; check the input folder.")
        _say("3/5 pseudonymize + date-shift ...", verbose)
        build_maps(con, key, date_shift)
        build_final_tables(con, store, key)
        con.execute("CREATE TABLE final.rule_report (table_name VARCHAR, rule_id VARCHAR, kind VARCHAR, rows_affected BIGINT, description VARCHAR)")
        for r in log.as_records():
            con.execute("INSERT INTO final.rule_report VALUES (?,?,?,?,?)",
                        [r["table"], r["rule_id"], r["kind"], r["rows_affected"], r["description"]])
        _say("4/5 self-check (date shift must not change the answer) ...", verbose)
        unshifted = research_count_unshifted(con)
        store_id = con.execute("SELECT md5(string_agg(pid, ',' ORDER BY pid)) FROM final.patients").fetchone()[0]
        con.execute("CREATE TABLE final.run_info AS SELECT ? AS version, ? AS as_of, ? AS date_shifted, ? AS k, ? AS store_id",
                    [__version__, as_of, bool(date_shift), k, store_id])

        rejected_by_file = {r[0]: r[1] for r in con.execute(
            "SELECT source_file, count(*) FROM rejects_raw GROUP BY 1").fetchall()}
        summary = {
            "version": __version__, "as_of": as_of, "date_shifted": bool(date_shift), "k": k,
            "input_rows": in_counts, "clean_rows": clean_counts,
            "rejected_or_deduplicated_rows": rejected_by_file,
            "rules": log.as_records(),
        }
        report_json = reports / "run_report.json"
        report_md = reports / "normalization_report.md"
        _write_reports(summary, report_json, report_md)
        con.execute("DETACH final")
        con.execute(f"ATTACH '{str(store).replace(chr(39), chr(39)*2)}' AS final (READ_ONLY)")
        _say("5/5 privacy audit ...", verbose)
        audit = audit_store(con, [report_json, report_md])
        con.execute("DETACH final")
        summary["privacy_audit"] = audit
        fail_if_leaky(audit)
    except Exception:
        if store.exists():
            store.unlink()          # never leave a store that did not pass every check
        raise
    finally:
        con.close()
        shutil.rmtree(work_dir, ignore_errors=True)

    from .query_api import QueryService
    svc = QueryService(out)
    answer = svc.research_question()
    svc.close()
    summary["research_question"] = {"answer_via_api": answer, "answer_unshifted_selfcheck": unshifted}
    if answer.get("status") == "ok" and answer["count"] != unshifted:
        store.unlink()
        raise AssertionError(f"Date shifting changed the answer: {answer['count']} != {unshifted}")
    summary["seconds"] = round(time.time() - t0, 1)
    _write_reports(summary, report_json, report_md)
    return summary


def _write_reports(summary, json_path, md_path):
    json_path.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    lines = ["# Normalization report", "",
             f"as-of date: {summary['as_of']}  |  date shifting: {summary['date_shifted']}  |  k: {summary['k']}", "",
             "## Rows in / out", "", "| file | rows read | rows kept | rejected or removed |", "|---|---|---|---|"]
    for t, n in summary["input_rows"].items():
        lines.append(f"| {t} | {n} | {summary['clean_rows'][t]} | {summary['rejected_or_deduplicated_rows'].get(t + '.csv', 0)} |")
    lines += ["", "## Rules and rows affected", "",
              "| table | rule | kind | rows | why |", "|---|---|---|---|---|"]
    for r in summary["rules"]:
        lines.append(f"| {r['table']} | {r['rule_id']} | {r['kind']} | {r['rows_affected']} | {r['description']} |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
