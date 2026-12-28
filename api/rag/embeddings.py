"""Embedding and reranking providers behind one small interface."""

import hashlib
import math
import re
from collections import Counter
from typing import Protocol

import httpx

DIMENSIONS = 1024
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "my",
        "of",
        "on",
        "or",
        "our",
        "so",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "they",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
        "not",
        "no",
        "me",
    ]
)


class Embedder(Protocol):
    name: str
    min_relevance: float

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]: ...

    async def rerank(self, query: str, documents: list[str]) -> list[float]: ...


def terms(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text.lower())
    return [_stem(w) for w in words if w not in _STOP]


def _stem(word: str) -> str:
    for suffix in ("ments", "ment", "ings", "ing", "ies", "ed", "es", "s", "e"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


class LocalEmbedder:
    """Word hashing: no download, no key, same answer every time.

    It matches words, not meaning. Good enough to build and test the pipeline offline; the
    Voyage embedder is the real one.
    """

    name = "local-hash-1"
    min_relevance = 0.12

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        wanted = set(terms(query))
        if not wanted or not documents:
            return [0.0] * len(documents)
        bags = [Counter(terms(d)) for d in documents]
        rarity = {t: math.log(1 + len(bags) / (1 + sum(t in b for b in bags))) + 0.1 for t in wanted}
        total = sum(rarity.values())
        return [sum(rarity[t] for t in wanted if t in bag) / total for bag in bags]

    @staticmethod
    def _vector(text: str) -> list[float]:
        vector = [0.0] * DIMENSIONS
        for term, count in Counter(terms(text)).items():
            digest = hashlib.blake2b(term.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4]) % DIMENSIONS
            vector[index] += (1 if digest[4] & 1 else -1) * (1 + math.log(count))
        length = math.sqrt(sum(v * v for v in vector))
        if length == 0:
            vector[0] = length = 1.0
        return [v / length for v in vector]


class VoyageEmbedder:
    min_relevance = 0.35

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "voyage-4",
        rerank_model: str = "rerank-2.5",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = model
        self._rerank_model = rerank_model
        self._http = httpx.AsyncClient(
            base_url="https://api.voyageai.com/v1",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=10,
            transport=transport,
        )

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        response = await self._http.post(
            "/embeddings",
            json={
                "input": texts,
                "model": self.name,
                "input_type": "query" if query else "document",
                "output_dimension": DIMENSIONS,
            },
        )
        response.raise_for_status()
        rows = sorted(response.json()["data"], key=lambda r: r["index"])
        return [r["embedding"] for r in rows]

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        response = await self._http.post(
            "/rerank",
            json={"query": query, "documents": documents, "model": self._rerank_model},
        )
        response.raise_for_status()
        scores = [0.0] * len(documents)
        for row in response.json()["data"]:
            scores[row["index"]] = row["relevance_score"]
        return scores
