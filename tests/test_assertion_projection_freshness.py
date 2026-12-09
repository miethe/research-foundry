"""The assertion search projection follows the ledger (node_01M9B9QPZEGK7FVMB9WTC6ZQ31).

Measured on a served instance: ``rf claim-map`` materialized new strict
assertions (ledger 7 -> 19) while ``/api/assertions/search`` kept returning 7,
because the derived projection was only rebuilt when its file was missing.
These tests build the projection first (as any earlier search does), then add
assertions through the normal stage-by-stage path and search again.
"""

from __future__ import annotations

import os
from pathlib import Path

from typer.testing import CliRunner

from research_foundry.auth_identity import AuthIdentity
from research_foundry.cli import app
from research_foundry.paths import FoundryPaths
from research_foundry.services import extraction, planning, source_cards
from research_foundry.services.assertion_catalog import AssertionCatalog
from research_foundry.yamlio import dump_yaml, load_yaml

_INTENT_ID = "intent_research_20261209_projection_freshness"
_IDENTITY = AuthIdentity("alice", "default", ("researcher",))
runner = CliRunner()


def _enable_ledger(paths: FoundryPaths) -> None:
    config = load_yaml(paths.foundry_yaml)
    config.setdefault("foundry", {})["assertion_ledger"] = {
        "ledger_write_enabled": True,
        "automated_reuse_enabled": False,
        "canonical_claims_enabled": False,
    }
    dump_yaml(config, paths.foundry_yaml)


def _staged_run(paths: FoundryPaths, tmp_path: Path, *, name: str, text: str) -> str:
    dump_yaml(
        {
            "id": _INTENT_ID,
            "title": "Projection freshness topic",
            "owner": "Tester",
            "status": "active",
            "type": "research",
            "objective": "Check the search projection follows the ledger.",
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
    document = tmp_path / f"{name}.txt"
    document.write_text(text, encoding="utf-8")
    source_cards.ingest_source(
        str(document),
        run_id=run_id,
        title=name,
        paths=paths,
        assertion_registry_workspace_id="default",
    )
    extraction.extract_run(run_id, paths=paths)
    return run_id


def _claim_map_cli(paths: FoundryPaths, run_id: str):
    prev = os.getcwd()
    os.chdir(paths.root)
    try:
        return runner.invoke(app, ["claim-map", run_id])
    finally:
        os.chdir(prev)


def _ledger_assertion_ids(paths: FoundryPaths) -> set[str]:
    return {
        p.stem
        for p in (paths.root / "assertion_ledger" / "workspaces").glob("*/assertions/*.yaml")
    }


def _search_ids(paths: FoundryPaths) -> set[str]:
    payload = AssertionCatalog(paths).search(identity=_IDENTITY, limit=100)
    assert payload["denial_reason"] is None, payload
    return {item["assertion_id"] for item in payload["items"]}


def test_search_reflects_assertions_added_after_projection_was_built(tmp_foundry, tmp_path):
    _enable_ledger(tmp_foundry)
    first = _staged_run(tmp_foundry, tmp_path, name="first", text="Latency dropped 30% with the new router.\n")
    assert _claim_map_cli(tmp_foundry, first).exit_code == 0
    before = _search_ids(tmp_foundry)  # builds the projection file
    assert before and before == _ledger_assertion_ids(tmp_foundry)

    second = _staged_run(
        tmp_foundry, tmp_path, name="second", text="Throughput rose 12% after the cache change.\n"
    )
    result = _claim_map_cli(tmp_foundry, second)
    assert result.exit_code == 0, result.output

    ledger = _ledger_assertion_ids(tmp_foundry)
    assert len(ledger) > len(before)
    assert _search_ids(tmp_foundry) == ledger


def test_read_only_path_sees_assertions_after_claim_map(tmp_foundry, tmp_path):
    """The non-rebuilding Knowledge read path must not serve a pre-claim-map projection."""

    _enable_ledger(tmp_foundry)
    first = _staged_run(tmp_foundry, tmp_path, name="first", text="Latency dropped 30% with the new router.\n")
    assert _claim_map_cli(tmp_foundry, first).exit_code == 0
    _search_ids(tmp_foundry)

    second = _staged_run(
        tmp_foundry, tmp_path, name="second", text="Throughput rose 12% after the cache change.\n"
    )
    assert _claim_map_cli(tmp_foundry, second).exit_code == 0

    payload = AssertionCatalog(tmp_foundry).search_read_only(identity=_IDENTITY, limit=100)
    assert {item["assertion_id"] for item in payload["items"]} == _ledger_assertion_ids(tmp_foundry)


def test_unchanged_ledger_does_not_rewrite_projection(tmp_foundry, tmp_path):
    _enable_ledger(tmp_foundry)
    run_id = _staged_run(tmp_foundry, tmp_path, name="first", text="Latency dropped 30% with the new router.\n")
    assert _claim_map_cli(tmp_foundry, run_id).exit_code == 0
    _search_ids(tmp_foundry)
    projection = AssertionCatalog(tmp_foundry).projection_path("default")
    stamp = projection.stat().st_mtime_ns

    _search_ids(tmp_foundry)
    _search_ids(tmp_foundry)

    assert projection.stat().st_mtime_ns == stamp


def test_pointer_replaced_in_place_marks_projection_stale(tmp_foundry, tmp_path):
    """Writers publish via temp file + os.replace; a same-name replace must register."""

    _enable_ledger(tmp_foundry)
    run_id = _staged_run(tmp_foundry, tmp_path, name="first", text="Latency dropped 30% with the new router.\n")
    assert _claim_map_cli(tmp_foundry, run_id).exit_code == 0
    catalog = AssertionCatalog(tmp_foundry)
    _search_ids(tmp_foundry)
    assert not catalog.is_stale("default")

    pointer = next((tmp_foundry.root / "assertion_ledger").rglob("published.yaml"))
    temp = pointer.with_name(".published.yaml.tmp")
    temp.write_text(pointer.read_text(), encoding="utf-8")
    os.replace(temp, pointer)

    assert catalog.is_stale("default")


def test_resumed_drive_refreshes_a_pre_fingerprint_projection(tmp_foundry, tmp_path):
    """A drive that skips materialization (receipt already good) still refreshes the projection."""

    import json

    from tests.test_swarm_drive import _normal_local_run

    from research_foundry.services.swarm_drive import drive_run

    run_id = _normal_local_run(tmp_foundry, tmp_path)
    drive_run(run_id, paths=tmp_foundry, providers={}, writeback=False)
    catalog = AssertionCatalog(tmp_foundry)
    projection_path = catalog.projection_path("default")
    projection = json.loads(projection_path.read_text())
    projection.pop("ledger_fingerprint")  # shape written before this fix
    projection["records"] = []
    projection_path.write_text(json.dumps(projection))

    state = drive_run(run_id, paths=tmp_foundry, providers={}, writeback=False)
    assert "assertion_materialization" in state.steps_skipped

    refreshed = json.loads(projection_path.read_text())
    assert refreshed.get("ledger_fingerprint")
    payload = catalog.search_read_only(identity=_IDENTITY, limit=100)
    assert {item["assertion_id"] for item in payload["items"]} == _ledger_assertion_ids(tmp_foundry)


def test_interrupted_materialization_does_not_trigger_a_rebuild(tmp_foundry, tmp_path):
    """Blobs written before the published pointer must stay invisible to a warm search."""

    from research_foundry.services.assertion_materialization import (
        AssertionMaterializer,
        MaterializationInterrupted,
    )
    from research_foundry.services.claim_mapping import build_claim_ledger

    _enable_ledger(tmp_foundry)
    first = _staged_run(tmp_foundry, tmp_path, name="first", text="Latency dropped 30% with the new router.\n")
    assert _claim_map_cli(tmp_foundry, first).exit_code == 0
    before = _search_ids(tmp_foundry)

    second = _staged_run(
        tmp_foundry, tmp_path, name="second", text="Throughput rose 12% after the cache change.\n"
    )
    build_claim_ledger(second, paths=tmp_foundry)
    assert _search_ids(tmp_foundry) == before  # warm, fresh projection (new edition seen)
    try:
        AssertionMaterializer(workspace_id="default", paths=tmp_foundry).materialize_run(
            second, _interrupt_before_publish=True
        )
    except MaterializationInterrupted:
        pass
    assert len(_ledger_assertion_ids(tmp_foundry)) > len(before)  # unpublished blob exists

    assert not AssertionCatalog(tmp_foundry).is_stale("default")
    assert _search_ids(tmp_foundry) == before
