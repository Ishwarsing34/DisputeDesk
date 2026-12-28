"""Load policy files: one chunk per numbered clause, with its version and validity dates."""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from api.db.core import Database
from api.rag.embeddings import Embedder

POLICY_DIR = Path(__file__).resolve().parents[2] / "data" / "policy"


@dataclass(frozen=True)
class Clause:
    source: str
    source_url: str | None
    clause_id: str
    version: str
    heading: str
    body: str
    valid_from: date
    valid_to: date | None

    @property
    def text(self) -> str:
        return f"{self.heading}\n{self.body}"


def parse_policy(text: str) -> list[Clause]:
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if match is None:
        raise ValueError("policy file needs a front matter block")
    meta = {
        key.strip(): value.strip().strip('"')
        for key, value in (line.split(":", 1) for line in match[1].splitlines())
    }
    clauses = []
    for part in re.split(r"^## ", match[2], flags=re.M)[1:]:
        title, _, body = part.partition("\n")
        clause_id, _, heading = title.partition(" ")
        url = re.match(r"url: (\S+)\n", body)
        clauses.append(
            Clause(
                source=meta["source"],
                source_url=url[1] if url else None,
                clause_id=clause_id,
                version=meta["version"],
                heading=heading.strip(),
                body=body[url.end() :].strip() if url else body.strip(),
                valid_from=date.fromisoformat(meta["valid_from"]),
                valid_to=date.fromisoformat(meta["valid_to"]) if "valid_to" in meta else None,
            )
        )
    if not clauses:
        raise ValueError("policy file has no clauses")
    return clauses


def load_policy_files(folder: Path = POLICY_DIR) -> list[Clause]:
    return [
        clause
        for path in sorted(folder.glob("*.md"))
        for clause in parse_policy(path.read_text(encoding="utf-8"))
    ]


async def ingest(db: Database, embedder: Embedder, clauses: list[Clause] | None = None) -> int:
    """Replace the index in one transaction, so a search never sees half a policy."""
    clauses = clauses if clauses is not None else load_policy_files()
    vectors = await embedder.embed([c.text for c in clauses])
    async with db.service() as conn:
        await conn.execute("DELETE FROM app.policy_chunks")
        async with conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO app.policy_chunks (source, source_url, clause_id, version, heading, body, "
                "valid_from, valid_to, embedding, embedding_model) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::public.vector, %s)",
                [
                    (c.source, c.source_url, c.clause_id, c.version, c.heading, c.body,
                     c.valid_from, c.valid_to, str(v), embedder.name)
                    for c, v in zip(clauses, vectors, strict=True)
                ],
            )  # fmt: skip
    return len(clauses)
