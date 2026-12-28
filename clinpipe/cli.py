import argparse
import json
import sys
from pathlib import Path

from .errors import PipelineInputError, PrivacyAuditError


def main(argv=None):
    ap = argparse.ArgumentParser(prog="clinpipe", description="Mini clinical data platform")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run the whole pipeline on a data folder")
    r.add_argument("--data", required=True, help="folder with patients/conditions/medications/observations .csv")
    r.add_argument("--out", default="clinpipe_out", help="output folder (default: clinpipe_out)")
    r.add_argument("--key-file", help="secret key file (created if missing; default: <out>/../clinpipe.key)")
    r.add_argument("--k", type=int, default=10, help="minimum cell size, never below 10")
    r.add_argument("--no-date-shift", action="store_true", help="disable per-patient date shifting")
    r.add_argument("--as-of", help="YYYY-MM-DD; dates after this are errors (default: today)")

    q = sub.add_parser("query", help="count patients matching a filter spec (JSON)")
    q.add_argument("--out", default="clinpipe_out")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--spec", help='e.g. \'{"diagnosis":["44054006"],"drug":"metformin"}\'')
    g.add_argument("--spec-file")

    a = sub.add_parser("answer", help="the research question, via the query API")
    a.add_argument("--out", default="clinpipe_out")

    w = sub.add_parser("web", help="start the web interface on a store made by 'run'")
    w.add_argument("--out", default="clinpipe_out", help="folder produced by 'run'")
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=5000)

    d = sub.add_parser("demo-bad-inputs", help="inject bad inputs into a sample of the data and show the responses")
    d.add_argument("--data", required=True)
    d.add_argument("--work", default="clinpipe_demo")
    d.add_argument("--patients", type=int, default=1200)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "run":
            from .pipeline import run_pipeline
            out = Path(args.out)
            s = run_pipeline(args.data, out, key_file=args.key_file, k=args.k,
                             date_shift=not args.no_date_shift, as_of=args.as_of)
            print(json.dumps({
                "answer": s["research_question"], "privacy_audit_passed": s["privacy_audit"]["passed"],
                "rows_in": s["input_rows"], "rows_out": s["clean_rows"],
                "rejected_or_deduplicated": s["rejected_or_deduplicated_rows"],
                "store": str(out / "clinical.duckdb"), "report": str(out / "reports" / "normalization_report.md"),
                "seconds": s["seconds"]}, indent=2))
        elif args.cmd in ("query", "answer"):
            from .query_api import QueryService
            svc = QueryService(args.out)
            res = svc.research_question() if args.cmd == "answer" else svc.count(
                json.loads(args.spec if args.spec else Path(args.spec_file).read_text()))
            svc.close()
            print(json.dumps(res, indent=2))
        elif args.cmd == "web":
            from .web import create_app
            app = create_app(args.out, allow_synthetic=False)
            print(f"Open http://{args.host}:{args.port} in your browser (Ctrl+C to stop)")
            app.run(host=args.host, port=args.port, debug=False)
        elif args.cmd == "demo-bad-inputs":
            from .demo import run_demo
            run_demo(args.data, args.work, args.patients)
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (PipelineInputError, PrivacyAuditError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as e:
        print(f"error: spec is not valid JSON: {e}", file=sys.stderr)
        return 2
    return 0
