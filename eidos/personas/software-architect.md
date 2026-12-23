---
type: product/persona
id: PER-SOFTWARE-ARCHITECT
title: "Systems Architect"
status: active
role_type: software_architect
---
# Persona: Systems Architect

## Profile
The Systems Architect is responsible for the overall technical integrity, component topology, contract boundaries, and architectural governance of the system. In Eidos, they define living C4 models and interface contracts in Git, replacing static ADR graveyards with machine-validated, test-bound living architecture.

## Goals
- Govern system boundaries, container topologies (C4 Level 1-3), and contract-first interfaces.
- Eliminate write-only ADR graveyards by anchoring architectural evolution directly in living specifications.
- Guarantee 100% invariant-test traceability and enforce non-negotiable architectural policies across the codebase.
- Assess the cross-system blast radius and contract breaking changes of proposed SpecDeltas before merge.

## Pain Points
- Architecture diagrams in Miro, Lucidchart, and Confluence that drift out of sync with actual running code.
- Invisible breaking changes to interface contracts and shared models discovered only at runtime in production.
- Lack of automated invariant verification linking high-level architectural rules to concrete tests.

## Interaction Modes
- Authoring and inspecting C4 container and component manifests (`CMP-*`)
- Reviewing interface contracts (`CTR-*`) and system policies (`POL-*`)
- Running `eidos validate` and reviewing architectural blast radius in SpecDeltas (`DLT-*`)
- Interactive Living Web Portal C4 architecture and dependency graph visualizers
