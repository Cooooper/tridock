<p align="center">
  <a href="README.md">English</a> |
  <a href="README.zh-CN.md">简体中文</a> |
  <a href="README.ja.md">日本語</a> |
  <b>Français</b>
</p>

# TriDock

**Chaîne d'outils pur Linux pour la compilation, la signature et la distribution mobiles (iOS, Android, HarmonyOS)**

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B_stdlib_uniquement-3776AB.svg)](docs/environment.md)
[![Platforms](https://img.shields.io/badge/Platforms-iOS_%7C_Android_%7C_HarmonyOS-2ea44f.svg)](docs/solution-overview.md)

TriDock est une chaîne d'orchestration sans aucune dépendance Python externe (`python3 -E -S`, bibliothèque standard uniquement) permettant de compiler, tester, lier, empaqueter, signer et distribuer des modules et applications complètes **iPhoneOS (`arm64-apple-ios`), Android et HarmonyOS** sur **Linux pur** — sans matériel Mac ni Xcode.

**[Guide d'utilisation](docs/apps.md)** · [Architecture](docs/solution-overview.md) · [Compilation croisée iPhoneOS](docs/ios-architecture.md) · [Environnement & glibc](docs/environment.md) · [Signature Linux](docs/signing.md) · [Distribution](docs/distribution.md) · [Vérification Portable](docs/portable.md) · [Skill Agent](skills/tridock/SKILL.md)

---

## Pourquoi TriDock

- **100 % Linux de bout en bout** : compilation `arm64-apple-ios`, édition de liens, traitement des ressources, assemblage IPA et signature de l'intérieur vers l'extérieur (`zsign`) sur Linux (`x86_64` et `aarch64`), sans Mac ni Xcode.
- **Zéro dépendance Python tierce** : chaque script s'exécute proprement sous `python3 -E -S`, éliminant toute dérive d'environnement CI.
- **Séparation stricte Build / Signature / Livraison** : les nœuds de compilation n'accèdent jamais aux clés de signature ni aux jetons de publication ; chaque étape transmet un artefact immuable accompagné d'un reçu SHA-256 (`appctl plan -> build -> sign -> publish`).
- **Preuve structurelle plutôt que code de sortie** : un code retour `0` ne suffit jamais ; chaque paquet est audité en profondeur (Mach-O 64 bits + `LC_CODE_SIGNATURE`, DEX + `aapt2`, `module.json` + bytecode PANDA).

---

## Architecture du pipeline

```mermaid
flowchart LR
    A["apps.json + config.json<br/>Configuration en couches"] --> B["appctl plan<br/>Validation en lecture seule"]
    B --> C["appctl build<br/>Nœud de build Linux"]
    C --> D["Audit structurel<br/>Mach-O / DEX / HAP + SHA-256"]
    D --> E["appctl sign<br/>Nœud de signature isolé"]
    E --> F["appctl publish / distribute<br/>Livraison vérifiée par relecture"]
```

---

## Capacités par plateforme

| Plateforme | Fonctionnalités clés | Audit des artefacts |
|---|---|---|
| **iPhoneOS (`arm64-apple-ios`)** | Inspection du SDK autorisé, cache de normalisation `.tbd`, overlay VFS Clang insensible à la casse, fusion `buildSettings`/`.xcconfig` sur 4 niveaux avec `$(inherited)`, résolution CocoaPods, matérialisation du bitcode LLVM, liaison `ld64.lld` / `cctools ld64`, amincissement des frameworks Fat, compilateur `.xcstrings` en Python pur, AssetKit `Assets.car` (optionnel), suppression des en-têtes de dev des frameworks, signature `zsign` | Mach-O 64 bits `arm64`, `platform=ios`, `minos`, `LC_CODE_SIGNATURE`, vérification CMS et entitlements |
| **Android** | Provisionnement incrémental des tranches SDK / Build Tools / Gradle, ciblage `module` pour les tâches multi-split, repli automatique sur un JDK hôte valide si `org.gradle.java.home` est obsolète (détection JDK 11 / `MaxPermSize`), propriétés `-P`/`-D`, `apksigner` + `zipalign` | `AndroidManifest.xml` binaire, en-têtes DEX, `aapt2 dump badging`, intégrité octet par octet hors `META-INF` |
| **HarmonyOS** | Outils CLI HarmonyOS gérés, `ohpm` + `hvigorw` (`hap`/`app`/`hsp`/`har`), `buildMode` arbitraire, mise en place transactionnelle de `~/.ohpm/.ohpmrc` et `~/.npmrc` avec restauration en sortie, déduplication `-signed`/`-unsigned`, signature `hap-sign-tool` | `module.json` (`bundleName`), bytecode PANDA `ets/modules.abc`, `resources.index`, validation OpenSSL CMS `.p7b` |

---

## Démarrage rapide

Nécessite **Python 3.10+** sous Linux (ou Python 3.9+ sous macOS pour la planification statique et les tests unitaires).

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

tridock --version
tridock appctl --help
tridock env plan ios --backend cross
```

Valider les trois plans d'exemple fournis (lecture seule, aucun téléchargement de SDK) :

```bash
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

---

## Configuration en couches et surcharges CLI

`tridock config` fusionne les paramètres du moins prioritaire au plus prioritaire :
1. `$TRIDOCK_HOME/config.json` (valeurs par défaut du nœud)
2. `<projet-ou-parent>/.tridock.json` (valeurs du dépôt)
3. `$TRIDOCK_CONFIG` (fichier explicite)
4. Variables d'environnement du processus (toujours prioritaires)

Les secrets en clair (`*_TOKEN`, `*_PASSWORD`, `*_SECRET`, `*_PRIVATE_KEY`) sont rejetés lors de la validation. Voir [examples/tridock-config.json](examples/tridock-config.json).

```bash
tridock config init --out "$TRIDOCK_HOME/config.json"
tridock config check
tridock config show
```

Surchargez les options par exécution sans modifier `apps.json` ni salir votre dépôt (les fichiers `workspace_files` sont nettoyés automatiquement en fin de build) :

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

## Signature indépendante, livraison et plugins

- **Signature isolée** : `tridock appctl sign` / `tridock sign check|apply` (voir [docs/signing.md](docs/signing.md)).
- **Livraison vérifiée** : `tridock appctl publish` (`directory`, `https-put`, `adapter` avec relecture SHA-256 complète) et serveur léger de test interne `tridock distribute` (voir [docs/distribution.md](docs/distribution.md)).
- **Modèle de plugins** : toute sous-commande inconnue `tridock <plugin>` est automatiquement déléguée à un exécutable `tridock-<plugin>` présent dans `PATH`, gardant les adaptations propriétaires hors du cœur open source.

---

## Tests

```bash
python3 -E -S -m unittest discover -s tests -v
python3 -E -S -m unittest discover -s portable -v
npm pack --dry-run --json
```

---

## Licence et SDK tiers

TriDock est distribué sous licence [Apache 2.0](LICENSE).

TriDock **n'inclut ni ne redistribue** aucun SDK propriétaire ni certificat de signature. Les utilisateurs doivent se procurer indépendamment `iPhoneOS.sdk` d'Apple, le SDK Android, les outils SDK HarmonyOS et leurs certificats de signature conformément aux licences de chaque éditeur.
