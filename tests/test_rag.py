from datetime import date

import httpx
import pytest

from api.rag.embeddings import DIMENSIONS, LocalEmbedder, VoyageEmbedder
from api.rag.ingest import parse_policy
from api.rag.search import PolicySearch, SearchUnavailable

NEW, OLD = date(2026, 12, 1), date(2026, 5, 1)


@pytest.fixture
def search(db, cache, indexed):
    return PolicySearch(db, cache, LocalEmbedder())


async def test_only_the_version_valid_on_the_day_is_returned(search):
    for day, version, days in ((OLD, "2026.1", "30 days"), (NEW, "2026.2", "60 days")):
        hits = await search.search("time limit for reporting a duplicate charge", day)
        assert {h.version for h in hits if h.decides_cases} == {version}
        top = next(h for h in hits if h.clause_id == "4.1")
        assert days in top.body
    assert await search.search("time limit for claims", date(2020, 1, 1)) == [] or not any(
        h.decides_cases for h in await search.search("time limit for claims", date(2020, 1, 1))
    )


async def test_nonsense_returns_nothing(search):
    assert await search.search("best pasta recipe with tomato", NEW) == []


async def test_at_most_four_clauses(search):
    assert len(await search.search("duplicate payment refund order reviewer", NEW)) == 4


def test_every_clause_is_one_chunk():
    text = '---\nsource: x\nversion: "1"\nvalid_from: 2026-01-01\n---\n# T\n\n## 1.1 Head\nBody one.\n\n## 1.2 Two\nBody.'
    clauses = parse_policy(text)
    assert [(c.clause_id, c.heading, c.body) for c in clauses] == [
        ("1.1", "Head", "Body one."),
        ("1.2", "Two", "Body."),
    ]
    for bad in ("no front matter", "---\nsource: x\nversion: 1\nvalid_from: 2026-01-01\n---\nnothing"):
        with pytest.raises(ValueError):
            parse_policy(bad)


async def test_voyage_request_shape():
    seen = []

    def reply(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        seen.append((request.url.path, body))
        if request.url.path.endswith("rerank"):
            return httpx.Response(
                200,
                json={"data": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}]},
            )
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * DIMENSIONS}]})

    voyage = VoyageEmbedder("k", transport=httpx.MockTransport(reply))
    assert len((await voyage.embed(["q"], query=True))[0]) == DIMENSIONS
    assert await voyage.rerank("q", ["a", "b"]) == [0.2, 0.9]
    assert seen[0][1]["input_type"] == "query" and seen[0][1]["output_dimension"] == DIMENSIONS


async def test_provider_outage_is_reported(db, cache, indexed):
    voyage = VoyageEmbedder("k", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(SearchUnavailable):
        await PolicySearch(db, cache, voyage).search("anything new", NEW)
