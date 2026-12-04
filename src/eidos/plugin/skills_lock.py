"""vercel-labs/skills (`npx skills`) lockfile, folder hashing, native custom skill directory map, and external CLI delegation (CMP-PLUGIN-INSTALLER)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import orjson

from eidos.core.spec.parser import extract_frontmatter

SKILLS_LOCK_FILENAME = "skills-lock.json"
SKILLS_LOCK_VERSION = 1
EIDOS_SKILL_NAME = "eidos"
EIDOS_SKILLS_SOURCE = "mchawa/eidos"
EIDOS_SKILLS_SOURCE_TYPE = "github"
EIDOS_SKILL_REPO_PATH = "skills/eidos/SKILL.md"

_SKIP_HASH_DIRS: frozenset[str] = frozenset({".git", "node_modules"})
_AGENT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Native Eidos target slug -> upstream `vercel-labs/skills` `--agent` identifier when the slug differs
# (or is explicitly listed). Note: `aider` is intentionally absent because `vercel-labs/skills` has no
# built-in Aider agent; Eidos handles `.aider/skills/eidos` linking/copying and `.aider.conf.yml` natively.
EIDOS_TARGET_TO_SKILLS_AGENT: dict[str, str] = {
    "antigravity": "antigravity",
    "claude": "claude-code",
    "cursor": "cursor",
    "codex": "codex",
    "copilot": "github-copilot",
    "cline": "cline",
    "kilocode": "kilo",
    "open-code": "opencode",
    "amp": "amp",
    "gemini-cli": "gemini-cli",
    "zed": "zed",
    "warp": "warp",
    "windsurf": "windsurf",
    "roo": "roo",
    "goose": "goose",
    "continue": "continue",
    "kiro-cli": "kiro-cli",
    "junie": "junie",
    "trae": "trae",
    "augment": "augment",
    "devin": "devin",
    "openhands": "openhands",
    "qwen-code": "qwen-code",
}

# Native Eidos targets whose skills live in a client-specific directory (symlinked to `.agents/skills/eidos`
# by default, or copied directly when `--copy` is passed).
NATIVE_CUSTOM_SKILLS_DIRS: dict[str, str] = {
    "claude": ".claude/skills",
    "aider": ".aider/skills",
    "kilocode": ".kilocode/skills",
    "windsurf": ".windsurf/skills",
    "roo": ".roo/skills",
    "goose": ".goose/skills",
    "continue": ".continue/skills",
    "kiro-cli": ".kiro/skills",
    "junie": ".junie/skills",
    "trae": ".trae/skills",
    "augment": ".augment/skills",
    "devin": ".devin/skills",
    "openhands": ".openhands/skills",
    "qwen-code": ".qwen/skills",
}


def _check_not_symlink(path: Path, root: Path | None = None) -> None:
    """Refuse to write through symlinked files or symlinked parent directories."""
    if path.is_symlink():
        raise FileExistsError(f"Destination path '{path}' is a symlink; refusing to write through symlink.")
    stop_roots: set[Path] = set()
    if root is not None:
        if root.is_symlink():
            raise FileExistsError(f"Destination root '{root}' is a symlink; refusing to write through symlink.")
        stop_roots.add(root)
        with contextlib.suppress(OSError):
            stop_roots.add(root.resolve())
    for parent in path.parents:
        if parent in stop_roots:
            break
        if parent.is_symlink():
            raise FileExistsError(
                f"Parent directory '{parent}' of '{path}' is a symlink; refusing to write through symlink."
            )


def normalize_plugin_target(raw_target: str) -> str:
    """Validate and normalize a concrete plugin target slug (native Eidos target or lowercase skills.sh slug)."""
    if not isinstance(raw_target, str):
        raise ValueError(f"Invalid plugin target: {raw_target!r}")
    slug = raw_target.strip().lower()
    if not slug or not _AGENT_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid plugin target '{raw_target}'. Expected a lowercase agent slug (a-z, 0-9, '-').")
    return slug


def compute_skill_folder_hash(skill_dir: Path) -> str:
    """Compute a SHA-256 hash matching `vercel-labs/skills` `computeSkillFolderHash()` byte-for-byte.

    Walks regular files under ``skill_dir`` skipping ``.git`` and ``node_modules``,
    sorts POSIX relative paths case-insensitively to match JS ``localeCompare()``,
    and hashes each relative path (UTF-8) followed by its raw bytes.
    """
    resolved_root = skill_dir.resolve()
    files: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_HASH_DIRS]
        current = Path(dirpath)
        for fname in filenames:
            fpath = current / fname
            if fpath.is_file() and not fpath.is_symlink():
                rel = fpath.relative_to(resolved_root).as_posix()
                files.append((rel, fpath))

    files.sort(key=lambda item: (item[0].lower(), item[0]))
    digest = hashlib.sha256()
    for rel, fpath in files:
        digest.update(rel.encode("utf-8"))
        digest.update(fpath.read_bytes())
    return digest.hexdigest()


def read_skills_lock(root: Path) -> dict[str, Any]:
    """Read root `skills-lock.json` if present and valid; return an empty dict otherwise."""
    lock_path = root / SKILLS_LOCK_FILENAME
    if not lock_path.is_file() or lock_path.is_symlink():
        return {}
    try:
        data = orjson.loads(lock_path.read_bytes())
    except (OSError, orjson.JSONDecodeError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("skills"), dict):
        return {}
    return data


def has_eidos_skills_lock_entry(root: Path, *, skill_name: str = EIDOS_SKILL_NAME) -> bool:
    """Return True if root `skills-lock.json` tracks the Eidos skill."""
    data = read_skills_lock(root)
    skills = data.get("skills")
    return isinstance(skills, dict) and skill_name in skills


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write a JSON object with 2-space indent and POSIX trailing newline."""
    raw = orjson.dumps(payload, option=orjson.OPT_INDENT_2) + b"\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_f:
            tmp_path = Path(tmp_f.name)
            tmp_f.write(raw)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def upsert_skills_lock_entry(
    root: Path,
    skill_dir: Path,
    *,
    skill_name: str = EIDOS_SKILL_NAME,
    source: str = EIDOS_SKILLS_SOURCE,
    source_type: str = EIDOS_SKILLS_SOURCE_TYPE,
    skill_path: str = EIDOS_SKILL_REPO_PATH,
) -> Path:
    """Upsert the `eidos` entry in root `skills-lock.json` while preserving all third-party skill entries."""
    lock_path = root / SKILLS_LOCK_FILENAME
    _check_not_symlink(lock_path, root=root)
    existing = read_skills_lock(root)
    raw_skills = existing.get("skills")
    skills: dict[str, Any] = dict(raw_skills) if isinstance(raw_skills, dict) else {}
    version_raw = existing.get("version")
    version = version_raw if isinstance(version_raw, int) and version_raw >= 1 else SKILLS_LOCK_VERSION

    skills[skill_name] = {
        "source": source,
        "sourceType": source_type,
        "skillPath": skill_path,
        "computedHash": compute_skill_folder_hash(skill_dir),
    }
    payload: dict[str, Any] = {
        "version": version,
        "skills": dict(sorted(skills.items())),
    }
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(lock_path, payload)
    return lock_path


def remove_skills_lock_entry(root: Path, *, skill_name: str = EIDOS_SKILL_NAME) -> bool:
    """Remove `skill_name` from root `skills-lock.json`, unlinking the file only when zero skills remain."""
    lock_path = root / SKILLS_LOCK_FILENAME
    if not lock_path.is_file() or lock_path.is_symlink():
        return False
    existing = read_skills_lock(root)
    raw_skills = existing.get("skills")
    if not isinstance(raw_skills, dict) or skill_name not in raw_skills:
        return False

    skills = dict(raw_skills)
    skills.pop(skill_name, None)
    if not skills:
        with contextlib.suppress(OSError):
            lock_path.unlink()
        return True

    version_raw = existing.get("version")
    version = version_raw if isinstance(version_raw, int) and version_raw >= 1 else SKILLS_LOCK_VERSION
    payload: dict[str, Any] = {
        "version": version,
        "skills": dict(sorted(skills.items())),
    }
    _atomic_write_json(lock_path, payload)
    return True


def read_installed_skill_version(skill_md: Path) -> str | None:
    """Extract `metadata.version` from an installed `SKILL.md` frontmatter."""
    if not skill_md.is_file():
        return None
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fm, _, err = extract_frontmatter(text)
    if err or not isinstance(fm, dict):
        return None
    meta = fm.get("metadata")
    if isinstance(meta, dict) and isinstance(meta.get("version"), str) and meta["version"].strip():
        return meta["version"].strip()
    return None


def map_targets_to_skills_agents(target_names: Sequence[str]) -> list[str]:
    """Map Eidos target slugs to deduplicated `vercel-labs/skills` `--agent` IDs (omitting `aider`)."""
    mapped: list[str] = []
    for raw in target_names:
        slug = normalize_plugin_target(raw)
        if slug == "aider":
            continue
        mapped.append(EIDOS_TARGET_TO_SKILLS_AGENT.get(slug, slug))
    return list(dict.fromkeys(mapped))


def detect_skills_cli() -> list[str] | None:
    """Detect an available `npx-skills` or `npx --yes skills` CLI command on PATH."""
    npx_skills_bin = shutil.which("npx-skills")
    if npx_skills_bin:
        return [npx_skills_bin]
    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "--yes", "skills"]
    return None


def _external_skills_cli_enabled(allow_external_cli: bool) -> bool:
    """Return True when external `npx-skills`/`npx skills` delegation is permitted in this runtime."""
    if not allow_external_cli:
        return False
    if os.environ.get("EIDOS_OFFLINE_PLUGIN", "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    return not (
        "PYTEST_CURRENT_TEST" in os.environ
        and os.environ.get("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", "").strip().lower() not in ("1", "true", "yes", "on")
    )


def run_external_skills_add(
    root: Path,
    target_names: Sequence[str],
    *,
    copy: bool = False,
    source: str = EIDOS_SKILLS_SOURCE,
    skill_name: str = EIDOS_SKILL_NAME,
    timeout: float = 45.0,
    cli_cmd: Sequence[str] | None = None,
    allow_external_cli: bool = True,
) -> bool:
    """Invoke `npx-skills` or `npx --yes skills` to install the Eidos skill and update `skills-lock.json`."""
    if not _external_skills_cli_enabled(allow_external_cli):
        return False
    mapped_agents = map_targets_to_skills_agents(target_names)
    if not mapped_agents:
        return False

    cmd_prefix = list(cli_cmd) if cli_cmd is not None else detect_skills_cli()
    if not cmd_prefix:
        return False

    cmd = [
        *cmd_prefix,
        "add",
        source,
        "--skill",
        skill_name,
        "--agent",
        *mapped_agents,
        "-y",
    ]
    if copy:
        cmd.append("--copy")

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False

    if proc.returncode != 0:
        return False
    return (root / ".agents" / "skills" / skill_name / "SKILL.md").is_file()


def run_external_skills_remove(
    root: Path,
    target_names: Sequence[str],
    *,
    skill_name: str = EIDOS_SKILL_NAME,
    timeout: float = 45.0,
    cli_cmd: Sequence[str] | None = None,
    allow_external_cli: bool = True,
) -> bool:
    """Invoke `npx-skills` or `npx --yes skills` to remove a non-built-in client's Eidos skill link."""
    if not _external_skills_cli_enabled(allow_external_cli):
        return False
    mapped_agents = map_targets_to_skills_agents(target_names)
    if not mapped_agents:
        return False

    cmd_prefix = list(cli_cmd) if cli_cmd is not None else detect_skills_cli()
    if not cmd_prefix:
        return False

    cmd = [
        *cmd_prefix,
        "remove",
        skill_name,
        "--agent",
        *mapped_agents,
        "-y",
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0
