"""Tests for drift import boundaries, ratchets, untouched consumers, path/monorepo scoping, and Git commit-range isolation."""

from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.vcs.drift import classify_changed_files, detect_drift

runner = CliRunner()


_SPEC_BASE = """---
type: tech/container
id: CNT-X
title: X
container_type: service
runtime: Python
source_path: src/pkg
---
# X

Original prose.
"""
_CODE_OLD = "def existing():\n    return 1\n"
_CODE_WITH_CLASS = _CODE_OLD + "\n\nclass Foo:\n    def run(self):\n        return 1\n"


def test_polyglot_test_file_classification():
    """Verify Initiative D: classify_changed_files recognizes polyglot test files."""
    poly_files = [
        "src/app.ts",
        "packages/auth/src/index.test.ts",
        "packages/auth/src/session.spec.ts",
        "packages/ui/button.test.tsx",
        "packages/ui/card.spec.jsx",
        "pkg/server/server_test.go",
        "crates/core/src/parser_test.rs",
        "tests/integration.rs",
        "src/test/java/UserServiceTest.java",
        "src/test/kotlin/OrderServiceSpec.kt",
        "src/test/kotlin/PaymentServiceTest.kt",
        "tests/test_something.py",
        "src/utils/test_helper.py",
    ]
    classification = classify_changed_files(poly_files)
    assert "src/app.ts" in classification.code_files
    assert "src/utils/test_helper.py" in classification.code_files
    assert len(classification.test_files) == 11
    assert "packages/auth/src/index.test.ts" in classification.test_files
    assert "packages/ui/button.test.tsx" in classification.test_files
    assert "pkg/server/server_test.go" in classification.test_files
    assert "crates/core/src/parser_test.rs" in classification.test_files
    assert "tests/integration.rs" in classification.test_files
    assert "src/test/java/UserServiceTest.java" in classification.test_files
    assert "src/test/kotlin/OrderServiceSpec.kt" in classification.test_files
    assert "tests/test_something.py" in classification.test_files


def test_is_polyglot_test_file_ancestor_robustness():
    """Verify is_polyglot_test_file does not falsely classify code files when ancestor path has 'test'."""
    from pathlib import Path

    from eidos.core.workspace.project import is_polyglot_test_file

    repo = Path("/home/testuser/work/test-project")
    code_file = repo / "src" / "app.py"
    ts_code = repo / "src" / "index.ts"
    go_code = repo / "cmd" / "server.go"
    rs_code = repo / "crates" / "core" / "src" / "lib.rs"
    java_code = repo / "src" / "main" / "java" / "App.java"

    # Should all be recognized as non-tests
    assert not is_polyglot_test_file(code_file, repo_root=repo)
    assert not is_polyglot_test_file(ts_code, repo_root=repo)
    assert not is_polyglot_test_file(go_code, repo_root=repo)
    assert not is_polyglot_test_file(rs_code, repo_root=repo)
    assert not is_polyglot_test_file(java_code, repo_root=repo)

    # Real tests inside the repo should be recognized
    assert is_polyglot_test_file(repo / "tests" / "test_app.py", repo_root=repo)
    assert is_polyglot_test_file(repo / "tests" / "integration.rs", repo_root=repo)
    assert is_polyglot_test_file(repo / "cmd" / "server_test.go", repo_root=repo)
    assert is_polyglot_test_file(repo / "src" / "app.spec.ts", repo_root=repo)


def test_is_polyglot_test_file_string_and_ancestor_test():
    """Verify is_polyglot_test_file handles str inputs and ignores ancestor /test/ directory components."""
    from pathlib import Path

    from eidos.core.workspace.project import is_polyglot_test_file

    # String input support
    assert is_polyglot_test_file("tests/test_auth.py")
    assert is_polyglot_test_file("src/client.test.ts")
    assert not is_polyglot_test_file("src/client.ts")

    # Ancestor user directory named 'test' should not make code files tests
    assert not is_polyglot_test_file(Path("/home/test/myproject/src/main.py"))
    assert not is_polyglot_test_file(Path("/home/test/myproject/src/index.ts"))


def test_classify_changed_files_repo_named_eidos(tmp_path):
    """Verify repo root named eidos does not falsely classify package.json or setup.py as living specs."""
    from eidos.vcs.drift import classify_changed_files

    repo_dir = tmp_path / "eidos"
    repo_dir.mkdir()

    # Files at root of repo
    pkg_json = repo_dir / "package.json"
    code_file = repo_dir / "src" / "index.js"
    real_spec = repo_dir / "eidos" / "system.md"

    classified = classify_changed_files(
        [str(pkg_json), str(code_file), str(real_spec)],
        repo_root=repo_dir,
    )

    assert str(pkg_json) in classified.other_files
    assert str(pkg_json) not in classified.spec_files
    assert str(code_file) in classified.code_files
    assert str(real_spec) in classified.spec_files


def test_classify_changed_files_ancestor_path_named_docs(tmp_path):
    """Verify paths containing 'docs' above the repo root do not classify code files as doc files."""
    from eidos.vcs.drift import classify_changed_files

    repo_dir = tmp_path / "docs" / "myproject"
    repo_dir.mkdir(parents=True)
    code_file = repo_dir / "src" / "app.py"

    classified = classify_changed_files([str(code_file)], repo_root=repo_dir)
    assert str(code_file) in classified.code_files
    assert str(code_file) not in classified.doc_files


def test_classify_changed_files_custom_eidos_dir(tmp_path):
    """Verify classify_changed_files correctly classifies spec and delta files under a custom eidos_dir."""
    from eidos.vcs.drift import classify_changed_files

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True)
    custom_specs = repo_dir / "specs"
    custom_specs.mkdir()
    (custom_specs / "deltas").mkdir()

    spec_file = custom_specs / "system.md"
    spec_file.write_text("# System\n", encoding="utf-8")
    delta_file = custom_specs / "deltas" / "dlt-2026-001.md"
    delta_file.write_text("# Delta\n", encoding="utf-8")
    code_file = repo_dir / "src" / "main.py"
    code_file.parent.mkdir(parents=True)
    code_file.write_text("print('hi')\n", encoding="utf-8")

    files = [str(spec_file), str(delta_file), str(code_file)]
    classified = classify_changed_files(files, repo_root=repo_dir, eidos_dir=custom_specs)

    assert str(spec_file) in classified.spec_files
    assert str(delta_file) in classified.delta_files
    assert str(code_file) in classified.code_files


def test_is_generated_or_vendored_scalar_string_and_path_input(tmp_path):
    """Verify is_generated_or_vendored accepts scalar str and Path inputs without splitting into characters."""
    import subprocess

    from eidos.core.workspace.project import is_generated_or_vendored

    # 1. If repo has no .git, returns empty set cleanly
    non_git = tmp_path / "non_git"
    non_git.mkdir()
    assert is_generated_or_vendored(non_git, "src/some_file.py") == set()
    assert is_generated_or_vendored(non_git, Path("src/some_file.py")) == set()

    # 2. Real git repo with .gitattributes marking *.gen.py as linguist-generated
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    (repo / ".gitattributes").write_text("*.gen.py linguist-generated=true\n", encoding="utf-8")

    assert is_generated_or_vendored(repo, "src/foo.gen.py") == {"src/foo.gen.py"}
    assert is_generated_or_vendored(repo, Path("src/foo.gen.py")) == {"src/foo.gen.py"}
    assert is_generated_or_vendored(repo, "src/normal.py") == set()


def test_classify_changed_files_batches_is_generated_or_vendored(tmp_path, monkeypatch):
    """Verify classify_changed_files batches is_generated_or_vendored into a single invocation."""
    from eidos.vcs.drift import classify_changed_files

    calls = []

    def mock_is_generated_or_vendored(repo_root, rel_paths):
        calls.append((repo_root, list(rel_paths)))
        # Mark generated.py as vendored
        return {p for p in rel_paths if "generated.py" in p}

    monkeypatch.setattr("eidos.vcs.diff.is_generated_or_vendored", mock_is_generated_or_vendored)

    files = [
        "src/app.py",
        "src/utils.py",
        "src/generated.py",
        "tests/test_app.py",
        "eidos/system.md",
    ]
    classification = classify_changed_files(files, repo_root=tmp_path)

    # Must be called exactly once with all candidate code and test paths batched together
    assert len(calls) == 1
    assert calls[0][0] == tmp_path.resolve()
    assert set(calls[0][1]) == {"src/app.py", "src/utils.py", "src/generated.py", "tests/test_app.py"}

    # Non-generated code files kept in code_files, generated file excluded
    assert "src/app.py" in classification.code_files
    assert "src/utils.py" in classification.code_files
    assert "src/generated.py" not in classification.code_files
    assert "src/generated.py" in classification.other_files


def test_resolve_base_ref_single_pass(tmp_path, monkeypatch):
    """Verify _resolve_base_ref resolves the candidate Git ref and detect_drift invokes it at most once across multiple files."""
    import subprocess

    from eidos.vcs.drift import _resolve_base_ref

    orig_run = subprocess.run

    # 1. Explicit base ref that verifies successfully
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, cwd=None, capture_output=False, check=False: type(
            "SubprocessResult", (), {"returncode": 0 if cmd[-1] in ("origin/main", "feat/my-branch") else 1}
        )(),
    )

    res = _resolve_base_ref(tmp_path, "feat/my-branch")
    assert res == "feat/my-branch"

    # 2. None supplied -> falls back to candidate list
    res_default = _resolve_base_ref(tmp_path, None)
    assert res_default == "origin/main"

    # 3. Real git repo with multiple modified code and spec files: detect_drift calls _resolve_base_ref at most once
    monkeypatch.setattr("subprocess.run", orig_run)
    repo = tmp_path / "git_repo"
    repo.mkdir()

    def git(*args):
        orig_run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "eidos" / "architecture" / "containers").mkdir(parents=True)
    (repo / "src" / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "pkg" / "b.py").write_text("def b():\n    return 1\n", encoding="utf-8")
    (repo / "eidos" / "architecture" / "containers" / "x.md").write_text(_SPEC_BASE, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c1")

    git("checkout", "-qb", "feat")
    (repo / "src" / "pkg" / "a.py").write_text("def a(x: int):\n    return x\n", encoding="utf-8")
    (repo / "src" / "pkg" / "b.py").write_text("def b(y: int):\n    return y\n", encoding="utf-8")
    (repo / "eidos" / "architecture" / "containers" / "x.md").write_text(
        _SPEC_BASE + "\nUpdated signatures for a and b.\n", encoding="utf-8"
    )
    git("add", "-A")
    git("commit", "-qm", "c2")

    resolve_calls: list[str | None] = []
    orig_resolve_base = _resolve_base_ref

    def spy_resolve_base(r, b=None):
        resolve_calls.append(b)
        return orig_resolve_base(r, b)

    monkeypatch.setattr("eidos.vcs.diff._resolve_base_ref", spy_resolve_base)
    drift_res = detect_drift(repo_root=repo, eidos_dir=repo / "eidos")
    assert len(resolve_calls) == 1
    assert drift_res.drift_detected is False


def test_git_resolution_error_on_invalid_explicit_base(tmp_path):
    """DLT-2026-053: Fail closed when an explicitly provided base ref cannot be resolved."""
    import pytest

    from eidos.vcs.drift import GitResolutionError, detect_drift, get_git_diff_files

    with pytest.raises(GitResolutionError, match="Cannot resolve base Git reference 'non-existent-ref'"):
        get_git_diff_files(tmp_path, base_ref="non-existent-ref")

    with pytest.raises(GitResolutionError, match="Cannot resolve base Git reference 'non-existent-ref'"):
        detect_drift(repo_root=tmp_path, base_ref="non-existent-ref")


def test_git_resolution_error_on_orphan_base_without_merge_base(tmp_path):
    """DLT-2026-053: Fail closed when an explicit base_ref is a valid branch but shares no common ancestor with HEAD."""
    import subprocess

    from eidos.vcs.drift import GitResolutionError, detect_drift, get_git_diff_files

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "main commit")

    git("checkout", "--orphan", "orphan-branch")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "orphan commit")

    with pytest.raises(GitResolutionError, match="Cannot find merge base between 'main' and 'HEAD'"):
        get_git_diff_files(tmp_path, base_ref="main")

    with pytest.raises(GitResolutionError, match="Cannot find merge base between 'main' and 'HEAD'"):
        detect_drift(repo_root=tmp_path, base_ref="main")


def test_cli_drift_exits_nonzero_on_git_resolution_error():
    """DLT-2026-053: eidos drift --base <bad_ref> surfaces Git Resolution Error and exits 1."""
    res = runner.invoke(app, ["drift", "--base", "invalid-branch-xyz"])
    assert res.exit_code == 1
    assert "Git Resolution Error:" in res.output
    assert "invalid-branch-xyz" in res.output


def test_preserve_valid_empty_three_dot_diff(tmp_path):
    """DLT-2026-053: Zero changes between merge-base and head returns [] without falling back to 2-dot diff."""
    import subprocess

    from eidos.vcs.drift import get_git_diff_files

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "initial on main")

    # Create feature branch pointing to exact same commit
    git("checkout", "-qb", "feat-empty")

    # On main, commit a new change to make main tip advance past feature branch
    git("checkout", "-q", "main")
    (tmp_path / "other.py").write_text("print('other')\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "advance main")

    git("checkout", "-q", "feat-empty")
    # 3-dot diff (merge-base between main and feat-empty is commit 1; feat-empty has 0 changes since commit 1)
    diff_files = get_git_diff_files(tmp_path, base_ref="main", head_ref="HEAD")
    assert diff_files == []


def test_merge_base_file_content_comparison(tmp_path):
    """DLT-2026-053: _get_file_versions retrieves old_content from merge-base SHA, not base branch tip."""
    import subprocess

    from eidos.vcs.drift import _get_file_versions

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("v1_base\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c1: base v1")

    # Branch feature from c1
    git("checkout", "-qb", "feat-branch")
    (tmp_path / "app.py").write_text("v2_feature\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c2: feature v2")

    # Advance main with c3
    git("checkout", "-q", "main")
    (tmp_path / "app.py").write_text("v3_main_tip\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c3: main tip v3")

    # Inspect from feature branch
    git("checkout", "-q", "feat-branch")
    old_c, new_c = _get_file_versions(tmp_path, "app.py", base_ref="main", head_ref="HEAD")
    assert old_c == "v1_base\n"
    assert new_c == "v2_feature\n"


def test_path_in_requires_separator_boundary_and_no_slug_fallback(tmp_path):
    """Verify _path_in rejects non-boundary suffix collisions and map_code_to_components does not fallback to slug matching."""
    from eidos.vcs.drift import _path_in, map_code_to_components

    assert _path_in("eidos/architecture/containers/other-core.md", {"core.md"}) is False
    assert _path_in("eidos/architecture/containers/core.md", {"architecture/containers/core.md"}) is True

    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    cnts_dir.mkdir(parents=True)
    (cnts_dir / "core.md").write_text(
        """---
type: tech/container
id: CNT-EIDOS-CORE
title: Core Engine
source_path: src/core
components: []
---
# Core Engine
""",
        encoding="utf-8",
    )

    mappings = map_code_to_components(eidos_dir, ["src/unrelated/core.py"], repo_root=tmp_path)
    assert mappings == []


def test_git_diff_lists_both_sides_of_renames(tmp_path):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: the changed-file list keeps the deleted source of a rename so eidos can pair
    moves by content itself."""
    import subprocess

    from eidos.vcs.drift import get_git_diff_files

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "a.py").write_text(_CODE_WITH_CLASS, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("mv", "a.py", "b.py")
    assert {"a.py", "b.py"} <= set(get_git_diff_files(tmp_path, uncommitted=True))
    git("commit", "-qm", "rename")
    assert {"a.py", "b.py"} <= set(get_git_diff_files(tmp_path, base_ref="HEAD~1"))


def test_nested_docs_subpackage_treated_as_code(tmp_path):
    """INV-DRIFT-DETECTION-ACCURACY: root-anchored docs/ exempts docs, but nested src/pkg/docs is code."""
    changed = [
        "docs/guide.md",
        "docs/sub/readme.md",
        "src/pkg/docs/renderer.py",
        "src/docs/builder.py",
    ]
    res = classify_changed_files(changed, repo_root=tmp_path)
    assert set(res.doc_files) == {"docs/guide.md", "docs/sub/readme.md"}
    assert set(res.code_files) == {"src/pkg/docs/renderer.py", "src/docs/builder.py"}


def test_src_test_helpers_and_package_path_test_classification(tmp_path, monkeypatch):
    """DLT-2026-051: src/app/test_helpers.py and <package_path>/test_helpers.py are production code, while nested tests/ is test."""
    from eidos.core.workspace.project import is_polyglot_test_file
    from eidos.vcs.drift import classify_changed_files

    assert is_polyglot_test_file("src/app/test_helpers.py", repo_root=tmp_path) is False
    assert (
        is_polyglot_test_file("backend/app/test_helpers.py", repo_root=tmp_path, package_paths=["backend/app"]) is False
    )
    assert is_polyglot_test_file("src/pkg/tests/test_unit.py", repo_root=tmp_path) is True

    # Calling with relative path when CWD is <repo>/tests must not prepend tests/
    tests_cwd = tmp_path / "tests"
    tests_cwd.mkdir(parents=True)
    monkeypatch.chdir(tests_cwd)
    assert is_polyglot_test_file("src/app/test_helpers.py", repo_root=tmp_path) is False

    classified = classify_changed_files(
        ["src/app/test_helpers.py", "src/pkg/tests/test_unit.py"],
        repo_root=tmp_path,
    )
    assert "src/app/test_helpers.py" in classified.code_files
    assert "src/pkg/tests/test_unit.py" in classified.test_files


def test_dlt_2026_068_unquoted_git_paths_container_invariants_and_reconcile(tmp_path):
    """Verify DLT-2026-068: unquoted git paths and top-level tech/container invariants."""  # eidos:fixture
    import subprocess

    from eidos.core.workspace.project import get_tracked_files
    from eidos.vcs.diff import get_git_diff_files
    from eidos.vcs.drift import extract_invariants_and_verify

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # 1. File with spaces and non-ASCII characters must not be returned quoted/octal-escaped
    src_dir = tmp_path / "src" / "pkg"
    src_dir.mkdir(parents=True)
    unicode_rel = "src/pkg/my café.py"
    (tmp_path / unicode_rel).write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "initial")

    tracked = get_tracked_files(tmp_path)
    assert tracked is not None
    assert unicode_rel in tracked

    (tmp_path / unicode_rel).write_text("def greet(name: str):\n    return name\n", encoding="utf-8")
    diff_files = get_git_diff_files(tmp_path, uncommitted=True)
    assert unicode_rel in diff_files

    # 2. Top-level tech/container invariants and components invariants
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    caps_dir = eidos_dir / "domains" / "core" / "capabilities"
    cnts_dir.mkdir(parents=True)
    caps_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    (cnts_dir / "pkg.md").write_text(
        """---
type: tech/container
id: CNT-PKG
title: Pkg Container
container_type: library
runtime: Python
source_path: src/pkg
invariants:
  - id: INV-CNT-TOP-LEVEL
    rule: Container-level invariant
    test_binding: tests/test_pkg.py::test_cnt_top
---
# Pkg Container
""",
        encoding="utf-8",
    )
    cmps_dir = eidos_dir / "architecture" / "components"
    cmps_dir.mkdir(parents=True, exist_ok=True)
    (cmps_dir / "c4-internal.md").write_text(
        """---
type: tech/component
id: CMP-C4-INTERNAL
title: C4 Internal
container: CNT-PKG
source_path: src/pkg/internal.py
invariants:
  - id: INV-CMP-C4-INTERNAL
    rule: C4 internal component invariant
    test_binding: tests/test_pkg.py::test_c4_internal
---
# C4 Internal
""",
        encoding="utf-8",
    )
    (caps_dir / "cap-pkg.md").write_text(
        """---
type: product/capability
id: CAP-PKG-001
title: Pkg Capability
domain: DOM-CORE
status: active
business:
  jtbd: Run Pkg
technical:
  containers:
    - CNT-PKG
---
# Pkg Capability
""",
        encoding="utf-8",
    )
    (tests_dir / "test_pkg.py").write_text(
        "# INV-CNT-TOP-LEVEL\ndef test_cnt_top():\n    assert True\n\n\n"
        "# INV-CMP-C4-INTERNAL\ndef test_c4_internal():\n    assert True\n",
        encoding="utf-8",
    )

    invs = {inv.invariant_id: inv for inv in extract_invariants_and_verify(eidos_dir, tmp_path)}
    assert invs["INV-CNT-TOP-LEVEL"].has_test_coverage is True
    assert invs["INV-CNT-TOP-LEVEL"].spec_id == "CNT-PKG"
    assert invs["INV-CMP-C4-INTERNAL"].has_test_coverage is True
    assert invs["INV-CMP-C4-INTERNAL"].spec_id == "CMP-C4-INTERNAL"


def test_nested_spec_subpackage_treated_as_code(tmp_path):
    """Verify nested src/.../spec/*.py and src/.../testing/*.py subpackages are classified as code_files while root spec/, testing/, and nested tests/ are test_files."""
    from eidos.core.workspace.project import is_polyglot_test_file

    assert is_polyglot_test_file("src/pkg/spec/validator.py", repo_root=tmp_path) is False
    assert is_polyglot_test_file("src/pkg/specs/models.py", repo_root=tmp_path) is False
    assert is_polyglot_test_file("src/pkg/testing/helpers.py", repo_root=tmp_path) is False
    assert is_polyglot_test_file("spec/auth_helper.py", repo_root=tmp_path) is True
    assert is_polyglot_test_file("testing/python/approx.py", repo_root=tmp_path) is True
    assert is_polyglot_test_file("src/pkg/tests/test_validator.py", repo_root=tmp_path) is True

    classified = classify_changed_files(
        [
            "src/pkg/spec/validator.py",
            "src/pkg/specs/models.py",
            "src/pkg/testing/helpers.py",
            "spec/auth_helper.py",
            "testing/python/approx.py",
            "src/pkg/tests/test_validator.py",
        ],
        repo_root=tmp_path,
    )
    assert set(classified.code_files) == {
        "src/pkg/spec/validator.py",
        "src/pkg/specs/models.py",
        "src/pkg/testing/helpers.py",
    }
    assert set(classified.test_files) == {
        "spec/auth_helper.py",
        "testing/python/approx.py",
        "src/pkg/tests/test_validator.py",
    }


def test_deep_review_subsystem_4_shallow_clone_deleted_spec_and_json_cli(tmp_path):
    """Verify shallow clone auto-discovery fails closed, deleted specs are not substantive updates,
    and SpecValidator rejects frontmatter-less .md files."""
    import subprocess

    import pytest

    from eidos.core.spec.validator import SpecValidator
    from eidos.vcs.diff import GitResolutionError, _resolve_base_and_merge_base
    from eidos.vcs.structural import _SpecDiffInspector

    # 1. Deleted spec (new is None) is NOT treated as a substantive spec update
    inspector = _SpecDiffInspector(
        tmp_path,
        base_ref=None,
        head_ref="HEAD",
        uncommitted=True,
    )
    inspector._versions["eidos/architecture/containers/cnt-x.md"] = (
        "---\nid: CNT-X\n---\n# Old\n",
        None,
    )
    assert inspector.is_substantive("eidos/architecture/containers/cnt-x.md") is False

    # 2. Shallow clone (.git/shallow exists) fails closed when base_ref is not resolvable during auto-discovery
    repo = tmp_path / "shallow_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    (repo / ".git" / "shallow").write_text("deadbeef\n", encoding="utf-8")
    with pytest.raises(GitResolutionError, match="shallow"):
        _resolve_base_and_merge_base(repo, base_ref=None, head_ref="HEAD")

    # 3. SpecValidator surfaces non-exempt .md missing YAML frontmatter
    dom_dir = tmp_path / "eidos" / "domains"
    dom_dir.mkdir(parents=True, exist_ok=True)
    (dom_dir / "dom-test.md").write_text("# Missing Frontmatter\nBody only.\n", encoding="utf-8")
    val_rep = SpecValidator().validate_directory(tmp_path / "eidos")
    assert not val_rep.is_clean
    assert any("frontmatter delimiter ('---')" in msg for msgs in val_rep.schema_errors.values() for msg in msgs)


def test_real_git_structural_and_design_drift_and_cache_mtime_hit(tmp_path):
    """End-to-end Git test (zero diff/version mocks) for structural drift, comment-only vs substantive spec edit,
    design token drift, HEAD==main fallback to HEAD~1, invalid head_ref, and test_binding_cache SHA-256 hit."""  # eidos:fixture
    import os
    import sqlite3
    import subprocess
    import time

    import pytest

    import eidos.core.index.graph.graph_index as gi
    from eidos.vcs.diff import GitResolutionError
    from eidos.vcs.drift import detect_drift
    from eidos.vcs.invariants import _load_or_update_test_binding_cache

    repo = tmp_path / "real_git_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    ds_dir = eidos_dir / "design" / "systems" / "core"
    clt_dir = eidos_dir / "design" / "clients" / "web"
    pol_dir = eidos_dir / "policies"
    svc_dir = repo / "src" / "svc"
    tests_dir = repo / "tests"
    for d in (cnt_dir, ds_dir, clt_dir, pol_dir, svc_dir, tests_dir):
        d.mkdir(parents=True)

    cnt_file = cnt_dir / "cnt-svc.md"
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Order Service\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/svc\n"
        "---\n"
        "# Order Service\n\n"
        "Baseline architecture.\n",
        encoding="utf-8",
    )
    tokens_file = ds_dir / "tokens.json"
    tokens_file.write_text(
        '{"color": {"primary": {"$value": "#0055ff", "$type": "color"}}}',
        encoding="utf-8",
    )
    (ds_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-CORE\n"
        "title: Core Tokens\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Core Tokens\n",
        encoding="utf-8",
    )
    (clt_dir / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "platform: web-spa\n"
        "container: CNT-SVC\n"
        "design_system: DS-CORE\n"
        "---\n"
        "# Web Client\n",
        encoding="utf-8",
    )
    (pol_dir / "pol.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-SVC-001\n"
        "title: Service Policy\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"
        "    rule: Service handler must be tested.\n"
        "    test_binding: tests/test_svc.py::test_inv_svc\n"
        "---\n"
        "# Service Policy\n",
        encoding="utf-8",
    )
    handler_py = svc_dir / "handler.py"
    handler_py.write_text("def health() -> bool:\n    return True\n", encoding="utf-8")
    theme_css = svc_dir / "theme.css"
    theme_css.write_text(":root { --color-primary: #0055ff; }\n", encoding="utf-8")
    test_file = tests_dir / "test_svc.py"
    test_file.write_text("def test_inv_svc():\n    # INV-SVC-001\n    assert True\n", encoding="utf-8")

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial baseline"], cwd=repo, check=True, capture_output=True)

    try:
        # 1. Structural addition in code + comment-only edit in cnt-svc.md -> drift detected!
        handler_py.write_text(
            "def health() -> bool:\n    return True\n\ndef process_order(order_id: str) -> dict:\n    return {'id': order_id}\n",
            encoding="utf-8",
        )
        cnt_file.write_text(
            cnt_file.read_text(encoding="utf-8") + "<!-- trivial comment only -->\n",
            encoding="utf-8",
        )
        rep1 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep1.drift_detected is True
        assert len(rep1.trivially_covered_files) >= 1
        assert "CNT-SVC" in rep1.touched_components

        # 2. Substantive update to cnt-svc.md -> structural drift resolved!
        cnt_file.write_text(
            cnt_file.read_text(encoding="utf-8") + "\nAdded process_order endpoint handler.\n",
            encoding="utf-8",
        )
        rep2 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep2.drift_detected is False

        # 3. Modify CSS token in src/svc/theme.css without updating tokens.json -> design drift detected!
        theme_css.write_text(":root { --color-primary: #ff0055; }\n", encoding="utf-8")
        rep3 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep3.drift_detected is True
        assert len(rep3.uncovered_design_files) >= 1

        # 4. Update tokens.json -> design drift resolved!
        tokens_file.write_text(
            '{"color": {"primary": {"$value": "#ff0055", "$type": "color"}}}',
            encoding="utf-8",
        )
        rep4 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep4.drift_detected is False

        # 5. Commit on main so HEAD == main, then run detect_drift(uncommitted=False) to exercise HEAD~1 fallback
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "feat: add process_order and update tokens"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        rep_committed = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=False)
        assert rep_committed.drift_detected is False
        assert "src/svc/handler.py" in rep_committed.classification.code_files

        # 6. Invalid head_ref raises GitResolutionError
        with pytest.raises(GitResolutionError, match="Cannot resolve head Git reference"):
            detect_drift(repo_root=repo, eidos_dir=eidos_dir, head_ref="nonexistent-head-999", uncommitted=False)

        # 7. test_binding_cache SHA-256 hit when mtime_ns changes but content is identical
        _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
        db_path = eidos_dir / ".cache" / "index.db"
        bump_ns = time.time_ns() + 5_000_000_000
        os.utime(test_file, ns=(bump_ns, bump_ns))
        cached = _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
        assert "tests/test_svc.py" in cached
        import contextlib

        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            cached_mtime = conn.execute(
                "SELECT mtime_ns FROM test_binding_cache WHERE file_path = 'tests/test_svc.py';"
            ).fetchone()
            assert cached_mtime is not None and cached_mtime[0] == test_file.stat().st_mtime_ns
    finally:
        if gi._INDEX_INSTANCE is not None:
            gi._INDEX_INSTANCE.close()
            gi._INDEX_INSTANCE = None


def test_origin_main_head_fallback_remediation_prompt_and_line_level_fixture(tmp_path):
    """Verify Bugs 2, 13, 14: origin/main==HEAD advances to HEAD~1, generate_remediation_prompt includes validation/invariant
    errors alongside code_files, and line-level # eidos:fixture skips only that line."""  # eidos:fixture
    import subprocess

    from eidos.core.spec.validator import ValidationReport
    from eidos.vcs.diff import ChangedFilesClassification, _resolve_base_and_merge_base, get_git_diff_files
    from eidos.vcs.drift import DriftCheckResult, InvariantTrace, detect_orphan_invariants, generate_remediation_prompt

    # 1. Bug 2: When both origin/main and main point to HEAD, _resolve_base_and_merge_base advances to HEAD~1
    repo = tmp_path / "origin_main_repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    (repo / "first.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c1"], cwd=repo, check=True, capture_output=True)
    (repo / "second.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c2"], cwd=repo, check=True, capture_output=True)
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", head_sha],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    resolved_base, _resolved_mb, fell_back = _resolve_base_and_merge_base(repo, None, "HEAD")
    assert fell_back is False
    assert resolved_base == "HEAD~1"
    assert get_git_diff_files(repo, uncommitted=False) == ["second.py"]

    # 2. Bug 13: generate_remediation_prompt renders validation_errors, uncovered_invariants, and orphan_invariants even when code_files is non-empty
    val_rep = ValidationReport(
        schema_errors={"eidos/policies/bad.md": ["Missing required 'rule'"]},
        broken_references=["CMP-GHOST referenced in CNT-CORE"],
    )
    drift_res = DriftCheckResult(
        is_clean=False,
        drift_detected=True,
        workflow_mode="direct",
        classification=ChangedFilesClassification(code_files=["src/app.py"]),
        validation_report=val_rep,
        touched_components=["CNT-CORE"],
        invariants=[
            InvariantTrace(
                invariant_id="INV-UNCOVERED-001",
                rule="Must be covered.",
                spec_path="eidos/policies/pol.md",
                spec_id="POL-001",
                test_binding="tests/test_app.py::test_missing",
                has_test_coverage=False,
                matching_tests=[],
            )
        ],
        orphan_invariants=[("INV-ORPHAN-999", "tests/test_app.py::test_orphan")],
    )
    prompt = generate_remediation_prompt(drift_res)
    assert "Modified Source Code Files (causing drift):" in prompt
    assert "src/app.py" in prompt
    assert "Governance & Verification Failures:" in prompt
    assert "Missing required 'rule'" in prompt
    assert "CMP-GHOST referenced in CNT-CORE" in prompt
    assert "Broken invariant binding: `INV-UNCOVERED-001`" in prompt
    assert "Orphan invariant reference: `INV-ORPHAN-999`" in prompt

    # 3. Bug 14: Line-level # eidos:fixture inside a test function suppresses only that line, not the whole function
    fixture_ws = tmp_path / "line_fixture_ws"
    (fixture_ws / "eidos").mkdir(parents=True)
    (fixture_ws / "tests").mkdir(parents=True)
    test_content = (
        "def test_mixed_lines():\n"
        "    synthetic = 'INV-LINE-IGNORED-001'  # " + "eidos:fixture\n"
        "    real_orphan = 'INV-LINE-ORPHAN-002'\n"
        "    assert synthetic and real_orphan\n"
    )
    (fixture_ws / "tests" / "test_line_fixture.py").write_text(test_content, encoding="utf-8")

    # Both uncached (all_tests_content provided) and cached (all_tests_content=None) must match
    uncached_orphans = detect_orphan_invariants(
        fixture_ws, set(), all_tests_content={"tests/test_line_fixture.py": test_content}
    )
    cached_orphans = detect_orphan_invariants(fixture_ws, set(), eidos_dir=fixture_ws / "eidos")
    assert uncached_orphans == [("INV-LINE-ORPHAN-002", "tests/test_line_fixture.py::test_mixed_lines")]
    assert cached_orphans == [("INV-LINE-ORPHAN-002", "tests/test_line_fixture.py::test_mixed_lines")]


def test_group_c4_incremental_sync_design_eviction_ownership_component_ref_and_consumes_api(tmp_path: Path) -> None:
    """Verify C4: incremental sync evicts stale styles_container/inferred_path and preserves consumes_api edges."""  # eidos:fixture
    import os
    import time

    from eidos.core.index.graph.graph_index import ArchitecturalIndex

    repo = tmp_path / "c4_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    ds_dir = eidos_dir / "design" / "systems"
    clt_dir = eidos_dir / "design" / "clients"
    old_pkg = repo / "src" / "old_pkg"
    new_pkg = repo / "src" / "new_pkg"
    for d in (cnt_dir, cmp_dir, ds_dir / "base", ds_dir / "brand", clt_dir, old_pkg, new_pkg):
        d.mkdir(parents=True, exist_ok=True)

    (old_pkg / "old_mod.py").write_text("def old_fn():\n    return 1\n", encoding="utf-8")
    (new_pkg / "new_mod.py").write_text(
        "from old_pkg.old_mod import old_fn\n\ndef new_fn():\n    return old_fn()\n",
        encoding="utf-8",
    )
    (new_pkg / "web_mod.py").write_text("def web_fn():\n    return 3\n", encoding="utf-8")

    cnt_file = cnt_dir / "web.md"
    cnt_file.write_text(
        """---
type: tech/container
id: CNT-WEB
title: Web Container
source_path: src/old_pkg
---
# Web Container
""",
        encoding="utf-8",
    )
    cmp_old_file = cmp_dir / "old.md"
    cmp_old_file.write_text(
        """---
type: tech/component
id: CMP-OLD
title: Old Module
container: CNT-WEB
source_path: src/old_pkg/old_mod.py
---
# Old Module
""",
        encoding="utf-8",
    )
    cmp_file = cmp_dir / "worker.md"
    cmp_file.write_text(
        """---
type: tech/component
id: CMP-WORKER
title: Worker
container: CNT-WEB
source_path: src/new_pkg/new_mod.py
---
# Worker
""",
        encoding="utf-8",
    )
    ds_base = ds_dir / "base" / "system.md"
    ds_base.write_text(
        """---
type: design/system
id: DS-BASE
title: Base Design System
status: active
---
# Base Design System
""",
        encoding="utf-8",
    )
    ds_brand = ds_dir / "brand" / "system.md"
    ds_brand.write_text(
        """---
type: design/system
id: DS-BRAND
title: Brand Design System
status: active
extends: DS-BASE
---
# Brand Design System
""",
        encoding="utf-8",
    )
    clt_file = clt_dir / "web.md"
    clt_file.write_text(
        """---
type: design/client
id: CLT-WEB
title: Web Client
platform: web-spa
container: CNT-WEB
design_system: DS-BRAND
---
# Web Client
""",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. AST-derived consumes_api edge between intra-container components is recorded
        consumes_edges = conn.execute(
            "SELECT source_id, target_id FROM edges WHERE rel_type = 'consumes_api';"
        ).fetchall()
        assert ("CMP-WORKER", "CMP-OLD") in [(r[0], r[1]) for r in consumes_edges]

        # 2. Initially DS-BASE styles CNT-WEB indirectly via DS-BRAND inheritance
        styles_cnt = {
            r[0]
            for r in conn.execute(
                "SELECT source_id FROM edges WHERE rel_type = 'styles_container' AND target_id = 'CNT-WEB';"
            ).fetchall()
        }
        assert styles_cnt == {"DS-BRAND", "DS-BASE"}

        # 3. Incrementally update DS-BRAND (drop extends: DS-BASE), delete CMP-OLD, and update CNT-WEB (change source_path to src/new_pkg)
        cmp_old_file.unlink()
        ds_brand.write_text(
            """---
type: design/system
id: DS-BRAND
title: Brand Design System
status: active
---
# Brand Design System
""",
            encoding="utf-8",
        )
        cnt_file.write_text(
            """---
type: tech/container
id: CNT-WEB
title: Web Container
source_path: src/new_pkg
---
# Web Container
""",
            encoding="utf-8",
        )
        bump = time.time() + 10.0
        os.utime(ds_brand, (bump, bump))
        os.utime(cnt_file, (bump, bump))

        idx.sync(force=False)

        # DS-BASE must no longer have a stale styles_container or styled_by edge to CNT-WEB
        styles_cnt_after = {
            r[0]
            for r in conn.execute(
                "SELECT source_id FROM edges WHERE rel_type = 'styles_container' AND target_id = 'CNT-WEB';"
            ).fetchall()
        }
        assert styles_cnt_after == {"DS-BRAND"}

        # Stale src/old_pkg must not remain in source_path or inferred_path; src/new_pkg must be present
        cnt_sources = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM symbol_mappings WHERE entity_id = 'CNT-WEB' AND kind IN ('package_path', 'source_path');"
            ).fetchall()
        }
        assert "src/old_pkg" not in cnt_sources
        assert "src/old_pkg/old_mod.py" not in cnt_sources
        assert "src/new_pkg" in cnt_sources
        assert "src/new_pkg/web_mod.py" in cnt_sources

        inferred = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM symbol_mappings WHERE entity_id = 'CLT-WEB' AND kind = 'inferred_path';"
            ).fetchall()
        }
        assert "src/old_pkg" not in inferred
        assert "src/old_pkg/old_mod.py" not in inferred
        assert "src/new_pkg" in inferred
        assert "src/new_pkg/new_mod.py" in inferred
    finally:
        idx.close()


def test_deep_audit_group_c_c1_through_c10(tmp_path: Path) -> None:
    """Verify deep audit Group C fixes (C1 through C10)."""  # eidos:fixture
    import os
    import time

    from eidos.core.index.ast.indexer import (
        INV_OR_POL_TOKEN_RE as _INV_OR_POL_TOKEN_RE,
    )
    from eidos.core.index.ast.indexer import (
        _has_function_level_fixture,
    )
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.spec.models import FrontmatterModel
    from eidos.vcs.diff import _discover_container_package_paths
    from eidos.vcs.invariants import (
        _verify_single_invariant,
        extract_invariants_and_verify,
    )
    from eidos.vcs.structural import _SpecDiffInspector

    # --- C2: _has_function_level_fixture handles Rust #[test], standalone # comments before @decorator, and multi-line /* ... */ ---
    rust_lines = [
        "#[test]",
        "fn test_rust_fixture() {",
        "    /* multi-line",
        "       eidos:fixture",
        "    */",
        '    let x = "INV-RUST-001";',
        "}",
    ]
    assert _has_function_level_fixture("\n".join(rust_lines), _INV_OR_POL_TOKEN_RE) is True

    py_comment_dec_lines = [
        "# Leading comment before decorator",
        "@pytest.mark.parametrize('x', [1])",
        "def test_py_fixture(x):",
        '    """Docstring with eidos:fixture."""',
        "    pass",
    ]
    assert _has_function_level_fixture("\n".join(py_comment_dec_lines), _INV_OR_POL_TOKEN_RE) is True

    # --- C6: _discover_container_package_paths handles inline list, YAML block list, and empty key ---
    cnt_dir_c6 = tmp_path / "c6_eidos" / "architecture" / "containers"
    cnt_dir_c6.mkdir(parents=True)
    (cnt_dir_c6 / "inline_list.md").write_text(
        "---\ntype: tech/container\nid: CNT-1\nsource_path: [\"src/a\", 'src/b/']\n---\n",
        encoding="utf-8",
    )
    (cnt_dir_c6 / "block_list.md").write_text(
        "---\ntype: tech/container\nid: CNT-2\nsource_path:\n  - src/c\n  - src/d  # comment\nstatus: active\n---\n",
        encoding="utf-8",
    )
    (cnt_dir_c6 / "empty_key.md").write_text(
        "---\ntype: tech/container\nid: CNT-3\nsource_path:\nstatus: active\n---\n",
        encoding="utf-8",
    )
    discovered_pkgs = _discover_container_package_paths(tmp_path / "c6_eidos")
    assert set(discovered_pkgs) == {"src/a", "src/b", "src/c", "src/d"}

    # --- C7: _SpecDiffInspector old == new vs substantive prose addition ---
    spec_txt = "---\ntype: tech/container\nid: CNT-X\n---\n# X\n"
    insp_noop = _SpecDiffInspector(
        tmp_path,
        None,
        "HEAD",
        False,
        versions_fn=lambda _p: (spec_txt, spec_txt),
    )
    assert insp_noop.is_substantive("eidos/architecture/containers/x.md") is False

    insp_sub = _SpecDiffInspector(
        tmp_path,
        None,
        "HEAD",
        False,
        versions_fn=lambda _p: (spec_txt, spec_txt + "\nAdded container details.\n"),
    )
    assert insp_sub.is_substantive("eidos/architecture/containers/x.md") is True

    # --- C8: _verify_single_invariant with "::::" and extract_invariants_and_verify skipping README.md & _partial.md ---
    assert _verify_single_invariant("INV-1", "::::", tmp_path, {}, {}) == []

    # --- C10: FrontmatterModel.source_paths deduplicates source_path entries ---
    fm_c10 = FrontmatterModel.model_validate(
        {"id": "CNT-C10", "type": "tech/container", "source_path": ["src/pkg", "src/pkg", "src/alt"]}
    )
    assert fm_c10.source_paths() == ["src/pkg", "src/alt"]

    # --- C3, C4, C5, C8, C9, C10: ArchitecturalIndex sync, domain invariants, duplicate ID protection, file_path in context/query, symbol_mappings test_binding ---
    repo = tmp_path / "c_index_repo"
    eidos_dir = repo / "eidos"
    dom_dir = eidos_dir / "domains" / "billing"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    tests_dir = repo / "tests"
    src_owned = repo / "src" / "owned_mod"
    for d in (dom_dir, cnt_dir, cmp_dir, tests_dir, src_owned):
        d.mkdir(parents=True, exist_ok=True)

    (src_owned / "handler.py").write_text("def handle():\n    return True\n", encoding="utf-8")
    (tests_dir / "test_billing.py").write_text(
        "def test_dom_inv():\n    # INV-DOM-BILL-001\n    assert True\n",
        encoding="utf-8",
    )

    # C8: README.md and _partial.md with fake invariants should be ignored by extract_invariants_and_verify
    (eidos_dir / "README.md").write_text(
        "---\ntype: product/policy\nid: POL-README\ninvariants:\n  - id: INV-README-IGNORE\n    rule: Ignored\n---\n",
        encoding="utf-8",
    )
    (eidos_dir / "_partial.md").write_text(
        "---\ntype: product/policy\nid: POL-PARTIAL\ninvariants:\n  - id: INV-PARTIAL-IGNORE\n    rule: Ignored\n---\n",
        encoding="utf-8",
    )

    # C3: Domain with invariant
    (dom_dir / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-BILLING\n"
        "title: Billing Domain\n"
        "invariants:\n"
        "  - id: INV-DOM-BILL-001\n"
        "    rule: All invoices must balance.\n"
        "    test_binding: tests/test_billing.py::test_dom_inv\n"
        "---\n# Billing Domain\n",
        encoding="utf-8",
    )

    # C4: Canonical container CNT-BILL + colliding duplicate file
    cnt_canon = cnt_dir / "01_billing.md"
    cnt_dup = cnt_dir / "02_billing_dup.md"
    cnt_canon.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILL\n"
        "title: Canonical Billing\n"
        "source_path: src/owned_mod\n"
        "---\n# Canonical Billing\n",
        encoding="utf-8",
    )
    cnt_dup.write_text(
        "---\ntype: tech/container\nid: CNT-BILL\ntitle: Duplicate Billing\n---\n# Duplicate Billing\n",
        encoding="utf-8",
    )

    # C10: Component with non-glob directory source_path
    cmp_file = cmp_dir / "bill_mod.md"
    cmp_file.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILL-MOD\n"
        "title: Billing Module\n"
        "container: CNT-BILL\n"
        "source_path: src/owned_mod\n"
        "responsibility: Handle billing\n"
        "---\n# Billing Module\n",
        encoding="utf-8",
    )

    invs_extracted = {t.invariant_id for t in extract_invariants_and_verify(eidos_dir, repo)}
    assert "INV-DOM-BILL-001" in invs_extracted
    assert "INV-README-IGNORE" not in invs_extracted
    assert "INV-PARTIAL-IGNORE" not in invs_extracted

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # C3: INV-DOM-BILL-001 indexed in entities table with source_id == DOM-BILLING and has_test_coverage
        inv_ent = conn.execute("SELECT type, data_json FROM entities WHERE id = 'INV-DOM-BILL-001';").fetchone()
        assert inv_ent is not None and inv_ent[0] == "invariant"
        inv_meta = orjson.loads(inv_ent[1])
        assert inv_meta["source_id"] == "DOM-BILLING" and inv_meta["has_test_coverage"] is True

        # C9: test_binding row present in symbol_mappings
        tb_rows = conn.execute(
            "SELECT symbol, entity_id FROM symbol_mappings WHERE kind = 'test_binding' AND entity_id = 'INV-DOM-BILL-001';"
        ).fetchall()
        assert ("tests/test_billing.py", "INV-DOM-BILL-001") in [(r[0], r[1]) for r in tb_rows]

        # C4: Delete colliding duplicate file and run incremental sync -> canonical CNT-BILL must remain intact!
        cnt_dup.unlink()
        idx.sync(force=False)
        cnt_row = conn.execute("SELECT title, file_path FROM entities WHERE id = 'CNT-BILL';").fetchone()
        assert cnt_row is not None and cnt_row[0] == "Canonical Billing"

        # C5: query_fts and get_tiered_context_slice include file_path
        q_res = idx.query_fts("Billing")
        assert any(r.get("id") == "CNT-BILL" and r.get("file_path") for r in q_res)
        ctx_guard = idx.get_tiered_context_slice(component="CNT-BILL", tier="guardrails")
        assert any(c.get("id") == "CNT-BILL" and c.get("file_path") for c in ctx_guard.components)
        ctx_deep = idx.get_tiered_context_slice(component="CNT-BILL", tier="deep")
        assert any(c.get("id") == "CNT-BILL" and c.get("file_path") for c in ctx_deep.components)

        # C10: Creating a new file under non-glob owned_path marks index dirty and maps to CMP-BILL-MOD
        new_src = src_owned / "sub_handler.py"
        new_src.write_text("def sub():\n    return 1\n", encoding="utf-8")
        bump = time.time() + 10.0
        os.utime(new_src, (bump, bump))
        assert idx.is_dirty()[0] is True
        idx.sync(force=False)
        mapped = conn.execute(
            "SELECT entity_id FROM symbol_mappings WHERE symbol = 'src/owned_mod/sub_handler.py' AND kind = 'source_path';"
        ).fetchall()
        assert "CMP-BILL-MOD" in {r[0] for r in mapped}
    finally:
        idx.close()


def test_dlt_2026_110_batch_git_slug_ids_and_unified_test_binding_cache(tmp_path, monkeypatch):
    """Verify DLT-2026-110-BATCH-GIT:
    1. batch_read_git_blobs and _get_files_versions_batch handle multi-byte UTF-8 and missing blobs via single cat-file --batch pipe.
    2. generate_collision_free_delta_id generates DLT-YYYY-NNN-<SLUG>-<4HEX> with zero Git subprocesses, and find_spec_by_id_or_path resolves unambiguous DLT-* prefixes.
    3. sync_index populates and prunes test_binding_cache in one pass so _load_or_update_test_binding_cache achieves a warm cache hit without re-parsing test files.
    """  # eidos:fixture
    import subprocess

    import orjson

    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.lifecycle.catalog import find_spec_by_id_or_path
    from eidos.core.lifecycle.delta_engine import create_delta, generate_collision_free_delta_id
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.vcs.diff import _get_files_versions_batch, batch_read_git_blobs
    from eidos.vcs.invariants import _load_or_update_test_binding_cache

    repo = tmp_path / "batch_repo"
    init_repository(repo, title="batch-test")
    eidos_dir = repo / "eidos"

    # Pillar 1: Batched Git blob retrieval with multi-byte UTF-8 and missing object
    src_dir = repo / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    utf8_file = src_dir / "unicode_mod.py"
    utf8_content = "# Café 🚀 — Ω multi-byte UTF-8\ndef compute():\n    return 'ok'\n"
    utf8_file.write_text(utf8_content, encoding="utf-8")

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@eidos.dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo, check=True, capture_output=True)

    blobs = batch_read_git_blobs(
        repo,
        [
            ("HEAD", "src/unicode_mod.py"),
            ("HEAD", "src/does_not_exist.py"),
        ],
    )
    assert blobs[("HEAD", "src/unicode_mod.py")] == utf8_content
    assert blobs[("HEAD", "src/does_not_exist.py")] is None

    utf8_file.write_text(utf8_content + "# uncommitted edit\n", encoding="utf-8")
    versions = _get_files_versions_batch(
        repo,
        ["src/unicode_mod.py", "src/does_not_exist.py"],
        base_ref="HEAD",
        head_ref="HEAD",
        uncommitted=True,
    )
    assert versions["src/unicode_mod.py"] == (utf8_content, utf8_content + "# uncommitted edit\n")
    assert versions["src/does_not_exist.py"] == (None, None)

    # Pillar 2: Zero-Git generate_collision_free_delta_id & unambiguous DLT-* prefix resolution
    def _forbid_subprocess(*args, **kwargs):
        raise AssertionError("generate_collision_free_delta_id must not spawn any subprocess!")

    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", _forbid_subprocess)
        gen_id = generate_collision_free_delta_id(eidos_dir, raw_id="DLT-2026-110", title="Batched Git Blob Retrieval")
    assert gen_id.startswith("DLT-2026-110-BATCHED-GIT-")
    assert len(gen_id.split("-")[-1]) == 4

    d1_path = create_delta(eidos_dir, "DLT-2026-110", title="Batched Git Blob Retrieval")
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110") == d1_path
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110-BATCHED-GIT") == d1_path
    assert find_spec_by_id_or_path(eidos_dir, gen_id) == d1_path

    # Ambiguous bare prefix raises ValueError when two deltas share DLT-2026-110
    d2_path = create_delta(eidos_dir, "DLT-2026-110", title="Second Parallel Feature")
    assert d2_path != d1_path
    with pytest.raises(ValueError, match="Ambiguous specification prefix"):
        find_spec_by_id_or_path(eidos_dir, "DLT-2026-110")
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110-BATCHED-GIT") == d1_path
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110-SECOND-PARALLEL") == d2_path

    # Pillar 3: Unified test_binding_cache populated by sync_index and reused by _load_or_update_test_binding_cache
    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    test_file = tests_dir / "test_batch.py"
    test_file.write_text(
        "def test_batch_behavior():\n"
        '    """Verifies INV-SYS-001 behavior."""\n'
        "    assert True\n\n"
        "def test_plain_helper():\n"
        "    assert 1 == 1\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        row = conn.execute(
            "SELECT mtime_ns, sha256, file_tokens_json, functions_json FROM test_binding_cache WHERE file_path = 'tests/test_batch.py';"
        ).fetchone()
        assert row is not None
        assert "INV-SYS-001" in orjson.loads(row[2])
        funcs_map = orjson.loads(row[3])
        assert "test_batch_behavior" in funcs_map
        assert "test_plain_helper" not in funcs_map  # Only functions with non-empty tokens stored
    finally:
        idx.close()

    # Verify _load_or_update_test_binding_cache hits the warm cache without calling extract_test_file_cache_payload
    import eidos.vcs.invariants as inv_mod

    def _forbid_reparse(*args, **kwargs):
        raise AssertionError("Expected warm test_binding_cache hit without re-parsing test file!")

    with monkeypatch.context() as m:
        m.setattr(inv_mod, "extract_test_file_cache_payload", _forbid_reparse)
        cache_map = _load_or_update_test_binding_cache(repo, eidos_dir)
    assert "INV-SYS-001" in cache_map["tests/test_batch.py"].file_tokens
    assert "INV-SYS-001" in cache_map["tests/test_batch.py"].functions["test_batch_behavior"]


def test_shallow_clone_worktree_and_commit_range_tree_isolation(tmp_path):
    """Verify INV-DRIFT-SHALLOW-AND-COMMIT-TREE-FIDELITY: shallow clone/worktree fail-closed detection and --head commit-tree isolation."""
    import subprocess as sp

    from eidos.core.lifecycle.initializer import init_repository
    from eidos.vcs.diff import (
        GitResolutionError,
        _git_commit_count,
        _is_shallow_repository,
        _resolve_base_and_merge_base,
        _resolve_base_ref,
        batch_read_git_blobs,
        get_git_diff_files,
    )

    git_env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@eidos.dev",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@eidos.dev",
    }

    # 1. Build multi-commit upstream repository
    upstream = tmp_path / "upstream"
    init_repository(upstream, title="iso-test")
    sp.run(["git", "init", "-b", "main"], cwd=upstream, env=git_env, check=True, capture_output=True)
    (upstream / "src").mkdir(exist_ok=True)
    (upstream / "tests").mkdir(exist_ok=True)
    (upstream / "eidos" / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Service handles ping\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n\nProvides `ping`.\n",
        encoding="utf-8",
    )
    (upstream / "src" / "service.py").write_text("def ping() -> str:\n    return 'pong'\n", encoding="utf-8")
    (upstream / "tests" / "test_svc.py").write_text(
        "def test_svc_ping():\n"
        "    # INV-SVC-001\n"  # eidos:fixture
        "    assert True\n",
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=upstream, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "commit 1"], cwd=upstream, env=git_env, check=True, capture_output=True)

    # Commit 2: cleanly co-evolve code + container spec
    (upstream / "src" / "service.py").write_text(
        "def ping() -> str:\n    return 'pong'\n\ndef health() -> bool:\n    return True\n",
        encoding="utf-8",
    )
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Service handles ping and health\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n\nProvides `ping` and `health` endpoints.\n",
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=upstream, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "commit 2 clean"], cwd=upstream, env=git_env, check=True, capture_output=True)
    assert _is_shallow_repository(upstream) is False
    assert _git_commit_count(upstream, "HEAD") == 2

    # 2. Real shallow clone (`git clone --depth 1`) where origin/main == HEAD MUST fail closed
    shallow_dir = tmp_path / "shallow_clone"
    sp.run(
        ["git", "clone", "--depth", "1", f"file://{upstream}", str(shallow_dir)],
        env=git_env,
        check=True,
        capture_output=True,
    )
    assert _is_shallow_repository(shallow_dir) is True
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        _resolve_base_ref(shallow_dir, None)
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        _resolve_base_and_merge_base(shallow_dir, None, "origin/main")
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        detect_drift(repo_root=shallow_dir, eidos_dir=shallow_dir / "eidos", uncommitted=False)

    # 3. Linked Git worktree from shallow clone (where `.git` is a pointer file, not a directory) MUST also fail closed
    worktree_dir = tmp_path / "shallow_worktree"
    sp.run(
        ["git", "worktree", "add", "-b", "ci-wt", str(worktree_dir), "HEAD"],
        cwd=shallow_dir,
        env=git_env,
        check=True,
        capture_output=True,
    )
    assert (worktree_dir / ".git").is_file()
    assert _is_shallow_repository(worktree_dir) is True
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        detect_drift(repo_root=worktree_dir, eidos_dir=worktree_dir / "eidos", uncommitted=False)

    # Also verify synthetic `gitdir:` + `commondir/shallow` fallback when `git rev-parse` exits non-zero
    synth_wt = tmp_path / "synth_wt"
    synth_common = tmp_path / "synth_common"
    synth_gitdir = synth_common / "worktrees" / "wt1"
    synth_wt.mkdir()
    synth_gitdir.mkdir(parents=True)
    (synth_common / "shallow").write_text("deadbeef\n", encoding="utf-8")
    (synth_gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    (synth_wt / ".git").write_text(f"gitdir: {synth_gitdir}\n", encoding="utf-8")
    assert _is_shallow_repository(synth_wt) is True

    synth_wt2 = tmp_path / "synth_wt2"
    (synth_wt2 / "rel_gitdir").mkdir(parents=True)
    (synth_wt2 / "rel_gitdir" / "shallow").write_text("deadbeef\n", encoding="utf-8")
    (synth_wt2 / ".git").write_text("gitdir: rel_gitdir\n", encoding="utf-8")
    assert _is_shallow_repository(synth_wt2) is True

    # Exercise shallow fallback scan in `_resolve_base_and_merge_base` when `origin/main` has no merge-base with `main`
    sp.run(
        ["git", "checkout", "--orphan", "shallow-orphan"], cwd=shallow_dir, env=git_env, check=True, capture_output=True
    )
    (shallow_dir / "ORPHAN.txt").write_text("x\n", encoding="utf-8")
    sp.run(["git", "add", "ORPHAN.txt"], cwd=shallow_dir, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "shallow orphan"], cwd=shallow_dir, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=shallow_dir,
        env=git_env,
        check=True,
        capture_output=True,
    )
    sp.run(["git", "checkout", "main"], cwd=shallow_dir, env=git_env, check=True, capture_output=True)
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        _resolve_base_and_merge_base(shallow_dir, None, "HEAD")

    # 4. Genuine single-root-commit non-shallow repository + orphan branch fallback scan in _resolve_base_and_merge_base
    single_repo = tmp_path / "single_commit_repo"
    single_repo.mkdir()
    sp.run(["git", "init", "-b", "main"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    (single_repo / "README.md").write_text("# Root\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "initial"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    assert _is_shallow_repository(single_repo) is False
    assert _git_commit_count(single_repo, "HEAD") == 1
    res_base, res_mb, fell_back = _resolve_base_and_merge_base(single_repo, None, "HEAD")
    assert res_base == "origin/main"
    assert res_mb is not None
    assert fell_back is False

    # Create an unrelated orphan branch for `origin/main` so `_resolve_base_and_merge_base` exercises fallback scan to `main`
    sp.run(
        ["git", "checkout", "--orphan", "unrelated-origin"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    (single_repo / "README.md").write_text("# Unrelated\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "orphan"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    sp.run(["git", "checkout", "-b", "feature", "main"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    (single_repo / "README.md").write_text("# Feature\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "feat"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb_base, fb_mb, fb_fell = _resolve_base_and_merge_base(single_repo, None, "HEAD")
    assert fb_base == "main"
    assert fb_mb is not None
    assert fb_fell is False

    # Exercise explicit `head_ref != "HEAD"` branches in `_resolve_base_and_merge_base` + batch blob edge cases
    from eidos.vcs.diff import _get_files_versions_batch

    assert batch_read_git_blobs(single_repo, []) == {}
    assert _get_files_versions_batch(single_repo, []) == {}
    ub_base, ub_mb, ub_fell = _resolve_base_and_merge_base(single_repo, None, "unrelated-origin")
    assert ub_base == "origin/main"
    assert ub_mb is not None
    assert ub_fell is False

    sp.run(["git", "branch", "-f", "main", "HEAD"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb2_base, fb2_mb, fb2_fell = _resolve_base_and_merge_base(single_repo, None, "main")
    assert fb2_base == "main~1" and fb2_mb is not None and fb2_fell is False

    sp.run(["git", "checkout", "unrelated-origin"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    (single_repo / "README.md").write_text("# Unrelated 2\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "orphan 2"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    sp.run(["git", "checkout", "feature"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb3_base, fb3_mb, fb3_fell = _resolve_base_and_merge_base(single_repo, None, "unrelated-origin")
    assert fb3_base == "unrelated-origin~1" and fb3_mb is not None and fb3_fell is False
    sp.run(
        ["git", "checkout", "--orphan", "lone-orphan"], cwd=single_repo, env=git_env, check=True, capture_output=True
    )
    (single_repo / "README.md").write_text("# Lone\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "lone orphan"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "checkout", "feature"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb4_base, fb4_mb, fb4_fell = _resolve_base_and_merge_base(single_repo, None, "lone-orphan")
    assert fb4_base is None and fb4_mb is None and fb4_fell is True

    # 5. `--base HEAD~1 --head HEAD` (`uncommitted=False`) commit-tree snapshot isolation:
    #    (a) Dirty broken uncommitted working tree MUST NOT contaminate clean `HEAD` evaluation!
    (upstream / "tests" / "test_svc.py").write_text(
        "def test_svc_ping():\n"
        "    # INV-DIRTY-WORKTREE-ORPHAN\n"  # eidos:fixture
        "    assert True\n",
        encoding="utf-8",
    )
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "relationships:\n"
        "  - target: CNT-DOES-NOT-EXIST\n"
        "    type: uses\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Broken in dirty worktree\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n",
        encoding="utf-8",
    )
    res_dirty_wt = detect_drift(repo_root=upstream, eidos_dir=upstream / "eidos", uncommitted=True)
    assert res_dirty_wt.is_clean is False

    res_head_isolated = detect_drift(
        repo_root=upstream,
        eidos_dir=upstream / "eidos",
        base_ref="HEAD~1",
        head_ref="HEAD",
        uncommitted=False,
    )
    assert res_head_isolated.drift_detected is False
    assert res_head_isolated.is_clean is True
    assert res_head_isolated.uncovered_invariants == []
    assert res_head_isolated.orphan_invariants == []

    #    (b) Breakage committed in `HEAD` MUST still be caught even when locally fixed in the dirty working tree!
    sp.run(["git", "add", "."], cwd=upstream, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "commit 3 broken head"], cwd=upstream, env=git_env, check=True, capture_output=True)

    # Fix working tree locally without committing
    (upstream / "tests" / "test_svc.py").write_text(
        "def test_svc_ping():\n"
        "    # INV-SVC-001\n"  # eidos:fixture
        "    assert True\n",
        encoding="utf-8",
    )
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Service handles ping and health\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n\nProvides `ping` and `health` endpoints.\n",
        encoding="utf-8",
    )
    res_broken_head = detect_drift(
        repo_root=upstream,
        eidos_dir=upstream / "eidos",
        base_ref="HEAD~1",
        head_ref="HEAD",
        uncommitted=False,
    )
    assert res_broken_head.is_clean is False
    assert {i.invariant_id for i in res_broken_head.uncovered_invariants} == {"INV-SVC-001"}  # eidos:fixture
    assert {o[0] for o in res_broken_head.orphan_invariants} == {"INV-DIRTY-WORKTREE-ORPHAN"}  # eidos:fixture
    assert not res_broken_head.validation_report.is_clean
    assert all("eidos_head_" not in rem for rem in res_broken_head.remediation_suggestions)
    assert all("eidos_head_" not in i.spec_path for i in res_broken_head.invariants)
    assert all("eidos_head_" not in loc for _, loc in res_broken_head.orphan_invariants)

    # 6. Subproject path scoping (`repo_root != git_root`) in monorepo Git repository
    mono = tmp_path / "monorepo"
    sub = mono / "services" / "billing"
    init_repository(sub, title="billing-sub")
    (sub / "src").mkdir(parents=True, exist_ok=True)
    (mono / "services" / "other").mkdir(parents=True, exist_ok=True)
    sp.run(["git", "init", "-b", "main"], cwd=mono, env=git_env, check=True, capture_output=True)
    (sub / "src" / "charge.py").write_text("def charge() -> int:\n    return 1\n", encoding="utf-8")
    (mono / "services" / "other" / "ignore.py").write_text("X = 1\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=mono, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "mono c1"], cwd=mono, env=git_env, check=True, capture_output=True)
    (sub / "src" / "charge.py").write_text("def charge() -> int:\n    return 2\n", encoding="utf-8")
    (mono / "services" / "other" / "ignore.py").write_text("X = 2\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=mono, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "mono c2"], cwd=mono, env=git_env, check=True, capture_output=True)
    sub_diff = get_git_diff_files(sub, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert sub_diff == ["src/charge.py"]
    blobs = batch_read_git_blobs(sub, [("HEAD", "src/charge.py"), ("HEAD", "src/missing.py")])
    assert "return 2" in (blobs[("HEAD", "src/charge.py")] or "")
    assert blobs[("HEAD", "src/missing.py")] is None
    sub_drift = detect_drift(
        repo_root=sub, eidos_dir=sub / "eidos", base_ref="HEAD~1", head_ref="HEAD", uncommitted=False
    )
    assert sub_drift.classification.code_files == ["src/charge.py"]


def test_executable_import_boundaries_and_ratchet_baseline(tmp_path: Path) -> None:
    """Verify INV-DRIFT-IMPORT-BOUNDARY-RATCHET: fail-closed tier_rules, allow/deny, enforce_declared_containers, ratchet_baseline across ast_import/ast_http, commit-tree isolation, and advisory shrink candidates."""
    import subprocess

    import orjson
    from typer.testing import CliRunner

    import eidos.core.index.graph.graph_index as gi
    from eidos.cli.main import app
    from eidos.vcs.report import generate_remediation_prompt

    repo = tmp_path / "ratchet_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@eidos.dev"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Eidos Test"], cwd=repo, check=True)

    eidos_dir = repo / "eidos"
    for sub in ("architecture/containers", "architecture/components", "architecture/contracts", "personas"):
        (eidos_dir / sub).mkdir(parents=True)
    for csub in ("src/core", "src/ui", "src/ext"):
        (repo / csub).mkdir(parents=True)

    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-RT-001\ntitle: Ratchet System\nstatus: active\narchetypes:\n  - service\n---\n# Ratchet System\n",
        encoding="utf-8",
    )
    (eidos_dir / "personas" / "eng.md").write_text(
        "---\ntype: product/persona\nid: PER-ENG\ntitle: Engineer\nstatus: active\nrole_type: human_engineer\n---\n# Engineer\n",
        encoding="utf-8",
    )
    # Declare a CTR-* between CNT-CORE and CNT-UI so edges has provenance='declared_spec' on CNT-CORE -> CNT-UI,
    # proving that tier_rules + ratchet_baseline STILL count raw ast_import and ast_http couplings in code_couplings!
    (eidos_dir / "architecture" / "contracts" / "ui-ctr.md").write_text(
        "---\ntype: tech/contract\nid: CTR-UI-HTTP\ntitle: UI HTTP\nstatus: active\nprotocol: rest_http\ncontainer: CNT-UI\n---\n# UI HTTP\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "core.md").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core Engine\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/core\ntier: core\n"
        "contracts:\n  provides: []\n  consumes: [CTR-UI-HTTP]\n---\n# Core Engine\n\nProvides `run_core`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "ui.md").write_text(
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI App\nstatus: active\ncontainer_type: web_app\n"
        "runtime: Python 3.12\nsource_path: src/ui\ntier: presentation\n"
        "contracts:\n  provides: [CTR-UI-HTTP]\n  consumes: []\n---\n# UI App\n\nProvides `ui_status`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "ext.md").write_text(
        "---\ntype: tech/container\nid: CNT-EXT\ntitle: Ext Adapter\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/ext\ntier: extensibility\n---\n# Ext Adapter\n\nProvides `ext_call`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ext-worker.md").write_text(
        "---\ntype: tech/component\nid: CMP-EXT-WORKER\ntitle: Ext Worker\ncontainer: CNT-EXT\nstatus: active\n"
        "source_path: src/ext/worker.py\n"
        "import_boundary:\n  allow: [CNT-CORE]\n---\n# Ext Worker\n\n## Responsibility\nExecutes `ext_call`.\n\n## Public Surface\n* `ext_call() -> int`\n",
        encoding="utf-8",
    )

    # Initial legacy state: CNT-CORE has 1 ast_import + 1 ast_http coupling to CNT-UI (total = 2, ratchet max_imports = 2)
    (repo / "src" / "ui" / "server.py").write_text(
        'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/ui/ping")\ndef ui_status() -> str:\n    return "ok"\n',
        encoding="utf-8",
    )
    (repo / "src" / "core" / "engine.py").write_text(
        'import httpx\nfrom ui.server import ui_status\ndef run_core() -> str:\n    httpx.get("http://localhost:3000/ui/ping")\n    return ui_status()\n',
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\ndef ext_call() -> int:\n    return len(run_core())\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-RT-001\ntitle: Ratchet Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-ENG]\n  external_systems: []\n"
        "import_boundaries:\n"
        "  enforce_declared_containers: true\n"
        "  tier_rules:\n"
        "    core:\n"
        "      deny: [presentation]\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-CORE\n"
        "      target: CNT-UI\n"
        "      max_imports: 2\n"
        "      reason: Legacy brownfield UI coupling\n"
        "    - source: CNT-EXT\n"
        "      target: CNT-CORE\n"
        "      max_imports: 2\n"
        "      reason: Undeclared CNT-EXT -> CNT-CORE import\n"
        "---\n# Ratchet Arch\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "baseline with ratchet=2"], cwd=repo, check=True)

    # 1. Baseline passes cleanly; CNT-EXT -> CNT-CORE has observed=1 < max_imports=2 -> surfaces advisory shrink candidate!
    res_base = detect_drift(repo_root=repo, uncommitted=True)
    assert res_base.is_clean is True
    assert res_base.drift_detected is False
    assert res_base.boundary_violations == []
    assert len(res_base.ratchet_shrink_candidates) == 1
    assert res_base.ratchet_shrink_candidates[0]["source"] == "CNT-EXT"
    assert res_base.ratchet_shrink_candidates[0]["observed_imports"] == 1
    assert res_base.ratchet_shrink_candidates[0]["action"] == "lower max_imports to 1"

    # Commit a benign doc/spec update so HEAD~1..HEAD is a valid commit range
    (eidos_dir / "system.md").write_text(
        (eidos_dir / "system.md").read_text(encoding="utf-8") + "\nBaseline verified.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "doc note"], cwd=repo, check=True)

    # 2. Dirty working tree exceeds ratchet_baseline (3 > 2) AND violates CMP-EXT-WORKER.import_boundary.allow!
    (repo / "src" / "core" / "engine.py").write_text(
        "import httpx, requests\nfrom ui.server import ui_status\ndef run_core() -> str:\n"
        '    httpx.get("http://localhost:3000/ui/ping")\n'
        '    requests.get("http://localhost:3000/ui/ping")\n'
        "    return ui_status()\n",
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\nfrom ui.server import ui_status\ndef ext_call() -> int:\n    return len(run_core() + ui_status())\n",
        encoding="utf-8",
    )
    # Warm the working-tree index.db with the dirty violations BEFORE running --base HEAD~1 --head HEAD!
    res_dirty = detect_drift(repo_root=repo, uncommitted=True)
    assert res_dirty.is_clean is False
    assert res_dirty.drift_detected is True
    viol_pairs = {(v["source"], v["target"]): v for v in res_dirty.boundary_violations}
    assert ("CNT-CORE", "CNT-UI") in viol_pairs
    assert viol_pairs[("CNT-CORE", "CNT-UI")]["observed_imports"] == 3
    assert viol_pairs[("CNT-CORE", "CNT-UI")]["max_imports"] == 2
    assert ("CMP-EXT-WORKER", "CNT-UI") in viol_pairs
    assert viol_pairs[("CMP-EXT-WORKER", "CNT-UI")]["rule"] == "CMP-EXT-WORKER.import_boundary.allow"
    prompt_txt = generate_remediation_prompt(res_dirty)
    assert "Import boundary violation: `CNT-CORE -> CNT-UI`" in prompt_txt

    # CLI drift --uncommitted (--json and Rich) exits 1 and reports boundary_violations
    cli = CliRunner()
    cli_json = cli.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert cli_json.exit_code == 1
    cli_payload = orjson.loads(cli_json.stdout)
    assert len(cli_payload["boundary_violations"]) >= 2
    cli_rich = cli.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert cli_rich.exit_code == 1
    assert "Architectural Import Boundary Violations" in cli_rich.stdout

    # 3. Commit-tree isolation: --base HEAD~1 --head HEAD MUST ignore dirty working-tree couplings and pass cleanly!
    res_head_iso = detect_drift(repo_root=repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert res_head_iso.is_clean is True
    assert res_head_iso.boundary_violations == []
    assert not any("eidos_head_" in str(sc.get("spec_path", "")) for sc in res_head_iso.ratchet_shrink_candidates)

    # 4. Pay down all CNT-CORE -> CNT-UI debt (0 couplings) -> non-blocking 'remove_entry' shrink candidate + exit 0!
    (repo / "src" / "core" / "engine.py").write_text(
        'def run_core() -> str:\n    return "decoupled"\n',
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\ndef ext_call() -> int:\n    return len(run_core())\n",
        encoding="utf-8",
    )
    cli_clean = cli.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert cli_clean.exit_code == 0
    assert "Ratchet Tightening Opportunities" in cli_clean.stdout
    assert "remove_entry" in cli_clean.stdout

    # 5. Component allow-list containing a CMP-* ID still honors container-scoped ratchet_baseline (CMP-EXT-WORKER -> CNT-UI)
    from eidos.core.spec.validator import evaluate_import_boundaries

    (eidos_dir / "architecture" / "components" / "core-engine.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE-ENGINE\ntitle: Core Engine Mod\ncontainer: CNT-CORE\nstatus: active\n"
        "source_path: src/core/engine.py\n---\n# Core Engine Mod\n\n## Responsibility\nRuns `run_core`.\n\n## Public Surface\n* `run_core() -> str`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ui-srv.md").write_text(
        "---\ntype: tech/component\nid: CMP-UI-SRV\ntitle: UI Server Mod\ncontainer: CNT-UI\nstatus: active\n"
        "source_path: src/ui/server.py\n---\n# UI Server Mod\n\n## Responsibility\nRuns `ui_status`.\n\n## Public Surface\n* `ui_status() -> str`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ext-worker.md").write_text(
        "---\ntype: tech/component\nid: CMP-EXT-WORKER\ntitle: Ext Worker\ncontainer: CNT-EXT\nstatus: active\n"
        "source_path: src/ext/worker.py\n"
        "import_boundary:\n  allow: [CMP-CORE-ENGINE]\n---\n# Ext Worker\n\n## Responsibility\nExecutes `ext_call`.\n\n## Public Surface\n* `ext_call() -> int`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-RT-001\ntitle: Ratchet Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-ENG]\n  external_systems: []\n"
        "import_boundaries:\n"
        "  ratchet_baseline:\n"
        "    - source: CMP-EXT-WORKER\n"
        "      target: CNT-UI\n"
        "      max_imports: 1\n"
        "      reason: Legacy component-to-UI-container import\n"
        "---\n# Ratchet Arch\n",
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\nfrom ui.server import ui_status\ndef ext_call() -> int:\n    return len(run_core() + ui_status())\n",
        encoding="utf-8",
    )
    assert evaluate_import_boundaries(eidos_dir, repo_root=repo) == ([], [])
    gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


def test_drift_untouched_consumers_advisory_and_barrels(tmp_path: Path):
    """Verify INV-DRIFT-UNTOUCHED-CONSUMERS: deterministic advisory untouched_consumers across direct imports, 1-hop barrels, body/signature/removed/constant/deleted changes, C# namespaces, commit-range snapshots, and non-blocking --fail-on-warnings."""
    import re
    import subprocess

    from eidos.cli.main import app
    from eidos.vcs.consumers import _extract_top_level_identifiers, _innermost_overlapping_symbols, _token_for_symbol

    def _run_git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    repo = tmp_path / "consumers_repo"
    repo.mkdir()
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test")

    eidos_dir = repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (eidos_dir / sub).mkdir(parents=True, exist_ok=True)

    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CONSUMERS\ntitle: Consumers Repo\nstatus: active\nversion: 1.0.0\narchetypes:\n  - library\n---\n# Consumers Repo\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Container\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE\ntitle: Core\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/pkg/helper.py\n  - src/pkg/facade.py\n  - src/pkg/legacy.py\n---\n"
        "# Core\n\n## Public Surface\n* `compute_rate`\n* `stable_helper`\n* `LegacyBox`\n* `deprecated_hook`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "services.md").write_text(
        "---\ntype: tech/component\nid: CMP-SERVICES\ntitle: Services\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/svc/direct_caller.py\n  - src/svc/barrel_caller.py\n  - src/svc/unrelated_caller.py\n"
        "  - src/svc/legacy_caller.py\n---\n# Services\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "dotnet.md").write_text(
        "---\ntype: tech/component\nid: CMP-DOTNET\ntitle: Dotnet\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/dotnet/Billing.cs\n  - src/dotnet/Checkout.cs\n---\n# Dotnet\n",
        encoding="utf-8",
    )

    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "svc").mkdir(parents=True)
    (repo / "src" / "dotnet").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "pkg" / "helper.py").write_text(
        "DEFAULT_RATE = 10\n\n"
        "class LegacyBox:\n"
        "    def __init__(self, value: int) -> None:\n"
        "        self.value = value\n\n"
        "    def format_value(self) -> str:\n"
        "        return str(self.value)\n\n"
        "def compute_rate(amount: int) -> int:\n"
        "    return amount * DEFAULT_RATE\n\n"
        "def stable_helper(x: int) -> int:\n"
        "    return x + 1\n\n"
        "def _private_old() -> int:\n"
        "    return 42\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "facade.py").write_text(
        "from pkg.helper import compute_rate as compute_rate\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "legacy.py").write_text(
        "def deprecated_hook() -> str:\n    return 'old'\n",
        encoding="utf-8",
    )
    (repo / "src" / "svc" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "svc" / "direct_caller.py").write_text(
        "from pkg.helper import compute_rate, _private_old, DEFAULT_RATE\n\n"
        "def run_direct(n: int) -> int:\n"
        "    return compute_rate(n) + _private_old() + DEFAULT_RATE\n",
        encoding="utf-8",
    )
    (repo / "src" / "svc" / "barrel_caller.py").write_text(
        "from pkg.facade import compute_rate\n\ndef run_via_facade(n: int) -> int:\n    return compute_rate(n)\n",
        encoding="utf-8",
    )
    # Imports pkg.helper, but ONLY references stable_helper -> MUST NOT be flagged when compute_rate changes.
    (repo / "src" / "svc" / "unrelated_caller.py").write_text(
        "from pkg.helper import stable_helper\n\ndef run_unrelated(n: int) -> int:\n    return stable_helper(n)\n",
        encoding="utf-8",
    )
    (repo / "src" / "svc" / "legacy_caller.py").write_text(
        "from pkg.legacy import deprecated_hook\n\ndef run_legacy() -> str:\n    return deprecated_hook()\n",
        encoding="utf-8",
    )
    (repo / "src" / "dotnet" / "Billing.cs").write_text(
        "namespace Acme.Billing {\n"
        "    public class InvoiceCalculator {\n"
        "        public int ComputeTotal(int amount) { return amount * 2; }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "dotnet" / "Checkout.cs").write_text(
        "using Acme.Billing;\n"
        "namespace Acme.Checkout {\n"
        "    public class Cart {\n"
        "        public int Checkout(int x) { return new InvoiceCalculator().ComputeTotal(x); }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    # Test file importing pkg.helper -> MUST be excluded from untouched_consumers.
    (repo / "tests" / "test_helper.py").write_text(
        "from pkg.helper import compute_rate\n\ndef test_rate():\n    assert compute_rate(2) == 20\n",
        encoding="utf-8",
    )

    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "initial commit")

    # 1. Body-only edit to compute_rate + constant DEFAULT_RATE + removed _private_old (no spec drift on body-only,
    #    plus check direct, barrel via facade.py, facade.py itself, unrelated exclusion, test exclusion, and --fail-on-warnings = 0).
    (repo / "src" / "pkg" / "helper.py").write_text(
        "DEFAULT_RATE = 20\n\n"
        "class LegacyBox:\n"
        "    def __init__(self, value: int) -> None:\n"
        "        self.value = value\n\n"
        "    def format_value(self) -> str:\n"
        "        return str(self.value)\n\n"
        "def compute_rate(amount: int) -> int:\n"
        "    return (amount + 1) * DEFAULT_RATE\n\n"
        "def stable_helper(x: int) -> int:\n"
        "    return x + 1\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    res_json = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"])
    assert res_json.exit_code == 0, res_json.output
    data = orjson.loads(res_json.output)
    assert data["is_clean"] is True

    consumers = data["untouched_consumers"]
    by_file = {c["file"]: c for c in consumers}
    assert "src/svc/direct_caller.py" in by_file
    assert "src/svc/barrel_caller.py" in by_file
    assert "src/pkg/facade.py" in by_file
    assert "src/svc/unrelated_caller.py" not in by_file
    assert "tests/test_helper.py" not in by_file

    direct = by_file["src/svc/direct_caller.py"]
    assert direct["owner"] == "CMP-SERVICES"
    assert direct["target_file"] == "src/pkg/helper.py"
    assert direct["via"] is None
    assert "compute_rate" in direct["symbols"]
    assert "_private_old" in direct["symbols"]
    assert "DEFAULT_RATE" in direct["symbols"]
    assert direct["change_kinds"][0] == "symbol_removed"
    assert "body_changed" in direct["change_kinds"]

    barrel = by_file["src/svc/barrel_caller.py"]
    assert barrel["owner"] == "CMP-SERVICES"
    assert barrel["target_file"] == "src/pkg/helper.py"
    assert barrel["via"] == "src/pkg/facade.py"
    assert barrel["symbols"] == ["compute_rate"]
    assert barrel["change_kinds"] == ["body_changed"]

    # Direct consumer with symbol_removed ranks ahead of body_changed-only barrel consumer.
    assert consumers.index(direct) < consumers.index(barrel)

    # Rich terminal output renders advisory section while exiting 0 even under --fail-on-warnings.
    res_rich = runner.invoke(
        app,
        ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings"],
    )
    assert res_rich.exit_code == 0, res_rich.output
    rich_flat = re.sub(r"\s+", " ", res_rich.output)
    assert "Untouched Sibling Consumers to Review (Advisory)" in rich_flat
    assert "src/svc/direct_caller.py" in rich_flat
    assert "[symbol_removed, body_changed]" in rich_flat
    assert "via src/pkg/facade.py" in rich_flat
    assert "[body_changed]" in rich_flat

    # 2. Modifying direct_caller.py removes it from untouched_consumers (already in diff).
    (repo / "src" / "svc" / "direct_caller.py").write_text(
        "from pkg.helper import compute_rate, DEFAULT_RATE\n\n"
        "def run_direct(n: int) -> int:\n"
        "    return compute_rate(n) + DEFAULT_RATE\n",
        encoding="utf-8",
    )
    res_touched = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_touched.exit_code == 0, res_touched.output
    touched_files = {c["file"] for c in orjson.loads(res_touched.output)["untouched_consumers"]}
    assert "src/svc/direct_caller.py" not in touched_files
    assert "src/svc/barrel_caller.py" in touched_files

    # 3. Deleted target file + C# namespace consumer + commit-range (--base main --head HEAD) snapshot isolation.
    (repo / "src" / "pkg" / "legacy.py").unlink()
    (repo / "src" / "dotnet" / "Billing.cs").write_text(
        "namespace Acme.Billing {\n"
        "    public class InvoiceCalculator {\n"
        "        public int ComputeTotal(int amount) { return amount * 3; }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    # Keep living specs synced with deleted legacy.py so commit-range drift is clean.
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Container\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\n---\n"
        "# App\n\nRetired `src/pkg/legacy.py` module.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE\ntitle: Core\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/pkg/helper.py\n  - src/pkg/facade.py\n---\n"
        "# Core\n\nRemoved `src/pkg/legacy.py`.\n\n## Public Surface\n* `compute_rate`\n* `stable_helper`\n* `LegacyBox`\n",
        encoding="utf-8",
    )
    _run_git(repo, "checkout", "-b", "feat/consumers")
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", "update helper, delete legacy, edit Billing.cs")

    res_branch = runner.invoke(
        app,
        ["drift", "--base", "main", "--head", "HEAD", "--path", str(eidos_dir), "--fail-on-warnings", "--json"],
    )
    assert res_branch.exit_code == 0, res_branch.output
    branch_data = orjson.loads(res_branch.output)
    assert branch_data["is_clean"] is True
    branch_consumers = branch_data["untouched_consumers"]
    branch_by_file = {c["file"]: c for c in branch_consumers}

    assert "src/svc/legacy_caller.py" in branch_by_file
    assert branch_by_file["src/svc/legacy_caller.py"]["change_kinds"] == ["file_deleted"]
    assert branch_by_file["src/svc/legacy_caller.py"]["target_file"] == "src/pkg/legacy.py"
    # file_deleted has severity 0 -> sorted first.
    assert branch_consumers[0]["file"] == "src/svc/legacy_caller.py"

    assert "src/dotnet/Checkout.cs" in branch_by_file
    assert branch_by_file["src/dotnet/Checkout.cs"]["target_file"] == "src/dotnet/Billing.cs"
    assert any("ComputeTotal" in s for s in branch_by_file["src/dotnet/Checkout.cs"]["symbols"])

    # Snapshot paths must never leak into untouched_consumers output.
    for uc in branch_consumers:
        assert "eidos_head_" not in uc["file"]
        assert "eidos_head_" not in uc["target_file"]

    # 4. Unit checks for helper edge cases: dunders, nested classes, Python multi-line/deleted constants vs multiline
    #    strings, wildcard barrels, deleted C# namespace targets, Java single-class imports, and CLI Rich >15 overflow.
    assert _token_for_symbol("LegacyBox", "__init__") == ("LegacyBox.__init__", "legacybox")
    assert _token_for_symbol("LegacyBox", "__call__") == ("LegacyBox.__call__", "legacybox")
    assert _token_for_symbol("Outer::Inner", "id") == ("Outer::Inner.id", "inner")
    assert _extract_top_level_identifiers(["    INDENTED = 1", "return = 2", "API_VER = '2'"], 1, 3) == ["API_VER"]
    assert _innermost_overlapping_symbols([], 1, 2) == []

    from eidos.vcs.consumers import _extract_file_change_summary
    from eidos.vcs.structural import _SymbolMapCache

    py_old = '"""\nstatus = 1\n"""\n__all__ = ["MULTI_ITEMS"]\nMULTI_ITEMS = {\n    "alpha",\n}\nOLD_CONST = 99\n'
    py_new = '"""\nstatus = 2\n"""\n__all__ = ["MULTI_ITEMS", "EXTRA"]\nMULTI_ITEMS = {\n    "alpha",\n    "beta",\n}\n'
    py_sum = _extract_file_change_summary(
        "src/pkg/consts.py",
        py_old,
        py_new,
        smap=_SymbolMapCache({"src/pkg/consts.py": (py_old, py_new)}),
        symbol_diff=None,
    )
    assert "MULTI_ITEMS" in py_sum.symbol_kinds and py_sum.symbol_kinds["MULTI_ITEMS"] == {"body_changed"}
    assert "OLD_CONST" in py_sum.symbol_kinds and py_sum.symbol_kinds["OLD_CONST"] == {"symbol_removed"}
    assert "status" not in py_sum.symbol_kinds
    assert "__all__" not in py_sum.symbol_kinds

    # Wildcard barrel (__init__.py `from .helper import *`), same-package non-reexport sibling, Java single-class import,
    # and deleted C# namespace target.
    wild_repo = tmp_path / "poly_barrel_repo"
    wild_repo.mkdir()
    _run_git(wild_repo, "init", "-b", "main")
    _run_git(wild_repo, "config", "user.email", "test@example.com")
    _run_git(wild_repo, "config", "user.name", "Test")
    w_eidos = wild_repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (w_eidos / sub).mkdir(parents=True, exist_ok=True)
    (w_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-WILD\ntitle: Wild\nstatus: active\nversion: 1.0.0\narchetypes:\n  - library\n---\n# Wild\n",
        encoding="utf-8",
    )
    (w_eidos / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-WILD\ntitle: Wild\nstatus: active\ncontainer_type: library\nruntime: Polyglot\nsource_path: src\n---\n# Wild\n",
        encoding="utf-8",
    )
    for d in ("src/pkg", "src/app", "src/java/billing", "src/java/app", "src/cs"):
        (wild_repo / d).mkdir(parents=True)
    (wild_repo / "src" / "pkg" / "helper.py").write_text(
        "def wild_calc(x: int) -> int:\n    return x + 1\n", encoding="utf-8"
    )
    (wild_repo / "src" / "pkg" / "__init__.py").write_text("from .helper import *\n", encoding="utf-8")
    # Same-package sibling importing helper.py without referencing wild_calc (exercises facade skip branch).
    (wild_repo / "src" / "pkg" / "sibling.py").write_text(
        "from pkg import helper\n\ndef other() -> int:\n    return 0\n", encoding="utf-8"
    )
    (wild_repo / "src" / "app" / "wild_consumer.py").write_text(
        "from pkg import wild_calc\nfrom pkg.sibling import other\n\ndef go() -> int:\n    return wild_calc(1) + other()\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "java" / "billing" / "Pricer.java").write_text(
        "package com.acme.billing;\npublic class Pricer {\n    public int price(int n) { return n * 2; }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "java" / "app" / "OrderApp.java").write_text(
        "package com.acme.app;\nimport com.acme.billing.Pricer;\npublic class OrderApp {\n    int run(int n) { return new Pricer().price(n); }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "RetiredTax.cs").write_text(
        "namespace Acme.Tax {\n    public class RetiredTaxEngine {\n        public int CalcTax(int x) { return x; }\n    }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "TaxCaller.cs").write_text(
        "using Acme.Tax;\nnamespace Acme.Orders {\n    public class OrderSvc {\n        public int Run(int x) { return new RetiredTaxEngine().CalcTax(x); }\n    }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "UnrelatedTaxCaller.cs").write_text(
        "using Acme.Tax;\nnamespace Acme.Orders {\n    public class OtherSvc {\n        public int Run(int x) { return x; }\n    }\n}\n",
        encoding="utf-8",
    )
    _run_git(wild_repo, "add", ".")
    _run_git(wild_repo, "commit", "-m", "init wild")

    (wild_repo / "src" / "pkg" / "helper.py").write_text(
        "def wild_calc(x: int) -> int:\n    return x + 2\n", encoding="utf-8"
    )
    (wild_repo / "src" / "java" / "billing" / "Pricer.java").write_text(
        "package com.acme.billing;\npublic class Pricer {\n    public int price(int n) { return n * 3; }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "RetiredTax.cs").unlink()

    wild_res = detect_drift(repo_root=wild_repo, eidos_dir=w_eidos, uncommitted=True)
    wild_by_file = {c["file"]: c for c in wild_res.untouched_consumers}
    assert "src/app/wild_consumer.py" in wild_by_file
    assert wild_by_file["src/app/wild_consumer.py"]["via"] == "src/pkg/__init__.py"
    assert wild_by_file["src/app/wild_consumer.py"]["symbols"] == ["wild_calc"]
    assert "src/java/app/OrderApp.java" in wild_by_file
    assert any("price" in s for s in wild_by_file["src/java/app/OrderApp.java"]["symbols"])
    assert "src/cs/TaxCaller.cs" in wild_by_file
    assert wild_by_file["src/cs/TaxCaller.cs"]["change_kinds"] == ["file_deleted"]
    assert "src/cs/UnrelatedTaxCaller.cs" not in wild_by_file

    # CLI Rich overflow (>15 consumers) and >5 symbols truncation (+1) + bracketed path escaping.
    many_consumers = [
        {
            "file": f"src/app/[id]/c_{i:02d}.py",
            "line": i + 1,
            "owner": "CMP-SERVICES",
            "target_file": "src/pkg/helper.py",
            "symbols": [f"sym_{j}" for j in range(6)],
            "change_kinds": ["body_changed"],
            "via": None,
        }
        for i in range(17)
    ]
    from unittest.mock import patch

    from eidos.core.spec.validator import ValidationReport
    from eidos.vcs.diff import ChangedFilesClassification
    from eidos.vcs.drift import DriftCheckResult

    mock_result = DriftCheckResult(
        is_clean=True,
        drift_detected=False,
        workflow_mode="direct",
        classification=ChangedFilesClassification(),
        validation_report=ValidationReport(),
        untouched_consumers=many_consumers,
    )
    with patch("eidos.cli.drift_commands.detect_drift", return_value=mock_result):
        res_overflow = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert res_overflow.exit_code == 0, res_overflow.output
    ov_flat = re.sub(r"\s+", " ", res_overflow.output)
    assert "src/app/[id]/c_00.py:1" in ov_flat
    assert "[body_changed]" in ov_flat
    assert "(+1)" in ov_flat
    assert "... and 2 more (use --json for full list)" in ov_flat

    # 5. Go (go.mod multi-file package, third-party rejection, deleted .go file, code_couplings dedup)
    #    and Rust (crate::, super::, self::, wildcard lib.rs barrel, grouped use_list, Cargo workspace cross-crate).
    go_rs_repo = tmp_path / "go_rust_repo"
    go_rs_repo.mkdir()
    _run_git(go_rs_repo, "init", "-b", "main")
    _run_git(go_rs_repo, "config", "user.email", "test@example.com")
    _run_git(go_rs_repo, "config", "user.name", "Test")
    gr_eidos = go_rs_repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (gr_eidos / sub).mkdir(parents=True, exist_ok=True)
    (gr_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-GORS\ntitle: GoRust\nstatus: active\nversion: 1.0.0\narchetypes:\n  - library\n---\n# GoRust\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "containers" / "go-svc.md").write_text(
        "---\ntype: tech/container\nid: CNT-GO\ntitle: Go Service\nstatus: active\ncontainer_type: service\nruntime: Go 1.23\n"
        "source_path:\n  - internal\n  - cmd\n---\n# Go Service\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "go-billing.md").write_text(
        "---\ntype: tech/component\nid: CMP-GO-BILLING\ntitle: GoBilling\ncontainer: CNT-GO\nstatus: active\n"
        "source_path: internal/billing\n---\n# GoBilling\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "go-api.md").write_text(
        "---\ntype: tech/component\nid: CMP-GO-API\ntitle: GoApi\ncontainer: CNT-GO\nstatus: active\n"
        "source_path: cmd\n---\n# GoApi\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "containers" / "rust-ws.md").write_text(
        "---\ntype: tech/container\nid: CNT-RUST\ntitle: Rust Workspace\nstatus: active\ncontainer_type: library\nruntime: Rust 1.82\n"
        "source_path: crates\n---\n# Rust Workspace\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "rust-core.md").write_text(
        "---\ntype: tech/component\nid: CMP-RS-CORE\ntitle: RustCore\ncontainer: CNT-RUST\nstatus: active\n"
        "source_path: crates/core-lib/src\n---\n# RustCore\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "rust-app.md").write_text(
        "---\ntype: tech/component\nid: CMP-RS-APP\ntitle: RustApp\ncontainer: CNT-RUST\nstatus: active\n"
        "source_path: crates/app-bin/src\n---\n# RustApp\n",
        encoding="utf-8",
    )

    for rel_dir in (
        "internal/billing",
        "cmd/api",
        "cmd/worker",
        "crates/core-lib/src/pricing",
        "crates/app-bin/src/handlers",
    ):
        (go_rs_repo / rel_dir).mkdir(parents=True)

    (go_rs_repo / "go.mod").write_text("module github.com/acme/shop\n\ngo 1.23\n", encoding="utf-8")
    (go_rs_repo / "internal" / "billing" / "tax.go").write_text(
        "package billing\n\nfunc CalcTax(amount int) int {\n\treturn amount * 10\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "invoice.go").write_text(
        "package billing\n\nfunc BuildInvoice(id int) int {\n\treturn id + 1\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "retired.go").write_text(
        "package billing\n\nfunc RetiredDiscount(x int) int {\n\treturn x\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "doc.go").write_text(
        "// Package billing handles invoicing.\npackage billing\n",
        encoding="utf-8",
    )
    (go_rs_repo / "cmd" / "api" / "main.go").write_text(
        'package main\n\nimport (\n\t"fmt"\n\t"github.com/acme/shop/internal/billing"\n\t"github.com/other/shop/internal/billing"\n)\n\n'
        "func Handle() {\n\tfmt.Println(billing.CalcTax(5) + billing.RetiredDiscount(1))\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "cmd" / "worker" / "main.go").write_text(
        'package main\n\nimport "github.com/acme/shop/internal/billing"\n\n'
        "func RunWorker() int {\n\treturn billing.BuildInvoice(9)\n}\n",
        encoding="utf-8",
    )

    (go_rs_repo / "crates" / "core-lib" / "Cargo.toml").write_text(
        '[package]\nname = "core-lib"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (go_rs_repo / "crates" / "core-lib" / "src" / "lib.rs").write_text(
        "pub mod pricing;\npub use pricing::*;\n", encoding="utf-8"
    )
    (go_rs_repo / "crates" / "core-lib" / "src" / "pricing" / "mod.rs").write_text(
        "pub fn calc_price(n: i32) -> i32 { n * 2 }\n\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    use super::*;\n"
        "    #[test]\n"
        "    fn it_works() { assert_eq!(calc_price(2), 4); }\n"
        "}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "core-lib" / "src" / "sibling.rs").write_text(
        "use crate::calc_price;\n\npub fn run_sibling(n: i32) -> i32 { calc_price(n) }\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "app-bin" / "Cargo.toml").write_text(
        '[package]\nname = "app-bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "main.rs").write_text(
        "mod handlers;\nuse core_lib::pricing::calc_price;\nuse std::collections::HashMap;\n\n"
        "fn main() { let _ = calc_price(3); let _ = handlers::format_price(3); }\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "mod.rs").write_text(
        "pub mod fmt_helper;\nuse self::fmt_helper::wrap_price;\n\n"
        "pub fn format_price(n: i32) -> i32 { wrap_price(n) }\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "fmt_helper.rs").write_text(
        "pub fn wrap_price(n: i32) -> i32 { n + 1 }\n", encoding="utf-8"
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "super_caller.rs").write_text(
        "use super::fmt_helper::wrap_price;\n\npub fn call_super(n: i32) -> i32 { wrap_price(n) }\n",
        encoding="utf-8",
    )

    _run_git(go_rs_repo, "add", ".")
    _run_git(go_rs_repo, "commit", "-m", "init go and rust workspace")

    # Modify Go tax.go + delete retired.go; modify Rust pricing/mod.rs + fmt_helper.rs.
    (go_rs_repo / "internal" / "billing" / "tax.go").write_text(
        "package billing\n\nfunc CalcTax(amount int) int {\n\treturn amount * 15\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "retired.go").unlink()
    (go_rs_repo / "internal" / "billing" / "doc.go").unlink()
    (go_rs_repo / "crates" / "core-lib" / "src" / "pricing" / "mod.rs").write_text(
        "pub fn calc_price(n: i32) -> i32 { n * 3 }\n", encoding="utf-8"
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "fmt_helper.rs").write_text(
        "pub fn wrap_price(n: i32) -> i32 { n + 5 }\n", encoding="utf-8"
    )

    gr_res = detect_drift(repo_root=go_rs_repo, eidos_dir=gr_eidos, uncommitted=True)
    gr_pairs = {(c["file"], c["target_file"]): c for c in gr_res.untouched_consumers}

    # Go: cmd/api/main.go flagged for both tax.go (CalcTax) and deleted retired.go (RetiredDiscount);
    #     cmd/worker/main.go NOT flagged for either!
    assert ("cmd/api/main.go", "internal/billing/tax.go") in gr_pairs
    assert gr_pairs[("cmd/api/main.go", "internal/billing/tax.go")]["symbols"] == ["CalcTax"]
    assert ("cmd/api/main.go", "internal/billing/retired.go") in gr_pairs
    assert gr_pairs[("cmd/api/main.go", "internal/billing/retired.go")]["change_kinds"] == ["file_deleted"]
    assert ("cmd/worker/main.go", "internal/billing/tax.go") not in gr_pairs
    assert ("cmd/worker/main.go", "internal/billing/retired.go") not in gr_pairs
    # Deleting doc-only doc.go when sibling .go files remain must NOT blast package importers.
    assert ("cmd/api/main.go", "internal/billing/doc.go") not in gr_pairs
    assert ("cmd/worker/main.go", "internal/billing/doc.go") not in gr_pairs

    # Rust: wildcard barrel lib.rs -> sibling.rs, cross-crate core_lib -> app-bin/src/main.rs,
    #       self:: in handlers/mod.rs, and super:: in handlers/super_caller.rs!
    assert ("crates/core-lib/src/sibling.rs", "crates/core-lib/src/pricing/mod.rs") in gr_pairs
    assert gr_pairs[("crates/core-lib/src/sibling.rs", "crates/core-lib/src/pricing/mod.rs")]["via"] == (
        "crates/core-lib/src/lib.rs"
    )
    assert ("crates/app-bin/src/main.rs", "crates/core-lib/src/pricing/mod.rs") in gr_pairs
    assert ("crates/app-bin/src/handlers/mod.rs", "crates/app-bin/src/handlers/fmt_helper.rs") in gr_pairs
    assert ("crates/app-bin/src/handlers/super_caller.rs", "crates/app-bin/src/handlers/fmt_helper.rs") in gr_pairs

    # Verify code_couplings deduplicated Go package import to 1 coupling per importing file -> target component
    # and recorded cross-crate Rust ast_import coupling (CMP-RS-APP -> CMP-RS-CORE).
    from eidos.core.index.graph.graph_index import get_architectural_index

    gr_idx = get_architectural_index(repo_root=go_rs_repo, eidos_dir=gr_eidos)
    gr_conn = gr_idx._get_connection()
    go_couplings = gr_conn.execute(
        "SELECT src_file, target_ref FROM code_couplings WHERE source_entity_id = 'CMP-GO-API' AND target_entity_id = 'CMP-GO-BILLING';"
    ).fetchall()
    assert len(go_couplings) == 2  # 1 from cmd/api/main.go + 1 from cmd/worker/main.go (deduped across package files)
    assert all(r["target_ref"] == "internal/billing" for r in go_couplings)
    rs_couplings = gr_conn.execute(
        "SELECT src_file, target_ref FROM code_couplings WHERE source_entity_id = 'CMP-RS-APP' AND target_entity_id = 'CMP-RS-CORE';"
    ).fetchall()
    assert len(rs_couplings) == 1
    assert rs_couplings[0]["src_file"] == "crates/app-bin/src/main.rs"
    assert rs_couplings[0]["target_ref"] == "crates/core-lib/src/pricing/mod.rs"


def test_filter_sibling_relocated_symbols_includes_child_components_not_other_containers(tmp_path: Path) -> None:
    """Relocating a CMP-* file into a subpackage inside its parent CNT-* must not trigger false stale_removed_symbol on CNT-*."""
    import os
    import sqlite3
    import subprocess as sp

    from eidos.vcs.structural import _filter_sibling_relocated_symbols, _SymbolMapCache

    repo = tmp_path / "reloc_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    src_app = repo / "src" / "app"
    src_other = repo / "src" / "other"
    for d in (cnt_dir, cmp_dir, src_app, src_other):
        d.mkdir(parents=True, exist_ok=True)

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    sp.run(["git", "init"], cwd=repo, env=git_env, check=True, capture_output=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-RELOC\ntitle: Reloc\nstatus: active\narchetypes:\n  - library\n---\n# Reloc\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-RELOC\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Arch\n",
        encoding="utf-8",
    )
    cnt_app = cnt_dir / "app.md"
    cnt_app.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n"
        "# App\n\n"
        "Uses `StorageEngine` in `storage.py`.\n",
        encoding="utf-8",
    )
    (cnt_dir / "other.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-OTHER\n"
        "title: Other\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/other\n"
        "---\n"
        "# Other\n",
        encoding="utf-8",
    )
    cmp_storage = cmp_dir / "storage.md"
    cmp_storage.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-STORAGE\n"
        "title: Storage\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/storage.py\n"
        "---\n"
        "# Storage\n\n"
        "## Public Surface\n"
        "* `StorageEngine`\n",
        encoding="utf-8",
    )
    (src_app / "storage.py").write_text("class StorageEngine:\n    pass\n", encoding="utf-8")
    (src_other / "keep.py").write_text("def keep() -> int:\n    return 1\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "baseline"], cwd=repo, env=git_env, check=True, capture_output=True)

    # 1. Move src/app/storage.py -> src/app/graph/storage.py inside child CMP-STORAGE of CNT-APP
    (src_app / "graph").mkdir()
    sp.run(["git", "mv", "src/app/storage.py", "src/app/graph/storage.py"], cwd=repo, env=git_env, check=True)
    cmp_storage.write_text(
        cmp_storage.read_text(encoding="utf-8").replace("src/app/storage.py", "src/app/graph/storage.py"),
        encoding="utf-8",
    )
    cnt_app.write_text(
        cnt_app.read_text(encoding="utf-8").replace("`storage.py`", "`graph/storage.py`"),
        encoding="utf-8",
    )
    res_moved = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_moved.is_clean is True
    assert res_moved.drift_detected is False
    assert not any(r.get("rule") == "stale_removed_symbol" for r in res_moved.trivially_covered_files)

    # 2. Negative control: moving StorageEngine into unrelated CNT-OTHER MUST still flag stale_removed_symbol on CNT-APP
    sp.run(["git", "mv", "src/app/graph/storage.py", "src/other/storage.py"], cwd=repo, env=git_env, check=True)
    cmp_storage.write_text(
        cmp_storage.read_text(encoding="utf-8")
        .replace("container: CNT-APP", "container: CNT-OTHER")
        .replace("src/app/graph/storage.py", "src/other/storage.py"),
        encoding="utf-8",
    )
    res_cross_cnt = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_cross_cnt.drift_detected is True
    assert any(
        r.get("file") == "src/app/storage.py" and r.get("rule") == "stale_removed_symbol"
        for r in res_cross_cnt.trivially_covered_files
    )

    # 3. Graceful fallback when edges lookup raises sqlite3.OperationalError
    class _BrokenIdx:
        def _get_connection(self):
            raise sqlite3.OperationalError("edges missing")

    smap = _SymbolMapCache({"src/app/storage.py": ("class StorageEngine:\n    pass\n", None)})
    assert _filter_sibling_relocated_symbols(
        ["StorageEngine"],
        cf="src/app/storage.py",
        cid="CNT-APP",
        all_comp_mappings=[("src/app/storage.py", "CNT-APP", "eidos/architecture/containers/app.md")],
        smap=smap,
        idx=_BrokenIdx(),
    ) == ["StorageEngine"]
