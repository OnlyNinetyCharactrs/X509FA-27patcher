"""The VivoBook X509FA bring-up profile stays on the proven generic PC path."""
import json
from pathlib import Path
import runpy
import unittest

TOP = Path(__file__).resolve().parents[2]
P = runpy.run_path(str(TOP / 'pipeline' / 'patches.py'))
PROFILE = TOP / 'pipeline' / 'profiles' / 'vivobook-x509fa.json'
SET = TOP / 'pipeline' / 'sets' / 'vivobook-x509fa.txt'


class VivoBookX509FAProfile(unittest.TestCase):
    def test_is_an_unreleased_generic_bringup_profile(self):
        profile = json.loads(PROFILE.read_text())
        self.assertEqual(profile['target'], 'generic')
        self.assertEqual(profile['packs'], ['generic'])
        self.assertEqual(profile['recipes'], [])
        self.assertNotIn('release', profile)
        self.assertIn('not yet a hardware-specific target', profile['comment'])

    def test_generates_the_committed_set(self):
        self.assertEqual(P['generate'](str(PROFILE)), P['names'](str(SET)))
        self.assertEqual(P['generate'](str(PROFILE)), P['generate'](str(TOP / 'pipeline' / 'profiles' / 'generic.json')))

    def test_does_not_claim_hardware_acceleration_or_wireless_support(self):
        profile = json.loads(PROFILE.read_text())
        self.assertEqual(profile['target'], 'generic')
        target = json.loads((TOP / 'pipeline' / 'targets' / 'generic.json').read_text())
        self.assertEqual(target['facts']['gpu'], [])
        self.assertEqual(target['facts']['firmware'], 'none')


if __name__ == '__main__':
    unittest.main()
