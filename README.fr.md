<p align="center">
  <a href="README.md">English</a> |
  <a href="README.zh-CN.md">简体中文</a> |
  <a href="README.ja.md">日本語</a> |
  <b>Français</b>
</p>

<p align="center">
  <img src="assets/icon.png" alt="TriDock Icon" width="112">
</p>

<p align="center">
  <img src="assets/banner.svg" alt="TriDock — Chaîne d'outils pur Linux pour iOS, Android et HarmonyOS" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Cooooper/tridock/actions/workflows/ci.yml"><img src="https://github.com/Cooooper/tridock/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Cooooper/tridock/releases"><img src="https://img.shields.io/github/v/release/Cooooper/tridock?include_prereleases&color=38BDF8" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <a href="docs/environment.md"><img src="https://img.shields.io/badge/Python-3.10%2B_stdlib_uniquement-3776AB.svg" alt="Python stdlib only"></a>
  <a href="https://codespaces.new/Cooooper/tridock"><img src="https://img.shields.io/badge/Open_in-GitHub_Codespaces-24292F?logo=github" alt="Open in GitHub Codespaces"></a>
</p>

<h3 align="center">Compilez, signez, auditez et installez par USB de vraies applications iOS (<code>.xcodeproj</code> + CocoaPods), Android et HarmonyOS sur Linux pur — sans Mac, sans Xcode et sans dépendance Python externe.</h3>

<p align="center">
  <a href="#démarrage-en-30-secondes"><b>Démarrage rapide</b></a> ·
  <a href="#comparatif"><b>Comparatif</b></a> ·
  <a href="#conçu-pour-les-agents-ia"><b>Agents IA</b></a> ·
  <a href="docs/apps.md"><b>Guide</b></a> ·
  <a href="docs/ios-architecture.md"><b>Cross-compile iOS</b></a> ·
  <a href="ROADMAP.md"><b>Feuille de route</b></a> ·
  <a href="skills/tridock/SKILL.md"><b>Skill Agent</b></a>
</p>

---

<p align="center">
  <img src="assets/demo-terminal.svg" alt="Démo terminal Linux TriDock" width="94%">
</p>

## Pourquoi TriDock ?

Alors qu'Android et HarmonyOS tournent à bas coût sur Linux, iOS impose souvent des runners macOS ~10× plus coûteux et bloque complètement les agents de code IA exécutés dans des sandboxes Linux.

**TriDock cible les applications mobiles de production réelles** : espaces `.xcodeproj` existants avec **400+ CocoaPods** (ObjC / C++ / Swift, frameworks précompilés, bitcode LLVM), projets Android multi-split Gradle et paquets HarmonyOS `hvigorw` — orchestrés uniquement avec la bibliothèque standard Python (`python3 -E -S`).

### Comparatif

| Capacité | **TriDock** | `xtool` | Runners macOS Cloud |
|---|---|---|---|
| **100 % Linux pur (sans Mac ni Xcode)** | **Oui** (`x86_64` & `aarch64`) | Oui (SwiftPM) | Non |
| **`.xcodeproj` + CocoaPods + ObjC/C++/Swift** | **Oui** (`.xcconfig` 4 niveaux, VFS, bitcode) | `Package.swift` uniquement | Oui |
| **Pipeline unifié Android + HarmonyOS** | **Oui** | iOS uniquement | CI séparée |
| **Séparation Build / Signature / Livraison** | **Oui** (nœud de signature isolé, clés `memfd`) | Hôte unique | Souvent partagé |
| **Audit binaire structurel (Mach-O / DEX / HAP)** | **Oui** (le code retour 0 ne suffit jamais) | Basique | Manuel |
| **Installation USB iPhone depuis Linux** | **Oui** (`pymobiledevice3` / `ideviceinstaller`) | Oui | `devicectl` (macOS) |
| **Coût de calcul CI** | **1× (Linux standard)** | 1× (Linux) | **~10× (macOS)** |

---

## Conçu pour les Agents IA

Les agents de développement (Claude Code, Codex, Cursor, OpenCode) s'exécutent dans des conteneurs Linux. TriDock leur fournit des reçus JSON déterministes avec empreintes SHA-256, des diagnostics structurés (`tridock doctor --detail`), zéro dérive `pip` (`python3 -E -S`) et un [Agent Skill](skills/tridock/SKILL.md) prêt à l'emploi.

---

## Démarrage en 30 secondes

```bash
# Installation directe (sans Node)
curl -fsSL https://raw.githubusercontent.com/Cooooper/tridock/main/install.sh | bash

# Ou via Docker
docker run --rm ghcr.io/cooooper/tridock:latest tridock --version
```

Depuis les sources (validation en lecture seule des 3 exemples inclus) :

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

Préparer et vérifier un `iPhoneOS.sdk` autorisé :

```bash
tridock sdk pack --sdk /path/to/iPhoneOS.sdk --out iPhoneOS-min.tar.gz
export TRIDOCK_IOS_SDK=/sdk/iPhoneOS.sdk
tridock sdk inspect --min-os 15.0
```

---

## Documentation, plugins et licence

- **[Guide d'utilisation](docs/apps.md)** · **[Architecture](docs/solution-overview.md)** · **[Compilation croisée iOS](docs/ios-architecture.md)** · **[Environnement](docs/environment.md)** · **[Signature](docs/signing.md)** · **[Distribution & USB](docs/distribution.md)**
- **[Feuille de route](ROADMAP.md)** · **[Contribuer](CONTRIBUTING.md)** · **[Sécurité](SECURITY.md)**
- **Plugins** : toute sous-commande inconnue `tridock <plugin>` délègue automatiquement à `tridock-<plugin>` dans `PATH`.
- **Licence** : [Apache 2.0](LICENSE). TriDock n'inclut ni ne redistribue aucun SDK propriétaire ni certificat de signature.
