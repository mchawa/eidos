"""Semantic Versioning (SemVer 2.0.0) validation, parsing, and status inspection for Eidos CLI and Agent Plugins."""

from __future__ import annotations

import http.client
import os
import re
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


_PEP440_BASE_SEMVER_PATTERN = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)")
_PEP440_PRERELEASE_PATTERN = re.compile(
    r"^v?(?P<maj>\d+)\.(?P<min>\d+)\.(?P<pat>\d+)"
    r"(?:"
    r"[._-]?(?P<pre_kind>alpha|beta|preview|pre|rc|a|b|c)(?:[._-]?(?P<pre_num>\d+))?(?P<has_pre_dev>[._-]?dev(?:[._-]?(?P<pre_dev>\d+))?)?"
    r"|[._-]?dev(?:[._-]?(?P<dev_only>\d+))?"
    r")$",
    re.IGNORECASE,
)
_PEP440_REST_SUFFIX_PATTERN = re.compile(
    r"^(?:[._-]?(?:alpha|beta|preview|pre|rc|a|b|c)(?:[._-]?\d+)?)?"
    r"(?:-\d+|[._-]?(?:post|rev|r)(?:[._-]?\d+)?)?"
    r"(?:[._-]?dev(?:[._-]?\d+)?)?"
    r"(?:\+[0-9a-zA-Z._-]+)?$",
    re.IGNORECASE,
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
    re.IGNORECASE,
)
_LOCAL_META_PATTERN = re.compile(r"^[0-9a-zA-Z._-]+$")
_PEP440_POST_TAG_DEV_PATTERN = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.([1-9]\d*)\.dev\d+(?:\+[0-9a-zA-Z._-]+)?$",
    re.IGNORECASE,
)
_PEP440_DEV_SUFFIX_PATTERN = re.compile(r"\.dev\d*(?:\+[0-9a-zA-Z._-]+)?$", re.IGNORECASE)


def normalize_to_semver(version: str) -> str | None:
    """Normalize a SemVer 2.0.0 or PEP 440 version string (e.g. '0.12.1.dev3', 'v0.12.0') to valid SemVer 2.0.0."""
    if not isinstance(version, str):
        return None
    cleaned = version.strip()
    if is_valid_semver(cleaned):
        return cleaned
    if cleaned.startswith(("v", "V")) and is_valid_semver(cleaned[1:]):
        return cleaned[1:]
    base_check = cleaned.split("+", 1)[0].lstrip("vV")
    # Reject leading zeros in plain X.Y.Z without PEP 440 pre/dev/post suffix so strict SemVer rules remain intact
    m_plain = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", base_check)
    if m_plain and any(len(g) > 1 and g.startswith("0") for g in m_plain.groups()):
        return None
    m = _PEP440_BASE_SEMVER_PATTERN.match(cleaned)
    if m:
        # Ensure any trailing characters look like a PEP 440 pre/dev/post/local suffix, not '1.0.0.0' or '1.0.0-'
        rest = cleaned[m.end() :]
        if not rest or _PEP440_REST_SUFFIX_PATTERN.match(rest):
            return f"{int(m.group(1))}.{int(m.group(2))}.{int(m.group(3))}"
    return None


def _pep440_to_release_semver(version: str) -> str | None:
    """Convert a bare PEP 440 pre-release or dev string into display SemVer (e.g. '0.29.0a1' -> '0.29.0-a.1')."""
    base_no_local = version.strip().split("+", 1)[0]
    m_pre = _PEP440_PRERELEASE_PATTERN.match(base_no_local)
    if not m_pre:
        return None
    maj = int(m_pre.group("maj"))
    minor = int(m_pre.group("min"))
    pat = int(m_pre.group("pat"))
    pre_kind = m_pre.group("pre_kind")
    if pre_kind is not None and m_pre.group("has_pre_dev") is None:
        pre_n = int(m_pre.group("pre_num") or "0")
        _comp_stage, _zero_stage, disp_stage = _PEP440_STAGE_MAP[pre_kind.lower()]
        cand = f"{maj}.{minor}.{pat}-{disp_stage}.{pre_n}"
    elif pre_kind is None:
        dev_n = int(m_pre.group("dev_only") or "0")
        cand = f"{maj}.{minor}.{pat}-dev.{dev_n}"
    else:
        return None
    return cand if is_valid_semver(cand) else None


def _to_comparable_semver(version: str) -> str | None:
    """Convert SemVer 2.0.0 or PEP 440 pre/post/dev strings into precedence-preserving SemVer 2.0.0."""
    if not isinstance(version, str):
        return None
    cleaned = version.strip()
    if not cleaned:
        return None
    if "+" in cleaned:
        base_no_local, local_part = cleaned.split("+", 1)
        if not local_part or not _LOCAL_META_PATTERN.fullmatch(local_part):
            return None
    else:
        base_no_local = cleaned

    m_pep = _PEP440_COMPARABLE_PATTERN.fullmatch(base_no_local)
    if m_pep:
        maj = int(m_pep.group("maj"))
        minor = int(m_pep.group("min"))
        pat = int(m_pep.group("pat"))
        pre_kind = m_pep.group("pre_kind")
        post_kind = m_pep.group("post_kind")
        dev_kind = m_pep.group("dev_kind")

        if pre_kind is None and post_kind is None and dev_kind is None:
            return f"{maj}.{minor}.{pat}"

        if pre_kind is not None:
            stage, zero_dev_stage, _disp_stage = _PEP440_STAGE_MAP[pre_kind.lower()]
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

        dev_n = int(m_pep.group("dev_num") or "0")
        cand = f"{maj}.{minor}.{pat}-dev.{dev_n}"
        return cand if is_valid_semver(cand) else None

    semver_cand = cleaned[1:] if cleaned.startswith(("v", "V")) else cleaned
    parsed = parse_semver(semver_cand)
    if parsed is not None:
        maj, minor, pat, prerelease, _build = parsed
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
                pre_semver = _pep440_to_release_semver(stripped_dev)
                if pre_semver:
                    return pre_semver
            dev_semver = _pep440_to_release_semver(cleaned)
            if dev_semver:
                return dev_semver
        if is_valid_semver(cleaned):
            return cleaned
        if _PEP440_PRERELEASE_PATTERN.fullmatch(cleaned.split("+", 1)[0]):
            pre_semver = _pep440_to_release_semver(cleaned)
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


def resolve_plugin_root(project_dir: Path | None = None) -> Path:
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


_resolve_plugin_root = resolve_plugin_root


def _has_symlink_segment(root: Path, rel_path: str | Path) -> bool:
    """Return True if any segment from ``root`` through ``rel_path`` is a symlink or escapes ``root``."""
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
        if cur.is_symlink():
            return True
    return False


def _is_canonical_skill_symlink_path(skill_dir: Path, root: Path, skill_name: str = "eidos") -> bool:
    """Return True strictly when ``skill_dir`` is a symlink resolving to non-symlink ``<root>/.agents/skills/<skill_name>``."""
    if not skill_dir.is_symlink() or _has_symlink_segment(root, f".agents/skills/{skill_name}"):
        return False
    canonical = root / ".agents" / "skills" / skill_name
    skill_res = _safe_resolve_or_none(skill_dir)
    canonical_res = _safe_resolve_or_none(canonical)
    return skill_res is not None and canonical_res is not None and skill_res == canonical_res


def _resolve_installed_eidos_skill_dir(
    project_dir: Path | None = None,
) -> tuple[Path, Path | None]:
    """Resolve (plugin_dir, skill_dir) for an installed Eidos skill at the enclosing Git root."""
    from eidos.plugin.skills_lock import EIDOS_SKILL_NAME, NATIVE_CUSTOM_SKILLS_DIRS

    root = _resolve_plugin_root(project_dir=project_dir)
    root_res = _safe_resolve_or_none(root)
    skill_dirs = list(dict.fromkeys([".agents/skills", *NATIVE_CUSTOM_SKILLS_DIRS.values()]))

    for skills_rel in skill_dirs:
        if _has_symlink_segment(root, skills_rel):
            continue
        skills_dir = root / skills_rel
        pdir = skills_dir.parent
        skill_dir = skills_dir / EIDOS_SKILL_NAME
        if skills_rel == ".agents/skills":
            if skill_dir.is_symlink():
                continue
        elif skill_dir.is_symlink() and not _is_canonical_skill_symlink_path(skill_dir, root, EIDOS_SKILL_NAME):
            continue
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            continue
        if root_res is not None:
            md_res = _safe_resolve_or_none(skill_md)
            if md_res is None or not md_res.is_relative_to(root_res):
                continue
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

    root_res = _safe_resolve_or_none(root)
    for skills_rel in (".agents/skills", *_all_known_custom_skill_dirs()):
        if _has_symlink_segment(root, skills_rel):
            continue
        skills_dir = root / skills_rel
        if not skills_dir.is_dir():
            continue
        for skill_name in ACTIVE_EIDOS_SKILLS:
            installed_skill_dir = skills_dir / skill_name
            if not installed_skill_dir.exists() or installed_skill_dir.is_symlink():
                continue
            bundled_skill_dir = bundle_skills / skill_name
            if not bundled_skill_dir.is_dir():
                continue
            for bundled_file in sorted(bundled_skill_dir.rglob("*")):
                if not bundled_file.is_file() or bundled_file.name.startswith("."):
                    continue
                rel_in_skill = bundled_file.relative_to(bundled_skill_dir).as_posix()
                installed_file = installed_skill_dir / rel_in_skill
                if _has_symlink_segment(installed_skill_dir, rel_in_skill):
                    flagged.add(f"{skills_rel}/{skill_name}/{rel_in_skill}")
                    continue
                installed_res = _safe_resolve_or_none(installed_file)
                if (
                    installed_res is None
                    or (root_res is not None and not installed_res.is_relative_to(root_res))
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

    root_res = _safe_resolve_or_none(root)
    for t_name, skills_rel in NATIVE_CUSTOM_SKILLS_DIRS.items():
        if t_name in installed_targets or _has_symlink_segment(root, skills_rel):
            continue
        skill_dir = root / skills_rel / EIDOS_SKILL_NAME
        if skill_dir.is_symlink() and not _is_canonical_skill_symlink_path(skill_dir, root, EIDOS_SKILL_NAME):
            continue
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            continue
        if root_res is not None:
            md_res = _safe_resolve_or_none(skill_md)
            if md_res is None or not md_res.is_relative_to(root_res):
                continue
        installed_targets.add(t_name)

    if (
        not agents_skills_recorded
        and not installed_targets
        and not _has_symlink_segment(root, f".agents/skills/{EIDOS_SKILL_NAME}")
        and not (root / ".agents" / "skills" / EIDOS_SKILL_NAME / "SKILL.md").is_symlink()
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
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        KeyError,
        orjson.JSONDecodeError,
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
