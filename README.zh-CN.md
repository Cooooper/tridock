<p align="center">
  <a href="README.md">English</a> |
  <b>简体中文</b> |
  <a href="README.ja.md">日本語</a> |
  <a href="README.fr.md">Français</a>
</p>

# TriDock

**纯 Linux 移动三端构建、交叉编译、独立签名与交付工具链**

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B_纯标准库-3776AB.svg)](docs/environment.md)
[![Platforms](https://img.shields.io/badge/Platforms-iOS_%7C_Android_%7C_HarmonyOS-2ea44f.svg)](docs/solution-overview.md)

TriDock 是一套零第三方 Python 依赖（`python3 -E -S` 纯标准库）的工程编排工具链，用于在 **纯 Linux 环境** 下完成 **iPhoneOS（`arm64-apple-ios`）、Android 与 HarmonyOS** 三端模块及整包的构建、测试、链接、打包、独立签名与可信交付——**无需 Mac 硬件，无需 Xcode**。

**[使用指南](docs/apps.md)** · [分层架构](docs/solution-overview.md) · [iPhoneOS 交叉编译](docs/ios-architecture.md) · [环境与 glibc](docs/environment.md) · [Linux 独立签名](docs/signing.md) · [内测分发](docs/distribution.md) · [跨端逻辑验证](docs/portable.md) · [Agent Skill](skills/tridock/SKILL.md)

---

## 为什么选择 TriDock

传统移动端研发与 CI 往往需要同时维护昂贵的 macOS 构建集群（iOS）与异构 Linux 节点（Android / HarmonyOS），且构建脚本、签名私钥和发布凭据容易混在同一个节点。TriDock 在标准 Linux 节点上统一三端交付流程，并固化严格的安全与产物审计边界：

- **纯 Linux 端到端**：在 Linux（`x86_64` / `aarch64`）上完成 `arm64-apple-ios` 编译、链接、资源处理、IPA 组装与由内向外代码签名，无需 Mac/Xcode。
- **零外部 Python 依赖**：全部编排脚本可在 `python3 -E -S` 下直接运行，不依赖 `pip` 包，避免环境漂移。
- **编译 / 签名 / 交付严格解耦**：编译节点不挂载签名私钥与上传凭据；各阶段通过不可变制品 + `.json` 回执 + SHA-256 摘要交接。
- **以产物实证替代退出码**：退出码为 `0` 不代表交付成功；每个产物必须通过底层结构审计（64 位 Mach-O + `LC_CODE_SIGNATURE`、DEX + `aapt2`、`module.json` + PANDA 字节码）。

---

## 分层架构

```mermaid
flowchart LR
    A["apps.json + config.json<br/>分层配置"] --> B["appctl plan<br/>只读计划校验"]
    B --> C["appctl build<br/>Linux 构建节点"]
    C --> D["产物结构审计<br/>Mach-O / DEX / HAP + SHA-256"]
    D --> E["appctl sign<br/>独立签名节点"]
    E --> F["appctl publish / distribute<br/>回读校验交付"]
```

---

## 三端核心能力

| 平台 | 核心能力 | 产物结构审计 |
|---|---|---|
| **iPhoneOS（`arm64-apple-ios`）** | 授权 SDK 预检、内容哈希 `.tbd` 规范化缓存、大小写不敏感 Clang VFS 覆盖层、4 层 Xcode `buildSettings`/`.xcconfig` 合并（支持 `$(inherited)`）、CocoaPods 解析、LLVM Bitcode 物化、`ld64.lld`/`cctools ld64` 链接、Fat Framework 瘦身、纯 Python `.xcstrings` 编译、可选 AssetKit `Assets.car`、内嵌 Framework 开发头文件剥离、`zsign` 由内向外签名 | 64 位 Mach-O `arm64`、`platform=ios`、`minos`、`LC_CODE_SIGNATURE`、CMS 签名与权限核验 |
| **Android** | 增量 SDK / Build Tools / Gradle 切片部署、多动态分包任务的 `module` 定向产物收敛、失效 `org.gradle.java.home` 自动回退本机 JDK（自动识别 JDK 11 / `MaxPermSize`）、`-P`/`-D` 参数、`apksigner` + 自动 `zipalign` | 二进制 `AndroidManifest.xml`、主/多 DEX 校验、`aapt2 dump badging`、签名前后业务文件逐字节一致 |
| **HarmonyOS** | 受管 HarmonyOS CLI 工具、`ohpm` + `hvigorw`（`hap`/`app`/`hsp`/`har`）、任意 `buildMode`、构建期事务性托管 `~/.ohpm/.ohpmrc` 与 `~/.npmrc` 并在退出后还原、同目录 `-signed`/`-unsigned` 双产物去重、`hap-sign-tool` 签名 | `module.json` `bundleName`、PANDA `ets/modules.abc`、`resources.index`、OpenSSL CMS `.p7b` 校验 |

---

## 快速开始

Linux 环境需 **Python 3.10+**（macOS 可在 Python 3.9+ 下运行静态规划与单元测试）。

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

tridock --version
tridock appctl --help
tridock env plan ios --backend cross
```

验证随仓附带的三端示例计划（只读规划，不下载移动 SDK）：

```bash
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

---

## 分层配置与命令行单次覆盖

### 统一分层配置（`tridock config`）

配置按以下优先级从低到高合并：
1. `$TRIDOCK_HOME/config.json`（节点默认配置）
2. `<工程或祖先目录>/.tridock.json`（仓库级配置）
3. `$TRIDOCK_CONFIG`（显式指定配置文件）
4. 当前进程环境变量（最高优先级，始终生效）

校验器会强制拒绝在配置文件中内联密钥（`*_TOKEN`、`*_PASSWORD`、`*_SECRET`、`*_PRIVATE_KEY`）。配置模板见 [examples/tridock-config.json](examples/tridock-config.json)。

```bash
tridock config init --out "$TRIDOCK_HOME/config.json"
tridock config check
tridock config show
```

### 单次构建覆盖与事务性上下文文件

无需修改 `apps.json` 或污染业务代码仓，可在命令行直接按次覆盖构建参数：

```bash
tridock appctl build --config "$CFG" --profile "$PROFILE" --project "$PROJECT" \
  --set configuration=Release \
  --build-setting "ASSETCATALOG_COMPILER_APPICON_NAME=AppIconBeta" \
  --env APP_VERSION=1.0.0 \
  --prop channel=beta \
  --workspace-file "build.flag=1" \
  --out "$OUT"
```

通过 `workspace_files` / `--workspace-file` 声明的临时上下文文件会在构建期间自动写入并展开模板，构建结束或异常退出时自动删除或还原。

---

## 独立签名与可信交付

```bash
# 1. 在独立签名节点对原件签名（强校验输入摘要与签名后产物）
tridock appctl sign --config "$CFG" --profile "$PROFILE" \
  --receipt "$BUILD_RECEIPT" --receipt-sha256 "$BUILD_RECEIPT_SHA256" \
  --sha256 "$BUILD_SHA256" --signing /run/secrets/signing.json --out "$WORK/signed"

# 2. 交付至目录、HTTPS PUT 或自定义上传适配器，并强制回读完整文件校验 SHA-256
tridock appctl publish --config "$CFG" --profile "$PROFILE" \
  --receipt "$SIGNED_RECEIPT" --receipt-sha256 "$SIGNED_RECEIPT_SHA256" \
  --sha256 "$SIGNED_SHA256" --destination /run/config/destination.json
```

此外，`tridock distribute` 提供轻量级已签名整包内测分发服务（`serve`、`apk|ipa|hap`、`fetch`、`install`、`revoke`），支持双端独立验签与短时下载票据，详见 [docs/distribution.md](docs/distribution.md)。

---

## 外部插件扩展机制

为保持开源核心纯净，任何未知子命令 `tridock <plugin>` 会自动查找并转发给 `PATH` 中的可执行插件 `tridock-<plugin>`。企业或团队专属的依赖管理器、内部发布流均可作为外部插件挂载，无需侵入核心代码。

---

## 运行测试

```bash
# 隔离核心单元测试（禁用 site-packages 与环境变量泄漏）
python3 -E -S -m unittest discover -s tests -v

# Portable 跨端纯逻辑契约测试
python3 -E -S -m unittest discover -s portable -v

# 校验 npm 打包白名单
npm pack --dry-run --json
```

---

## 许可证与第三方 SDK 声明

本项目基于 [Apache License 2.0](LICENSE) 开源。

TriDock **不包含也不再分发** 任何专有平台 SDK 或签名证书材料。用户须自行遵守各厂商许可协议，独立合法获取 Apple `iPhoneOS.sdk`、Android SDK、HarmonyOS SDK 及相应签名证书。
