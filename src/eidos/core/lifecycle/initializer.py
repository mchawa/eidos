"""Repository initializer: bootstraps living specification skeletons, baseline governance, and gitignore."""

import contextlib
import os
import re
from pathlib import Path

from eidos.core.spec.parser import _parse_spec_content, dump_spec_document
from eidos.core.spec.references import _find_enclosing_git_root
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.assets import render_spec_template
from eidos.core.workspace.project import (
    _has_symlink_loop,
    validate_contained_path,
)
from eidos.core.workspace.safe_fs import safe_mkdir, safe_rmtree, safe_unlink, safe_write_bytes, safe_write_text

_PROJECT_ROOT_MARKERS = (
    ".git",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "Gemfile",
    "CMakeLists.txt",
    "composer.json",
    "mix.exs",
    "src",
)
_PROJECT_ROOT_GLOB_MARKERS = ("*.csproj", "*.fsproj", "*.sln")

_GITHUB_CI_WORKFLOW_TEMPLATE = """name: Eidos Living Spec Drift Gate

on:
  pull_request:

concurrency:
  group: eidos-drift-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: true

permissions:
  contents: read

jobs:
  eidos-drift:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - name: Checkout repository (full history for merge-base diff)
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
        with:
          fetch-depth: 0
          persist-credentials: false

      - name: Install uv
        uses: astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d # v10.4.0

      - name: Validate living specifications
        run: uvx --from eidos-ai eidos validate

      - name: Check spec-to-code drift
        env:
          BASE_REF: ${{ github.base_ref }}
        run: uvx --from eidos-ai eidos drift --base "origin/${BASE_REF}"
"""

_GITLAB_CI_WORKFLOW_TEMPLATE = """# Include this template from your root .gitlab-ci.yml:
#   include:
#     - local: '.gitlab-ci.eidos.yml'

eidos-governance:
  stage: test
  image: ghcr.io/astral-sh/uv:python3.13-bookworm-slim
  variables:
    GIT_DEPTH: "0"
  rules:
    - if: '$CI_PIPELINE_SOURCE == "merge_request_event"'
  script:
    - git fetch origin "$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
    - uvx --from eidos-ai eidos validate
    - uvx --from eidos-ai eidos drift --base "origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
"""

_CI_WORKFLOW_TEMPLATES: dict[str, tuple[str, str]] = {
    "github": (".github/workflows/eidos-drift.yml", _GITHUB_CI_WORKFLOW_TEMPLATE),
    "gitlab": (".gitlab-ci.eidos.yml", _GITLAB_CI_WORKFLOW_TEMPLATE),
}


def _is_explicit_eidos_spec_dir(path: Path, eidos_dir_name: str = "eidos") -> bool:
    """Return True when ``path`` targets an ``eidos/`` specification directory rather than a project root."""
    if path.name != eidos_dir_name:
        return False
    if any((path / m).exists() for m in _PROJECT_ROOT_MARKERS):
        return False
    with contextlib.suppress(OSError):
        if path.is_dir() and any(any(path.glob(pat)) for pat in _PROJECT_ROOT_GLOB_MARKERS):
            return False
    return True


def _ensure_eidos_gitignore(eidos_dir: Path) -> None:
    """Ensure eidos/.gitignore is present and ignores local SQLite cache so host projects remain unpolluted."""
    if eidos_dir.is_symlink() or _has_symlink_loop(eidos_dir):
        raise ValueError(f"Specifications directory '{eidos_dir}' is a symlink; refusing to write '.gitignore'.")
    anchored_eidos = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    enclosing_git = _find_enclosing_git_root(anchored_eidos)
    if enclosing_git is not None and enclosing_git != anchored_eidos:
        validate_contained_path(anchored_eidos, root=enclosing_git, error_cls=ValueError)
    gitignore_path = eidos_dir / ".gitignore"
    validate_contained_path(gitignore_path, root=eidos_dir, error_cls=ValueError)
    with contextlib.suppress(OSError):
        safe_mkdir(eidos_dir, root=eidos_dir, error_cls=ValueError)
    default_content = "# Eidos local index cache\n.cache/\n\n# OS artifacts\n.DS_Store\nThumbs.db\n"
    if not gitignore_path.exists():
        with contextlib.suppress(OSError):
            safe_write_text(gitignore_path, default_content, root=eidos_dir, error_cls=ValueError)
    else:
        with contextlib.suppress(OSError):
            content = gitignore_path.read_text(encoding="utf-8")
            if ".cache" not in content:
                safe_write_text(
                    gitignore_path,
                    f"{content.rstrip()}\n\n# Eidos local index cache\n.cache/\n",
                    root=eidos_dir,
                    error_cls=ValueError,
                )


def init_repository(
    project_dir: Path,
    title: str | None = None,
    eidos_dir_name: str = "eidos",
    force: bool = False,
    ci: str | None = None,
) -> tuple[bool, str, list[Path]]:
    """Initialize a repository with an Eidos living specification skeleton, governance, and optional CI workflow."""
    ci_provider = ci.strip().lower() if ci is not None else None
    if ci_provider is not None and ci_provider not in _CI_WORKFLOW_TEMPLATES:
        supported = ", ".join(sorted(_CI_WORKFLOW_TEMPLATES))
        raise ValueError(f"Unsupported --ci provider '{ci}'. Supported providers: {supported}.")
    if (
        not eidos_dir_name
        or eidos_dir_name in (".", "..")
        or "/" in eidos_dir_name
        or "\\" in eidos_dir_name
        or "\x00" in eidos_dir_name
    ):
        raise ValueError(f"Invalid specifications directory name '{eidos_dir_name}'.")

    if project_dir.is_symlink() or _has_symlink_loop(project_dir):
        raise ValueError(f"Target project path '{project_dir}' is a symbolic link or symlink loop.")
    if project_dir.exists() and not project_dir.is_dir():
        raise ValueError(f"Target project path '{project_dir}' exists and is not a directory.")

    is_explicit_eidos = _is_explicit_eidos_spec_dir(project_dir, eidos_dir_name)
    eidos_dir = project_dir if is_explicit_eidos else project_dir / eidos_dir_name
    repo_root = eidos_dir.parent if is_explicit_eidos else project_dir
    if repo_root.is_symlink() or _has_symlink_loop(repo_root):
        raise ValueError(f"Repository root '{repo_root}' is a symbolic link or symlink loop.")
    if repo_root.exists() and not repo_root.is_dir():
        raise ValueError(f"Repository root '{repo_root}' exists and is not a directory.")
    anchored_repo = repo_root if repo_root.is_absolute() else (Path.cwd() / repo_root)
    anchored_eidos = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    enclosing_git = _find_enclosing_git_root(anchored_repo)
    if enclosing_git is not None and enclosing_git != anchored_repo:
        validate_contained_path(anchored_repo, root=enclosing_git, error_cls=ValueError)
        validate_contained_path(anchored_eidos, root=enclosing_git, error_cls=ValueError)
    validate_contained_path(eidos_dir, root=repo_root, error_cls=ValueError)
    if eidos_dir.exists() and not eidos_dir.is_dir():
        raise ValueError(f"Specifications path '{eidos_dir}' exists and is not a directory.")

    created_files: list[Path] = []

    non_cache_entries = (
        [
            p
            for p in eidos_dir.iterdir()
            if p.name not in (".cache", ".gitignore", ".DS_Store", "Thumbs.db", "eidos.yaml")
        ]
        if eidos_dir.exists()
        else []
    )
    if non_cache_entries and not force:
        return (
            False,
            f"Eidos specifications already exist at '{eidos_dir}'. Use --force to re-initialize.",
            [],
        )

    # Standard Eidos living specification directory skeleton
    skeleton_dirs = [
        eidos_dir / "architecture" / "containers",
        eidos_dir / "architecture" / "components",
        eidos_dir / "architecture" / "contracts",
        eidos_dir / "domains",
        eidos_dir / "policies",
        eidos_dir / "personas",
        eidos_dir / "deltas",
        eidos_dir / "explorations",
        eidos_dir / "memory",
        eidos_dir / "design" / "clients",
        eidos_dir / "design" / "flows",
        eidos_dir / "design" / "systems" / "core" / "components",
    ]

    # Pre-validate all target directories and files before mutating disk so symlink/escape errors leave zero partial writes.
    sys_file = eidos_dir / "system.md"
    sec_file = eidos_dir / "security.md"
    validate_contained_path(sys_file, root=eidos_dir, error_cls=ValueError)
    validate_contained_path(sec_file, root=eidos_dir, error_cls=ValueError)
    validate_contained_path(eidos_dir / ".gitignore", root=eidos_dir, error_cls=ValueError)
    for d in skeleton_dirs:
        validate_contained_path(d, root=eidos_dir, error_cls=ValueError)
        validate_contained_path(d / ".gitkeep", root=eidos_dir, error_cls=ValueError)
    ci_file: Path | None = None
    ci_template_text = ""
    if ci_provider is not None:
        rel_ci_path, ci_template_text = _CI_WORKFLOW_TEMPLATES[ci_provider]
        ci_file = repo_root / rel_ci_path
        validate_contained_path(ci_file, root=repo_root, error_cls=ValueError)

    # Pre-validate rendered system.md and security.md in-memory before mutating disk so dialect/schema errors leave zero partial writes.
    validator = SpecValidator()
    sys_content: str | None = None
    sec_content: str | None = None
    should_write_sec = bool(title) or not sec_file.exists()

    if title:
        clean_title = title.strip()
        raw_slug = re.sub(r"[^A-Z0-9_-]+", "-", (clean_title or "SYSTEM").upper()).strip("-") or "SYSTEM"
        sys_id = raw_slug if raw_slug.startswith("SYS-") else f"SYS-{raw_slug}"
        sys_title = clean_title or sys_id
        sys_heading = re.sub(r"\s+", " ", sys_title).strip() or sys_id
        sys_fm = {
            "type": "product/system",
            "id": sys_id,
            "title": sys_title,
            "status": "draft",
            "archetypes": ["service"],
        }
        sys_body = render_spec_template("product/system", heading=sys_heading)
        sys_content = dump_spec_document(sys_fm, sys_body)
        in_mem_sys = _parse_spec_content(sys_file, sys_content)
        pre_errors = validator.validate_document(in_mem_sys, root_dir=eidos_dir)
        if pre_errors:
            return False, f"Scaffolded specifications failed validation: {'; '.join(pre_errors)}", []

        sec_slug = re.sub(r"^(?:SYS|SEC)-", "", raw_slug).strip("-_") or "SYSTEM"
        sec_id = f"SEC-{sec_slug}"
        sec_title = f"{clean_title} Security Scope" if clean_title else "System Security Scope"
        sec_heading = re.sub(r"\s+", " ", sec_title).strip() or sec_id
    else:
        raw_repo_name = repo_root.name or Path(os.path.normpath(str(anchored_repo))).name
        repo_dir_slug = re.sub(r"[^A-Z0-9_-]+", "-", raw_repo_name.upper()).strip("-_") or "SYSTEM"
        sec_slug = re.sub(r"^(?:SYS|SEC)-", "", repo_dir_slug).strip("-_") or "SYSTEM"
        sec_id = f"SEC-{sec_slug}"
        safe_repo_name = " ".join(re.sub(r"[^A-Za-z0-9 _.-]+", " ", raw_repo_name).split()) or "System"
        sec_title = f"{safe_repo_name} Security Scope"
        sec_heading = re.sub(r"\s+", " ", sec_title).strip() or sec_id

    if should_write_sec:
        sec_fm = {
            "type": "tech/security",
            "id": sec_id,
            "title": sec_title,
            "status": "draft",
            "operating_envelope": {
                "deployment_model": ["service"],
                "privilege_model": (
                    "TBD — define execution user, IAM/OS privilege model, "
                    "and privilege equivalence before marking active."
                ),
            },
            "trusted": [],
            "trust_boundaries": [],
            "out_of_scope": [],
        }
        sec_body = render_spec_template("tech/security", heading=sec_heading)
        sec_content = dump_spec_document(sec_fm, sec_body)
        in_mem_sec = _parse_spec_content(sec_file, sec_content)
        sec_pre_errors = validator.validate_document(in_mem_sec, root_dir=eidos_dir, check_mermaid=False)
        if sec_pre_errors:
            return False, f"Scaffolded specifications failed validation: {'; '.join(sec_pre_errors)}", []

    eidos_existed = eidos_dir.exists()
    cache_existed = (eidos_dir / ".cache").exists()
    newly_created_dirs: list[Path] = []
    newly_created_files: list[Path] = []

    def _record_missing_dirs(target_dir: Path) -> None:
        cur = target_dir
        while True:
            if not cur.exists():
                newly_created_dirs.append(cur)
            if cur == eidos_dir or cur.parent == cur:
                break
            cur = cur.parent

    if not eidos_existed:
        newly_created_dirs.append(eidos_dir)
    for d in skeleton_dirs:
        _record_missing_dirs(d)

    for d in skeleton_dirs:
        safe_mkdir(d, root=eidos_dir, error_cls=ValueError)
        gitkeep = d / ".gitkeep"
        if not gitkeep.exists():
            safe_write_bytes(gitkeep, b"", root=eidos_dir, error_cls=ValueError)
            newly_created_files.append(gitkeep)
        if gitkeep not in created_files:
            created_files.append(gitkeep)

    # Ensure any additional empty leaf directories under eidos_dir are tracked by .gitkeep
    for current_dir, dirnames, filenames in os.walk(eidos_dir):
        p = Path(current_dir)
        dirnames[:] = [dn for dn in dirnames if not (p / dn).is_symlink()]
        if ".cache" in p.parts:
            continue
        if not dirnames and not filenames:
            gitkeep = p / ".gitkeep"
            validate_contained_path(gitkeep, root=eidos_dir, error_cls=ValueError)
            if not gitkeep.exists():
                newly_created_files.append(gitkeep)
            safe_write_bytes(gitkeep, b"", root=eidos_dir, error_cls=ValueError)
            if gitkeep not in created_files:
                created_files.append(gitkeep)

    # Ensure self-contained eidos/.gitignore
    gitignore_file = eidos_dir / ".gitignore"
    gitignore_existed = gitignore_file.exists()
    _ensure_eidos_gitignore(eidos_dir)
    if gitignore_file.exists():
        if not gitignore_existed:
            newly_created_files.append(gitignore_file)
        if gitignore_file not in created_files:
            created_files.append(gitignore_file)

    # Root system.md: scaffold product/system frontmatter when title is provided,
    # otherwise create 0-byte system.md ready for user authoring.
    sys_existed = sys_file.exists()
    if sys_content is not None:
        safe_write_text(sys_file, sys_content, root=eidos_dir, error_cls=ValueError)
        if not sys_existed:
            newly_created_files.append(sys_file)
    elif not sys_existed:
        safe_write_bytes(sys_file, b"", root=eidos_dir, error_cls=ValueError)
        newly_created_files.append(sys_file)
    if sys_file not in created_files:
        created_files.append(sys_file)

    # Root security.md: scaffold tech/security (status: draft, 9-section template) by default,
    # preserving any pre-existing security.md when --force is invoked without --title.
    sec_existed = sec_file.exists()
    if sec_content is not None:
        safe_write_text(sec_file, sec_content, root=eidos_dir, error_cls=ValueError)
        if not sec_existed:
            newly_created_files.append(sec_file)
    if sec_file not in created_files:
        created_files.append(sec_file)

    # Validate directory immediately (including full QuickJS Mermaid verification);
    # roll back any newly created skeleton artifacts on failure.
    report = validator.validate_directory(eidos_dir)
    if not report.is_clean:
        errs = []
        for elist in report.schema_errors.values():
            errs.extend(elist)
        for b in report.broken_references:
            errs.append(f"Broken ref: {b}")
        for f_rm in reversed(newly_created_files):
            with contextlib.suppress(OSError, ValueError):
                safe_unlink(f_rm, root=eidos_dir, missing_ok=True, error_cls=ValueError)
        cache_dir = eidos_dir / ".cache"
        if not cache_existed and cache_dir.is_dir() and not cache_dir.is_symlink():
            with contextlib.suppress(OSError, ValueError):
                safe_rmtree(cache_dir, root=eidos_dir, missing_ok=True, error_cls=ValueError)
        for d_rm in sorted(set(newly_created_dirs), key=lambda p: len(p.parts), reverse=True):
            if d_rm.is_dir() and not d_rm.is_symlink():
                with contextlib.suppress(OSError):
                    if not any(d_rm.iterdir()):
                        d_rm.rmdir()
        return False, f"Scaffolded specifications failed validation: {'; '.join(errs)}", []

    # Optional turnkey CI workflow template (non-destructive unless force=True)
    if ci_file is not None and (not ci_file.exists() or force):
        safe_mkdir(ci_file.parent, root=repo_root, error_cls=ValueError)
        safe_write_text(ci_file, ci_template_text, root=repo_root, error_cls=ValueError)
        created_files.append(ci_file)

    return True, f"Successfully initialized empty Eidos living specification skeleton at '{eidos_dir}'.", created_files
