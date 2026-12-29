"""Go ecosystem LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

from eidos.core.index.ast.lexers import non_comment_named_children
from eidos.core.index.ast.signatures import _extract_sg_node_name
from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
    clean_member_text,
    is_in_function_scope,
    parse_tree_root,
)

GO_EXTENSIONS: frozenset[str] = frozenset({".go"})
GO_MANIFEST_FILENAMES: frozenset[str] = frozenset({"go.mod", "go.work"})


def extract_go_structural_members(content: str, suffix: str = ".go") -> dict[tuple[str, str, str], str]:
    """Extract normalized exported Go struct fields, struct tags, and exported embedded bases."""
    summaries: dict[tuple[str, str, str], str] = {}
    if suffix not in GO_EXTENSIONS:
        return summaries
    root = parse_tree_root(content, "go")
    if root is None:
        return summaries
    for tspec in root.find_all(kind="type_spec"):
        if is_in_function_scope(tspec):
            continue
        tname, tnode = _extract_sg_node_name(tspec, "go"), tspec.field("type")
        flist = (
            next((c for c in tnode.children() if c.kind() == "field_declaration_list"), None)
            if tname and tname[0].isupper() and tnode is not None and tnode.kind() == "struct_type"
            else None
        )
        if not tname or flist is None:
            continue
        fields: list[str] = []
        for fld in non_comment_named_children(flist):
            if fld.kind() != "field_declaration":
                continue
            fnames = [c.text().strip() for c in fld.children() if c.kind() == "field_identifier"]
            if fnames:
                exported = [n for n in fnames if n and n[0].isupper()]
                if exported:
                    tail = " ".join(
                        p
                        for part in (fld.field("type"), fld.field("tag"))
                        if part is not None and (p := clean_member_text(part.text(), ".go"))
                    )
                    fields.extend(f"{n} {tail}".strip() for n in exported)
            else:
                cleaned = clean_member_text(fld.text(), ".go")
                base_tok = cleaned.split("`", 1)[0].strip().lstrip("*").split("[", 1)[0].rsplit(".", 1)[-1].strip()
                if base_tok and base_tok[0].isupper():
                    fields.append(cleaned)
        if fields:
            summaries[("struct", "", tname)] = "; ".join(fields)
    return summaries


def classify_go_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a Go import path using Go's canonical first-segment dot rule (stdlib vs module package)."""
    spec = specifier.strip().strip('"`')
    if not spec:
        return ImportKind.UNKNOWN
    if spec.startswith(("./", "../")):
        return ImportKind.RELATIVE
    first_segment = spec.split("/", 1)[0]
    if "." in first_segment:
        return ImportKind.PACKAGE
    return ImportKind.STDLIB


ADAPTER = LanguageAdapterSpec(
    name="go",
    display_name="Go",
    tier=CapabilityTier.TIER_1_SEMANTIC,
    extensions=GO_EXTENSIONS,
    capabilities=LanguageCapabilities(
        ast_symbols=True,
        visibility=True,
        structural_members=True,
        import_resolution=True,
        barrel_consumers=False,
        same_package_consumers=True,
        test_spans=True,
        public_surface=True,
        http_topology=True,
        unresolved_import_diagnostics=True,
    ),
    manifest_filenames=GO_MANIFEST_FILENAMES,
    tree_sitter_languages=("go",),
    structural_member_extractor=extract_go_structural_members,
    import_classifier=classify_go_import_specifier,
)
