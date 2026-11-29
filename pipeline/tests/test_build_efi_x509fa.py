"""stages/build-efi.py, base x509fa, on a made-up reference EFI (no OCLP, no store); and that the other bases did not move."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
import zipfile

TOP = Path(__file__).resolve().parents[2]
SCRIPT = TOP/'pipeline/stages/build-efi.py'
BUILD = runpy.run_path(str(SCRIPT))
LOCK = runpy.run_path(str(TOP/'pipeline/lock.py'))
MODULE_TESTS = runpy.run_path(str(TOP/'tools/x509fa-efi/tests/test_x509fa_efi.py'))
MODULE = runpy.run_path(str(TOP/'tools/x509fa-efi/x509fa_efi.py'))
make_reference, SERIAL, MLB = MODULE_TESTS['make_reference'], MODULE_TESTS['SERIAL'], MODULE_TESTS['MLB']
make_wifi_reference, wifi_data = MODULE_TESTS['make_wifi_reference'], MODULE_TESTS['wifi_data']


def fixtures(root, version='1.0.5', reference_version='1.0.8', platform=None):
    ref = make_reference(root/'reference')
    pins, provenance = MODULE['pin'](ref)
    pins['opencore'] = dict(version=reference_version)
    archive = root/('OpenCore-%s-RELEASE.zip' % version)
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('X64/EFI/OC/OpenCore.efi', b'release core')       # the archive's, which this base must not use
        z.writestr('X64/EFI/BOOT/BOOTx64.efi', b'release boot')
    target = root/'x509fa.json'
    data = dict(x509fa_efi=pins, kext_provenance=provenance) if platform is None else platform
    target.write_text(json.dumps(dict(model='MacBookPro15,2', efi_build=dict(base='x509fa'), platform_data=data)))
    return ref, archive, target


class X509faBase(unittest.TestCase):
    def test_build_keeps_the_references_binaries_and_records_it(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ref, archive, target = fixtures(root)
            before = LOCK['content_sha256'](str(ref))
            record = BUILD['build'](None, None, target, 'unused', archive, root/'out/esp', reference=ref)
            out = root/'out/esp'
            self.assertEqual((out/'EFI/OC/OpenCore.efi').read_bytes(), b'core')       # not the archive's
            self.assertEqual((out/'EFI/BOOT/BOOTx64.efi').read_bytes(), b'boot')
            self.assertEqual((out/'EFI/OC/config.plist').read_bytes(), (ref/'EFI/OC/Config.plist').read_bytes())
            self.assertEqual(LOCK['content_sha256'](str(ref)), before)
            self.assertEqual([p.name for p in (root/'out').iterdir()], ['esp'])       # no temporary left
            self.assertEqual((record['base'], record['operation'], record['model']),
                             ('x509fa', 'x509fa-reference-base-efi', 'MacBookPro15,2'))
            self.assertEqual((record['opencore_binaries'], record['opencore_replaced']), ('reference', []))
            self.assertEqual((record['opencore_version'], record['reference_opencore_version'],
                              record['opencore_archive_is_reference_version']), ('1.0.5', '1.0.8', False))
            self.assertEqual(record['reference_sha256'], before)
            self.assertEqual(record['efi']['reproducible'], True)
            self.assertEqual(list(record['shared_sha256']), ['tools/x509fa-efi/x509fa_efi.py'])
            self.assertEqual(record['files']['EFI/OC/OpenCore.efi'], MODULE['digest'](b'core'))
            self.assertNotIn('settings', record)
            text = json.dumps(record)
            for secret in (SERIAL, MLB):
                self.assertNotIn(secret, text)

    def test_the_record_never_holds_a_hash_of_the_wifi_file(self):
        """itlwm's Info.plist is pinned redacted; the record names it with the redacted SHA256 only."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ref = make_wifi_reference(root/'reference', wifi_data([('record-net', 'record-pass'), ('', '')]))
            pins, provenance = MODULE['pin'](ref)
            archive = root/'OpenCore-1.0.5-RELEASE.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('X64/EFI/OC/OpenCore.efi', b'x')
            target = root/'x509fa.json'
            target.write_text(json.dumps(dict(model='m', efi_build=dict(base='x509fa'),
                                              platform_data=dict(x509fa_efi=pins, kext_provenance=provenance))))
            record = BUILD['build'](None, None, target, 'r', archive, root/'esp', reference=ref)
            info = 'EFI/OC/Kexts/itlwm.kext/Contents/Info.plist'
            raw = (ref/info).read_bytes()
            self.assertEqual((root/'esp'/info).read_bytes(), raw)                    # the copy itself is faithful
            self.assertNotIn(info, record['files'])
            self.assertEqual(record['redacted_files'], {info: provenance['itlwm.kext']['redacted']['Contents/Info.plist']['sha256']})
            self.assertEqual(record['efi']['redacted_files'], [info])
            text = json.dumps(record)
            for secret in ('record-net', 'record-pass', MODULE['digest'](raw)):
                self.assertNotIn(secret, text)
            self.assertIn('EFI/OC/Kexts/itlwm.kext/Contents/MacOS/itlwm', record['files'])      # the rest is listed

    def test_the_archive_of_the_references_version(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ref, archive, target = fixtures(root, version='1.0.8')
            record = BUILD['build'](None, None, target, 'unused', archive, root/'esp', reference=ref)
            self.assertTrue(record['opencore_archive_is_reference_version'])

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ref, archive, target = fixtures(root)
            (ref/'EFI/OC/Tools/T.efi').write_bytes(b'edited')
            args = [sys.executable, '-I', '-B', str(SCRIPT), '--source', root/'no-oclp', '--target', target,
                    '--revision', 'r', '--opencore', archive, '--reference', ref, '--out', root/'esp',
                    '--record', root/'base-efi.json']
            result = subprocess.run(args, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('file EFI/OC/Tools/T.efi: differs from its pin', result.stderr)
            self.assertFalse((root/'esp').exists())
            (ref/'EFI/OC/Tools/T.efi').write_bytes(b'tool')
            result = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads((root/'base-efi.json').read_text())['base'], 'x509fa')

    def test_pending_pins_need_the_flag_and_are_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ref, archive, target = fixtures(root)
            pins, provenance = MODULE['pin'](ref, {'EFI/OC/Tools/T.efi': 'damaged'})
            target.write_text(json.dumps(dict(model='m', efi_build=dict(base='x509fa'),
                                              platform_data=dict(x509fa_efi=pins, kext_provenance=provenance))))
            with self.assertRaisesRegex(ValueError, 'pending pin EFI/OC/Tools/T.efi: damaged'):
                BUILD['build'](None, None, target, 'r', archive, root/'strict', reference=ref)
            self.assertFalse((root/'strict').exists())
            record = BUILD['build'](None, None, target, 'r', archive, root/'loose', reference=ref, allow_pending=True)
            self.assertEqual((record['efi']['pending_allowed'], record['efi']['reproducible']),
                             (['EFI/OC/Tools/T.efi'], False))

    def test_refusals(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ref, archive, target = fixtures(root)

            def build(reference=ref, out='esp', **kw):
                return BUILD['build'](None, None, target, 'r', archive, root/out, reference=reference, **kw)
            with self.assertRaisesRegex(ValueError, 'x509fa: "efi_build" base x509fa needs --reference'):
                build(reference=None)
            with self.assertRaisesRegex(ValueError, 'EFI output must be new'):
                (root/'taken').mkdir()
                build(out='taken')
            recipe = json.loads(target.read_text())
            recipe['efi_build']['settings'] = {}
            target.write_text(json.dumps(recipe))
            with self.assertRaisesRegex(ValueError, 'base x509fa takes no settings'):
                build()
            del recipe['efi_build']['settings']
            recipe['platform_data'] = {}
            target.write_text(json.dumps(recipe))
            with self.assertRaisesRegex(ValueError, 'needs "x509fa_efi" and "kext_provenance"'):
                build()
            self.assertFalse((root/'esp').exists())


class OtherBasesUnchanged(unittest.TestCase):
    def test_the_repos_targets_keep_their_bases(self):
        for name, base in (('generic', 'qemu_reference'), ('mbp92', 'oclp'), ('x509fa', 'x509fa')):
            recipe = json.loads((TOP/'pipeline/targets'/(name+'.json')).read_text())
            self.assertEqual(BUILD['base_of'](recipe, name), base)

    def test_the_old_refusals_read_as_before(self):
        with self.assertRaisesRegex(ValueError, "generic: unknown \"efi_build\" base 'harvested' \\(known: oclp, qemu_reference, x509fa\\)"):
            BUILD['base_of'](dict(efi_build=dict(base='harvested')), 'generic')
        with self.assertRaisesRegex(ValueError, 'base qemu_reference takes no settings'):
            BUILD['base_of'](dict(efi_build=dict(base='qemu_reference', settings={})), 'generic')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ref, archive, _ = fixtures(root)
            oclp = root/'mbp92.json'
            oclp.write_text(json.dumps(dict(model='MacBookPro9,2', efi_build=dict(settings={}))))
            with self.assertRaisesRegex(ValueError, '--reference is for "efi_build" base qemu_reference only'):
                BUILD['build'](None, None, oclp, 'r', archive, root/'o', reference=ref)
            with self.assertRaisesRegex(ValueError, '--allow-pending is for "efi_build" base x509fa only'):
                BUILD['build'](None, None, oclp, 'r', archive, root/'o2', allow_pending=True)
            generic = root/'generic.json'
            generic.write_text(json.dumps(dict(model='iMac20,1', efi_build=dict(base='qemu_reference'))))
            with self.assertRaisesRegex(ValueError, '--allow-pending is for "efi_build" base x509fa only'):
                BUILD['build'](None, None, generic, 'r', archive, root/'g', reference=ref, allow_pending=True)

    def test_golden_run_maps_each_base_to_its_row(self):
        run = runpy.run_path(str(TOP/'pipeline/golden-run'))
        self.assertEqual(run['REFERENCE_ROWS'], {'qemu_reference': 'qemu_reference_efi', 'x509fa': 'x509fa_reference_efi'})
        self.assertIsNone(run['REFERENCE_ROWS'].get('oclp'))          # OCLP's base has no reference tree
        self.assertEqual(run['efi_build_of'](dict(target='x509fa'))['base'], 'x509fa')
        self.assertEqual(run['efi_build_of'](dict(target='generic'))['base'], 'qemu_reference')


if __name__ == '__main__':
    unittest.main()
