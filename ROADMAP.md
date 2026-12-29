# TriDock Roadmap

TriDock evolves toward a universal, auditable, pure-Linux mobile delivery fabric for both human CI teams and AI coding agents.

## Shipped (`v0.6.x`)
- Pure-Linux `arm64-apple-ios` cross-compilation engine (`.xcodeproj` + CocoaPods + ObjC/C++/Swift + 4-layer `.xcconfig` merge + VFS overlay + LLVM bitcode materialization + `ld64.lld` / `cctools ld64`)
- Pure-Python `.xcstrings`, fixed-layout launch storyboard NIB, optional AssetKit `Assets.car`, cached AIR Metal relinking, Fat framework thinning & dev-header stripping
- Unified Android (Gradle + stale JDK fallback + multi-split module scoping) and HarmonyOS (`ohpm` + `hvigorw` + transactional RC staging + signed-twin deduplication)
- Isolated Linux signing (`zsign` via `memfd`, `apksigner` + `zipalign`, `hap-sign-tool` + OpenSSL CMS) and structural binary auditing (Mach-O, DEX, PANDA)
- `tridock sdk inspect|pack`, Linux USB iPhone install (`pymobiledevice3` / `ideviceinstaller`), layered `tridock config`, `tridock-<plugin>` external plugin discovery, and bundled [Agent Skill](skills/tridock/SKILL.md)

## Next (`v0.7.x`)
- **Swift 6 & Macro Host Ergonomics**: Streamlined pre-compiled Linux SwiftSyntax macro plugin caching and Xcode 16 project format enhancements
- **Expanded Asset & Shader Tooling**: Plug-and-play Linux AssetKit / CAR compiler profiles and deterministic Metal AIR pre-compile manifest workflows
- **Xcode `Package.resolved` / SPM Hybrid Support**: Mixed `.xcodeproj` + CocoaPods + SwiftPM workspace resolution on Linux

## Planned (`v0.8.x`)
- **First-Class MCP Server (`tridock mcp`)**: Native Model Context Protocol interface exposing `plan`, `doctor`, `build`, `audit`, and structured error diagnosis directly to AI coding agents
- **Remote Build Cache**: Content-addressed `.o` / `.swiftmodule` / Pod slice remote caching (S3 / HTTP) for sub-minute incremental Linux iOS builds
- **Linux Device Lab Integration**: Unified `adb` + `hdc` + `pymobiledevice3` USB/network device matrix for automated Linux-hosted smoke tests

## Long-Term (`v1.0`)
- Stable JSON schema contract for `apps.json`, `config.json`, build/sign/publish receipts, and external plugin manifests
- Official reproducible Linux container images (`x86_64` & `aarch64`) on GHCR

Have a workflow you want unlocked on Linux? Open a [Feature Request](CONTRIBUTING.md) or share your project setup!
