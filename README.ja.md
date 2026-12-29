<p align="center">
  <a href="README.md">English</a> |
  <a href="README.zh-CN.md">简体中文</a> |
  <b>日本語</b> |
  <a href="README.fr.md">Français</a>
</p>

# TriDock

**ピュア Linux 向けモバイル 3 プラットフォームビルド・クロスコンパイル・署名・配信ツールチェーン**

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B_標準ライブラリのみ-3776AB.svg)](docs/environment.md)
[![Platforms](https://img.shields.io/badge/Platforms-iOS_%7C_Android_%7C_HarmonyOS-2ea44f.svg)](docs/solution-overview.md)

TriDock は、Python 標準ライブラリのみ（`python3 -E -S`・外部 pip 依存ゼロ）で動作するオーケストレーションツールチェーンです。Mac ハードウェアや Xcode を使わずに、**ピュア Linux 環境**で **iPhoneOS（`arm64-apple-ios`）・Android・HarmonyOS** のモジュールおよびアプリ本体のビルド、テスト、リンク、パッケージング、独立署名、検証付き配信を一貫して実行できます。

**[利用ガイド](docs/apps.md)** · [アーキテクチャ](docs/solution-overview.md) · [iPhoneOS クロスコンパイル](docs/ios-architecture.md) · [Linux 環境と glibc](docs/environment.md) · [独立署名](docs/signing.md) · [配信サーバー](docs/distribution.md) · [Portable 検証](docs/portable.md) · [Agent Skill](skills/tridock/SKILL.md)

---

## TriDock の特長

- **Mac / Xcode 不要のエンドツーエンド Linux ビルド**：Linux（`x86_64` / `aarch64`）上で `arm64-apple-ios` のコンパイル、リンク、リソース処理、IPA 生成、内側からのコード署名（`zsign`）まで完結します。
- **外部 Python 依存ゼロ**：すべての制御スクリプトが `python3 -E -S` の標準ライブラリのみで動作し、CI 環境の再現性を高く保ちます。
- **ビルド・署名・配信の完全分離**：ビルドノードには署名鍵やアップロード資格情報を配置しません。各ステージは不変の成果物と SHA-256 レシート（`appctl plan -> build -> sign -> publish`）で受け渡します。
- **終了コードではなく構造検証で判定**：終了コード `0` を成功の根拠にせず、64-bit Mach-O / `LC_CODE_SIGNATURE`、DEX + `aapt2`、`module.json` + PANDA バイトコードを直接監査します。

---

## パイプライン構成

```mermaid
flowchart LR
    A["apps.json + config.json<br/>階層設定"] --> B["appctl plan<br/>読み取り専用検証"]
    B --> C["appctl build<br/>Linux ビルドノード"]
    C --> D["構造監査<br/>Mach-O / DEX / HAP + SHA-256"]
    D --> E["appctl sign<br/>独立署名ノード"]
    E --> F["appctl publish / distribute<br/>リードバック検証付き配信"]
```

---

## プラットフォーム別機能

| プラットフォーム | 主な機能 | 成果物監査 |
|---|---|---|
| **iPhoneOS（`arm64-apple-ios`）** | 認可済み SDK 検証、コンテンツハッシュ化 `.tbd` 正規化キャッシュ、大文字小文字非区別 Clang VFS オーバーレイ、4 層 Xcode `buildSettings`/`.xcconfig` マージ（`$(inherited)` 対応）、CocoaPods 解決、LLVM Bitcode 実体化、`ld64.lld` / `cctools ld64` リンク、Fat Framework 薄化、Pure-Python `.xcstrings`、AssetKit `Assets.car`（任意）、Framework 開発ヘッダ除去、`zsign` 署名 | 64-bit Mach-O `arm64`、`platform=ios`、`minos`、`LC_CODE_SIGNATURE`、CMS 署名・Entitlements 検証 |
| **Android** | 差分 SDK / Build Tools / Gradle スライス管理、マルチ分割タスク向け `module` 出力絞り込み、無効な `org.gradle.java.home` のホスト JDK 自動フォールバック（JDK 11 / `MaxPermSize` 自動検出）、`-P`/`-D` プロパティ、`apksigner` + `zipalign` | バイナリ `AndroidManifest.xml`、マルチ DEX ヘッダ検証、`aapt2 dump badging`、署名後の非 `META-INF` 一致検証 |
| **HarmonyOS** | 管理対象 HarmonyOS CLI ツール、`ohpm` + `hvigorw`（`hap`/`app`/`hsp`/`har`）、任意の `buildMode`、ビルド中のみ `~/.ohpm/.ohpmrc` / `~/.npmrc` をトランザクション適用し終了時に復元、`-signed`/`-unsigned` ペア重複排除、`hap-sign-tool` 署名 | `module.json` `bundleName`、PANDA `ets/modules.abc`、`resources.index`、OpenSSL CMS `.p7b` 検証 |

---

## クイックスタート

Linux では **Python 3.10+** が必要です（macOS の静的プラン検証・ユニットテストは Python 3.9+ 対応）。

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

tridock --version
tridock appctl --help
tridock env plan ios --backend cross
```

同梱サンプルの 3 プラットフォーム実行計画を確認（読み取り専用・SDK ダウンロードなし）：

```bash
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

---

## 階層設定と CLI オーバーライド

`tridock config` は次の優先順位（低 → 高）で環境設定をマージします：
1. `$TRIDOCK_HOME/config.json`（ノード既定）
2. `<プロジェクトまたは親ディレクトリ>/.tridock.json`（リポジトリ既定）
3. `$TRIDOCK_CONFIG`（明示指定）
4. プロセス環境変数（最優先）

シークレット（`*_TOKEN`、`*_PASSWORD`、`*_SECRET`、`*_PRIVATE_KEY`）の直書きはバリデーションで拒否されます。サンプルは [examples/tridock-config.json](examples/tridock-config.json) を参照してください。

```bash
tridock config init --out "$TRIDOCK_HOME/config.json"
tridock config check
tridock config show
```

`apps.json` を編集せずに、1 回限りのビルドパラメータや一時コンテキストファイル（終了時自動クリーンアップ）を上書きできます：

```bash
tridock appctl build --config "$CFG" --profile "$PROFILE" --project "$PROJECT" \
  --set configuration=Release \
  --build-setting "ASSETCATALOG_COMPILER_APPICON_NAME=AppIconBeta" \
  --env APP_VERSION=1.0.0 \
  --prop channel=beta \
  --workspace-file "build.flag=1" \
  --out "$OUT"
```

---

## 独立署名・配信・プラグイン拡張

- **独立署名**：`tridock appctl sign` / `tridock sign check|apply`（詳細：[docs/signing.md](docs/signing.md)）
- **検証付き配信**：`tridock appctl publish`（`directory` / `https-put` / `adapter`、アップロード後に全バイトと SHA-256 をリードバック検証）および軽量テスト配信サーバー `tridock distribute`（詳細：[docs/distribution.md](docs/distribution.md)）
- **プラグイン拡張**：未定義のサブコマンド `tridock <plugin>` は自動的に `PATH` 上の `tridock-<plugin>` へディスパッチされるため、組織固有のツール連携をオープンソースコアから分離して保守できます。

---

## テスト実行

```bash
python3 -E -S -m unittest discover -s tests -v
python3 -E -S -m unittest discover -s portable -v
npm pack --dry-run --json
```

---

## ライセンスとサードパーティ SDK について

TriDock は [Apache License 2.0](LICENSE) の下で公開されています。

TriDock は各ベンダーのプロプライエタリ SDK や署名証明書を**同梱・再配布しません**。Apple `iPhoneOS.sdk`、Android SDK、HarmonyOS SDK、および署名証明書は、各ベンダーのライセンス規約に従って利用者自身でご用意ください。
