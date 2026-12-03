# SPDX-License-Identifier: Apache-2.0
"""Strands agent (Claude on Bedrock) that observes, classifies and extracts one document.

Tools: get_page_text, get_page_image and search_document_types (Knowledge Base).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from docval.agent.document import DocumentContext
from docval.agent.knowledge import KnowledgeProvider
from docval.agent.prompt import PROMPT_VERSION, sanitize_page_text, system_prompt, user_message
from docval.agent.schema import AgentAssessment, assessment_model, normalize, slot_fields
from docval.catalog import Catalog


@dataclass
class AssessmentRun:
    assessment: AgentAssessment
    model_id: str
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    tool_calls: dict[str, int] = field(default_factory=dict)
    latency_ms: float = 0.0


class Assessor(Protocol):
    model_id: str

    def assess(self, ctx: DocumentContext, expected_type: str) -> AssessmentRun: ...


def initial_pages(ctx: DocumentContext, max_pages: int, max_chars: int) -> list[tuple[int, str]]:
    """First pages with content (blank pages are not sent), capped in characters."""
    out, used = [], 0
    blank = set(ctx.gate.blank_pages)
    for n in range(1, ctx.page_count + 1):
        if n in blank:
            continue
        if len(out) >= max_pages or used >= max_chars:
            break
        text = ctx.page_text(n)[: max(0, max_chars - used)]
        out.append((n, text))
        used += len(text)
    return out


class StrandsAssessor:
    def __init__(
        self,
        *,
        model_id: str,
        catalog: Catalog,
        knowledge: KnowledgeProvider,
        lang: str = "es",
        boto_session: Any = None,
        region: str = "us-east-1",
        max_initial_pages: int = 3,
        max_initial_chars: int = 9000,
        max_tokens: int = 4000,
        temperature: float | None = None,
    ):
        self.model_id = model_id
        self.catalog = catalog
        self.knowledge = knowledge
        self.lang = lang
        self._session = boto_session
        self._region = region
        self._max_pages = max_initial_pages
        self._max_chars = max_initial_chars
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._system = system_prompt(catalog, lang)

    def fingerprint(self, expected_type: str) -> str:
        """What defines the observation besides the PDF: prompt, schema and model."""
        schema = assessment_model(self.catalog, expected_type).model_json_schema()
        raw = json.dumps([self._system, schema, PROMPT_VERSION, self.model_id], sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _tools(self, ctx: DocumentContext, counter: dict[str, int]) -> list:
        from strands import tool

        def count(name: str) -> None:
            counter[name] = counter.get(name, 0) + 1

        @tool
        def get_page_text(page: int) -> str:
            """Returns the text (native or OCR) of one page of the document.

            Args:
                page: page number, starting at 1
            """
            count("get_page_text")
            if not 1 <= page <= ctx.page_count:
                return f"Page {page} does not exist (the document has {ctx.page_count})."
            text = sanitize_page_text(ctx.page_text(page)) or "(no text)"
            return f'<page number="{page}">\n{text}\n</page>'

        @tool
        def get_page_image(page: int) -> dict:
            """Returns the image of one page (useful for photos, IDs and screenshots).

            Args:
                page: page number, starting at 1
            """
            count("get_page_image")
            if not 1 <= page <= ctx.page_count:
                return {"status": "error", "content": [{"text": f"Page {page} does not exist."}]}
            data = ctx.page_image_jpeg(page)
            return {
                "status": "success",
                "content": [{"image": {"format": "jpeg", "source": {"bytes": data}}}],
            }

        @tool
        def search_document_types(query: str, document_type: str | None = None) -> str:
            """Searches descriptions and real samples of the document types.

            Args:
                query: what to look for, e.g. "auditor opinion signature" or "session attendees"
                document_type: optional catalog id to search only the samples of that type
            """
            count("search_document_types")
            hits = self.knowledge.search(query, limit=3, document_type=document_type)
            return "\n\n".join(f"[{h.document_type or '?'}] {h.text}" for h in hits) or (
                "No results."
            )

        return [get_page_text, get_page_image, search_document_types]

    def assess(self, ctx: DocumentContext, expected_type: str) -> AssessmentRun:
        from strands import Agent
        from strands.models import BedrockModel
        from strands.models.model import CacheConfig
        from strands.tools.executors import SequentialToolExecutor

        t = self.catalog.get(expected_type)
        pages = initial_pages(ctx, self._max_pages, self._max_chars)
        send_image = ctx.is_image_page(1)
        text = user_message(
            expected_type=expected_type,
            expected_label=t.labels.get(self.lang),
            slot_accepts=sorted(self.catalog.slot_accepts(expected_type)),
            fields=slot_fields(self.catalog, expected_type),
            page_count=ctx.page_count,
            pages_text=pages,
            blank_pages=ctx.gate.blank_pages,
            has_image=send_image,
        )
        content: list[dict] = [{"text": text}]
        if send_image:
            content.append(
                {"image": {"format": "jpeg", "source": {"bytes": ctx.page_image_jpeg(1)}}}
            )
        counter: dict[str, int] = {}
        extra: dict[str, Any] = {}
        if self._temperature is not None:
            extra["temperature"] = self._temperature
        model = BedrockModel(
            model_id=self.model_id,
            boto_session=self._session,
            region_name=None if self._session else self._region,
            max_tokens=self._max_tokens,
            # The system prompt and the tools are the same for every document: cache them
            cache_config=CacheConfig(strategy="auto", system_prompt_ttl=True, tools_ttl=True),
            **extra,
        )
        agent = Agent(
            model=model,
            system_prompt=self._system,
            tools=self._tools(ctx, counter),
            structured_output_model=assessment_model(self.catalog, expected_type),
            tool_executor=SequentialToolExecutor(),  # pdfium is not thread-safe
            callback_handler=None,
        )
        started = time.perf_counter()
        result = agent([{"role": "user", "content": content}])
        usage = result.metrics.accumulated_usage
        if not isinstance(result.structured_output, AgentAssessment):
            raise RuntimeError("the agent did not return the expected structured output")
        return AssessmentRun(
            assessment=normalize(result.structured_output),
            model_id=self.model_id,
            prompt_version=PROMPT_VERSION,
            input_tokens=int(usage.get("inputTokens", 0)),
            output_tokens=int(usage.get("outputTokens", 0)),
            cache_read_tokens=int(usage.get("cacheReadInputTokens", 0) or 0),
            cache_write_tokens=int(usage.get("cacheWriteInputTokens", 0) or 0),
            tool_calls=counter,
            latency_ms=(time.perf_counter() - started) * 1000,
        )


def run_to_dict(run: AssessmentRun) -> dict[str, Any]:
    return dataclasses.asdict(run) | {"assessment": run.assessment.model_dump(mode="json")}


def run_from_dict(raw: dict[str, Any]) -> AssessmentRun:
    raw = dict(raw)
    raw["assessment"] = AgentAssessment.model_validate(raw["assessment"])
    return AssessmentRun(**raw)


class StoredAssessor:
    """Returns an observation already made (when screening at upload) instead of calling the
    model again. If it is from another prompt version or model, it uses `fallback`."""

    def __init__(self, run: AssessmentRun, fallback: Assessor | None = None):
        self._run, self._fallback = run, fallback
        self.model_id = run.model_id
        self.used_stored = False

    def assess(self, ctx: DocumentContext, expected_type: str) -> AssessmentRun:
        fallback_model = getattr(self._fallback, "model_id", self._run.model_id)
        if self._run.prompt_version != PROMPT_VERSION or self._run.model_id != fallback_model:
            if self._fallback is None:
                raise ValueError("observation from another prompt version or model")
            return self._fallback.assess(ctx, expected_type)
        self.used_stored = True
        # tokens are reported as zero: they were counted when the observation was made
        return AssessmentRun(
            self._run.assessment,
            self._run.model_id,
            self._run.prompt_version,
            tool_calls={"reused_observation": 1},
        )


class CachedAssessor:
    """Caches what the agent OBSERVES (not the decision) by hash(PDF + slot + prompt + schema +
    model). Changing the decision rules does not mean paying the model again (eval and CI)."""

    def __init__(self, inner: StrandsAssessor, cache_dir: str | Path):
        self.inner = inner
        self.model_id = inner.model_id
        self._dir = Path(cache_dir)
        self.hits = 0

    def _key(self, ctx: DocumentContext, expected_type: str) -> str:
        parts = [hashlib.sha256(ctx.data).hexdigest(), expected_type]
        parts.append(self.inner.fingerprint(expected_type))
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def assess(self, ctx: DocumentContext, expected_type: str) -> AssessmentRun:
        path = self._dir / f"{self._key(ctx, expected_type)}.json"
        if path.exists():
            self.hits += 1
            return run_from_dict(json.loads(path.read_text("utf-8")))
        run = self.inner.assess(ctx, expected_type)
        self._dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(run_to_dict(run), ensure_ascii=False), "utf-8")
        return run


class FakeAssessor:
    """Deterministic assessor for tests, the CLI demo (`--fake-agent`) and local runs.

    It reads the text and uses the catalog indicators to guess the type. Not an AI.
    """

    model_id = "fake"

    def __init__(self, catalog: Catalog, assessment: AgentAssessment | None = None):
        self.catalog = catalog
        self.fixed = assessment

    def assess(self, ctx: DocumentContext, expected_type: str) -> AssessmentRun:
        if self.fixed is not None:
            return AssessmentRun(self.fixed, self.model_id, PROMPT_VERSION)
        from docval.fastgate.text import tokenize

        text = " ".join(ctx.page_text(n) for n in range(1, ctx.page_count + 1))
        tokens = set(tokenize(text))
        best, best_score = "OTHER", 0.0
        for t in self.catalog.types:
            words = set(tokenize(" ".join([*t.indicators, t.labels.es, t.labels.en])))
            score = len(words & tokens) / len(words) if words else 0.0
            if score > best_score:
                best, best_score = t.id, score
        summary = text[:200].strip()
        a = AgentAssessment(
            is_document=bool(tokens),
            detected_type=best,
            type_confidence=round(min(1.0, 0.4 + best_score), 2),
            type_evidence=[f"indicator overlap {best_score:.0%}"],
            summary=summary,
        )
        return AssessmentRun(a, self.model_id, PROMPT_VERSION)
