"""The x509fa assembly: macOS 27 (26B131, donor 25G342) for the VivoBook with the owner's own EFI.
python3 pipeline/tests/test_x509fa_assembly.py"""
import contextlib
import io
import json
from pathlib import Path
import runpy
import unittest

TOP = Path(__file__).resolve().parents[2]
P = runpy.run_path(str(TOP / 'pipeline' / 'patches.py'))
TARGET = TOP / 'pipeline' / 'targets' / 'x509fa.json'
PROFILE = TOP / 'pipeline' / 'profiles' / 'x509fa-efi.json'
ASSEMBLY = TOP / 'pipeline' / 'assemblies' / 'x509fa-26B131.json'
GENERIC = TOP / 'pipeline' / 'assemblies' / 'generic-26B131.json'


class X509faAssembly(unittest.TestCase):
    def setUp(self):
        self.a = json.loads(ASSEMBLY.read_text())

    def test_names_the_x509fa_target_set_and_its_own_repository(self):
        a = self.a
        self.assertEqual((a['target'], a['patch_set'], a['repo']),
                         ('x509fa', 'x509fa-efi', 'store/images/x509fa-26B131'))
        self.assertEqual(a['golden_build'] + '/' + a['donor_build'], '26B131/25G342')
        self.assertEqual(Path(P['set_path'](a['patch_set'])).resolve(),
                         PROFILE.resolve())          # generated: sets/x509fa-efi.txt
        self.assertEqual(P['names'](str(TOP / 'pipeline' / 'sets' / 'x509fa-efi.txt')), P['generate'](str(PROFILE)))

    def test_differs_from_generic_only_in_target_set_and_repository(self):
        g = json.loads(GENERIC.read_text())
        changed = {k for k in set(g) | set(self.a) if g.get(k) != self.a.get(k)}
        self.assertEqual(changed, {'target', 'patch_set', 'repo'})

    def test_has_no_hardware_overlay_like_the_pack_that_applies_no_oclp_patch_sets(self):
        self.assertNotIn('hardware', self.a['inputs'])

    def test_target_and_assembly_agree(self):
        self.assertEqual(json.loads(TARGET.read_text()).get('efi_build', {}).get('base'), 'x509fa')

    def test_plans_with_the_recipe_right_before_hao_opencore(self):
        with contextlib.redirect_stderr(io.StringIO()):
            rows = P['plan'](str(P['set_path'](self.a['patch_set'])), str(TARGET),
                             self.a['golden_build'] + '/' + self.a['donor_build'], locks=None,
                             packs=P['detect_packs'](TARGET, P['load_packs']()), pack_defs=P['load_packs']())
        names = [n for _, n, _ in rows]
        self.assertEqual(names.index('opencore-x509fa') + 1, names.index('hao-opencore'))
        for other in ('opencore-generic', 'opencore-mbp92'):
            self.assertNotIn(other, names)


if __name__ == '__main__':
    unittest.main()
