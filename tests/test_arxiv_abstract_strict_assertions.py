"""Strict assertions from arXiv abstract pages bind to the abstract, never to page chrome.

Regression for node_01M9B9PYEYDYP5F9NQ4TE9GHDR. Measured 2026-12-08 on a live
run: after ``rf ingest --fetch`` of arxiv.org/abs/1908.10084 and
arxiv.org/abs/2203.05794, ``rf extract`` + ``rf claim-map`` materialized 12
strict assertions, all 12 page furniture ("Submit Donate", "Search arXiv",
"-->", "arXiv:1908.10084 (cs)", the <title> line), while both abstracts
abstained with ``missing_exact_passage_quote`` (each abstract is one paragraph
longer than the short-quote limit).

The fixtures under ``tests/fixtures/arxiv_abs/`` are the stored page text of
those two pages as the fetcher produces it (tags stripped, entities decoded).
The test drives the real stage-by-stage chain offline: ingest -> extract ->
CLI ``claim-map`` (which materializes strict assertions).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from research_foundry.cli import app
from research_foundry.frontmatter import load_md
from research_foundry.paths import FoundryPaths
from research_foundry.services import extraction, planning, source_cards
from research_foundry.yamlio import dump_yaml, load_yaml

_FIXTURES = Path(__file__).parent / "fixtures" / "arxiv_abs"
_PAGES = ("1908.10084", "2203.05794")
_INTENT_ID = "intent_research_20261208_arxiv_abstract"
_CHROME = (
    "submit",
    "donate",
    "search arxiv",
    "press enter to search",
    "advanced search",
    "-->",
    "skip to main content",
    "log in",
)
runner = CliRunner()


def _page(arxiv_id: str) -> str:
    return (_FIXTURES / f"{arxiv_id}.txt").read_text(encoding="utf-8")


def _abstract_text(arxiv_id: str) -> str:
    for para in re.split(r"\n\s*\n", _page(arxiv_id)):
        flat = " ".join(para.split())
        if flat.lower().startswith("abstract:"):
            return flat[len("abstract:"):].strip()
    raise AssertionError(f"fixture {arxiv_id} has no abstract paragraph")


def _is_chrome(text: str) -> bool:
    flat = " ".join(text.split()).lower()
    if flat in _CHROME or not re.search(r"[^\W_]{2,}", flat):
        return True
    return bool(re.match(r"^(\[\d{4}\.\d{4,5}\]|arxiv:\d{4}\.\d{4,5}|\[submitted on)", flat))


def _enable_ledger(paths: FoundryPaths) -> None:
    config = load_yaml(paths.foundry_yaml)
    config.setdefault("foundry", {})["assertion_ledger"] = {
        "ledger_write_enabled": True,
        "automated_reuse_enabled": False,
        "canonical_claims_enabled": False,
    }
    dump_yaml(config, paths.foundry_yaml)


def _staged_run(paths: FoundryPaths) -> str:
    _enable_ledger(paths)
    dump_yaml(
        {
            "id": _INTENT_ID,
            "title": "Clustering methods for short sparse text",
            "owner": "Tester",
            "status": "active",
            "type": "research",
            "objective": "Check arXiv abstract pages yield abstract-bound strict assertions.",
            "governance": {
                "sensitivity": "personal",
                "key_profile_allowed": "personal",
                "requires_human_review": False,
                "allowed_writebacks": ["meatywiki_personal"],
            },
        },
        paths.intents_active / f"{_INTENT_ID}.yaml",
    )
    run_id = planning.plan_run(_INTENT_ID, profile="personal", paths=paths).run_id
    for arxiv_id in _PAGES:
        source_cards.ingest_source(
            f"https://arxiv.org/abs/{arxiv_id}",
            run_id=run_id,
            source_type="paper",
            content=_page(arxiv_id),
            paths=paths,
            assertion_registry_workspace_id="default",
        )
    extraction.extract_run(run_id, paths=paths)
    return run_id


def _assertion_texts(paths: FoundryPaths) -> list[str]:
    files = (paths.root / "assertion_ledger" / "workspaces").glob("*/assertions/*.yaml")
    return [str(load_yaml(p).get("assertion_text") or "") for p in files]


@pytest.mark.parametrize("arxiv_id", _PAGES)
def test_source_card_points_are_abstract_sentences(tmp_foundry: FoundryPaths, arxiv_id: str) -> None:
    run_id = "rf_run_arxiv_points_test"
    tmp_foundry.run_paths(run_id).run.mkdir(parents=True, exist_ok=True)
    result = source_cards.ingest_source(
        f"https://arxiv.org/abs/{arxiv_id}",
        run_id=run_id,
        content=_page(arxiv_id),
        paths=tmp_foundry,
    )
    meta, _body = load_md(result.path)
    points = meta["extracted_points"]
    abstract = _abstract_text(arxiv_id)

    assert points
    assert not [p for p in points if _is_chrome(str(p.get("summary") or ""))]
    quoted = [p["quote"] for p in points if p.get("quote")]
    assert quoted, "abstract sentences must carry exact quotes"
    for quote in quoted:
        assert quote in abstract  # verbatim sentence of the page's abstract


def test_stage_chain_materializes_only_abstract_assertions(tmp_foundry: FoundryPaths) -> None:
    run_id = _staged_run(tmp_foundry)
    prev = os.getcwd()
    os.chdir(tmp_foundry.root)
    try:
        result = runner.invoke(app, ["claim-map", run_id])
    finally:
        os.chdir(prev)
    assert result.exit_code == 0, result.output

    texts = _assertion_texts(tmp_foundry)
    abstracts = {arxiv_id: _abstract_text(arxiv_id) for arxiv_id in _PAGES}

    assert texts, "the abstracts' claims must materialize as strict assertions"
    assert not [t for t in texts if _is_chrome(t)], "0 chrome/nav assertions"
    for text in texts:
        assert any(text in abstract for abstract in abstracts.values())
    for arxiv_id, abstract in abstracts.items():
        assert any(text in abstract for text in texts), f"no assertion from {arxiv_id}"

    receipt = load_yaml(tmp_foundry.run_paths(run_id).writebacks / "assertion_materialization.yaml")
    assert receipt["materialized_count"] == len(texts)


def test_fetch_decodes_html_entities(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self) -> bytes:
            return b"<p>Press Enter to search &middot; Advanced search</p><p>A &amp; B.</p>"

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp())
    text = source_cards._fetch_url("https://example.invalid/page")
    assert text is not None
    assert "&middot;" not in text and "&amp;" not in text
    assert "A & B." in text


def test_prose_starting_with_the_word_abstract_is_not_anchored(tmp_foundry: FoundryPaths) -> None:
    """Only a punctuated label anchors the abstract path; other pages keep every paragraph."""

    run_id = "rf_run_abstract_word_test"
    tmp_foundry.run_paths(run_id).run.mkdir(parents=True, exist_ok=True)
    content = (
        "Abstract art is a style that does not try to show objects as they look.\n\n"
        "Second paragraph about galleries.\n\n"
        "Third paragraph about collectors."
    )
    result = source_cards.ingest_source(
        "https://example.invalid/art", run_id=run_id, content=content, paths=tmp_foundry
    )
    meta, _body = load_md(result.path)
    locators = [p["locator"] for p in meta["extracted_points"]]
    assert locators == ["para/1", "para/2", "para/3"]


def test_short_key_value_line_is_not_dropped_as_chrome() -> None:
    assert source_cards._is_boilerplate_shaped("k=1") is False
    assert source_cards._is_boilerplate_shaped("-->") is True
