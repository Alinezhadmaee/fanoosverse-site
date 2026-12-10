# core/embedding

Standalone service that turns job ads (JSONL) into vectors ready for Qdrant.
It calls an external embedding API only (no local model). Python 3.10+.

## What it does

Each ad gets two vectors:

| Vector name  | Built from |
|--------------|------------|
| `structured` | `role_normalized`, `seniority`, `domain`, `skills_required`, `skills_preferred`, `tools`, `ai_skills` (one `Label: value` line each; empty fields skipped) |
| `text`       | `text` (the ad body, unchanged) |

All other `JobAd` fields (salary, location, work_mode, ...) are not embedded.
They stay in the payload and are used for Qdrant filters.

### Why these fields

The input structure was checked on `main-processed-v3.jsonl` (203 ads, same
schema as `vdb_payloads.jsonl`).

- `structured` holds what the job *is* (role, seniority, domain, skills, tools).
  It matches short queries such as "senior data engineer, SQL".
- `text` holds the full ad body, for longer natural-language queries.
- Salary, location, work_mode, employment_type, seniority and similar fields are
  exact values. Payload filters in Qdrant (indexed by `load_qdrant.py`) are more
  accurate for them than similarity search.
- Ad length in the sample: median 1,822 characters, maximum 5,875.

Output line (JSONL):

```json
{"point_id": "<uuid5 of document_id>", "content_hash": "...",
 "vectors": {"structured": [4096 floats], "text": [4096 floats]},
 "payload": {<the full ad>}}
```

## Model and dimensions

- API: `https://apiex.cloud/api/v1/embeddings`, model `qwen3-embedding-8b`
- Dimension: **4096** (measured with a real call; checked on every response)
- Qdrant collection must match (named vectors, cosine):

```python
from qdrant_client import QdrantClient, models

client = QdrantClient(url="http://localhost:6333")
client.create_collection(
    "jobs",
    vectors_config={
        "structured": models.VectorParams(size=4096, distance=models.Distance.COSINE, on_disk=True),
        "text": models.VectorParams(size=4096, distance=models.Distance.COSINE, on_disk=True),
    },
)
```

The older `ingest_qdrant.py` creates one 768-dim vector and is left unchanged.
Use the loader in this package instead; it creates the collection above, adds the
payload indexes and upserts in batches of 50:

```
python -m core.embedding.load_qdrant --file output/vectors.jsonl --recreate
python -m core.embedding.load_qdrant --file output/vectors.jsonl --url :memory:   # dry run, no server
```

Checked on the sample run: 203 sent, 203 stored.

## Setup and run

```
pip install -r core/embedding/requirements.txt
cp .env.example .env   # then set EMBEDDING_API_KEY (.env is git-ignored)
python -m core.embedding.service --input ads.jsonl --output out/vectors.jsonl
```

Options: `--limit N` (read only N ads), `--target-docs N` (size used for the estimate).
A report is printed and saved to `<output>.stats.json`.

## Configuration

`config.yaml` holds all non-secret settings. Any value can be overridden by an
env var `EMBEDDING_<SECTION>_<KEY>`, for example `EMBEDDING_API_MODEL`,
`EMBEDDING_LIMITS_BATCH_SIZE`. The API key is only read from `EMBEDDING_API_KEY`.

`limits.max_text_chars` (default 20000, `0` = off): longer texts are cut before
sending, so one very long ad cannot make the API reject a batch and stop the run.
It never triggered on the sample (longest ad is 5,875 characters).

Changing the model: set `api.model` and `api.dimension`. Vectors from different
models are not comparable, so a new model needs a new collection and a full re-embed.

### Search side (queries)

Qwen3-Embedding works best when a *query* gets an instruction prefix
(`Instruct: <task>\nQuery: <text>`). Documents are embedded without it, as here.
Use the same model and the same dimension for queries.

## Errors, timeouts, rate limits

- Retries on 429, 5xx, timeouts and connection errors: exponential backoff,
  honors `Retry-After`, up to `retry.max_attempts`.
- Other HTTP errors fail fast with `EmbeddingError` (has `status_code`).
- Client-side limit: `limits.max_requests_per_minute`.
- Response count and vector size are validated.
- On a final failure the run stops; progress is saved and the next run resumes.

## New and updated ads

A state file `<output>.state.jsonl` stores `document_id -> content_hash`.

- Same hash: skipped (no API cost).
- New `document_id`: embedded and appended.
- Same `document_id`, new hash: embedded again. `point_id` is derived from
  `document_id`, so a Qdrant upsert replaces the old point.
- If the output holds several lines for one `point_id`, the last one wins.

Use a new output file for a new batch of ads, or keep the same one to resume.

## Resource use

- Service RAM: small. The input is streamed and only one request batch
  (default 8 ads = 16 texts) is held in memory.
- Vector size: 4096 float32 = 16 KB per vector, 32 KB per ad (2 vectors).
  About **3.3 GB per 100k ads** in Qdrant RAM. On the 4 GB server this does not
  fit in RAM, so use `on_disk=True` for vectors (as above) or int8 scalar
  quantization.
- Time: requests are sequential (about 0.7 to 1 s per ad). Parallel requests
  inside `max_requests_per_minute` could shorten the total time; not needed now.
- Output file: vectors are stored as JSON text, much larger than in Qdrant
  (roughly 9 GB per 100k ads, estimate). Delete or archive it after loading.

## Time and cost report (sample run)

Real API, 203 ads from `main-processed-v3.jsonl`, run in two steps (20 + 183 ads),
requests are sequential:

| Metric | Value |
|--------|-------|
| Ads embedded | 203 |
| Requests | 26 (8 ads = 16 texts each) |
| Tokens (prompt = total) | 191,893 |
| Time | about 142 s |
| Tokens per ad (both vectors) | about 945 |
| Time per ad | about 0.70 s |

Estimate for 100,000 ads: about **94.5 million tokens** and about **19.5 hours**
(sequential, current settings).

Pricing (apiex.cloud price page): 3,618 Toman per 1M input tokens; output tokens
are free (embeddings have no output tokens). It is set in `config.yaml`
(`cost.price_per_million_tokens`, `cost.currency: IRT`), so the report prints
the cost automatically.

| Scope | Tokens | Cost (Toman) |
|-------|--------|--------------|
| Sample run, 203 ads | 191,893 | about 694 |
| Estimate, 100,000 ads | about 94.5 million | about 342,000 |

The estimate is linear in the average ad length. A later 3-ad test run gave about
1,445 tokens per ad (about 145 million tokens, about 523,000 Toman for 100k ads),
so treat the estimate as 340,000 to 520,000 Toman depending on the ads.

## Tests

```
pip install -r core/embedding/requirements-dev.txt
pytest core/embedding/tests
```

Unit tests use a fake HTTP session and a fake client, so they need no API key
and make no network calls. They cover text building, retry/backoff, fail-fast
errors, response validation, resume/skip/update logic, the cost report, text cut
and the Qdrant loader including the collection size check (in-memory Qdrant).
18 tests pass.

A 3-ad sample of the real output is in `examples/sample_output_3ads.jsonl`.
