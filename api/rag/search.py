"""Policy search: keyword and vector results, fused, then reranked to the best few clauses."""

import hashlib
import logging
from dataclasses import asdict, dataclass
from datetime import date

import httpx

from api.cache import Cache
from api.db.core import Database, many
from api.rag.embeddings import Embedder

log = logging.getLogger(__name__)

CANDIDATES = 20
RRF_K = 60


class SearchUnavailable(Exception):
    pass


@dataclass(frozen=True)
class PolicyHit:
    source: str
    clause_id: str
    version: str
    heading: str
    body: str
    score: float

    @property
    def decides_cases(self) -> bool:
        return self.source == "paykart"


_SEARCH = """
WITH valid AS (
    SELECT * FROM app.policy_chunks
    WHERE valid_from <= %(day)s AND (valid_to IS NULL OR valid_to >= %(day)s)
      AND embedding_model = %(model)s
), q AS (
    -- OR the words together: a long question should not need every word to match.
    SELECT nullif(replace(plainto_tsquery('english', %(query)s)::text, '&', '|'), '')::tsquery AS words
), keyword AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(search, words) DESC, id) AS pos
    FROM valid, q WHERE search @@ words LIMIT %(n)s
), nearest AS (
    SELECT id, row_number() OVER (ORDER BY embedding OPERATOR(public.<=>) %(vector)s::public.vector, id) AS pos
    FROM valid LIMIT %(n)s
)
SELECT v.source, v.clause_id, v.version, v.heading, v.body
FROM valid v LEFT JOIN keyword k USING (id) LEFT JOIN nearest n USING (id)
WHERE k.id IS NOT NULL OR n.id IS NOT NULL
ORDER BY coalesce(1.0 / (%(k)s + k.pos), 0) + coalesce(1.0 / (%(k)s + n.pos), 0) DESC, v.clause_id
LIMIT %(n)s
"""


class PolicySearch:
    def __init__(self, db: Database, cache: Cache, embedder: Embedder) -> None:
        self._db, self._cache, self._embedder = db, cache, embedder

    async def search_all(self, queries: list[str], on_day: date, *, limit: int = 4) -> list[PolicyHit]:
        """Search each question on its own and take turns, so every question gets its best clause.

        One long combined question ranks clauses that fit it a little above the one that fits it best.
        """
        answers = [await self.search(query, on_day, limit=limit) for query in queries]
        merged: dict[tuple[str, str], PolicyHit] = {}
        for rank in range(limit):
            for hits in answers:
                if rank < len(hits):
                    merged.setdefault((hits[rank].source, hits[rank].clause_id), hits[rank])
        return list(merged.values())[:limit]

    async def search(self, query: str, on_day: date, *, limit: int = 4) -> list[PolicyHit]:
        """Clauses valid on the payment date. Returns nothing rather than a weak match."""
        digest = hashlib.sha256(f"{query}|{limit}".encode()).hexdigest()[:24]
        key = f"policy:{self._embedder.name}:{on_day}:{digest}"
        cached = await self._cache.get_json(key)
        if cached is not None:
            return [PolicyHit(**hit) for hit in cached]
        try:
            [vector] = await self._embedder.embed([query], query=True)
            async with self._db.service() as conn:
                rows = await many(
                    conn,
                    _SEARCH,
                    {"day": on_day, "model": self._embedder.name, "query": query,
                     "vector": str(vector), "n": CANDIDATES, "k": RRF_K},
                )  # fmt: skip
            scores = await self._embedder.rerank(query, [f"{r['heading']}\n{r['body']}" for r in rows])
        except httpx.HTTPError as exc:
            log.warning("policy search failed", extra={"error": type(exc).__name__})
            raise SearchUnavailable from exc
        ranked = sorted(zip(rows, scores, strict=True), key=lambda pair: -pair[1])
        hits = [
            PolicyHit(**row, score=round(score, 4))
            for row, score in ranked[:limit]
            if score >= self._embedder.min_relevance
        ]
        await self._cache.set_json(key, [asdict(h) for h in hits], 300)
        return hits
