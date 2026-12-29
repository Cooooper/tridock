<p align="center">
  <a href="README.md">English</a> |
  <b>简体中文</b> |
  <a href="README.ja.md">日本語</a> |
  <a href="README.fr.md">Français</a>
</p>

<p align="center">
  <img src="assets/icon.png" alt="TriDock Icon" width="112">
</p>

<p align="center">
  <img src="assets/banner.svg" alt="TriDock — 纯 Linux 移动三端构建、交叉编译、签名与交付工具链" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Cooooper/tridock/actions/workflows/ci.yml"><img src="https://github.com/Cooooper/tridock/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Cooooper/tridock/releases"><img src="https://img.shields.io/github/v/release/Cooooper/tridock?include_prereleases&color=38BDF8" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <a href="docs/environment.md"><img src="https://img.shields.io/badge/Python-3.10%2B_纯标准库-3776AB.svg" alt="Python stdlib only"></a>
  <a href="https://codespaces.new/Cooooper/tridock"><img src="https://img.shields.io/badge/Open_in-GitHub_Codespaces-24292F?logo=github" alt="Open in GitHub Codespaces"></a>
</p>

<h3 align="center">在纯 Linux 上构建、交叉编译、独立签名、结构审计并 USB 真机安装真实生产级 iOS（<code>.xcodeproj</code> + CocoaPods）、Android 与 HarmonyOS 应用——无需 Mac，无需 Xcode，零第三方 Python 依赖。</h3>

<p align="center">
  <a href="#30-秒快速上手"><b>快速上手</b></a> ·
  <a href="#为什么选择-tridock方案对比"><b>方案对比</b></a> ·
  <a href="#为-ai-coding-agent-而生"><b>AI Agent 支持</b></a> ·
  <a href="docs/apps.md"><b>使用指南</b></a> ·
  <a href="docs/ios-architecture.md"><b>iOS 交叉编译</b></a> ·
  <a href="ROADMAP.md"><b>路线图</b></a> ·
  <a href="skills/tridock/SKILL.md"><b>Agent Skill</b></a>
</p>

---

<p align="center">
  <img src="assets/demo-terminal.svg" alt="TriDock 纯 Linux iOS 构建、签名与 USB 安装演示" width="94%">
</p>

## 为什么做 TriDock？

几乎所有移动团队与 AI Coding Agent 都面临同一堵墙：**Android 与鸿蒙在 Linux 上成本极低，但 iOS 迫使 CI 绑定昂贵的 macOS 构建集群（约为 Linux 机器成本的 10 倍），同时也把运行在 Linux 云沙箱中的 AI Agent 彻底挡在移动端闭环验证之外。**

市面上的 Linux iOS 工具大多仅支持纯 SwiftPM 新项目。**TriDock 专为真实大型生产应用而生**：支持存量 `.xcodeproj` 工程、**400+ CocoaPods**（ObjC / C++ / Swift 混编、预编译静/动态 Framework、LLVM Bitcode 归档）、Android 多动态分包 Gradle 工程以及 HarmonyOS `hvigorw` 工程，且全部编排代码仅依赖 **Python 标准库（`python3 -E -S`）**。

### 生产级实测规模（纯 Linux `x86_64`）

| 维度 | 标准 Linux 节点真实大型工程验证 |
|---|---|
| **大型 iOS 整包（`arm64-apple-ios`）** | **400+ CocoaPods**（ObjC / C++ / Swift 混编）→ 约 230 MB 已签名 IPA，纯 Linux **约 6 分钟**产出（`ld64.lld` + `zsign`） |
| **大型 Android 整包** | 多分包 Gradle 构建 → 约 225 MB 已签名 APK，**约 3.8 分钟**（`apksigner` + `zipalign` + DEX 审计） |
| **大型 HarmonyOS 整包** | `ohpm` + `hvigorw` → 约 400 MB 已签名 HAP，**约 6.6 分钟**（`hap-sign-tool` + PANDA 字节码审计） |
| **CI 算力成本** | 相比 macOS 云构建节点 **降低约 10 倍**（标准 Linux 容器，零 Mac 硬件） |
| **运行依赖** | **0 第三方 pip 包**（Python 3.9–3.14 标准库直接运行） |

---

## 为什么选择 TriDock（方案对比）

| 核心能力 | **TriDock** | `xtool` | macOS 云构建节点 |
|---|---|---|---|
| **100% 纯 Linux 运行（无需 Mac / Xcode）** | **支持**（`x86_64` & `aarch64`） | 支持（SwiftPM 项目） | 不支持（需 macOS） |
| **真实 `.xcodeproj` + CocoaPods + ObjC/C++/Swift** | **支持**（4 层 `.xcconfig`、VFS、Bitcode） | 仅 `Package.swift` | 支持 |
| **Android + HarmonyOS 三端统一编排** | **支持**（统一 CLI 与回执协议） | 仅 iOS | 需拆两套体系 |
| **构建 / 签名 / 交付安全隔离** | **支持**（独立签名节点、`memfd` 内存传私钥） | 单机 | 通常混布 |
| **产物二进制结构审计（Mach-O / DEX / HAP）** | **支持**（拒绝以退出码 0 充当证据） | 基础检查 | 需自建 |
| **Linux 直连 USB 安装到 iPhone** | **支持**（`pymobiledevice3` / `ideviceinstaller`） | 支持 | `devicectl`（仅 macOS） |
| **CI 算力成本** | **1×（标准 Linux）** | 1×（Linux） | **~10×（macOS）** |

---

## 为 AI Coding Agent 而生

如今绝大多数 AI 编程助手（Claude Code、Codex、Cursor、OpenCode、Gemini CLI）运行在 **Linux 容器或云沙箱** 中——它们能写移动端代码，却无法自己编译、链接、签名和验包。

TriDock 让 AI Agent 在 Linux 里直接打通移动端交付闭环：
- **确定性 JSON 契约**：`plan`、`doctor`、`build`、`sign`、`publish` 均输出结构化 JSON 与 SHA-256 回执。
- **分层自愈诊断**：`tridock doctor --detail --no-cache` 精确区分宿主机工具、受管切片和外部 SDK 缺口，避免盲目试错。
- **零环境漂移**：`python3 -E -S` 纯标准库运行，彻底免疫容器内 virtualenv / pip 冲突。
- **内置 Agent Skill**：开箱即用的 [skills/tridock/SKILL.md](skills/tridock/SKILL.md) 与分阶段排障手册。

---

## 30 秒快速上手

### 方式一：零 Node 一键安装（Linux / macOS）

```bash
curl -fsSL https://raw.githubusercontent.com/Cooooper/tridock/main/install.sh | bash
tridock --version
```

### 方式二：Docker 镜像即刻体验

```bash
docker run --rm ghcr.io/cooooper/tridock:latest tridock --version
```

### 方式三：GitHub Codespaces 一键云端打开

点击 [![Open in GitHub Codespaces](https://img.shields.io/badge/Open_in-GitHub_Codespaces-24292F?logo=github)](https://codespaces.new/Cooooper/tridock) 即可进入预装好环境的 Ubuntu 24.04 容器。

### 方式四：源码运行与三端示例验证

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

# 只读验证随仓附带的三端示例计划（不下载移动 SDK）
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

### 准备合规授权的 iPhoneOS SDK（`tridock sdk`）

```bash
# 从已有授权 iPhoneOS.sdk 打包最小化规范 sysroot
tridock sdk pack --sdk /path/to/iPhoneOS.sdk --out iPhoneOS-min.tar.gz

# 在任意 Linux 构建机上自检
export TRIDOCK_IOS_SDK=/sdk/iPhoneOS.sdk
tridock sdk inspect --min-os 15.0
tridock doctor ios --backend cross --detail --no-cache
```

---

## 分层架构

```mermaid
flowchart LR
    A["apps.json + config.json<br/>分层配置"] --> B["appctl plan<br/>只读计划校验"]
    B --> C["appctl build<br/>Linux 构建节点"]
    C --> D["产物结构审计<br/>Mach-O / DEX / HAP + SHA-256"]
    D --> E["appctl sign<br/>独立签名节点"]
    E --> F["appctl publish / distribute<br/>回读校验交付与 USB 真机安装"]
```

---

## 三端核心能力

| 平台 | 核心能力 | 产物结构审计 |
|---|---|---|
| **iPhoneOS（`arm64-apple-ios`）** | `tridock sdk inspect\|pack`、内容哈希 `.tbd` 缓存、大小写不敏感 Clang VFS、4 层 Xcode `buildSettings`/`.xcconfig` 合并、CocoaPods 解析、LLVM Bitcode 物化、`ld64.lld`/`cctools ld64` 链接、Fat Framework 瘦身、纯 Python `.xcstrings`、AssetKit `Assets.car`、AIR Metal 重链接、Framework 开发头文件剥离、`zsign` 由内向外签名 | 64 位 Mach-O `arm64`、`platform=ios`、`minos`、`LC_CODE_SIGNATURE`、CMS 与权限核验 |
| **Android** | 增量 SDK / Build Tools / Gradle 切片、多分包 `module` 定向收敛、失效 `org.gradle.java.home` 自动回退本机 JDK（识别 JDK 11 / `MaxPermSize`）、`-P`/`-D` 参数、`apksigner` + `zipalign` | 二进制 `AndroidManifest.xml`、主/多 DEX 校验、`aapt2 dump badging`、非 `META-INF` 逐字节一致 |
| **HarmonyOS** | 受管 HarmonyOS CLI、`ohpm` + `hvigorw`（`hap`/`app`/`hsp`/`har`）、任意 `buildMode`、构建期事务性托管 `~/.ohpm/.ohpmrc` & `~/.npmrc` 并退出还原、`-signed`/`-unsigned` 双产物去重、`hap-sign-tool` 签名 | `module.json` `bundleName`、PANDA `ets/modules.abc`、`resources.index`、OpenSSL CMS `.p7b` 校验 |

---

## 文档、插件与测试

- **[使用指南](docs/apps.md)** · **[分层架构](docs/solution-overview.md)** · **[iPhoneOS 交叉编译](docs/ios-architecture.md)**
- **[环境与 glibc](docs/environment.md)** · **[Linux 独立签名](docs/signing.md)** · **[内测分发与 USB 安装](docs/distribution.md)** · **[跨端逻辑验证](docs/portable.md)**
- **[路线图](ROADMAP.md)** · **[贡献指南](CONTRIBUTING.md)** · **[安全策略](SECURITY.md)**
- **外部插件扩展**：任何未知子命令 `tridock <plugin>` 自动查找并转发 `PATH` 中的 `tridock-<plugin>`，将团队专属工具链与开源核心彻底解耦。

```bash
python3 -E -S -m unittest discover -s tests -v
python3 -E -S -m unittest discover -s portable -v
```

---

## 许可证与第三方 SDK 声明

本项目基于 [Apache License 2.0](LICENSE) 开源。TriDock **不包含也不再分发** 任何专有平台 SDK 或签名证书；用户须遵守各厂商许可协议自行合法获取。

如果 TriDock 帮你省下了 Mac 集群成本，或打通了 Linux 下的移动端交付，欢迎点亮一颗 **Star**！
