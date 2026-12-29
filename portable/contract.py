"""Run a trusted command per case and compare its JSON value with an oracle."""
import argparse
import hashlib
import json
from pathlib import Path
import math
import subprocess
import sys


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def equal(left, right):
    if type(left) in (int, float) and type(right) in (int, float):
        return left == right and all(type(x) is int or math.isfinite(x) for x in (left, right))
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(equal(x, y) for x, y in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(equal(v, right[k]) for k, v in left.items())
    return left == right


def cases(path):
    rows = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(rows, list) or not rows:
        raise ValueError('expected nonempty list')
    ids = set()
    for row in rows:
        key = row['id']
        if not isinstance(key, str) or not key or key in ids or 'expected' not in row:
            raise ValueError('invalid or duplicate case')
        ids.add(key)
        if not isinstance(row['args'], list) or not all(isinstance(a, str) for a in row['args']):
            raise ValueError('expected string arguments')
    return rows


def run(spec, source, backend, command):
    data = {'contract': digest(spec), 'source': digest(source), 'backend': backend, 'results': []}
    for case in cases(spec):
        row = {'id': case['id'], 'expected': case['expected'], 'pass': False}
        try:
            proc = subprocess.run([*command, *case['args']], capture_output=True,
                                  text=True, timeout=10, check=True)
            value = json.loads(proc.stdout)
            json.dumps(value, allow_nan=False)
            row.update(actual=value, **{'pass': equal(value, case['expected'])})
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            row['error'] = str(exc)
            if isinstance(exc, subprocess.CalledProcessError):
                print(exc.stderr[-1200:], file=sys.stderr)
        data['results'].append(row)
    return data


def compare(spec, reports, required):
    suite = cases(spec)
    seen = set()
    failures = []
    for report in reports:
        backend = report['backend']
        if backend in seen or report['contract'] != digest(spec) or not report['source']:
            raise ValueError('duplicate backend, different contract or missing source')
        seen.add(backend)
        if [r['id'] for r in report['results']] != [c['id'] for c in suite]:
            raise ValueError('incomplete or reordered results')
        for case, result in zip(suite, report['results']):
            if ('error' in result or 'actual' not in result or
                    not equal(result['actual'], case['expected'])):
                failures.append((backend, case['id']))
    if not required or set(required) != seen:
        raise ValueError('unexpected or missing backend')
    return failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('spec', type=Path)
    parser.add_argument('source', type=Path)
    parser.add_argument('backend')
    parser.add_argument('output', type=Path)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command:
        parser.error('missing command')
    data = run(args.spec, args.source, args.backend, args.command)
    args.output.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')
    errors = compare(args.spec, [data], [args.backend])
    print(args.backend, len(data['results']), 'cases, failures', errors)
    return int(bool(errors))


if __name__ == '__main__':
    sys.exit(main())
