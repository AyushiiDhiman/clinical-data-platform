"""Flask front end. A thin layer over the same QueryService and reports the command line uses:
no analysis logic lives here, and no page ever shows an individual record."""
import json
import os
import shutil
import tempfile
from pathlib import Path

import duckdb
from flask import Flask, render_template, request

from ..attacks import attack_suite
from ..errors import QueryError
from ..pipeline import run_pipeline
from ..query_api import QueryService
from ..synth import make_dataset
from .labs import run_bad_input_lab

PRESETS = {
    "research": ("The research question", json.loads(
        (Path(__file__).resolve().parents[1] / "research_question.json").read_text())),
    "diabetes": ("Patients with type 2 diabetes", {"diagnosis": ["44054006"]}),
    "metformin": ("Patients ever prescribed metformin", {"drug": "metformin"}),
    "high_a1c": ("Patients with an HbA1c above 9 %", {"lab": {"code": "4548-4", "op": ">", "value": 9, "unit": "%"}}),
    "tiny": ("A cohort narrowed to a handful of people", {"diagnosis": ["44054006"], "drug": "metformin",
            "min_age_at_first_drug": 61, "max_age_at_first_drug": 61, "gender": "f", "race": "asian"}),
}


def ensure_store(store_dir: Path, allow_synthetic: bool) -> str:
    if (store_dir / "clinical.duckdb").exists():
        return "local"
    if not allow_synthetic:
        raise FileNotFoundError(f"No store in {store_dir}. Run: python -m clinpipe run --data <folder> --out {store_dir}")
    tmp = Path(tempfile.mkdtemp(prefix="clinpipe_demo_"))
    try:
        make_dataset(tmp / "data", n=1500, seed=11)       # invented patients, never real data
        run_pipeline(tmp / "data", store_dir, key_file=tmp / "demo.key", verbose=False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return "synthetic"


def _num(form, name, label):
    raw = (form.get(name) or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        raise QueryError(f"{label} must be a number, got {raw!r}")


def spec_from_form(form) -> dict:
    spec = {}
    dx = [c.strip() for c in (form.get("diagnosis") or "").split(",") if c.strip()]
    if dx:
        spec["diagnosis"] = dx
    if (form.get("drug") or "").strip():
        spec["drug"] = form["drug"].strip()
    for key, label in (("min_age_at_first_drug", "Minimum age"), ("max_age_at_first_drug", "Maximum age")):
        v = _num(form, key, label)
        if v is not None:
            spec[key] = v
    for key in ("gender", "race", "ethnicity"):
        if (form.get(key) or "").strip():
            spec[key] = form[key].strip()
    if (form.get("lab_code") or "").strip():
        value = _num(form, "lab_value", "Lab value")
        if value is None:
            raise QueryError("Lab value is required when a lab code is given")
        lab = {"code": form["lab_code"].strip(), "op": form.get("lab_op") or ">", "value": value,
               "after_first_drug": bool(form.get("after_first_drug"))}
        if (form.get("lab_unit") or "").strip():
            lab["unit"] = form["lab_unit"].strip()
        spec["lab"] = lab
    return spec


def create_app(store_dir=None, allow_synthetic=True):
    app = Flask(__name__)
    app.jinja_env.globals["zip"] = zip
    app.jinja_env.filters["dumps"] = lambda v: json.dumps(v)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    store = Path(store_dir or os.environ.get("CLINPIPE_STORE", "demo_store"))
    mode = ensure_store(store, allow_synthetic)
    report = json.loads((store / "reports" / "run_report.json").read_text())

    def service(audit_path=None):
        return QueryService(store, audit_path=audit_path)

    def duck():
        return duckdb.connect(str(store / "clinical.duckdb"), read_only=True)

    @app.context_processor
    def common():
        return {"mode": mode, "k": report["k"]}

    @app.get("/")
    def dashboard():
        rq = report["research_question"]
        return render_template("dashboard.html", report=report, answer=rq["answer_via_api"],
                               check=rq["answer_unshifted_selfcheck"], page="dashboard")

    @app.route("/query", methods=["GET", "POST"])
    def query():
        result = spec = error = None
        title = None
        if request.method == "POST":
            try:
                if request.form.get("preset") in PRESETS:
                    title, spec = PRESETS[request.form["preset"]]
                else:
                    spec = spec_from_form(request.form)
                svc = service()
                try:
                    result = svc.count(spec)
                finally:
                    svc.close()
            except QueryError as e:
                result = {"status": "error", "message": str(e)}
        svc = service()
        try:
            history = [(t, s, o, r) for t, s, o, r in svc.recent_log(12)]
        finally:
            svc.close()
        return render_template("query.html", result=result, spec=spec, title=title, history=history,
                               presets=PRESETS, page="query", pretty=json.dumps(spec, indent=2) if spec else "")

    @app.get("/report")
    def cleaning_report():
        con = duck()
        try:
            by_rule = con.execute("SELECT source_file, rule_id, count(*) FROM rejects GROUP BY 1, 2 ORDER BY 3 DESC").fetchall()
            sample = con.execute("SELECT source_file, record_no, rule_id FROM rejects ORDER BY source_file, record_no LIMIT 15").fetchall()
        finally:
            con.close()
        return render_template("report.html", report=report, by_rule=by_rule, sample=sample, page="report")

    @app.get("/privacy")
    def privacy():
        con = duck()
        try:
            schema = {}
            for t, c, d in con.execute("""SELECT table_name, column_name, data_type FROM information_schema.columns
                    WHERE table_schema = 'main' AND table_name IN ('patients','conditions','medications','observations')
                    ORDER BY table_name, ordinal_position""").fetchall():
                schema.setdefault(t, []).append(f"{c} ({d.lower()})")
        finally:
            con.close()
        return render_template("privacy.html", schema=schema, audit=report["privacy_audit"], page="privacy")

    @app.route("/attacks", methods=["GET", "POST"])
    def attacks():
        results = None
        if request.method == "POST":
            svc = service(audit_path=":memory:")            # isolated memory: never touches the real query log
            try:
                results = attack_suite(svc)
            finally:
                svc.close()
        return render_template("attacks.html", results=results, page="attacks")

    @app.route("/bad-inputs", methods=["GET", "POST"])
    def bad_inputs():
        rows = run_bad_input_lab() if request.method == "POST" else None
        return render_template("bad_inputs.html", rows=rows, page="bad")

    @app.errorhandler(413)
    def too_big(_):
        return "Request too large", 413

    return app
