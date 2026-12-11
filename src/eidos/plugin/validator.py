"""Validator for Eidos Agent Skills packages (agentskills.io)."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from eidos.core.spec.parser import extract_frontmatter, split_frontmatter_and_body
from eidos.plugin.version import PLUGIN_VERSION_FILENAME, get_bundled_plugin_version, is_valid_semver

PLUGIN_NAME_PATTERN = re.compile(r"^(?!.*(?:--|\.\.))[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
_SKILL_REFERENCE_LINK_RE = re.compile(r"(?<![A-Za-z0-9_./-])references/([A-Za-z0-9_./-]+)")


@dataclass
class PluginValidationReport:
    """Summary of Agent Skills package validation."""

    plugin_path: Path
    is_valid: bool = True
    plugin_name: str | None = None
    plugin_version: str | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    mcp_servers: list[str] = field(default_factory=list)
    extensions: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> None:
        self.errors.append(message)
        self.is_valid = False

    def add_warning(self, message: str) -> None:
        self.warnings.append(message)


def validate_plugin_package(plugin_dir: Path, version: str | None = None) -> PluginValidationReport:
    """Validate an Agent Skills package directory (skills/*/SKILL.md, references/, and VERSION)."""
    report = PluginValidationReport(plugin_path=plugin_dir)

    if not plugin_dir.exists():
        report.add_error(f"Plugin directory '{plugin_dir}' does not exist.")
        return report

    if not plugin_dir.is_dir():
        report.add_error(f"Plugin path '{plugin_dir}' is not a directory.")
        return report

    plugin_root = plugin_dir.resolve()
    report.plugin_name = "eidos-agent-skills"
    version_file = plugin_dir / PLUGIN_VERSION_FILENAME
    if version_file.is_symlink():
        report.add_error(
            f"Plugin version file '{version_file}' is a symlink; symlinks are not allowed in plugin packages."
        )
        return report
    if version is not None:
        resolved_version = version
    elif version_file.is_file():
        try:
            if not version_file.resolve().is_relative_to(plugin_root):
                report.add_error(f"Plugin version file '{version_file}' escapes the plugin directory.")
                return report
            resolved_version = version_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            report.add_error(f"Error reading plugin version file '{version_file}': {exc}")
            return report
    else:
        resolved_version = get_bundled_plugin_version()
    report.plugin_version = resolved_version
    if not is_valid_semver(resolved_version):
        report.add_error(
            f"Plugin version '{resolved_version}' is not a valid Semantic Version (SemVer 2.0.0). "
            "Expected format: MAJOR.MINOR.PATCH[-PRERELEASE][+BUILD] (e.g. 0.1.0, 1.0.0-beta.1)"
        )

    skills_dir: Path | None = plugin_dir / "skills"
    if skills_dir.is_symlink():
        report.add_error("Plugin 'skills' directory is a symlink; symlinks are not allowed in plugin packages.")
        skills_dir = None
    elif not (skills_dir.exists() and skills_dir.is_dir()):
        has_direct_skills = any(
            not d.is_symlink() and d.is_dir() and not (d / "SKILL.md").is_symlink() and (d / "SKILL.md").is_file()
            for d in plugin_dir.iterdir()
        )
        if has_direct_skills:
            skills_dir = plugin_dir
        else:
            report.add_error("Missing required 'skills' directory in Agent Skills package.")
            skills_dir = None

    if skills_dir is not None:
        for item in sorted(skills_dir.iterdir()):
            if item.name.startswith("."):
                continue
            if item.is_symlink():
                report.add_error(
                    f"Skill entry '{item.name}' is a symlink; symlinks are not allowed in plugin packages."
                )
                continue
            if item.is_dir():
                skill_md = item / "SKILL.md"
                if skill_md.is_symlink():
                    report.add_error(
                        f"Skill '{item.name}' SKILL.md is a symlink; symlinks are not allowed in plugin packages."
                    )
                    continue
                if not skill_md.exists():
                    report.add_warning(f"Skill directory '{item.name}' missing 'SKILL.md'.")
                    continue
                if not item.resolve().is_relative_to(plugin_root) or not skill_md.resolve().is_relative_to(plugin_root):
                    report.add_error(f"Skill '{item.name}' escapes the plugin directory.")
                    continue

                try:
                    content = skill_md.read_text(encoding="utf-8")
                    cleaned = content.lstrip("\ufeff")
                    if not re.match(r"\A---[ \t]*(?:\r?\n|\Z)", cleaned):
                        report.add_error(f"Skill '{item.name}' SKILL.md missing required YAML frontmatter.")
                        continue
                    raw_yaml, _ = split_frontmatter_and_body(cleaned)
                    if raw_yaml is None:
                        report.add_error(f"Skill '{item.name}' SKILL.md has malformed YAML frontmatter delimiters.")
                        continue
                    fm, body_text, fm_err = extract_frontmatter(content)
                    if fm_err == "Frontmatter must be a YAML mapping (key-value dictionary)":
                        report.add_error(f"Skill '{item.name}' SKILL.md frontmatter is not a dictionary.")
                    elif fm_err is not None:
                        report.add_error(f"Error parsing skill '{item.name}' SKILL.md: {fm_err}")
                    elif isinstance(fm, dict):
                        s_name = fm.get("name")
                        s_desc = fm.get("description")
                        if not s_name or not isinstance(s_name, str):
                            report.add_error(f"Skill '{item.name}' SKILL.md missing 'name' in frontmatter.")
                        else:
                            if not PLUGIN_NAME_PATTERN.match(s_name) or len(s_name) > 64:
                                report.add_error(
                                    f"Skill name '{s_name}' violates naming constraints: must be 1-64 chars, "
                                    "lowercase alphanumeric/hyphens/dots, starting/ending with alphanumeric, no '--' or '..'"
                                )
                            if s_name != item.name:
                                report.add_error(
                                    f"Skill '{item.name}' SKILL.md frontmatter name '{s_name}' does not match directory name '{item.name}'."
                                )
                        if not s_desc:
                            report.add_warning(f"Skill '{item.name}' SKILL.md missing 'description' in frontmatter.")
                        report.skills.append(str(s_name) if s_name else item.name)
                        _validate_skill_references(item, body_text, report)
                except Exception as e:
                    report.add_error(f"Error parsing skill '{item.name}' SKILL.md: {e}")

        if not report.skills:
            report.add_error("No valid skills found in 'skills' directory.")

    return report


def _validate_skill_references(skill_dir: Path, body_text: str, report: PluginValidationReport) -> None:
    """Validate 1-level-deep relative references/ links in SKILL.md and any bundled references/ files."""
    seen_refs: set[str] = set()
    skill_root = skill_dir.resolve()
    for match in _SKILL_REFERENCE_LINK_RE.finditer(body_text):
        raw_ref = match.group(1).rstrip(",;:")
        # Sentence-ending prose like "See all guides in references/." is punctuation, not a dot segment.
        if raw_ref == "." and (match.end() >= len(body_text) or body_text[match.end()].isspace()):
            continue
        if re.search(r"[^/.]\.{3,}$", raw_ref):
            raw_ref = raw_ref.rstrip(".")
        while raw_ref.endswith(".") and not raw_ref.endswith("..") and not raw_ref.endswith("/.") and raw_ref != ".":
            raw_ref = raw_ref[:-1]
        rel_after_refs = raw_ref
        if not rel_after_refs or rel_after_refs in seen_refs:
            continue
        seen_refs.add(rel_after_refs)
        rel_path = f"references/{rel_after_refs}"
        raw_segs = [seg for seg in rel_after_refs.replace("\\", "/").split("/") if seg != ""]
        parts = Path(rel_path).parts
        if any(seg in (".", "..") for seg in raw_segs) or ".." in parts or len(parts) != 2:
            report.add_error(
                f"Skill '{skill_dir.name}' references '{rel_path}': references must be one level deep inside 'references/' without '..'."
            )
            continue
        target = skill_dir / rel_path
        if target.is_symlink() or not target.is_file():
            report.add_error(f"Skill '{skill_dir.name}' references missing file '{rel_path}'.")
            continue
        try:
            if not target.resolve().is_relative_to(skill_root):
                report.add_error(f"Skill '{skill_dir.name}' reference '{rel_path}' escapes the skill directory.")
        except OSError as exc:
            report.add_error(f"Error resolving reference '{rel_path}' in skill '{skill_dir.name}': {exc}")

    refs_dir = skill_dir / "references"
    if refs_dir.is_symlink():
        report.add_error(f"Skill '{skill_dir.name}' contains symlinked 'references' directory.")
    elif refs_dir.exists() and refs_dir.is_dir():
        for entry in sorted(refs_dir.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_symlink():
                report.add_error(
                    f"Skill '{skill_dir.name}' contains symlinked reference entry 'references/{entry.name}'."
                )
            elif entry.is_dir():
                report.add_error(
                    f"Skill '{skill_dir.name}' contains nested directory 'references/{entry.name}'; keep references one level deep."
                )
            elif entry.is_file():
                try:
                    if not entry.read_text(encoding="utf-8").strip():
                        report.add_error(f"Skill '{skill_dir.name}' reference 'references/{entry.name}' is empty.")
                except (OSError, UnicodeDecodeError) as exc:
                    report.add_error(
                        f"Error reading reference 'references/{entry.name}' in skill '{skill_dir.name}': {exc}"
                    )
