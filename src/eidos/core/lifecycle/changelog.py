"""Zero-dependency automated changelog generator powered by applied SpecDeltas and Git tags."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import extract_frontmatter, parse_spec_file
from eidos.core.workspace.project import _safe_resolve_or_none, find_git_root
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink, safe_write_text
from eidos.core.workspace.workspace_context import validate_contained_path

_logger = logging.getLogger(__name__)


def _sanitize_changelog_text(text: str) -> str:
    """Deterministically sanitize raw .md path/filename extensions in changelog prose while preserving entity badges."""
    if not text:
        return ""
    # Replace wildcard '*.md' tokens with 'Markdown'
    cleaned = re.sub(r"(?i)\*\.md\b", "Markdown", text)
    # Strip '.md' suffix from path/filename tokens (e.g. eidos/architecture/containers/core.md -> eidos/architecture/containers/core)
    cleaned = re.sub(r"(?i)([A-Za-z0-9_./-]+)\.md\b", r"\1", cleaned)
    # Replace any remaining standalone '.md' extension mentions (e.g. '`.md` files')
    cleaned = re.sub(r"(?i)(?<![A-Za-z0-9_/-])\.md\b", "Markdown", cleaned)
    return cleaned


def _frontmatter_status_and_id(raw_text: str) -> tuple[str, str]:
    """Extract normalized (status_lower, id_upper) strictly from YAML frontmatter."""
    fm, _, err = extract_frontmatter(raw_text)
    if err or not isinstance(fm, dict):
        return "", ""
    status = str(fm.get("status") or "").strip().lower()
    doc_id = str(fm.get("id") or "").strip().upper()
    return status, doc_id


def _git_batch_read_blobs(repo_root: Path, specs: list[str]) -> dict[str, str | None]:
    """Read multiple '<rev>:<path>' git blobs in a single `git cat-file --batch` call."""
    if not specs:
        return {}
    unique_specs = list(dict.fromkeys(specs))
    results: dict[str, str | None] = {}
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        proc = subprocess.run(
            ["git", "cat-file", "--batch"],
            input=("\n".join(unique_specs) + "\n").encode("utf-8"),
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0 and not proc.stdout:
            return {}
        buf = proc.stdout
        pos = 0
        n = len(buf)
        for spec in unique_specs:
            nl = buf.find(b"\n", pos)
            if nl == -1:
                break
            header = buf[pos:nl].decode("utf-8", errors="replace")
            pos = nl + 1
            if header.endswith(" missing"):
                results[spec] = None
                continue
            parts = header.rsplit(" ", 2)
            if len(parts) != 3:
                break
            try:
                size = int(parts[2])
            except ValueError:
                break
            blob_bytes = buf[pos : pos + size]
            pos += size
            if pos < n and buf[pos : pos + 1] == b"\n":
                pos += 1
            results[spec] = blob_bytes.decode("utf-8", errors="replace")
    return results


@dataclass
class ReleaseSection:
    """A semantic category within a release (Keep a Changelog standard)."""

    tag: str
    version_label: str
    date: str
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    deprecated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)
    security: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not any(
            [
                self.added,
                self.changed,
                self.deprecated,
                self.removed,
                self.fixed,
                self.security,
            ]
        )

    def to_markdown(self, repo_url: str = "") -> str:
        """Render section as standard Keep a Changelog markdown."""
        lines: list[str] = []
        if self.tag.lower() == "unreleased":
            lines.append("## [Unreleased]")
        else:
            date_str = f" - {self.date}" if self.date else ""
            lines.append(f"## [{self.version_label}]{date_str}")

        lines.append("")

        groups = [
            ("Added", self.added),
            ("Changed", self.changed),
            ("Deprecated", self.deprecated),
            ("Removed", self.removed),
            ("Fixed", self.fixed),
            ("Security", self.security),
        ]

        for heading, items in groups:
            if items:
                lines.append(f"### {heading}")
                for item in items:
                    lines.append(f"- {item}")
                lines.append("")

        return "\n".join(lines).rstrip() + "\n"


def _resolve_default_repo_url(root: Path) -> str:
    """Resolve HTTPS repository URL from git remote origin if available."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        raw = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            cwd=root,
            text=True,
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.DEVNULL,
        ).strip()
        if raw.startswith("git@") and ":" in raw:
            host_part, path_part = raw.split(":", 1)
            host = host_part.split("@", 1)[-1]
            raw = f"https://{host}/{path_part}"
        if raw.endswith(".git"):
            raw = raw[:-4]
        return raw.rstrip("/")
    return ""


class ChangelogGenerator:
    """Compiles living SpecDeltas and Git release history into a verified CHANGELOG."""

    def __init__(
        self,
        repo_root: Path | None = None,
        eidos_dir: Path | None = None,
        repo_url: str | None = None,
    ) -> None:
        if repo_root is not None:
            self.root = Path(repo_root).resolve()
        elif eidos_dir is not None:
            from eidos.core.workspace.project import resolve_spec_and_repo_roots

            _, resolved_repo = resolve_spec_and_repo_roots(Path(eidos_dir))
            self.root = resolved_repo
        else:
            self.root = Path.cwd().resolve()
        self.eidos_dir = Path(eidos_dir).resolve() if eidos_dir else (self.root / "eidos").resolve()
        resolved_url = repo_url if repo_url is not None else _resolve_default_repo_url(self.root)
        self.repo_url = resolved_url.rstrip("/")
        self._tag_ancestors_cache: dict[str, set[str]] = {}

    @staticmethod
    def _semver_sort_key(tag_name: str) -> tuple[int, int, int, int, tuple[tuple[int, int, str], ...]] | None:
        """Return a deterministic SemVer 2.0.0 sort key, or ``None`` for non-SemVer tags."""
        clean = re.sub(r"^v(?=\d)", "", tag_name.strip())
        m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$", clean)
        if not m:
            return None
        pre_raw = m.group(4)
        is_final = 1 if pre_raw is None else 0
        pre_parts: tuple[tuple[int, int, str], ...] = (
            tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre_raw.split(".")) if pre_raw else ()
        )
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)), is_final, pre_parts)

    @staticmethod
    def _is_preferred_cotag(
        name_a: str,
        name_b: str,
        sv_a: tuple[int, int, int, int, tuple[tuple[int, int, str], ...]] | None,
        sv_b: tuple[int, int, int, int, tuple[tuple[int, int, str], ...]] | None,
    ) -> bool:
        """Return True if ``name_a`` is strictly preferred over co-tagged ``name_b`` on the same commit."""
        tier_a = 2 if sv_a is None else (0 if sv_a[3] == 1 else 1)
        tier_b = 2 if sv_b is None else (0 if sv_b[3] == 1 else 1)
        if tier_a != tier_b:
            return tier_a < tier_b
        if sv_a is not None and sv_b is not None and sv_a != sv_b:
            return sv_a > sv_b
        if sv_a is not None and sv_b is not None:
            v_a = 0 if name_a.startswith("v") else 1
            v_b = 0 if name_b.startswith("v") else 1
            if v_a != v_b:
                return v_a < v_b
        return name_a < name_b

    @classmethod
    def _sort_cotagged_group(
        cls,
        group: list[dict[str, Any]],
        semver_by_name: dict[str, tuple[int, int, int, int, tuple[tuple[int, int, str], ...]] | None],
    ) -> list[dict[str, Any]]:
        """Order tags pointing to the same commit with canonical stable SemVer releases first."""
        from functools import cmp_to_key

        def _cmp(ta: dict[str, Any], tb: dict[str, Any]) -> int:
            na, nb = ta["name"], tb["name"]
            return -1 if cls._is_preferred_cotag(na, nb, semver_by_name[na], semver_by_name[nb]) else int(na != nb)

        return sorted(group, key=cmp_to_key(_cmp))

    def get_git_tags(self) -> list[dict[str, str]]:
        """Return git tags reachable from HEAD in topological ancestry + SemVer chronological order: [{name, date, commit}]."""
        try:
            fmt = "%(refname:lstrip=2)|%(creatordate:short)|%(creatordate:unix)|%(objectname)|%(*objectname)"
            try:
                output = subprocess.check_output(
                    ["git", "for-each-ref", "--merged", "HEAD", f"--format={fmt}", "refs/tags"],
                    cwd=self.root,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    stderr=subprocess.DEVNULL,
                )
            except subprocess.SubprocessError:
                output = subprocess.check_output(
                    ["git", "for-each-ref", "--sort=creatordate", f"--format={fmt}", "refs/tags"],
                    cwd=self.root,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    stderr=subprocess.DEVNULL,
                )
            raw_tags: list[dict[str, Any]] = []
            for line in output.strip().splitlines():
                if not line:
                    continue
                parts = line.split("|")
                if len(parts) >= 5:
                    t_name, t_date, t_unix_s, obj_sha, peeled_sha = (
                        parts[0],
                        parts[1],
                        parts[2],
                        parts[3],
                        parts[4],
                    )
                    try:
                        t_unix = int(t_unix_s)
                    except ValueError:
                        t_unix = 0
                    raw_tags.append(
                        {
                            "name": t_name,
                            "date": t_date,
                            "commit": peeled_sha or obj_sha,
                            "_unix": t_unix,
                        }
                    )
            if len(raw_tags) <= 1:
                return [{"name": t["name"], "date": t["date"], "commit": t["commit"]} for t in raw_tags]

            semver_by_name = {t["name"]: self._semver_sort_key(t["name"]) for t in raw_tags}
            tags_by_commit: dict[str, list[dict[str, Any]]] = {}
            for t in raw_tags:
                tags_by_commit.setdefault(t["commit"], []).append(t)

            ordered_cotags: dict[str, list[dict[str, Any]]] = {
                commit_sha: (group if len(group) == 1 else self._sort_cotagged_group(group, semver_by_name))
                for commit_sha, group in tags_by_commit.items()
            }
            if len(ordered_cotags) == 1:
                only_group = next(iter(ordered_cotags.values()))
                return [{"name": t["name"], "date": t["date"], "commit": t["commit"]} for t in only_group]

            canonical_by_commit = {c: grp[0] for c, grp in ordered_cotags.items()}
            anc_by_commit = {c: self._get_tag_ancestors(t["name"]) for c, t in canonical_by_commit.items()}
            indegree: dict[str, int] = {c: 0 for c in canonical_by_commit}
            adj: dict[str, list[str]] = {c: [] for c in canonical_by_commit}
            commits_list = list(canonical_by_commit.keys())
            for ca in commits_list:
                for cb in commits_list:
                    if ca == cb:
                        continue
                    if ca in anc_by_commit[cb] and cb not in anc_by_commit[ca]:
                        adj[ca].append(cb)
                        indegree[cb] += 1

            def _commit_tie_key(commit_sha: str) -> tuple[Any, ...]:
                t = canonical_by_commit[commit_sha]
                name = t["name"]
                sv = semver_by_name[name]
                return (t["_unix"], 0 if sv is not None else 1, sv or (), name)

            ready = sorted([c for c, deg in indegree.items() if deg == 0], key=_commit_tie_key)
            ordered_commits: list[str] = []
            while ready:
                cur = ready.pop(0)
                ordered_commits.append(cur)
                for nxt in adj[cur]:
                    indegree[nxt] -= 1
                    if indegree[nxt] == 0:
                        ready.append(nxt)
                ready.sort(key=_commit_tie_key)
            if len(ordered_commits) < len(canonical_by_commit):
                rem = sorted([c for c in canonical_by_commit if c not in set(ordered_commits)], key=_commit_tie_key)
                ordered_commits.extend(rem)

            return [
                {"name": t["name"], "date": t["date"], "commit": t["commit"]}
                for c in ordered_commits
                for t in ordered_cotags[c]
            ]
        except (OSError, subprocess.SubprocessError):
            return []

    def _resolve_project_name(self) -> str:
        """Resolve human-readable project name from SYS-* in system.md, falling back to repo directory name."""
        candidates: list[Path] = []
        sys_file = self.eidos_dir / "system.md"
        if sys_file.is_file() and not sys_file.is_symlink():
            candidates.append(sys_file)
        if self.eidos_dir.is_dir():
            for p in sorted(self.eidos_dir.glob("*.md")):
                if p not in candidates and p.is_file() and not p.is_symlink():
                    candidates.append(p)
        for cand in candidates:
            try:
                doc = parse_spec_file(cand)
                if doc.doc_type == "product/system":
                    title = str(doc.frontmatter.get("title") or doc.title or "").strip()
                    if title:
                        return title
            except (OSError, ValueError) as exc:
                _logger.debug("Skipping unreadable system spec candidate %s: %s", cand, exc)
        return self.root.name or "this project"

    def _batch_resolve_delta_commits(self, deltas_dir: Path) -> tuple[dict[Path, str], dict[str, str]]:
        """Resolve earliest Git commit SHA where YAML frontmatter status: applied was set for delta files."""
        commits_by_path: dict[Path, str] = {}
        commits_by_id: dict[str, str] = {}
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            resolved_root = self.root.resolve()
            resolved_deltas = deltas_dir.resolve()
            git_root = (find_git_root(resolved_root) or resolved_root).resolve()
            rel_deltas = str(resolved_deltas.relative_to(resolved_root)).replace("\\", "/")
            git_rel_deltas = (
                str(resolved_deltas.relative_to(git_root)).replace("\\", "/")
                if resolved_deltas.is_relative_to(git_root)
                else rel_deltas
            )
            output = subprocess.check_output(
                [
                    "git",
                    "-c",
                    "core.quotePath=false",
                    "-c",
                    "diff.relative=false",
                    "log",
                    "--first-parent",
                    "--reverse",
                    "-m",
                    "--name-only",
                    "--format=COMMIT:%H",
                    "--",
                    rel_deltas,
                ],
                cwd=self.root,
                text=True,
                encoding="utf-8",
                errors="replace",
                stderr=subprocess.DEVNULL,
            )
            events: list[tuple[str, str]] = []
            seen_events: set[tuple[str, str]] = set()
            current_sha = ""
            for raw_line in output.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("COMMIT:"):
                    current_sha = line[7:].strip()
                elif current_sha and line.lower().endswith((".md", ".adoc")):
                    ev = (current_sha, line)
                    if ev not in seen_events:
                        seen_events.add(ev)
                        events.append(ev)

            blob_specs = [f"{sha}:{rel_line}" for sha, rel_line in events]
            blobs = _git_batch_read_blobs(git_root, blob_specs)

            applied_by_fname: dict[str, str] = {}
            paths_by_fname: dict[str, set[Path]] = {}
            ids_by_fname: dict[str, set[str]] = {}

            for sha, rel_line in events:
                blob_text = blobs.get(f"{sha}:{rel_line}")
                if blob_text is None:
                    continue
                fname = Path(rel_line).name
                fname_key = fname.lower()
                full_p = (git_root / rel_line).resolve()
                hot_p = (deltas_dir / fname).resolve()
                archive_p = (deltas_dir / "archive" / fname).resolve()
                paths_by_fname.setdefault(fname_key, set()).update((full_p, hot_p, archive_p))

                fm_status, fm_id = _frontmatter_status_and_id(blob_text)
                if fm_id:
                    ids_by_fname.setdefault(fname_key, set()).add(fm_id)
                if fm_status == "applied":
                    earliest_sha = commits_by_id.get(fm_id, sha) if fm_id else sha
                    if fm_id:
                        commits_by_id.setdefault(fm_id, earliest_sha)
                        applied_by_fname[fname_key] = commits_by_id[fm_id]
                    else:
                        applied_by_fname.setdefault(fname_key, sha)
                elif fm_status:
                    applied_by_fname.pop(fname_key, None)
                    if fm_id:
                        commits_by_id.pop(fm_id, None)

            for fname_key, sha in applied_by_fname.items():
                for p in paths_by_fname.get(fname_key, set()):
                    commits_by_path[p] = sha
                for fid in ids_by_fname.get(fname_key, set()):
                    commits_by_id.setdefault(fid, sha)

            # Detect deltas that transitioned to frontmatter status: applied only in the uncommitted working tree
            diff_names_out = subprocess.check_output(
                [
                    "git",
                    "-c",
                    "core.quotePath=false",
                    "-c",
                    "diff.relative=false",
                    "diff",
                    "HEAD",
                    "--name-only",
                    "--",
                    rel_deltas,
                ],
                cwd=self.root,
                text=True,
                encoding="utf-8",
                errors="replace",
                stderr=subprocess.DEVNULL,
            )
            dirty_rel_files = [ln.strip() for ln in diff_names_out.splitlines() if ln.strip().lower().endswith(".md")]
            if dirty_rel_files:
                head_specs: list[str] = []
                dirty_candidates: list[tuple[str, list[str]]] = []
                for rel_f in dirty_rel_files:
                    fname = Path(rel_f).name
                    cands = list(
                        dict.fromkeys(
                            [
                                rel_f.replace("\\", "/"),
                                f"{git_rel_deltas}/{fname}",
                                f"{git_rel_deltas}/archive/{fname}",
                            ]
                        )
                    )
                    row_specs = [f"HEAD:{c}" for c in cands]
                    head_specs.extend(row_specs)
                    dirty_candidates.append((rel_f, row_specs))
                head_blobs = _git_batch_read_blobs(git_root, head_specs)
                for rel_f, row_specs in dirty_candidates:
                    was_applied_at_head = False
                    had_any_head_blob = False
                    head_ids: set[str] = set()
                    for sp in row_specs:
                        htext = head_blobs.get(sp)
                        if htext is not None:
                            had_any_head_blob = True
                            hst, hid = _frontmatter_status_and_id(htext)
                            if hid:
                                head_ids.add(hid)
                            if hst == "applied":
                                was_applied_at_head = True
                    if not was_applied_at_head:
                        fname = Path(rel_f).name
                        fname_key = fname.lower()
                        for p in (
                            (git_root / rel_f).resolve(),
                            (deltas_dir / fname).resolve(),
                            (deltas_dir / "archive" / fname).resolve(),
                            *paths_by_fname.get(fname_key, set()),
                        ):
                            commits_by_path.pop(p, None)
                        disk_id = ""
                        disk_p = (git_root / rel_f).resolve()
                        if disk_p.is_file():
                            with contextlib.suppress(OSError):
                                _, disk_id = _frontmatter_status_and_id(disk_p.read_text(encoding="utf-8"))
                                if disk_id:
                                    head_ids.add(disk_id)
                        preserve_ids = (
                            {disk_id} if (not had_any_head_blob and disk_id and disk_id in commits_by_id) else set()
                        )
                        for hid in (head_ids | ids_by_fname.get(fname_key, set())) - preserve_ids:
                            commits_by_id.pop(hid, None)
        return commits_by_path, commits_by_id

    def _get_tag_ancestors(self, tag_name: str) -> set[str]:
        """Return cached set of all commit SHAs reachable from tag_name via a single git rev-list query."""
        if tag_name not in self._tag_ancestors_cache:
            ancestors: set[str] = set()
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                output = subprocess.check_output(
                    ["git", "rev-list", f"refs/tags/{tag_name}"],
                    cwd=self.root,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    stderr=subprocess.DEVNULL,
                )
                ancestors = {ln.strip() for ln in output.splitlines() if ln.strip()}
            self._tag_ancestors_cache[tag_name] = ancestors
        return self._tag_ancestors_cache[tag_name]

    def get_applied_deltas(self) -> list[dict[str, Any]]:
        """Scan eidos/deltas and return only applied SpecDeltas (status == 'applied') with parsed frontmatter and git commits."""
        deltas_dir = self.eidos_dir / "deltas"
        if not deltas_dir.exists():
            return []

        delta_files = sorted(
            [p for p in deltas_dir.rglob("*.md") if p.is_file() and not p.is_symlink()],
            key=lambda p: (
                0 if "archive" not in p.relative_to(deltas_dir).parts else 1,
                p.name.lower(),
                str(p.relative_to(deltas_dir)).lower(),
            ),
        )
        batched_commits, commits_by_id = self._batch_resolve_delta_commits(deltas_dir)

        results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for df in delta_files:
            try:
                doc = parse_spec_file(df)
                if doc.doc_type != "delta/mutation" and not (
                    doc.doc_type == "unknown" and df.name.lower().startswith("dlt-")
                ):
                    continue
                fm = doc.frontmatter
                status = str(fm.get("status", "proposed")).strip().lower()
                if status != "applied":
                    continue
                delta_id = str(fm.get("id") or df.stem.upper()).strip()
                canonical_id = delta_id.upper()
                if canonical_id in seen_ids:
                    continue
                seen_ids.add(canonical_id)

                title = str(fm.get("title") or "")
                intent = fm.get("intent") or {}
                kind = str(intent.get("kind") or "feature") if isinstance(intent, dict) else "feature"
                motivation = (intent.get("motivation") or "") if isinstance(intent, dict) else ""
                if isinstance(motivation, str):
                    # Extract first sentence or summary (avoiding splits on 'vs.' or SemVer '2.0.0')
                    clean_mot = re.sub(r"\s+", " ", motivation).strip()
                    sentences = re.split(r"(?<!\bvs)(?<!\d\.\d)(?<=[.!?])\s+(?=[A-Z`\"'(])", clean_mot)
                    summary = _sanitize_changelog_text(sentences[0] if sentences else clean_mot)
                else:
                    summary = ""

                commit = commits_by_id.get(canonical_id) or batched_commits.get(df.resolve(), "")

                results.append(
                    {
                        "id": delta_id,
                        "title": title,
                        "status": status,
                        "kind": kind,
                        "mutations": fm.get("mutations") or [],
                        "summary": summary,
                        "motivation": motivation,
                        "file_path": df,
                        "relative_path": df.relative_to(self.root) if df.is_relative_to(self.root) else df,
                        "commit": commit,
                    }
                )
            except (OSError, ValueError) as exc:
                _logger.debug("Skipping unreadable SpecDelta %s during changelog scan: %s", df, exc)
                continue

        results.sort(key=lambda item: str(item["id"]).lower())
        return results

    def _resolve_delta_release(self, commit: str, tags: list[dict[str, str]]) -> str:
        """Find the earliest release tag containing the given commit, preferring canonical SemVer tags on co-tagged commits."""
        if not commit or not tags:
            return "Unreleased"

        matched_commit: str | None = None
        matched_ancestors: set[str] | None = None
        candidates: list[str] = []
        for tag in tags:
            t_name = tag["name"]
            anc = self._get_tag_ancestors(t_name)
            if commit not in anc:
                continue
            t_commit = tag.get("commit", "")
            if not candidates:
                matched_commit = t_commit
                matched_ancestors = anc
                candidates.append(t_name)
            elif (matched_commit and t_commit and t_commit == matched_commit) or (
                not (matched_commit and t_commit) and anc == matched_ancestors
            ):
                candidates.append(t_name)
            else:
                break

        if not candidates:
            return "Unreleased"
        if len(candidates) == 1:
            return candidates[0]
        semver_by_name = {name: self._semver_sort_key(name) for name in candidates}
        best = candidates[0]
        for cand in candidates[1:]:
            if self._is_preferred_cotag(cand, best, semver_by_name[cand], semver_by_name[best]):
                best = cand
        return best

    def _get_commits_between(self, prev_ref: str | None, target_ref: str) -> list[str]:
        """Fetch notable conventional commit subjects between two git revisions."""
        try:
            rev_range = f"{prev_ref}..{target_ref}" if prev_ref else target_ref
            cmd = ["git", "log", rev_range, "--no-merges", "--format=%s"]
            git_root = find_git_root(self.root)
            if git_root is not None and self.root != git_root.resolve():
                cmd.extend(["--", "."])
            else:
                cmd.append("--")
            raw = subprocess.check_output(
                cmd,
                cwd=self.root,
                text=True,
                encoding="utf-8",
                errors="replace",
                stderr=subprocess.DEVNULL,
            )
            commits = [c.strip() for c in raw.splitlines() if c.strip()]
            return commits
        except (OSError, subprocess.SubprocessError):
            return []

    def generate_changelog(self, include_unreleased: bool = True) -> str:
        """Compile a full Keep a Changelog document from living SpecDeltas and git tags."""
        tags = self.get_git_tags()
        deltas = self.get_applied_deltas()

        # Group deltas by matched tag name (e.g. "v0.7.0", "Unreleased")
        deltas_by_tag: dict[str, list[dict[str, Any]]] = {"Unreleased": []}
        for t in tags:
            deltas_by_tag[t["name"]] = []

        for d in deltas:
            rel = self._resolve_delta_release(d["commit"], tags)
            deltas_by_tag.setdefault(rel, []).append(d)

        # Build ReleaseSection instances
        sections: list[ReleaseSection] = []

        # 1. Unreleased section
        unreleased_deltas = deltas_by_tag.get("Unreleased", [])
        latest_tag_ref = f"refs/tags/{tags[-1]['name']}" if tags else None
        unreleased_commits = self._get_commits_between(latest_tag_ref, "HEAD")

        sec_unreleased = ReleaseSection(tag="Unreleased", version_label="Unreleased", date="")
        for d in unreleased_deltas:
            self._add_delta_to_section(sec_unreleased, d)

        # Also add unreleased conventional commits that don't duplicate deltas
        for msg in unreleased_commits:
            self._add_commit_to_section(sec_unreleased, msg, existing_deltas=unreleased_deltas)

        if include_unreleased and not sec_unreleased.is_empty():
            sections.append(sec_unreleased)

        # 2. Tagged releases (from newest to oldest)
        for i, t in enumerate(reversed(tags)):
            t_name = t["name"]
            t_date = t["date"]
            v_label = re.sub(r"^v(?=\d)", "", t_name)
            sec = ReleaseSection(tag=t_name, version_label=v_label, date=t_date)

            tag_deltas = deltas_by_tag.get(t_name, [])
            for d in tag_deltas:
                self._add_delta_to_section(sec, d)

            # If tag has few or no deltas, backfill from conventional commits
            tag_idx = len(tags) - 1 - i
            prev_tag_ref = f"refs/tags/{tags[tag_idx - 1]['name']}" if tag_idx > 0 else None
            tag_commits = self._get_commits_between(prev_tag_ref, f"refs/tags/{t_name}")

            for msg in tag_commits:
                self._add_commit_to_section(sec, msg, existing_deltas=tag_deltas)

            if not sec.is_empty():
                sections.append(sec)

        # Assemble markdown document
        project_name = self._resolve_project_name()
        header = (
            "# Changelog\n\n"
            f"All notable changes to {project_name} are documented in this file.\n\n"
            "The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),\n"
            "and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).\n\n"
            "Every major feature and architectural mutation is directly backed by an immutable\n"
            "**SpecDelta (`DLT-*`)** stored in the living specifications catalog.\n\n"
            "---\n\n"
        )

        body = "\n".join([s.to_markdown(self.repo_url) for s in sections])
        return header + body

    def _add_delta_to_section(self, section: ReleaseSection, delta: dict[str, Any]) -> None:
        """Classify a SpecDelta into Added, Changed, Fixed, Deprecated, or Removed using intent.kind and mutations[].operation."""
        from eidos.core.lifecycle.delta_engine import normalize_delta_mutation

        delta_id = str(delta.get("id") or "")
        title = _sanitize_changelog_text(str(delta.get("title") or ""))
        summary = _sanitize_changelog_text(str(delta.get("summary") or ""))
        kind = str(delta.get("kind") or "feature").lower()
        raw_mutations = delta.get("mutations") or []
        norm_mutations = [normalize_delta_mutation(m) for m in raw_mutations if isinstance(m, dict)]
        operations = [str(m.get("operation", "")).strip().lower() for m in norm_mutations if m.get("operation")]

        desc = f": {summary}" if summary and summary.lower() != title.lower() else ""
        item_text = f"**{title}** (`{delta_id}`){desc}"

        if kind == "bug":
            section.fixed.append(item_text)
        elif operations and all(op == "remove" for op in operations):
            section.removed.append(item_text)
        elif operations and all(op == "deprecate" for op in operations):
            section.deprecated.append(item_text)
        elif kind == "feature":
            if operations and all(op == "modify" for op in operations):
                section.changed.append(item_text)
            else:
                section.added.append(item_text)
        else:
            section.changed.append(item_text)

    def _add_commit_to_section(
        self,
        section: ReleaseSection,
        msg: str,
        existing_deltas: list[dict[str, Any]] | None = None,
    ) -> None:
        """Add a conventional commit message if not already represented by a delta."""
        clean = msg.strip()
        # Skip release chore commits (e.g. chore(release): prepare v0.7.0 release)
        if clean.startswith("chore(release):") or clean.startswith("chore: bump version"):
            return

        # Check if already mentioned by a delta ID in the section
        if existing_deltas:
            short_counts: dict[str, int] = {}
            for d in existing_deltas:
                sid = "-".join(str(d.get("id") or "").split("-")[:3]).upper()
                if sid:
                    short_counts[sid] = short_counts.get(sid, 0) + 1
            for d in existing_deltas:
                full_id = str(d.get("id") or "").strip()
                short_id = "-".join(full_id.split("-")[:3])
                full_match = bool(
                    full_id
                    and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(full_id)}(?![A-Za-z0-9_-])", clean, re.IGNORECASE)
                )
                short_match = bool(
                    short_id
                    and short_counts.get(short_id.upper(), 0) == 1
                    and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(short_id)}(?![A-Za-z0-9_-])", clean, re.IGNORECASE)
                )
                title_val = str(d.get("title") or "").strip()
                title_match = bool(title_val and title_val.lower() in clean.lower())
                if full_match or short_match or title_match:
                    return

        # Format and categorize by conventional commit prefix
        m = re.match(r"^(feat|fix|refactor)(?:\([^)]+\))?!?:\s*(.+)$", clean)
        if not m:
            return
        prefix, raw_desc = m.group(1), m.group(2).strip()
        if not raw_desc:
            return
        desc = raw_desc[0].upper() + raw_desc[1:]
        if prefix == "feat":
            if not any(desc.lower() in a.lower() for a in section.added):
                section.added.append(desc)
        elif prefix == "fix":
            if not any(desc.lower() in f.lower() for f in section.fixed):
                section.fixed.append(desc)
        elif prefix == "refactor" and not any(desc.lower() in c.lower() for c in section.changed):
            section.changed.append(desc)

    def update_changelog_files(
        self,
        output_file: Path | None = None,
        update_docs: bool = True,
        include_unreleased: bool = True,
    ) -> dict[str, Any]:
        """Generate and write CHANGELOG.md, update docs/changelog.md, and register in zensical.toml."""
        import tempfile

        content = self.generate_changelog(include_unreleased=include_unreleased)

        default_raw = self.root / "CHANGELOG.md"
        raw_target = Path(output_file) if output_file is not None else default_raw
        if raw_target.is_symlink():
            raise ValueError(f"Changelog output path '{raw_target}' cannot be a symbolic link.")

        raw_abs = raw_target if raw_target.is_absolute() else (Path.cwd() / raw_target)
        stop_ancestors: set[Path] = {self.root, self.root.resolve()}
        for base in (Path(tempfile.gettempdir()), Path.cwd(), Path.home()):
            stop_ancestors.add(base)
            resolved_base = _safe_resolve_or_none(base)
            if resolved_base is not None:
                stop_ancestors.add(resolved_base)
        for anc in raw_abs.parents:
            if anc in stop_ancestors or anc.absolute() in stop_ancestors:
                break
            if anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc"):
                break
            if anc.is_symlink():
                raise ValueError(
                    f"Parent directory '{anc}' of changelog output path '{raw_target}' cannot be a symbolic link."
                )
            if (anc / ".git").exists():
                break

        default_target = default_raw.resolve()
        target_file = _safe_resolve_or_none(raw_target)
        if target_file is None:
            raise ValueError(f"Changelog output path '{raw_target}' cannot be resolved safely.")
        target_root = self.root if target_file.is_relative_to(self.root) else None
        if target_file.is_symlink():
            raise ValueError(f"Changelog output path '{target_file}' cannot be a symbolic link.")
        safe_write_text(target_file, content, root=target_root, error_cls=ValueError)

        docs_dir = self.root / "docs"
        docs_changelog = docs_dir / "changelog.md"
        symlink_created = False

        if update_docs:
            safe_mkdir(docs_dir, root=self.root, error_cls=ValueError)
            if docs_changelog.is_symlink() or docs_changelog.exists():
                try:
                    safe_unlink(
                        docs_changelog,
                        root=self.root,
                        missing_ok=True,
                        allow_symlink=True,
                        error_cls=ValueError,
                    )
                except OSError as exc:
                    if docs_changelog.is_symlink():
                        raise ValueError(f"Refusing to write through symbolic link '{docs_changelog}': {exc}") from exc
            if docs_changelog.is_symlink():
                raise ValueError(f"Refusing to write through symbolic link '{docs_changelog}'.")
            if target_file == default_target:
                try:
                    os.symlink("../CHANGELOG.md", docs_changelog)
                    symlink_created = True
                except OSError:
                    # Fallback to direct content copy (never through a remaining symlink)
                    if docs_changelog.is_symlink():
                        raise ValueError(f"Refusing to write through symbolic link '{docs_changelog}'.") from None
                    safe_write_text(docs_changelog, content, root=self.root, error_cls=ValueError)
            else:
                safe_write_text(docs_changelog, content, root=self.root, error_cls=ValueError)

            # Ensure zensical.toml includes Changelog in nav
            self._ensure_zensical_nav()

        return {
            "output_file": str(target_file),
            "docs_file": str(docs_changelog) if update_docs else None,
            "symlink_created": symlink_created,
            "bytes_written": len(content.encode("utf-8")),
        }

    def _ensure_zensical_nav(self) -> bool:
        """Ensure { 'Changelog' = 'changelog.md' } is declared in zensical.toml nav."""
        cfg_file = self.root / "zensical.toml"
        if cfg_file.is_symlink():
            raise ValueError(f"Zensical configuration '{cfg_file}' cannot be a symbolic link.")
        if not cfg_file.exists():
            return False
        validate_contained_path(cfg_file, root=self.root, error_cls=ValueError)

        text = cfg_file.read_text(encoding="utf-8")
        if "changelog.md" in text:
            return False

        # Insert right after Contributing or before Eidos Portal ↗
        pattern = r'(\{\s*"Contributing"\s*=\s*"contributing\.md"\s*\},)'
        replacement = r'\1\n  { "Changelog" = "changelog.md" },'
        if re.search(pattern, text):
            new_text = re.sub(pattern, replacement, text, count=1)
            safe_write_text(cfg_file, new_text, root=self.root, error_cls=ValueError)
            return True
        return False
