import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { viteSingleFile } from "vite-plugin-singlefile";
import path from "node:path";

/**
 * `builder.py` injects `window.__EIDOS_DATA__` before the first `</head>` of PORTAL_HTML_TEMPLATE.
 * Any inline JS string literal containing `</head>` before the real document end is escaped as
 * `<\/head>` so template injection always lands at the true closing `</head>`.
 */
function escapeInlineHeadClose(): Plugin {
  return {
    name: "eidos:escape-inline-head-close",
    enforce: "post",
    generateBundle: {
      order: "post",
      handler(_options, bundle) {
        for (const file of Object.values(bundle)) {
          if (file.type !== "asset" || !file.fileName.endsWith(".html")) continue;
          const html = String(file.source);
          const realEnd = html.lastIndexOf("</head>");
          if (realEnd < 0) continue;
          file.source = html.slice(0, realEnd).replaceAll("</head>", "<\\/head>") + html.slice(realEnd);
        }
      },
    },
  };
}

const UNBUNDLED_STUB = path.resolve(import.meta.dirname, "./src/stubs/unbundled-optional-dependency.ts");
const UNBUNDLED_MERMAID_OPTIONALS = [
  /^elkjs\/lib\/elk\.bundled\.js$/, // `layout: elk` engine (~1.4 MB); dagre is the portal default and what generator.py targets
  /^cytoscape$/, // Cytoscape layout engine (~450 KB); only used by optional mindmap / architecture-beta diagrams
  /^cytoscape-cose-bilkent$/, // Optional Cytoscape plugin for mindmap cose-bilkent layout
  /^cytoscape-fcose$/, // Optional Cytoscape plugin for architecture-beta layout
  /^katex$/, // Optional KaTeX math renderer (~270 KB); only imported lazily for $$...$$ LaTeX labels
];

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    viteSingleFile({
      useRecommendedBuildConfig: true,
      removeOptionalTags: false,
    }),
    escapeInlineHeadClose(),
  ],
  resolve: {
    alias: [
      { find: "@", replacement: path.resolve(import.meta.dirname, "./src") },
      // Optional Mermaid dependencies that would blow the 5 MiB single-file budget (INV-PORTAL-AIR-GAPPED-BUNDLE
      // keeps everything inline, so unused heavyweight engines are stubbed rather than shipped).
      ...UNBUNDLED_MERMAID_OPTIONALS.map((find) => ({ find, replacement: UNBUNDLED_STUB })),
    ],
  },
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      "/api": {
        target: `http://127.0.0.1:${process.env.VITE_API_PORT || "8090"}`,
        changeOrigin: true,
      },
    },
  },
  build: {
    target: "esnext",
    assetsInlineLimit: 100000000,
    chunkSizeWarningLimit: 10000,
    cssCodeSplit: false,
    brotliSize: false,
    outDir: "dist",
    emptyOutDir: true,
  },
});
