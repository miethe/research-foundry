"""Discovery-route honesty (node_01M9B9R3HX5M0D5F2SPV52N7ES).

Measured on a served node: ``rf swarm run --adapters gpt_researcher`` returned
one ``degraded_stub`` candidate ("no web scan") while the keyless SearXNG lane
(``rf search --mode free_discovery`` / ``rf swarm drive``) returned real URLs,
and ``rf ingest --fetch`` of an en.wikipedia.org page came back degraded
because Wikipedia answers the default ``Python-urllib`` User-Agent with 403.
"""

from __future__ import annotations

import io
import re
import urllib.request

import pytest

from tests.test_swarm_drive import _invoke, _planned_run

from research_foundry.adapters.gpt_researcher import GPTResearcherAdapter
from research_foundry.services import source_cards

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_url_sends_a_descriptive_user_agent(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["ua"] = req.get_header("User-agent") if isinstance(req, urllib.request.Request) else None
        return _Resp(b"<p>Cluster analysis groups objects.</p>")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    text = source_cards._fetch_url("https://en.wikipedia.org/wiki/Cluster_analysis")

    assert text is not None and "Cluster analysis" in text
    assert seen["ua"], "fetch must not fall back to the default Python-urllib agent"
    assert not seen["ua"].lower().startswith("python-urllib")
    assert "research-foundry" in seen["ua"].lower()


def test_gpt_researcher_stub_names_the_real_discovery_route():
    result = GPTResearcherAdapter().run({"research_questions": ["what clusters short text?"]})

    assert result.degraded
    notes = " ".join(result.notes)
    assert "rf search" in notes and "free_discovery" in notes
    assert "rf swarm drive" in notes


def test_cli_swarm_run_all_degraded_points_at_real_discovery(tmp_foundry):
    run_id = _planned_run(tmp_foundry)

    out = _invoke(["swarm", "run", run_id, "--adapters", "gpt_researcher", "--execute"], tmp_foundry.root)

    assert out.exit_code == 0, out.output
    plain = _ANSI.sub("", out.output)
    assert "no adapter performed a web scan" in plain
    assert "rf search" in plain and "rf swarm drive" in plain


def _patch_adapter_result(monkeypatch, *, degraded: bool, url: str | None, method: str | None = None):
    from research_foundry.adapters.base import AdapterResult

    def fake_run(self, request):
        return AdapterResult(
            adapter=self.id,
            degraded=degraded,
            source_candidates=[
                {
                    "candidate_id": "cand_x",
                    "title": "x",
                    "source_type": "other",
                    "locator": {"url": url, "file_path": None, "doi": None, "repo": None},
                    "discovery_method": method,
                }
            ],
            notes=[],
        )

    monkeypatch.setattr(GPTResearcherAdapter, "run", fake_run)


def test_hint_is_judged_by_candidate_urls_not_the_degraded_flag(tmp_foundry, monkeypatch):
    """A non-degraded adapter that found no URL (e.g. a critique adapter) still gets the hint."""

    run_id = _planned_run(tmp_foundry)
    _patch_adapter_result(monkeypatch, degraded=False, url=None)

    out = _invoke(["swarm", "run", run_id, "--adapters", "gpt_researcher", "--execute"], tmp_foundry.root)

    assert out.exit_code == 0, out.output
    assert "no adapter performed a web scan" in _ANSI.sub("", out.output)


def test_no_hint_when_a_candidate_was_web_discovered(tmp_foundry, monkeypatch):
    run_id = _planned_run(tmp_foundry)
    _patch_adapter_result(monkeypatch, degraded=False, url="https://example.org/paper", method="web_search")

    out = _invoke(["swarm", "run", run_id, "--adapters", "gpt_researcher", "--execute"], tmp_foundry.root)

    assert out.exit_code == 0, out.output
    assert "no adapter performed a web scan" not in _ANSI.sub("", out.output)


def test_hint_warns_that_drive_skips_discovery_after_swarm_run():
    from research_foundry.adapters.gpt_researcher import REAL_DISCOVERY_HINT

    assert "source_candidates.yaml" in REAL_DISCOVERY_HINT
    assert "rf ingest" in REAL_DISCOVERY_HINT


def test_installed_package_notes_do_not_claim_unavailable(monkeypatch):
    monkeypatch.setattr(GPTResearcherAdapter, "available", lambda self: True)
    notes = " ".join(GPTResearcherAdapter().run({"research_questions": ["q?"]}).notes)

    assert "unavailable" not in notes
    assert "no real mode" in notes


@pytest.mark.parametrize("method", [None, "degraded_stub"])
def test_hint_when_a_url_has_no_web_provenance(tmp_foundry, monkeypatch, method):
    """A URL without web-discovery provenance does not prove a web scan happened."""

    run_id = _planned_run(tmp_foundry)
    _patch_adapter_result(monkeypatch, degraded=False, url="https://example.org/paper", method=method)

    out = _invoke(["swarm", "run", run_id, "--adapters", "gpt_researcher", "--execute"], tmp_foundry.root)

    assert out.exit_code == 0, out.output
    assert "no adapter performed a web scan" in _ANSI.sub("", out.output)
