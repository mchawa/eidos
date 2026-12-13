"""Fast in-process QuickJS Mermaid diagram syntax validator (CMP-MERMAID-VALIDATOR).

Extracts `[mermaid]` and `[source,mermaid]` blocks from AsciiDoc specification bodies and validates
them via `mermaid.parse()` (`securityLevel: 'strict'`) inside a dedicated, lock-serialized
`quickjs-ng` worker thread backed by pinned `assets/mermaid/mermaid.min.js.gz` and a stateless
SHA-256 SQLite cache (`mermaid_validation_cache`). Degrades cleanly to a conservative pure-Python
structural validator (`structural-v1`) when `quickjs-ng` is unavailable.
"""

from __future__ import annotations

import atexit
import contextlib
import gzip
import hashlib
import json
import logging
import queue
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.spec.mermaid_syntax import (
    split_mermaid_statements,
    strip_mermaid_leading_bom_and_frontmatter,
)
from eidos.core.spec.parser import match_markdown_fence_open
from eidos.core.workspace.assets import get_mermaid_bundle_path
from eidos.core.workspace.safe_fs import safe_mkdir, safe_write_bytes

_logger = logging.getLogger(__name__)

MERMAID_BUNDLE_VERSION = "12.1.0"
MERMAID_BUNDLE_SHA256 = "21007c7d6934db06f60540ba97e84bb20a9f8d55243a7234dfc394985e7a86bc"
STRUCTURAL_FALLBACK_ENGINE_VERSION = "structural-v1"

_MERMAID_MEMORY_LIMIT_BYTES = 128 * 1024 * 1024
_MERMAID_STACK_LIMIT_BYTES = 4 * 1024 * 1024
_MERMAID_WORKER_STACK_BYTES = 8 * 1024 * 1024
_MERMAID_TIME_LIMIT_SECONDS = 5

_MERMAID_ATTR_RE = re.compile(
    r"^\[\s*(?:(mermaid)(?:[#.][A-Za-z0-9_.-]+)*(?:\s*,[^\]]*)?|(source)?\s*,\s*mermaid(?:\s*,[^\]]*)?)\s*\]$",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^(-{4,}|\.{4,})$")
_COMMENT_FENCE_RE = re.compile(r"^(/{4,})$")
_PASSTHROUGH_FENCE_RE = re.compile(r"^(\+{4,})$")
_BLOCK_META_LINE_RE = re.compile(
    r"^(?:"
    r"\.[^.\s].*"
    r"|\[\[[^\]]+\]\]"
    r"|\[[#.%][^\]]*\]"
    r"|\[(?:id|role|opts|options|title|caption|align|float|width|height|format)\s*=[^\]]*\]"
    r"|:[A-Za-z0-9_-]+:.*"
    r")$",
    re.IGNORECASE,
)

_RECOGNIZED_MERMAID_HEADERS: tuple[str, ...] = (
    "flowchart",
    "graph",
    "sequencediagram",
    "classdiagram",
    "classdiagram-v2",
    "statediagram",
    "statediagram-v2",
    "erdiagram",
    "gantt",
    "pie",
    "journey",
    "gitgraph",
    "mindmap",
    "timeline",
    "quadrantchart",
    "requirementdiagram",
    "c4context",
    "c4container",
    "c4component",
    "c4dynamic",
    "c4deployment",
    "sankey-beta",
    "xychart-beta",
    "block-beta",
    "packet-beta",
    "kanban",
    "architecture-beta",
    "radar-beta",
    "treemap-beta",
    "info",
)

_QUICKJS_DOM_SHIM = r"""
globalThis.window = globalThis;
globalThis.self = globalThis;
globalThis.addEventListener = function() {};
globalThis.removeEventListener = function() {};
globalThis.navigator = { userAgent: "eidos-quickjs" };
globalThis.location = {
  href: "http://localhost/",
  origin: "http://localhost",
  protocol: "http:",
  host: "localhost",
  hostname: "localhost",
  port: "",
  pathname: "/",
  search: "",
  hash: "",
};
globalThis.URL = function URL(input, base) {
  if (!(this instanceof globalThis.URL)) {
    throw new TypeError("Class constructor URL cannot be invoked without 'new'");
  }
  const raw = String(input);
  let baseObj = null;
  if (base !== undefined && base !== null) {
    baseObj = (base instanceof globalThis.URL) ? base : new globalThis.URL(String(base));
  }
  const trimmed = raw.trim();
  if (!trimmed && !baseObj) {
    throw new TypeError("Invalid URL");
  }
  const splitQueryHash = (s) => {
    let h = "";
    let q = "";
    const hi = s.indexOf("#");
    if (hi !== -1) {
      h = s.slice(hi);
      s = s.slice(0, hi);
    }
    const qi = s.indexOf("?");
    if (qi !== -1) {
      q = s.slice(qi);
      s = s.slice(0, qi);
    }
    return [s, q, h];
  };
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):(\/\/)?(.*)$/.exec(trimmed);
  let protocol = "";
  let host = "";
  let hostname = "";
  let port = "";
  let username = "";
  let password = "";
  let pathname = "";
  let search = "";
  let hash = "";
  let hasAuthority = false;
  if (m) {
    protocol = m[1].toLowerCase() + ":";
    const hasSlashes = Boolean(m[2]);
    const rest = m[3];
    const isSpecial =
      protocol === "http:" ||
      protocol === "https:" ||
      protocol === "ws:" ||
      protocol === "wss:" ||
      protocol === "ftp:";
    if (isSpecial && !hasSlashes) {
      if (baseObj && baseObj.protocol === protocol) {
        return new globalThis.URL(rest, baseObj);
      }
      throw new TypeError("Invalid URL");
    }
    if (hasSlashes) {
      hasAuthority = true;
      const parts = splitQueryHash(rest);
      const authAndPath = parts[0];
      search = parts[1];
      hash = parts[2];
      const slashIdx = authAndPath.indexOf("/");
      let authority = slashIdx === -1 ? authAndPath : authAndPath.slice(0, slashIdx);
      pathname = slashIdx === -1 ? "/" : authAndPath.slice(slashIdx);
      const atIdx = authority.lastIndexOf("@");
      if (atIdx !== -1) {
        const userInfo = authority.slice(0, atIdx);
        authority = authority.slice(atIdx + 1);
        const colonU = userInfo.indexOf(":");
        if (colonU !== -1) {
          username = userInfo.slice(0, colonU);
          password = userInfo.slice(colonU + 1);
        } else {
          username = userInfo;
        }
      }
      if (authority.startsWith("[")) {
        const closeB = authority.indexOf("]");
        if (closeB === -1) {
          throw new TypeError("Invalid URL");
        }
        hostname = authority.slice(0, closeB + 1).toLowerCase();
        const afterB = authority.slice(closeB + 1);
        if (afterB) {
          if (!afterB.startsWith(":")) {
            throw new TypeError("Invalid URL");
          }
          port = afterB.slice(1);
        }
      } else {
        const colonP = authority.lastIndexOf(":");
        if (colonP !== -1) {
          hostname = authority.slice(0, colonP).toLowerCase();
          port = authority.slice(colonP + 1);
        } else {
          hostname = authority.toLowerCase();
        }
        if (hostname.includes(":") || hostname.includes("[") || hostname.includes("]")) {
          throw new TypeError("Invalid URL");
        }
      }
      if (port && !/^\d+$/.test(port)) {
        throw new TypeError("Invalid URL");
      }
      if (port && Number(port) > 65535) {
        throw new TypeError("Invalid URL");
      }
      if (isSpecial && !hostname) {
        throw new TypeError("Invalid URL");
      }
      if (/[\s<>"{}|\\^`]/.test(hostname)) {
        throw new TypeError("Invalid URL");
      }
      if (
        (protocol === "http:" && port === "80") ||
        (protocol === "https:" && port === "443") ||
        (protocol === "ws:" && port === "80") ||
        (protocol === "wss:" && port === "443") ||
        (protocol === "ftp:" && port === "21")
      ) {
        port = "";
      }
      host = port ? (hostname + ":" + port) : hostname;
    } else {
      const parts = splitQueryHash(rest);
      pathname = parts[0];
      search = parts[1];
      hash = parts[2];
    }
  } else if (baseObj) {
    protocol = baseObj.protocol;
    host = baseObj.host;
    hostname = baseObj.hostname;
    port = baseObj.port;
    username = baseObj.username;
    password = baseObj.password;
    hasAuthority = baseObj.href.startsWith(protocol + "//");
    if (!hasAuthority) {
      if (trimmed.startsWith("#")) {
        pathname = baseObj.pathname;
        search = baseObj.search;
        hash = trimmed;
      } else {
        throw new TypeError("Invalid URL");
      }
    } else if (trimmed.startsWith("//")) {
      return new globalThis.URL(protocol + trimmed);
    } else {
      const parts = splitQueryHash(trimmed);
      const relPath = parts[0];
      search = parts[1];
      hash = parts[2];
      if (!relPath) {
        pathname = baseObj.pathname || "/";
        if (!search) {
          search = baseObj.search;
        }
      } else if (relPath.startsWith("/")) {
        pathname = relPath;
      } else {
        const basePath = baseObj.pathname || "/";
        const dir = basePath.slice(0, basePath.lastIndexOf("/") + 1);
        pathname = dir + relPath;
      }
    }
  } else {
    throw new TypeError("Invalid URL");
  }
  if (hasAuthority && pathname.startsWith("/")) {
    const segs = pathname.slice(1).split("/");
    const norm = [];
    for (let i = 0; i < segs.length; i++) {
      const seg = segs[i];
      const isLast = i === segs.length - 1;
      if (seg === "..") {
        if (norm.length > 0) {
          norm.pop();
        }
        if (isLast) {
          norm.push("");
        }
      } else if (seg === ".") {
        if (isLast) {
          norm.push("");
        }
      } else {
        norm.push(seg);
      }
    }
    pathname = "/" + norm.join("/");
  }
  const isOriginScheme =
    protocol === "http:" ||
    protocol === "https:" ||
    protocol === "ws:" ||
    protocol === "wss:" ||
    protocol === "ftp:";
  const origin = isOriginScheme ? (protocol + "//" + host) : "null";
  const authPrefix = (username || password)
    ? (password ? (username + ":" + password + "@") : (username + "@"))
    : "";
  const href = hasAuthority
    ? (protocol + "//" + authPrefix + host + pathname + search + hash)
    : (protocol + pathname + search + hash);
  this.protocol = protocol;
  this.host = host;
  this.hostname = hostname;
  this.port = port;
  this.username = username;
  this.password = password;
  this.pathname = pathname;
  this.search = search;
  this.hash = hash;
  this.origin = origin;
  this.href = href;
};
globalThis.URL.prototype.toString = function() { return this.href; };
globalThis.URL.prototype.toJSON = function() { return this.href; };
globalThis.URL.canParse = function(input, base) {
  try {
    new globalThis.URL(input, base);
    return true;
  } catch (_) {
    return false;
  }
};
function _mkEl(tag) {
  const attrs = {};
  const style = {};
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    nodeName: String(tag || "div").toUpperCase(),
    nodeType: 1,
    attributes: attrs,
    style,
    children: [],
    childNodes: [],
    innerHTML: "",
    textContent: "",
    className: "",
    classList: { add() {}, remove() {}, contains() { return false; }, toggle() {} },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
    appendChild(c) { el.children.push(c); el.childNodes.push(c); return c; },
    removeChild(c) { return c; },
    insertBefore(c) { el.children.push(c); el.childNodes.push(c); return c; },
    cloneNode() { return _mkEl(tag); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getElementsByTagName() { return []; },
    getElementsByClassName() { return []; },
    getBoundingClientRect() { return { x: 0, y: 0, width: 100, height: 20, top: 0, left: 0, right: 100, bottom: 20 }; },
    getBBox() { return { x: 0, y: 0, width: 100, height: 20 }; },
    getComputedTextLength() { return 50; },
    addEventListener() {},
    removeEventListener() {},
    remove() {},
  };
  return el;
}
globalThis.document = {
  nodeType: 9,
  documentElement: _mkEl("html"),
  head: _mkEl("head"),
  body: _mkEl("body"),
  implementation: { createHTMLDocument() { return globalThis.document; } },
  createElement: _mkEl,
  createElementNS(_ns, tag) { return _mkEl(tag); },
  createTextNode(t) { return { nodeType: 3, textContent: String(t || "") }; },
  createDocumentFragment() { return _mkEl("#fragment"); },
  getElementById() { return null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  getElementsByTagName() { return []; },
  addEventListener() {},
  removeEventListener() {},
};
globalThis.DOMParser = function() {
  return { parseFromString() { return globalThis.document; } };
};
globalThis.Element = function() {};
globalThis.HTMLElement = function() {};
globalThis.SVGElement = function() {};
globalThis.Node = { ELEMENT_NODE: 1, TEXT_NODE: 3, DOCUMENT_NODE: 9 };
globalThis.performance = { now() { return Date.now(); } };
globalThis.requestAnimationFrame = function() { return 0; };
globalThis.cancelAnimationFrame = function() {};
globalThis.setTimeout = function() { return 0; };
globalThis.clearTimeout = function() {};
globalThis.console = { log() {}, warn() {}, error() {}, debug() {}, info() {} };
globalThis.structuredClone = function(v) { return JSON.parse(JSON.stringify(v)); };
"""

_QUICKJS_PARSE_HARNESS = """
mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });
globalThis.__eidos_parse = function(code) {
  globalThis.__eidos_res = null;
  try {
    const p = mermaid.parse(code);
    if (p && typeof p.then === "function") {
      p.then(
        () => { globalThis.__eidos_res = JSON.stringify({ ok: true, err: "" }); },
        (e) => { globalThis.__eidos_res = JSON.stringify({ ok: false, err: String(e && e.message ? e.message : e) }); }
      );
    } else {
      globalThis.__eidos_res = JSON.stringify({ ok: Boolean(p), err: p ? "" : "mermaid.parse() returned false" });
    }
  } catch (e) {
    globalThis.__eidos_res = JSON.stringify({ ok: false, err: String(e && e.message ? e.message : e) });
  }
};
"""


@dataclass(frozen=True)
class MermaidBlock:
    """An extracted `[mermaid]` or `[source,mermaid]` AsciiDoc block."""

    code: str
    body_line: int
    header_kind: str = "mermaid"
    sha256: str = ""
    unclosed: bool = False

    def __post_init__(self) -> None:
        if not self.sha256:
            object.__setattr__(self, "sha256", hashlib.sha256(self.code.encode("utf-8")).hexdigest())


@dataclass(frozen=True)
class MermaidValidationResult:
    """Validation verdict for a single extracted Mermaid diagram block."""

    block: MermaidBlock
    is_valid: bool
    error_message: str = ""
    from_cache: bool = False


def extract_mermaid_blocks(body: str) -> list[MermaidBlock]:
    """Extract `[mermaid]` and `[source,mermaid]` AsciiDoc blocks from a spec body.

    Handles optional block attributes, variable-length matched `----` / `....` fences,
    skips `////` comment blocks, single-line `//` comments, and non-mermaid delimited listing
    or passthrough blocks, preserves empty blocks for explicit validation errors, and records
    1-based body line numbers.
    """
    if not body or "mermaid" not in body.lower():
        return []

    lines = body.splitlines()
    blocks: list[MermaidBlock] = []
    idx = 0
    total = len(lines)

    while idx < total:
        stripped = lines[idx].strip()

        # Skip AsciiDoc block comments (//// ... ////) only when closed (matches spec/parser.py)
        m_comment = _COMMENT_FENCE_RE.match(stripped)
        if m_comment:
            fence = m_comment.group(1)
            close_idx = idx + 1
            while close_idx < total and lines[close_idx].strip() != fence:
                close_idx += 1
            if close_idx < total:
                idx = close_idx + 1
                continue
            idx += 1
            continue

        # Skip single-line AsciiDoc comments
        if stripped.startswith("//"):
            idx += 1
            continue

        # Skip Markdown fenced code blocks (``` / ~~~) via canonical parser primitive
        md_fence = match_markdown_fence_open(lines[idx])
        if md_fence is not None:
            md_ch, md_len, _info = md_fence
            close_idx = idx + 1
            while close_idx < total:
                s_ln = lines[close_idx].strip()
                if len(s_ln) >= md_len and s_ln == md_ch * len(s_ln):
                    break
                close_idx += 1
            if close_idx < total:
                idx = close_idx + 1
                continue
            idx += 1
            continue

        # Skip non-mermaid delimited listing/literal/passthrough blocks so embedded examples aren't parsed
        m_other_fence = _FENCE_RE.match(stripped) or _PASSTHROUGH_FENCE_RE.match(stripped)
        if m_other_fence:
            fence = m_other_fence.group(1)
            close_idx = idx + 1
            while close_idx < total and lines[close_idx].strip() != fence:
                close_idx += 1
            if close_idx < total:
                idx = close_idx + 1
                continue
            idx += 1
            continue

        m_attr = _MERMAID_ATTR_RE.match(stripped)
        if not m_attr:
            idx += 1
            continue

        header_kind = "mermaid" if m_attr.group(1) else "source,mermaid"
        attr_line_1based = idx + 1
        scan = idx + 1
        # Allow optional AsciiDoc block title (`.Title`), comments (`//` or closed `////...////`), or block metadata lines before opening fence
        while scan < total:
            s_scan = lines[scan].strip()
            if len(s_scan) >= 4 and s_scan == "/" * len(s_scan):
                delim = s_scan
                close_c = scan + 1
                while close_c < total and lines[close_c].strip() != delim:
                    close_c += 1
                if close_c < total:
                    scan = close_c + 1
                    continue
                break
            if s_scan.startswith("//") or _BLOCK_META_LINE_RE.match(s_scan):
                scan += 1
                continue
            break
        if scan >= total:
            idx += 1
            continue

        m_open = _FENCE_RE.match(lines[scan].strip())
        if not m_open:
            idx += 1
            continue

        fence = m_open.group(1)
        content_start = scan + 1
        content_end = content_start
        closed = False
        while content_end < total:
            if lines[content_end].strip() == fence:
                closed = True
                break
            content_end += 1

        raw_code = "\n".join(lines[content_start:content_end])
        blocks.append(
            MermaidBlock(
                code=raw_code,
                body_line=content_start + 1 if closed or content_start < total else attr_line_1based,
                header_kind=header_kind,
                unclosed=not closed,
            )
        )
        idx = content_end + 1 if closed else total

    return blocks


def resolve_adoc_line_offset(file_path: Path | None, body_line: int) -> int:
    """Lazily resolve a 1-based body line number to its 1-based line number in ``file_path``.

    Called only when a Mermaid validation failure occurs so valid documents incur zero extra disk I/O.
    """
    if file_path is None:
        return body_line
    try:
        raw_text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return body_line

    from eidos.core.spec.parser import split_frontmatter_and_body

    raw_yaml, body = split_frontmatter_and_body(raw_text)
    if raw_yaml is None:
        return body_line

    prefix = raw_text[: len(raw_text) - len(body)]
    return len(prefix.splitlines()) + body_line


def _is_quickjs_available() -> bool:
    try:
        import quickjs  # noqa: F401

        return True
    except ImportError:
        return False


def _bundle_digest_hex() -> str:
    try:
        bundle_path = get_mermaid_bundle_path()
        return hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    except OSError:
        return MERMAID_BUNDLE_SHA256


def get_mermaid_engine_version() -> str:
    """Return the canonical cache key version for the active Mermaid validation backend."""
    if not _is_quickjs_available():
        return STRUCTURAL_FALLBACK_ENGINE_VERSION
    shim_digest = hashlib.sha256((_QUICKJS_DOM_SHIM + "\n" + _QUICKJS_PARSE_HARNESS).encode("utf-8")).hexdigest()[:8]
    return f"quickjs-mermaid-{MERMAID_BUNDLE_VERSION}-{_bundle_digest_hex()[:12]}-{shim_digest}"


def _normalize_js_directive_json(raw_payload: str) -> str:
    """Convert JS-style single-quoted / unquoted-key Mermaid directives into strict JSON."""
    out: list[str] = []
    i = 0
    n = len(raw_payload)
    after_obj_delim = False
    while i < n:
        ch = raw_payload[i]
        if ch == '"':
            after_obj_delim = False
            out.append(ch)
            i += 1
            while i < n:
                c = raw_payload[i]
                if c == "\\" and i + 1 < n:
                    out.append(raw_payload[i : i + 2])
                    i += 2
                elif c == '"':
                    out.append(c)
                    i += 1
                    break
                else:
                    out.append(c)
                    i += 1
        elif ch == "'":
            after_obj_delim = False
            out.append('"')
            i += 1
            while i < n:
                c = raw_payload[i]
                if c == "\\" and i + 1 < n:
                    nxt = raw_payload[i + 1]
                    if nxt == "'":
                        out.append("'")
                    else:
                        out.append(raw_payload[i : i + 2])
                    i += 2
                elif c == '"':
                    out.append('\\"')
                    i += 1
                elif c == "'":
                    out.append('"')
                    i += 1
                    break
                else:
                    out.append(c)
                    i += 1
        elif ch == ",":
            j = i + 1
            while j < n and raw_payload[j].isspace():
                j += 1
            if j < n and raw_payload[j] in ("}", "]"):
                i += 1
                continue
            out.append(ch)
            after_obj_delim = True
            i += 1
        elif ch == "{":
            out.append(ch)
            after_obj_delim = True
            i += 1
        elif ch.isspace():
            out.append(ch)
            i += 1
        elif after_obj_delim and (ch.isalpha() or ch in ("_", "$")):
            j = i + 1
            while j < n and (raw_payload[j].isalnum() or raw_payload[j] in ("_", "$")):
                j += 1
            k = j
            while k < n and raw_payload[k].isspace():
                k += 1
            ident = raw_payload[i:j]
            if k < n and raw_payload[k] == ":":
                out.append(f'"{ident}"')
            else:
                out.append(ident)
            after_obj_delim = False
            i = j
        else:
            after_obj_delim = False
            out.append(ch)
            i += 1
    return "".join(out)


def _validate_mermaid_structural(code: str) -> tuple[bool, str]:
    """Conservative pure-Python structural Mermaid fallback when `quickjs-ng` is unavailable."""
    if not (code or "").strip().lstrip("\ufeff"):
        return False, "Mermaid diagram block is empty."

    stripped = strip_mermaid_leading_bom_and_frontmatter(code)
    if not stripped:
        return False, "Mermaid diagram block contains no diagram declaration."

    # Validate any %%{...}%% JSON / JS-object init directives
    for m_dir in re.finditer(r"%%(\{[\s\S]*?\})%%", stripped):
        raw_dir = m_dir.group(1).strip()
        payload = re.sub(r"^\{\s*init\s*:", '{"init":', raw_dir)
        try:
            json.loads(payload)
        except json.JSONDecodeError as exc:
            try:
                parsed_dir = json.loads(_normalize_js_directive_json(raw_dir))
                if not isinstance(parsed_dir, dict):
                    return False, f"Invalid Mermaid directive JSON: {exc.msg}"
            except json.JSONDecodeError:
                return False, f"Invalid Mermaid directive JSON: {exc.msg}"

    # Remove closed directives and reject unclosed %%{ directives
    cleaned_no_dir = re.sub(r"%%\{[\s\S]*?\}%%", "", stripped)
    if "%%{" in cleaned_no_dir:
        return False, "Unclosed Mermaid directive '%%{'."

    header = ""
    effective_lines: list[str] = []
    for raw_line in cleaned_no_dir.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("%%"):
            continue
        effective_lines.append(line)
        if not header:
            header = line.split()[0].lower()

    if not header:
        return False, "Mermaid diagram block contains no diagram declaration."
    if header not in _RECOGNIZED_MERMAID_HEADERS:
        return False, f"Unrecognized Mermaid diagram header '{header}'."

    # Check balanced double quotes across multiline labels (Mermaid does not backslash-escape '"'),
    # breaking on unquoted %% comments even on the closing line of a multiline label, and collect
    # only unquoted segments for block-nesting analysis so 'end'/'subgraph' inside labels are ignored.
    in_quote = False
    unquoted_lines: list[str] = []
    for line in effective_lines:
        unquoted_chars: list[str] = []
        n_line = len(line)
        i_ch = 0
        while i_ch < n_line:
            ch = line[i_ch]
            if not in_quote and ch == "%" and i_ch + 1 < n_line and line[i_ch + 1] == "%":
                break
            if ch == '"':
                in_quote = not in_quote
                unquoted_chars.append(ch)
            elif not in_quote:
                unquoted_chars.append(ch)
            i_ch += 1
        unquoted_lines.append("".join(unquoted_chars))
    if in_quote:
        return False, "Unclosed double quote in Mermaid diagram."

    # Check block nesting balance (`subgraph` / sequence blocks vs `end`) across ';'-separated statements
    if header in ("flowchart", "graph", "sequencediagram"):
        open_blocks = 0
        for line_no_comment in unquoted_lines[1:]:
            stripped_line = line_no_comment.strip()
            if not stripped_line:
                continue
            for stmt in split_mermaid_statements(stripped_line):
                stmt_s = stmt.strip()
                if not stmt_s:
                    continue
                first_tok = stmt_s.split()[0].lower()
                if (header in ("flowchart", "graph") and first_tok == "subgraph") or (
                    header == "sequencediagram"
                    and first_tok in ("alt", "opt", "loop", "par", "critical", "break", "rect", "box")
                ):
                    open_blocks += 1
                elif stmt_s.lower() == "end":
                    if open_blocks == 0:
                        return False, "Unexpected 'end' without matching opening block."
                    open_blocks -= 1
        if open_blocks > 0:
            return False, f"Unclosed Mermaid block: missing {open_blocks} 'end' terminator(s)."

    return True, ""


class _QuickJSMermaidWorker:
    """Dedicated single-thread QuickJS worker ensuring thread-safe serialized `mermaid.parse()` execution."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        self._cache_dir = cache_dir
        self._req_q: queue.Queue[tuple[str | None, queue.Queue[tuple[bool, str]]]] = queue.Queue()
        self._call_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._init_error: BaseException | None = None
        self._closed = False
        self._thread = self._spawn_thread()
        self._ready_event.wait()
        if self._init_error is not None:
            raise RuntimeError(f"Failed to initialize QuickJS Mermaid worker: {self._init_error}") from self._init_error

    def _spawn_thread(self) -> threading.Thread:
        prev_stack: int | None = None
        with contextlib.suppress(RuntimeError, ValueError):
            prev_stack = threading.stack_size(_MERMAID_WORKER_STACK_BYTES)
        try:
            t = threading.Thread(target=self._run, name="eidos-quickjs-mermaid", daemon=True)
            t.start()
            return t
        finally:
            if prev_stack is not None:
                with contextlib.suppress(RuntimeError, ValueError):
                    threading.stack_size(prev_stack)

    def _load_or_compile_mermaid(self, ctx: Any) -> None:
        bundle_path = get_mermaid_bundle_path()
        gz_bytes = bundle_path.read_bytes()
        digest12 = hashlib.sha256(gz_bytes).hexdigest()[:12]
        bc_path = (self._cache_dir / f"mermaid_parser.{digest12}.qjsbc") if self._cache_dir else None

        if bc_path is not None and not bc_path.parent.is_symlink() and not bc_path.is_symlink() and bc_path.is_file():
            try:
                ctx.eval_bytecode(bc_path.read_bytes())
                return
            except Exception as exc:
                _logger.debug("Discarding unreadable QuickJS bytecode cache %s: %s", bc_path, exc)
                with contextlib.suppress(OSError):
                    bc_path.unlink(missing_ok=True)

        js_source = gzip.decompress(gz_bytes).decode("utf-8")
        bytecode = ctx.compile(js_source)
        ctx.eval_bytecode(bytecode)

        if bc_path is not None:
            try:
                safe_mkdir(bc_path.parent, root=bc_path.parent.parent)
                safe_write_bytes(bc_path, bytecode, root=bc_path.parent)
            except (OSError, ValueError):
                pass

    def _run(self) -> None:
        try:
            import quickjs

            ctx = quickjs.Context()
            ctx.set_memory_limit(_MERMAID_MEMORY_LIMIT_BYTES)
            ctx.set_max_stack_size(_MERMAID_STACK_LIMIT_BYTES)
            ctx.set_time_limit(_MERMAID_TIME_LIMIT_SECONDS)
            ctx.eval(_QUICKJS_DOM_SHIM)
            self._load_or_compile_mermaid(ctx)
            ctx.eval(_QUICKJS_PARSE_HARNESS)
        except BaseException as exc:  # pragma: no cover - defensive boot failure
            self._init_error = exc
            self._ready_event.set()
            return

        self._ready_event.set()

        while True:
            code, reply_q = self._req_q.get()
            if code is None:
                reply_q.put((True, ""))
                break
            try:
                ctx.set_time_limit(_MERMAID_TIME_LIMIT_SECONDS)
                ctx.set("__eidos_code", code)
                ctx.eval("__eidos_parse(__eidos_code)")
                while ctx.execute_pending_job():
                    pass
                raw_res = ctx.get("__eidos_res")
                if not raw_res:
                    reply_q.put((False, "Mermaid parser returned no result."))
                else:
                    parsed = json.loads(str(raw_res))
                    reply_q.put((bool(parsed.get("ok")), str(parsed.get("err") or "")))
            except Exception as exc:
                reply_q.put((False, f"Mermaid QuickJS evaluation error: {exc}"))

    def parse(self, code: str) -> tuple[bool, str]:
        with self._call_lock:
            if self._closed:
                raise RuntimeError("QuickJS Mermaid worker is closed.")
            reply_q: queue.Queue[tuple[bool, str]] = queue.Queue(maxsize=1)
            self._req_q.put((code, reply_q))
            return reply_q.get()

    def close(self) -> None:
        with self._call_lock:
            if self._closed:
                return
            self._closed = True
            reply_q: queue.Queue[tuple[bool, str]] = queue.Queue(maxsize=1)
            self._req_q.put((None, reply_q))
            with contextlib.suppress(queue.Empty):
                reply_q.get(timeout=2.0)


_WORKER_LOCK = threading.Lock()
_WORKER_INSTANCE: _QuickJSMermaidWorker | None = None


def _get_quickjs_worker(cache_dir: Path | None = None) -> _QuickJSMermaidWorker:
    global _WORKER_INSTANCE
    with _WORKER_LOCK:
        if _WORKER_INSTANCE is None or _WORKER_INSTANCE._closed:
            _WORKER_INSTANCE = _QuickJSMermaidWorker(cache_dir=cache_dir)
        return _WORKER_INSTANCE


def _shutdown_quickjs_worker() -> None:
    global _WORKER_INSTANCE
    with _WORKER_LOCK:
        if _WORKER_INSTANCE is not None:
            _WORKER_INSTANCE.close()
            _WORKER_INSTANCE = None


atexit.register(_shutdown_quickjs_worker)


def validate_mermaid_diagram(code: str, *, cache_dir: Path | None = None) -> tuple[bool, str]:
    """Validate a single Mermaid diagram string using QuickJS `mermaid.parse()` or the structural fallback."""
    if not code or not code.strip():
        return False, "Mermaid diagram block is empty."
    if not _is_quickjs_available():
        return _validate_mermaid_structural(code)
    worker = _get_quickjs_worker(cache_dir=cache_dir)
    return worker.parse(code)


def validate_mermaid_blocks(
    blocks: Sequence[MermaidBlock],
    *,
    db_path: Path | None = None,
    cache_dir: Path | None = None,
    preloaded_cache: dict[str, tuple[bool, str]] | None = None,
) -> tuple[list[MermaidValidationResult], list[tuple[str, str, int, str]]]:
    """Validate a batch of extracted Mermaid blocks with SHA-256 SQLite cache hydration and deduplication.

    Never imports `quickjs` or boots the QuickJS VM when all blocks are empty, unclosed, or hit
    `mermaid_validation_cache`. Returns `(results, new_cache_rows)` where `new_cache_rows` contains
    `(diagram_sha256, engine_version, is_valid_int, error_message)` tuples for newly evaluated blocks.
    """
    if not blocks:
        return [], []

    engine_version = get_mermaid_engine_version()
    cache_map: dict[str, tuple[bool, str]]
    managed_db = db_path is not None and preloaded_cache is None
    if preloaded_cache is not None:
        cache_map = dict(preloaded_cache)
    elif db_path is not None:
        from eidos.core.index.graph.storage import load_mermaid_validation_cache

        cache_map = load_mermaid_validation_cache(db_path, engine_version)
    else:
        cache_map = {}

    effective_cache_dir = cache_dir if cache_dir is not None else (db_path.parent if db_path is not None else None)
    new_rows: list[tuple[str, str, int, str]] = []
    evaluated_now: dict[str, tuple[bool, str]] = {}
    results: list[MermaidValidationResult] = []

    for blk in blocks:
        if blk.unclosed:
            results.append(
                MermaidValidationResult(
                    block=blk,
                    is_valid=False,
                    error_message="Unclosed AsciiDoc Mermaid block fence.",
                    from_cache=False,
                )
            )
            continue
        if not blk.code.strip():
            results.append(
                MermaidValidationResult(
                    block=blk,
                    is_valid=False,
                    error_message="Mermaid diagram block is empty.",
                    from_cache=False,
                )
            )
            continue

        cached = cache_map.get(blk.sha256)
        if cached is not None:
            results.append(
                MermaidValidationResult(
                    block=blk,
                    is_valid=cached[0],
                    error_message=cached[1],
                    from_cache=True,
                )
            )
            continue

        already = evaluated_now.get(blk.sha256)
        if already is not None:
            results.append(
                MermaidValidationResult(
                    block=blk,
                    is_valid=already[0],
                    error_message=already[1],
                    from_cache=False,
                )
            )
            continue

        ok, err_msg = validate_mermaid_diagram(blk.code, cache_dir=effective_cache_dir)
        evaluated_now[blk.sha256] = (ok, err_msg)
        new_rows.append((blk.sha256, engine_version, 1 if ok else 0, err_msg))
        results.append(
            MermaidValidationResult(
                block=blk,
                is_valid=ok,
                error_message=err_msg,
                from_cache=False,
            )
        )

    if managed_db and db_path is not None and new_rows:
        from eidos.core.index.graph.storage import save_mermaid_validation_cache

        save_mermaid_validation_cache(db_path, new_rows)

    return results, new_rows
