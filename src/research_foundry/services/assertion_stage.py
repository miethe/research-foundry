"""Strict-assertion materialization for the stage-by-stage claim-map path.

``swarm_drive.drive_run`` materializes strict assertions right after its
claim-map stage (#74). Runs assembled stage by stage -- ``rf extract`` then
``rf claim-map`` then ``rf synthesize`` (the chain the ``rf`` skill documents),
or the operator MCP ``run_claim_map`` tool -- never reached that block, so a
normal run produced zero strict assertions unless it went through the drive
loop. This module gives those callers the same post-claim-map step.

Behaviour mirrors the drive block:

* gated on ``foundry.assertion_ledger.ledger_write_enabled`` (fail closed);
* the workspace comes from ``run.yaml``'s ``workspace_id`` (``"default"`` for
  pre-stamp CLI runs) through :func:`resolve_or_deny`;
* source editions are forward-written by ``rf ingest`` / ``source_ingest``
  already, so only :meth:`AssertionMaterializer.materialize_run` runs here;
* the outcome lands in ``writebacks/assertion_materialization.yaml`` in the
  same shape the drive loop writes, through the redacting write seam;
* after a materialized or reused outcome the derived search projection is
  refreshed, so ``/api/assertions/search`` and the read-only Knowledge path
  see the new assertions;
* it never raises: a materialization failure records only the exception type
  and leaves the claim ledger untouched, so claim-map itself never fails
  because of the ledger.
"""

from __future__ import annotations

import logging
from typing import Any

from ..config import FoundryConfig
from ..paths import FoundryPaths
from ..yamlio import dump_yaml, load_yaml
from . import governance
from .assertion_workspace import resolve_or_deny

logger = logging.getLogger(__name__)

RECEIPT_NAME = "assertion_materialization.yaml"


def _run_workspace_id(run_yaml: Any) -> str | None:
    """Workspace for the run, using the drive loop's convention.

    ``plan_run`` stamps ``workspace_id``; legacy runs without the key use the
    CLI's ``"default"``. An explicit blank/None stays as-is so
    :func:`resolve_or_deny` denies it rather than broadening it.
    """

    meta = load_yaml(run_yaml) if run_yaml.exists() else {}
    if not isinstance(meta, dict):
        return None
    return meta.get("workspace_id", "default")


def refresh_assertion_projection(workspace_id: str | None, *, paths: FoundryPaths) -> None:
    """Bring the derived search projection up to date after a ledger write.

    Best-effort: the projection is a rebuildable cache, so a failure is logged
    by type only and never fails the caller (node_01M9B9QPZEGK7FVMB9WTC6ZQ31).
    """

    if not workspace_id:
        return
    try:
        from .assertion_catalog import AssertionCatalog

        AssertionCatalog(paths).refresh(workspace_id)
    except Exception as exc:  # noqa: BLE001 -- cache refresh never aborts the stage
        logger.warning("Assertion projection refresh failed (%s)", type(exc).__name__)


def materialize_after_claim_map(
    run_id: str,
    *,
    paths: FoundryPaths | None = None,
    config: FoundryConfig | None = None,
) -> dict[str, Any] | None:
    """Materialize strict assertions for ``run_id`` after its claim ledger exists.

    Returns the receipt written to ``writebacks/assertion_materialization.yaml``,
    or ``None`` when ledger writes are disabled (nothing is written then).
    Never raises.
    """

    try:
        paths = paths or FoundryPaths.discover()
        config = config or FoundryConfig(paths=paths)
        if not config.assertion_ledger_capabilities().ledger_write_allowed:
            return None
        run_paths = paths.run_paths(run_id)
        resolution = resolve_or_deny(_run_workspace_id(run_paths.run_yaml))
    except Exception as exc:  # noqa: BLE001 -- never abort claim-map
        logger.warning("Assertion materialization skipped (%s)", type(exc).__name__)
        return None

    if not resolution.allowed:
        outcome: dict[str, Any] = {
            "run_id": run_id,
            "status": "denied",
            "reason": resolution.reason,
        }
    else:
        try:
            from .assertion_materialization import AssertionMaterializer

            assert resolution.workspace_id is not None
            result = AssertionMaterializer(
                workspace_id=resolution.workspace_id, paths=paths
            ).materialize_run(run_id)
            outcome = {
                "run_id": run_id,
                "status": result.status,
                "materialized_count": len(result.assertion_ids),
                "assertion_ids": list(result.assertion_ids),
                "abstention_code": result.abstention_code,
                "abstained_claims": [
                    {"claim_id": item.claim_id, "code": item.code}
                    for item in result.abstained_claims
                ],
            }
        except Exception as exc:  # noqa: BLE001 -- never abort claim-map
            # Exception text can carry sensitive source content; record only
            # its type, as the drive loop does.
            error_type = type(exc).__name__
            logger.warning("Assertion materialization failed (%s)", error_type)
            outcome = {"run_id": run_id, "status": "error", "error_type": error_type}

    if resolution.allowed and outcome.get("status") in {"materialized", "reused"}:
        refresh_assertion_projection(resolution.workspace_id, paths=paths)

    outcome["trigger"] = "claim_map_stage"
    try:
        receipt_path = run_paths.writebacks / RECEIPT_NAME
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        dump_yaml(governance.redact_payload(outcome, config=config), receipt_path)
    except Exception as exc:  # noqa: BLE001 -- receipt is best-effort
        logger.warning("Assertion materialization receipt not written (%s)", type(exc).__name__)
    return outcome


__all__ = ["RECEIPT_NAME", "materialize_after_claim_map", "refresh_assertion_projection"]
