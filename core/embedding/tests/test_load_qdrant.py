import json

import pytest

from qdrant_client import QdrantClient

from core.embedding.load_qdrant import ensure_collection, read_records


def test_read_records_last_line_wins(tmp_path):
    p = tmp_path / "v.jsonl"
    rows = [
        {"point_id": "11111111-1111-1111-1111-111111111111", "vectors": {"structured": [1, 0], "text": [0, 1]}, "payload": {"v": 1}},
        {"point_id": "11111111-1111-1111-1111-111111111111", "vectors": {"structured": [1, 0], "text": [0, 1]}, "payload": {"v": 2}},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows))
    recs = read_records(str(p))
    assert len(recs) == 1 and recs[0]["payload"]["v"] == 2


def test_collection_has_two_named_vectors():
    client = QdrantClient(":memory:")
    ensure_collection(client, "jobs", 8, recreate=True)
    cfg = client.get_collection("jobs").config.params.vectors
    assert set(cfg) == {"structured", "text"} and cfg["text"].size == 8


def test_existing_collection_with_wrong_size_is_rejected():
    client = QdrantClient(":memory:")
    ensure_collection(client, "jobs", 8, recreate=True)
    ensure_collection(client, "jobs", 8, recreate=False)  # same size is fine
    with pytest.raises(ValueError):
        ensure_collection(client, "jobs", 16, recreate=False)
