"""Eidos Agent Onboarding and skill version skew diagnostics."""

from eidos.plugin.agents_md import (
    project_agents_md_block,
    project_claude_import_block,
    refresh_agents_md_subprojects,
    resolve_plugin_root,
)
from eidos.plugin.version import check_plugin_version_status, find_installed_eidos_skill

__all__ = [
    "check_plugin_version_status",
    "find_installed_eidos_skill",
    "project_agents_md_block",
    "project_claude_import_block",
    "refresh_agents_md_subprojects",
    "resolve_plugin_root",
]
