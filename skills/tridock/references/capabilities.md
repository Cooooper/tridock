# Capabilities & Verification Scope

- **Android**: Gradle builds (`assemble<Variant>`, custom `<prefix>Assemble<Variant>`, `bundle<Variant>`), `-P` properties, `-D` system properties, `module` output scoping for multi-split projects, automatic host JDK fallback for stale `gradle.properties` paths, and `aapt2` + DEX verification.
- **HarmonyOS**: `ohpm` + `hvigorw` builds (`hap`, `app`, `hsp`, `har`), arbitrary `buildMode`, transactional `~/.ohpm/.ohpmrc` & `~/.npmrc` registry staging, paired `-signed`/`-unsigned` deduplication, and `module.json` + PANDA bytecode verification.
- **iPhoneOS (`--backend cross`)**: Pure-Linux `arm64-apple-ios` cross-compilation, 4-layer Xcode build settings merge, framework header stripping, `zsign` signing, and 64-bit Mach-O inspection.
- **Plugins**: Mount organization-specific subcommands via `tridock-<plugin>` executables on `PATH`.
