"""Archived research tables remain distinct from operator-created auction runs."""

import csv
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.main import create_app

ROOT = "/api/lab/published"
DATASETS = Path(__file__).resolve().parents[2] / "datasets"


@pytest.fixture
def signed_in(tmp_path):
    with TestClient(create_app(tmp_path / "auction.sqlite3")) as client:
        credentials = {"username": "researcher", "password": "local-test-42"}
        client.app.state.auth.create_admin(**credentials)
        assert client.post("/api/auth/login", json=credentials).status_code == 200
        yield client


def test_catalog_and_downloads_match_the_release(signed_in):
    catalog = signed_in.get(ROOT).json()["datasets"]
    published_files = set()
    for dataset in catalog:
        for file in dataset["files"]:
            path = DATASETS / dataset["id"] / (file["id"] + ".csv")
            published_files.add(path)
            with path.open(encoding="utf-8", newline="") as source:
                reader = csv.reader(source)
                assert file["columns"] == next(reader)
                assert file["rows"] == sum(1 for _ in reader)
            response = signed_in.get(f"{ROOT}/{dataset['id']}/{file['id']}/download")
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/csv")
            assert f'filename="{path.name}"' in response.headers["content-disposition"]
            assert response.content == path.read_bytes()
    assert published_files == set(DATASETS.glob("*/*.csv"))
    assert signed_in.get("/api/runs").json()["runs"] == []


def test_pages_preserve_empty_cells_and_end_at_the_last_record(signed_in):
    url = f"{ROOT}/unified-4096/checkpoint-decisions"
    with (DATASETS / "unified-4096/checkpoint-decisions.csv").open(
        encoding="utf-8", newline="",
    ) as source:
        reader = csv.reader(source)
        columns = next(reader)
        expected = list(reader)
    assert any("" in row for row in expected)
    records = []
    for offset in range(0, len(expected), 23):
        page = signed_in.get(url, params={"offset": offset, "limit": 23}).json()
        assert page["columns"] == columns
        assert page["total"] == len(expected)
        records.extend(page["rows"])
    assert records == expected
    assert signed_in.get(url, params={"offset": len(expected)}).json()["rows"] == []
    for invalid in ({"offset": -1}, {"limit": 0}, {"limit": 101}):
        assert signed_in.get(url, params=invalid).status_code == 422


def test_authentication_and_file_allowlist(signed_in):
    for path in ("unified-4096/README", "unknown/summary", "sealed-bid-controls/coverage"):
        for suffix in ("", "/download"):
            assert signed_in.get(f"{ROOT}/{path}{suffix}").status_code == 404
    signed_in.cookies.clear()
    for path in ("", "/sealed-bid-controls/outcomes", "/sealed-bid-controls/outcomes/download"):
        assert signed_in.get(ROOT + path).status_code == 401
