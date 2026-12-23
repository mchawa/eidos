---
type: agent/memory
id: MEM-GUARD-GITHUB-ACTIONS-JOBS-DOWNSTREAM-5AA7
title: Guard GitHub Actions jobs downstream of skipped ancestors
category: feedback
status: active
summary: "In GitHub Actions workflows (.github/workflows/release.yml), never rely on implicit success() on any job whose transitive needs: graph includes a conditionally skipped job (like run-ci)."
targets:
  paths:
    - ".github/workflows/release.yml"
    - ".github/workflows/ci.yml"
verified_at: "2026-12-05"
verified_commit: 45f71cffe328c152a4eb23f03b94f2b6e389ae45
---
# Memory: Guard GitHub Actions jobs downstream of skipped ancestors

## Guidance

In GitHub Actions workflows (.github/workflows/release.yml), never rely on implicit success() on any job whose transitive needs: graph includes a conditionally skipped job (like run-ci). Always write explicit '!cancelled() && needs.`<dep>`.result == '\''success'\''' guards on every downstream job (publish-to-pypi, github-release, deploy-pages, publish-devcontainer-feature).

## Why

GitHub Actions' implicit success() returns false whenever any transitive ancestor job was skipped, which silently skipped publish-to-pypi, github-release, deploy-pages, and publish-devcontainer-feature on the first v0.38.0 release run after verify-ci skipped run-ci.
