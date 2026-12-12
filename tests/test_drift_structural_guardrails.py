"""Guardrail tests for INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY (DLT-2026-228)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from eidos.vcs import drift_stages, snapshot, structural
from eidos.vcs.drift import detect_drift
from eidos.vcs.structural import _collect_1hop_spec_targets, _collect_design_subgraph


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def test_inv_drift_fixed_point_and_delta_target_parity(tmp_path: Path) -> None:
    """INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY: verifies fixed-point UIC closure, contract specification_file, delta ../ targets, and <1,200 LOC caps."""
    # 1. LOC caps strictly < 1,200 across structural.py, drift_stages.py, and snapshot.py
    for mod in (structural, drift_stages, snapshot):
        loc = len(Path(mod.__file__).read_text(encoding="utf-8").splitlines())
        assert loc < 1200, f"{mod.__name__} exceeded 1,200 LOC cap ({loc})"

    # 2. _collect_design_subgraph UIC-* implements closure is order-independent (fixed-point)
    # Place implementing child BEFORE base UIC alphabetically to trigger the former single-pass bug.
    entities_child_first = [
        {
            "id": "DS-CORE",
            "type": "design/system",
            "file_path": "eidos/design/systems/core/system.adoc",
        },
        {
            "id": "UIC-ACME-BUTTON",
            "type": "design/ui-component",
            "file_path": "eidos/design/clients/web/components/uic-acme-button.adoc",
            "implements": "UIC-MID-BUTTON",
        },
        {
            "id": "UIC-MID-BUTTON",
            "type": "design/ui-component",
            "file_path": "eidos/design/clients/web/components/uic-mid-button.adoc",
            "implements": "UIC-ZEBRA-CORE-BUTTON",
        },
        {
            "id": "UIC-ZEBRA-CORE-BUTTON",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/core/components/uic-zebra-core-button.adoc",
            "design_system": "DS-CORE",
        },
    ]
    paths_a, ids_a = _collect_design_subgraph(entities_child_first, {"DS-CORE"})
    paths_b, ids_b = _collect_design_subgraph(list(reversed(entities_child_first)), {"DS-CORE"})
    assert ids_a == ids_b == {"DS-CORE", "UIC-ZEBRA-CORE-BUTTON", "UIC-MID-BUTTON", "UIC-ACME-BUTTON"}
    assert "eidos/design/clients/web/components/uic-acme-button.adoc" in paths_a
    assert paths_a == paths_b

    # 3. _collect_1hop_spec_targets resolves schema-backed tech/contract specification_file
    class _FakeIndex:
        def resolve_symbol_or_path(self, cf: str) -> list[dict]:
            return []

        def get_k_hop_neighborhood(
            self, seed_id: str, max_depth: int = 1, min_confidence: str = "derived"
        ) -> list[dict]:
            assert seed_id == "CMP-API"
            return [
                {
                    "id": "CMP-API",
                    "type": "tech/component",
                    "file_path": "eidos/architecture/components/api.adoc",
                    "data": {},
                },
                {
                    "id": "CTR-OPENAPI",
                    "type": "tech/contract",
                    "file_path": "eidos/architecture/contracts/openapi.adoc",
                    "data": {
                        "specification_file": "eidos/architecture/contracts/openapi.yaml",
                    },
                },
            ]

    allowed_paths, allowed_ids = _collect_1hop_spec_targets(
        _FakeIndex(),
        "src/api.py",
        "CMP-API",
        "eidos/architecture/components/api.adoc",
        system_spec_paths=set(),
    )
    assert "ctr-openapi" in allowed_ids
    assert "eidos/architecture/contracts/openapi.yaml" in allowed_paths

    # 4. Delta-relative ../ targets resolve uniformly in drift Stages 2 (coverage) and 4 (ready_to_apply_deltas)
    repo = tmp_path / "drift_rel_delta"
    ed = repo / "eidos"
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "components").mkdir(parents=True)
    (ed / "deltas").mkdir(parents=True)
    (repo / "src").mkdir(parents=True)

    (ed / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo\nstatus: active\narchetypes:\n  - service\n---\n= System: Demo\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "containers" / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\ncontainer_type: service\nruntime: Python\n"
        "status: active\nsource_path: src/\n---\n= Container: App\n\n== Public Surface\n* `ping()`\n",
        encoding="utf-8",
    )
    cmp_path = ed / "architecture" / "components" / "worker.adoc"
    cmp_path.write_text(
        "---\ntype: tech/component\nid: CMP-WORKER\ntitle: Worker\ncontainer: CNT-APP\n"
        "status: active\nsource_path: src/worker.py\n---\n= Component: Worker\n\n== Public Surface\n* `ping()`\n",
        encoding="utf-8",
    )
    (repo / "src" / "worker.py").write_text("def ping() -> int:\n    return 1\n", encoding="utf-8")

    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")

    # Author an open SpecDelta using a delta-relative ../ target and satisfy it in the working tree
    (ed / "deltas" / "dlt-2026-001-rel-1234.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001-REL-1234\ntitle: Add pong helper\n"
        "status: proposed\nintent:\n  kind: feature\n  motivation: Relative target test\n"
        "mutations:\n  - operation: modify\n    target: ../architecture/components/worker.adoc\n"
        "    details: Document pong()\n    expect:\n      body:\n        contains:\n          - pong()\n"
        "---\n= Delta: Add pong\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "propose delta")

    # Now modify code + worker.adoc (without touching the delta file itself)
    (repo / "src" / "worker.py").write_text(
        "def ping() -> int:\n    return 1\n\n\ndef pong() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    cmp_path.write_text(
        "---\ntype: tech/component\nid: CMP-WORKER\ntitle: Worker\ncontainer: CNT-APP\n"
        "status: active\nsource_path: src/worker.py\n---\n= Component: Worker\n\n== Public Surface\n* `ping()`\n* `pong()`\n",
        encoding="utf-8",
    )

    res = detect_drift(repo_root=repo, eidos_dir=ed, uncommitted=True)
    assert res.is_clean is True, (
        res.drift_detected,
        res.validation_report.schema_errors if res.validation_report else None,
        res.validation_report.broken_references if res.validation_report else None,
    )
    ready_ids = [item.get("id") for item in (res.ready_to_apply_deltas or [])]
    assert "DLT-2026-001-REL-1234" in ready_ids, res.ready_to_apply_deltas


def test_track2_contract_spec_file_dot_slash_normalization() -> None:
    """Verify _collect_1hop_spec_targets normalizes ./-prefixed contract specification_file paths."""
    from eidos.vcs.structural import _collect_1hop_spec_targets, _path_in

    class _FakeIdx:
        def resolve_symbol_or_path(self, _cf: str):
            return []

        def get_k_hop_neighborhood(self, entity_id: str, **_kwargs):
            if entity_id == "CMP-API":
                return [
                    {
                        "id": "CMP-API",
                        "type": "tech/component",
                        "file_path": "eidos/architecture/components/api.adoc",
                        "data": {},
                    },
                    {
                        "id": "CTR-API",
                        "type": "tech/contract",
                        "file_path": "eidos/architecture/contracts/api.adoc",
                        "data": {"specification_file": "./architecture/contracts/openapi.yaml"},
                    },
                ]
            return []

    allowed_paths, _ = _collect_1hop_spec_targets(
        _FakeIdx(), "src/api.py", "CMP-API", "eidos/architecture/components/api.adoc"
    )
    assert _path_in("eidos/architecture/contracts/openapi.yaml", allowed_paths) is True
