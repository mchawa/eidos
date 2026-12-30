"""Canonical shared helpers for the Eidos Python test suite.

Centralizes the recurring git, filesystem, contract, invariant, and AST-import
scaffolding helpers previously duplicated across 50+ test modules.
"""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path
from typing import Any

from eidos.core.spec.models import SpecDocument


def run_git(
    cwd: Path,
    *args: str,
    check: bool = True,
    env: dict[str, str] | None = None,
    ts: int | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``git`` in ``cwd`` with deterministic author identity and signing disabled."""
    run_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "Eidos Test"),
        "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "test@eidos.dev"),
        "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "Eidos Test"),
        "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "test@eidos.dev"),
    }
    if ts is not None:
        stamp = f"{ts} +0000"
        run_env["GIT_AUTHOR_DATE"] = stamp
        run_env["GIT_COMMITTER_DATE"] = stamp
    if env:
        run_env.update(env)
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        env=run_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
    )


def git_stdout(
    cwd: Path,
    *args: str,
    check: bool = True,
    env: dict[str, str] | None = None,
    ts: int | None = None,
) -> str:
    """Run ``git`` in ``cwd`` and return stripped stdout."""
    return run_git(cwd, *args, check=check, env=env, ts=ts).stdout.strip()


def init_git_repo(
    repo: Path,
    *,
    branch: str = "main",
    user_name: str = "Eidos Test",
    user_email: str = "test@eidos.dev",
    commit_msg: str | None = None,
    ts: int | None = None,
) -> Path:
    """Initialize a deterministic local Git repository at ``repo``."""
    repo.mkdir(parents=True, exist_ok=True)
    proc = run_git(repo, "init", "-q", "-b", branch, check=False)
    if proc.returncode != 0:  # pragma: no cover - fallback for older Git versions
        run_git(repo, "init", "-q")
        run_git(repo, "checkout", "-q", "-B", branch)
    run_git(repo, "config", "user.name", user_name)
    run_git(repo, "config", "user.email", user_email)
    run_git(repo, "config", "commit.gpgsign", "false")
    if commit_msg is not None:
        commit_all(repo, commit_msg, ts=ts)
    return repo


def commit_all(
    repo: Path,
    msg: str = "commit",
    *,
    ts: int | None = None,
    allow_empty: bool = False,
) -> str:
    """Stage all changes in ``repo``, commit with ``msg``, and return the HEAD SHA."""
    run_git(repo, "add", "-A")
    cmd = ["commit", "-q", "-m", msg]
    if allow_empty:
        cmd.append("--allow-empty")
    run_git(repo, *cmd, ts=ts)
    return git_stdout(repo, "rev-parse", "HEAD")


def write_text(path: Path, content: str) -> Path:
    """Create parent directories as needed and write UTF-8 text to ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def inv_id(suffix: str) -> str:
    """Build a canonical ``INV-*`` identifier without embedding bare literals."""
    return f"INV-{suffix}"


def make_contract_doc(
    tmp_path: Path,
    doc_id: str,
    protocol: str,
    spec_file: str | None = None,
    body: str = "# Contract\n",
    *,
    filename: str | None = None,
    container: str = "CNT-TEST",
    title: str | None = None,
    extra_frontmatter: dict[str, Any] | None = None,
) -> SpecDocument:
    """Create an in-memory ``tech/contract`` ``SpecDocument`` for contract parity tests."""
    fm: dict[str, Any] = {
        "type": "tech/contract",
        "id": doc_id,
        "title": title or doc_id,
        "status": "active",
        "protocol": protocol,
        "container": container,
    }
    if spec_file is not None:
        fm["specification_file"] = spec_file
    if extra_frontmatter:
        fm.update(extra_frontmatter)
    return SpecDocument(
        file_path=tmp_path / (filename or f"{doc_id.lower()}.md"),
        doc_type="tech/contract",
        doc_id=doc_id,
        title=title or doc_id,
        frontmatter=fm,
        body=body,
    )


def write_minimal_eidos(
    root_or_eidos: Path,
    *,
    system_id: str = "SYS-APP",
    title: str = "Sample App",
    include_arch: bool = True,
    arch_id: str = "ARCH-APP",
) -> Path:
    """Write a minimal valid ``eidos/`` workspace (``system.md`` + optional ``system-architecture.md``)."""
    eidos_dir = root_or_eidos if root_or_eidos.name == "eidos" else root_or_eidos / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    write_text(
        eidos_dir / "system.md",
        "---\n"
        "type: product/system\n"
        f"id: {system_id}\n"
        f"title: {title}\n"
        "status: active\n"
        "version: 1.0.0\n"
        "archetypes: [service]\n"
        "---\n"
        f"# {title}\n",
    )
    if include_arch:
        write_text(
            eidos_dir / "architecture" / "system-architecture.md",
            "---\n"
            "type: tech/architecture\n"
            f"id: {arch_id}\n"
            f"title: {title} Architecture\n"
            "status: active\n"
            "c4_context:\n"
            "  actors: []\n"
            "  external_systems: []\n"
            "---\n"
            f"# {title} Architecture\n",
        )
    return eidos_dir


def collect_eidos_imports(file_path: Path) -> set[str]:
    """Return all statically imported ``eidos.*`` module names in ``file_path``."""
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("eidos."):
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("eidos."):
                    imported.add(alias.name)
    return imported


def find_import_cycle(adj: dict[str, set[str]]) -> list[str] | None:
    """Detect any directed cycle in ``adj`` and return the cycle path if present."""
    state: dict[str, int] = {}
    stack: list[str] = []

    def _dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            if nxt not in adj:
                continue
            st = state.get(nxt, 0)
            if st == 1:
                idx = stack.index(nxt)
                return [*stack[idx:], nxt]
            if st == 0:
                found = _dfs(nxt)
                if found is not None:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for n in sorted(adj):
        if state.get(n, 0) == 0:
            found = _dfs(n)
            if found is not None:
                return found
    return None
