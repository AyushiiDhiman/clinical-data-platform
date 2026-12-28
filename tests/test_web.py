"""Web layer: pages load, queries go through the same safety rules, nothing identifying is shown."""
import re
import shutil

import pytest

from clinpipe.web import create_app


@pytest.fixture()
def client(run_shifted, tmp_path):
    out, _, _ = run_shifted
    store = tmp_path / "store"
    shutil.copytree(out, store, ignore=shutil.ignore_patterns("query_audit.sqlite"))
    return create_app(store, allow_synthetic=False).test_client()


@pytest.mark.parametrize("path", ["/", "/query", "/report", "/privacy", "/attacks", "/bad-inputs"])
def test_pages_load(client, path):
    assert client.get(path).status_code == 200


def test_dashboard_shows_the_checked_answer(client, run_shifted):
    count = run_shifted[2]["expected"]
    html = client.get("/").data.decode()
    assert f">{count}<" in html and "PASSED" in html


def test_preset_and_form_queries_use_the_real_rules(client):
    ok = client.post("/query", data={"diagnosis": "44054006"}).data.decode()
    assert "ANSWERED" in ok
    tiny = client.post("/query", data={"preset": "tiny"}).data.decode()
    assert "REFUSED" in tiny and "small cell" in tiny


def test_bad_form_input_is_an_error_not_a_crash(client):
    r = client.post("/query", data={"lab_code": "4548-4", "lab_value": "abc"})
    assert r.status_code == 200 and "must be a number" in r.data.decode()
    r = client.post("/query", data={"diagnosis": "1; DROP TABLE patients"})
    assert r.status_code == 200 and "NOT ALLOWED" in r.data.decode()


def test_differencing_is_blocked_through_the_web_form_too(client, run_shifted):
    code = run_shifted[2]["diff_code"]
    assert "ANSWERED" in client.post("/query", data={"diagnosis": code}).data.decode()
    second = client.post("/query", data={"diagnosis": code, "gender": "f"}).data.decode()
    assert "REFUSED" in second and "differencing" in second


def test_attack_lab_is_isolated_and_refuses_everything(client):
    html = client.post("/attacks").data.decode()
    assert html.count("NOT ALLOWED") >= 3 and "REFUSED" in html
    history = client.get("/query").data.decode()
    assert "patient_id" not in history            # attack lab used its own private log


def test_bad_input_lab_matches_expectations(client):
    html = client.post("/bad-inputs").data.decode()
    assert "UNEXPECTED" not in html and "14 of 14 handled as expected" in re.sub(r"\s+", " ", html)


def test_no_page_shows_an_individual_identifier(client):
    for path in ["/", "/query", "/report", "/privacy"]:
        html = client.get(path).data.decode()
        assert not re.search(r"P-[0-9a-f]{16}", html)
        assert not re.search(r"\b\d{3}-\d{2}-\d{4}\b", html)
