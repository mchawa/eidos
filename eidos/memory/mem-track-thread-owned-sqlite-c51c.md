---
type: agent/memory
id: MEM-TRACK-THREAD-OWNED-SQLITE-C51C
title: "Track thread-owned SQLite connections via weakref.ref(Thread), not OS tid"
category: feedback
status: active
summary: "Track per-thread SQLite connections with weakref.ref(threading.current_thread()) rather than threading.get_ident(), because glibc pthreads reuses OS tid values across sequentially joined worker threads."
targets:
  entities:
    - CMP-GRAPH-STORAGE
  paths:
    - src/eidos/core/index/graph/graph_index.py
verified_at: "2026-12-08"
verified_commit: 40b8c1e8b54615f4dd479d659d82d5bab00c9096
---
# Memory: Track thread-owned SQLite connections via weakref.ref(Thread), not OS tid

## Guidance

Store (weakref.ref(threading.current_thread()), conn) tuples in ArchitecturalIndex._conns and prune entries where owner is None or not owner.is_alive() on connection acquisition and close(). Never rely on threading.get_ident() membership in threading.enumerate().

## Why

Portal ThreadingHTTPServer spawns short-lived worker threads whose OS pthread_t ident is rapidly reused by subsequent threads, causing tid-based pruning to misidentify dead connections as live and leak file descriptors.
