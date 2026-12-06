"""Strict assertions from the stage-by-stage path (``rf ingest`` → ``rf extract`` → ``rf claim-map``).

Before this seam only ``swarm_drive.drive_run`` materialized strict
assertions (#74); runs assembled stage by stage produced none. These tests
drive the real CLI ``claim-map`` command against an isolated workspace.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from research_foundry.cli import app
from research_foundry.paths import FoundryPaths
from research_foundry.services import extraction, planning, source_cards
from research_foundry.services.assertion_stage import materialize_after_claim_map
from research_foundry.yamlio import dump_yaml, load_yaml

_INTENT_ID = "intent_research_20261206_assertion_stage"
runner = CliRunner()


def _enable_ledger(paths: FoundryPaths, enabled: bool) -> None:
    config = load_yaml(paths.foundry_yaml)
    config.setdefault("foundry", {})["assertion_ledger"] = {
        "ledger_write_enabled": enabled,
        "automated_reuse_enabled": False,
        "canonical_claims_enabled": False,
    }
    dump_yaml(config, paths.foundry_yaml)


def _staged_run(paths: FoundryPaths, tmp_path: Path, *, enabled: bool = True) -> str:
    _enable_ledger(paths, enabled)
    dump_yaml(
        {
            "id": _INTENT_ID,
            "title": "Assertion stage topic",
            "owner": "Tester",
            "status": "active",
            "type": "research",
            "objective": "Check stage-by-stage strict assertions.",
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
    document = tmp_path / "stage-source.txt"
    document.write_text("Latency dropped 30% with the new router.\n", encoding="utf-8")
    # Same call ``rf ingest`` makes: forward-writes the edition under "default".
    source_cards.ingest_source(
        str(document),
        run_id=run_id,
        title="Router evidence",
        paths=paths,
        assertion_registry_workspace_id="default" if enabled else None,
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


def _assertions(paths: FoundryPaths) -> list[Path]:
    return list((paths.root / "assertion_ledger" / "workspaces").glob("*/assertions/*.yaml"))


def test_cli_claim_map_produces_strict_assertions(tmp_foundry, tmp_path):
    run_id = _staged_run(tmp_foundry, tmp_path)
    assert not _assertions(tmp_foundry)

    result = _claim_map_cli(tmp_foundry, run_id)

    assert result.exit_code == 0, result.output
    assert "strict assertions" in result.output
    receipt = load_yaml(tmp_foundry.run_paths(run_id).writebacks / "assertion_materialization.yaml")
    assert receipt["trigger"] == "claim_map_stage"
    assert receipt["materialized_count"] > 0
    assert _assertions(tmp_foundry)
    claims = load_yaml(tmp_foundry.run_paths(run_id).claim_ledger)["claims"]
    assert any(c.get("persistent_references", {}).get("source_assertion_id") for c in claims)


def test_cli_claim_map_replay_is_idempotent(tmp_foundry, tmp_path):
    run_id = _staged_run(tmp_foundry, tmp_path)
    assert _claim_map_cli(tmp_foundry, run_id).exit_code == 0
    first = sorted(p.name for p in _assertions(tmp_foundry))
    assert _claim_map_cli(tmp_foundry, run_id).exit_code == 0
    assert sorted(p.name for p in _assertions(tmp_foundry)) == first


def test_disabled_ledger_writes_nothing(tmp_foundry, tmp_path, monkeypatch):
    from research_foundry.services.assertion_materialization import AssertionMaterializer

    run_id = _staged_run(tmp_foundry, tmp_path, enabled=False)

    def forbidden(*args, **kwargs):
        pytest.fail("disabled ledger must not call the materializer")

    monkeypatch.setattr(AssertionMaterializer, "materialize_run", forbidden)
    result = _claim_map_cli(tmp_foundry, run_id)

    assert result.exit_code == 0, result.output
    assert "strict assertions" not in result.output
    assert not (tmp_foundry.run_paths(run_id).writebacks / "assertion_materialization.yaml").exists()
    assert not _assertions(tmp_foundry)


def test_materializer_error_never_fails_claim_map(tmp_foundry, tmp_path, monkeypatch, caplog):
    from research_foundry.services.assertion_materialization import AssertionMaterializer

    run_id = _staged_run(tmp_foundry, tmp_path)

    def fail(*args, **kwargs):
        raise RuntimeError("untrusted source payload should not be recorded")

    monkeypatch.setattr(AssertionMaterializer, "materialize_run", fail)
    result = _claim_map_cli(tmp_foundry, run_id)

    assert result.exit_code == 0, result.output
    receipt_path = tmp_foundry.run_paths(run_id).writebacks / "assertion_materialization.yaml"
    receipt = load_yaml(receipt_path)
    assert receipt == {
        "run_id": run_id,
        "status": "error",
        "error_type": "RuntimeError",
        "trigger": "claim_map_stage",
    }
    assert "untrusted source payload" not in receipt_path.read_text() + caplog.text
    assert tmp_foundry.run_paths(run_id).claim_ledger.exists()


@pytest.mark.parametrize("workspace_id", [None, "", "   "])
def test_explicit_blank_run_workspace_is_denied(tmp_foundry, tmp_path, workspace_id):
    run_id = _staged_run(tmp_foundry, tmp_path)
    run_yaml = tmp_foundry.run_paths(run_id).run_yaml
    meta = load_yaml(run_yaml)
    meta["workspace_id"] = workspace_id
    dump_yaml(meta, run_yaml)
    from research_foundry.services.claim_mapping import build_claim_ledger

    build_claim_ledger(run_id, paths=tmp_foundry)
    outcome = materialize_after_claim_map(run_id, paths=tmp_foundry)

    assert outcome is not None and outcome["status"] == "denied"
    assert not _assertions(tmp_foundry)
