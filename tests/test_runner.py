from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
from scripts import runner


class ContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = ''.join('PASS ' + x + '\n' for x in sorted(runner.CASES))

    def test_zero_duplicate_missing(self):
        for wrong in ['', self.log * 2, 'PASS discount\n', self.log + 'PASS random\n']:
            with self.assertRaises(ValueError):
                runner.validate_tests('android', wrong, self.root)
        self.assertEqual(len(runner.validate_tests('harmony', self.log, self.root)), 4)

    def test_wrong_xctest_result(self):
        folder = self.root / 'results'
        folder.mkdir()
        cases = ''.join('<testcase name="test' + s.capitalize() + '"/>' for s in runner.CASES)
        for extra in ['<error/>', '<failure/>', '<skipped/>', '']:
            (folder / 'FareTests.junit.xml').write_text('<testsuite>' + cases + extra + '</testsuite>')
            if extra:
                with self.assertRaises(ValueError):
                    runner.validate_tests('ios', '', self.root)
            else:
                self.assertEqual(len(runner.validate_tests('ios', '', self.root)), 4)

    def test_empty_product(self):
        (self.root / 'fare.aar').touch()
        with self.assertRaises(ValueError):
            runner.validate_product('android', 'module', self.root)

    def test_clean_work_and_error_propagation(self):
        kit = self.root / 'kit'
        kit.mkdir()
        (kit / 'package.json').write_text(json.dumps({'tridockRelease': {'revision': 'ci-source'}}))
        with patch.object(runner, 'ROOT', kit), patch.object(Path, 'cwd', return_value=self.root):
            (kit / 'scripts').mkdir()
            # Exit 0 with no fresh product must still fail.
            (kit / 'scripts/android.sh').write_text('exit 0')
            (self.root / 'out/android/stale').mkdir(parents=True)
            (self.root / 'out/android/stale/fare.aar').write_bytes(b'stale')
            self.assertFalse(runner.run('android', 'verify', runner.environment(), False))
            (kit / 'scripts/android.sh').write_text('exit 13')
            self.assertFalse(runner.run('android', 'verify', runner.environment(), False))
            reports = list(self.root.glob('out/android/*/report.json'))
            self.assertEqual(len(reports), 2)
            self.assertFalse((kit / 'out').exists())
            for report in reports:
                self.assertEqual(json.loads(report.read_text())['revision'], 'ci-source')

    def test_no_unrequested_runtime(self):
        with patch.object(runner, 'ROOT', self.root):
            with self.assertRaises(ValueError):
                runner.run('ios', 'verify', runner.environment(), False)
