"""Read the versioned research tables shipped with the Experiment Lab."""

import csv
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice
from pathlib import Path

from fastapi import HTTPException

DATASETS = Path(__file__).resolve().parents[2] / "datasets"


@dataclass(frozen=True)
class Study:
    title: str
    description: str
    files: dict[str, str]


STUDIES = {
    "unified-4096": Study(
        "Four-model auction study",
        "Decisions and settlements from four language models tested with a "
        "4,096-token output limit, alongside programmed campaign benchmarks. "
        "Coverage records which model cases could be scored.",
        {
            "checkpoint-decisions": "Round-nine decisions",
            "auction-outcomes": "Auction settlements",
            "campaign-outcomes": "Ten-round campaigns",
            "coverage": "Model coverage",
        },
    ),
    "sealed-bid-controls": Study(
        "Programmed sealed-bid controls",
        "Matched valuation profiles compare bidding policies in first-price, "
        "second-price and all-pay auctions. Monetary amounts are in credits.",
        {
            "summary": "Strategy summary",
            "paired-effects": "Paired strategy effects",
            "scenarios": "Valuation profiles",
            "outcomes": "Individual settlements",
        },
    ),
}


def file_path(dataset_id: str, file_id: str) -> Path:
    study = STUDIES.get(dataset_id)
    if study is None or file_id not in study.files:
        raise HTTPException(404, "Published results file not found")
    return DATASETS / dataset_id / f"{file_id}.csv"


@lru_cache(maxsize=8)
def _dimensions(path: Path) -> tuple[list[str], int]:
    # These files are part of the release and do not change within a deployment.
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.reader(source)
        return next(reader), sum(1 for _ in reader)


def catalog() -> dict:
    datasets = []
    for dataset_id, study in STUDIES.items():
        files = []
        for file_id, title in study.files.items():
            columns, count = _dimensions(file_path(dataset_id, file_id))
            files.append({"id": file_id, "title": title, "rows": count, "columns": columns})
        datasets.append({
            "id": dataset_id, "title": study.title, "description": study.description,
            "files": files,
        })
    return {"datasets": datasets}


def page(dataset_id: str, file_id: str, offset: int, limit: int) -> dict:
    path = file_path(dataset_id, file_id)
    columns, total = _dimensions(path)
    rows = []
    if offset < total:
        with path.open(encoding="utf-8", newline="") as source:
            reader = csv.reader(source)
            next(reader)
            rows = list(islice(reader, offset, offset + limit))
    return {"columns": columns, "rows": rows, "total": total}
