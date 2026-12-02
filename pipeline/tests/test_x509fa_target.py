"""pipeline/targets/x509fa.json: the committed hardware facts, reasons and pins, against the sanitized copy of the EFI's config."""
import json
from pathlib import Path
import plistlib
import runpy
import subprocess
import sys
import tempfile
import unittest

TOP = Path(__file__).resolve().parents[2]
PATCHES = runpy.run_path(str(TOP/'pipeline/patches.py'))
REASONS = runpy.run_path(str(TOP/'patches/hao-opencore/src/config_reasons.py'))
MODULE = runpy.run_path(str(TOP/'tools/x509fa-efi/x509fa_efi.py'))
TARGET = json.loads((TOP/'pipeline/targets/x509fa.json').read_text())
DATA = TARGET['platform_data']
GOLDEN = plistlib.loads((TOP/'tools/x509fa-efi/tests/golden/config.sans-identity.plist').read_bytes())


class Hardware(unittest.TestCase):
    def test_target_is_well_formed(self):
        self.assertEqual(PATCHES['target_problems'](TARGET), [])
        self.assertEqual(TARGET['efi_build']['base'], 'x509fa')
        self.assertNotIn('generic', TARGET)          # not the generic baseline
        self.assertNotIn('board_id', TARGET)         # non-Apple firmware: no pack detects it by board id
        self.assertNotIn('opencore_generic', DATA)

    def test_facts_the_owner_reported(self):
        hardware = TARGET['facts']['hardware']
        self.assertEqual((hardware['machine'], hardware['bios']), ('ASUS VivoBook X509FA', 'X509FA.306'))
        pci = {d['role']: d for d in hardware['pci']}
        self.assertEqual({r: d['id'] for r, d in pci.items()}, {
            'host bridge': '8086:3E34', 'graphics': '8086:3EA0', 'LPC bridge': '8086:9D84',
            'HD Audio controller': '8086:9DC8', 'SMBus': '8086:9DA3', 'Wi-Fi': '8086:2725'})
        self.assertEqual(pci['graphics']['subsystem'], '1043:1961')
        self.assertEqual(pci['Wi-Fi']['subsystem'], '8086:0024')
        self.assertIn('AX210', pci['Wi-Fi']['name'])
        self.assertEqual(len(hardware['audio']), 2)

    def test_facts_requires_checks_against(self):
        facts = PATCHES['target_facts'](TARGET)
        self.assertEqual((facts['model'], facts['firmware'], facts['gpu']), ('MacBookPro15,2', 'none', {'intel-cfl'}))
        self.assertIn('intel-cfl', PATCHES['GPUS'])
        for feature in ('avx1.0', 'avx2', 'fma', 'bmi2', 'sse4.2'):
            self.assertIn(feature, facts['cpu'])

    def test_the_graphics_path_in_the_facts_is_the_one_the_config_sets(self):
        path = next(d['path'] for d in TARGET['facts']['hardware']['pci'] if d['role'] == 'graphics')
        self.assertIn(path, GOLDEN['DeviceProperties']['Add'])


class Reasons(unittest.TestCase):
    def reasons(self):
        return REASONS['load_reasons'](data=DATA)

    def test_every_element_has_a_reason_and_none_is_generic_only(self):
        lacking = REASONS['missing'](GOLDEN, self.reasons(), DATA)
        self.assertEqual(lacking, [])

    def test_no_reason_of_the_target_is_dead(self):
        elements = set(REASONS['elements'](GOLDEN))
        self.assertEqual(sorted(set(DATA['opencore_reasons']) - elements), [])

    def test_untraced_reasons_say_what_is_missing(self):
        untraced = {k: v for k, v in DATA['opencore_reasons'].items() if v.startswith('UNTRACED:')}
        self.assertGreater(len(untraced), 10)
        for key, text in untraced.items():
            self.assertGreater(len(text), 60, key)

    def test_the_config_check_accepts_the_config_with_its_kext_pins(self):
        """What hao-opencore's `config_reasons.py check CONFIG --kexts ...` needs: a provenance for every enabled bundle."""
        bundles = {k['BundlePath'].split('/Contents/')[0] for k in GOLDEN['Kernel']['Add'] if k['Enabled']}
        self.assertEqual(sorted(bundles), sorted(DATA['kext_provenance']))


class HaoOpencoreFacts(unittest.TestCase):
    """What the reasons and the README say about hao-opencore, proven by running the script apply.sh runs on the config."""
    APPLE = '7C436110-AB2A-4BBB-A880-FE41995C9F82'

    @staticmethod
    def script():
        text = (TOP/'patches/hao-opencore/apply.sh').read_text()
        return text.split("<<'PYCONFIG'\n", 1)[1].split('\nPYCONFIG', 1)[0]

    def run_script(self, config):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'config.plist'
            path.write_bytes(plistlib.dumps(config))
            subprocess.run([sys.executable, '-I', '-', str(path)], input=self.script().encode(), check=True,
                           capture_output=True)
            return plistlib.loads(path.read_bytes())

    def test_it_keeps_the_references_alcid_and_drops_only_its_own_list(self):
        reference = plistlib.loads((TOP/'tools/x509fa-efi/tests/golden/config.sans-identity.plist').read_bytes())
        before = reference['NVRAM']['Add'][self.APPLE]['boot-args'].split()
        self.assertEqual(before, ['-v', 'keepsyms=1', 'debug=0x100', 'alcid=48', 'revpatch=sbvmm'])
        after = self.run_script(reference)['NVRAM']['Add'][self.APPLE]['boot-args'].split()
        self.assertIn('alcid=48', after)                                    # kept: it only drops the arguments it lists
        self.assertEqual([a for a in before if a in after], ['keepsyms=1', 'alcid=48', 'revpatch=sbvmm'])
        self.assertEqual([a for a in before if a not in after], ['-v', 'debug=0x100'])   # its end-user list
        self.assertEqual(after[-4:], ['-lilubetaall', 'amfi_get_out_of_my_way=1', 'amfi_force_policy=8', 'auxKCAtBoot=false'])
        self.assertNotIn('ipc_control_port_options=0', after)               # it relies on the base config for this one

    def test_it_does_not_set_sip(self):
        reference = plistlib.loads((TOP/'tools/x509fa-efi/tests/golden/config.sans-identity.plist').read_bytes())
        self.assertEqual(reference['NVRAM']['Add'][self.APPLE]['csr-active-config'], b'\x00\x00\x00\x00')
        self.assertEqual(self.run_script(reference)['NVRAM']['Add'][self.APPLE]['csr-active-config'], b'\x00\x00\x00\x00')

    def test_the_target_reasons_say_so(self):
        reasons = DATA['opencore_reasons']
        csr = reasons['nvram-add:%s:csr-active-config=00000000' % self.APPLE]
        self.assertIn('does not set csr-active-config', csr)
        self.assertNotIn('replaces', csr)
        alc = reasons['kext:AppleALC.kext']
        self.assertIn('keeps boot arguments it does not know', alc)
        self.assertNotIn('is a boot-arg that hao-opencore replaces', alc)


class Pins(unittest.TestCase):
    PINS = DATA['x509fa_efi']

    def test_the_pins_are_those_of_the_golden_config(self):
        self.assertEqual(self.PINS['schema'], 1)
        self.assertEqual(self.PINS['config'], MODULE['config_pins'](GOLDEN))
        self.assertEqual(self.PINS['quirks'], MODULE['quirk_pins'](GOLDEN))
        self.assertEqual(self.PINS['device_properties'], MODULE['device_pins'](GOLDEN))

    def test_the_golden_config_holds_no_identity(self):
        generic = GOLDEN['PlatformInfo']['Generic']
        self.assertEqual({k: generic[k] for k in MODULE['GENERIC_IDENTITY']},
                         {'SystemSerialNumber': '', 'MLB': '', 'SystemUUID': '', 'ROM': b''})
        self.assertEqual(MODULE['sanitized'](GOLDEN), GOLDEN)

    def test_every_enabled_file_is_pinned_or_pending(self):
        known = set(self.PINS['files']) | set(self.PINS['pending'])
        for section, key, folder in MODULE['ENTRIES']:
            for item in GOLDEN[section][key]:
                if item['Enabled']:
                    self.assertIn('%s/%s' % (folder, item['Path']), known)

    def test_nothing_is_pending(self):
        """The strict build needs it: every file of the EFI is pinned (the three first-pending files were restored)."""
        self.assertEqual(self.PINS['pending'], {})
        for path in ('EFI/OC/ACPI/SSDT-XOSI.aml',):
            self.assertIn(path, self.PINS['files'])
        self.assertIn('Contents/MacOS/AppleALC', DATA['kext_provenance']['AppleALC.kext']['files'])
        self.assertIn('Contents/Info.plist', DATA['kext_provenance']['VoodooPS2Controller.kext']['files'])

    def test_pending_files_are_not_also_pinned(self):
        pending = self.PINS['pending']
        self.assertTrue(all(isinstance(why, str) and why for why in pending.values()))
        for path in pending:
            self.assertNotIn(path, self.PINS['files'])
            parts = path.split('/')
            if path.startswith('EFI/OC/Kexts/'):
                bundle, inside = parts[3], '/'.join(parts[4:])
                self.assertNotIn(inside, DATA['kext_provenance'][bundle]['files'])
        self.assertNotIn('EFI/OC/Config.plist', self.PINS['files'])        # the config is pinned without its identity
        self.assertNotIn('EFI/OC/config.plist', self.PINS['files'])

    def test_kext_provenance_entries(self):
        for name, entry in DATA['kext_provenance'].items():
            self.assertEqual(entry['kind'], 'user-efi', name)
            self.assertTrue(entry['files'], name)
            for path, sha in entry['files'].items():
                self.assertRegex(sha, r'^[0-9a-f]{64}$', '%s/%s' % (name, path))

    def test_files_that_hold_secrets_are_pinned_redacted_and_never_whole(self):
        """The reference view (x509fa_efi.kexts) pins a secret-bearing file redacted, never whole; no hash of the whole file."""
        kexts = DATA['x509fa_efi']['kexts']
        for bundle, inside in MODULE['REDACTED_FILES'].items():
            for path, keys in inside.items():
                self.assertNotIn(path, kexts[bundle]['files'], 'a whole-file hash of %s/%s' % (bundle, path))
                pinned = kexts[bundle]['redacted'][path]
                self.assertEqual((pinned['rule'], pinned['keys']), ('plist-redact', list(keys)))
                self.assertRegex(pinned['sha256'], r'^[0-9a-f]{64}$')
                self.assertRegex(pinned['blanked_sha256'], r'^[0-9a-f]{64}$')
                self.assertNotEqual(pinned['sha256'], pinned['blanked_sha256'])
        self.assertEqual({n: sorted(e['redacted']) for n, e in kexts.items() if 'redacted' in e},
                         {'itlwm.kext': ['Contents/Info.plist']})
        self.assertEqual(sorted(kexts['itlwm.kext']['files']), ['Contents/MacOS/itlwm'])
        text = json.dumps(TARGET)
        for word in ('"ssid"', '"password"'):
            self.assertEqual(text.count(word), 1, word)         # only in the rule's list of keys to redact

    def test_the_assembly_view_is_derived_from_the_reference_view(self):
        """kext_provenance (what hao-opencore checks at assembly) = the reference's kext pins with a redacted file pinned
        whole as its blanked bytes, which opencore-x509fa writes; it holds no redaction and no secret."""
        self.assertEqual(DATA['kext_provenance'], MODULE['assembly_provenance'](DATA['x509fa_efi']['kexts']))
        blanked = DATA['x509fa_efi']['kexts']['itlwm.kext']['redacted']['Contents/Info.plist']['blanked_sha256']
        self.assertEqual(DATA['kext_provenance']['itlwm.kext']['files']['Contents/Info.plist'], blanked)
        self.assertEqual([n for n, e in DATA['kext_provenance'].items() if 'redacted' in e], [])

    def test_upstream_claims_are_those_of_hao_opencores_pins(self):
        """A kext claiming an upstream origin has exactly hao-opencore's pinned files; the claim is those pins' words."""
        base = MODULE['known_pins']()
        claimed = {n: e['upstream'] for n, e in DATA['kext_provenance'].items() if 'upstream' in e}
        self.assertEqual(sorted(claimed), ['BlueToolFixup.kext', 'Lilu.kext', 'VirtualSMC.kext'])
        for name, claim in claimed.items():
            self.assertEqual(DATA['kext_provenance'][name]['files'], base[name]['files'], name)
            self.assertEqual(claim['pin'], name)
            self.assertEqual(claim['kind'], base[name]['kind'])
            self.assertEqual(claim.get('release'), base[name].get('release'))
            self.assertEqual(claim.get('source'), base[name].get('source'))

    def test_the_opencore_provenance_names_pinned_files(self):
        listed = [p for paths in self.PINS['opencore']['matches'].values() for p in paths]
        self.assertEqual(sorted(listed), sorted(p for p in self.PINS['files'] if p.endswith('.efi')))
        self.assertEqual(self.PINS['opencore']['version'], '1.0.8')

    def test_the_hfsplus_driver_is_the_one_the_repo_already_pins(self):
        lines = [l.split('#', 1)[0].split() for l in (TOP/'pipeline/inputs/common/ocbinarydata_hfsplus').read_text().splitlines()
                 if not l.lstrip().startswith('#')]
        row = next(l for l in lines if l)[0]
        self.assertEqual(self.PINS['files']['EFI/OC/Drivers/HfsPlus.efi'], row)


class Wiring(unittest.TestCase):
    def test_the_profile_makes_the_committed_set(self):
        profile = TOP/'pipeline/profiles/x509fa-efi.json'
        names = PATCHES['generate'](str(profile))
        committed = [l.split('#')[0].strip() for l in (TOP/'pipeline/sets/x509fa-efi.txt').read_text().splitlines()]
        self.assertEqual(names, [n for n in committed if n])
        self.assertNotIn('opencore-generic', names)         # it would replace the EFI's config with the QEMU reference's
        self.assertNotIn('opencore-mbp92', names)
        self.assertIn('hao-opencore', names)

    def test_the_set_plans_on_the_target(self):
        plan = PATCHES['plan'](str(TOP/'pipeline/sets/x509fa-efi.txt'), str(TOP/'pipeline/targets/x509fa.json'),
                               '26B131/25G342')
        self.assertIn('hao-opencore', [name for _, name, *_ in plan])

    def test_the_owners_generic_profile_is_untouched(self):
        profile = json.loads((TOP/'pipeline/profiles/vivobook-x509fa.json').read_text())
        self.assertEqual(profile['target'], 'generic')

    def test_the_pack_is_named_by_the_profile_only(self):
        pack = json.loads((TOP/'packs/x509fa.json').read_text())
        self.assertTrue(pack['opt_in'])
        self.assertEqual(PATCHES['detect_packs'](str(TOP/'pipeline/targets/x509fa.json')), ['base'])


if __name__ == '__main__':
    unittest.main()
