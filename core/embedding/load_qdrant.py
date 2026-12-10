"""Load the output of core.embedding.service into Qdrant (named vectors).

Usage:
    python -m core.embedding.load_qdrant --file output/vectors.jsonl
    python -m core.embedding.load_qdrant --file output/vectors.jsonl --url :memory:
"""

import argparse
import json
import sys

from qdrant_client import QdrantClient, models

from .service import VECTOR_NAMES

BATCH_SIZE = 50

INDEXES = {
    "salary_min": models.PayloadSchemaType.INTEGER,
    "salary_max": models.PayloadSchemaType.INTEGER,
    "seniority": models.PayloadSchemaType.KEYWORD,
    "work_mode": models.PayloadSchemaType.KEYWORD,
    "employment_type": models.PayloadSchemaType.KEYWORD,
    "location": models.PayloadSchemaType.KEYWORD,
}


def read_records(path: str) -> list[dict]:
    """Read output lines; if a point_id repeats, the last line wins."""
    by_id: dict[str, dict] = {}
    dimension = None
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, start=1):
            if not line.strip():
                continue
            rec = json.loads(line)
            for name in VECTOR_NAMES:
                vec = rec["vectors"].get(name)
                if vec is not None and dimension is None:
                    dimension = len(vec)  # taken from the first vector
                if vec is None or len(vec) != dimension:
                    raise ValueError(f"line {n}: bad vector '{name}'")
            by_id[rec["point_id"]] = rec
    if not by_id:
        raise ValueError("no records in file")
    return list(by_id.values())


def ensure_collection(client: QdrantClient, name: str, dimension: int, recreate: bool) -> None:
    if client.collection_exists(name):
        if not recreate:
            vectors = client.get_collection(name).config.params.vectors
            for vname in VECTOR_NAMES:
                if not isinstance(vectors, dict) or vname not in vectors or vectors[vname].size != dimension:
                    raise ValueError(
                        f"collection '{name}' does not match: need vector '{vname}' of size {dimension}"
                    )
            return
        client.delete_collection(name)
    client.create_collection(
        collection_name=name,
        vectors_config={
            vname: models.VectorParams(
                size=dimension, distance=models.Distance.COSINE, on_disk=True
            )
            for vname in VECTOR_NAMES
        },
    )
    for field, schema in INDEXES.items():
        client.create_payload_index(name, field_name=field, field_schema=schema)


def main() -> int:
    parser = argparse.ArgumentParser(description="Load embedding output into Qdrant.")
    parser.add_argument("--file", required=True)
    parser.add_argument("--url", default="http://localhost:6333")
    parser.add_argument("--collection", default="jobs")
    parser.add_argument("--recreate", action="store_true", help="drop the collection first")
    args = parser.parse_args()

    records = read_records(args.file)
    dimension = len(records[0]["vectors"][VECTOR_NAMES[0]])
    client = QdrantClient(":memory:") if args.url == ":memory:" else QdrantClient(url=args.url)
    ensure_collection(client, args.collection, dimension, args.recreate)

    points = [
        models.PointStruct(id=r["point_id"], vector=r["vectors"], payload=r["payload"])
        for r in records
    ]
    for i in range(0, len(points), BATCH_SIZE):
        client.upsert(args.collection, points=points[i : i + BATCH_SIZE])
    stored = client.count(args.collection, exact=True).count
    print(f"Sent: {len(points)} | Stored: {stored}")
    return 0 if stored >= len(points) else 1


if __name__ == "__main__":
    sys.exit(main())
