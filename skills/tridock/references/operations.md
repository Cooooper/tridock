# Node Operations & Recovery

- Use `tridock config init|check|show` for layered host/project settings; never inline secrets in JSON configs.
- Isolate concurrent builds with separate `TRIDOCK_HOME`, clean worktrees, and fresh output directories.
- Use `tridock env apply <platform> --offline --strict` to verify cached archive SHA-256 digests with zero downloads.
- Keep signing keys strictly on dedicated signing nodes; never mount signing secrets on build nodes.
