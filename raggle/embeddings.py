"""Batch embeddings for immutable knowledge descriptions."""

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from http.client import HTTPException
from typing import Protocol
from urllib.request import Request, urlopen

from psycopg import Connection
from psycopg.rows import tuple_row

from raggle.settings import setting


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    def embed(self, texts: Sequence[str], /) -> Sequence[Sequence[float]]: ...


@dataclass(frozen=True)
class FakeProvider:
    model: str = "fake"
    dimensions: int = 32

    def embed(self, texts):
        return [[byte - 127.5 for byte in hashlib.shake_256(text.encode()).digest(self.dimensions)]
                for text in texts]


@dataclass(frozen=True)
class OpenAIProvider:
    model: str
    dimensions: int
    base_url: str
    timeout: int = 10

    def embed(self, texts):
        headers = {"Content-Type": "application/json"}
        if key := setting("EMBED_API_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        body = json.dumps({"model": self.model, "input": list(texts)}).encode()
        request = Request(self.base_url.rstrip("/") + "/embeddings", body, headers)
        with urlopen(request, timeout=self.timeout) as response:
            rows = sorted(json.load(response)["data"], key=lambda row: row["index"])
        if [row["index"] for row in rows] != list(range(len(texts))):
            raise ValueError("invalid embedding indices")
        return [row["embedding"] for row in rows]


def configured_provider(*, batch: bool = False) -> OpenAIProvider | None:
    if url := setting("EMBED_BASE_URL"):
        # Slow backfills must not extend the interactive search timeout.
        timeout = int(setting("EMBED_BATCH_TIMEOUT", "10")) if batch else 10
        if not 1 <= timeout <= 3600:
            raise ValueError("RAGGLE_EMBED_BATCH_TIMEOUT must be 1..3600 seconds")
        return OpenAIProvider(setting("EMBED_MODEL", ""),
                              int(setting("EMBED_DIMENSIONS", "0")), url, timeout)
    return None


def vectors(provider: EmbeddingProvider, texts: list[str]) -> list[str]:
    """Validate the whole batch before passing vector literals to PostgreSQL."""
    if not provider.model or not 1 <= provider.dimensions <= 2000:
        raise ValueError("expected a model and 1..2000 dimensions")
    try:
        batch = provider.embed(texts)
        if len(batch) == len(texts) and all(
            len(v) == provider.dimensions and any(v)
            and all(type(x) in (int, float) and math.isfinite(x) and abs(x) <= 3.4e38 for x in v)
            for v in batch
        ):
            return [json.dumps(list(v)) for v in batch]
    except (OSError, HTTPException, LookupError, TypeError, OverflowError, ValueError) as exc:
        raise ValueError("embedding provider unavailable") from exc
    raise ValueError("invalid embedding batch")


def description(kind, title, summary, keywords, attributes):
    parts = [title, summary, *keywords]
    if kind == "operation":
        parts.extend(p["name"] for p in attributes.get("params", []))
        parts.extend(f.get("label", "") for f in attributes.get("response_fields", []))
    elif kind == "feature":
        parts.append(attributes.get("purpose", ""))
    return "\n".join(filter(None, parts))


def embed_snapshot(connection: Connection, service: str, commit: str,
                   provider: EmbeddingProvider, batch_size: int = 64) -> dict:
    if batch_size < 1:
        raise ValueError("batch size must be positive")
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT id FROM snapshot WHERE service_id = %s AND commit_sha = %s", (service, commit))
        if not (row := cur.fetchone()):
            return {"status": "no_version"}
        snapshot_id = row[0]
        model = provider.model
        cur.execute("INSERT INTO embedding_model VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (model, provider.dimensions))
        cur.execute("SELECT dimensions FROM embedding_model WHERE model = %s", (model,))
        if cur.fetchone() != (provider.dimensions,):
            raise ValueError("model already registered with different dimensions")
        cur.execute("""SELECT kind, id, title, summary, keywords, attributes FROM entity
                       WHERE snapshot_id = %s ORDER BY kind, id""", (snapshot_id,))
        rows = cur.fetchall()
        computed = 0
        for start in range(0, len(rows), batch_size):
            texts, keys = {}, []
            for kind, entity_id, *fields in rows[start:start + batch_size]:
                text = description(kind, *fields)
                digest = hashlib.sha256(text.encode()).hexdigest()
                texts[digest] = text
                keys.append((kind, entity_id, digest))
            cur.execute("""SELECT DISTINCT ON (content_hash) content_hash, embedding::text
                           FROM entity_embedding WHERE model = %s AND content_hash = ANY(%s)""",
                        (model, list(texts)))
            cache = dict(cur)
            missing = [key for key in texts if key not in cache]
            if missing:
                cache.update(zip(missing, vectors(provider, [texts[key] for key in missing]), strict=True))
                computed += len(missing)
            cur.executemany("""INSERT INTO entity_embedding
                               VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
                               ON CONFLICT DO NOTHING""",
                            [(snapshot_id, kind, entity_id, model, provider.dimensions, digest, cache[digest])
                             for kind, entity_id, digest in keys])
        return {"status": "complete", "model": model, "computed": computed, "reused": len(rows) - computed}
