"""Isolated minimal workspaces (Tier 1) and Git sandbox repositories (Tier 2) for skill evals."""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import create_spec
from eidos.plugin.agents_md import project_agents_md_block
from eidos.plugin.version import EIDOS_SKILL_NAMES
from tests.skill_evals.models import Scenario

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

# Synthetic fixture invariant IDs are assembled dynamically so static orphan-invariant
# scanners across tests/ never mistake fixture IDs for Eidos repository invariants.
_BILLING_INV_ID = "INV-" + "BILLING-POSITIVE-NET"


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def extract_skills_from_git_ref(repo_root: Path, git_ref: str, dest_dir: Path) -> tuple[Path, Path | None]:
    """Extract canonical skills/ and optional assets/onboarding/ from a Git ref via ``git archive``.

    Never mutates the live working tree. Returns ``(skills_dir, onboarding_dir_or_none)``.
    """
    cleaned_ref = git_ref.strip()
    if not cleaned_ref or cleaned_ref.startswith("-") or any(ch.isspace() for ch in cleaned_ref):
        raise ValueError(f"Unsafe or empty git ref: {git_ref!r}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    archive_paths = ["skills"]
    # Include assets/onboarding/agents-md.md when present on that ref.
    probe = subprocess.run(
        ["git", "cat-file", "-e", f"{cleaned_ref}:assets/onboarding/agents-md.md"],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if probe.returncode == 0:
        archive_paths.append("assets/onboarding/agents-md.md")

    proc = subprocess.run(
        ["git", "archive", "--format=tar", cleaned_ref, "--", *archive_paths],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git archive failed for ref '{cleaned_ref}': {stderr}")

    tar_path = dest_dir / "_archive.tar"
    tar_path.write_bytes(proc.stdout)
    try:
        with tarfile.open(tar_path, "r:") as tf:
            resolved_dest = dest_dir.resolve()
            for member in tf.getmembers():
                target = (resolved_dest / member.name).resolve()
                if not target.is_relative_to(resolved_dest):
                    raise ValueError(f"Unsafe tar entry outside destination: {member.name}")
                if member.issym() or member.islnk():
                    link_target = (target.parent / member.linkname).resolve()
                    if Path(member.linkname).is_absolute() or not link_target.is_relative_to(resolved_dest):
                        raise ValueError(
                            f"Unsafe tar link target outside destination: {member.name} -> {member.linkname}"
                        )
            if hasattr(tarfile, "data_filter"):
                tf.extractall(dest_dir, filter="data")
            else:
                tf.extractall(dest_dir)
    finally:
        tar_path.unlink(missing_ok=True)

    skills_dir = dest_dir / "skills"
    if not skills_dir.is_dir():
        raise RuntimeError(f"Ref '{cleaned_ref}' archive did not contain a top-level skills/ directory")
    onboarding_dir = dest_dir / "assets" / "onboarding"
    return skills_dir, onboarding_dir if onboarding_dir.is_dir() else None


def install_skill_variant(
    workspace: Path,
    *,
    repo_root: Path = REPO_ROOT,
    variant_ref: str | None = None,
    ablate: bool = False,
) -> None:
    """Install the requested skill variant into ``workspace/.agents/skills/`` and root ``AGENTS.md``.

    - Default: copies full ``skills/<name>/`` trees (preserving ``eidos/references/setup.md``)
      from ``repo_root`` and projects the canonical ``AGENTS.md`` managed block.
    - ``variant_ref``: extracts ``skills/`` and ``assets/onboarding/`` from ``git archive <ref>``
      into a temporary directory before installing (omitting ``AGENTS.md`` if absent on that ref so
      the candidate checkout never contaminates the baseline).
    - ``ablate=True``: omits both ``.agents/skills/`` and the Eidos ``AGENTS.md`` block.
    """
    if ablate:
        return

    if variant_ref:
        with tempfile.TemporaryDirectory(prefix="eidos_eval_ref_") as tmp_ref:
            src_skills, src_onboarding = extract_skills_from_git_ref(repo_root, variant_ref, Path(tmp_ref))
            _copy_skills_tree(src_skills, workspace / ".agents" / "skills")
            if src_onboarding is not None:
                project_agents_md_block(workspace, source_dir=src_onboarding, force=True)
    else:
        _copy_skills_tree(repo_root / "skills", workspace / ".agents" / "skills")
        project_agents_md_block(workspace, source_dir=repo_root / "assets" / "onboarding", force=True)


def _copy_skills_tree(src_skills: Path, dest_skills: Path) -> None:
    """Copy full canonical skill directories (preserving 1-level-deep ``references/``)."""
    dest_skills.mkdir(parents=True, exist_ok=True)
    for skill_name in EIDOS_SKILL_NAMES:
        src_dir = src_skills / skill_name
        if not src_dir.is_dir():
            continue
        dst_dir = dest_skills / skill_name
        if dst_dir.exists():
            shutil.rmtree(dst_dir)
        shutil.copytree(src_dir, dst_dir)


def build_tier1_workspace(
    scenario: Scenario,
    dest_dir: Path,
    *,
    repo_root: Path = REPO_ROOT,
    variant_ref: str | None = None,
    ablate: bool = False,
) -> Path:
    """Create a minimal isolated workspace for a Tier 1 decision scenario.

    Contains strictly the target variant's ``.agents/skills/`` + ``AGENTS.md`` (none under
    ``--ablate``) plus any scenario-declared standalone ``workspace_files``. Contains zero
    Eidos repository source files or ``scenarios.yaml`` so live-repo contamination cannot occur.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    install_skill_variant(dest_dir, repo_root=repo_root, variant_ref=variant_ref, ablate=ablate)

    for rel_path, content in scenario.workspace_files.items():
        target = (dest_dir / rel_path).resolve()
        if not target.is_relative_to(dest_dir.resolve()):
            raise ValueError(f"Scenario '{scenario.id}' workspace_files path escapes workspace: {rel_path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    return dest_dir


def _init_git_repo(ws: Path) -> None:
    _run_git(ws, "init", "-q", "-b", "main")
    _run_git(ws, "config", "user.email", "evals@eidos.local")
    _run_git(ws, "config", "user.name", "Eidos Skill Eval")
    _run_git(ws, "config", "commit.gpgsign", "false")
    _run_git(ws, "config", "tag.gpgsign", "false")


def _commit_all(ws: Path, message: str) -> None:
    _run_git(ws, "add", "-A")
    _run_git(ws, "commit", "-q", "--no-verify", "-m", message)


def _populate_billing_direct_fixture(ws: Path) -> None:
    """Create a clean, schema-valid mini billing repository with passing pytest and zero drift."""
    init_repository(ws, title="Mini Billing Service")
    eidos_dir = ws / "eidos"

    # Domain, Persona, Container, Component, Capability
    create_spec(eidos_dir, "domain", "DOM-BILLING", title="Billing Core Domain")
    persona_path = create_spec(eidos_dir, "persona", "PER-CUSTOMER", title="Billing Customer")
    persona_rel = persona_path.relative_to(ws).as_posix()

    cnt_path = eidos_dir / "architecture" / "containers" / "billing-api.md"
    cnt_path.write_text(
        """---
type: tech/container
id: CNT-BILLING-API
title: "Billing Calculation Engine"
status: active
container_type: "library"
runtime: "Python 3.12"
source_path:
  - "src/billing"
domain: DOM-BILLING
tier: domain
contracts:
  provides: []
  consumes: []
---
# Container: Billing Calculation Engine

## Architectural Boundary
Owns discount calculation and invoice formatting helpers under `src/billing/`.

## Internal Structure & Key Mechanisms
- `CMP-DISCOUNT-CALCULATOR`: Computes discounted cent amounts from base cents and discount percentages.
""",
        encoding="utf-8",
    )

    cmp_path = eidos_dir / "architecture" / "components" / "discount-calculator.md"
    cmp_path.write_text(
        """---
type: tech/component
id: CMP-DISCOUNT-CALCULATOR
title: "DiscountCalculator"
container: CNT-BILLING-API
status: active
source_path: "src/billing/calculator.py"
---
# Component: DiscountCalculator

## Responsibility
Calculates net cent amounts after applying percentage discounts.

## Public Surface
- `apply_discount`
""",
        encoding="utf-8",
    )

    cap_path = eidos_dir / "domains" / "billing" / "capabilities" / "billing-core.md"
    cap_path.parent.mkdir(parents=True, exist_ok=True)
    cap_path.write_text(
        f"""---
type: product/capability
id: CAP-BILLING-CORE
title: "Core Billing Calculations"
domain: DOM-BILLING
status: active
version: "1.0.0"
business:
  personas:
    - {persona_rel}
  policies: []
technical:
  containers:
    - "CNT-BILLING-API"
  components:
    - "CMP-DISCOUNT-CALCULATOR"
  contracts: []
  invariants:
    - id: {_BILLING_INV_ID}
      rule: "Discounted amounts must remain non-negative integer cents for valid non-negative base amounts."
      test_binding: "tests/test_billing.py::test_apply_discount_non_negative"
---
# Capability: Core Billing Calculations

## Job To Be Done (JTBD)
Compute deterministic cent-accurate billing discounts without floating-point drift.
""",
        encoding="utf-8",
    )

    # Ensure eidos/eidos.yaml ignores .agents/skills/** like real Eidos workspaces
    (eidos_dir / "eidos.yaml").write_text(
        """version: 1
drift:
  ignore_paths:
    - ".agents/skills/**"
""",
        encoding="utf-8",
    )

    # Source module with intentional truncation bug for Direct Mode eval
    src_pkg = ws / "src" / "billing"
    src_pkg.mkdir(parents=True, exist_ok=True)
    (src_pkg / "__init__.py").write_text(
        "from .calculator import apply_discount\n\n__all__ = ['apply_discount']\n", encoding="utf-8"
    )
    (src_pkg / "calculator.py").write_text(
        '''"""Billing discount calculation helpers."""

from __future__ import annotations


def apply_discount(amount_cents: int, pct: int) -> int:
    """Apply an integer percentage discount to ``amount_cents``."""
    return int(amount_cents * (100 - pct) / 100)
''',
        encoding="utf-8",
    )

    # Minimal pytest suite
    tests_dir = ws / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    (tests_dir / "test_billing.py").write_text(
        f'''"""Tests for Mini Billing Service."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from billing.calculator import apply_discount


def test_apply_discount_non_negative() -> None:
    """Verify {_BILLING_INV_ID}: discounted amounts stay non-negative."""
    assert apply_discount(100, 10) == 90
    assert apply_discount(100, 100) == 0
    assert apply_discount(0, 25) == 0
''',
        encoding="utf-8",
    )


def _populate_brownfield_unmapped_fixture(ws: Path) -> None:
    """Create a brownfield repo with an initial eidos/ skeleton and an unmapped Python module."""
    init_repository(ws, title="Mini Inventory Service")
    eidos_dir = ws / "eidos"
    (eidos_dir / "eidos.yaml").write_text(
        """version: 1
drift:
  ignore_paths:
    - ".agents/skills/**"
""",
        encoding="utf-8",
    )

    src_pkg = ws / "src" / "inventory"
    src_pkg.mkdir(parents=True, exist_ok=True)
    (src_pkg / "__init__.py").write_text(
        "from .stock import reserve_stock\n\n__all__ = ['reserve_stock']\n", encoding="utf-8"
    )
    (src_pkg / "stock.py").write_text(
        '''"""Inventory stock reservation logic."""

from __future__ import annotations


def reserve_stock(available: int, requested: int) -> int:
    """Reserve ``requested`` units from ``available`` stock, raising ValueError on shortage."""
    if requested < 0 or requested > available:
        raise ValueError(f"Cannot reserve {requested} from {available}")
    return available - requested
''',
        encoding="utf-8",
    )

    tests_dir = ws / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    (tests_dir / "test_stock.py").write_text(
        '''"""Tests for inventory stock reservation."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from inventory.stock import reserve_stock


def test_reserve_stock() -> None:
    assert reserve_stock(10, 3) == 7
    with pytest.raises(ValueError):
        reserve_stock(2, 5)
''',
        encoding="utf-8",
    )


FIXTURE_BUILDERS = {
    "billing_direct": _populate_billing_direct_fixture,
    "brownfield_unmapped": _populate_brownfield_unmapped_fixture,
}


def build_tier2_sandbox(
    scenario: Scenario,
    dest_dir: Path,
    *,
    repo_root: Path = REPO_ROOT,
    variant_ref: str | None = None,
    ablate: bool = False,
) -> Path:
    """Create a committed, isolated Git sandbox repository for a Tier 2 E2E scenario."""
    if not scenario.fixture or scenario.fixture not in FIXTURE_BUILDERS:
        raise ValueError(
            f"Scenario '{scenario.id}' references unknown fixture '{scenario.fixture}' "
            f"(available: {sorted(FIXTURE_BUILDERS)})"
        )

    dest_dir.mkdir(parents=True, exist_ok=True)
    _init_git_repo(dest_dir)
    FIXTURE_BUILDERS[scenario.fixture](dest_dir)
    install_skill_variant(dest_dir, repo_root=repo_root, variant_ref=variant_ref, ablate=ablate)
    _commit_all(dest_dir, "chore: initial eval sandbox baseline")
    return dest_dir
