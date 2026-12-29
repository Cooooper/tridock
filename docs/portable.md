# Portable Cross-Platform Logic Verification

`portable/` demonstrates verifying shared pure business logic across Java (Android), Objective-C (iOS via GNUstep), and TypeScript/JavaScript (HarmonyOS via Node) on Linux using a single JSON vector contract (`portable/example/cases.json`) with zero mobile SDK downloads.

```bash
bash portable/demo.sh
python3 -E -S -m unittest discover -s portable -v
```
