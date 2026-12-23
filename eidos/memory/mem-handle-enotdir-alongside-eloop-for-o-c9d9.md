---
type: agent/memory
id: MEM-HANDLE-ENOTDIR-ALONGSIDE-ELOOP-FOR-O-C9D9
title: Handle ENOTDIR alongside ELOOP for O_DIRECTORY|O_NOFOLLOW and check junctions pre-normpath
category: feedback
status: active
summary: "On Linux, os.open with O_DIRECTORY | O_NOFOLLOW on a symlink raises NotADirectoryError (ENOTDIR), not ELOOP; check both errnos and inspect Windows junctions before os.path.normpath."
targets:
  entities:
    - CMP-PROJECT-RESOLVER
  paths:
    - src/eidos/core/workspace/safe_fs.py
verified_at: "2026-12-11"
verified_commit: 9e10ad8d0a9aee6c313debf3d8141491fb9aac7f
---
# Memory: Handle ENOTDIR alongside ELOOP for O_DIRECTORY|O_NOFOLLOW and check junctions pre-normpath

## Guidance

When opening directories with O_DIRECTORY | O_NOFOLLOW via dir_fd, catch both errno.ELOOP (macOS/BSD) and errno.ENOTDIR (Linux) so symlink swaps translate to the configured error_cls instead of leaking NotADirectoryError. For Windows directory junctions, reject junctioned containment roots and walk uncollapsed path segments before normpath so junc/../other and mount-prefixed paths cannot hide junctions.

## Why

Caught during Stage 2 adversarial review and Linux testing of safe_rmtree in DLT-2026-223-ADD-SAFE-39FD.
