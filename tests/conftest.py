import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clinpipe.pipeline import run_pipeline          # noqa: E402
from clinpipe.synth import make_dataset              # noqa: E402


@pytest.fixture(scope="session")
def clean_data(tmp_path_factory):
    d = tmp_path_factory.mktemp("clean_data")
    info = make_dataset(d, n=400, seed=7)
    return d, info


@pytest.fixture(scope="session")
def key_file(tmp_path_factory):
    return tmp_path_factory.mktemp("keys") / "test.key"


@pytest.fixture(scope="session")
def run_shifted(clean_data, key_file, tmp_path_factory):
    d, info = clean_data
    out = tmp_path_factory.mktemp("out_shifted")
    summary = run_pipeline(d, out, key_file=key_file, date_shift=True, as_of="2026-01-01", verbose=False)
    return out, summary, info


@pytest.fixture(scope="session")
def run_plain(clean_data, key_file, tmp_path_factory):
    d, info = clean_data
    out = tmp_path_factory.mktemp("out_plain")
    summary = run_pipeline(d, out, key_file=key_file, date_shift=False, as_of="2026-01-01", verbose=False)
    return out, summary, info
