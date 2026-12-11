"""End-to-end smoke test installing a built Eidos wheel into an isolated temp venv and exercising real CLI subprocesses.

Unlike in-process ``typer.testing.CliRunner`` unit tests, this script verifies:
- Wheel packaging completeness (templates, JSON/YAML schemas, ``assets/portal/bundle.html.gz``,
  ``assets/onboarding/`` VERSION and AGENTS.md template, and Mermaid validation assets).
- Console script entrypoint resolution (``eidos`` binary outside the source tree).
- Real subprocess execution across init (with root ``AGENTS.md`` projection), spec scaffolding,
  validation, index sync/status/search, context slicing, memory, SpecDelta creation,
  portal static build, Git drift detection, and ``eidos doctor`` (including skill skew checks).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str], label: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"[wheel-e2e] Step '{label}' failed (exit {proc.returncode})\n"
            f"  cmd: {' '.join(cmd)}\n"
            f"  stdout:\n{proc.stdout}\n"
            f"  stderr:\n{proc.stderr}"
        )
    return proc


def _resolve_wheel(explicit: str | None, dist_dir: Path) -> Path:
    if explicit:
        whl = Path(explicit).resolve()
        if not whl.is_file():
            raise FileNotFoundError(f"Wheel file not found: {whl}")
        return whl
    wheels = sorted(dist_dir.glob("*.whl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not wheels:
        raise FileNotFoundError(f"No .whl distribution found under {dist_dir}. Run 'uv build --wheel' first.")
    return wheels[0].resolve()


def run_wheel_e2e(wheel_path: Path) -> None:
    """Install ``wheel_path`` into a clean temp venv and verify real CLI subprocess workflows."""
    uv_bin = shutil.which("uv")
    with tempfile.TemporaryDirectory(prefix="eidos-wheel-e2e-") as tmp_root_str:
        tmp_root = Path(tmp_root_str).resolve()
        venv_dir = tmp_root / "venv"
        workspace = tmp_root / "smoke_repo"
        workspace.mkdir(parents=True, exist_ok=True)

        clean_env = {
            k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV", "PYTEST_CURRENT_TEST")
        }
        clean_env["PYTHONUTF8"] = "1"

        # 1. Create clean isolated venv outside the repo and install the built wheel
        if uv_bin:
            _run(
                [uv_bin, "venv", "--python", sys.executable, str(venv_dir)],
                cwd=tmp_root,
                env=clean_env,
                label="create venv",
            )
        else:
            _run([sys.executable, "-m", "venv", str(venv_dir)], cwd=tmp_root, env=clean_env, label="create venv")

        bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
        venv_python = bin_dir / ("python.exe" if os.name == "nt" else "python")
        eidos_bin = bin_dir / ("eidos.exe" if os.name == "nt" else "eidos")

        if uv_bin:
            _run(
                [uv_bin, "pip", "install", "--python", str(venv_python), str(wheel_path)],
                cwd=tmp_root,
                env=clean_env,
                label="install wheel",
            )
        else:
            _run(
                [str(venv_python), "-m", "pip", "install", str(wheel_path)],
                cwd=tmp_root,
                env=clean_env,
                label="install wheel",
            )

        if not eidos_bin.is_file():
            raise RuntimeError(f"Installed wheel did not create console entrypoint: {eidos_bin}")

        # 2. Verify eidos imports from venv site-packages (zero source-tree leakage)
        import_check = _run(
            [str(venv_python), "-c", "import eidos, pathlib; print(pathlib.Path(eidos.__file__).resolve())"],
            cwd=workspace,
            env=clean_env,
            label="verify import path",
        )
        imported_file = Path(import_check.stdout.strip()).resolve()
        resolved_venv = venv_dir.resolve()
        venv_prefix = os.path.normcase(str(resolved_venv)).rstrip("\\/") + os.sep
        in_venv = imported_file.is_relative_to(resolved_venv) or (
            os.name == "nt" and os.path.normcase(str(imported_file)).startswith(venv_prefix)
        )
        if not in_venv:
            raise RuntimeError(f"Expected eidos to import from {resolved_venv}, got {imported_file}")

        run_env = {**clean_env, "PATH": f"{bin_dir}{os.pathsep}{clean_env.get('PATH', '')}"}

        # 3. Initialize a real Git repo in workspace
        _run(["git", "init", "-b", "main"], cwd=workspace, env=run_env, label="git init")
        _run(["git", "config", "user.email", "smoke@example.com"], cwd=workspace, env=run_env, label="git config email")
        _run(["git", "config", "user.name", "Wheel Smoke"], cwd=workspace, env=run_env, label="git config name")

        # 4. Version + init
        ver_proc = _run([str(eidos_bin), "--version"], cwd=workspace, env=run_env, label="eidos --version")
        if not ver_proc.stdout.strip():
            raise RuntimeError("eidos --version returned empty output")

        _run([str(eidos_bin), "init", "--title", "Wheel Smoke Repo"], cwd=workspace, env=run_env, label="eidos init")
        agents_md = workspace / "AGENTS.md"
        if not agents_md.is_file() or "<!-- eidos:begin agents-md" not in agents_md.read_text(encoding="utf-8"):
            raise RuntimeError("eidos init did not project the managed Eidos block into root AGENTS.md")

        # 5. Scaffold domain, container, capability (exercises bundled templates & schemas)
        _run(
            [str(eidos_bin), "spec", "create", "domain", "DOM-BILLING", "--title", "Billing Domain"],
            cwd=workspace,
            env=run_env,
            label="spec create domain",
        )
        _run(
            [str(eidos_bin), "spec", "create", "container", "CNT-API", "--title", "Billing API"],
            cwd=workspace,
            env=run_env,
            label="spec create container",
        )
        _run(
            [
                str(eidos_bin),
                "spec",
                "create",
                "capability",
                "CAP-INVOICING",
                "--title",
                "Invoice Processing",
            ],
            cwd=workspace,
            env=run_env,
            label="spec create capability",
        )

        # 6. Validate living specs
        val_proc = _run(
            [str(eidos_bin), "validate", "eidos", "--json"], cwd=workspace, env=run_env, label="eidos validate"
        )
        val_payload = json.loads(val_proc.stdout)
        if not val_payload.get("is_clean"):
            raise RuntimeError(f"Expected valid scaffolded specs, got: {val_payload}")

        # 7. Index sync, status, search, and context slicing
        sync_proc = _run(
            [str(eidos_bin), "index", "sync", "--json"], cwd=workspace, env=run_env, label="eidos index sync"
        )
        sync_payload = json.loads(sync_proc.stdout)
        if sync_payload.get("total_specs_scanned", 0) < 4:
            raise RuntimeError(f"Unexpected index sync payload: {sync_payload}")

        status_proc = _run(
            [str(eidos_bin), "index", "status", "--json"], cwd=workspace, env=run_env, label="eidos index status"
        )
        status_payload = json.loads(status_proc.stdout)
        if "semantic" not in status_payload or "state" not in status_payload["semantic"]:
            raise RuntimeError(f"Missing semantic telemetry in index status: {status_payload}")

        search_proc = _run(
            [str(eidos_bin), "index", "search", "Invoice", "--json"],
            cwd=workspace,
            env=run_env,
            label="eidos index search",
        )
        search_payload = json.loads(search_proc.stdout)
        if search_payload.get("count", 0) < 1:
            raise RuntimeError(f"Expected search match for 'Invoice', got: {search_payload}")

        ctx_proc = _run(
            [str(eidos_bin), "context", "-t", "Billing Invoice", "--json"],
            cwd=workspace,
            env=run_env,
            label="eidos context",
        )
        ctx_payload = json.loads(ctx_proc.stdout)
        if "components" not in ctx_payload:
            raise RuntimeError(f"Unexpected context payload: {ctx_payload}")

        # 8. Team memory & SpecDelta scaffolding
        _run(
            [
                str(eidos_bin),
                "memory",
                "add",
                "--title",
                "Wheel smoke check note",
                "--category",
                "feedback",
                "--guidance",
                "Keep wheel smoke verification isolated from the source tree.",
                "--json",
            ],
            cwd=workspace,
            env=run_env,
            label="eidos memory add",
        )
        mem_proc = _run(
            [str(eidos_bin), "memory", "list", "--json"], cwd=workspace, env=run_env, label="eidos memory list"
        )
        if json.loads(mem_proc.stdout).get("count", 0) < 1:
            raise RuntimeError("Expected at least 1 active memory after memory add")

        _run(
            [str(eidos_bin), "delta", "create", "--title", "Smoke Enabler", "--kind", "enabler"],
            cwd=workspace,
            env=run_env,
            label="eidos delta create",
        )

        # 9. Static portal build (verifies bundled assets/portal/bundle.html.gz)
        portal_out = workspace / "portal_out"
        _run(
            [str(eidos_bin), "portal", "build", "--path", "eidos", "--out", str(portal_out)],
            cwd=workspace,
            env=run_env,
            label="eidos portal build",
        )
        if not (portal_out / "index.html").is_file() or not (portal_out / "data.json").is_file():
            raise RuntimeError("eidos portal build did not produce index.html and data.json")

        # 10. Commit baseline and run eidos drift + eidos doctor (verifies bundled assets/onboarding/VERSION)
        _run(["git", "add", "."], cwd=workspace, env=run_env, label="git add")
        _run(["git", "commit", "-m", "chore: initial smoke specs"], cwd=workspace, env=run_env, label="git commit")

        drift_proc = _run(
            [str(eidos_bin), "drift", "--uncommitted", "--json"], cwd=workspace, env=run_env, label="eidos drift"
        )
        drift_payload = json.loads(drift_proc.stdout)
        if not drift_payload.get("is_clean"):
            raise RuntimeError(f"Expected clean drift on committed smoke repo, got: {drift_payload}")

        doc_proc = _run([str(eidos_bin), "doctor", "--json"], cwd=workspace, env=run_env, label="eidos doctor")
        doc_payload = json.loads(doc_proc.stdout)
        if not doc_payload.get("healthy"):
            raise RuntimeError(f"Expected healthy eidos doctor report, got: {doc_payload}")
        if "semantic_index" not in doc_payload.get("checks", {}):
            raise RuntimeError(f"Missing semantic_index check in doctor payload: {doc_payload}")
        expected_skill_ver = (
            (Path(__file__).resolve().parent.parent / "assets" / "onboarding" / "VERSION")
            .read_text(encoding="utf-8")
            .strip()
        )
        agent_plugin_check = doc_payload.get("checks", {}).get("agent_plugin", {})
        if (
            agent_plugin_check.get("status") != "not_installed"
            or agent_plugin_check.get("expected_version") != expected_skill_ver
        ):
            raise RuntimeError(
                f"Unexpected doctor agent_plugin check payload (expected VERSION={expected_skill_ver}): {agent_plugin_check}"
            )

        print(f"OK: Wheel E2E smoke passed ({wheel_path.name} -> {imported_file})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run isolated installed-wheel E2E smoke tests for Eidos CLI.")
    parser.add_argument("--wheel", default=None, help="Path to built .whl file (defaults to newest wheel in dist/).")
    parser.add_argument("--dist-dir", default="dist", help="Directory containing built .whl files (default: dist).")
    args = parser.parse_args()
    wheel = _resolve_wheel(args.wheel, Path(args.dist_dir))
    run_wheel_e2e(wheel)


if __name__ == "__main__":
    main()
