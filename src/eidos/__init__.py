"""Eidos: Git-Native, Agent-Agnostic Development AI Ecosystem."""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    __version__: str

_RUNTIME_VERSION_CACHE: str | None = None
_GIT_DESCRIBE_DISTANCE_RE = re.compile(r"-(\d+)-g[0-9a-fA-F]+$")
_BASE_RELEASE_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_LEADING_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")

# Clear any previously materialized or monkeypatched lazy attributes on reload so PEP 562 __getattr__ runs cleanly.
for _lazy_attr in ("__version__", "subprocess"):
    globals().pop(_lazy_attr, None)


def _parse_git_describe_version(raw_describe: str) -> str | None:
    """Convert `git describe --tags --match 'v[0-9]*'` output into an exact release or PEP 440 `.devN` version."""
    desc = raw_describe.strip()
    if not desc:
        return None
    m_dist = _GIT_DESCRIBE_DISTANCE_RE.search(desc)
    if m_dist:
        dist = int(m_dist.group(1))
        tag_ver = desc[: m_dist.start()].lstrip("vV")
        if not _LEADING_SEMVER_RE.match(tag_ver):
            return None
        if dist == 0:
            return tag_ver
        m_base = _BASE_RELEASE_RE.fullmatch(tag_ver)
        if m_base:
            return f"{m_base.group(1)}.{m_base.group(2)}.{int(m_base.group(3)) + 1}.dev{dist}"
        return f"{tag_ver}.dev{dist}"

    tag_ver = desc.lstrip("vV")
    if _LEADING_SEMVER_RE.match(tag_ver):
        return tag_ver
    return None


def _fallback_package_version() -> str:
    """Resolve package version from generated `_version.py` or installed package metadata."""
    try:
        mod = importlib.import_module("eidos._version")
        ver = getattr(mod, "__version__", None)
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    except ImportError:
        pass

    from importlib import metadata as importlib_metadata

    try:
        return importlib_metadata.version("eidos-ai")
    except importlib_metadata.PackageNotFoundError:
        return "0.1.0"


def resolve_runtime_version(pkg_root: Path | None = None, *, use_cache: bool = True) -> str:
    """Resolve accurate runtime version, preferring live Git tags in editable source checkouts."""
    global _RUNTIME_VERSION_CACHE
    if pkg_root is None and use_cache and _RUNTIME_VERSION_CACHE is not None:
        return _RUNTIME_VERSION_CACHE

    resolved_pkg_root = (pkg_root or Path(__file__).resolve().parent).resolve()
    repo_root = resolved_pkg_root.parent.parent
    version: str | None = None

    if (repo_root / "pyproject.toml").is_file() and (repo_root / ".git").exists():
        subproc = globals().get("subprocess")
        if subproc is None:
            import subprocess as subproc

        try:
            proc = subproc.run(
                ["git", "describe", "--tags", "--match", "v[0-9]*"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=2.0,
            )
            if proc.returncode == 0:
                version = _parse_git_describe_version(proc.stdout)
        except (OSError, subproc.SubprocessError):
            version = None

    final_version = version or _fallback_package_version()
    if pkg_root is None and use_cache:
        _RUNTIME_VERSION_CACHE = final_version
    return final_version


def __getattr__(name: str) -> Any:
    if name == "__version__":
        return resolve_runtime_version()
    if name == "subprocess":
        import subprocess

        globals()["subprocess"] = subprocess
        return subprocess
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = ["__version__", "resolve_runtime_version"]
