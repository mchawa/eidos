---
type: agent/memory
id: MEM-GUARD-WINDOWS-LOCKS-PIDS-UV-6B77
title: Guard Windows advisory locks and optional-dep test coverage
category: feedback
status: active
summary: Never place stdlib-only unit assertions inside pytest.importorskip()-gated tests; lock Windows msvcrt.locking at byte offset 4096 with LK_NBLCK retry for blocking waits.
targets:
  entities:
    - CMP-GRAPH-STORAGE
    - CMP-SEMANTIC-EMBEDDING-ENGINE
  paths:
    - src/eidos/core/index/semantic/__init__.py
    - src/eidos/core/index/graph/storage_locks.py
    - tests/test_semantic_index.py
    - tests/test_index_lock_contention.py
verified_at: "2026-12-30"
verified_commit: bad67bdecd03acd8d46c63ef78486fdf74620b84
---
# Memory: Guard Windows advisory locks and optional-dep test coverage

## Guidance

Never place stdlib-only unit assertions inside pytest.importorskip()-gated tests (Python 3.15 lacks optional onnxruntime wheels, skipping those tests and failing diff-line coverage). On Windows advisory locks (storage_locks._acquire_os_file_lock, index.db.lock, semantic_sync.lock): lock msvcrt.locking at byte offset 4096 so offset-0 PID metadata stays readable without WinError 33, retry msvcrt.LK_NBLCK with a short sleep for blocking=True (never msvcrt.LK_LOCK, which times out after ~10s with EDEADLK during long ONNX syncs), and never fall back to OS PID-liveness probes on lockfiles because recycled PIDs stick status at SYNCING and Windows os.kill(pid, 0) sends CTRL_C_EVENT.

## Why

Caught by windows-latest and Python 3.15 CI runs on a4a0ee5 (Python 3.15 diff-line coverage drop, Windows WinError 33 on offset-0 locks, and stale post-crash PID recycling sticking semantic_sync.lock status); reconciled under DLT-2026-230 after detached background semantic workers were removed and blocking Windows advisory locks switched to LK_NBLCK retry.
