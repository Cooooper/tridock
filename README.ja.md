<p align="center">
  <a href="README.md">English</a> |
  <a href="README.zh-CN.md">简体中文</a> |
  <b>日本語</b> |
  <a href="README.fr.md">Français</a>
</p>

<p align="center">
  <img src="assets/icon.png" alt="TriDock Icon" width="112">
</p>

<p align="center">
  <img src="assets/banner.svg" alt="TriDock — ピュア Linux モバイルビルド・署名・配信ツールチェーン" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Cooooper/tridock/actions/workflows/ci.yml"><img src="https://github.com/Cooooper/tridock/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Cooooper/tridock/releases"><img src="https://img.shields.io/github/v/release/Cooooper/tridock?include_prereleases&color=38BDF8" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <a href="docs/environment.md"><img src="https://img.shields.io/badge/Python-3.10%2B_標準ライブラリのみ-3776AB.svg" alt="Python stdlib only"></a>
  <a href="https://codespaces.new/Cooooper/tridock"><img src="https://img.shields.io/badge/Open_in-GitHub_Codespaces-24292F?logo=github" alt="Open in GitHub Codespaces"></a>
</p>

<h3 align="center">Mac も Xcode も不要。ピュア Linux 上で大規模 iOS（<code>.xcodeproj</code> + CocoaPods）・Android・HarmonyOS アプリをビルド・署名・構造監査・USB 実機インストールまで完結。</h3>

<p align="center">
  <a href="#30-秒クイックスタート"><b>クイックスタート</b></a> ·
  <a href="#比較表"><b>比較</b></a> ·
  <a href="#ai-コーディングエージェント向け設計"><b>AI エージェント</b></a> ·
  <a href="docs/apps.md"><b>利用ガイド</b></a> ·
  <a href="docs/ios-architecture.md"><b>iOS クロスコンパイル</b></a> ·
  <a href="ROADMAP.md"><b>ロードマップ</b></a> ·
  <a href="skills/tridock/SKILL.md"><b>Agent Skill</b></a>
</p>

---

<p align="center">
  <img src="assets/demo-terminal.svg" alt="TriDock Linux iOS ビルド・署名・USB インストールデモ" width="94%">
</p>

## TriDock が解決する課題

Android や HarmonyOS は安価な Linux でビルドできる一方、iOS は高価な macOS ランナー（Linux の約 10 倍のコスト）への依存を強制し、Linux コンテナ上で動作する AI コーディングエージェントのモバイル検証を阻んでいました。

TriDock は **既存の `.xcodeproj` + 400 以上の CocoaPods（ObjC / C++ / Swift 混在）** を含む本番規模の iOS アプリと Android・HarmonyOS アプリを、**外部 pip 依存ゼロの Python 標準ライブラリ（`python3 -E -S`）** で統合オーケストレーションします。

### 比較表

| 機能 | **TriDock** | `xtool` | macOS クラウドランナー |
|---|---|---|---|
| **100% ピュア Linux（Mac / Xcode 不要）** | **対応**（`x86_64` / `aarch64`） | 対応（SwiftPM のみ） | 非対応 |
| **既存 `.xcodeproj` + CocoaPods + ObjC/C++/Swift** | **対応**（4 層 `.xcconfig`・VFS・Bitcode） | `Package.swift` のみ | 対応 |
| **Android + HarmonyOS 統合パイプライン** | **対応** | iOS のみ | 別管理 |
| **ビルド / 署名 / 配信の分離セキュリティ** | **対応**（独立署名ノード・`memfd` 鍵渡し） | 単一ホスト | 混在しがち |
| **バイナリ構造監査（Mach-O / DEX / HAP）** | **対応**（終了コード 0 を根拠にしない） | 簡易 | 手動構築 |
| **Linux からの iPhone USB インストール** | **対応**（`pymobiledevice3` / `ideviceinstaller`） | 対応 | `devicectl`（macOS） |
| **CI 計算コスト** | **1×（標準 Linux）** | 1×（Linux） | **約 10×（macOS）** |

---

## AI コーディングエージェント向け設計

Claude Code・Codex・Cursor・OpenCode などの AI エージェントは主に Linux サンドボックスで動作します。TriDock は決定的な JSON レシート、層別診断（`tridock doctor --detail`）、依存関係ドリフトのない `python3 -E -S` 実行、そして同梱の [Agent Skill](skills/tridock/SKILL.md) により、エージェント単独でのモバイルビルド〜署名検証を可能にします。

---

## 30 秒クイックスタート

```bash
# ワンライナーインストール（Node 不要）
curl -fsSL https://raw.githubusercontent.com/Cooooper/tridock/main/install.sh | bash

# または Docker で即実行
docker run --rm ghcr.io/cooooper/tridock:latest tridock --version
```

ソースから 3 プラットフォームのサンプル計画を検証（読み取り専用・SDK ダウンロードなし）：

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

認可済み `iPhoneOS.sdk` の準備と検証：

```bash
tridock sdk pack --sdk /path/to/iPhoneOS.sdk --out iPhoneOS-min.tar.gz
export TRIDOCK_IOS_SDK=/sdk/iPhoneOS.sdk
tridock sdk inspect --min-os 15.0
```

---

## ドキュメント・拡張・ライセンス

- **[利用ガイド](docs/apps.md)** · **[アーキテクチャ](docs/solution-overview.md)** · **[iPhoneOS クロスコンパイル](docs/ios-architecture.md)** · **[環境と glibc](docs/environment.md)** · **[独立署名](docs/signing.md)** · **[配信と USB インストール](docs/distribution.md)**
- **[ロードマップ](ROADMAP.md)** · **[コントリビュート](CONTRIBUTING.md)** · **[セキュリティ](SECURITY.md)**
- **プラグイン拡張**：未定義コマンド `tridock <plugin>` は自動的に `PATH` 上の `tridock-<plugin>` へ転送されます。
- **ライセンス**：[Apache License 2.0](LICENSE)。TriDock は各ベンダーのプロプライエタリ SDK や署名証明書を同梱・再配布しません。
