"""SgRoot-native polyglot inheritance & re-export AST extraction tests (INV-SURFACE-VALIDATOR-SGROOT-AST-EXTRACTION)."""

from __future__ import annotations

import ast
from pathlib import Path

from eidos.core.spec.surface_ast import (
    _extract_python_ast_base_name,
    extract_polyglot_base_classes,
    extract_polyglot_reexport_names,
    extract_polyglot_reexport_names_by_scope,
)
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SURFACE_AST_PATH = REPO_ROOT / "src" / "eidos" / "core" / "spec" / "surface_ast.py"


def test_inv_surface_validator_sgroot_ast_extraction() -> None:
    """INV-SURFACE-VALIDATOR-SGROOT-AST-EXTRACTION: Verify SgRoot-native extraction across all 13 languages, spoofing rejection, cache v11, and acyclic <1,200 LOC structure."""
    # 1. Structural & cache-version guardrails
    assert PUBLIC_SURFACE_EXTRACTOR_VERSION == "11"
    assert PublicSurfaceValidator._PUBLIC_SURFACE_EXTRACTOR_VERSION == "11"
    assert not hasattr(PublicSurfaceValidator, "_strip_balanced_angle_and_paren_args")

    ast_src = SURFACE_AST_PATH.read_text(encoding="utf-8")
    assert len(ast_src.splitlines()) < 1200
    parsed_mod = ast.parse(ast_src)
    for node in ast.walk(parsed_mod):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "surface_validator" not in alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert "surface_validator" not in node.module

    # 2. Comment & string spoofing rejection (zero raw full-source `extends` regex fallback!)
    spoof_cases = [
        (".ts", '// class Fake extends Ghost {}\nconst s = "interface Spoof extends Phantom {}";\n'),
        (".js", '/* class Fake extends Ghost {} */\nconst msg = "class Str extends Base {}";\n'),
        (".java", '/* class Fake extends Ghost {} */\nclass Clean { String s = "class S extends B"; }\n'),
        (".kt", '/* class Fake : Ghost */\nval s = "class Str : Base"\n'),
        (".swift", '/* class Fake: Ghost */\nlet s = "class Str: Base"\n'),
        (".cs", '// class Fake : Ghost {}\nvar s = "class Str : Base";\n'),
        (".cpp", '// class Fake : public Ghost {};\nconst char* s = "class Str : Base";\n'),
        (".php", '<?php\n// class Fake extends Ghost {}\n$s = "class Str extends Base";\n'),
        (".rb", '# class Fake < Ghost\ns = "class Str < Base"\n'),
        (".rs", '// trait Fake: Ghost {}\nconst S: &str = "trait Str: Base";\n'),
    ]
    for suffix, src in spoof_cases:
        assert extract_polyglot_base_classes(src, suffix) == {}, f"Spoofed base extracted for {suffix}"

    # 3. TypeScript & JavaScript (all 8 extensions, inline comments, nested generics, call_expression, parenthesized)
    ts_src = (
        "class Sub extends pkg.Base<Map<string, Array<InnerArg>>> implements /* c */ IOne<Foo>, pkg.ITwo {}\n"
        "abstract class AbsSub extends getBase<ArgT>(IgnoredArg1, IgnoredArg2) implements IAbs {}\n"
        "interface ISub extends pkg.IBase<T>, /* c */ IOther {}\n"
    )
    for ext in (".ts", ".tsx", ".mts", ".cts"):
        ts_bases = extract_polyglot_base_classes(ts_src, ext)
        assert ts_bases["Sub"] == {"Base", "IOne", "ITwo"}
        assert ts_bases["AbsSub"] == {"getBase", "IAbs"}
        assert ts_bases["ISub"] == {"IBase", "IOther"}

    js_src = (
        "class Mix extends getMixin(IgnoredFoo, IgnoredBar) {}\n"
        "class Paren extends (/* c */ wrapBase(IgnoredBaz)) {}\n"
        "class Qual extends pkg.JsBase {}\n"
    )
    for ext in (".js", ".jsx", ".mjs", ".cjs"):
        js_bases = extract_polyglot_base_classes(js_src, ext)
        assert js_bases["Mix"] == {"getMixin"}
        assert js_bases["Paren"] == {"wrapBase"}
        assert js_bases["Qual"] == {"JsBase"}

    # 4. Rust: lifetimes, ?Sized, scoped/generic, dyn Fn(...), higher-ranked for<'a>, tuple_type, inline comments
    rs_src = (
        "trait Sub: 'static + ?Sized + pkg::Base<IgnoredFoo> + dyn Fn(i32) -> i32 "
        "+ dyn pkg::FnOnce(u8) -> bool + for<'a> mod_a::HrtbTrait<'a> + (/* c */ ExtraBound) + /* c2 */ Send {}\n"
    )
    rs_bases = extract_polyglot_base_classes(rs_src, ".rs")
    assert rs_bases["Sub"] == {"Base", "Fn", "FnOnce", "HrtbTrait", "ExtraBound", "Send"}

    # 5. C#: primary_constructor_base_type on record, global:: alias_qualified_name, nested generics, comments
    cs_src = (
        "public record Rec(int X) : Pkg.RecBase<string>(X), /* c */ global::IFoo<int>, IBar;\n"
        "public class Cls : Outer.Base<List<int>>, Iface {}\n"
    )
    cs_bases = extract_polyglot_base_classes(cs_src, ".cs")
    assert cs_bases["Rec"] == {"RecBase", "IFoo", "IBar"}
    assert cs_bases["Cls"] == {"Base", "Iface"}

    # 6. Kotlin: constructor_invocation (skip value_arguments), qualified user_type, explicit_delegation, multiline_comment
    kt_src = (
        "class KtCls(x: Int) : pkg.Base<Map<String, Int>>(x), /* multi\nline */ pkg.Iface<IgnoredT>, Del by x {}\n"
        "interface KtIface : pkg.IBase<Int>\n"
    )
    for ext in (".kt", ".kts"):
        kt_bases = extract_polyglot_base_classes(kt_src, ext)
        assert kt_bases["KtCls"] == {"Base", "Iface", "Del"}
        assert kt_bases["KtIface"] == {"IBase"}

    # 7. Swift: qualified user_type, multiline_comment, protocol composition, class/struct/protocol
    swift_src = (
        "class SwCls: pkg.Base<Int>, /* multi\nline */ Iface {}\n"
        "struct SwStruct: pkg.Proto {}\n"
        "protocol SwProto: AnyObject, pkg.BaseProto {}\n"
        "class SwComp: Alpha & Beta {}\n"
    )
    sw_bases = extract_polyglot_base_classes(swift_src, ".swift")
    assert sw_bases["SwCls"] == {"Base", "Iface"}
    assert sw_bases["SwStruct"] == {"Proto"}
    assert sw_bases["SwProto"] == {"AnyObject", "BaseProto"}
    assert sw_bases["SwComp"] == {"Alpha", "Beta"}

    # 8. Java: Outer<T>.Inner<U>, record implements, interface extends, inline block comments
    java_src = (
        "class JCls extends Outer<T>.Inner<U> implements /* c */ pkg.IOne<Bar>, ITwo {}\n"
        "interface JIface extends pkg.IBase<T>, IOther {}\n"
        "record JRec(int x) implements pkg.RecIface<String> {}\n"
    )
    j_bases = extract_polyglot_base_classes(java_src, ".java")
    assert j_bases["JCls"] == {"Inner", "IOne", "ITwo"}
    assert j_bases["JIface"] == {"IBase", "IOther"}
    assert j_bases["JRec"] == {"RecIface"}

    # 9. C++ & C headers: access specifiers, virtual, nested template_argument_list, global ::, comments
    cpp_src = (
        "class CppCls : public virtual ns::Base<std::vector<int>>, private /* c */ Other {};\n"
        "struct CppStruct : ::GlobalBase<int>, ns1::ns2::DeepBase {};\n"
    )
    for ext in (".cpp", ".h", ".hpp"):
        cpp_bases = extract_polyglot_base_classes(cpp_src, ext)
        assert cpp_bases["CppCls"] == {"Base", "Other"}
        assert cpp_bases["CppStruct"] == {"GlobalBase", "DeepBase"}
    assert extract_polyglot_base_classes("struct Plain { int x; };\n", ".c") == {}

    # 10. Ruby: scope_resolution superclass + inline comment
    rb_src = "class Sub < Foo::Bar::Base # trailing comment\nend\n"
    assert extract_polyglot_base_classes(rb_src, ".rb") == {"Sub": {"Base"}}

    # 11. PHP: file-scoped & braced namespaces, grouped use, use aliases, function/const use skipped, \Global, namespace\Rel, Alias\Sub
    php_file_src = (
        "<?php\n"
        "namespace App\\Svc;\n"
        "use Lib\\{Base as BaseAlias, Sub};\n"
        "use function App\\helper_fn;\n"
        "use const App\\CONST_VAL;\n"
        "class Worker extends /* c */ BaseAlias implements \\GlobalIface, namespace\\LocalIface, Sub\\Extra {}\n"
        "interface IWorker extends \\RootIface, LocalOther {}\n"
    )
    php_bases = extract_polyglot_base_classes(php_file_src, ".php")
    assert php_bases["App\\Svc\\Worker"] == {
        "Lib\\Base",
        "GlobalIface",
        "App\\Svc\\LocalIface",
        "Lib\\Sub\\Extra",
    }
    assert php_bases["Worker"] == php_bases["App\\Svc\\Worker"]
    assert php_bases["App\\Svc\\IWorker"] == {"RootIface", "App\\Svc\\LocalOther"}

    php_braced_src = (
        "<?php\n"
        "namespace One {\n"
        "  use Shared\\Alpha as A;\n"
        "  class C1 extends A {}\n"
        "}\n"
        "namespace Two {\n"
        "  class C2 extends A {}\n"
        "}\n"
    )
    php_braced = extract_polyglot_base_classes(php_braced_src, ".php")
    assert php_braced["One\\C1"] == {"Shared\\Alpha"}
    assert php_braced["Two\\C2"] == {"Two\\A"}

    # 12. Python AST base-name helper via both surface_ast and PublicSurfaceValidator delegation
    py_mod = ast.parse("class C(Base, pkg.ModBase, GenericBase[int], make_base()): pass\n")
    cls_def = py_mod.body[0]
    assert isinstance(cls_def, ast.ClassDef)
    py_names = [PublicSurfaceValidator._extract_ast_base_name(b) for b in cls_def.bases]
    assert py_names == ["Base", "ModBase", "GenericBase", None]
    assert _extract_python_ast_base_name(cls_def.bases[2]) == "GenericBase"

    # 13. Polyglot re-exports: TS/JS ESM + CJS (with inline comments) & Rust pub(...) with line & block comments
    ts_barrel = (
        "export { /* c */ Alpha, Beta as BetaAlias, default } from './mod';\n"
        "export * as /* c */ NsExport from './ns';\n"
        "export default DirectSym;\n"
    )
    assert extract_polyglot_reexport_names(ts_barrel, ".ts") == {"Alpha", "BetaAlias", "NsExport", "DirectSym"}
    assert PublicSurfaceValidator._extract_polyglot_reexport_names(ts_barrel, ".ts") == {
        "Alpha",
        "BetaAlias",
        "NsExport",
        "DirectSym",
    }

    cjs_barrel = (
        "module /* c */ .exports = (/* c2 */ SingleExport);\n"
        "module.exports = { /* c3 */ Shorthand, Aliased: impl };\n"
        "exports.PropExport = 1;\n"
        "module.exports.ModPropExport = 2;\n"
    )
    assert extract_polyglot_reexport_names(cjs_barrel, ".js") == {
        "SingleExport",
        "Shorthand",
        "Aliased",
        "PropExport",
        "ModPropExport",
    }
    assert extract_polyglot_reexport_names("const x = 1;\n", ".ts") == set()

    rs_reexports_src = (
        "pub use crate::a::{self, Foo, Bar as Baz};\n"
        "pub( // line comment inside visibility!\n"
        " crate) use crate::internal::CrateOnly;\n"
        "pub(in /* block comment */ self) use crate::secret::PrivateInSelf;\n"
        "pub( /* block */ self ) use crate::secret::PrivateSelf;\n"
        "pub mod visible_mod {\n"
        "  pub use super::NestedPub;\n"
        "  pub(super) use super::NestedSuper;\n"
        "}\n"
        "pub(crate) mod crate_mod {\n"
        "  pub use super::DemotedToCrate;\n"
        "}\n"
        "mod private_mod {\n"
        "  pub use super::HiddenInPrivateMod;\n"
        "}\n"
        "pub(in /* c */ self) mod self_mod {\n"
        "  pub use super::HiddenInSelfMod;\n"
        "}\n"
        "fn helper() {\n"
        "  pub use crate::bad::HiddenInFn;\n"
        "}\n"
        "#[cfg(test)]\n"
        "pub use crate::tests::HiddenInTest;\n"
    )
    pub_rs, cmp_rs = extract_polyglot_reexport_names_by_scope(rs_reexports_src, ".rs")
    assert pub_rs == {"a", "Foo", "Baz", "NestedPub"}
    assert cmp_rs == {"a", "Foo", "Baz", "NestedPub", "CrateOnly", "NestedSuper", "DemotedToCrate"}
    assert PublicSurfaceValidator._extract_polyglot_reexport_names_by_scope(rs_reexports_src, ".rs") == (
        pub_rs,
        cmp_rs,
    )
    assert extract_polyglot_reexport_names_by_scope("fn no_imports() {}\n", ".rs") == (set(), set())
    assert extract_polyglot_reexport_names_by_scope("x = 1\n", ".py") == (set(), set())

    # 14. PublicSurfaceValidator._extract_polyglot_base_classes delegation parity
    assert PublicSurfaceValidator._extract_polyglot_base_classes(ts_src, ".ts") == extract_polyglot_base_classes(
        ts_src, ".ts"
    )
