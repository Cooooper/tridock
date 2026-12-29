"""Compare reports from independent runners against one trusted case file."""
import argparse
import json
from pathlib import Path
from contract import compare, cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('spec', type=Path)
    parser.add_argument('reports', nargs='+', type=Path)
    parser.add_argument('--require', nargs='+', required=True)
    args = parser.parse_args()
    reports = [json.loads(path.read_text()) for path in args.reports]
    failures = compare(args.spec, reports, args.require)
    print(json.dumps({'backends': args.require, 'cases': len(cases(args.spec)),
                      'failures': failures}, indent=2))
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
