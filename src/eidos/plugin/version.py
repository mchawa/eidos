"""Semantic Versioning (SemVer 2.0.0) validation, parsing, and status inspection for Eidos CLI and Agent Plugins."""

import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import orjson

import eidos
from eidos import resolve_runtime_version as resolve_runtime_version

PYPI_PACKAGE_JSON_URL = "https://pypi.org/pypi/eidos-ai/json"
PLUGIN_VERSION_FILENAME = "VERSION"
_DEFAULT_URLOPEN = urllib.request.urlopen

# Official SemVer 2.0.0 Regular Expression (RFC 3986 / semver.org)
SEMVER_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)


def is_valid_semver(version: str) -> bool:
    """Check if a string strictly conforms to Semantic Versioning 2.0.0."""
    if not isinstance(version, str):
        return False
    return bool(SEMVER_PATTERN.match(version.strip()))


def parse_semver(version: str) -> tuple[int, int, int, str | None, str | None] | None:
    """Parse a SemVer string into (major, minor, patch, prerelease, build)."""
    if not isinstance(version, str):
        return None
    m = SEMVER_PATTERN.match(version.strip())
    if not m:
        return None
    major = int(m.group(1))
    minor = int(m.group(2))
    patch = int(m.group(3))
    prerelease = m.group(4)
    build = m.group(5)
    return (major, minor, patch, prerelease, build)


def compare_semver(v1: str, v2: str) -> int:
    """Compare two SemVer 2.0.0 strings.

    Returns:
        -1 if v1 < v2
         0 if v1 == v2
         1 if v1 > v2
    """
    p1 = parse_semver(v1)
    p2 = parse_semver(v2)
    if not p1 or not p2:
        raise ValueError(f"Cannot compare invalid semver strings: '{v1}', '{v2}'")

    # 1. Compare (major, minor, patch)
    if p1[:3] < p2[:3]:
        return -1
    elif p1[:3] > p2[:3]:
        return 1

    # 2. Compare pre-release
    # 1.0.0 has higher precedence than 1.0.0-alpha
    pre1, pre2 = p1[3], p2[3]
    if pre1 is None and pre2 is not None:
        return 1
    if pre1 is not None and pre2 is None:
        return -1
    if pre1 is None or pre2 is None:
        return 0

    # Both have pre-release strings
    parts1 = pre1.split(".")
    parts2 = pre2.split(".")
    for part1, part2 in zip(parts1, parts2, strict=False):
        if part1 == part2:
            continue
        is_num1, is_num2 = part1.isdigit(), part2.isdigit()
        if is_num1 and is_num2:
            return -1 if int(part1) < int(part2) else 1
        elif is_num1 and not is_num2:
            return -1
        elif not is_num1 and is_num2:
            return 1
        else:
            return -1 if part1 < part2 else 1

    if len(parts1) < len(parts2):
        return -1
    elif len(parts1) > len(parts2):
        return 1
    return 0


_PEP440_BASE_SEMVER_PATTERN = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
_PEP440_PRERELEASE_PATTERN = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\.?((?:dev|a|alpha|b|beta|rc)\d+)$",
    re.IGNORECASE,
)
_PEP440_POST_TAG_DEV_PATTERN = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.([1-9]\d*)\.dev\d+(?:\+[0-9a-zA-Z._-]+)?$",
    re.IGNORECASE,
)
_PEP440_DEV_SUFFIX_PATTERN = re.compile(r"\.dev\d+(?:\+[0-9a-zA-Z._-]+)?$", re.IGNORECASE)


def normalize_to_semver(version: str) -> str | None:
    """Normalize a SemVer 2.0.0 or PEP 440 version string (e.g. '0.12.1.dev3', 'v0.12.0') to valid SemVer 2.0.0."""
    if not isinstance(version, str):
        return None
    cleaned = version.strip()
    if is_valid_semver(cleaned):
        return cleaned
    if cleaned.startswith(("v", "V")) and is_valid_semver(cleaned[1:]):
        return cleaned[1:]
    m = _PEP440_BASE_SEMVER_PATTERN.match(cleaned)
    if m:
        return f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
    return None


def _to_comparable_semver(version: str) -> str | None:
    """Convert SemVer 2.0.0 or PEP 440 pre-release/dev strings (e.g. '0.20.2.dev3') into pre-release-preserving SemVer."""
    if not isinstance(version, str):
        return None
    cleaned = version.strip()
    if is_valid_semver(cleaned):
        return cleaned
    if cleaned.startswith(("v", "V")) and is_valid_semver(cleaned[1:]):
        return cleaned[1:]
    base_no_local = cleaned.split("+", 1)[0]
    m_pre = _PEP440_PRERELEASE_PATTERN.match(base_no_local)
    if m_pre:
        tag = re.sub(r"([a-zA-Z]+)(\d+)", lambda m: f"{m.group(1).lower()}.{m.group(2)}", m_pre.group(4))
        cand = f"{m_pre.group(1)}.{m_pre.group(2)}.{m_pre.group(3)}-{tag}"
        if is_valid_semver(cand):
            return cand
    return normalize_to_semver(cleaned)


def get_cli_release_semver() -> str:
    """Return the normalized SemVer 2.0.0 string for the running Eidos CLI engine.

    PEP 440 post-tag development versions produced by Git describe / hatch-vcs
    (e.g. ``0.29.1.dev1`` after tag ``v0.29.0``) resolve back to their base
    release SemVer (``0.29.0``) so editable dev checkouts do not fabricate
    unreleased final versions when pinning ``uvx --from eidos-ai==<ver>``.
    """
    pkg_raw = getattr(eidos, "__version__", "0.2.0")
    if isinstance(pkg_raw, str):
        cleaned = pkg_raw.strip()
        m_post_dev = _PEP440_POST_TAG_DEV_PATTERN.fullmatch(cleaned)
        if m_post_dev:
            return f"{m_post_dev.group(1)}.{m_post_dev.group(2)}.{int(m_post_dev.group(3)) - 1}"
        if _PEP440_DEV_SUFFIX_PATTERN.search(cleaned):
            stripped_dev = _PEP440_DEV_SUFFIX_PATTERN.sub("", cleaned).lstrip("vV")
            if "-" in stripped_dev and is_valid_semver(stripped_dev):
                return stripped_dev
            if _PEP440_PRERELEASE_PATTERN.fullmatch(stripped_dev):
                pre_semver = _to_comparable_semver(stripped_dev)
                if pre_semver:
                    return pre_semver
            dev_semver = _to_comparable_semver(cleaned)
            if dev_semver:
                return dev_semver
        if is_valid_semver(cleaned):
            return cleaned
        if _PEP440_PRERELEASE_PATTERN.fullmatch(cleaned.split("+", 1)[0]):
            pre_semver = _to_comparable_semver(cleaned)
            if pre_semver:
                return pre_semver
        normalized_pkg = normalize_to_semver(cleaned)
        if normalized_pkg:
            return normalized_pkg
    return "0.2.0"


def get_bundled_plugin_version(bundle_dir: Path | None = None) -> str:
    """Return the decoupled bundled Agent Plugin SemVer from ``assets/plugin_reference/VERSION``.

    The Agent Skills bundle is versioned independently of ``eidos.__version__``
    so CLI-only releases do not force unnecessary skill updates across
    repositories. Falls back to ``get_cli_release_semver()`` only when
    ``VERSION`` is absent or unreadable.
    """
    from eidos.core.workspace.assets import get_assets_path

    try:
        root = bundle_dir if bundle_dir is not None else get_assets_path("plugin_reference")
        version_file = root / PLUGIN_VERSION_FILENAME
        if version_file.is_file():
            raw = version_file.read_text(encoding="utf-8").strip()
            if is_valid_semver(raw):
                return raw
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        pass
    return get_cli_release_semver()


def _resolve_plugin_root(project_dir: Path | None = None) -> Path:
    """Resolve the enclosing Git root for plugin operations in monorepos."""
    from eidos.core.workspace.project import _has_eidos_markers, find_git_root, find_repo_root

    base_dir = (project_dir or Path.cwd()).resolve()
    git_root = find_git_root(base_dir)
    if project_dir is None:
        return git_root or base_dir
    if git_root is not None and git_root != base_dir:
        sub_root = find_repo_root(base_dir)
        if sub_root != git_root and _has_eidos_markers(sub_root / "eidos"):
            return git_root
    return base_dir


def _resolve_installed_eidos_skill_dir(
    project_dir: Path | None = None,
) -> tuple[Path, Path | None]:
    """Resolve (plugin_dir, skill_dir) for an installed Eidos skill at the enclosing Git root."""
    from eidos.plugin.skills_lock import EIDOS_SKILL_NAME, NATIVE_CUSTOM_SKILLS_DIRS

    root = _resolve_plugin_root(project_dir=project_dir)
    skill_dirs = list(dict.fromkeys([".agents/skills", *NATIVE_CUSTOM_SKILLS_DIRS.values()]))

    for skills_rel in skill_dirs:
        skills_dir = root / skills_rel
        pdir = skills_dir.parent
        if pdir.is_symlink() or skills_dir.is_symlink():
            continue
        skill_dir = skills_dir / EIDOS_SKILL_NAME
        if skills_rel == ".agents/skills" and skill_dir.is_symlink():
            continue
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_file() and not skill_md.is_symlink():
            return pdir, skill_dir

    return root / ".agents", None


def get_installed_plugin_version(project_dir: Path | None = None) -> str | None:
    """Retrieve installed plugin version from project-scoped `eidos/SKILL.md` frontmatter."""
    from eidos.plugin.skills_lock import read_installed_skill_version

    _plugin_dir, skill_dir = _resolve_installed_eidos_skill_dir(project_dir=project_dir)
    if skill_dir is None:
        return None
    return read_installed_skill_version(skill_dir / "SKILL.md")


def _collect_diverged_or_skipped_skills(root: Path, *, check_disk: bool = True) -> list[str]:
    """Return repository-relative paths of locally modified or diverged Eidos skill files."""
    from eidos.plugin.installer import (
        ACTIVE_EIDOS_SKILLS,
        _all_known_custom_skill_dirs,
        _compute_sha256,
        _is_canonical_skill_symlink,
        locate_plugin_bundle,
    )
    from eidos.plugin.skills_lock import EIDOS_SKILL_NAME, compute_skill_folder_hash, read_skills_lock

    flagged: set[str] = set()

    if not check_disk:
        lock_data = read_skills_lock(root)
        eidos_entry = (lock_data.get("skills") or {}).get(EIDOS_SKILL_NAME)
        expected_hash = eidos_entry.get("computedHash") if isinstance(eidos_entry, dict) else None
        if isinstance(expected_hash, str) and expected_hash.strip():
            _pdir, skill_dir = _resolve_installed_eidos_skill_dir(project_dir=root)
            if skill_dir is not None and compute_skill_folder_hash(skill_dir) != expected_hash.strip():
                try:
                    rel = (skill_dir / "SKILL.md").relative_to(root).as_posix()
                except ValueError:
                    rel = f".agents/skills/{EIDOS_SKILL_NAME}/SKILL.md"
                flagged.add(rel)
        return sorted(flagged)

    try:
        bundle_skills = locate_plugin_bundle() / "skills"
    except FileNotFoundError:
        return sorted(flagged)

    if not bundle_skills.is_dir():
        return sorted(flagged)

    for skills_rel in (".agents/skills", *_all_known_custom_skill_dirs()):
        skills_dir = root / skills_rel
        pdir = skills_dir.parent
        if pdir.is_symlink() or skills_dir.is_symlink() or not skills_dir.is_dir():
            continue
        for skill_name in ACTIVE_EIDOS_SKILLS:
            installed_skill_dir = skills_dir / skill_name
            if not installed_skill_dir.exists():
                continue
            if skills_rel != ".agents/skills" and _is_canonical_skill_symlink(installed_skill_dir, root):
                continue
            if skills_rel == ".agents/skills" and installed_skill_dir.is_symlink():
                continue
            bundled_skill_dir = bundle_skills / skill_name
            if not bundled_skill_dir.is_dir():
                continue
            for bundled_file in sorted(bundled_skill_dir.rglob("*")):
                if not bundled_file.is_file() or bundled_file.name.startswith("."):
                    continue
                rel_in_skill = bundled_file.relative_to(bundled_skill_dir).as_posix()
                installed_file = installed_skill_dir / rel_in_skill
                if (
                    installed_file.is_symlink()
                    or not installed_file.is_file()
                    or _compute_sha256(installed_file) != _compute_sha256(bundled_file)
                ):
                    flagged.add(f"{skills_rel}/{skill_name}/{rel_in_skill}")

    return sorted(flagged)


def _discover_installed_targets(root: Path) -> list[str]:
    """Resolve sorted installed target slugs from root `AGENTS.md` managed block and on-disk skill directories."""
    import contextlib

    from eidos.plugin.managed_block import read_managed_block
    from eidos.plugin.skills_lock import EIDOS_SKILL_NAME, NATIVE_CUSTOM_SKILLS_DIRS

    installed_targets: set[str] = set()
    agents_skills_recorded = False

    agents_md = root / "AGENTS.md"
    if agents_md.is_file() and not agents_md.is_symlink():
        with contextlib.suppress(ValueError, OSError, UnicodeDecodeError):
            block = read_managed_block(agents_md, "agents-md")
            if block is not None and block.targets:
                for t_name, s_dir in block.targets.items():
                    installed_targets.add(t_name)
                    if s_dir == ".agents/skills":
                        agents_skills_recorded = True

    for t_name, skills_rel in NATIVE_CUSTOM_SKILLS_DIRS.items():
        if (
            t_name not in installed_targets
            and not (root / skills_rel).is_symlink()
            and (root / skills_rel / EIDOS_SKILL_NAME / "SKILL.md").is_file()
        ):
            installed_targets.add(t_name)

    if (
        not agents_skills_recorded
        and not installed_targets
        and not (root / ".agents").is_symlink()
        and not (root / ".agents" / "skills").is_symlink()
        and not (root / ".agents" / "skills" / EIDOS_SKILL_NAME).is_symlink()
        and (root / ".agents" / "skills" / EIDOS_SKILL_NAME / "SKILL.md").is_file()
    ):
        installed_targets.add("antigravity")

    return sorted(installed_targets)


def check_plugin_version_status(project_dir: Path | None = None) -> dict[str, Any]:
    """Check version and skill integrity status between bundled plugin and installed project plugin."""
    root = _resolve_plugin_root(project_dir=project_dir)
    target_dir, _skill_dir = _resolve_installed_eidos_skill_dir(project_dir=root)

    bundled = get_bundled_plugin_version()
    installed = get_installed_plugin_version(project_dir=root)
    skipped_files: list[str] = []

    if installed is None:
        status = "not_installed"
        status_text = "Not installed in project"
    elif not is_valid_semver(installed):
        status = "invalid"
        status_text = f"Installed version '{installed}' is invalid SemVer"
    else:
        cmp = compare_semver(installed, bundled)
        skipped_files = _collect_diverged_or_skipped_skills(root, check_disk=(cmp == 0))
        if skipped_files:
            status = "modified"
            status_text = "Modified locally (run 'eidos plugin install <target> --force' to reconcile)"
        elif cmp == 0:
            status = "up_to_date"
            status_text = "Up to date"
        elif cmp < 0:
            status = "outdated"
            status_text = f"Outdated (Update available: {bundled})"
        else:
            status = "newer"
            status_text = f"Newer than bundled ({installed} > {bundled})"

    installed_targets = _discover_installed_targets(root) if installed is not None else []

    return {
        "project_dir": root,
        "plugin_dir": target_dir,
        "is_installed": installed is not None,
        "bundled_version": bundled,
        "installed_version": installed,
        "status": status,
        "status_text": status_text,
        "skipped_files": skipped_files,
        "installed_targets": installed_targets,
    }


def check_cli_update_status(
    current_version: str | None = None,
    pypi_url: str = PYPI_PACKAGE_JSON_URL,
    timeout: float = 2.0,
    *,
    allow_network: bool = True,
) -> dict[str, Any]:
    """Check PyPI for newer releases of eidos-ai using stdlib urllib.request and SemVer 2.0.0 comparison."""
    raw_ver = current_version if current_version is not None else getattr(eidos, "__version__", "0.2.0")
    installed_raw = str(raw_ver).strip() or "0.2.0"
    installed_semver = _to_comparable_semver(installed_raw)

    no_update_env = os.environ.get("EIDOS_NO_UPDATE_CHECK", "").strip().lower() in ("1", "true", "yes", "on")
    force_update_env = os.environ.get("EIDOS_FORCE_UPDATE_CHECK", "").strip().lower() in ("1", "true", "yes", "on")
    if no_update_env or (not allow_network and not force_update_env):
        return {
            "ok": True,
            "status": "offline",
            "installed_version": installed_raw,
            "latest_version": None,
            "update_available": False,
            "upgrade_command": None,
            "status_text": f"Update check skipped (v{installed_raw} installed)",
        }

    if (
        "PYTEST_CURRENT_TEST" in os.environ
        and urllib.request.urlopen is _DEFAULT_URLOPEN
        and current_version is None
        and pypi_url == PYPI_PACKAGE_JSON_URL
        and not force_update_env
    ):
        return {
            "ok": True,
            "status": "offline",
            "installed_version": installed_raw,
            "latest_version": None,
            "update_available": False,
            "upgrade_command": None,
            "status_text": f"Unable to reach PyPI (v{installed_raw} installed)",
        }

    if not isinstance(pypi_url, str) or not pypi_url.strip().startswith(("https://", "http://")):
        return {
            "ok": True,
            "status": "offline",
            "installed_version": installed_raw,
            "latest_version": None,
            "update_available": False,
            "upgrade_command": None,
            "status_text": f"Invalid update URL scheme (v{installed_raw} installed)",
        }

    try:
        req = urllib.request.Request(
            pypi_url.strip(),
            headers={
                "Accept": "application/json",
                "User-Agent": f"eidos-ai/{installed_raw}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read(2 * 1024 * 1024)
        payload = orjson.loads(raw_body)
        info = payload.get("info") if isinstance(payload, dict) else None
        latest_raw = str(info.get("version", "")).strip() if isinstance(info, dict) else ""
        latest_semver = _to_comparable_semver(latest_raw)
        if not latest_raw or not latest_semver or not installed_semver:
            return {
                "ok": True,
                "status": "offline",
                "installed_version": installed_raw,
                "latest_version": latest_raw or None,
                "update_available": False,
                "upgrade_command": None,
                "status_text": f"Unable to parse latest PyPI version (v{installed_raw} installed)",
            }

        cmp = compare_semver(installed_semver, latest_semver)
        if cmp < 0:
            return {
                "ok": True,
                "status": "update_available",
                "installed_version": installed_raw,
                "latest_version": latest_raw,
                "update_available": True,
                "upgrade_command": "uv tool upgrade eidos-ai",
                "status_text": (
                    f"Update available: v{installed_raw} -> v{latest_raw} "
                    "(Run 'uv tool upgrade eidos-ai' or 'pip install -U eidos-ai')"
                ),
            }
        if cmp == 0:
            return {
                "ok": True,
                "status": "up_to_date",
                "installed_version": installed_raw,
                "latest_version": latest_raw,
                "update_available": False,
                "upgrade_command": None,
                "status_text": f"Up to date (v{installed_raw})",
            }
        return {
            "ok": True,
            "status": "newer",
            "installed_version": installed_raw,
            "latest_version": latest_raw,
            "update_available": False,
            "upgrade_command": None,
            "status_text": f"Ahead of latest PyPI release (v{installed_raw} > v{latest_raw})",
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, orjson.JSONDecodeError):
        return {
            "ok": True,
            "status": "offline",
            "installed_version": installed_raw,
            "latest_version": None,
            "update_available": False,
            "upgrade_command": None,
            "status_text": f"Unable to reach PyPI (v{installed_raw} installed)",
        }
