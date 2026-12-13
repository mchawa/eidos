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
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 11
    assert PublicSurfaceValidator._PUBLIC_SURFACE_EXTRACTOR_VERSION == PUBLIC_SURFACE_EXTRACTOR_VERSION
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

    # 15. Stage 2 adversarial regressions (Findings W2-1 through W2-9):
    # W2-1: Java @NonNull / @Nullable annotated_type supertypes
    java_ann = (
        "public class C extends @NonNull Base implements @NonNull I1, pkg.@Nullable I2 {}\n"
        "public interface I extends @NonNull IBase<T>, pkg.IOther {}\n"
        "record R(int x) implements @NonNull IRec<String> {}\n"
        "public class D extends @A pkg.Base<T> {}\n"
    )
    j_ann_bases = extract_polyglot_base_classes(java_ann, ".java")
    assert j_ann_bases["C"] == {"Base", "I1", "I2"}
    assert j_ann_bases["I"] == {"IBase", "IOther"}
    assert j_ann_bases["R"] == {"IRec"}
    assert j_ann_bases["D"] == {"Base"}

    # W2-2: Java enum_declaration, PHP enum_declaration, Kotlin object_declaration & companion_object
    assert extract_polyglot_base_classes(
        "public enum Color implements Printable, Serializable { RED; }\n", ".java"
    ) == {"Color": {"Printable", "Serializable"}}
    assert extract_polyglot_base_classes(
        "<?php\nnamespace App;\nenum Suit: string implements Colorful { case H = 'h'; }\n", ".php"
    ) == {"App\\Suit": {"App\\Colorful"}, "Suit": {"App\\Colorful"}}
    kt_objs = extract_polyglot_base_classes(
        "object Singleton : Base(), I1 {}\ndata object DataObj : Base()\nclass Host { companion object Factory : Base() {} }\n",
        ".kt",
    )
    assert kt_objs == {"Singleton": {"Base", "I1"}, "DataObj": {"Base"}, "Factory": {"Base"}}
    # C# enum underlying primitive type must NOT pollute bases
    assert extract_polyglot_base_classes("public enum Status : int { Ok = 0 }\n", ".cs") == {}

    # W2-3: PHP case-insensitive use alias & namespace-head resolution
    php_ci = (
        "<?php\nnamespace App;\nuse Lib\\Base as BaseAlias;\nuse Lib\\Sub as MySub;\nuse Lib\\Other;\n"
        "class C1 extends basealias {}\nclass C2 extends mysub\\Target {}\nclass C3 extends other {}\n"
    )
    php_ci_bases = extract_polyglot_base_classes(php_ci, ".php")
    assert php_ci_bases["App\\C1"] == {"Lib\\Base"}
    assert php_ci_bases["App\\C2"] == {"Lib\\Sub\\Target"}
    assert php_ci_bases["App\\C3"] == {"Lib\\Other"}

    # W2-4: Comment-stripped class names & qualified/generic leaf keys (C++, Ruby, Swift)
    cpp_qual = extract_polyglot_base_classes("class Ns::/* c */Sub : public Base {};\n", ".cpp")
    assert cpp_qual["Ns::Sub"] == {"Base"} and cpp_qual["Sub"] == {"Base"}
    rb_qual = extract_polyglot_base_classes("class A::\n  # comment\n  B < C::D\nend\n", ".rb")
    assert rb_qual["A::B"] == {"D"} and rb_qual["B"] == {"D"}
    sw_ext = extract_polyglot_base_classes("extension Box<Int>: Proto {}\nextension Outer.Inner: Proto {}\n", ".swift")
    assert sw_ext["Box"] == {"Proto"}
    assert sw_ext["Outer.Inner"] == {"Proto"} and sw_ext["Inner"] == {"Proto"}

    # W2-5: Rust where Self: ... supertrait bounds & bounded_type (use<'a> + Foo + Bar, dyn (A + B))
    rs_where = (
        "pub trait Sub: Foo where Self: Bar + Baz, T: Ignored {}\n"
        "pub trait OnlyWhere where Self: Alpha + Beta {}\n"
        "pub trait UseLeft: use<'a> + Foo + Bar {}\n"
        "pub trait UseMid: Foo + use<'a> + Bar {}\n"
        "pub trait DynTuple: dyn (A + B) {}\n"
    )
    rs_w_bases = extract_polyglot_base_classes(rs_where, ".rs")
    assert rs_w_bases["Sub"] == {"Foo", "Bar", "Baz"}
    assert rs_w_bases["OnlyWhere"] == {"Alpha", "Beta"}
    assert rs_w_bases["UseLeft"] == {"Foo", "Bar"}
    assert rs_w_bases["UseMid"] == {"Foo", "Bar"}
    assert rs_w_bases["DynTuple"] == {"A", "B"}

    # W2-6: C++ dependent_name (Outer<T>::template Inner<int>)
    assert extract_polyglot_base_classes(
        "template<typename T> class C : public Outer<T>::template Inner<int> {};\n", ".cpp"
    ) == {"C": {"Inner"}}

    # W2-7: TypeScript parenthesized instantiation_expression (extends (Base<number>))
    assert extract_polyglot_base_classes("class C extends (Base<number>) implements I1 {}\n", ".ts") == {
        "C": {"Base", "I1"}
    }

    # W2-8 & W2-9: TS/JS export * as default filtered, ES2022 string aliases, export default (Foo), chained & member CJS
    assert extract_polyglot_reexport_names('export * as default from "./mod";\n', ".ts") == set()
    assert extract_polyglot_reexport_names(
        'export { Foo as "Bar" } from "./m";\nexport * as "Ns" from "./n";\nexport default (/* c */ Baz);\n',
        ".ts",
    ) == {"Bar", "Ns", "Baz"}
    assert extract_polyglot_reexport_names("exports = module.exports = { Foo, Bar: 1 };\n", ".js") == {"Foo", "Bar"}
    assert extract_polyglot_reexport_names("module.exports = exports = { Alpha, Beta: 2 };\n", ".js") == {
        "Alpha",
        "Beta",
    }
    assert extract_polyglot_reexport_names('module.exports = require("./a").ExportedLeaf;\n', ".js") == {"ExportedLeaf"}
    assert extract_polyglot_reexport_names("exports.ChainedA = module.exports.ChainedB = 1;\n", ".js") == {
        "ChainedA",
        "ChainedB",
    }
