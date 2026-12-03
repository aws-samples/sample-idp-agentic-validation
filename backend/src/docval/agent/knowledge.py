# SPDX-License-Identifier: Apache-2.0
"""Knowledge about the document types: catalog descriptions and the uploaded samples.

- `LocalCatalogKnowledge`: token overlap over the catalog (CLI, eval, tests and fallback).
- `BedrockKnowledgeBase`: Bedrock Knowledge Base (S3 Vectors) fed with the samples of each type.
  Each sample has a `.metadata.json` with `documentType` and `kind`, so retrieval can be
  filtered by type.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from docval.catalog import Catalog, DocumentType
from docval.fastgate.text import tokenize


@dataclass(frozen=True)
class Passage:
    source: str
    text: str
    score: float
    document_type: str | None = None


class KnowledgeProvider(Protocol):
    def search(
        self, query: str, limit: int = 3, document_type: str | None = None
    ) -> list[Passage]: ...


def type_passage(t: DocumentType, lang: str = "es") -> str:
    alts = (
        f" Also accepted in this slot: {', '.join(t.accepted_alternatives)}."
        if (t.accepted_alternatives)
        else ""
    )
    fields = (
        " Fields to extract: "
        + "; ".join(f"{f.name} ({f.type}): {f.description}" for f in t.extraction_fields)
        + "."
        if t.extraction_fields
        else ""
    )
    return (
        f"[{t.id}] {t.labels.get(lang)}. {t.description.get(lang)} "
        f"Indicators: {'; '.join(t.indicators)}.{alts}{fields}"
    )


class LocalCatalogKnowledge:
    """Token overlap over the catalog (enough for up to ~50 types)."""

    def __init__(self, catalog: Catalog, lang: str = "es"):
        self._passages = [(t.id, type_passage(t, lang)) for t in catalog.types]
        self._tokens = [set(tokenize(text)) for _, text in self._passages]

    def search(self, query: str, limit: int = 3, document_type: str | None = None) -> list[Passage]:
        q = set(tokenize(query))
        if not q:
            return []
        scored = [
            Passage(src, text, len(q & toks) / len(q), src)
            for (src, text), toks in zip(self._passages, self._tokens, strict=True)
            if document_type is None or src == document_type
        ]
        return sorted((p for p in scored if p.score > 0), key=lambda p: -p.score)[:limit]


MAX_PASSAGE_CHARS = 4000


class BedrockKnowledgeBase:
    """Bedrock Knowledge Bases `Retrieve`, optionally filtered by the sample's `documentType`."""

    def __init__(self, client: Any, knowledge_base_id: str):
        self._client = client  # boto3 "bedrock-agent-runtime"
        self._kb = knowledge_base_id

    def search(self, query: str, limit: int = 3, document_type: str | None = None) -> list[Passage]:
        vector: dict[str, Any] = {"numberOfResults": limit}
        if document_type:
            vector["filter"] = {"equals": {"key": "documentType", "value": document_type}}
        resp = self._client.retrieve(
            knowledgeBaseId=self._kb,
            retrievalQuery={"text": query[:1000]},
            retrievalConfiguration={"vectorSearchConfiguration": vector},
        )
        out = []
        for r in resp.get("retrievalResults", []):
            loc = r.get("location", {})
            src = (loc.get("s3Location") or {}).get("uri", loc.get("type", "kb"))
            meta = r.get("metadata") or {}
            found = meta.get("documentType")
            if document_type and found is not None and found != document_type:
                continue  # defence in depth over the server-side filter (T009)
            out.append(
                Passage(
                    src,
                    r["content"]["text"][:MAX_PASSAGE_CHARS],
                    float(r.get("score", 0.0)),
                    found,
                )
            )
        return out


class FallbackKnowledge:
    """Bedrock KB first; the catalog if the KB fails or has no samples yet."""

    def __init__(self, primary: KnowledgeProvider, fallback: KnowledgeProvider):
        self.primary, self.fallback = primary, fallback

    def search(self, query: str, limit: int = 3, document_type: str | None = None) -> list[Passage]:
        try:
            hits = self.primary.search(query, limit, document_type)
        except Exception:  # KB not ready or throttled: the catalog still describes every type
            hits = []
        return hits or self.fallback.search(query, limit, document_type)
