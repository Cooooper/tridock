## Summary
<!-- Describe what changed and why -->

## Verification
- [ ] `python3 -E -S -m unittest discover -s tests -v` passes
- [ ] `python3 -E -S -m unittest discover -s portable -v` passes
- [ ] `npm pack --dry-run --json` verified (no proprietary SDKs, certs, or build artifacts)
- [ ] Pure Python standard library only (`python3 -E -S`, Python 3.9–3.14)
- [ ] Non-destructive (does not mutate original SDKs or target repos outside transactional hooks)
