---
type: agent/memory
id: MEM-CHECK-OS-STAT-ALONGSIDE-OS-LSTAT-IN-2277
title: Check os.stat alongside os.lstat in os.supports_dir_fd on Python 3.11
category: feedback
status: archived
summary: CPython 3.11 omits os.lstat from os.supports_dir_fd even though fstatat dir_fd works; check (os.lstat in os.supports_dir_fd or os.stat in os.supports_dir_fd) in safe_fs.py.
targets:
  entities:
    - CMP-PROJECT-RESOLVER
  paths:
    - src/eidos/core/workspace/safe_fs.py
verified_at: "2026-12-13"
verified_commit: 910e323a28bb1633e49de3175f3ff28bdc9640ca
---
# Memory: Check os.stat alongside os.lstat in os.supports_dir_fd on Python 3.11

## Guidance

When gating POSIX dir_fd-based filesystem routines in safe_fs.py, always check (os.lstat in os.supports_dir_fd or os.stat in os.supports_dir_fd) instead of os.lstat in os.supports_dir_fd alone.

## Why

CPython 3.11 did not register os.lstat in os.supports_dir_fd until Python 3.12 (gh-94102), causing _SUPPORTS_SAFE_FD to evaluate False on Python 3.11 Linux and silently fall back to the non-fd tree remover.

## Archive Note

Retired POSIX dir_fd safe_rmtree implementation under DLT-2026-250-SIMPLIFY-PROPORTIONAL-5761 and DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE.
