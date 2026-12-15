import json
import unittest
from copy import deepcopy
from scripts.blind_rag import ROOT, MODES, prepare, tally


class BlindReviewTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads((ROOT/'results/20261022-raw.json').read_bytes())
        self.dataset = (ROOT/'questions.json').read_bytes()

    def test_unblind_only_complete_unchanged_pairs(self):
        original, key = prepare(self.dataset, self.raw)
        self.assertEqual(len(original), 8)
        edited = deepcopy(original)
        for row in edited:
            self.assertEqual(set(row), {'id', '问题', 'A', 'B', '选择', '依据'})
            row.update(选择=next(k for k,v in key[row['id']].items() if v == MODES[0]), 依据='测试')
        self.assertEqual(tally(original, key, edited)[MODES[0]], 8)
        for invalid in (original, edited[:-1], edited + edited[:1]):
            with self.assertRaises(ValueError):
                tally(original, key, invalid)
        edited[0]['A'] += '改写'
        with self.assertRaises(ValueError):
            tally(original, key, edited)

    def test_missing_arm_fails_closed(self):
        self.raw['answers'] = [a for a in self.raw['answers'] if a['mode'] != MODES[0]]
        with self.assertRaises(ValueError):
            prepare(self.dataset, self.raw)
