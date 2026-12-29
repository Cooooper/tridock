import json
from pathlib import Path
import sys
import tempfile
import unittest

from contract import cases, compare, equal, run


class ContractTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.spec = Path(work.name) / 'example.json'
        self.spec.write_text('[{"id":"identity","args":["1"],"expected":1}]')

    def report(self, code='import sys; print(sys.argv[1])'):
        return run(self.spec, self.spec, 'reference', [sys.executable, '-c', code])

    def test_comparison_uses_oracle_not_claim(self):
        report = self.report()
        self.assertEqual(compare(self.spec, [report], ['reference']), [])
        report['results'][0]['actual'] = True
        self.assertEqual(compare(self.spec, [report], ['reference']), [('reference', 'identity')])
        self.assertTrue(equal({'n':[1.0]}, {'n':[1]}))
        self.assertFalse(equal([False], [0]))

    def test_cannot_skip_or_repeat(self):
        report = self.report()
        with self.assertRaises(ValueError):
            compare(self.spec, [report, report], ['reference', 'other'])
        with self.assertRaises(ValueError):
            compare(self.spec, [report], ['reference', 'other'])
        report['results'] = []
        with self.assertRaises(ValueError):
            compare(self.spec, [report], ['reference'])

    def test_reject_mixed_specs(self):
        report = self.report()
        self.spec.write_text(self.spec.read_text().replace('"expected":1','"expected":2'))
        with self.assertRaises(ValueError):
            compare(self.spec, [report], ['reference'])

    def test_reject_invalid_suite(self):
        rows = cases(self.spec)
        for data in [[], rows*2]:
            self.spec.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                cases(self.spec)

    def test_bad_process_and_invalid_output(self):
        for code in ['raise SystemExit(2)', 'print("NaN")', 'print("noise")']:
            report = self.report(code)
            self.assertIn('error', report['results'][0])
            self.assertTrue(compare(self.spec, [report], ['reference']))


if __name__ == '__main__':
    unittest.main()
