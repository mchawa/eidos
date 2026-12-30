---
type: agent/memory
id: MEM-WARM-UP-AND-USE-MEDIAN-LATENCY-WITH-9587
title: Warm up and use median latency with instrumented ceilings in timing tests
category: feedback
status: active
summary: "In performance/latency pytest assertions, always warm up SQLite/OS caches once before timing, measure the median of 5 samples (never a single sample), and gate ceilings on is_instrumented ('coverage' in sys.modules or..."
targets:
  paths:
    - tests/test_graph_index.py
    - tests/test_ast_indexer.py
    - tests/test_portal_spike.py
    - tests/test_graph_index_traversal_and_code.py
verified_at: "2026-12-30"
verified_commit: 9c8397a06a7d8363ad842436a11ec944eb5a8282
---
# Memory: Warm up and use median latency with instrumented ceilings in timing tests

## Guidance

In performance/latency pytest assertions, always warm up SQLite/OS caches once before timing, measure the median of 5 samples (never a single sample), and gate ceilings on is_instrumented ('coverage' in sys.modules or sys.gettrace() is not None or bool(os.environ.get('PYTEST_XDIST_WORKER'))) with >=300ms headroom under CI instrumentation.

## Why

Single un-warmed <100ms/<150ms assertions pass locally without coverage/xdist but flaked repeatedly on GitHub Actions runners across Python 3.12-3.14 (test_exit_criteria_resolution_latency, test_spike_b_incremental_dirty_checking_latency, test_spike_a_recursive_cte_k_hop_traversal).
