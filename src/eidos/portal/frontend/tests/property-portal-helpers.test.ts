import { describe, expect, test } from "vitest";
import fc from "fast-check";
import {
  extractMarkdownOutline,
  renderMarkdown,
  renderMarkdownCached,
  slugify,
} from "@/lib/markdown";
import {
  SPEC_CATEGORIES,
  buildCatalogHierarchy,
  buildCollapsedAllMap,
  buildExpandedAllMap,
  findMatchingSpecs,
  flattenOrderedSpecs,
} from "@/components/views/catalog/catalogTree";
import {
  buildEntityLabelIndex,
  extractHeadingSearchText,
  formatCommandCategory,
  formatContainerType,
  formatDeltaKind,
  formatDisplayTitle,
  formatFlowType,
  formatHumanProse,
  formatMemoryCategory,
  formatMemoryFreshness,
  formatMemoryFreshnessReason,
  formatMemoryScopePath,
  formatMutationOperation,
  formatProtocol,
  formatSeverity,
  formatSpecType,
  formatStatus,
  formatTabLabel,
  hasRealTestBinding,
  humanizeInvariantTitle,
  humanizeToken,
  humanizeTokenPath,
  isArchivedSpecItem,
  looksLikeRawEntityId,
  resolveEntityTitle,
  resolvePrecomputedTitle,
} from "@/lib/presentation";
import {
  flattenDesignTokenTree,
  formatDesignTokenValue,
  formatSlotValue,
  normalizeNamedItem,
  parseSpacingPx,
} from "@/components/views/design/designHelpers";
import type { PortalData, SpecItem } from "@/types";

const NUM_RUNS = 150;

function opts(seed: number) {
  return { seed, numRuns: NUM_RUNS } as const;
}

function parseHtmlToFragment(html: string): HTMLElement {
  const tpl = document.createElement("template");
  tpl.innerHTML = html;
  const root = document.createElement("div");
  root.append(tpl.content);
  return root;
}

function normalizeUriForSecurityCheck(raw: string): string {
  return raw.replace(/[\u0000-\u0020]+/g, "").toLowerCase();
}

const SAFE_WORD_ARB = fc.stringMatching(/^[a-z][a-z0-9]{1,9}$/);
const NON_EIDOS_SEG_ARB = fc.stringMatching(/^[a-z][a-z0-9_-]{1,10}$/).filter((s) => s !== "eidos");
const TOKEN_KEY_ARB = fc.stringMatching(/^[a-z][a-z0-9_-]{0,8}$/);

const FORBIDDEN_TAGS_SELECTOR = [
  "script",
  "iframe",
  "frame",
  "frameset",
  "object",
  "embed",
  "style",
  "link",
  "meta",
  "form",
  "input",
  "svg",
  "math",
  "base",
].join(", ");

const URI_ATTRS = ["href", "src", "action", "formaction", "data", "xlink:href"] as const;

describe("Tier 3 fast-check PBT: src/lib/markdown.ts", () => {
  test("renderMarkdown security ban: adversarial HTML/Markdown injections never emit forbidden tags, event handlers, or dangerous URI schemes", async () => {
    type PayloadCategory = "forbiddenTag" | "eventHandler" | "jsUri" | "vbsUri" | "dataHtmlUri";
    interface AdversarialPayload {
      category: PayloadCategory;
      snippet: string;
    }

    const payloadArb: fc.Arbitrary<AdversarialPayload> = fc.oneof(
      fc
        .constantFrom(
          `<script>alert("xss")</script>`,
          `<script src="https://evil.invalid/x.js"></script>`,
          `<iframe src="https://evil.invalid/frame"></iframe>`,
          `<iframe srcdoc="<script>alert(1)</script>"></iframe>`,
          `<object data="https://evil.invalid/obj.swf"></object>`,
          `<embed src="https://evil.invalid/emb.swf">`,
          `<svg onload="alert(1)"><script>alert(1)</script></svg>`,
          `<math><mtext><script>alert(1)</script></mtext></math>`,
          `<style>body{background:url(javascript:alert(1))}</style>`,
          `<link rel="stylesheet" href="https://evil.invalid/x.css">`,
          `<meta http-equiv="refresh" content="0;url=javascript:alert(1)">`,
          `<base href="https://evil.invalid/">`,
          `<form action="javascript:alert(1)"><input onfocus="alert(1)"><button onclick="alert(1)">Submit</button></form>`,
        )
        .map((snippet) => ({ category: "forbiddenTag" as const, snippet })),
      fc
        .constantFrom(
          `<img src="x" onerror="alert(1)">`,
          `<img src="x" srcset="https://evil.invalid/a.png 2x" onerror=alert(1)>`,
          `<a href="#safe" onclick="alert(1)" onmouseover="alert(2)">click</a>`,
          `<div onpointerenter="alert(1)" style="color:red">box</div>`,
          `<details open ontoggle="alert(1)"><summary>s</summary></details>`,
        )
        .map((snippet) => ({ category: "eventHandler" as const, snippet })),
      fc
        .constantFrom(
          `[click](javascript:alert(1))`,
          `[click](JaVaScRiPt:alert(1))`,
          `[click](   javascript:alert(1))`,
          `[click](<javascript:alert(1)>)`,
          `[click](java&#x09;script:alert(1))`,
          `[click](&#x6a;avascript:alert(1))`,
          `[click](&#106;avascript:alert(1))`,
          `<javascript:alert(1)>`,
          `![alt](javascript:alert(1))`,
          `<a href="javascript:alert(1)">raw-js</a>`,
        )
        .map((snippet) => ({ category: "jsUri" as const, snippet })),
      fc
        .constantFrom(
          `[click](vbscript:msgbox(1))`,
          `[click](VbScRiPt:msgbox(1))`,
          `![alt](vbscript:msgbox(1))`,
          `<a href="vbscript:msgbox(1)">raw-vbs</a>`,
        )
        .map((snippet) => ({ category: "vbsUri" as const, snippet })),
      fc
        .constantFrom(
          `[click](data:text/html,<script>alert(1)</script>)`,
          `[click](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)`,
          `![alt](data:text/html,<svg onload=alert(1)>)`,
          `<a href="data:text/html,<script>alert(1)</script>">raw-data</a>`,
        )
        .map((snippet) => ({ category: "dataHtmlUri" as const, snippet })),
    );

    const contextArb = fc.constantFrom<"para" | "heading" | "alert" | "quote" | "list" | "table">(
      "para",
      "heading",
      "alert",
      "quote",
      "list",
      "table",
    );

    const seenCategories = new Set<PayloadCategory>();

    await fc.assert(
      fc.asyncProperty(
        fc.array(fc.tuple(payloadArb, contextArb), { minLength: 2, maxLength: 6 }),
        SAFE_WORD_ARB,
        SAFE_WORD_ARB,
        async (items, safeBold, safeCode) => {
          const blocks: string[] = [
            `# Security Probe ${safeBold}`,
            "",
            `Safe **${safeBold}** and [Safe Link](https://example.invalid/${safeBold}) and \`${safeCode}\`.`,
            "",
            "```ts",
            `const ${safeCode} = 1;`,
            "```",
            "",
          ];

          for (const [payload, ctx] of items) {
            seenCategories.add(payload.category);
            switch (ctx) {
              case "para":
                blocks.push(`Probe ${payload.snippet} tail`, "");
                break;
              case "heading":
                blocks.push(`## Section ${payload.snippet}`, "");
                break;
              case "alert":
                blocks.push(`> [!NOTE]`, `> ${payload.snippet}`, "");
                break;
              case "quote":
                blocks.push(`> ${payload.snippet}`, "");
                break;
              case "list":
                blocks.push(`- ${payload.snippet}`, "");
                break;
              case "table":
                blocks.push(`| Col | Val |`, `| --- | --- |`, `| ${payload.snippet.replaceAll("|", " ")} | ok |`, "");
                break;
            }
          }

          const rendered = await renderMarkdown(blocks.join("\n"));
          const root = parseHtmlToFragment(rendered.html);

          // Negative security ban: zero forbidden tags
          expect(root.querySelectorAll(FORBIDDEN_TAGS_SELECTOR).length).toBe(0);

          // Any <button> must strictly be the portal's own code-block copy button
          for (const btn of Array.from(root.querySelectorAll("button"))) {
            expect(btn.classList.contains("md-copy-btn")).toBe(true);
            expect(btn.closest(".md-code-bar")).not.toBeNull();
          }

          // Zero on* event handlers, zero style/srcset, zero executable URI schemes
          for (const el of Array.from(root.querySelectorAll("*"))) {
            for (const attr of Array.from(el.attributes)) {
              const name = attr.name.toLowerCase();
              expect(name).not.toMatch(/^on/);
              expect(name).not.toBe("style");
              expect(name).not.toBe("srcset");

              if ((URI_ATTRS as readonly string[]).includes(name)) {
                const norm = normalizeUriForSecurityCheck(attr.value);
                expect(norm.startsWith("javascript:")).toBe(false);
                expect(norm.startsWith("vbscript:")).toBe(false);
                expect(norm.startsWith("data:text/html")).toBe(false);

                // Ground against WHATWG URL parser (exact browser scheme resolution)
                try {
                  const resolved = new URL(attr.value, "https://portal.invalid/base/");
                  expect(resolved.protocol).not.toBe("javascript:");
                  expect(resolved.protocol).not.toBe("vbscript:");
                  if (resolved.protocol === "data:") {
                    expect(resolved.href.toLowerCase().startsWith("data:text/html")).toBe(false);
                  }
                } catch {
                  // Unparseable URLs are non-executable
                }
              }
            }
          }

          // Non-vacuous positive checks: safe Markdown still renders cleanly
          const strongTexts = Array.from(root.querySelectorAll("strong")).map((n) => n.textContent);
          expect(strongTexts).toContain(safeBold);

          const safeAnchor = root.querySelector<HTMLAnchorElement>(
            `a[href="https://example.invalid/${safeBold}"]`,
          );
          expect(safeAnchor).not.toBeNull();
          expect(safeAnchor?.getAttribute("target")).toBe("_blank");
          expect(safeAnchor?.getAttribute("rel")).toBe("noopener noreferrer");
          expect(safeAnchor?.classList.contains("md-external-link")).toBe(true);
        },
      ),
      opts(20260501),
    );

    expect(seenCategories).toEqual(
      new Set<PayloadCategory>(["forbiddenTag", "eventHandler", "jsUri", "vbsUri", "dataHtmlUri"]),
    );
  });

  test("renderMarkdown heading outline bijection: unique spec- IDs match rendered H2/H3 DOM elements 1-to-1 while excluding H1, H4, empty, and fenced headings", async () => {
    interface HeadingSpec {
      level: 2 | 3;
      rawMarkdown: string;
      expectedPlain: string;
      kind: "pool" | "words" | "inlineCode" | "punctOnly";
    }

    const headingSpecArb: fc.Arbitrary<HeadingSpec> = fc.oneof(
      {
        weight: 4,
        arbitrary: fc
          .tuple(
            fc.constantFrom<2 | 3>(2, 3),
            fc.constantFrom("Overview", "Overview 2", "API Contract", "Edge Cases", "Architecture"),
          )
          .map(([level, text]) => ({
            level,
            rawMarkdown: text,
            expectedPlain: text,
            kind: "pool" as const,
          })),
      },
      {
        weight: 3,
        arbitrary: fc
          .tuple(fc.constantFrom<2 | 3>(2, 3), SAFE_WORD_ARB, SAFE_WORD_ARB)
          .map(([level, a, b]) => ({
            level,
            rawMarkdown: `${a} ${b}`,
            expectedPlain: `${a} ${b}`,
            kind: "words" as const,
          })),
      },
      {
        weight: 2,
        arbitrary: fc
          .tuple(fc.constantFrom<2 | 3>(2, 3), SAFE_WORD_ARB, SAFE_WORD_ARB)
          .map(([level, a, b]) => ({
            level,
            rawMarkdown: `**${a}** \`${b}\``,
            expectedPlain: `${a} ${b}`,
            kind: "inlineCode" as const,
          })),
      },
      {
        weight: 1,
        arbitrary: fc
          .tuple(fc.constantFrom<2 | 3>(2, 3), fc.constantFrom("!!!", "???", "@@@"))
          .map(([level, sym]) => ({
            level,
            rawMarkdown: sym,
            expectedPlain: sym,
            kind: "punctOnly" as const,
          })),
      },
    );

    let sawDuplicateSuffix = false;
    let sawPunctFallback = false;
    let sawH1Title = false;
    let sawFencedExclusion = false;

    await fc.assert(
      fc.asyncProperty(
        fc.boolean(),
        fc.option(SAFE_WORD_ARB, { nil: undefined }),
        fc.array(headingSpecArb, { minLength: 1, maxLength: 10 }),
        fc.boolean(),
        fc.boolean(),
        fc.boolean(),
        async (withFrontmatter, h1Word, headings, includeH4, includeFenced, includeEmptyHeading) => {
          const lines: string[] = [];
          if (withFrontmatter) {
            lines.push("---", "id: CAP-DEMO-OUTLINE", "title: Demo", "---", "");
          }
          const h1Title = h1Word ? `Document Title ${h1Word}` : undefined;
          if (h1Title) {
            sawH1Title = true;
            lines.push(`# ${h1Title}`, "");
          }
          if (includeEmptyHeading) {
            lines.push("##   ", "");
          }
          for (const h of headings) {
            lines.push(`${"#".repeat(h.level)} ${h.rawMarkdown}`, "", "Body paragraph.", "");
          }
          if (includeH4) {
            lines.push("#### Deep H4 Excluded", "", "Deep text.", "");
          }
          if (includeFenced) {
            sawFencedExclusion = true;
            lines.push(
              "```markdown",
              "## Fenced Fake Heading",
              "### Fenced Fake Subheading",
              "```",
              "",
            );
          }

          const doc = lines.join("\n");
          const rendered = await renderMarkdown(doc);
          const outlineFromHelper = await extractMarkdownOutline(doc);
          const cached = await renderMarkdownCached(doc);

          expect(outlineFromHelper).toEqual(rendered.outline);
          expect(cached.outline).toEqual(rendered.outline);
          expect(rendered.title).toBe(h1Title);

          // Exact cardinality & order match
          expect(rendered.outline.length).toBe(headings.length);

          const ids = rendered.outline.map((item) => item.id);
          expect(new Set(ids).size).toBe(ids.length);

          const root = parseHtmlToFragment(rendered.html);
          for (let i = 0; i < headings.length; i += 1) {
            const item = rendered.outline[i];
            const expected = headings[i];
            expect(item.id.startsWith("spec-")).toBe(true);
            expect(item.id).toMatch(/^spec-[a-z0-9_-]+$/);
            expect(item.level).toBe(expected.level);
            expect(item.text).toBe(expected.expectedPlain);
            expect(rendered.html).toContain(`id="${item.id}"`);

            if (/-2$/.test(item.id)) sawDuplicateSuffix = true;
            if (item.id === "spec-section" || item.id.startsWith("spec-section-")) {
              sawPunctFallback = true;
            }

            const headingEl = root.querySelector(`[id="${item.id}"]`);
            expect(headingEl).not.toBeNull();
            expect(headingEl?.tagName).toBe(`H${item.level}`);
            expect(headingEl?.classList.contains("spec-heading")).toBe(true);

            const anchor = headingEl?.querySelector<HTMLAnchorElement>("a.heading-anchor-link");
            expect(anchor).not.toBeNull();
            expect(anchor?.getAttribute("href")).toBe(`#${item.id}`);
          }

          // Reverse bijection: every non-empty rendered H2/H3 in DOM is accounted for in outline
          const domH2H3Ids = Array.from(root.querySelectorAll<HTMLElement>("h2, h3"))
            .filter((el) => {
              const clone = el.cloneNode(true) as HTMLElement;
              clone.querySelector("a.heading-anchor-link")?.remove();
              return (clone.textContent || "").trim().length > 0;
            })
            .map((el) => el.id);
          expect(domH2H3Ids).toEqual(ids);

          // Negative checks: H1, H4, and fenced-code headings never leak into outline
          for (const item of rendered.outline) {
            expect(item.text).not.toContain("Fenced Fake");
            expect(item.text).not.toBe("Deep H4 Excluded");
            if (h1Title) {
              expect(item.text).not.toBe(h1Title);
            }
          }
        },
      ),
      opts(20260502),
    );

    expect(sawDuplicateSuffix).toBe(true);
    expect(sawPunctFallback).toBe(true);
    expect(sawH1Title).toBe(true);
    expect(sawFencedExclusion).toBe(true);
  });

  test("renderMarkdown HTML comment isolation: strips comments outside code while preserving comments inside inline, fenced, tilde, and indented code", async () => {
    const markerArb = fc.stringMatching(/^[A-Z0-9]{4,10}$/);

    await fc.assert(
      fc.asyncProperty(
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        markerArb,
        fc.boolean(),
        async (
          sLine,
          sInline,
          sMulti,
          sSame,
          kInline1,
          kInline2,
          kFence,
          kTilde,
          kIndent,
          kSame,
          visible,
          commentFirstOnSameLine,
        ) => {
          const secLine = `SECRET_LINE_${sLine}`;
          const secInline = `SECRET_INLINE_${sInline}`;
          const secMulti = `SECRET_MULTI_${sMulti}`;
          const secSame = `SECRET_SAME_${sSame}`;

          const keepInline1 = `KEEP_INLINE1_${kInline1}`;
          const keepInline2 = `KEEP_INLINE2_${kInline2}`;
          const keepFence = `KEEP_FENCE_${kFence}`;
          const keepTilde = `KEEP_TILDE_${kTilde}`;
          const keepIndent = `KEEP_INDENT_${kIndent}`;
          const keepSame = `KEEP_SAME_${kSame}`;
          const visibleTok = `VISIBLE_PROSE_${visible}`;

          const sameLine = commentFirstOnSameLine
            ? `Prefix <!-- ${secSame} --> middle \`<!-- ${keepSame} -->\` suffix.`
            : `Prefix \`<!-- ${keepSame} -->\` middle <!-- ${secSame} --> suffix.`;

          const md = [
            `Visible paragraph ${visibleTok}.`,
            "",
            `<!-- ${secLine} -->`,
            "",
            `Inline hidden <!-- ${secInline} --> still ${visibleTok}.`,
            "",
            "<!--",
            `${secMulti}`,
            "multiline hidden body",
            "-->",
            "",
            sameLine,
            "",
            `Single tick: \`<!-- ${keepInline1} -->\`.`,
            "",
            `Double tick: \`\`<!-- ${keepInline2} -->\`\`.`,
            "",
            "```html",
            `<!-- ${keepFence} -->`,
            "```",
            "",
            "~~~html",
            `<!-- ${keepTilde} -->`,
            "~~~",
            "",
            `    <!-- ${keepIndent} -->`,
            "    const ok = true;",
            "",
          ].join("\n");

          const rendered = await renderMarkdown(md);
          const root = parseHtmlToFragment(rendered.html);
          const allText = root.textContent || "";
          const codeText = Array.from(root.querySelectorAll("code"))
            .map((c) => c.textContent || "")
            .join("\n");

          // Negative: every secret outside code is completely stripped
          for (const secret of [secLine, secInline, secMulti, secSame]) {
            expect(rendered.html).not.toContain(secret);
            expect(allText).not.toContain(secret);
          }

          // Positive: visible prose and every comment inside code survives intact
          expect(allText).toContain(visibleTok);
          for (const kept of [keepInline1, keepInline2, keepFence, keepTilde, keepIndent, keepSame]) {
            expect(codeText).toContain(`<!-- ${kept} -->`);
            expect(rendered.html).toContain(`&lt;!-- ${kept} --&gt;`);
          }

          // CRLF line-ending invariance
          const renderedCrlf = await renderMarkdown(md.replace(/\n/g, "\r\n"));
          expect(renderedCrlf.html).toBe(rendered.html);
        },
      ),
      opts(20260503),
    );
  });

  test("slugify idempotence, allowed-charset, single-hyphen collapse, edge trimming, ASCII case invariance, and word retention", () => {
    const punctOnlyArb = fc
      .array(fc.constantFrom("!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "+", "=", "[", "]", ".", ",", "?", "/"), {
        minLength: 1,
        maxLength: 12,
      })
      .map((chars) => chars.join(""));

    const wsPunctHyphenArb = fc
      .array(fc.constantFrom(" ", "\t", "-", "!", "?", ".", "/", "@"), {
        minLength: 1,
        maxLength: 12,
      })
      .map((chars) => chars.join(""));

    fc.assert(
      fc.property(
        fc.string({ minLength: 0, maxLength: 60 }),
        fc.array(SAFE_WORD_ARB, { minLength: 1, maxLength: 5 }),
        punctOnlyArb,
        wsPunctHyphenArb,
        (arbitraryText, words, punctOnly, wsPunctHyphen) => {
          const slug = slugify(arbitraryText);

          // Idempotence, strict allowed charset, and no leading/trailing hyphens
          expect(slugify(slug)).toBe(slug);
          expect(slug).toMatch(/^[a-z0-9_-]*$/);
          expect(slug).not.toContain("--");
          expect(slug).not.toMatch(/\s/);
          expect(slug.startsWith("-")).toBe(false);
          expect(slug.endsWith("-")).toBe(false);

          // ASCII case invariance
          const ascii = arbitraryText.replace(/[^\x20-\x7e]/g, "");
          expect(slugify(ascii.toUpperCase())).toBe(slugify(ascii.toLowerCase()));

          // Positive: alphanumeric words separated by spaces/punctuation survive in lowercase and trim padding cleanly
          const joined = words.map((w, i) => (i % 2 === 0 ? w.toUpperCase() : w)).join(" / ");
          const wordSlug = slugify(joined);
          expect(wordSlug.length).toBeGreaterThan(0);
          expect(slugify(wordSlug)).toBe(wordSlug);
          expect(slugify(`   ${joined}   `)).toBe(wordSlug);
          expect(slugify(`-- ! ${joined} ! --`)).toBe(wordSlug);
          for (const w of words) {
            expect(wordSlug).toContain(w.toLowerCase());
          }

          // Negative: pure punctuation, whitespace, or hyphen-only inputs collapse to empty string
          expect(slugify(punctOnly)).toBe("");
          expect(slugify(wsPunctHyphen)).toBe("");
          expect(slugify("   ")).toBe("");
          expect(slugify("! !")).toBe("");
          expect(slugify("---")).toBe("");
        },
      ),
      opts(20260504),
    );
  });
});

describe("Tier 3 fast-check PBT: src/components/views/catalog/catalogTree.ts", () => {
  type SpecBlueprintKind =
    | "system"
    | "policy"
    | "domain"
    | "capById"
    | "capByRel"
    | "capByPath"
    | "capOrphan"
    | "arch"
    | "container"
    | "component"
    | "contract"
    | "ds"
    | "uicBound"
    | "uicPrefix"
    | "uicOrphan"
    | "client"
    | "screenBound"
    | "screenOrphan"
    | "flowBound"
    | "flowStepBound"
    | "flowOrphan"
    | "persona"
    | "exploration"
    | "deltaPending"
    | "deltaApplied"
    | "deltaArchivedStatus"
    | "deltaArchivedPath"
    | "memActive"
    | "memPromoted"
    | "memArchivedPath"
    | "unknown";

  const BLUEPRINT_KINDS: SpecBlueprintKind[] = [
    "system",
    "policy",
    "domain",
    "capById",
    "capByRel",
    "capByPath",
    "capOrphan",
    "arch",
    "container",
    "component",
    "contract",
    "ds",
    "uicBound",
    "uicPrefix",
    "uicOrphan",
    "client",
    "screenBound",
    "screenOrphan",
    "flowBound",
    "flowStepBound",
    "flowOrphan",
    "persona",
    "exploration",
    "deltaPending",
    "deltaApplied",
    "deltaArchivedStatus",
    "deltaArchivedPath",
    "memActive",
    "memPromoted",
    "memArchivedPath",
    "unknown",
  ];

  const catalogBlueprintArb = fc
    .array(
      fc.tuple(
        fc.constantFrom<SpecBlueprintKind>(...BLUEPRINT_KINDS),
        fc.integer({ min: 0, max: 1 }),
        fc.boolean(),
      ),
      { minLength: 0, maxLength: 28 },
    )
    .map((entries): SpecItem[] => {
      const specs: SpecItem[] = [];
      const domainSlugs = ["billing", "orders"];
      const dsSlugs = ["brand-a", "brand-b"];
      const cltSlugs = ["desktop", "mobile"];

      entries.forEach(([kind, slotIdx, isValid], idx) => {
        const n = idx + 1;
        const domSlug = domainSlugs[slotIdx];
        const domId = `DOM-${domSlug.toUpperCase()}`;
        const dsSlug = dsSlugs[slotIdx];
        const dsId = `DS-${dsSlug.toUpperCase()}`;
        const cltSlug = cltSlugs[slotIdx];
        const cltId = `CLT-${cltSlug.toUpperCase()}`;

        const mk = (
          id: string,
          type: string,
          specPath: string,
          frontmatter: Record<string, unknown> = {},
        ): SpecItem => ({
          id,
          title: `Title ${id}`,
          type,
          schema: type,
          path: specPath,
          filename: specPath.split("/").pop() || "spec.md",
          frontmatter,
          body: `# Title ${id}\n\n## Details\nBody.`,
          is_valid: isValid,
        });

        switch (kind) {
          case "system":
            specs.push(mk(`SYS-ACME-${n}`, "product/system", `eidos/system-${n}.md`));
            break;
          case "policy":
            specs.push(mk(`POL-RULE-${n}`, "product/policy", `eidos/policies/pol-${n}.md`));
            break;
          case "domain":
            specs.push(
              mk(
                specs.some((s) => s.id === domId) ? `${domId}-${n}` : domId,
                "product/domain",
                `eidos/domains/${domSlug}-${n}/domain.md`,
              ),
            );
            break;
          case "capById":
            specs.push(
              mk(`CAP-ID-${n}`, "product/capability", `eidos/domains/${domSlug}/capabilities/cap-${n}.md`, {
                domain: domId,
              }),
            );
            break;
          case "capByRel":
            specs.push(
              mk(`CAP-REL-${n}`, "product/capability", `eidos/domains/${domSlug}-1/capabilities/cap-${n}.md`, {
                domain: "../domain.md",
              }),
            );
            break;
          case "capByPath":
            specs.push(
              mk(`CAP-PATH-${n}`, "product/capability", `eidos/domains/${domSlug}/capabilities/cap-p-${n}.md`),
            );
            break;
          case "capOrphan":
            specs.push(
              mk(`CAP-ORPH-${n}`, "product/capability", `eidos/capabilities/orphan-${n}.md`, {
                domain: "DOM-NONEXISTENT",
              }),
            );
            break;
          case "arch":
            specs.push(mk(`ARCH-SYS-${n}`, "tech/architecture", `eidos/architecture/arch-${n}.md`));
            break;
          case "container":
            specs.push(mk(`CNT-SVC-${n}`, "tech/container", `eidos/architecture/containers/cnt-${n}.md`));
            break;
          case "component":
            specs.push(mk(`CMP-MOD-${n}`, "tech/component", `eidos/architecture/components/cmp-${n}.md`));
            break;
          case "contract":
            specs.push(mk(`CTR-API-${n}`, "tech/contract", `eidos/architecture/contracts/ctr-${n}.md`));
            break;
          case "ds":
            specs.push(
              mk(
                specs.some((s) => s.id === dsId) ? `${dsId}-${n}` : dsId,
                "design/system",
                `eidos/design/systems/${dsSlug}-${n}/system.md`,
              ),
            );
            break;
          case "uicBound":
            specs.push(
              mk(`UIC-BND-${n}`, "design/ui-component", `eidos/design/components/uic-${n}.md`, {
                design_system: dsId,
              }),
            );
            break;
          case "uicPrefix":
            specs.push(
              mk(`UIC-PFX-${n}`, "design/ui-component", `eidos/design/systems/${dsSlug}-1/components/uic-${n}.md`),
            );
            break;
          case "uicOrphan":
            specs.push(
              mk(`UIC-ORPH-${n}`, "design/ui-component", `eidos/design/loose/uic-${n}.md`, {
                design_system: "DS-MISSING",
              }),
            );
            break;
          case "client":
            specs.push(
              mk(
                specs.some((s) => s.id === cltId) ? `${cltId}-${n}` : cltId,
                "design/client",
                `eidos/design/clients/${cltSlug}-${n}/client.md`,
                {
                  screens: [`SCR-ORPH-${Math.max(1, n - 1)}`],
                  flows: [`FLOW-ORPH-${Math.max(1, n - 1)}`],
                },
              ),
            );
            break;
          case "screenBound":
            specs.push(
              mk(`SCR-BND-${n}`, "design/screen", `eidos/design/screens/scr-${n}.md`, {
                client: cltId,
              }),
            );
            break;
          case "screenOrphan":
            specs.push(mk(`SCR-ORPH-${n}`, "design/screen", `eidos/design/loose/scr-${n}.md`));
            break;
          case "flowBound":
            specs.push(
              mk(`FLOW-BND-${n}`, "design/flow", `eidos/design/flows/flow-${n}.md`, {
                client: cltId,
              }),
            );
            break;
          case "flowStepBound":
            specs.push(
              mk(`FLOW-STEP-${n}`, "design/flow", `eidos/design/flows/flow-s-${n}.md`, {
                steps: [{ step: 1, client: cltId }],
              }),
            );
            break;
          case "flowOrphan":
            specs.push(mk(`FLOW-ORPH-${n}`, "design/flow", `eidos/design/loose/flow-${n}.md`));
            break;
          case "persona":
            specs.push(mk(`PER-ROLE-${n}`, "product/persona", `eidos/personas/per-${n}.md`));
            break;
          case "exploration":
            specs.push(mk(`EXP-SPIKE-${n}`, "product/exploration", `eidos/explorations/exp-${n}.md`));
            break;
          case "deltaPending":
            specs.push(
              mk(`DLT-2026-${n}`, "delta/mutation", `eidos/deltas/dlt-${n}.md`, { status: "proposed" }),
            );
            break;
          case "deltaApplied":
            specs.push(
              mk(`DLT-APP-${n}`, "delta/mutation", `eidos/deltas/dlt-app-${n}.md`, { status: "applied" }),
            );
            break;
          case "deltaArchivedStatus":
            specs.push(
              mk(`DLT-ARC-${n}`, "delta/mutation", `eidos/deltas/dlt-arc-${n}.md`, { status: "archived" }),
            );
            break;
          case "deltaArchivedPath":
            specs.push(
              mk(`DLT-ARCP-${n}`, "delta/mutation", `eidos/deltas/archive/dlt-arcp-${n}.md`, {
                status: "applied",
              }),
            );
            break;
          case "memActive":
            specs.push(
              mk(`MEM-ACT-${n}`, "agent/memory", `eidos/memory/mem-${n}.md`, { status: "active" }),
            );
            break;
          case "memPromoted":
            specs.push(
              mk(`MEM-PRO-${n}`, "agent/memory", `eidos/memory/mem-pro-${n}.md`, { status: "promoted" }),
            );
            break;
          case "memArchivedPath":
            specs.push(
              mk(`MEM-ARC-${n}`, "agent/memory", `eidos/memory/archive/mem-arc-${n}.md`, {
                status: "active",
              }),
            );
            break;
          case "unknown":
            specs.push(mk(`UNK-SPEC-${n}`, `custom/unknown_${slotIdx}`, `eidos/misc/unk-${n}.md`));
            break;
        }
      });

      return specs;
    });

  test("buildCatalogHierarchy + flattenOrderedSpecs lossless partition: zero orphan drops, zero duplicates, accurate branch counts, and archive/unclassified routing", () => {
    const knownTypes = new Set(SPEC_CATEGORIES.flatMap((c) => c.types));
    const seenBranches = new Set<string>();
    const seenSubgroups = new Set<string>();

    const catalogAndFilterArb = catalogBlueprintArb.chain((all) =>
      fc.tuple(
        fc.constant(all),
        fc.array(fc.boolean(), { minLength: all.length, maxLength: all.length }),
      ),
    );

    fc.assert(
      fc.property(catalogAndFilterArb, ([allSpecs, keepFlags]) => {
        const filteredSpecs = allSpecs.filter((_, idx) => keepFlags[idx]);
        const branches = buildCatalogHierarchy(filteredSpecs, allSpecs);
        const ordered = flattenOrderedSpecs(branches);

        // Lossless bijection: exact count, zero duplicates, zero drops, zero phantoms
        expect(ordered.length).toBe(filteredSpecs.length);
        const orderedIds = ordered.map((e) => e.spec.id);
        const filteredIds = filteredSpecs.map((s) => s.id);
        expect(new Set(orderedIds).size).toBe(orderedIds.length);
        expect(new Set(orderedIds)).toEqual(new Set(filteredIds));

        // Branch totals & validity counts sum exactly to filtered catalog
        const totalSum = branches.reduce((acc, b) => acc + b.total, 0);
        const validSum = branches.reduce((acc, b) => acc + b.validCount, 0);
        expect(totalSum).toBe(filteredSpecs.length);
        expect(validSum).toBe(filteredSpecs.filter((s) => s.is_valid).length);

        const branchMap = new Map(branches.map((b) => [b.id, b]));
        for (const b of branches) {
          expect(b.validCount).toBeGreaterThanOrEqual(0);
          expect(b.validCount).toBeLessThanOrEqual(b.total);
          if (b.total > 0) seenBranches.add(b.id);
          for (const sg of b.subgroups) {
            seenSubgroups.add(sg.id);
          }
        }

        // Unclassified branch presence iff unknown spec types exist in filtered
        const hasUnknown = filteredSpecs.some((s) => !knownTypes.has(s.type));
        expect(branchMap.has("unclassified")).toBe(hasUnknown);

        // Every flattened entry references a real branch & subgroup and routes archives accurately
        for (const entry of ordered) {
          const branch = branchMap.get(entry.branchId);
          expect(branch).toBeDefined();
          expect(branch?.subgroups.some((sg) => sg.id === entry.subgroupId)).toBe(true);

          if (entry.spec.type === "delta/mutation") {
            const isArch =
              entry.spec.path.includes("deltas/archive/") ||
              String(entry.spec.frontmatter?.status ?? "").toLowerCase() === "archived";
            if (isArch) {
              expect(entry.subgroupId).toBe("subgroup-deltas-archived");
            } else if (String(entry.spec.frontmatter?.status ?? "").toLowerCase() === "applied") {
              expect(entry.subgroupId).toBe("subgroup-deltas-applied");
            } else {
              expect(entry.subgroupId).toBe("subgroup-deltas-pending");
            }
          }
          if (entry.spec.type === "agent/memory") {
            const status = String(entry.spec.frontmatter?.status ?? "").toLowerCase();
            const isArch =
              entry.spec.path.includes("memory/archive/") ||
              status === "archived" ||
              status === "promoted";
            expect(entry.subgroupId).toBe(isArch ? "subgroup-memory-archived" : "subgroup-memory-active");
          }
        }
      }),
      opts(20260505),
    );

    // Non-vacuity: verify all categories, unclassified, orphan/leftover, and archive subgroups were hit
    for (const cat of SPEC_CATEGORIES) {
      expect(seenBranches.has(cat.id)).toBe(true);
    }
    expect(seenBranches.has("unclassified")).toBe(true);
    expect(seenSubgroups.has("subgroup-orphan-capabilities")).toBe(true);
    expect(seenSubgroups.has("subgroup-other-design")).toBe(true);
    expect(seenSubgroups.has("subgroup-deltas-pending")).toBe(true);
    expect(seenSubgroups.has("subgroup-deltas-applied")).toBe(true);
    expect(seenSubgroups.has("subgroup-deltas-archived")).toBe(true);
    expect(seenSubgroups.has("subgroup-memory-active")).toBe(true);
    expect(seenSubgroups.has("subgroup-memory-archived")).toBe(true);
  });

  test("buildCatalogHierarchy + flattenOrderedSpecs filter subset monotonicity: narrower filter yields subset of ordered specs and monotonic branch totals", () => {
    const nestedSubsetArb = catalogBlueprintArb.chain((all) =>
      fc.tuple(
        fc.constant(all),
        fc.array(fc.boolean(), { minLength: all.length, maxLength: all.length }),
        fc.array(fc.boolean(), { minLength: all.length, maxLength: all.length }),
      ),
    );

    fc.assert(
      fc.property(nestedSubsetArb, ([allSpecs, outerFlags, innerMask]) => {
        const outer = allSpecs.filter((_, i) => outerFlags[i]);
        const inner = allSpecs.filter((_, i) => outerFlags[i] && innerMask[i]);

        const outerBranches = buildCatalogHierarchy(outer, allSpecs);
        const innerBranches = buildCatalogHierarchy(inner, allSpecs);
        const outerOrdered = flattenOrderedSpecs(outerBranches);
        const innerOrdered = flattenOrderedSpecs(innerBranches);

        expect(innerOrdered.length).toBeLessThanOrEqual(outerOrdered.length);

        const outerIdSet = new Set(outerOrdered.map((e) => e.spec.id));
        const innerIdSet = new Set(innerOrdered.map((e) => e.spec.id));

        for (const id of innerIdSet) {
          expect(outerIdSet.has(id)).toBe(true);
        }
        // Negative check: excluded outer specs do not appear in inner
        for (const spec of outer) {
          if (!inner.some((s) => s.id === spec.id)) {
            expect(innerIdSet.has(spec.id)).toBe(false);
          }
        }

        // Branch-level count monotonicity
        const outerByBranch = new Map(outerBranches.map((b) => [b.id, b]));
        const innerByBranch = new Map(innerBranches.map((b) => [b.id, b]));
        for (const cat of SPEC_CATEGORIES) {
          const ob = outerByBranch.get(cat.id)!;
          const ib = innerByBranch.get(cat.id)!;
          expect(ib.total).toBeLessThanOrEqual(ob.total);
          expect(ib.validCount).toBeLessThanOrEqual(ob.validCount);
        }

        // Empty filter boundary
        const emptyBranches = buildCatalogHierarchy([], allSpecs);
        expect(flattenOrderedSpecs(emptyBranches)).toEqual([]);
        expect(emptyBranches.every((b) => b.total === 0 && b.validCount === 0)).toBe(true);
      }),
      opts(20260506),
    );
  });

  test("buildExpandedAllMap and buildCollapsedAllMap provide complete opposite boolean coverage over every collapsible branch and subgroup key", () => {
    const emptyCollapsed = buildCollapsedAllMap([]);
    for (const cat of SPEC_CATEGORIES) {
      expect(emptyCollapsed[cat.id]).toBe(false);
    }
    expect(buildExpandedAllMap([])).toEqual({});

    fc.assert(
      fc.property(catalogBlueprintArb, (specs) => {
        const branches = buildCatalogHierarchy(specs, specs);
        const expanded = buildExpandedAllMap(branches);
        const collapsed = buildCollapsedAllMap(branches);

        const expectedKeys = new Set<string>();
        for (const b of branches) {
          expectedKeys.add(b.id);
          for (const sg of b.subgroups) {
            expectedKeys.add(sg.id);
          }
        }

        expect(new Set(Object.keys(expanded))).toEqual(expectedKeys);
        expect(new Set(Object.keys(collapsed))).toEqual(expectedKeys);

        for (const key of expectedKeys) {
          expect(expanded[key]).toBe(true);
          expect(collapsed[key]).toBe(false);
        }
      }),
      opts(20260507),
    );
  });

  test("findMatchingSpecs enforces ID precedence, source-relative disambiguation, segment-boundary suffix rules, and fail-closed escape rejection", () => {
    fc.assert(
      fc.property(
        NON_EIDOS_SEG_ARB,
        NON_EIDOS_SEG_ARB,
        NON_EIDOS_SEG_ARB,
        NON_EIDOS_SEG_ARB,
        fc.integer({ min: 1, max: 4 }),
        (d1Raw, d2Raw, subRaw, stemRaw, extraUps) => {
          const d1 = `a_${d1Raw}`;
          const d2 = `b_${d2Raw}`;
          const sub = `sub_${subRaw}`;
          const sharedStem = `doc_${stemRaw}`;
          const uniqueStem = `uniq_${stemRaw}`;

          const candidates = [
            { id: "CAP-FIRST", path: `eidos/domains/${d1}/${sharedStem}.md` },
            { id: "CAP-SECOND", path: `eidos/domains/${d2}/${sharedStem}.md` },
            { id: "CAP-NESTED", path: `eidos/domains/${d1}/${sub}/${sharedStem}.md` },
            { id: "CAP-UNIQUE", path: `eidos/domains/${d2}/${uniqueStem}.md` },
          ];
          const srcFirst = `eidos/domains/${d1}/index.md`;
          const srcNested = `eidos/domains/${d1}/${sub}/index.md`;

          // Positive: case-insensitive ID match takes precedence over sourcePath
          expect(findMatchingSpecs("CAP-FIRST", candidates, srcNested).map((c) => c.id)).toEqual(["CAP-FIRST"]);
          expect(findMatchingSpecs("  cap-second  ", candidates, srcFirst).map((c) => c.id)).toEqual(["CAP-SECOND"]);

          // Positive: exact normalized path (POSIX, backslash, with #fragment)
          expect(findMatchingSpecs(`eidos/domains/${d2}/${sharedStem}.md#overview`, candidates).map((c) => c.id)).toEqual([
            "CAP-SECOND",
          ]);
          expect(findMatchingSpecs(`eidos\\domains\\${d2}\\${uniqueStem}.md`, candidates).map((c) => c.id)).toEqual([
            "CAP-UNIQUE",
          ]);

          // Positive: explicit source-relative resolution disambiguates colliding basenames
          expect(findMatchingSpecs(`./${sharedStem}.md`, candidates, srcFirst).map((c) => c.id)).toEqual(["CAP-FIRST"]);
          expect(findMatchingSpecs(`../${d2}/${sharedStem}.md#sec`, candidates, srcFirst).map((c) => c.id)).toEqual([
            "CAP-SECOND",
          ]);
          expect(findMatchingSpecs(`./${sub}/${sharedStem}.md`, candidates, srcFirst).map((c) => c.id)).toEqual([
            "CAP-NESTED",
          ]);
          expect(findMatchingSpecs(`../${sharedStem}.md`, candidates, srcNested).map((c) => c.id)).toEqual(["CAP-FIRST"]);

          // Positive: segment-boundary suffix match without sourcePath
          expect(findMatchingSpecs(`${d2}/${sharedStem}.md`, candidates).map((c) => c.id)).toEqual(["CAP-SECOND"]);
          expect(findMatchingSpecs(`${uniqueStem}.md`, candidates).map((c) => c.id)).toEqual(["CAP-UNIQUE"]);

          // Negative: partial substring violating segment boundary MUST return []
          expect(findMatchingSpecs(`${uniqueStem.slice(1)}.md`, candidates)).toEqual([]);
          expect(findMatchingSpecs(`${d2.slice(1)}/${sharedStem}.md`, candidates)).toEqual([]);

          // Negative: fail-closed escape rejection (plain, backslash, percent-encoded, mid-path, depth-0)
          const escapeUps = "../".repeat(3 + extraUps);
          const bsEscapeUps = "..\\".repeat(3 + extraUps);
          const pctEscapeUps = "%2e%2e/".repeat(3 + extraUps);
          expect(findMatchingSpecs(`${escapeUps}${sharedStem}.md`, candidates, srcFirst)).toEqual([]);
          expect(findMatchingSpecs(`${bsEscapeUps}${sharedStem}.md`, candidates, srcFirst)).toEqual([]);
          expect(findMatchingSpecs(`${pctEscapeUps}${sharedStem}.md`, candidates, srcFirst)).toEqual([]);
          expect(findMatchingSpecs(`${sub}/${escapeUps}../${sharedStem}.md`, candidates, srcFirst)).toEqual([]);
          expect(findMatchingSpecs(`../${sharedStem}.md`, candidates, "root-client.md")).toEqual([]);

          // Positive: eidos-root-relative sourcePath resolves against eidos/-prefixed candidates
          expect(
            findMatchingSpecs(`../${d2}/${sharedStem}.md`, candidates, `domains/${d1}/index.md`).map((c) => c.id),
          ).toEqual(["CAP-SECOND"]);

          // Negative: explicit relative miss with sourcePath must NOT fall back to colliding basename
          expect(findMatchingSpecs(`./missing_${sharedStem}.md`, candidates, srcFirst)).toEqual([]);
          expect(findMatchingSpecs(`../wrong_${d2}/${sharedStem}.md`, candidates, srcFirst)).toEqual([]);

          // Negative: non-string, blank, dot-only, and fragment-only inputs return []
          for (const bad of [null, undefined, 42, {}, [], "", "   ", ".", "./", "../", "#only-fragment"]) {
            expect(findMatchingSpecs(bad, candidates, srcFirst)).toEqual([]);
          }
        },
      ),
      opts(20260508),
    );
  });
});

describe("Tier 3 fast-check PBT: src/lib/presentation.ts", () => {
  const LEAK_NEEDLES = ["undefined", "null", "[object Object]"] as const;

  function assertNoLeak(value: string) {
    expect(typeof value).toBe("string");
    for (const needle of LEAK_NEEDLES) {
      expect(value).not.toContain(needle);
    }
  }

  test("presentation formatters totality & leak-free formatting across nullish, malformed, adversarial, and partial nested inputs", () => {
    const safeAdversarialStringArb = fc.oneof(
      fc.constant(undefined),
      fc.constant(null),
      fc.constantFrom(
        "",
        "   ",
        "N/A",
        "n/a",
        "---",
        "___",
        ".md",
        "CAP-",
        "DOM-",
        "%E0%A4%A",
        "foo%2",
        "()",
        "#",
        "#frag",
        ".*+?^${}()|[]\\",
        "eidos/domains/*/capabilities/*.md",
        "tests/unit/test_demo.py::test_ok",
        "src/app/main.ts",
        "other",
        "in_review",
        "bug",
        "blocking",
        "stale",
        "product/capability",
        "client_internal",
      ),
      fc
        .string({ minLength: 0, maxLength: 40 })
        .filter((s) => !/undefined|null|\[object Object\]/i.test(s)),
    );

    const partialPortalDataArb = fc.record({
      overview: fc.option(
        fc.record({
          system_id: fc.option(SAFE_WORD_ARB.map((w) => `SYS-${w.toUpperCase()}`), { nil: undefined }),
          system_title: fc.option(SAFE_WORD_ARB, { nil: undefined }),
        }),
        { nil: undefined },
      ),
      specs: fc.option(
        fc.array(
          fc.record({
            id: fc.option(SAFE_WORD_ARB.map((w) => `CAP-${w.toUpperCase()}`), { nil: undefined }),
            title: fc.option(SAFE_WORD_ARB, { nil: undefined }),
            path: fc.option(SAFE_WORD_ARB.map((w) => `eidos/domains/${w}/cap.md`), { nil: undefined }),
          }),
          { maxLength: 4 },
        ),
        { nil: undefined },
      ),
      components: fc.option(
        fc.array(
          fc.record({
            id: SAFE_WORD_ARB.map((w) => `CNT-${w.toUpperCase()}`),
            title: fc.option(SAFE_WORD_ARB, { nil: undefined }),
            internal_components: fc.option(
              fc.array(
                fc.record({
                  id: SAFE_WORD_ARB.map((w) => `CMP-${w.toUpperCase()}`),
                  title: fc.option(SAFE_WORD_ARB, { nil: undefined }),
                  spec_path: fc.option(SAFE_WORD_ARB.map((w) => `eidos/arch/${w}.md`), { nil: undefined }),
                }),
                { maxLength: 2 },
              ),
              { nil: undefined },
            ),
          }),
          { maxLength: 3 },
        ),
        { nil: undefined },
      ),
      invariants: fc.option(
        fc.array(
          fc.record({
            id: fc.option(SAFE_WORD_ARB.map((w) => `INV-${w.toUpperCase()}`), { nil: undefined }),
            title: fc.option(SAFE_WORD_ARB, { nil: undefined }),
            category: fc.option(SAFE_WORD_ARB, { nil: undefined }),
          }),
          { maxLength: 3 },
        ),
        { nil: undefined },
      ),
      deltas: fc.option(
        fc.record({
          proposed: fc.option(
            fc.array(
              fc.record({
                id: SAFE_WORD_ARB.map((w) => `DLT-2026-${w.toUpperCase()}`),
                title: fc.option(SAFE_WORD_ARB, { nil: undefined }),
                path: fc.option(SAFE_WORD_ARB.map((w) => `eidos/deltas/${w}.md`), { nil: undefined }),
              }),
              { maxLength: 2 },
            ),
            { nil: undefined },
          ),
        }),
        { nil: undefined },
      ),
    });

    fc.assert(
      fc.property(
        safeAdversarialStringArb,
        safeAdversarialStringArb,
        fc.option(partialPortalDataArb, { nil: null }),
        (a, b, partialData) => {
          const index = buildEntityLabelIndex(partialData as unknown as PortalData | null);
          for (const val of index.values()) {
            assertNoLeak(val);
            expect(val.length).toBeGreaterThan(0);
          }

          assertNoLeak(humanizeToken(a));
          assertNoLeak(formatDisplayTitle(a, b));
          assertNoLeak(formatTabLabel(a));
          assertNoLeak(formatSpecType(a));
          assertNoLeak(formatContainerType(a));
          assertNoLeak(formatProtocol(a, b));
          assertNoLeak(formatStatus(a));
          assertNoLeak(formatDeltaKind(a));
          assertNoLeak(formatFlowType(a));
          assertNoLeak(formatSeverity(a));
          assertNoLeak(formatMemoryCategory(a));
          assertNoLeak(formatMemoryFreshness(a));
          assertNoLeak(formatHumanProse(a, index));
          assertNoLeak(formatMemoryFreshnessReason(a, index));
          assertNoLeak(formatMemoryScopePath(a, index));
          assertNoLeak(formatCommandCategory(a));
          assertNoLeak(formatMutationOperation(a));
          assertNoLeak(humanizeTokenPath(a));
          assertNoLeak(resolveEntityTitle(a, index, b ?? undefined, b));
          assertNoLeak(resolvePrecomputedTitle(a, b, index));

          assertNoLeak(
            humanizeInvariantTitle(
              a === null
                ? null
                : { id: a ?? "", title: b ?? undefined, category: a ?? "" },
            ),
          );

          expect(typeof hasRealTestBinding(a)).toBe("boolean");
          expect(typeof looksLikeRawEntityId(a)).toBe("boolean");
          expect(
            typeof isArchivedSpecItem(
              a === null ? null : { status: a, path: b, relative_path: a },
            ),
          ).toBe("boolean");

          // Non-vacuous positive checks on canonical dictionary mappings & defaults
          expect(formatStatus("in_review")).toBe("In Review");
          expect(formatDeltaKind("bug")).toBe("Bug Fix");
          expect(formatProtocol("other", "CustomRPC")).toBe("CustomRPC");
          expect(formatTabLabel(null)).toBe("Overview");
          expect(humanizeInvariantTitle(null)).toBe("System Rule");
        },
      ),
      opts(20260509),
    );
  });

  test("humanizeToken idempotence and canonicalization over standard tokens, entity prefixes, separators, and acronyms", () => {
    const cleanWordArb = fc.oneof(
      fc.stringMatching(/^[a-z][a-z0-9]{1,8}$/),
      fc.constantFrom("ui", "ux", "api", "cli", "http", "https", "json", "sql", "html", "css", "wcag", "aria", "bg", "ios", "macos"),
    );
    const prefixArb = fc.option(
      fc.constantFrom("SYS-", "ARCH-", "DOM-", "CAP-", "POL-", "PER-", "INV-", "DEC-", "CNT-", "CMP-", "UIC-"),
      { nil: "" },
    );
    const sepArb = fc.constantFrom("_", "-", ".", "/", " ");

    fc.assert(
      fc.property(
        prefixArb,
        fc.array(cleanWordArb, { minLength: 1, maxLength: 4 }),
        sepArb,
        fc.boolean(),
        (prefix, words, sep, addMdExt) => {
          const body = words.join(sep) + (addMdExt ? ".md" : "");
          const raw = `${prefix}${body}`;

          const once = humanizeToken(raw);
          const twice = humanizeToken(once);

          // Idempotence & canonical formatting
          expect(twice).toBe(once);
          expect(once.length).toBeGreaterThan(0);
          expect(once).toBe(once.trim());
          expect(once).not.toMatch(/\s{2,}/);
          expect(once).not.toMatch(/[_./-]/);

          // Entity prefix stripping equivalence (when body does not start with a second entity prefix)
          if (prefix && !/^(?:sys|arch|dom|cap|pol|per|inv|dec|cnt|cmp|ctr|ds|clt|scr|uic|flow|dlt|exp|mem)-/i.test(body)) {
            expect(once).toBe(humanizeToken(body));
          }

          // Negative checks: nullish / separator-only / prefix-only inputs collapse to ""
          expect(humanizeToken(null)).toBe("");
          expect(humanizeToken(undefined)).toBe("");
          expect(humanizeToken("   ")).toBe("");
          expect(humanizeToken("---")).toBe("");
          expect(humanizeToken(".md")).toBe("");
          if (prefix) {
            expect(humanizeToken(prefix)).toBe("");
          }
        },
      ),
      opts(20260510),
    );
  });

  test("humanizeToken and formatDisplayTitle preserve mixed-case acronyms ('ios' -> 'iOS', 'macos' -> 'macOS') idempotently", () => {
    fc.assert(
      fc.property(
        fc.constantFrom("ios", "macos"),
        fc.option(SAFE_WORD_ARB, { nil: undefined }),
        (mixedAcronym, suffix) => {
          const canonical = mixedAcronym === "ios" ? "iOS" : "macOS";
          const input = suffix ? `${mixedAcronym}_${suffix}` : mixedAcronym;
          const once = humanizeToken(input);
          const twice = humanizeToken(once);
          expect(twice).toBe(once);
          expect(once.startsWith(canonical)).toBe(true);
          expect(humanizeToken(canonical)).toBe(canonical);
          expect(formatDisplayTitle(canonical)).toBe(canonical);
          if (suffix) {
            const camelInput = `${canonical}${suffix.charAt(0).toUpperCase()}${suffix.slice(1)}`;
            expect(humanizeToken(camelInput)).toBe(once);
          }
        },
      ),
      opts(20260511),
    );
  });

  test("buildEntityLabelIndex + resolveEntityTitle: entity ID takes precedence over colliding stem/basename and unknown IDs fall back gracefully", () => {
    fc.assert(
      fc.property(
        NON_EIDOS_SEG_ARB,
        NON_EIDOS_SEG_ARB,
        NON_EIDOS_SEG_ARB,
        NON_EIDOS_SEG_ARB,
        SAFE_WORD_ARB,
        (d1Raw, d2Raw, sharedStemRaw, uniqStemRaw, unknownWord) => {
          const d1 = `dir1_${d1Raw}`;
          const d2 = `dir2_${d2Raw}`;
          const sharedStem = `shared_${sharedStemRaw}`;
          const uniqStem = `stem_${uniqStemRaw}`;

          const data = {
            specs: [
              {
                id: uniqStem,
                type: "product/capability",
                title: "Entity ID Precedence Title",
                path: `eidos/domains/${d1}/other-id-owner.md`,
              },
              {
                id: "CAP-FILE-OWNER",
                type: "product/capability",
                title: "Unambiguous File Stem Title",
                path: `eidos/domains/${d2}/${uniqStem}.md`,
              },
              {
                id: "CAP-COLLIDE-A",
                type: "product/capability",
                title: "Collide Alpha Title",
                path: `eidos/domains/${d1}/${sharedStem}.md`,
              },
              {
                id: "CAP-COLLIDE-B",
                type: "product/capability",
                title: "Collide Beta Title",
                path: `eidos/domains/${d2}/${sharedStem}.md`,
              },
            ],
          } as unknown as PortalData;

          const index = buildEntityLabelIndex(data);

          // Positive: entity ID strictly takes precedence over a colliding unambiguous file stem
          expect(resolveEntityTitle(uniqStem, index)).toBe("Entity ID Precedence Title");
          expect(resolveEntityTitle(`${uniqStem}.md`, index)).toBe("Unambiguous File Stem Title");

          // Positive: entity IDs resolve unambiguously even when their file basenames collide
          expect(resolveEntityTitle("CAP-COLLIDE-A", index)).toBe("Collide Alpha Title");
          expect(resolveEntityTitle("cap-collide-b", index)).toBe("Collide Beta Title");
          expect(resolveEntityTitle("#CAP-COLLIDE-A", index)).toBe("Collide Alpha Title");

          // Negative: colliding bare basename is NOT hijacked by either spec
          expect(index.has(`${sharedStem}.md`)).toBe(false);
          expect(index.has(sharedStem)).toBe(false);
          const bareFallback = resolveEntityTitle(`${sharedStem}.md`, index);
          expect(bareFallback).toBe(humanizeToken(sharedStem));
          expect(bareFallback).not.toBe("Collide Alpha Title");
          expect(bareFallback).not.toBe("Collide Beta Title");

          // Unknown IDs & nullish inputs fall back cleanly without leaking raw null/undefined
          const unknownSuffix = `MISSING-${unknownWord.toUpperCase()}`;
          const unknownId = `CAP-${unknownSuffix}`;
          const resolvedUnknown = resolveEntityTitle(unknownId, index);
          expect(resolvedUnknown).toBe(humanizeToken(unknownSuffix));
          expect(resolvedUnknown).not.toContain("CAP-");
          expect(resolvedUnknown.length).toBeGreaterThan(0);
          assertNoLeak(resolvedUnknown);

          // formatHumanProse replaces known entity IDs while preserving lowercase hyphenated technical terms
          const proseOut = formatHumanProse(`Uses per-thread locks for CAP-COLLIDE-A in flow-mode`, index);
          expect(proseOut).toContain("Collide Alpha Title");
          expect(proseOut).not.toContain("CAP-COLLIDE-A");
          expect(proseOut).toContain("per-thread");
          expect(proseOut).toContain("flow-mode");

          expect(resolveEntityTitle(null, index, "Safe Default")).toBe("Safe Default");
          expect(resolveEntityTitle(undefined, index, "Safe Default")).toBe("Safe Default");
          expect(resolveEntityTitle("N/A", index, "Safe Default")).toBe("Safe Default");
          expect(resolveEntityTitle(null, index)).toBe("");
        },
      ),
      opts(20260512),
    );
  });

  test("extractHeadingSearchText extracts real ATX headings (H1-H6) outside code blocks and ignores non-heading lines", () => {
    const headingArb = fc.tuple(fc.integer({ min: 1, max: 6 }), SAFE_WORD_ARB, SAFE_WORD_ARB);

    fc.assert(
      fc.property(
        fc.array(headingArb, { minLength: 1, maxLength: 6 }),
        SAFE_WORD_ARB,
        SAFE_WORD_ARB,
        (headings, proseWord, nonHeadingWord) => {
          const lines: string[] = [
            `Plain prose ${proseWord}`,
            `####### SevenHash_${nonHeadingWord}`,
            `#NoSpace_${nonHeadingWord}`,
            `  ## Indented_${nonHeadingWord}`,
          ];
          const expectedHeadings: string[] = [];

          for (const [level, a, b] of headings) {
            const line = `${"#".repeat(level)} ${a} ${b}`;
            expectedHeadings.push(line);
            lines.push(line, `Body line about ${proseWord}`);
          }

          const extracted = extractHeadingSearchText(lines.join("\n"));
          expect(extracted).toBe(expectedHeadings.join(" "));

          // Negative checks
          expect(extracted).not.toContain(`Plain prose ${proseWord}`);
          expect(extracted).not.toContain(`SevenHash_${nonHeadingWord}`);
          expect(extracted).not.toContain(`NoSpace_${nonHeadingWord}`);
          expect(extracted).not.toContain(`Indented_${nonHeadingWord}`);
          expect(extractHeadingSearchText(null)).toBe("");
          expect(extractHeadingSearchText(undefined)).toBe("");
          expect(extractHeadingSearchText("")).toBe("");
        },
      ),
      opts(20260513),
    );
  });

  test("extractHeadingSearchText ignores # headings/comments inside fenced code blocks and normalizes CRLF/CR line endings", () => {
    fc.assert(
      fc.property(
        SAFE_WORD_ARB,
        SAFE_WORD_ARB,
        SAFE_WORD_ARB,
        fc.constantFrom("```", "~~~"),
        fc.constantFrom("python", "bash", "markdown", "yaml", ""),
        fc.integer({ min: 1, max: 3 }),
        (realTitle, afterTitle, fakeComment, fence, lang, fakeLevel) => {
          const realHeading = `# Real_${realTitle}`;
          const afterHeading = `## After_${afterTitle}`;
          const fakeLine = `${"#".repeat(fakeLevel)} Fenced_${fakeComment}`;
          const otherFence = fence === "```" ? "~~~" : "```";
          const outerFence = `${fence}${fence[0]}`;
          const lines = [
            realHeading,
            "",
            `${fence}${lang}`,
            fakeLine,
            otherFence,
            `${"#".repeat(fakeLevel)} StillInside_${fakeComment}`,
            "x = 1",
            fence,
            "",
            `${outerFence}markdown`,
            fence,
            `${"#".repeat(fakeLevel)} Nested_${fakeComment}`,
            fence,
            outerFence,
            "",
            afterHeading,
            "",
          ];

          const lfBody = lines.join("\n");
          const crlfBody = lines.join("\r\n");
          const crBody = lines.join("\r");

          const extracted = extractHeadingSearchText(lfBody);
          expect(extracted).toBe(`${realHeading} ${afterHeading}`);
          expect(extracted).not.toContain(`Fenced_${fakeComment}`);
          expect(extracted).not.toContain(`StillInside_${fakeComment}`);
          expect(extracted).not.toContain(`Nested_${fakeComment}`);
          expect(extracted).not.toContain("\r");
          expect(extractHeadingSearchText(crlfBody)).toBe(extracted);
          expect(extractHeadingSearchText(crBody)).toBe(extracted);
        },
      ),
      opts(20260514),
    );
  });
});

describe("Tier 3 fast-check PBT: src/components/views/design/designHelpers.ts", () => {
  interface ExpectedLeaf {
    path: string;
    value: string;
    type?: string;
    description?: string;
  }

  interface GeneratedTreeNode {
    obj: Record<string, unknown>;
    leaves: ExpectedLeaf[];
    maxDepth: number;
    hasDollarMeta: boolean;
  }

  test("flattenDesignTokenTree recursive DTCG invariant: exact leaf count, exact dot-paths, and $-prefixed metadata keys skipped as branches", () => {
    const leafValueArb = fc.oneof(
      fc.stringMatching(/^#[0-9a-f]{6}$/).map((hex) => ({ raw: hex, expected: hex })),
      fc.integer({ min: 0, max: 96 }).map((px) => ({ raw: `${px}px`, expected: `${px}px` })),
      fc.integer({ min: 0, max: 100 }).map((n) => ({ raw: n, expected: String(n) })),
      fc.boolean().map((b) => ({ raw: b, expected: String(b) })),
      fc
        .tuple(fc.integer({ min: 1, max: 64 }), fc.constantFrom("px", "rem"))
        .map(([value, unit]) => ({ raw: { value, unit }, expected: `${value}${unit}` })),
    );

    const leafNodeArb: fc.Arbitrary<GeneratedTreeNode> = fc
      .tuple(
        leafValueArb,
        fc.option(fc.constantFrom("color", "dimension", "number", "fontFamily"), { nil: undefined }),
        fc.option(SAFE_WORD_ARB, { nil: undefined }),
      )
      .map(([val, type, desc]) => {
        const obj: Record<string, unknown> = { $value: val.raw };
        if (type !== undefined) obj.$type = type;
        if (desc !== undefined) obj.$description = desc;
        return {
          obj,
          leaves: [{ path: "", value: val.expected, type, description: desc }],
          maxDepth: 0,
          hasDollarMeta: false,
        };
      });

    const dtcgTreeArb = fc.letrec((tie) => ({
      node: fc.oneof(
        { depthSize: "small", withCrossShrink: true },
        leafNodeArb,
        tie("branch") as fc.Arbitrary<GeneratedTreeNode>,
      ),
      branch: fc
        .tuple(
          fc.uniqueArray(TOKEN_KEY_ARB, { minLength: 0, maxLength: 4 }),
          fc.boolean(),
          fc.boolean(),
          fc.boolean(),
          fc.boolean(),
        )
        .chain(([keys, addDesc, addType, addNestedExt, addNullChild]) =>
          fc
            .array(tie("node") as fc.Arbitrary<GeneratedTreeNode>, {
              minLength: keys.length,
              maxLength: keys.length,
            })
            .map((children): GeneratedTreeNode => {
              const obj: Record<string, unknown> = {};
              const leaves: ExpectedLeaf[] = [];
              let maxDepth = 0;
              let hasDollarMeta = false;

              if (addDesc) {
                obj.$description = "group metadata description";
                hasDollarMeta = true;
              }
              if (addType) {
                obj.$type = "color";
                hasDollarMeta = true;
              }
              if (addNestedExt) {
                // Even a $-prefixed nested object containing $value must be skipped completely
                obj.$extensions = { vendor: { $value: "#deadbe" } };
                hasDollarMeta = true;
              }
              if (addNullChild) {
                obj.empty_null_ignored = null;
              }

              keys.forEach((k, i) => {
                const child = children[i];
                obj[k] = child.obj;
                maxDepth = Math.max(maxDepth, child.maxDepth + 1);
                hasDollarMeta = hasDollarMeta || child.hasDollarMeta;
                for (const lf of child.leaves) {
                  leaves.push({
                    ...lf,
                    path: lf.path ? `${k}.${lf.path}` : k,
                  });
                }
              });

              return { obj, leaves, maxDepth, hasDollarMeta };
            }),
        ),
    })).branch;

    let maxObservedDepth = 0;
    let totalLeavesObserved = 0;
    let dollarMetaObserved = 0;

    fc.assert(
      fc.property(dtcgTreeArb, (tree) => {
        maxObservedDepth = Math.max(maxObservedDepth, tree.maxDepth);
        totalLeavesObserved += tree.leaves.length;
        if (tree.hasDollarMeta) dollarMetaObserved += 1;

        const flattened = flattenDesignTokenTree(tree.obj);

        // Exact leaf count and exact dot-path / metadata bijection
        expect(flattened.length).toBe(tree.leaves.length);
        expect(flattened).toEqual(tree.leaves);

        // Negative: zero $-prefixed metadata keys leak as paths or segments
        for (const token of flattened) {
          expect(token.path.length).toBeGreaterThan(0);
          for (const seg of token.path.split(".")) {
            expect(seg.startsWith("$")).toBe(false);
          }
          expect(token.value).not.toBe("#deadbe");
        }

        // Empty / metadata-only / nullish inputs yield []
        expect(flattenDesignTokenTree(null)).toEqual([]);
        expect(flattenDesignTokenTree(undefined)).toEqual([]);
        expect(flattenDesignTokenTree({})).toEqual([]);
        expect(
          flattenDesignTokenTree({ $description: "only meta", $extensions: { x: { $value: "1px" } } }),
        ).toEqual([]);
      }),
      opts(20260515),
    );

    // Non-vacuity: verify deep trees, real leaves, and $-metadata branches were genuinely exercised
    expect(maxObservedDepth).toBeGreaterThanOrEqual(2);
    expect(totalLeavesObserved).toBeGreaterThan(50);
    expect(dollarMetaObserved).toBeGreaterThan(50);
  });

  test("parseSpacingPx non-negativity, exact 16x rem/em-to-px linearity, negative clamping, and safe fallback on invalid/NaN/Infinity", () => {
    const nonNegDecimalArb = fc
      .tuple(
        fc.integer({ min: 0, max: 2000 }),
        fc.option(fc.integer({ min: 0, max: 999 }), { nil: undefined }),
      )
      .map(([whole, frac]) => {
        const str = frac === undefined ? `${whole}` : `${whole}.${frac}`;
        return { str, num: Number.parseFloat(str) };
      });

    const invalidSpacingArb = fc.oneof(
      fc.constantFrom(
        "",
        "   ",
        "NaN",
        "NaNpx",
        "NaNrem",
        "Infinity",
        "-Infinity",
        "Infinitypx",
        "auto",
        "inherit",
        "12%",
        "12vh",
        "12vw",
        "px",
        "rem",
        "em",
        "--10px",
        "1.2.3px",
        "10 px extra",
        "calc(10px + 2px)",
      ),
      SAFE_WORD_ARB.filter((w) => !/^(?:px|rem|em)$/i.test(w)),
    );

    fc.assert(
      fc.property(
        nonNegDecimalArb,
        fc.constantFrom("px", "PX", "Px"),
        fc.constantFrom("rem", "REM", "Rem"),
        fc.constantFrom("em", "EM", "Em"),
        fc.constantFrom("", " ", "  "),
        invalidSpacingArb,
        fc.string({ minLength: 0, maxLength: 32 }),
        fc.double({ min: 0, max: 500, noNaN: true, noDefaultInfinity: true }),
        ({ str, num }, pxUnit, remUnit, emUnit, gap, invalidStr, arbitraryStr, fallbackPx) => {
          const fromPx = parseSpacingPx(`${gap}${str}${gap}${pxUnit}${gap}`, fallbackPx);
          const fromRem = parseSpacingPx(`${gap}${str}${gap}${remUnit}${gap}`, fallbackPx);
          const fromEm = parseSpacingPx(`${gap}${str}${gap}${emUnit}${gap}`, fallbackPx);
          const fromBare = parseSpacingPx(`${gap}${str}${gap}`, fallbackPx);

          // Non-negativity and exact numeric equivalence
          expect(fromPx).toBeGreaterThanOrEqual(0);
          expect(fromRem).toBeGreaterThanOrEqual(0);
          expect(fromEm).toBeGreaterThanOrEqual(0);
          expect(fromBare).toBeGreaterThanOrEqual(0);

          expect(fromPx).toBe(num);
          expect(fromBare).toBe(fromPx);
          // Exact 16x rem/em linearity
          expect(fromRem).toBe(num * 16);
          expect(fromEm).toBe(num * 16);
          expect(fromRem).toBe(fromPx * 16);
          expect(fromEm).toBe(fromPx * 16);

          // Negative numbers clamp safely to 0 (non-negativity)
          if (num > 0) {
            expect(parseSpacingPx(`-${str}px`, fallbackPx)).toBe(0);
            expect(parseSpacingPx(`-${str}rem`, fallbackPx)).toBe(0);
            expect(parseSpacingPx(`-${str}em`, fallbackPx)).toBe(0);
            expect(parseSpacingPx(`-${str}`, fallbackPx)).toBe(0);
          }

          // Invalid / NaN / Infinity / unsupported units return fallbackPx safely
          const fbRes = parseSpacingPx(invalidStr, fallbackPx);
          expect(fbRes).toBe(fallbackPx);
          expect(Number.isNaN(fbRes)).toBe(false);

          // Arbitrary string totality: never throws, never returns NaN, always >= 0 for fallbackPx >= 0
          const arbRes = parseSpacingPx(arbitraryStr, fallbackPx);
          expect(Number.isNaN(arbRes)).toBe(false);
          expect(arbRes).toBeGreaterThanOrEqual(0);
        },
      ),
      opts(20260516),
    );
  });

  test("formatDesignTokenValue sRGB channel clamping [0, 255], valid 6-digit hex / rgba output, and safe fallbacks", () => {
    // Wide finite range including out-of-range negatives and >1 values (non-finite channels tested below)
    const srgbChannelArb = fc.oneof(
      { weight: 5, arbitrary: fc.double({ min: -5, max: 5, noNaN: true, noDefaultInfinity: true }) },
      { weight: 2, arbitrary: fc.double({ min: 0, max: 1, noNaN: true, noDefaultInfinity: true }) },
      { weight: 1, arbitrary: fc.constantFrom(-1000, -0.001, 0, 0.5, 1, 1.001, 1000) },
    );

    const alphaBelowOneArb = fc.double({ min: 0, max: 0.9999, noNaN: true, noDefaultInfinity: true });

    let sawLowClamp = false;
    let sawHighClamp = false;
    let sawInterior = false;

    fc.assert(
      fc.property(
        fc.constantFrom("srgb", "sRGB", "SRGB"),
        srgbChannelArb,
        srgbChannelArb,
        srgbChannelArb,
        alphaBelowOneArb,
        SAFE_WORD_ARB,
        (colorSpace, c0, c1, c2, alpha, fallback) => {
          const clampExpected = (c: number) => Math.max(0, Math.min(255, Math.round(c * 255)));
          const expR = clampExpected(c0);
          const expG = clampExpected(c1);
          const expB = clampExpected(c2);

          if (c0 < 0 || c1 < 0 || c2 < 0) sawLowClamp = true;
          if (c0 > 1 || c1 > 1 || c2 > 1) sawHighClamp = true;
          if ((c0 > 0 && c0 < 1) || (c1 > 0 && c1 < 1) || (c2 > 0 && c2 < 1)) sawInterior = true;

          // Opaque sRGB without hex override -> strict 6-digit hex with clamped [0, 255] channels
          const hexOut = formatDesignTokenValue({ colorSpace, components: [c0, c1, c2] }, fallback);
          expect(hexOut).toMatch(/^#[0-9a-f]{6}$/);
          const parsedR = Number.parseInt(hexOut.slice(1, 3), 16);
          const parsedG = Number.parseInt(hexOut.slice(3, 5), 16);
          const parsedB = Number.parseInt(hexOut.slice(5, 7), 16);
          expect(parsedR).toBeGreaterThanOrEqual(0);
          expect(parsedR).toBeLessThanOrEqual(255);
          expect(parsedG).toBeGreaterThanOrEqual(0);
          expect(parsedG).toBeLessThanOrEqual(255);
          expect(parsedB).toBeGreaterThanOrEqual(0);
          expect(parsedB).toBeLessThanOrEqual(255);
          expect([parsedR, parsedG, parsedB]).toEqual([expR, expG, expB]);

          // Explicit alpha === 1 still yields hex (not rgba)
          expect(formatDesignTokenValue({ colorSpace, components: [c0, c1, c2], alpha: 1 }, fallback)).toBe(hexOut);

          // Alpha < 1 -> rgba(r, g, b, alpha) with clamped integer channels
          const rgbaOut = formatDesignTokenValue({ colorSpace, components: [c0, c1, c2], alpha }, fallback);
          expect(rgbaOut).toBe(`rgba(${expR}, ${expG}, ${expB}, ${alpha})`);

          // 3-digit hex with alpha expands to rgba
          const hex3Alpha = formatDesignTokenValue({ hex: "#0f8", alpha }, fallback);
          expect(hex3Alpha).toBe(`rgba(0, 255, 136, ${alpha})`);

          // Non-sRGB color space formats via CSS color()
          const p3Out = formatDesignTokenValue({ colorSpace: "display-p3", components: [0.5, 0.25, 0.75] });
          expect(p3Out).toBe("color(display-p3 0.5 0.25 0.75)");

          // Nullish, empty string, and circular objects safely return fallback
          expect(formatDesignTokenValue(null, fallback)).toBe(fallback);
          expect(formatDesignTokenValue(undefined, fallback)).toBe(fallback);
          expect(formatDesignTokenValue("", fallback)).toBe(fallback);
          const circular: Record<string, unknown> = {};
          circular.self = circular;
          expect(formatDesignTokenValue(circular, fallback)).toBe(fallback);

          // normalizeNamedItem preserves strings and defaults missing name
          expect(normalizeNamedItem(fallback)).toEqual({ name: fallback });
          expect(normalizeNamedItem({})).toEqual({ name: "default", description: undefined });
        },
      ),
      opts(20260517),
    );

    expect(sawLowClamp).toBe(true);
    expect(sawHighClamp).toBe(true);
    expect(sawInterior).toBe(true);
  });

  test("formatDesignTokenValue rejects non-finite color channels and clamps finite alpha to [0, 1] while ignoring non-finite alpha", () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 2 }),
        fc.constantFrom(Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY),
        fc.double({ min: 0, max: 1, noNaN: true, noDefaultInfinity: true }),
        fc.double({ min: 0, max: 1, noNaN: true, noDefaultInfinity: true }),
        fc.option(fc.double({ min: 0, max: 0.99, noNaN: true, noDefaultInfinity: true }), { nil: undefined }),
        fc.double({ min: -10, max: -0.001, noNaN: true, noDefaultInfinity: true }),
        fc.double({ min: 1.001, max: 10, noNaN: true, noDefaultInfinity: true }),
        (badIdx, nonFiniteVal, a, b, alpha, negAlpha, highAlpha) => {
          const components = [a, b, a];
          components[badIdx] = nonFiniteVal;
          const out = formatDesignTokenValue(
            alpha === undefined
              ? { colorSpace: "srgb", components }
              : { colorSpace: "srgb", components, alpha },
            "#000000",
          );
          expect(out).not.toContain("NaN");
          expect(out).not.toContain("Infinity");
          expect(out).toBe("#000000");
          if (alpha === undefined) {
            expect(out).toMatch(/^#[0-9a-f]{6}$/);
          }

          // Hex override still succeeds when color components are non-finite
          expect(
            formatDesignTokenValue({ colorSpace: "srgb", components, hex: "#112233" }, "#000000"),
          ).toBe("#112233");

          // Non-sRGB color space also rejects non-finite components cleanly
          expect(
            formatDesignTokenValue({ colorSpace: "display-p3", components }, "#000000"),
          ).toBe("#000000");

          // Finite alpha clamping: < 0 clamps to 0; >= 1 stays opaque hex; non-finite alpha is ignored
          const opaqueHex = formatDesignTokenValue({ colorSpace: "srgb", components: [a, b, a] }, "#000000");
          const expR = Math.max(0, Math.min(255, Math.round(a * 255)));
          const expG = Math.max(0, Math.min(255, Math.round(b * 255)));
          const expB = Math.max(0, Math.min(255, Math.round(a * 255)));
          expect(
            formatDesignTokenValue({ colorSpace: "srgb", components: [a, b, a], alpha: negAlpha }, "#000000"),
          ).toBe(`rgba(${expR}, ${expG}, ${expB}, 0)`);
          expect(
            formatDesignTokenValue({ colorSpace: "srgb", components: [a, b, a], alpha: highAlpha }, "#000000"),
          ).toBe(opaqueHex);
          expect(
            formatDesignTokenValue({ colorSpace: "srgb", components: [a, b, a], alpha: nonFiniteVal }, "#000000"),
          ).toBe(opaqueHex);
          expect(
            formatDesignTokenValue({ hex: "#0f8", alpha: negAlpha }, "#000000"),
          ).toBe("rgba(0, 255, 136, 0)");
          expect(
            formatDesignTokenValue({ hex: "#0f8", alpha: nonFiniteVal }, "#000000"),
          ).toBe("#0f8");

          // Non-finite dimension values and arrays fall back cleanly without leaking NaN/Infinity or throwing on cycles
          expect(formatDesignTokenValue({ value: nonFiniteVal, unit: "px" }, "#000000")).toBe("#000000");
          expect(formatDesignTokenValue([nonFiniteVal], "#000000")).toBe("#000000");
          expect(formatDesignTokenValue([nonFiniteVal, "12px"], "#000000")).toBe("12px");
          const cyclic: Record<string, unknown> = {};
          cyclic.self = cyclic;
          expect(formatDesignTokenValue([cyclic], "#000000")).toBe("#000000");
        },
      ),
      opts(20260518),
    );
  });

  test("formatSlotValue omits undefined object properties and array elements without leaking literal 'undefined'", () => {
    fc.assert(
      fc.property(SAFE_WORD_ARB, SAFE_WORD_ARB, (key, keptKey) => {
        const onlyUndef = formatSlotValue({ [key]: undefined }, new Map());
        expect(onlyUndef).toBe("");
        expect(onlyUndef).not.toContain("undefined");

        const distinctKept = keptKey === key ? `${keptKey}_kept` : keptKey;
        const mixed = formatSlotValue({ [key]: undefined, [distinctKept]: "UIC-NAV-BAR" }, new Map());
        expect(mixed).not.toContain("undefined");
        expect(mixed).toBe(`${humanizeToken(distinctKept)}: Nav Bar`);

        const arr = formatSlotValue([undefined, "UIC-NAV-BAR", undefined], new Map());
        expect(arr).toBe("Nav Bar");
        expect(arr).not.toContain("undefined");
      }),
      opts(20260519),
    );
  });
});
