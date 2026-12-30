"""Semantic Versioning (SemVer 2.0.0) validation, parsing, and status inspection for Eidos CLI and Agent Plugins."""

from __future__ import annotations

import contextlib
import http.client
import os
import re
import stat
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import orjson

import eidos
from eidos import resolve_runtime_version as resolve_runtime_version
from eidos.core.workspace.project import _safe_resolve_or_none

PYPI_PACKAGE_JSON_URL = "https://pypi.org/pypi/eidos-ai/json"
PLUGIN_VERSION_FILENAME = "VERSION"
EIDOS_SKILL_NAME = "eidos"
EIDOS_SKILL_NAMES: tuple[str, ...] = ("eidos", "eidos-spec", "eidos-plan", "eidos-ops", "eidos-memory")
SKILLS_LOCK_FILENAME = "skills-lock.json"
_SKILL_STATUS_PRECEDENCE: dict[str, int] = {
    "invalid": 4,
    "cli_too_old": 3,
    "outdated": 2,
    "newer": 1,
    "up_to_date": 0,
}
_EXCLUDED_SKILL_ROOT_DIRS: frozenset[str] = frozenset({".git", ".venv", ".cache"})
_DEFAULT_URLOPEN = urllib.request.urlopen

# Official SemVer 2.0.0 Regular Expression (RFC 3986 / semver.org)
SEMVER_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$",
    re.ASCII,
)


def is_valid_semver(version: str) -> bool:
    """Check if a string strictly conforms to Semantic Versioning 2.0.0."""
    return isinstance(version, str) and bool(SEMVER_PATTERN.match(version.strip()))


def parse_semver(version: str) -> tuple[int, int, int, str | None, str | None] | None:
    """Parse a SemVer string into (major, minor, patch, prerelease, build)."""
    m = SEMVER_PATTERN.match(version.strip()) if isinstance(version, str) else None
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5))


def compare_semver(v1: str, v2: str) -> int:
    """Compare two SemVer 2.0.0 strings, returning -1, 0, or 1."""
    p1, p2 = parse_semver(v1), parse_semver(v2)
    if not p1 or not p2:
        raise ValueError(f"Cannot compare invalid semver strings: '{v1}', '{v2}'")
    if p1[:3] != p2[:3]:
        return -1 if p1[:3] < p2[:3] else 1
    pre1, pre2 = p1[3], p2[3]
    if pre1 is None or pre2 is None:
        return 0 if pre1 == pre2 else (1 if pre1 is None else -1)
    parts1, parts2 = pre1.split("."), pre2.split(".")
    for part1, part2 in zip(parts1, parts2, strict=False):
        if part1 == part2:
            continue
        n1, n2 = part1.isascii() and part1.isdigit(), part2.isascii() and part2.isdigit()
        if n1 and n2:
            return -1 if int(part1) < int(part2) else 1
        if n1 != n2:
            return -1 if n1 else 1
        return -1 if part1 < part2 else 1
    return (len(parts1) > len(parts2)) - (len(parts1) < len(parts2))


_PEP440_BASE_SEMVER_PATTERN = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)", re.ASCII)
_PEP440_PRERELEASE_PATTERN = re.compile(
    r"^v?(?P<maj>\d+)\.(?P<min>\d+)\.(?P<pat>\d+)"
    r"(?:"
    r"[._-]?(?P<pre_kind>alpha|beta|preview|pre|rc|a|b|c)(?:[._-]?(?P<pre_num>\d+))?(?P<has_pre_dev>[._-]?dev(?:[._-]?(?P<pre_dev>\d+))?)?"
    r"|[._-]?dev(?:[._-]?(?P<dev_only>\d+))?"
    r")$",
    re.IGNORECASE | re.ASCII,
)
_PEP440_REST_SUFFIX_PATTERN = re.compile(
    r"^(?:[._-]?(?:alpha|beta|preview|pre|rc|a|b|c)(?:[._-]?\d+)?)?"
    r"(?:-\d+|[._-]?(?:post|rev|r)(?:[._-]?\d+)?)?"
    r"(?:[._-]?dev(?:[._-]?\d+)?)?"
    r"(?:\+[0-9a-zA-Z._-]+)?$",
    re.IGNORECASE | re.ASCII,
)
_PEP440_STAGE_MAP: dict[str, tuple[str, str, str]] = {
    "a": ("pre-alpha", "pre-0a", "a"),
    "alpha": ("pre-alpha", "pre-0a", "alpha"),
    "b": ("pre-beta", "pre-az", "b"),
    "beta": ("pre-beta", "pre-az", "beta"),
    "c": ("pre-rc", "pre-bz", "rc"),
    "rc": ("pre-rc", "pre-bz", "rc"),
    "pre": ("pre-rc", "pre-bz", "rc"),
    "preview": ("pre-rc", "pre-bz", "rc"),
}
_PEP440_COMPARABLE_PATTERN = re.compile(
    r"^v?(?P<maj>0|[1-9]\d*)\.(?P<min>0|[1-9]\d*)\.(?P<pat>0|[1-9]\d*)"
    r"(?:(?P<pre_sep>[._-]?)(?P<pre_kind>alpha|beta|preview|pre|rc|a|b|c)(?:[._-]?(?P<pre_num>\d+))?)?"
    r"(?:(?P<post_sep>[._-]?)(?P<post_kind>post|rev|r)(?:[._-]?(?P<post_num>\d+))?)?"
    r"(?:[._-]?(?P<dev_kind>dev)(?:[._-]?(?P<dev_num>\d+))?)?$",
    re.IGNORECASE | re.ASCII,
)
_LOCAL_META_PATTERN = re.compile(r"^[0-9a-zA-Z._-]+$", re.ASCII)
_PEP440_POST_TAG_DEV_PATTERN = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.([1-9]\d*)\.dev\d+(?:\+[0-9a-zA-Z._-]+)?$",
    re.IGNORECASE | re.ASCII,
)
_PEP440_DEV_SUFFIX_PATTERN = re.compile(r"\.dev\d*(?:\+[0-9a-zA-Z._-]+)?$", re.IGNORECASE | re.ASCII)


def normalize_to_semver(version: str) -> str | None:
    """Normalize a SemVer 2.0.0 or PEP 440 version string (e.g. '0.12.1.dev3', 'v0.12.0') to valid SemVer 2.0.0."""
    if not isinstance(version, str):
        return None
    cleaned = version.strip()
    if is_valid_semver(cleaned):
        return cleaned
    if cleaned.startswith(("v", "V")):
        unprefixed = cleaned[1:].strip()
        if is_valid_semver(unprefixed):
            return unprefixed
    base_check = cleaned.split("+", 1)[0].lstrip("vV")
    m_plain = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", base_check, re.ASCII)
    if m_plain and any(len(g) > 1 and g.startswith("0") for g in m_plain.groups()):
        return None
    m = _PEP440_BASE_SEMVER_PATTERN.match(cleaned)
    if m:
        rest = cleaned[m.end() :]
        if not rest or _PEP440_REST_SUFFIX_PATTERN.match(rest):
            return f"{int(m.group(1))}.{int(m.group(2))}.{int(m.group(3))}"
    return None


def _pep440_to_release_semver(version: str) -> str | None:
    """Convert a bare PEP 440 pre-release or dev string into display SemVer (e.g. '0.29.0a1' -> '0.29.0-a.1')."""
    m_pre = _PEP440_PRERELEASE_PATTERN.match(version.strip().split("+", 1)[0])
    if not m_pre:
        return None
    maj, minor, pat = int(m_pre.group("maj")), int(m_pre.group("min")), int(m_pre.group("pat"))
    pre_kind = m_pre.group("pre_kind")
    if pre_kind is not None and m_pre.group("has_pre_dev") is None:
        disp_stage = _PEP440_STAGE_MAP[pre_kind.lower()][2]
        cand = f"{maj}.{minor}.{pat}-{disp_stage}.{int(m_pre.group('pre_num') or '0')}"
    elif pre_kind is None:
        cand = f"{maj}.{minor}.{pat}-dev.{int(m_pre.group('dev_only') or '0')}"
    else:
        return None
    return cand if is_valid_semver(cand) else None


def _to_comparable_semver(version: str) -> str | None:
    """Convert SemVer 2.0.0 or PEP 440 pre/post/dev strings into precedence-preserving SemVer 2.0.0."""
    if not isinstance(version, str) or not (cleaned := version.strip()):
        return None
    if "+" in cleaned:
        base_no_local, local_part = cleaned.split("+", 1)
        if not local_part or not _LOCAL_META_PATTERN.fullmatch(local_part):
            return None
    else:
        base_no_local = cleaned

    m_pep = _PEP440_COMPARABLE_PATTERN.fullmatch(base_no_local)
    if m_pep:
        maj, minor, pat = int(m_pep.group("maj")), int(m_pep.group("min")), int(m_pep.group("pat"))
        pre_kind, post_kind, dev_kind = m_pep.group("pre_kind"), m_pep.group("post_kind"), m_pep.group("dev_kind")
        if pre_kind is None and post_kind is None and dev_kind is None:
            return f"{maj}.{minor}.{pat}"
        if pre_kind is not None:
            stage, zero_dev_stage, _ = _PEP440_STAGE_MAP[pre_kind.lower()]
            pre_num_raw = m_pep.group("pre_num")
            if pre_num_raw is None and post_kind is None and dev_kind is None and m_pep.group("pre_sep") == "-":
                cand = f"{maj}.{minor}.{pat}-{stage}"
                return cand if is_valid_semver(cand) else None
            pre_n = int(pre_num_raw or "0")
            if post_kind is not None:
                post_n = int(m_pep.group("post_num") or "0")
                if dev_kind is not None:
                    dev_n = int(m_pep.group("dev_num") or "0")
                    post_tag = f"0post.dev.{dev_n}" if post_n == 0 else f"post.{post_n - 1}.zdev.{dev_n}"
                else:
                    post_tag = f"post.{post_n}"
                tag = f"{stage}.{pre_n}.{post_tag}"
            elif dev_kind is not None:
                dev_n = int(m_pep.group("dev_num") or "0")
                tag = f"{zero_dev_stage}.dev.{dev_n}" if pre_n == 0 else f"{stage}.{pre_n - 1}.zdev.{dev_n}"
            else:
                tag = f"{stage}.{pre_n}"
            cand = f"{maj}.{minor}.{pat}-{tag}"
            return cand if is_valid_semver(cand) else None
        if post_kind is not None:
            post_n = int(m_pep.group("post_num") or "0")
            if dev_kind is not None:
                dev_n = int(m_pep.group("dev_num") or "0")
                post_tag = f"0.0post.dev.{dev_n}" if post_n == 0 else f"0.post.{post_n - 1}.zdev.{dev_n}"
            else:
                post_tag = f"0.post.{post_n}"
            cand = f"{maj}.{minor}.{pat + 1}-{post_tag}"
            return cand if is_valid_semver(cand) else None
        cand = f"{maj}.{minor}.{pat}-dev.{int(m_pep.group('dev_num') or '0')}"
        return cand if is_valid_semver(cand) else None

    semver_cand = cleaned[1:].strip() if cleaned.startswith(("v", "V")) else cleaned
    parsed = parse_semver(semver_cand)
    if parsed is not None:
        maj, minor, pat, prerelease, _ = parsed
        if prerelease is None:
            return f"{maj}.{minor}.{pat}"
        parts = prerelease.split(".")
        first = parts[0]
        if first.isdigit():
            parts[0] = str(int(first) + 1)
        elif first.lower() == "dev":
            parts[0] = "dev"
        elif first.lower() in _PEP440_STAGE_MAP:
            parts[0] = _PEP440_STAGE_MAP[first.lower()][0]
        else:
            parts[0] = f"pre-{first}"
        cand = f"{maj}.{minor}.{pat}-{'.'.join(parts)}"
        return cand if is_valid_semver(cand) else semver_cand
    return normalize_to_semver(cleaned)


def get_cli_release_semver() -> str:
    """Return the normalized SemVer 2.0.0 string for the running Eidos CLI engine."""
    pkg_raw = getattr(eidos, "__version__", "0.2.0")
    if not isinstance(pkg_raw, str):
        return "0.2.0"
    cleaned = pkg_raw.strip()
    m_post_dev = _PEP440_POST_TAG_DEV_PATTERN.fullmatch(cleaned)
    if m_post_dev:
        return f"{m_post_dev.group(1)}.{m_post_dev.group(2)}.{int(m_post_dev.group(3)) - 1}"
    if _PEP440_DEV_SUFFIX_PATTERN.search(cleaned):
        stripped = _PEP440_DEV_SUFFIX_PATTERN.sub("", cleaned).lstrip("vV")
        if "-" in stripped and is_valid_semver(stripped):
            return stripped
        if _PEP440_PRERELEASE_PATTERN.fullmatch(stripped) and (pre := _pep440_to_release_semver(stripped)):
            return pre
        if dev := _pep440_to_release_semver(cleaned):
            return dev
    if is_valid_semver(cleaned):
        return cleaned
    if _PEP440_PRERELEASE_PATTERN.fullmatch(cleaned.split("+", 1)[0]) and (pre := _pep440_to_release_semver(cleaned)):
        return pre
    return normalize_to_semver(cleaned) or "0.2.0"


def get_bundled_plugin_version(bundle_dir: Path | None = None) -> str:
    """Return the decoupled expected Agent Skill SemVer from ``assets/onboarding/VERSION``."""
    from eidos.core.workspace.assets import get_onboarding_assets_dir

    try:
        root = bundle_dir if bundle_dir is not None else get_onboarding_assets_dir()
        version_file = root / PLUGIN_VERSION_FILENAME
        if version_file.is_file():
            raw = version_file.read_text(encoding="utf-8").strip()
            if is_valid_semver(raw):
                return raw
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        pass
    return get_cli_release_semver()


def resolve_plugin_root(project_dir: Path | None = None) -> Path:
    """Resolve the enclosing Git root for plugin operations in monorepos."""
    from eidos.core.workspace.project import _has_eidos_markers, find_git_root, find_repo_root

    raw_base = project_dir or Path.cwd()
    base_dir = _safe_resolve_or_none(raw_base) or raw_base
    git_root = find_git_root(base_dir)
    if project_dir is None:
        return git_root or base_dir
    if git_root is not None and git_root != base_dir:
        sub_root = find_repo_root(base_dir)
        if sub_root != git_root and _has_eidos_markers(sub_root / "eidos"):
            return git_root
    return base_dir


_resolve_plugin_root = resolve_plugin_root


def _is_symlink_or_inaccessible(path: Path) -> bool:
    """Return True when ``path`` is a symlink/junction or cannot be lstat'd (fail-closed across Python 3.11-3.15)."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    is_junc = getattr(path, "is_junction", None)
    if callable(is_junc):
        try:
            return bool(is_junc())
        except (OSError, ValueError):
            return True
    return False


def _safe_is_dir(path: Path) -> bool:
    """Return ``path.is_dir()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.is_dir()
    return False


def _safe_is_file(path: Path) -> bool:
    """Return ``path.is_file()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.is_file()
    return False


def _has_symlink_segment(root: Path, rel_path: str | Path) -> bool:
    """Return True if any segment from ``root`` through ``rel_path`` is a symlink, unreadable, or escapes ``root``."""
    rel = Path(str(rel_path).replace("\\", "/"))
    if rel.is_absolute():
        return True
    cur = root
    for part in rel.parts:
        if part in ("", "."):
            continue
        if part == "..":
            return True
        cur = cur / part
        if _is_symlink_or_inaccessible(cur):
            return True
    return False


def has_eidos_skills_lock_entry(root: Path, *, skill_name: str | None = None) -> bool:
    """Return True strictly when non-symlink root ``skills-lock.json`` records an Eidos skill (or ``skill_name``)."""
    if _is_symlink_or_inaccessible(root):
        return False
    lock_path = root / SKILLS_LOCK_FILENAME
    if _is_symlink_or_inaccessible(lock_path) or not _safe_is_file(lock_path):
        return False
    root_res, lock_res = _safe_resolve_or_none(root), _safe_resolve_or_none(lock_path)
    if root_res is not None and (lock_res is None or not lock_res.is_relative_to(root_res)):
        return False
    try:
        data = orjson.loads(lock_path.read_bytes())
    except (OSError, orjson.JSONDecodeError):
        return False
    skills = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(skills, dict):
        return False
    if skill_name is not None:
        return skill_name in skills
    return any(name in skills for name in EIDOS_SKILL_NAMES)


def _discover_installed_eidos_skills(root: Path) -> list[Path]:
    """Return all contained non-symlinked ``SKILL.md`` paths across ``.agents/skills/`` and ``.<client>/skills/``."""
    root_res = _safe_resolve_or_none(root)
    if root_res is None:
        return []

    skill_roots: list[Path] = []
    if not _has_symlink_segment(root, ".agents/skills"):
        canonical_skills_dir = root / ".agents" / "skills"
        if _safe_is_dir(canonical_skills_dir):
            skill_roots.append(canonical_skills_dir)

    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []
    for entry in entries:
        name = entry.name
        if (
            not name.startswith(".")
            or name == ".agents"
            or name in _EXCLUDED_SKILL_ROOT_DIRS
            or _is_symlink_or_inaccessible(entry)
            or not _safe_is_dir(entry)
        ):
            continue
        skills_dir = entry / "skills"
        if _is_symlink_or_inaccessible(skills_dir) or not _safe_is_dir(skills_dir):
            continue
        skill_roots.append(skills_dir)

    discovered: list[Path] = []
    seen_resolved: set[Path] = set()
    for skill_name in EIDOS_SKILL_NAMES:
        for skills_root in skill_roots:
            skill_dir = skills_root / skill_name
            if _is_symlink_or_inaccessible(skill_dir) or not _safe_is_dir(skill_dir):
                continue
            skill_md = skill_dir / "SKILL.md"
            if _is_symlink_or_inaccessible(skill_md) or not _safe_is_file(skill_md):
                continue
            md_res = _safe_resolve_or_none(skill_md)
            if md_res is None or not md_res.is_relative_to(root_res) or md_res in seen_resolved:
                continue
            seen_resolved.add(md_res)
            discovered.append(skill_md)
    return discovered


def find_installed_eidos_skill(project_dir: Path | None = None, *, resolve_git_root: bool = True) -> Path | None:
    """Locate installed ``eidos/SKILL.md`` (or companion ``EIDOS_SKILL_NAMES``) in ``.agents/skills/`` or ``.<client>/skills/``."""
    if project_dir is not None and _is_symlink_or_inaccessible(project_dir):
        return None
    raw_dir = project_dir or Path.cwd()
    root = (
        _resolve_plugin_root(project_dir=project_dir)
        if resolve_git_root
        else (_safe_resolve_or_none(raw_dir) or raw_dir)
    )
    installed = _discover_installed_eidos_skills(root)
    return installed[0] if installed else None


def has_installed_eidos_skill(project_dir: Path | None = None, *, resolve_git_root: bool = True) -> bool:
    """Return True if a valid contained Eidos skill is installed in the repository."""
    return find_installed_eidos_skill(project_dir=project_dir, resolve_git_root=resolve_git_root) is not None


def _parse_skill_semver_field(meta: dict[str, Any], key: str) -> tuple[str | None, str | None]:
    raw = meta[key]
    if not isinstance(raw, str) or not raw.strip():
        val = None if raw is None else str(raw)
        return val, f"'metadata.{key}' must be a non-empty SemVer string (got {type(raw).__name__})"
    cleaned = raw.strip()
    if not is_valid_semver(cleaned):
        return cleaned, f"'metadata.{key}' ('{cleaned}') is not valid SemVer 2.0.0"
    return cleaned, None


def read_skill_version_metadata(skill_md: Path) -> tuple[str | None, str | None, str | None]:
    """Parse ``metadata.version`` and optional ``metadata.min_cli_version`` from ``SKILL.md`` frontmatter."""
    from eidos.core.spec.parser import extract_frontmatter

    try:
        raw_text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, None, f"unreadable SKILL.md ({exc})"
    fm, _body, fm_err = extract_frontmatter(raw_text)
    if fm_err is not None or not isinstance(fm, dict):
        return None, None, fm_err or "missing or malformed YAML frontmatter"
    meta = fm.get("metadata")
    if not isinstance(meta, dict):
        return None, None, "missing 'metadata' mapping in SKILL.md frontmatter"
    if "version" not in meta:
        return None, None, "missing 'metadata.version' in SKILL.md frontmatter"
    installed_ver, ver_err = _parse_skill_semver_field(meta, "version")
    if ver_err is not None:
        return installed_ver, None, ver_err
    min_cli_ver: str | None = None
    if "min_cli_version" in meta:
        min_cli_ver, min_err = _parse_skill_semver_field(meta, "min_cli_version")
        if min_err is not None:
            return installed_ver, min_cli_ver, min_err
    return installed_ver, min_cli_ver, None


def get_installed_plugin_version(project_dir: Path | None = None) -> str | None:
    """Retrieve installed skill ``metadata.version`` string from project-scoped ``eidos/SKILL.md``."""
    skill_md = find_installed_eidos_skill(project_dir=project_dir)
    if skill_md is None:
        return None
    installed_ver, _min_cli, _err = read_skill_version_metadata(skill_md)
    return installed_ver


def _discover_sibling_eidos_skills(primary_skill_md: Path, root: Path) -> list[Path]:
    """Return ``primary_skill_md`` followed by all other contained installed Eidos skills across client directories."""
    root_res = _safe_resolve_or_none(root)
    if root_res is None:
        return [primary_skill_md]
    primary_res = _safe_resolve_or_none(primary_skill_md)
    discovered: list[Path] = [primary_skill_md]
    seen_resolved: set[Path] = {primary_res} if primary_res is not None else set()
    for candidate in _discover_installed_eidos_skills(root):
        cand_res = _safe_resolve_or_none(candidate)
        if cand_res is not None and cand_res in seen_resolved:
            continue
        if cand_res is not None:
            seen_resolved.add(cand_res)
        discovered.append(candidate)
    return discovered


def _evaluate_installed_skill(
    skill_md: Path,
    root: Path,
    expected_version: str,
    cli_version: str,
) -> tuple[str, str | None, str | None, str, str]:
    """Evaluate a single installed ``SKILL.md`` into ``(status, installed_version, min_cli_version, skill_path, status_text)``."""
    try:
        skill_path = skill_md.relative_to(root).as_posix()
    except ValueError:
        skill_path = skill_md.as_posix()

    installed_version, min_cli_version, err_reason = read_skill_version_metadata(skill_md)
    if err_reason is not None or installed_version is None:
        return (
            "invalid",
            installed_version,
            min_cli_version,
            skill_path,
            f"Invalid skill metadata in {skill_path}: {err_reason}",
        )
    if min_cli_version is not None and (
        compare_semver(
            _to_comparable_semver(cli_version) or cli_version,
            _to_comparable_semver(min_cli_version) or min_cli_version,
        )
        < 0
    ):
        return (
            "cli_too_old",
            installed_version,
            min_cli_version,
            skill_path,
            f"Installed skill requires eidos-ai >= {min_cli_version} (running {cli_version}); "
            "run 'uv tool upgrade eidos-ai'",
        )
    cmp = compare_semver(installed_version, expected_version)
    if cmp < 0:
        return (
            "outdated",
            installed_version,
            min_cli_version,
            skill_path,
            f"Outdated ({installed_version} < {expected_version}); "
            "run 'npx skills update' / 'uvx npx-skills update' "
            "(or 'npx skills add mchawa/eidos' / 'uvx npx-skills add mchawa/eidos')",
        )
    if cmp > 0:
        return (
            "newer",
            installed_version,
            min_cli_version,
            skill_path,
            f"Newer than CLI expects ({installed_version} > {expected_version}); "
            "upgrade CLI via 'uv tool upgrade eidos-ai'",
        )
    return "up_to_date", installed_version, min_cli_version, skill_path, f"Up to date ({installed_version})"


def check_plugin_version_status(project_dir: Path | None = None) -> dict[str, Any]:
    """Check bidirectional skill-to-CLI SemVer skew and optional ``metadata.min_cli_version`` compatibility.

    Inspects installed ``eidos/SKILL.md`` plus any installed sibling companion skills in ``EIDOS_SKILL_NAMES``.
    Precedence: ``not_installed`` -> ``invalid`` -> ``cli_too_old`` -> ``outdated`` -> ``newer`` -> ``up_to_date``.
    """
    root = _resolve_plugin_root(project_dir=project_dir)
    expected_version = get_bundled_plugin_version()
    cli_version = get_cli_release_semver()
    skill_md = find_installed_eidos_skill(project_dir=project_dir)

    skill_path: str | None = None
    installed_version: str | None = None
    min_cli_version: str | None = None

    if skill_md is None:
        status = "not_installed"
        status_text = (
            "Not installed in project (run 'npx skills add mchawa/eidos' or 'uvx npx-skills add mchawa/eidos')"
        )
    else:
        candidates = _discover_sibling_eidos_skills(skill_md, root)
        evaluations = [_evaluate_installed_skill(cand, root, expected_version, cli_version) for cand in candidates]
        # Preserve primary eidos/SKILL.md on ties while escalating any higher-precedence companion skew.
        status, installed_version, min_cli_version, skill_path, status_text = max(
            evaluations,
            key=lambda item: _SKILL_STATUS_PRECEDENCE[item[0]],
        )

    return {
        "project_dir": root,
        "expected_version": expected_version,
        "installed_version": installed_version,
        "min_cli_version": min_cli_version,
        "cli_version": cli_version,
        "skill_path": skill_path,
        "status": status,
        "status_text": status_text,
        "is_installed": skill_md is not None,
    }


def _cli_update_payload(
    *,
    status: str,
    installed_version: str,
    status_text: str,
    latest_version: str | None = None,
    update_available: bool = False,
    upgrade_command: str | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "status": status,
        "installed_version": installed_version,
        "latest_version": latest_version,
        "update_available": update_available,
        "upgrade_command": upgrade_command,
        "status_text": status_text,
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
    raw_no_update_env = os.environ.get("EIDOS_NO_UPDATE_CHECK", "").strip().lower()
    no_update_env = bool(raw_no_update_env) and raw_no_update_env not in ("0", "false", "no", "off")
    force_update_env = os.environ.get("EIDOS_FORCE_UPDATE_CHECK", "").strip().lower() in ("1", "true", "yes", "on")
    if no_update_env or (not allow_network and not force_update_env):
        return _cli_update_payload(
            status="offline",
            installed_version=installed_raw,
            status_text=f"Update check skipped (v{installed_raw} installed)",
        )
    if (
        "PYTEST_CURRENT_TEST" in os.environ
        and urllib.request.urlopen is _DEFAULT_URLOPEN
        and current_version is None
        and pypi_url == PYPI_PACKAGE_JSON_URL
        and not force_update_env
    ):
        return _cli_update_payload(
            status="offline",
            installed_version=installed_raw,
            status_text=f"Unable to reach PyPI (v{installed_raw} installed)",
        )
    if not isinstance(pypi_url, str) or not pypi_url.strip().startswith(("https://", "http://")):
        return _cli_update_payload(
            status="offline",
            installed_version=installed_raw,
            status_text=f"Invalid update URL scheme (v{installed_raw} installed)",
        )

    try:
        req = urllib.request.Request(
            pypi_url.strip(),
            headers={"Accept": "application/json", "User-Agent": f"eidos-ai/{installed_raw}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read(2 * 1024 * 1024)
        payload = orjson.loads(raw_body)
        info = payload.get("info") if isinstance(payload, dict) else None
        latest_raw = str(info.get("version", "")).strip() if isinstance(info, dict) else ""
        latest_semver = _to_comparable_semver(latest_raw)
        if not latest_raw or not latest_semver or not installed_semver:
            return _cli_update_payload(
                status="offline",
                installed_version=installed_raw,
                latest_version=latest_raw or None,
                status_text=f"Unable to parse latest PyPI version (v{installed_raw} installed)",
            )
        cmp = compare_semver(installed_semver, latest_semver)
        if cmp < 0:
            return _cli_update_payload(
                status="update_available",
                installed_version=installed_raw,
                latest_version=latest_raw,
                update_available=True,
                upgrade_command="uv tool upgrade eidos-ai",
                status_text=(
                    f"Update available: v{installed_raw} -> v{latest_raw} "
                    "(Run 'uv tool upgrade eidos-ai' or 'pip install -U eidos-ai')"
                ),
            )
        if cmp == 0:
            return _cli_update_payload(
                status="up_to_date",
                installed_version=installed_raw,
                latest_version=latest_raw,
                status_text=f"Up to date (v{installed_raw})",
            )
        return _cli_update_payload(
            status="newer",
            installed_version=installed_raw,
            latest_version=latest_raw,
            status_text=f"Ahead of latest PyPI release (v{installed_raw} > v{latest_raw})",
        )
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        KeyError,
        orjson.JSONDecodeError,
    ):
        return _cli_update_payload(
            status="offline",
            installed_version=installed_raw,
            status_text=f"Unable to reach PyPI (v{installed_raw} installed)",
        )
