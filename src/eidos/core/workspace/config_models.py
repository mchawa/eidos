"""Typed repository configuration dataclasses, constants, and starter template (CMP-REPO-CONFIG)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONFIG_FILENAME = "eidos.yaml"
CONFIG_SCHEMA_VERSION = 1

CHECK_SEVERITIES: tuple[str, ...] = ("error", "warn", "off")
CONTEXT_TIERS: tuple[str, ...] = ("anchor", "guardrails", "deep")
INDEX_ENCODINGS: tuple[str, ...] = ("zstd", "gzip")
DEFAULT_INDEX_TOKEN_ENV = "EIDOS_INDEX_REMOTE_TOKEN"
SEMANTIC_VARIANTS: tuple[str, ...] = ("quantized", "fp32", "fp16")

_BOOL_TRUE = frozenset({"1", "true", "yes", "on"})
_BOOL_FALSE = frozenset({"0", "false", "no", "off"})

CONFIG_ENV_VARS: tuple[dict[str, str], ...] = (
    {
        "env_var": "EIDOS_DRIFT_BASE_REF",
        "config_key": "drift.base_ref",
        "type": "string",
        "description": "Override drift.base_ref ahead of the default base branch fallback chain.",
    },
    {
        "env_var": "EIDOS_DRIFT_STRICT",
        "config_key": "drift.strict",
        "type": "boolean",
        "description": "Override drift.strict (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_DRIFT_WARN_ONLY",
        "config_key": "drift.warn_only",
        "type": "boolean",
        "description": "Override drift.warn_only (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_DRIFT_FAIL_ON_WARNINGS",
        "config_key": "drift.fail_on_warnings",
        "type": "boolean",
        "description": "Override drift.fail_on_warnings (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_CONTEXT_TIER",
        "config_key": "context.default_tier",
        "type": "enum(anchor | guardrails | deep)",
        "description": "Override context.default_tier for context slicing.",
    },
    {
        "env_var": "EIDOS_INDEX_REMOTE_URL",
        "config_key": "context.index.remote_url",
        "type": "http(s) url",
        "description": "Override context.index.remote_url (strictly http:// or https:// without credentials, query, or fragment).",
    },
    {
        "env_var": "EIDOS_INDEX_REMOTE_REPO_ID",
        "config_key": "context.index.repo_id",
        "type": "integer (>= 1)",
        "description": "Override context.index.repo_id (positive integer repository ID on the remote index server).",
    },
    {
        "env_var": "EIDOS_INDEX_AUTO_SEED",
        "config_key": "context.index.auto_seed",
        "type": "boolean",
        "description": "Override context.index.auto_seed (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_SEMANTIC_ENABLED",
        "config_key": "context.semantic.enabled",
        "type": "boolean",
        "description": "Override context.semantic.enabled (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_SEMANTIC_VARIANT",
        "config_key": "context.semantic.variant",
        "type": "enum(quantized | fp32 | fp16)",
        "description": "Override context.semantic.variant for local ONNX model setup.",
    },
    {
        "env_var": "EIDOS_SEMANTIC_MIRROR_URL",
        "config_key": "context.semantic.model_mirror_url",
        "type": "http(s) url",
        "description": "Override context.semantic.model_mirror_url (strictly http:// or https://).",
    },
    {
        "env_var": "EIDOS_SEMANTIC_MAX_INLINE_REFRESH",
        "config_key": "context.semantic.max_inline_refresh",
        "type": "integer (>= 0)",
        "description": "Override context.semantic.max_inline_refresh (0 disables query-time inline semantic refresh).",
    },
    {
        "env_var": "EIDOS_SEMANTIC_REMOTE_EMBED_URL",
        "config_key": "context.semantic.remote_embed_url",
        "type": "http(s) url",
        "description": "Override context.semantic.remote_embed_url (strictly http:// or https:// without credentials, query, or fragment).",
    },
    {
        "env_var": "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS",
        "config_key": "context.semantic.remote_embed_docs",
        "type": "boolean",
        "description": "Override context.semantic.remote_embed_docs (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_COCHANGE_ENABLED",
        "config_key": "context.cochange.enabled",
        "type": "boolean",
        "description": "Override context.cochange.enabled (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_NO_UPDATE_CHECK",
        "config_key": "doctor.updates_check",
        "type": "boolean",
        "description": "When truthy, disables PyPI CLI update checks regardless of eidos/eidos.yaml or EIDOS_FORCE_UPDATE_CHECK.",
    },
    {
        "env_var": "EIDOS_FORCE_UPDATE_CHECK",
        "config_key": "doctor.updates_check",
        "type": "boolean",
        "description": "When truthy (and EIDOS_NO_UPDATE_CHECK is unset), re-enables PyPI CLI update checks over doctor.updates_check: false.",
    },
)

_ENV_VAR_NAMES: frozenset[str] = frozenset(item["env_var"] for item in CONFIG_ENV_VARS)

STARTER_CONFIG_YAML = """# Optional project-scoped Eidos engine and workflow configuration.
# Living specifications under eidos/*.md remain the single source of architectural truth.
# Precedence: CLI flags > EIDOS_* env vars > eidos/eidos.yaml > built-in defaults.
# Run `eidos config schema` to inspect all supported keys, constraints, and EIDOS_* env vars.
version: 1

# workspace:
#   exclude:                       # completely ignored from indexing, source ownership, tests, and drift
#     - "generated/**"
#   tests:
#     include: []                  # extra globs classified as automated tests
#     exclude: []                  # reclassified from test -> production source (use workspace.exclude to ignore helper scripts)
#   subprojects_exclude:
#     - "examples/**"

# drift:
#   base_ref: null
#   strict: false
#   warn_only: false
#   fail_on_warnings: false
#   ignore_paths: []
#   structural_globs: []           # opt-in IaC/YAML globs for structural drift (e.g. charts/**/values*.yaml, .gitlab/ci/*.yml)
#   checks:
#     mermaid: error               # error | warn | off
#     markdown_dialect: error      # error | warn | off
#     import_boundaries: error     # error | warn | off
#     public_surface: error        # error | warn | off
#     contract_parity: error       # error | warn | off
#     deprecated_references: warn  # error | warn | off
#     spec_coverage: error         # error | warn | off

# context:
#   default_tier: guardrails       # anchor | guardrails | deep
#   budgets:
#     anchor: 300
#     guardrails: 1000
#     deep: 2500
#   repo_map_max_tokens: 1500
#   index:
#     remote_url: null             # optional https:// or http:// remote Eidos index server base URL
#     repo_id: null                # positive integer repository ID on the remote index server
#     token_env: EIDOS_INDEX_REMOTE_TOKEN  # env var holding read-only Bearer token (never commit raw tokens)
#     encoding: zstd               # zstd | gzip
#     auto_seed: false             # automatically seed a missing local index.db from remote
#   semantic:
#     enabled: true
#     variant: quantized           # quantized | fp32 | fp16
#     model_mirror_url: null       # optional https:// or http:// mirror base URL
#     max_inline_refresh: 10       # max stale/missing specs refreshed inline on semantic queries (0 disables)
#     remote_embed_url: null       # optional https:// or http:// remote embedding endpoint URL
#     remote_embed_docs: false     # allow remote HTTP embedding during `eidos index semantic sync`
#   cochange:
#     enabled: true
#     window_commits: 500
#     max_files_per_commit: 30
#     half_life_days: 90

# memory:
#   commit_drift_threshold: 20
#   tier_caps:
#     anchor: [2, 0]
#     guardrails: [3, 2]
#     deep: [5, 3]
#   default_expiry_days: null

# lifecycle:
#   archive:
#     keep_recent: 15
#     include_explorations: true

# doctor:
#   updates_check: true

# portal:
#   serve:
#     host: "127.0.0.1"
#     port: 3000
#     open_browser: false
#   build:
#     out_dir: "site"
#     single_file: false
"""


class ConfigValidationError(ValueError):
    """Raised when eidos/eidos.yaml or an EIDOS_* config environment variable fails validation."""

    def __init__(self, errors: list[str] | tuple[str, ...], config_path: Path | None = None) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        self.config_path: Path | None = config_path
        prefix = (
            f"Invalid configuration in '{config_path}'" if config_path is not None else "Invalid Eidos configuration"
        )
        detail = "; ".join(self.errors) if self.errors else "unknown validation error"
        super().__init__(f"{prefix}: {detail}")


@dataclass(frozen=True)
class WorkspaceTestsConfig:
    """Test file classification glob overrides."""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"include": list(self.include), "exclude": list(self.exclude)}


@dataclass(frozen=True)
class WorkspaceConfig:
    """Repository file discovery, exclusion, test classification, and sub-project boundaries."""

    exclude: tuple[str, ...] = ()
    tests: WorkspaceTestsConfig = field(default_factory=WorkspaceTestsConfig)
    subprojects_exclude: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "exclude": list(self.exclude),
            "tests": self.tests.to_dict(),
            "subprojects_exclude": list(self.subprojects_exclude),
        }


@dataclass(frozen=True)
class DriftChecksConfig:
    """Per-check enforcement severities ('error', 'warn', or 'off')."""

    mermaid: str = "error"
    markdown_dialect: str = "error"
    import_boundaries: str = "error"
    public_surface: str = "error"
    contract_parity: str = "error"
    deprecated_references: str = "warn"
    spec_coverage: str = "error"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mermaid": self.mermaid,
            "markdown_dialect": self.markdown_dialect,
            "import_boundaries": self.import_boundaries,
            "public_surface": self.public_surface,
            "contract_parity": self.contract_parity,
            "deprecated_references": self.deprecated_references,
            "spec_coverage": self.spec_coverage,
        }


@dataclass(frozen=True)
class DriftConfig:
    """Drift detection and specification validation default configuration."""

    base_ref: str | None = None
    strict: bool = False
    warn_only: bool = False
    fail_on_warnings: bool = False
    ignore_paths: tuple[str, ...] = ()
    structural_globs: tuple[str, ...] = ()
    checks: DriftChecksConfig = field(default_factory=DriftChecksConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_ref": self.base_ref,
            "strict": self.strict,
            "warn_only": self.warn_only,
            "fail_on_warnings": self.fail_on_warnings,
            "ignore_paths": list(self.ignore_paths),
            "structural_globs": list(self.structural_globs),
            "checks": self.checks.to_dict(),
        }


@dataclass(frozen=True)
class ContextBudgetsConfig:
    """Per-tier token budget ceilings for context slicing."""

    anchor: int = 300
    guardrails: int = 1000
    deep: int = 2500

    def as_dict(self) -> dict[str, int]:
        return {"anchor": self.anchor, "guardrails": self.guardrails, "deep": self.deep}

    def to_dict(self) -> dict[str, Any]:
        return self.as_dict()


@dataclass(frozen=True)
class ContextIndexConfig:
    """Remote prebuilt SQLite index snapshot pull and auto-seed configuration."""

    remote_url: str | None = None
    repo_id: int | None = None
    token_env: str = DEFAULT_INDEX_TOKEN_ENV
    encoding: str = "zstd"
    auto_seed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "remote_url": self.remote_url,
            "repo_id": self.repo_id,
            "token_env": self.token_env,
            "encoding": self.encoding,
            "auto_seed": self.auto_seed,
        }


@dataclass(frozen=True)
class SemanticConfig:
    """Optional local ONNX or remote HTTP semantic indexing and retrieval configuration."""

    enabled: bool = True
    variant: str = "quantized"
    model_mirror_url: str | None = None
    max_inline_refresh: int = 10
    remote_embed_url: str | None = None
    remote_embed_docs: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "variant": self.variant,
            "model_mirror_url": self.model_mirror_url,
            "max_inline_refresh": self.max_inline_refresh,
            "remote_embed_url": self.remote_embed_url,
            "remote_embed_docs": self.remote_embed_docs,
        }


@dataclass(frozen=True)
class CochangeConfig:
    """Deterministic Git co-change coupling ingestion and context hint settings."""

    enabled: bool = True
    window_commits: int = 500
    max_files_per_commit: int = 30
    half_life_days: int = 90

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "window_commits": self.window_commits,
            "max_files_per_commit": self.max_files_per_commit,
            "half_life_days": self.half_life_days,
        }


@dataclass(frozen=True)
class ContextConfig:
    """Context slicing tier, token budgets, repo-map limits, remote index, semantic, and co-change settings."""

    default_tier: str = "guardrails"
    budgets: ContextBudgetsConfig = field(default_factory=ContextBudgetsConfig)
    repo_map_max_tokens: int = 1500
    semantic: SemanticConfig = field(default_factory=SemanticConfig)
    cochange: CochangeConfig = field(default_factory=CochangeConfig)
    index: ContextIndexConfig = field(default_factory=ContextIndexConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_tier": self.default_tier,
            "budgets": self.budgets.to_dict(),
            "repo_map_max_tokens": self.repo_map_max_tokens,
            "index": self.index.to_dict(),
            "semantic": self.semantic.to_dict(),
            "cochange": self.cochange.to_dict(),
        }


@dataclass(frozen=True)
class MemoryTierCapsConfig:
    """Per-tier (max_anchored, max_global) team memory attachment caps."""

    anchor: tuple[int, int] = (2, 0)
    guardrails: tuple[int, int] = (3, 2)
    deep: tuple[int, int] = (5, 3)

    def as_dict(self) -> dict[str, tuple[int, int]]:
        return {"anchor": self.anchor, "guardrails": self.guardrails, "deep": self.deep}

    def to_dict(self) -> dict[str, Any]:
        return {
            "anchor": list(self.anchor),
            "guardrails": list(self.guardrails),
            "deep": list(self.deep),
        }


@dataclass(frozen=True)
class MemoryConfig:
    """Team operational memory freshness threshold, tier caps, and default TTL."""

    commit_drift_threshold: int = 20
    tier_caps: MemoryTierCapsConfig = field(default_factory=MemoryTierCapsConfig)
    default_expiry_days: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "commit_drift_threshold": self.commit_drift_threshold,
            "tier_caps": self.tier_caps.to_dict(),
            "default_expiry_days": self.default_expiry_days,
        }


@dataclass(frozen=True)
class LifecycleArchiveConfig:
    """SpecDelta and Exploration archive retention defaults."""

    keep_recent: int = 15
    include_explorations: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "keep_recent": self.keep_recent,
            "include_explorations": self.include_explorations,
        }


@dataclass(frozen=True)
class LifecycleConfig:
    """Lifecycle archival configuration."""

    archive: LifecycleArchiveConfig = field(default_factory=LifecycleArchiveConfig)

    def to_dict(self) -> dict[str, Any]:
        return {"archive": self.archive.to_dict()}


@dataclass(frozen=True)
class DoctorConfig:
    """Workspace diagnostics and PyPI CLI update-check configuration."""

    updates_check: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "updates_check": self.updates_check,
        }


@dataclass(frozen=True)
class PortalServeConfig:
    """Living Web Portal local preview server defaults."""

    host: str = "127.0.0.1"
    port: int = 3000
    open_browser: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "open_browser": self.open_browser,
        }


@dataclass(frozen=True)
class PortalBuildConfig:
    """Living Web Portal static site build defaults."""

    out_dir: str = "site"
    single_file: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "out_dir": self.out_dir,
            "single_file": self.single_file,
        }


@dataclass(frozen=True)
class PortalConfig:
    """Living Web Portal serve and build configuration."""

    serve: PortalServeConfig = field(default_factory=PortalServeConfig)
    build: PortalBuildConfig = field(default_factory=PortalBuildConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "serve": self.serve.to_dict(),
            "build": self.build.to_dict(),
        }


@dataclass(frozen=True)
class EidosConfig:
    """Typed, immutable repository configuration resolved from defaults, eidos/eidos.yaml, and EIDOS_* env vars."""

    version: int = CONFIG_SCHEMA_VERSION
    workspace: WorkspaceConfig = field(default_factory=WorkspaceConfig)
    drift: DriftConfig = field(default_factory=DriftConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)
    doctor: DoctorConfig = field(default_factory=DoctorConfig)
    portal: PortalConfig = field(default_factory=PortalConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "workspace": self.workspace.to_dict(),
            "drift": self.drift.to_dict(),
            "context": self.context.to_dict(),
            "memory": self.memory.to_dict(),
            "lifecycle": self.lifecycle.to_dict(),
            "doctor": self.doctor.to_dict(),
            "portal": self.portal.to_dict(),
        }


DEFAULT_CONFIG = EidosConfig()

_ALL_LEAF_KEYS: tuple[str, ...] = (
    "version",
    "workspace.exclude",
    "workspace.tests.include",
    "workspace.tests.exclude",
    "workspace.subprojects_exclude",
    "drift.base_ref",
    "drift.strict",
    "drift.warn_only",
    "drift.fail_on_warnings",
    "drift.ignore_paths",
    "drift.structural_globs",
    "drift.checks.mermaid",
    "drift.checks.markdown_dialect",
    "drift.checks.import_boundaries",
    "drift.checks.public_surface",
    "drift.checks.contract_parity",
    "drift.checks.deprecated_references",
    "drift.checks.spec_coverage",
    "context.default_tier",
    "context.budgets.anchor",
    "context.budgets.guardrails",
    "context.budgets.deep",
    "context.repo_map_max_tokens",
    "context.index.remote_url",
    "context.index.repo_id",
    "context.index.token_env",
    "context.index.encoding",
    "context.index.auto_seed",
    "context.semantic.enabled",
    "context.semantic.variant",
    "context.semantic.model_mirror_url",
    "context.semantic.max_inline_refresh",
    "context.semantic.remote_embed_url",
    "context.semantic.remote_embed_docs",
    "context.cochange.enabled",
    "context.cochange.window_commits",
    "context.cochange.max_files_per_commit",
    "context.cochange.half_life_days",
    "memory.commit_drift_threshold",
    "memory.tier_caps.anchor",
    "memory.tier_caps.guardrails",
    "memory.tier_caps.deep",
    "memory.default_expiry_days",
    "lifecycle.archive.keep_recent",
    "lifecycle.archive.include_explorations",
    "doctor.updates_check",
    "portal.serve.host",
    "portal.serve.port",
    "portal.serve.open_browser",
    "portal.build.out_dir",
    "portal.build.single_file",
)
