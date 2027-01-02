"""Centralized asset locator and loader for Eidos schemas and onboarding assets."""

import re
from pathlib import Path


def _iter_assets_roots() -> list[Path]:
    """Return ordered candidate assets directories across installed wheels, repo checkouts, and CWD."""
    candidates: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        if p.is_dir() and p not in seen:
            seen.add(p)
            candidates.append(p)

    # 1. Check embedded in package directory (e.g. site-packages/eidos/assets or local editable)
    _add(Path(__file__).resolve().parents[2] / "assets")

    # 2. Check repository root by ascending from this source file
    cur = Path(__file__).resolve().parent
    for _ in range(6):
        _add(cur / "assets")
        cur = cur.parent

    # 3. Check current working directory
    _add(Path.cwd() / "assets")

    return candidates


def get_assets_root() -> Path:
    """Locate the root assets directory across local repo checkouts and installed wheels."""
    candidates = _iter_assets_roots()
    for candidate in candidates:
        if (
            (candidate / "schemas").is_dir()
            or (candidate / "onboarding").is_dir()
            or (candidate / "portal").is_dir()
            or (candidate / "mermaid").is_dir()
        ):
            return candidate
    if candidates:
        return candidates[0]

    raise FileNotFoundError("Could not locate Eidos assets directory in package or repository.")


def get_assets_path(subpath: str = "") -> Path:
    """Resolve a specific subpath within the Eidos assets directory."""
    if not subpath:
        return get_assets_root()
    for candidate in _iter_assets_roots():
        target = candidate / subpath
        if target.exists():
            return target
    root = get_assets_root()
    raise FileNotFoundError(f"Asset path '{subpath}' does not exist inside {root}")


def get_schemas_dir() -> Path:
    """Return the directory containing JSON and YAML specification schemas."""
    return get_assets_path("schemas")


def get_v1_schemas_dir() -> Path:
    """Return the directory containing Eidos v1 specification schemas."""
    return get_assets_path("schemas/v1")


def get_config_schema_path() -> Path:
    """Return the path to the optional repository configuration schema (assets/schemas/config/eidos-config.v1.schema.yaml)."""
    return get_assets_path("schemas/config/eidos-config.v1.schema.yaml")


def get_onboarding_assets_dir() -> Path:
    """Return the directory containing bundled Eidos onboarding assets (VERSION and agents-md.md)."""
    return get_assets_path("onboarding")


def get_mermaid_bundle_path() -> Path:
    """Return the path to the standalone gzipped Mermaid parser bundle (assets/mermaid/mermaid.min.js.gz)."""
    return get_assets_path("mermaid/mermaid.min.js.gz")


_TEMPLATE_PATHS_BY_TYPE: dict[str, str] = {
    "product/system": "product/system.template.md",
    "system": "product/system.template.md",
    "tech/architecture": "tech/architecture.template.md",
    "architecture": "tech/architecture.template.md",
    "tech/security": "tech/security.template.md",
    "security": "tech/security.template.md",
    "product/domain": "product/domain.template.md",
    "domain": "product/domain.template.md",
    "product/capability": "product/capability.template.md",
    "capability": "product/capability.template.md",
    "product/persona": "product/persona.template.md",
    "persona": "product/persona.template.md",
    "product/policy": "product/policy.template.md",
    "policy": "product/policy.template.md",
    "product/exploration": "product/exploration.template.md",
    "exploration": "product/exploration.template.md",
    "tech/container": "tech/container.template.md",
    "container": "tech/container.template.md",
    "tech/component": "tech/component.template.md",
    "component": "tech/component.template.md",
    "tech/contract": "tech/contract.template.md",
    "contract": "tech/contract.template.md",
    "design/system": "design/system.template.md",
    "design-system": "design/system.template.md",
    "design/ui-component": "design/ui-component.template.md",
    "ui-component": "design/ui-component.template.md",
    "design/screen": "design/screen.template.md",
    "screen": "design/screen.template.md",
    "design/client": "design/client.template.md",
    "client": "design/client.template.md",
    "design/flow": "design/flow.template.md",
    "flow": "design/flow.template.md",
    "delta/mutation": "delta/delta.template.md",
    "delta": "delta/delta.template.md",
    "agent/memory": "agent/memory.template.md",
    "memory": "agent/memory.template.md",
}


def get_spec_template_path(doc_type: str) -> Path:
    """Resolve the Markdown prose template path beside the corresponding v1 schema."""
    key = doc_type.strip().lower()
    rel = _TEMPLATE_PATHS_BY_TYPE.get(key)
    if not rel:
        raise ValueError(f"No specification template registered for type '{doc_type}'.")
    return get_v1_schemas_dir() / rel


_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


def render_spec_template(doc_type: str, **context: object) -> str:
    """Load and render the Markdown prose template for doc_type with single-pass placeholder substitution."""
    template_text = get_spec_template_path(doc_type).read_text(encoding="utf-8")
    if not context:
        return template_text
    return _PLACEHOLDER_RE.sub(
        lambda m: str(context[m.group(1)]) if m.group(1) in context else m.group(0),
        template_text,
    )
