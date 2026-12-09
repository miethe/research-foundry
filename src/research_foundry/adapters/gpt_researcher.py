"""GPT Researcher adapter — research discovery (spec §13.1).

Real mode is NOT implemented: :meth:`GPTResearcherAdapter.run` always returns
the degraded stub, whether or not the ``gpt_researcher`` package is importable.
GPT Researcher's output would never be the final Research Foundry report — it
is source discovery + draft input that still flows through the claim ledger.

The stub performs no network calls: it turns the research brief's questions
into deterministically-labeled ``source_candidates`` so the pipeline can
complete and is testable with no API keys. Real, keyless web discovery is the
Search Router's ``free_discovery`` (SearXNG) lane: ``rf search <query> --mode
free_discovery`` or ``rf swarm drive <run>`` (node_01M9B9R3HX5M0D5F2SPV52N7ES).
"""

from __future__ import annotations

from typing import Any

from ..ids import slugify, today_compact
from .base import AdapterResult, BaseAdapter, register


def _questions_from_request(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract a flat list of ``{id, question}`` from a request dict.

    Accepts either a full ``brief`` (with ``questions.primary``/``.secondary``)
    or a bare ``research_questions``/``questions`` list of strings or dicts.
    """

    brief = request.get("brief")
    if isinstance(brief, dict):
        q = brief.get("questions")
        if isinstance(q, dict):
            ordered: list[dict[str, Any]] = []
            for bucket in ("primary", "secondary"):
                for item in q.get(bucket) or []:
                    if isinstance(item, dict):
                        ordered.append(item)
                    elif item:
                        ordered.append({"question": str(item)})
            if ordered:
                return ordered

    raw = (
        request.get("research_questions")
        or request.get("questions")
        or []
    )
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(item)
        elif item:
            out.append({"question": str(item)})
    return out


#: Where real (web) discovery lives; printed whenever discovery is a stub.
#: ``rf swarm drive`` resumes off ``source_candidates.yaml``, so it only runs
#: SearXNG discovery for a planned run that ``rf swarm run`` has not touched.
REAL_DISCOVERY_HINT = (
    "for real web discovery use `rf search <query> --mode free_discovery` "
    "(then `rf ingest <url> --run <run> --fetch`), or `rf swarm drive <run>` on a "
    "freshly planned run (keyless SearXNG lane; drive skips discovery once "
    "source_candidates.yaml exists)"
)


class GPTResearcherAdapter(BaseAdapter):
    """Wraps GPT Researcher for broad source discovery."""

    id = "gpt_researcher"
    requires = ("gpt_researcher",)

    def run(self, request: dict[str, Any]) -> AdapterResult:
        # No real mode exists, installed package or not: always the stub.
        return self._degraded(request)

    def _degraded(self, request: dict[str, Any]) -> AdapterResult:
        questions = _questions_from_request(request)
        candidates: list[dict[str, Any]] = []
        for idx, q in enumerate(questions, start=1):
            text = str(q.get("question") or "").strip()
            qid = str(q.get("id") or f"q{idx}")
            if not text:
                continue
            slug = slugify(text)
            candidates.append(
                {
                    "candidate_id": f"cand_{today_compact()}_{slug}",
                    "title": f"Discovery target for: {text}",
                    "source_type": "other",
                    "locator": {"url": None, "file_path": None, "doi": None, "repo": None},
                    "discovered_for_question": qid,
                    "discovery_method": "degraded_stub",
                    "label": f"unverified_candidate_{idx}",
                    "notes": "Generated offline from brief question (no web scan).",
                }
            )
        notes = [
            "gpt_researcher stub (this adapter has no real mode): derived "
            "source_candidates from brief questions without network access",
            REAL_DISCOVERY_HINT,
        ]
        if not candidates:
            notes.append("no research questions in request; returned empty candidate set")
        return AdapterResult(
            adapter=self.id,
            degraded=True,
            source_candidates=candidates,
            notes=notes,
        )


register(GPTResearcherAdapter())

__all__ = ["GPTResearcherAdapter", "REAL_DISCOVERY_HINT"]
