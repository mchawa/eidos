---
type: design/system
id: DS-CORE
title: "Eidos Core Design System"
status: active
brand_name: "Eidos Living Architecture"
tokens:
  spec_format: "w3c_design_tokens"
  manifest: "tokens.json"
theme_capabilities:
  color_modes:
    - "dark"
    - "light"
  density_modes:
    - "comfortable"
    - "compact"
---
# Eidos Core Design System

## 1. Design Principles & Tokens Foundation
The Eidos Core Design System (`DS-CORE`) defines the visual language, typography scales, spacing units, and color semantic tokens for the Eidos Living Web Portal and all agent interaction interfaces.

All tokens strictly conform to the W3C Design Tokens Community Group (DTCG) specification in a repository-relative `tokens.json` manifest strictly contained within `repo_root` (`is_relative_to`).

## 2. Color Modes & Visual Density Adaptation
The system provides zero-dependency CSS variable mapping supporting reader-friendly dimmed slate dark mode (`#1c2026` unified canvas with `#e6edf3` soft ink) and clean soft off-white light mode (`#fafafa` unified canvas with `#1f2328` ink and adaptive light code surfaces), synchronized across all portal views, Mermaid/C4 diagram renderers, and Forced Colors Mode.
