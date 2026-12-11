"""Component-level CLI hotspot invariant tests for CMP-CLI-INIT-COMMAND and CMP-CLI-DELTA-COMMANDS (DLT-2026-211)."""

from __future__ import annotations

import os
from pathlib import Path

import orjson
from typer.testing import CliRunner

from eidos.cli.main import app


def test_cli_init_command_idempotency_and_path_normalization(tmp_path: Path) -> None:
    """Verify INV-CLI-INIT-COMMAND-IDEMPOTENCY across non-destructive re-init, cache-only dirs, trailing eidos/ normalization, --force title preservation, --ci validation, and --agents-md/--no-agents-md projection."""
    runner = CliRunner()

    # 1. Cache-only eidos/.cache directory is accepted cleanly without --force and projects root AGENTS.md by default
    cache_repo = tmp_path / "cache_only_repo"
    (cache_repo / "eidos" / ".cache").mkdir(parents=True)
    (cache_repo / "eidos" / ".cache" / "index.db").write_bytes(b"")
    res_cache = runner.invoke(app, ["init", str(cache_repo), "--title", "Cache Repo"])
    assert res_cache.exit_code == 0, res_cache.output
    sys_adoc = cache_repo / "eidos" / "system.adoc"
    assert sys_adoc.is_file()
    assert "Cache Repo" in sys_adoc.read_text(encoding="utf-8")
    assert (cache_repo / "AGENTS.md").is_file()
    agents_txt = (cache_repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "<!-- eidos:begin agents-md" in agents_txt
    assert "targets=" not in agents_txt
    assert not (cache_repo / "CLAUDE.md").exists()
    assert "npx skills add mchawa/eidos" in res_cache.output

    # 2. Re-initializing an already-populated eidos/ without --force fails non-destructively with exit code 1
    orig_system_text = sys_adoc.read_text(encoding="utf-8") + "\nCustom architectural note.\n"
    sys_adoc.write_text(orig_system_text, encoding="utf-8")
    res_dup = runner.invoke(app, ["init", str(cache_repo)])
    assert res_dup.exit_code == 1
    assert sys_adoc.read_text(encoding="utf-8") == orig_system_text

    # 3. --force without --title preserves existing system.adoc content and overwrites hand-edited AGENTS.md block
    edited_agents = (cache_repo / "AGENTS.md").read_text(encoding="utf-8").replace("Living specs", "Hand edited")
    (cache_repo / "AGENTS.md").write_text(edited_agents, encoding="utf-8")
    res_force = runner.invoke(app, ["init", str(cache_repo), "--force"])
    assert res_force.exit_code == 0, res_force.output
    assert sys_adoc.read_text(encoding="utf-8") == orig_system_text
    assert "Hand edited" not in (cache_repo / "AGENTS.md").read_text(encoding="utf-8")

    # 4. Trailing eidos path segment normalizes to parent project dir (never creates nested eidos/eidos/)
    norm_repo = tmp_path / "norm_repo"
    norm_repo.mkdir()
    res_norm = runner.invoke(app, ["init", str(norm_repo / "eidos"), "--title", "Normalized Repo"])
    assert res_norm.exit_code == 0, res_norm.output
    assert (norm_repo / "eidos" / "system.adoc").is_file()
    assert not (norm_repo / "eidos" / "eidos").exists()
    assert (norm_repo / "AGENTS.md").is_file()

    # 5. Unsupported --ci provider fails closed with exit code 1 (writes no partial eidos/ tree)
    ci_repo = tmp_path / "bad_ci_repo"
    ci_repo.mkdir()
    res_bad_ci = runner.invoke(app, ["init", str(ci_repo), "--ci", "jenkins"])
    assert res_bad_ci.exit_code == 1
    assert "jenkins" in res_bad_ci.output.lower() or "unsupported" in res_bad_ci.output.lower()
    assert not (ci_repo / "eidos").exists()

    # 6. --no-agents-md opt-out skips AGENTS.md and CLAUDE.md creation cleanly
    no_agents_repo = tmp_path / "no_agents_repo"
    no_agents_repo.mkdir()
    (no_agents_repo / ".claude").mkdir()
    res_no_agents = runner.invoke(app, ["init", str(no_agents_repo), "--no-agents-md"])
    assert res_no_agents.exit_code == 0, res_no_agents.output
    assert (no_agents_repo / "eidos" / "system.adoc").is_file()
    assert not (no_agents_repo / "AGENTS.md").exists()
    assert not (no_agents_repo / "CLAUDE.md").exists()

    # 7. Conditional CLAUDE.md @AGENTS.md projection strictly when CLAUDE.md or .claude/ exists, plus non-force hand-edit & malformed preservation
    claude_repo = tmp_path / "claude_repo"
    (claude_repo / ".claude").mkdir(parents=True)
    res_claude = runner.invoke(app, ["init", str(claude_repo)])
    assert res_claude.exit_code == 0, res_claude.output
    assert (claude_repo / "AGENTS.md").is_file()
    assert (claude_repo / "CLAUDE.md").is_file()
    assert "@AGENTS.md" in (claude_repo / "CLAUDE.md").read_text(encoding="utf-8")

    # Existing CLAUDE.md file (without .claude/ dir) also receives @AGENTS.md, and non-force init preserves hand-edited AGENTS.md block
    claude_file_repo = tmp_path / "claude_file_repo"
    claude_file_repo.mkdir()
    (claude_file_repo / "CLAUDE.md").write_text("# Team Claude Rules\n", encoding="utf-8")
    hand_edited = (cache_repo / "AGENTS.md").read_text(encoding="utf-8").replace("Living specs", "Team custom specs")
    (claude_file_repo / "AGENTS.md").write_text(hand_edited, encoding="utf-8")
    res_claude_file = runner.invoke(app, ["init", str(claude_file_repo)])
    assert res_claude_file.exit_code == 0, res_claude_file.output
    assert "Warning:" in res_claude_file.output
    assert "Team custom specs" in (claude_file_repo / "AGENTS.md").read_text(encoding="utf-8")
    claude_file_txt = (claude_file_repo / "CLAUDE.md").read_text(encoding="utf-8")
    assert "# Team Claude Rules" in claude_file_txt and "@AGENTS.md" in claude_file_txt

    # Malformed AGENTS.md block is preserved with warning even under --force
    malformed_txt = "<!-- eidos:begin agents-md sha256:000000000000 -->\ndangling\n"
    (claude_repo / "AGENTS.md").write_text(malformed_txt, encoding="utf-8")
    res_mal = runner.invoke(app, ["init", str(claude_repo), "--force"])
    assert res_mal.exit_code == 0, res_mal.output
    assert "Warning:" in res_mal.output
    assert (claude_repo / "AGENTS.md").read_text(encoding="utf-8") == malformed_txt

    # 8. Read-only AGENTS.md parent dir or OSError fails cleanly via fail_cli (POSIX non-root)
    if os.name != "nt" and os.geteuid() != 0:
        ro_repo = tmp_path / "ro_agents_repo"
        ro_repo.mkdir()
        assert runner.invoke(app, ["init", str(ro_repo), "--no-agents-md"]).exit_code == 0
        os.chmod(ro_repo, 0o555)
        try:
            res_ro = runner.invoke(app, ["init", str(ro_repo), "--force"])
            assert res_ro.exit_code == 1
            assert "Initialization Failed" in res_ro.output
        finally:
            os.chmod(ro_repo, 0o755)


def test_cli_delta_commands_lifecycle_guards_and_json_envelope(tmp_path: Path) -> None:
    """Verify INV-CLI-DELTA-COMMANDS-LIFECYCLE-GUARDS across living-spec rejection, active/archived show+status, verify-gated apply, and pure JSON error envelopes."""
    runner = CliRunner()
    repo = tmp_path / "delta_cli_repo"
    repo.mkdir()

    res_init = runner.invoke(app, ["init", str(repo), "--title", "Delta CLI Repo"])
    assert res_init.exit_code == 0, res_init.output
    eidos_dir = repo / "eidos"

    # 1. Create a living component spec and verify show/delete reject non-delta living specs
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    comp_spec = eidos_dir / "architecture" / "components" / "sample.adoc"
    comp_spec.write_text(
        "---\ntype: tech/component\nid: CMP-SAMPLE\ntitle: Sample\ncontainer: CNT-APP\nstatus: active\n---\n= Sample\n",
        encoding="utf-8",
    )

    res_show_living = runner.invoke(app, ["delta", "show", "CMP-SAMPLE", "--path", str(eidos_dir), "--json"])
    assert res_show_living.exit_code == 1
    err_payload = orjson.loads(res_show_living.output)
    assert "error" in err_payload
    assert "CMP-SAMPLE" in err_payload["error"] or "living specification" in err_payload["error"].lower()

    res_del_living = runner.invoke(app, ["delta", "delete", "CMP-SAMPLE", "--path", str(eidos_dir)])
    assert res_del_living.exit_code == 1
    assert comp_spec.is_file()

    # 2. Missing delta under --json emits a pure JSON error envelope on both show and status
    res_missing = runner.invoke(app, ["delta", "show", "DLT-2026-999", "--path", str(eidos_dir), "--json"])
    assert res_missing.exit_code == 1
    missing_payload = orjson.loads(res_missing.output)
    assert "error" in missing_payload

    res_status_missing = runner.invoke(app, ["delta", "status", "DLT-2026-999", "--path", str(eidos_dir), "--json"])
    assert res_status_missing.exit_code == 1
    assert "error" in orjson.loads(res_status_missing.output)

    res_status_living = runner.invoke(app, ["delta", "status", "CMP-SAMPLE", "--path", str(eidos_dir), "--json"])
    assert res_status_living.exit_code == 1
    assert "error" in orjson.loads(res_status_living.output)

    # 3. Create an active SpecDelta with an unsatisfied mutation -> verify-gated apply exits 1
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    active_delta = deltas_dir / "dlt-2026-001.adoc"
    active_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        'title: "Add Missing Target"\n'
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        '  motivation: "Verify apply gate."\n'
        "mutations:\n"
        "  - operation: add\n"
        "    target: CMP-NOT-YET-CREATED\n"
        '    details: "Unimplemented component"\n'
        "---\n= SpecDelta: Add Missing Target\n",
        encoding="utf-8",
    )

    res_show_active = runner.invoke(app, ["delta", "show", "DLT-2026-001", "--path", str(eidos_dir), "--json"])
    assert res_show_active.exit_code == 0, res_show_active.output
    active_payload = orjson.loads(res_show_active.output)
    assert active_payload["id"] == "DLT-2026-001"
    assert active_payload["is_archived"] is False

    res_status_active = runner.invoke(app, ["delta", "status", "DLT-2026-001", "--path", str(eidos_dir), "--json"])
    assert res_status_active.exit_code == 0, res_status_active.output
    assert orjson.loads(res_status_active.output)["status"] == "proposed"

    # Default apply (--verify) rejects unverified mutation with exit code 1 (both human & pure --json) and leaves status proposed
    res_apply_blocked = runner.invoke(app, ["delta", "apply", "DLT-2026-001", "--path", str(eidos_dir)])
    assert res_apply_blocked.exit_code == 1

    res_apply_blocked_json = runner.invoke(app, ["delta", "apply", "DLT-2026-001", "--path", str(eidos_dir), "--json"])
    assert res_apply_blocked_json.exit_code == 1
    blocked_payload = orjson.loads(res_apply_blocked_json.output)
    assert blocked_payload["success"] is False
    assert "CMP-NOT-YET-CREATED" in blocked_payload["message"] or "verif" in blocked_payload["message"].lower()

    res_still_proposed = runner.invoke(app, ["delta", "status", "DLT-2026-001", "--path", str(eidos_dir), "--json"])
    assert res_still_proposed.exit_code == 0, res_still_proposed.output
    assert orjson.loads(res_still_proposed.output)["status"] == "proposed"

    # Satisfy the declared mutation -> apply succeeds and marks status applied
    (eidos_dir / "architecture" / "components" / "new-comp.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-NOT-YET-CREATED\ntitle: Created\ncontainer: CNT-APP\nstatus: active\n---\n= Created\n",
        encoding="utf-8",
    )
    res_apply_ok = runner.invoke(app, ["delta", "apply", "DLT-2026-001", "--path", str(eidos_dir)])
    assert res_apply_ok.exit_code == 0, res_apply_ok.output
    res_status_applied = runner.invoke(app, ["delta", "status", "DLT-2026-001", "--path", str(eidos_dir), "--json"])
    assert res_status_applied.exit_code == 0, res_status_applied.output
    assert orjson.loads(res_status_applied.output)["status"] == "applied"

    # 4. Archived SpecDelta under eidos/deltas/archive/ is inspectable by both show and status
    arch_dir = deltas_dir / "archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    arch_delta = arch_dir / "dlt-2025-001.adoc"
    arch_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2025-001\n"
        'title: "Historical Archived Delta"\n'
        "status: applied\n"
        "intent:\n"
        "  kind: enabler\n"
        '  motivation: "Archived record."\n'
        "---\n= SpecDelta: Historical Archived Delta\n",
        encoding="utf-8",
    )

    res_show_arch = runner.invoke(app, ["delta", "show", "DLT-2025-001", "--path", str(eidos_dir), "--json"])
    assert res_show_arch.exit_code == 0, res_show_arch.output
    arch_payload = orjson.loads(res_show_arch.output)
    assert arch_payload["id"] == "DLT-2025-001"
    assert arch_payload["is_archived"] is True

    res_status_arch = runner.invoke(app, ["delta", "status", "DLT-2025-001", "--path", str(eidos_dir), "--json"])
    assert res_status_arch.exit_code == 0, res_status_arch.output
    assert orjson.loads(res_status_arch.output)["status"] == "applied"
