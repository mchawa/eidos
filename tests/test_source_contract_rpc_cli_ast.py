"""AST extraction, comment/string spoofing immunity, decomposition, and Hypothesis property tests for DLT-2026-213."""

from __future__ import annotations

from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

import eidos.core.spec.contracts.source_cli as cli_mod
import eidos.core.spec.contracts.source_parity as facade_mod
import eidos.core.spec.contracts.source_rpc as rpc_mod
from eidos.core.spec.contracts.source_cli import (
    _extract_cs_cli_ast,
    _extract_go_cobra_cli_ast,
    _extract_js_ts_cli_ast,
    _extract_rust_clap_arg_flags,
    _extract_rust_clap_cli_ast,
    _sg_parse_cli_root,
    verify_polyglot_cli_contract,
)
from eidos.core.spec.contracts.source_parity import (
    _sg_parse_root,
    extract_json_rpc_methods_from_text,
    extract_mcp_symbols_from_text,
    verify_mcp_contract,
    verify_trpc_contract,
)
from eidos.core.spec.contracts.source_rpc import (
    _extract_trpc_file_procedures_ast,
    _extract_trpc_procedures_from_chunk,
    _sg_parse_rpc_root,
)
from eidos.core.spec.models import SpecDocument, ValidationReport

REPO_ROOT = Path(__file__).resolve().parent.parent

_IDENT_ST = st.from_regex(r"[a-z][a-z0-9]{1,8}", fullmatch=True)
_FLAG_ST = st.from_regex(r"[a-z][a-z0-9-]{2,10}[a-z0-9]", fullmatch=True)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_contract_doc(tmp_path: Path, doc_id: str, protocol: str, spec_file: str, body: str) -> SpecDocument:
    return SpecDocument(
        file_path=tmp_path / f"{doc_id.lower()}.md",
        doc_id=doc_id,
        doc_type="tech/contract",
        frontmatter={
            "type": "tech/contract",
            "id": doc_id,
            "title": doc_id,
            "status": "active",
            "protocol": protocol,
            "specification_file": spec_file,
        },
        body=body,
    )


def test_inv_contract_parity_rpc_cli_ast_decomposition(tmp_path: Path) -> None:
    """Verify INV-CONTRACT-PARITY-RPC-CLI-AST-DECOMPOSITION: SgRoot/Python-AST RPC & CLI extraction, comment/string immunity, <1,200 LOC, and exact facade parity."""
    # 1. Structural proof: <1,200 LOC, SgRoot/_parse_python_ast usage, acyclic imports, and exact facade identity
    for rel in (
        "src/eidos/core/spec/contracts/source_parity.py",
        "src/eidos/core/spec/contracts/source_rpc.py",
        "src/eidos/core/spec/contracts/source_cli.py",
    ):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert len(src.splitlines()) < 1200, f"{rel} exceeds 1,200 LOC"
        assert "SgRoot" in src, f"{rel} must use SgRoot"
        if rel != "src/eidos/core/spec/contracts/source_parity.py":
            assert "source_parity" not in src, f"{rel} must not reverse-import facade"

    rpc_src = (REPO_ROOT / "src/eidos/core/spec/contracts/source_rpc.py").read_text(encoding="utf-8")
    assert "_parse_python_ast" in rpc_src

    for sym in (
        "verify_trpc_contract",
        "verify_mcp_contract",
        "extract_mcp_symbols_from_text",
        "extract_json_rpc_methods_from_text",
        "_extract_trpc_procedures_with_paths",
        "_extract_trpc_procedures_from_chunk",
    ):
        assert getattr(facade_mod, sym) is getattr(rpc_mod, sym)
    for sym in ("verify_polyglot_cli_contract", "_extract_rust_clap_arg_flags"):
        assert getattr(facade_mod, sym) is getattr(cli_mod, sym)

    # Allowlist guards never panic on unknown language names or empty inputs
    assert _sg_parse_root("", "typescript") is None
    assert _sg_parse_root("x", "nonexistent_lang") is None
    assert _sg_parse_rpc_root("", "typescript") is None
    assert _sg_parse_rpc_root("x", "nonexistent_lang") is None
    assert _sg_parse_cli_root("", "rust") is None
    assert _sg_parse_cli_root("x", "nonexistent_lang") is None

    # 2. tRPC: TS/TSX/JS AST immunity to comments, string literals, as/satisfies wrappers, and template strings
    trpc_ts = _write(
        tmp_path / "router.ts",
        """
// fakeComment: publicProcedure.query(() => 1),
const decoy = "decoyProc: publicProcedure.mutation(() => 2)";
export const appRouter = router({
  ping: publicProcedure.query(() => `literal .mutation(() => 0)`),
  admin: (router({
    audit: protectedProcedure.subscription(() => true),
  }) as unknown),
} satisfies Record<string, unknown>);
""",
    )
    assert _extract_trpc_file_procedures_ast(trpc_ts.read_text(encoding="utf-8"), ".ts") == [
        ("ping", "ping"),
        ("audit", "admin.audit"),
    ]
    assert _extract_trpc_file_procedures_ast(
        'export const jsRouter = router({ greet: publicProcedure.query(() => "hi") });\n', ".js"
    ) == [("greet", "greet")]
    assert _extract_trpc_procedures_from_chunk("ping: publicProcedure.query(() => 1)") == ["ping"]
    trpc_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-AST",
        "trpc",
        "router.ts",
        "# tRPC\n\n* `query ping`\n* `subscription admin.audit`\n",
    )
    trpc_rep = ValidationReport()
    verify_trpc_contract(trpc_doc, trpc_ts, trpc_rep)
    assert trpc_rep.broken_references == []

    # TSX router extraction and JSX compatibility
    tsx_src = "export const uiRouter = createTRPCRouter({ load: publicProcedure.query(() => <div />) });\n"
    assert _extract_trpc_file_procedures_ast(tsx_src, ".tsx") == [("load", "load")]

    # 3. MCP & JSON-RPC: Python stdlib AST + SgRoot fallback & JS/TS SgRoot immunity to comments & strings
    py_rpc = """
'''
@mcp.tool(name="docstring_fake")
def fake_in_docstring(): pass
if method == "docstring/fake": pass
'''
# @mcp.tool(name="comment_fake")
# def fake_in_comment(): pass
NOTE = 'server.register_method("string_fake", fn)'

@mcp.tool
def bare_decorator_tool():
    return "ok"

@mcp.prompt("draft_reply")
async def reply_impl():
    return ""

@mcp.resource(uri="docs://index")
def index_res():
    return ""

server.register_method("rpc/ping", bare_decorator_tool)

def dispatch(req, method: str):
    if req.method == "rpc/status":
        return 1
    if "rpc/flipped" == method:
        return 2
    match method:
        case "rpc/match_a" | "rpc/match_b":
            return 3
"""
    tools, resources, prompts = extract_mcp_symbols_from_text(".py", py_rpc)
    assert tools == ["bare_decorator_tool"]
    assert resources == ["docs://index"]
    assert prompts == ["draft_reply"]

    py_methods = extract_json_rpc_methods_from_text(".py", py_rpc)
    assert py_methods == [
        "bare_decorator_tool",
        "rpc/ping",
        "rpc/status",
        "rpc/flipped",
        "rpc/match_a",
        "rpc/match_b",
    ]

    # Python error-recovering SgRoot fallback also extracts dispatch & bare decorators on broken files
    py_broken = """
@mcp.tool
def recovered_tool(): pass
@mcp.tool(name="kw_recovered", broken=)
def kw_impl(): pass
server.register_method("rpc/broken_reg", recovered_tool)
def handle(method):
    if method == "rpc/broken_cmp":
        pass
    if "rpc/broken_flip" == method:
        pass
    match method:
        case "rpc/broken_case":
            return "body_string_not_a_method"
"""
    assert extract_json_rpc_methods_from_text(".py", py_broken) == [
        "recovered_tool",
        "kw_recovered",
        "rpc/broken_reg",
        "rpc/broken_cmp",
        "rpc/broken_flip",
        "rpc/broken_case",
    ]

    ts_rpc = """
// server.tool("comment_fake", () => {})
const doc = `server.registerTool("template_fake", () => {}); case "fake/case":`;
server.tool(`tpl_tool`, async () => {});
server.registerResource("docs://api", async () => {});
server.prompt("summarize", async () => {});
function handle(req: { method: string }, method: string) {
  if (req.method === "rpc/eq") return 1;
  if ("rpc/rev" == method) return 2;
  const dyn = `rpc/${method}`;
  server.tool(dyn, async () => {});
  switch (method) {
    case "rpc/switch":
      return 3;
  }
}
"""
    assert extract_mcp_symbols_from_text(".ts", ts_rpc) == (["tpl_tool"], ["docs://api"], ["summarize"])
    assert extract_json_rpc_methods_from_text(".ts", ts_rpc) == ["tpl_tool", "rpc/eq", "rpc/rev", "rpc/switch"]

    # YAML/JSON multi-target MCP manifest + TS server combined
    yaml_manifest = _write(
        tmp_path / "mcp_dir" / "manifest.yaml",
        "tools:\n  - name: manifest_tool\nresources:\n  - uri: res://items\nprompts:\n  - name: manifest_prompt\n",
    )
    bad_yaml = _write(tmp_path / "mcp_dir" / "notes.yaml", "key: [unclosed\n")
    ts_server = _write(tmp_path / "mcp_dir" / "server.ts", 'server.tool("live_tool", () => {});\n')
    mcp_doc = _make_contract_doc(
        tmp_path,
        "CTR-MCP-MIXED",
        "mcp",
        "mcp_dir/",
        "# MCP\n\n* `tool manifest_tool`\n* `resource res://items`\n* `prompt manifest_prompt`\n* `tool live_tool`\n",
    )
    mcp_rep = ValidationReport()
    verify_mcp_contract(mcp_doc, [yaml_manifest, bad_yaml, ts_server], mcp_rep)
    assert mcp_rep.broken_references == []

    # 4. Polyglot CLI: Go cobra, Rust clap, Node/TS commander/yargs, C# System.CommandLine immunity to comments & strings
    assert _extract_go_cobra_cli_ast("") == ([], [])
    assert _extract_rust_clap_cli_ast("") == ([], [])
    assert _extract_rust_clap_arg_flags("") == []
    assert _extract_js_ts_cli_ast("", ".js") == ([], [])
    assert _extract_cs_cli_ast("") == ([], [])

    go_src = """package cmd
// var fake = &cobra.Command{Use: "comment-cmd"}
const note = `Use: "string-cmd" Flags().String("string-flag", "", "")`
var rootCmd = &cobra.Command{
    Use: `deploy [env]`,
    Short: "Deploy app",
}
func init() {
    rootCmd.Other().Call("ignored")
    rootCmd.Flags().Parse()
    rootCmd.Flags().StringVarP(&env, "env-name", "e", "dev", "Environment")
    rootCmd.PersistentFlags().Bool("dry-run", false, "Dry run")
    Flags().Int("workers", 4, "Workers")
}
"""
    assert _extract_go_cobra_cli_ast(go_src) == (["deploy"], ["--env-name", "--dry-run", "--workers"])

    rust_src = r"""
// #[derive(Subcommand)] enum Fake { Ghost }
const DOC: &str = "Command::new(\"fake-cmd\") #[arg(long)] pub fake_flag: bool,";
#[derive(clap::Subcommand)]
#[derive(Subcommand, Debug)]
pub enum CliCommands {
    SyncState,
    // comment before variant
    RunCheck {
        #[arg(long = true)]
        pub r#type: String,
        #[arg(long("custom-opt"))]
        pub opt_a: bool,
        #[arg(long = r#"raw-eq"#)]
        pub opt_b: bool,
        #[arg(long(r#"mismatched"##))]
        pub bad_opt: bool,
    },
}
fn builder(dynamic_name: &str) {
    let _ = Vec::new();
    let _ = clap::Command::new(dynamic_name);
    let _ = clap::Command::new("inspect");
}
"""
    assert _extract_rust_clap_cli_ast(rust_src) == (
        ["sync-state", "run-check", "inspect"],
        ["--type", "--custom-opt", "--raw-eq"],
    )
    assert _extract_rust_clap_arg_flags(rust_src) == ["--type", "--custom-opt", "--raw-eq"]

    js_cli_src = """
// program.command("comment-cmd").option("--comment-flag", "x")
const help = 'program.command("string-cmd").option("--string-flag", "x")';
helper("noop");
program
  .command(`release <tag>`)
  .command(`dyn-${tag}`)
  .option("-f, --force", "Force release")
  .requiredOption("--target <env>", "Target env");
"""
    assert _extract_js_ts_cli_ast(js_cli_src, ".js") == (["release"], ["--force", "--target"])

    cs_cli_src = '''
// new Command("comment-cmd"); new Option<string>("--comment-flag");
var emptyRaw = """"""; var sixQuote = """"""raw6"""""";
var decoy = @"new Command(""verbatim-fake"")";
var ignoredObj = new List<string>();
var noArgs = new Command();
var dynCmd = new Command(cmdName);
var root = new System.CommandLine.RootCommand("sync");
var sub = new Command(@"verify");
var opt1 = new Option<string>("--output");
var opt2 = new Option("""--strict""");
'''
    assert _extract_cs_cli_ast(cs_cli_src) == (["sync", "verify"], ["--output", "--strict"])

    poly_dir = tmp_path / "poly_cli"
    _write(poly_dir / "cmd.go", go_src)
    _write(poly_dir / "main.rs", rust_src)
    _write(poly_dir / "cli.js", js_cli_src)
    _write(poly_dir / "Program.cs", cs_cli_src)
    cli_doc = _make_contract_doc(
        tmp_path,
        "CTR-POLY-CLI-AST",
        "cli_args",
        "poly_cli/",
        "# Polyglot CLI\n\n## Commands\n"
        "* `command deploy`\n* `command sync-state`\n* `command run-check`\n* `command inspect`\n"
        "* `command release`\n* `command sync`\n* `command verify`\n"
        "Flags: `--env-name`, `--dry-run`, `--workers`, `--type`, `--custom-opt`, `--raw-eq`, "
        "`--force`, `--target`, `--output`, `--strict`\n",
    )
    cli_rep = ValidationReport()
    verify_polyglot_cli_contract(cli_doc, poly_dir, cli_rep)
    assert cli_rep.broken_references == []

    # 5. Facade helper & SignalR edge coverage (verbatim/quoted _strip_brace_blocks, #if attrs, positional [Authorize])
    assert facade_mod._strip_brace_blocks('string a = @"v{1}"; string b = "q\\"x"; void M() { int k = 1; }') == (
        'string a = @"v{1}"; string b = "q\\"x"; void M() ;'
    )
    assert facade_mod._unquote_cs_literal("") is None
    assert facade_mod._unquote_cs_literal('@"P""1"') == 'P"1'
    assert facade_mod._unquote_cs_literal('"""RawPol"""') == "RawPol"
    assert facade_mod._unquote_cs_literal("Identifier") is None
    sig_hub = (
        "public abstract class BaseHub : Hub { public Task SkipMe() => Task.CompletedTask; }\n"
        "public class NotAHub { public Task Skip2() => Task.CompletedTask; }\n"
        "public class LiveHub : Microsoft.AspNetCore.SignalR.Hub\n"
        "{\n"
        "    private Task Secret() => Task.CompletedTask;\n"
        "#if RELEASE\n"
        '    [Authorize("PosPolicy")]\n'
        "#endif\n"
        "    public Task Broadcast() => Task.CompletedTask;\n"
        "}\n"
    )
    assert facade_mod._extract_signalr_hub_methods_ast(sig_hub) == [
        ("Broadcast", ("authorize", ("PosPolicy",), ())),
    ]


_WORD_ST = st.from_regex(r"[a-z]{2,7}", fullmatch=True)
_TRPC_CHAIN_ST = st.sampled_from(
    (
        "query",
        "mutation",
        "subscription",
        "input_query",
        "input_mutation",
        "use_subscription",
    )
)


@st.composite
def _trpc_proc_specs(draw: st.DrawFn) -> list[tuple[str, str]]:
    names = draw(st.lists(_IDENT_ST, min_size=1, max_size=5, unique=True))
    return [(name, draw(_TRPC_CHAIN_ST)) for name in names]


@settings(max_examples=80, deadline=None, derandomize=True)
@given(
    proc_specs=_trpc_proc_specs(),
    group_name=_IDENT_ST,
    decoy_name=_IDENT_ST,
    router_fn=st.sampled_from(("router", "createTRPCRouter")),
    use_ts_wrapper=st.booleans(),
)
def test_property_trpc_ast_exact_extraction_and_comment_immunity(
    proc_specs: list[tuple[str, str]],
    group_name: str,
    decoy_name: str,
    router_fn: str,
    use_ts_wrapper: bool,
) -> None:
    """Property: tRPC SgRoot extractor recovers exact nested query/mutation/subscription chains while ignoring decoys."""
    lines = [
        f"// {decoy_name}: publicProcedure.query(() => 0),",
        f'const note = "{decoy_name}: publicProcedure.mutation(() => 0)";',
        f"export const appRouter = {router_fn}({{",
        f"  {group_name}: ({router_fn}({{" if use_ts_wrapper else f"  {group_name}: {router_fn}({{",
    ]
    for pname, chain_kind in proc_specs:
        body = f"() => '{decoy_name}.mutation(() => 0)'"
        if chain_kind == "query":
            expr = f"publicProcedure.query({body})"
        elif chain_kind == "mutation":
            expr = f"publicProcedure.mutation({body})"
        elif chain_kind == "subscription":
            expr = f"protectedProcedure.subscription({body})"
        elif chain_kind == "input_query":
            expr = f"publicProcedure.input(z.object({{ id: z.string() }})).query({body})"
        elif chain_kind == "input_mutation":
            expr = f"publicProcedure.input(z.string()).mutation({body})"
        else:
            expr = f"protectedProcedure.use(authMiddleware).subscription({body})"
        lines.append(f"    {pname}: {expr},")
    lines.append("  }) as unknown)," if use_ts_wrapper else "  }),")
    lines.append("} satisfies Record<string, unknown>);" if use_ts_wrapper else "});")
    extracted = _extract_trpc_file_procedures_ast("\n".join(lines), ".ts")
    assert extracted == [(p, f"{group_name}.{p}") for p, _ in proc_specs]


@st.composite
def _clap_variant_pairs(draw: st.DrawFn) -> list[tuple[str, str]]:
    """Independently generate (PascalCase, expected-kebab) subcommand pairs from lowercase words (no self-oracle)."""
    n_items = draw(st.integers(min_value=1, max_value=4))
    pairs: list[tuple[str, str]] = []
    seen_pascal: set[str] = set()
    for _ in range(n_items):
        words = draw(st.lists(_WORD_ST, min_size=2, max_size=3))
        pascal = "".join(w.capitalize() for w in words)
        if pascal in seen_pascal:
            continue
        seen_pascal.add(pascal)
        pairs.append((pascal, "-".join(words)))
    if not pairs:
        w1 = draw(_WORD_ST)
        w2 = draw(_WORD_ST)
        pairs.append((f"{w1.capitalize()}{w2.capitalize()}", f"{w1}-{w2}"))
    return pairs


@settings(max_examples=80, deadline=None, derandomize=True)
@given(
    variants=_clap_variant_pairs(),
    custom_flags=st.lists(_FLAG_ST, min_size=1, max_size=4, unique=True),
    bare_flag_words=st.tuples(_WORD_ST, _WORD_ST),
    decoy_flag=_FLAG_ST,
)
def test_property_rust_clap_ast_exact_commands_and_flags(
    variants: list[tuple[str, str]],
    custom_flags: list[str],
    bare_flag_words: tuple[str, str],
    decoy_flag: str,
) -> None:
    """Property: Rust Clap SgRoot extractor recovers exact independent kebab-case subcommands and flags."""
    bw1, bw2 = bare_flag_words
    lines = [
        f'// #[arg(long = "{decoy_flag}")] pub fake_field: bool,',
        f'const HELP: &str = r#"#[arg(long = "{decoy_flag}")] Command::new("{decoy_flag}")"#;',
        "#[derive(Debug, Subcommand)]",
        "pub enum Commands {",
    ]
    for pascal_name, _expected_kebab in variants:
        lines.append(f"    {pascal_name},")
    lines.append("}")
    lines.append("pub struct Opts {")
    for idx, flg in enumerate(custom_flags):
        lines.append(f'    #[arg(long = "{flg}", help = "desc ({decoy_flag})")]')
        lines.append(f"    pub f_{idx}: bool,")
    lines.append("    #[arg(long)]")
    lines.append(f"    pub {bw1}_{bw2}: bool,")
    lines.append("}")
    cmds, flgs = _extract_rust_clap_cli_ast("\n".join(lines))
    assert cmds == [expected_kebab for _pascal, expected_kebab in variants]
    assert flgs == [*(f"--{f}" for f in custom_flags), f"--{bw1}-{bw2}"]


@settings(max_examples=80, deadline=None, derandomize=True)
@given(
    tool_names=st.lists(_IDENT_ST, min_size=1, max_size=4, unique=True),
    resource_slugs=st.lists(_IDENT_ST, min_size=0, max_size=3, unique=True),
    prompt_names=st.lists(_IDENT_ST, min_size=0, max_size=3, unique=True),
    use_async=st.booleans(),
    use_register_verbs=st.booleans(),
    decoy=_IDENT_ST,
)
def test_property_mcp_python_and_ts_ast_parity(
    tool_names: list[str],
    resource_slugs: list[str],
    prompt_names: list[str],
    use_async: bool,
    use_register_verbs: bool,
    decoy: str,
) -> None:
    """Property: Python AST (sync/async) and TS SgRoot MCP extractors match exactly across tools, resources, and prompts."""
    resource_uris = [f"docs://{slug}" for slug in resource_slugs]
    def_kw = "async def" if use_async else "def"
    ts_tool_fn = "registerTool" if use_register_verbs else "tool"
    ts_res_fn = "registerResource" if use_register_verbs else "resource"
    ts_prompt_fn = "registerPrompt" if use_register_verbs else "prompt"

    py_lines = [
        f'# @mcp.tool(name="{decoy}")',
        f'# @mcp.resource(uri="docs://{decoy}")',
        f'# @mcp.prompt(name="{decoy}")',
        f'DOC = "@mcp.tool(name=\\"{decoy}\\") @mcp.prompt(\\"{decoy}\\")"',
    ]
    ts_lines = [
        f'// server.tool("{decoy}", () => {{}})',
        f'// server.resource("docs://{decoy}", () => {{}})',
        f'const doc = `server.prompt("{decoy}", () => {{}})`;',
    ]
    for idx, tname in enumerate(tool_names):
        py_lines.append(f'@mcp.tool(description="name=\\"{decoy}\\"", name="{tname}")')
        py_lines.append(f"{def_kw} tool_fn_{idx}(): pass")
        ts_lines.append(f'server.{ts_tool_fn}("{tname}", async () => "{decoy}");')
    for idx, ruri in enumerate(resource_uris):
        py_lines.append(f'@mcp.resource(uri="{ruri}")')
        py_lines.append(f"{def_kw} res_fn_{idx}(): pass")
        ts_lines.append(f'server.{ts_res_fn}("{ruri}", async () => "{decoy}");')
    for idx, pname in enumerate(prompt_names):
        py_lines.append(f'@mcp.prompt("{pname}")')
        py_lines.append(f"{def_kw} prompt_fn_{idx}(): pass")
        ts_lines.append(f'server.{ts_prompt_fn}("{pname}", async () => "{decoy}");')

    py_tools, py_res, py_prompts = extract_mcp_symbols_from_text(".py", "\n".join(py_lines))
    ts_tools, ts_res, ts_prompts = extract_mcp_symbols_from_text(".ts", "\n".join(ts_lines))
    assert py_tools == ts_tools == tool_names
    assert py_res == ts_res == resource_uris
    assert py_prompts == ts_prompts == prompt_names
