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
