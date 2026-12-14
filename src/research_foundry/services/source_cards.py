"""Source card ingestion (``rf ingest`` / ``rf source-card create``).

Turns a locator (local file path or URL) into a schema-valid ``source_card``
Markdown document under ``runs/<run>/sources/``. The default path is fully
deterministic and offline: URL fetching is opt-in (``fetch=True``), best-effort
with an 8s timeout, and any failure degrades to a locator-only card rather than
raising.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from ..config import FoundryConfig
from ..errors import NotFoundError, SchemaError
from ..frontmatter import dump_md
from ..ids import now_iso, source_card_id
from ..paths import FoundryPaths
from ..registry import SOURCE_INDEX, Registry
from ..schemas import SchemaRegistry
from ..yamlio import append_jsonl
from . import audit_service
from .assertion_workspace import resolve_or_deny
from .audit_service import AuditEvent
from .rights_triage import compute_capture_rights_summary, maybe_assess_substitutability
from .source_rank import derive_source_rank

_MAX_POINTS = 8
_SHORT_QUOTE = 280
_FETCH_TIMEOUT = 8
# A descriptive agent: some sites (en.wikipedia.org, measured 2026-12-09)
# answer the default "Python-urllib/x.y" agent with 403, which made their
# fetches come back as degraded cards (node_01M9B9R3HX5M0D5F2SPV52N7ES).
_FETCH_USER_AGENT = "research-foundry/0 (+https://github.com/miethe/research-foundry)"

# --- Provider-metadata ingest-boundary bounds (SMP-1.6, untrusted-input) ---
#
# `authors`/`doi`/`publisher`/`version` are externally controlled: they
# originate from search-router provider responses (or any other caller),
# never from RF itself. Bound and type-check them here, before they reach a
# card, rather than trusting shape/size implicitly -- this is the control
# that motivated escalating this milestone's gate to [security, validator].
_MAX_AUTHORS = 64
_MAX_AUTHOR_LEN = 300
_MAX_DOI_LEN = 128
_MAX_PUBLISHER_LEN = 300
_MAX_VERSION_LEN = 64


class ExtractionStatus(str, Enum):
    """Tri-state extraction fidelity for a source card's content.

    Explicit queryable replacement for the implicit ``degraded`` inference.
    ``full_text``: content was fully retrieved/read. ``partial``: content was
    partially recovered (e.g. a PDF extractor that returned some but not all
    text — no producer sets this yet at this layer; it is a pass-through seam
    for callers like the PDF-aware search-router path). ``locator_only``: no
    content was retrieved; only the locator is recorded.
    """

    full_text = "full_text"
    partial = "partial"
    locator_only = "locator_only"


@dataclass(frozen=True)
class IngestResult:
    """Outcome of ingesting one source into a run."""

    source_card_id: str
    path: Path
    source_type: str
    degraded: bool  # True if content could not be fetched/read
    # Queryable tri-state fidelity signal. Cards written before this field
    # existed have no `extraction_status` in their on-disk frontmatter;
    # consumers should treat that absence as implicit "partial"/"locator_only"
    # (no migration is performed for pre-existing cards).
    extraction_status: str = ExtractionStatus.locator_only.value


def _schema_registry(paths: FoundryPaths) -> SchemaRegistry | None:
    """Resolve a schema registry rooted at the injected workspace (or dist)."""

    if paths.schemas.exists():
        return SchemaRegistry(schemas_dir=paths.schemas)
    from ..paths import distribution_root

    dist = distribution_root() / "schemas"
    return SchemaRegistry(schemas_dir=dist) if dist.exists() else None


def _validate(obj: dict, schema_name: str, paths: FoundryPaths) -> None:
    """Validate ``obj`` vs its schema; raise SchemaError on failure (skip if absent)."""

    registry = _schema_registry(paths)
    if registry is None or not registry.has(schema_name):
        return
    result = registry.validate(obj, schema_name)
    if not result.ok:
        raise SchemaError(f"{schema_name} validation failed: " + "; ".join(result.errors))


def _is_url(locator: str) -> bool:
    parsed = urlparse(locator)
    return parsed.scheme in ("http", "https", "file")


def _split_paragraphs(text: str) -> list[str]:
    """Split text into non-empty paragraphs (blank-line separated)."""

    parts = re.split(r"\n\s*\n", text or "")
    return [p.strip() for p in parts if p.strip()]


# Exact (case-insensitive) nav-chrome / button-label phrases seen on
# chrome-heavy academic-paper page shapes (arxiv.org/abs, aclanthology.org).
# Deliberately a closed phrase list, not a generic short-line heuristic --
# a generic "short and no terminal punctuation" filter also matches
# legitimate short content (e.g. a key=value secret line), which is why
# this list exists instead (see node_01M1WWWPMDCB1X58WRBZWFR4DC and the
# regression it would otherwise cause in
# test_pdf_secret_scan_governance.py).
_BOILERPLATE_PHRASES = {
    "skip to main content",
    "arxiv home",
    "search",
    "submit",
    "donate",
    "log in",
    "sign in",
    "menu",
    "close",
    "home",
    "back to top",
    "press enter to search",
    # Compound arxiv.org/abs header lines (measured 2026-12-08 on two live
    # arXiv abstract pages, node_01M9B9PYEYDYP5F9NQ4TE9GHDR).
    "submit donate",
    "search arxiv",
    "press enter to search · advanced search",
    "advanced search",
}
_BREADCRUMB = re.compile(r"\s>\s")
_ARXIV_ID_LINE = re.compile(r"^arxiv:?\s*\d{4}\.\d{4,5}(v\d+)?(\s*\([\w.\-]+\))?$", re.I)
# arXiv <title> line ("[1908.10084] Sentence-BERT: ...") and the metadata
# header paragraph ("[Submitted on 27 Aug 2019] Title: ... Authors: ...").
_ARXIV_TITLE_LINE = re.compile(r"^\[\d{4}\.\d{4,5}(v\d+)?\]\s")
_ARXIV_SUBMITTED_LINE = re.compile(r"^\[submitted on [^\]]+\]", re.I)
_HAS_ALNUM = re.compile(r"[^\W_]")

# A labelled abstract on an academic landing page ("Abstract: ..." in one
# paragraph, or an "Abstract" heading paragraph followed by the text). The
# label needs its punctuation, so prose that merely starts with the word
# ("Abstract art is ...") is not an abstract.
_ABSTRACT_LABEL = re.compile(r"^abstract\s*[:.\-—]\s+", re.I)
_ABSTRACT_HEADING = re.compile(r"^abstract\s*[:.]?$", re.I)
# Sentence boundary: terminal punctuation, whitespace, then an upper-case
# letter / digit / opening bracket. Keeps "et al., 2018" and "e.g., X" intact
# because no boundary follows a comma.
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])")


def _is_boilerplate_shaped(paragraph: str) -> bool:
    """Nav chrome, breadcrumb, or arXiv-id-line paragraph rather than a real
    content paragraph. Chrome-heavy academic-paper page shapes (arxiv.org/abs,
    aclanthology.org) stack several of these ahead of the real Abstract
    paragraph; without filtering them out, ``_MAX_POINTS`` fills entirely
    with page furniture and the real content is never reached
    (node_01M1WWWPMDCB1X58WRBZWFR4DC).
    """

    flat = " ".join(paragraph.split())
    if flat.lower() in _BOILERPLATE_PHRASES:
        return True
    if not _HAS_ALNUM.search(flat):
        # Pure punctuation/markup residue, e.g. a stray "-->" left by tag stripping.
        return True
    if _BREADCRUMB.search(flat):
        return True
    if _ARXIV_TITLE_LINE.match(flat) or _ARXIV_SUBMITTED_LINE.match(flat):
        return True
    return bool(_ARXIV_ID_LINE.match(flat))


def _labelled_abstract(paragraphs: list[str]) -> str | None:
    """Return the text of a labelled abstract, or ``None``.

    Academic landing pages (arxiv.org/abs, aclanthology.org) carry the paper's
    claims in one labelled abstract surrounded by dozens of navigation, tool
    and citation-widget paragraphs. When such a label is present the abstract
    is the evidence; the label itself is dropped, the text is kept verbatim
    (whitespace-normalised).
    """

    for i, para in enumerate(paragraphs):
        flat = " ".join(para.split())
        if _ABSTRACT_HEADING.match(flat):
            if i + 1 < len(paragraphs):
                body = " ".join(paragraphs[i + 1].split())
                return body or None
            return None
        match = _ABSTRACT_LABEL.match(flat)
        if match and len(flat) > match.end():
            return flat[match.end():]
    return None


def _sentences(text: str) -> list[str]:
    """Split whitespace-normalised prose into verbatim sentences."""

    return [s.strip() for s in _SENTENCE_BOUNDARY.split(text) if s.strip()]


def _summary_of(paragraph: str, *, limit: int = 200) -> str:
    """One-line summary: first sentence (or truncated paragraph)."""

    flat = " ".join(paragraph.split())
    match = re.search(r"^(.+?[.!?])(\s|$)", flat)
    candidate = match.group(1) if match else flat
    return candidate[:limit].rstrip()


def _fetch_url(url: str) -> str | None:
    """Best-effort fetch of a URL's text; returns None on any failure/timeout."""

    try:
        import urllib.request

        request = urllib.request.Request(url, headers={"User-Agent": _FETCH_USER_AGENT})
        with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT) as resp:  # noqa: S310
            raw = resp.read()
        text = raw.decode("utf-8", errors="replace")
        # Strip HTML tags lightly so deterministic point extraction stays readable.
        if "<" in text and ">" in text:
            text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.I | re.S)
            text = re.sub(r"<[^>]+>", " ", text)
            # Decode entities (&middot;, &amp;, &nbsp;) so quotes are page text,
            # not markup residue.
            text = html.unescape(text)
        return text
    except Exception:  # noqa: BLE001  (offline / unreachable -> degraded, never raise)
        return None


def _read_local(path: Path) -> tuple[str | None, bool]:
    """Read a local file's text. PDFs with no extractor -> (None, degraded)."""

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        # No bundled PDF text extractor: record the locator and degrade.
        return None, True
    try:
        return path.read_text(encoding="utf-8", errors="replace"), False
    except Exception:  # noqa: BLE001
        try:
            data = path.read_bytes()
            return data.decode("utf-8", errors="replace"), False
        except Exception:  # noqa: BLE001
            return None, True


def _bounded_provider_str(value: Any, *, field: str, max_len: int) -> str | None:
    """Type-check + length-bound one externally-controlled provider string.

    ``None`` is a legitimate "not supplied" value and passes through
    unchanged. Any non-``None`` value that is not a ``str``, or a ``str``
    longer than *max_len*, is REJECTED -- raises :class:`SchemaError`
    (``ExitCode.SCHEMA``) rather than truncating or coercing, so a malformed
    or oversized provider string never silently reaches a card (SMP-1.6).
    """

    if value is None:
        return None
    if not isinstance(value, str):
        raise SchemaError(
            f"source.{field}: expected str or None, got {type(value).__name__}"
        )
    if len(value) > max_len:
        raise SchemaError(
            f"source.{field}: exceeds max length {max_len} (got {len(value)})"
        )
    return value


def _bounded_provider_authors(authors: Any) -> list[str]:
    """Type-check + bound an externally-controlled ``authors`` list.

    ``None`` degrades to ``[]`` (the pre-existing default shape). Anything
    else that is not a ``list`` of ``str`` within the count/length bounds is
    REJECTED (raises :class:`SchemaError`) -- see :func:`_bounded_provider_str`.
    """

    if authors is None:
        return []
    if not isinstance(authors, list):
        raise SchemaError(
            f"source.authors: expected list[str] or None, got {type(authors).__name__}"
        )
    if len(authors) > _MAX_AUTHORS:
        raise SchemaError(
            f"source.authors: exceeds max count {_MAX_AUTHORS} (got {len(authors)})"
        )
    validated: list[str] = []
    for i, name in enumerate(authors):
        if not isinstance(name, str):
            raise SchemaError(f"source.authors[{i}]: expected str, got {type(name).__name__}")
        if len(name) > _MAX_AUTHOR_LEN:
            raise SchemaError(
                f"source.authors[{i}]: exceeds max length {_MAX_AUTHOR_LEN} (got {len(name)})"
            )
        validated.append(name)
    return validated


def _build_points(content: str | None, *, degraded: bool) -> list[dict]:
    """Deterministically split content into up to 8 evidence points."""

    if degraded or not content:
        return [
            {
                "evidence_id": "ev_001",
                "locator": "para/0",
                "summary": "Content not retrieved; locator recorded for follow-up.",
                "quote": None,
                "supports_potential_claims": ["clm_pending"],
                "needs_content": True,
            }
        ]
    all_paragraphs = _split_paragraphs(content)
    abstract = _labelled_abstract(all_paragraphs)
    if abstract:
        # One point per abstract sentence, each with its verbatim sentence as
        # the quote (when short enough), so the paper's own claims can bind to
        # exact passages. Page furniture around the abstract is not evidence
        # (node_01M9B9PYEYDYP5F9NQ4TE9GHDR).
        sentence_points: list[dict] = []
        for i, sentence in enumerate(_sentences(abstract)[:_MAX_POINTS], start=1):
            sentence_points.append(
                {
                    "evidence_id": f"ev_{i:03d}",
                    "locator": f"abstract/sentence/{i}",
                    "summary": _summary_of(sentence),
                    "quote": sentence if len(sentence) <= _SHORT_QUOTE else None,
                    "supports_potential_claims": ["clm_pending"],
                }
            )
        if sentence_points:
            return sentence_points
    substantive = [p for p in all_paragraphs if not _is_boilerplate_shaped(p)]
    # Fall back to the unfiltered list if every paragraph looks like chrome
    # (e.g. a page that really is just nav links) so ingestion never yields
    # zero points outright.
    paragraphs = (substantive or all_paragraphs)[:_MAX_POINTS]
    if not paragraphs:
        paragraphs = [content.strip()[:_SHORT_QUOTE]] if content.strip() else []
    points: list[dict] = []
    for i, para in enumerate(paragraphs, start=1):
        quote = para if len(para) <= _SHORT_QUOTE else None
        points.append(
            {
                "evidence_id": f"ev_{i:03d}",
                "locator": f"para/{i}",
                "summary": _summary_of(para),
                "quote": quote,
                "supports_potential_claims": ["clm_pending"],
            }
        )
    return points


def ingest_source(
    locator: str,
    *,
    run_id: str,
    source_type: str = "other",
    sensitivity: str = "personal",
    title: str | None = None,
    created_by_agent: str = "rf_source_carder",
    fetch: bool = False,
    content: str | None = None,
    extra_limitations: list[str] | None = None,
    assertion_registry_workspace_id: str | None = None,
    paths: FoundryPaths | None = None,
    extraction_status: str | None = None,
    authors: list[str] | None = None,
    doi: str | None = None,
    publisher: str | None = None,
    version: str | None = None,
) -> IngestResult:
    """Ingest one source into ``runs/<run>/sources/`` as a source_card.

    Deterministic + offline by default. ``fetch=True`` attempts a best-effort URL
    fetch (8s timeout); any failure degrades to a locator-only card. Local files
    are read as text; PDFs without a text extractor are recorded by locator and
    flagged degraded.

    When ``content`` is supplied (e.g. markdown already extracted by a search-
    router provider) no fetch/read is attempted: the given text is used directly
    as the source content. An empty ``content`` string degrades to a locator-only
    card. Pass extractor provenance via ``created_by_agent``.

    ``extraction_status`` is an optional explicit override (one of
    ``ExtractionStatus``'s three values) for callers that already know the real
    tri-state fidelity of ``content`` (e.g. a PDF extractor reporting
    ``"partial"``). When omitted, it is derived from the existing
    ``degraded``/``content`` logic below (``"locator_only"`` when degraded,
    ``"full_text"`` otherwise). An unrecognized override value is logged to the
    run trace and ignored (falls back to the derived value) rather than raising
    — this stays fail-open like the rest of the module.

    ``authors``/``doi``/``publisher``/``version`` are optional structured
    provider metadata (e.g. from a bibliographic-capable search-router
    provider, or any other caller) that lands on ``source.authors``/
    ``source.locator.doi``/``source.publisher``/``source.version``
    respectively, replacing the previous hardcoded-empty shape. Because these
    strings are externally controlled, they are bounded (count/length) and
    type-checked BEFORE any file is written — an oversized or malformed value
    raises :class:`~research_foundry.errors.SchemaError` rather than reaching
    the card unchecked (SMP-1.6, untrusted-input control). ``trust.source_rank``
    is derived deterministically from ``source_type`` (see
    :func:`research_foundry.services.source_rank.derive_source_rank`); a
    ``source_type`` the derivation cannot classify stays ``"unknown"`` rather
    than being guessed.
    """

    # SMP-1.6: bound + type-check externally-controlled provider strings at
    # the ingest boundary, before ANY side effect (directory creation, file
    # write, registry upsert) below. A rejection here means nothing about
    # this call is ever persisted.
    validated_authors = _bounded_provider_authors(authors)
    validated_doi = _bounded_provider_str(doi, field="locator.doi", max_len=_MAX_DOI_LEN)
    validated_publisher = _bounded_provider_str(publisher, field="publisher", max_len=_MAX_PUBLISHER_LEN)
    validated_version = _bounded_provider_str(version, field="version", max_len=_MAX_VERSION_LEN)

    paths = paths or FoundryPaths.discover()
    run_paths = paths.run_paths(run_id)
    if not run_paths.run.exists():
        raise NotFoundError(f"run not found: {run_id} ({run_paths.run})")
    run_paths.sources.mkdir(parents=True, exist_ok=True)

    local_path = Path(locator)
    is_local_file = local_path.exists() and local_path.is_file()
    is_url = (not is_local_file) and _is_url(locator)

    degraded = False
    loc_url: str | None = None
    loc_file: str | None = None

    if content is not None:
        # Caller supplied content directly (e.g. extractor markdown) — no fetch.
        degraded = not content
        if _is_url(locator):
            loc_url = locator
        else:
            loc_file = locator
    elif is_local_file:
        loc_file = str(local_path)
        content, degraded = _read_local(local_path)
    elif is_url:
        loc_url = locator
        if fetch:
            content = _fetch_url(locator)
            degraded = content is None
        else:
            degraded = True  # offline default: locator-only
    else:
        # Unknown locator: record it as a file_path-shaped reference, degraded.
        loc_file = locator
        degraded = True

    derived_extraction_status = (
        ExtractionStatus.locator_only.value if (degraded or not content) else ExtractionStatus.full_text.value
    )
    eff_extraction_status = derived_extraction_status
    # Tracks whether eff_extraction_status is genuinely authoritative for the
    # registry write below: true when no override was supplied (the derived
    # value stands) or the supplied override was recognized. False only when
    # an override was supplied but unrecognized -- in that fail-open case
    # eff_extraction_status still gets the derived value for source-card
    # front matter (unchanged, existing behavior), but that value must NOT be
    # forwarded to the registry, or a caller's typo/garbage override would
    # silently promote as full-text (or locator-only) fidelity inside
    # edition_binding_sha256 -- worse than before, since previously a bad
    # override only ever reached source-card front matter, never the
    # provenance digest.
    extraction_status_is_authoritative = True
    if extraction_status is not None:
        try:
            eff_extraction_status = ExtractionStatus(extraction_status).value
        except ValueError:
            # Fail-open: unrecognized override -> fall back to the derived value.
            # This front-matter behavior is unchanged and out of scope here.
            eff_extraction_status = derived_extraction_status
            extraction_status_is_authoritative = False

    eff_title = title or (local_path.stem if is_local_file else None) or locator
    src_id = source_card_id(eff_title, locator)

    points = _build_points(content, degraded=degraded)

    # P4-1 (AC P4-A): computed once, before front_matter is assembled, so
    # both the rights_summary mirror and the P4-4 substitutability search
    # (which reads the mirror's clearance_status) are available for the SAME
    # call that creates this entity -- no separate backfill sweep needed for
    # either. See services/rights_triage.py.
    rights_summary = compute_capture_rights_summary()
    # P4-4 fix-cycle 1 (karen review): wire the substitutability search into
    # the real capture path. `query_terms` uses this source's own title --
    # the only topic/domain signal available at bare-ingest time (no raw
    # research-idea title is threaded through this call) -- and the corpus is
    # every other source_card already ingested into this same run.
    # `exclude_source_id=src_id` guards against a re-ingest of the same
    # locator matching itself once its own file exists in the corpus glob.
    substitutability = maybe_assess_substitutability(
        rights_summary,
        query_terms=[eff_title] if eff_title else [],
        corpus_paths=sorted(run_paths.sources.glob("*.md")),
        exclude_source_id=src_id,
    )

    # known_limitations: base (degraded marker) + any caller-supplied flags
    # (e.g. prompt-injection risk from extraction), deduped, existing first.
    known_limitations: list[str] = ["content_not_retrieved"] if degraded else []
    for lim in extra_limitations or []:
        if lim and lim not in known_limitations:
            known_limitations.append(lim)

    front_matter = {
        "schema_version": "0.1",
        "type": "source_card",
        "source_card_id": src_id,
        "created_at": now_iso(),
        "created_by_agent": created_by_agent,
        "sensitivity": sensitivity,
        "extraction_status": eff_extraction_status,
        "source": {
            "title": eff_title,
            "source_type": source_type,
            "locator": {
                "url": loc_url,
                "file_path": loc_file,
                "doi": validated_doi,
                "repo": None,
            },
            "authors": validated_authors,
            "publisher": validated_publisher,
            "published_at": None,
            "accessed_at": now_iso(),
            "version": validated_version,
        },
        "trust": {
            # SMP-1.3 / OQ-4: deterministic, pure function of source_type --
            # no model/network/clock. Stays "unknown" when source_type can't
            # be classified (see services/source_rank.py for the mapping and
            # its rationale) rather than ever being guessed.
            "source_rank": derive_source_rank(source_type),
            "reliability_notes": (
                "Content unavailable; locator recorded only."
                if degraded
                else "Ingested deterministically; not yet reliability-rated."
            ),
            "known_limitations": known_limitations,
            "conflicts_with": [],
        },
        "usage": {
            "allowed_for_public_output": sensitivity == "public",
            "allowed_for_work_output": sensitivity in ("public", "work_sensitive", "personal"),
            "allowed_for_personal_meatywiki": sensitivity != "client_sensitive",
            "citation_required": True,
            "quote_limit_notes": "Quote short excerpts only; cite the source.",
        },
        "extracted_points": points,
        # P4-1 (AC P4-A): a fail-closed rights_summary mirror is computed in
        # THIS same call -- no separate backfill sweep for newly-ingested
        # source cards. See services/rights_triage.py for why the mirror
        # lands all-"unknown" rather than the PRD's literal
        # "agent_triage_only" (link-before-assert requires a linked
        # rights_record, which does not exist at capture time).
        "rights_summary": rights_summary,
        # P4-4 fix-cycle 1 (karen review): the substitutability search result
        # (never null -- maybe_assess_substitutability always returns a
        # well-formed not_searched/substitute_found/no_substitute_found
        # block), computed above in the SAME call. Sibling of rights_summary,
        # the exact top-level key `rf rights inspect` reads first
        # (cli_commands.py).
        "substitutability": substitutability,
    }

    body = (
        f"# Source Card: {eff_title}\n\n"
        "## Summary\n\n"
        f"{'Content not retrieved.' if degraded else _summary_of(content or '')}\n\n"
        "## Key evidence\n\n"
        + "".join(f"- ({p['evidence_id']}) {p['summary']}\n" for p in points)
        + "\n## Limitations\n\n"
        + ("- Content could not be fetched/read.\n" if degraded else "- None recorded.\n")
        + "\n## Related source cards\n\n"
    )

    out_path = run_paths.sources / f"{src_id}.md"
    dump_md(front_matter, body, out_path)

    _validate(front_matter, "source_card", paths)

    Registry.open(SOURCE_INDEX, paths=paths).upsert(
        {
            "id": src_id,
            "run_id": run_id,
            "title": eff_title,
            "source_type": source_type,
            "sensitivity": sensitivity,
            "degraded": degraded,
            "extraction_status": eff_extraction_status,
            "path": str(out_path.relative_to(paths.root)),
        }
    )

    _trace(
        run_paths,
        stage="ingest",
        source_card_id=src_id,
        degraded=degraded,
        extraction_status=eff_extraction_status,
    )

    # Explicit opt-in seam: the default source-card flow remains run-local.
    # The registry never enables reuse or canonical-claim feature flags.
    ledger_writes_allowed = (
        FoundryConfig(paths=paths).assertion_ledger_capabilities().ledger_write_allowed
    )
    # P6 DI-1 F1: this is one of the call sites assertion_workspace.py's module
    # docstring names as required to call resolve_or_deny itself -- it must not
    # trust an already-checked caller (e.g. the CLI). A denied resolution
    # (None, absent, blank, or whitespace-only) performs zero ledger writes and
    # never raises; the source-card markdown above is written either way.
    workspace_resolution = resolve_or_deny(assertion_registry_workspace_id)
    if workspace_resolution.allowed and content is not None and not degraded and ledger_writes_allowed:
        from .assertion_registry import AssertionRegistry

        assert workspace_resolution.workspace_id is not None  # narrows for mypy; guaranteed by resolve_or_deny when allowed
        registry_usage: dict[str, Any] = dict(cast(dict[str, Any], front_matter["usage"]))
        registry = AssertionRegistry(workspace_id=workspace_resolution.workspace_id, paths=paths)
        # Segment the edition by each point's verbatim quote so a short exact
        # quote can bind via find_exact_passages() instead of only ever
        # matching the single whole-document passage the registry stored
        # before this fix (see docs/project_plans/SPIKEs/
        # assertion-ledger-backfill-mapping.md, defect 1b). Dedupe
        # whitespace-normalized duplicates: registry.ingest() rejects an
        # ambiguous passage selector list outright. Falls back to `None`
        # (whole-document passage) when no point carries a short-enough quote.
        seen_quotes: set[str] = set()
        quote_passages: list[str] = []
        for point in points:
            point_quote = point.get("quote")
            if isinstance(point_quote, str) and point_quote:
                normalized = " ".join(point_quote.split())
                if normalized not in seen_quotes:
                    seen_quotes.add(normalized)
                    quote_passages.append(point_quote)
        registry.ingest(
            src_id,
            content,
            media_type="text/html" if is_url else "text/plain",
            access_scope=sensitivity,
            allowed_use=registry_usage,
            retrieval_locator={"url": loc_url, "file_path": loc_file},
            passages=quote_passages or None,
            source_card_snapshot=registry.source_card_snapshot(src_id, front_matter),
            # eff_extraction_status is NOT always authoritative: when a caller
            # supplies an override this function does not recognize, it fails
            # open to the derived value for source-card front matter (existing
            # behavior, unchanged). That derived fallback is a guess about what
            # the caller meant, not a fact -- forwarding it here would let a
            # bad override reach edition_binding_sha256 as fabricated fidelity.
            # Only pass it through when nothing needed guessing: no override
            # was given (the derived value stands on its own), or the given
            # override was recognized.
            extraction_status=eff_extraction_status if extraction_status_is_authoritative else None,
        )
    elif workspace_resolution.allowed and content is not None and not degraded:
        _trace(run_paths, stage="ingest", assertion_ledger_write_disabled=True)

    # Audit: record artifact acceptance after file write + registry upsert (fail-open).
    audit_service.record_event(
        paths,
        AuditEvent(
            mutation_type="artifact_accepted",
            action="ingest_source",
            target_ref=src_id,
            result="success",
        ),
    )

    return IngestResult(
        source_card_id=src_id,
        path=out_path,
        source_type=source_type,
        degraded=degraded,
        extraction_status=eff_extraction_status,
    )


def create_source_card(**kwargs) -> IngestResult:
    """Thin alias to :func:`ingest_source` (``rf source-card create``)."""

    return ingest_source(**kwargs)


def list_source_cards(run_id: str, paths: FoundryPaths | None = None) -> list[Path]:
    """List source card Markdown files for a run (sorted, deterministic)."""

    paths = paths or FoundryPaths.discover()
    sources_dir = paths.run_paths(run_id).sources
    if not sources_dir.exists():
        return []
    return sorted(sources_dir.glob("*.md"))


def _trace(run_paths, **fields) -> None:
    """Append a best-effort run-trace record (never fail the stage)."""

    try:
        append_jsonl({"ts": now_iso(), **fields}, run_paths.run_trace)
    except Exception:  # noqa: BLE001
        pass


__all__ = [
    "ExtractionStatus",
    "IngestResult",
    "ingest_source",
    "create_source_card",
    "list_source_cards",
]
