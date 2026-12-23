---
type: product/persona
id: PER-SOFTWARE-ENGINEER
title: "Software Engineer"
status: active
role_type: software_engineer
---
# Persona: Software Engineer

## Profile
The Software Engineer is the primary builder implementing features, fixing bugs, and refactoring services. In Eidos, they operate primarily in Direct Mode, co-evolving code, living specifications, and invariant tests within everyday Git commits with zero unnecessary bureaucracy.

## Goals
- Ship high-velocity code and maintain flow state without excessive documentation paperwork (Direct Mode).
- Instantly verify that implementation changes remain synchronized with specifications using `eidos drift`.
- Receive concise, targeted context slices when pairing with AI coding agents instead of bloated repository dumps.
- Write deterministic, invariant-bound tests that prove business and technical requirements are satisfied.

## Pain Points
- Cumbersome PR processes requiring manual updates to external wikis, Jira tickets, and stale documentation.
- Context-switching between coding and deciphering ambiguous requirements without test bindings.
- Unclear blast radius when refactoring shared services, components, or utilities.

## Interaction Modes
- CLI commands: `eidos drift`, `eidos validate`, `eidos context`
- Direct Mode spec-code co-evolution in Git commits
- Pair programming with AI agents via Agent Skills and IDE plugins
- TDD implementation with invariant-linked test suites (`pytest`, `vitest`)
