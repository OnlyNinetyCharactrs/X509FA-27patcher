"""tools/x509fa-efi/x509fa_efi.py on a made-up EFI tree: pins, verification, the copy and the command line."""
import contextlib
import copy
import io
import json
from pathlib import Path
import plistlib
import runpy
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
MODULE = HERE.parent/'x509fa_efi.py'
X = runpy.run_path(str(MODULE))
LOCK = runpy.run_path(str(HERE.parents[2]/'pipeline/lock.py'))
REASONS = runpy.run_path(str(HERE.parents[2]/'patches/hao-opencore/src/config_reasons.py'))

SERIAL, MLB, UUID, ROM = 'C02SERIAL001', 'C02MLBXXXXXXXXXXX', '11111111-2222-3333-4444-555555555555', b'\x01\x02\x03\x04\x05\x06'


def config():
    return {
        '#WARNING - 1': 'sample comment',
        'ACPI': {'Add': [dict(Enabled=True, Path='SSDT-A.aml'), dict(Enabled=False, Path='SSDT-OFF.aml')]},
        'Booter': {'Quirks': {'AvoidRuntimeDefrag': True, 'DevirtualiseMmio': False}},
        'DeviceProperties': {'Add': {'PciRoot(0x0)/Pci(0x2,0x0)': {'AAPL,ig-platform-id': b'\x00\x00\x9b\x3e'}}},
        'Kernel': {'Add': [dict(Enabled=True, BundlePath='Foo.kext', ExecutablePath='Contents/MacOS/Foo',
                                PlistPath='Contents/Info.plist'),
                           dict(Enabled=True, BundlePath='Foo.kext/Contents/PlugIns/Bar.kext',
                                ExecutablePath='', PlistPath='Contents/Info.plist'),
                           dict(Enabled=False, BundlePath='Off.kext', ExecutablePath='', PlistPath='')],
                   'Quirks': {'AppleXcpmCfgLock': True, 'PanicNoKextDump': False}},
        'Misc': {'Tools': [dict(Enabled=True, Path='T.efi')]},
        'PlatformInfo': {'Automatic': True, 'Generic': {
            'SystemProductName': 'MacBookPro15,2', 'SystemSerialNumber': SERIAL, 'MLB': MLB, 'SystemUUID': UUID,
            'ROM': ROM}},
        'UEFI': {'Drivers': [dict(Enabled=True, Path='X.efi')], 'Quirks': {'ReleaseUsbOwnership': True}},
    }


def make_reference(root, cfg=None, config_name='Config.plist'):
    files = {'EFI/BOOT/BOOTx64.efi': b'boot', 'EFI/BOOT/.contentVisibility': b'Disabled',
             'EFI/OC/OpenCore.efi': b'core', 'EFI/OC/ACPI/SSDT-A.aml': b'ssdt a',
             'EFI/OC/Drivers/X.efi': b'driver x', 'EFI/OC/Tools/T.efi': b'tool',
             'EFI/OC/Kexts/Foo.kext/Contents/MacOS/Foo': b'foo binary',
             'EFI/OC/Kexts/Foo.kext/Contents/PlugIns/Bar.kext/Contents/Info.plist': plistlib.dumps({'a': 1}),
             'EFI/OC/Kexts/Foo.kext/Contents/Info.plist': plistlib.dumps({'CFBundleShortVersionString': '1.2.3'}),
             'EFI/OC/.DS_Store': b'junk', 'EFI/OC/Kexts/._Foo.kext': b'appledouble'}
    for name, data in files.items():
        (root/name).parent.mkdir(parents=True, exist_ok=True)
        (root/name).write_bytes(data)
    (root/'EFI/OC/Resources/Image').mkdir(parents=True)
    (root/'EFI/OC'/config_name).write_bytes(plistlib.dumps(cfg or config()))
    return root


def pinned(root, pending=None):
    pins, provenance = X['pin'](root, pending)
    return pins, provenance


class Pins(unittest.TestCase):
    def test_sanitized_blanks_identity_and_leaves_the_rest(self):
        cfg = config()
        clean = X['sanitized'](cfg)
        self.assertEqual(clean['PlatformInfo']['Generic'], dict(
            SystemProductName='MacBookPro15,2', SystemSerialNumber='', MLB='', SystemUUID='', ROM=b''))
        self.assertEqual(cfg['PlatformInfo']['Generic']['SystemSerialNumber'], SERIAL)      # the input is not changed
        self.assertEqual({k: v for k, v in clean.items() if k != 'PlatformInfo'},
                         {k: v for k, v in cfg.items() if k != 'PlatformInfo'})

    def test_canonical_ignores_key_order_and_tells_types_apart(self):
        self.assertEqual(X['canonical']({'a': 1, 'b': [True]}), X['canonical']({'b': [True], 'a': 1}))
        self.assertNotEqual(X['canonical']({'a': True}), X['canonical']({'a': 1}))
        self.assertNotEqual(X['canonical']({'a': b'1'}), X['canonical']({'a': '1'}))

    def test_what_is_pinned(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder))
            pins, provenance = pinned(root)
            self.assertEqual(sorted(pins['files']), [
                'EFI/BOOT/.contentVisibility', 'EFI/BOOT/BOOTx64.efi', 'EFI/OC/ACPI/SSDT-A.aml',
                'EFI/OC/Drivers/X.efi', 'EFI/OC/OpenCore.efi', 'EFI/OC/Tools/T.efi'])       # no config, junk or kext file
            self.assertEqual(pins['files']['EFI/OC/OpenCore.efi'], X['digest'](b'core'))
            self.assertEqual(list(provenance), ['Foo.kext'])
            self.assertEqual(sorted(provenance['Foo.kext']['files']), [
                'Contents/Info.plist', 'Contents/MacOS/Foo', 'Contents/PlugIns/Bar.kext/Contents/Info.plist'])
            self.assertEqual((provenance['Foo.kext']['kind'], provenance['Foo.kext']['version']), ('user-efi', '1.2.3'))
            self.assertEqual(pins['quirks']['Kernel'], {'AppleXcpmCfgLock': True, 'PanicNoKextDump': False})
            self.assertEqual(list(pins['device_properties']), ['PciRoot(0x0)/Pci(0x2,0x0)'])
            self.assertEqual(pins['pending'], {})

    def test_the_config_pin_is_blind_to_identity_only(self):
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two, \
                tempfile.TemporaryDirectory() as three:
            other = config()
            other['PlatformInfo']['Generic'].update(SystemSerialNumber='C02OTHER0002', ROM=b'\x09' * 6)
            changed = config()
            changed['Kernel']['Quirks']['AppleXcpmCfgLock'] = False
            a, b, c = (pinned(make_reference(Path(d), cfg))[0] for d, cfg in ((one, config()), (two, other),
                                                                            (three, changed)))
            self.assertEqual(a['config'], b['config'])
            self.assertNotEqual(a['config']['sha256'], c['config']['sha256'])
            self.assertEqual([k for k in a['config']['sections'] if a['config']['sections'][k] !=
                              c['config']['sections'][k]], ['Kernel'])

    def test_no_identity_value_reaches_the_pins(self):
        with tempfile.TemporaryDirectory() as folder:
            pins, provenance = pinned(make_reference(Path(folder)))
            text = json.dumps([pins, provenance])
            for secret in (SERIAL, MLB, UUID, ROM.hex()):
                self.assertNotIn(secret, text)

    def test_pending_files_are_left_out_and_listed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder))
            pins, provenance = pinned(root, {'EFI/OC/ACPI/SSDT-A.aml': 'truncated',
                                             'EFI/OC/Kexts/Foo.kext/Contents/MacOS/Foo': 'truncated'})
            self.assertNotIn('EFI/OC/ACPI/SSDT-A.aml', pins['files'])
            self.assertNotIn('Contents/MacOS/Foo', provenance['Foo.kext']['files'])
            self.assertEqual(sorted(pins['pending']), ['EFI/OC/ACPI/SSDT-A.aml', 'EFI/OC/Kexts/Foo.kext/Contents/MacOS/Foo'])

    def test_a_link_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder))
            (root/'EFI/OC/link.efi').symlink_to(root/'EFI/OC/OpenCore.efi')
            with self.assertRaisesRegex(ValueError, 'is a link'):
                pinned(root)

    def test_one_config_file_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder))
            (root/'EFI/OC/config.plist').write_bytes(b'x')       # next to Config.plist: a case-sensitive host sees two
            if len(list((root/'EFI/OC').glob('[cC]onfig.plist'))) == 2:
                with self.assertRaisesRegex(ValueError, 'want one'):
                    X['find_config'](root)


class Verify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_reference(Path(self.tmp.name))
        self.pins, self.provenance = pinned(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def problems(self, **kw):
        return X['verify'](self.root, self.pins, self.provenance, **kw)

    def rewrite_config(self, edit):
        cfg = config()
        edit(cfg)
        (self.root/'EFI/OC/Config.plist').write_bytes(plistlib.dumps(cfg))

    def test_the_pinned_reference_passes(self):
        self.assertEqual(self.problems(), [])

    def test_a_different_machine_identity_passes(self):
        self.rewrite_config(lambda c: c['PlatformInfo']['Generic'].update(MLB='ANOTHERMLB000000X', ROM=b'\x07' * 6))
        self.assertEqual(self.problems(), [])

    def test_changed_extra_and_missing_files(self):
        (self.root/'EFI/OC/ACPI/SSDT-A.aml').write_bytes(b'edited')
        (self.root/'EFI/OC/Drivers/New.efi').write_bytes(b'new')
        (self.root/'EFI/OC/Tools/T.efi').unlink()
        bad = self.problems()
        self.assertIn('file EFI/OC/ACPI/SSDT-A.aml: differs from its pin', bad)
        self.assertIn('file EFI/OC/Drivers/New.efi: in the reference, not pinned', bad)
        self.assertIn('file EFI/OC/Tools/T.efi: pinned, not in the reference', bad)
        self.assertIn('Misc.Tools: T.efi is enabled and EFI/OC/Tools/T.efi is not in the reference', bad)

    def test_config_quirk_and_device_changes_are_named(self):
        def edit(c):
            c['Kernel']['Quirks']['AppleXcpmCfgLock'] = False
            c['DeviceProperties']['Add']['PciRoot(0x0)/Pci(0x2,0x0)']['AAPL,ig-platform-id'] = b'\x09\x00\x00\x00'
            c['Booter']['Quirks']['AvoidRuntimeDefrag'] = False
        self.rewrite_config(edit)
        bad = self.problems()
        self.assertIn('config differs from its pin (identity not compared) in: Booter, DeviceProperties, Kernel', bad)
        self.assertIn('Kernel quirk AppleXcpmCfgLock: reference False, pinned True', bad)
        self.assertIn('Booter quirk AvoidRuntimeDefrag: reference False, pinned True', bad)
        self.assertIn('DeviceProperties PciRoot(0x0)/Pci(0x2,0x0): differs from its pin', bad)

    def test_a_new_enabled_element_is_found(self):
        self.rewrite_config(lambda c: c['ACPI']['Add'].append(dict(Enabled=True, Path='SSDT-NEW.aml')))
        bad = self.problems()
        self.assertIn('ACPI.Add: SSDT-NEW.aml is enabled and EFI/OC/ACPI/SSDT-NEW.aml is not in the reference', bad)

    def test_kext_changes(self):
        (self.root/'EFI/OC/Kexts/Foo.kext/Contents/MacOS/Foo').write_bytes(b'patched')
        (self.root/'EFI/OC/Kexts/Extra.kext/Contents').mkdir(parents=True)
        (self.root/'EFI/OC/Kexts/Extra.kext/Contents/Info.plist').write_bytes(b'x')
        bad = self.problems()
        self.assertIn('kext Foo.kext file Contents/MacOS/Foo: differs from its pin', bad)
        self.assertIn('kext Extra.kext: in the reference, no provenance pinned', bad)

    def test_an_enabled_kext_that_is_gone(self):
        import shutil
        shutil.rmtree(self.root/'EFI/OC/Kexts/Foo.kext')
        bad = self.problems()
        self.assertIn('kext Foo.kext: pinned, not in the reference', bad)
        self.assertIn('Kernel.Add: Foo.kext is enabled and not in the reference', bad)

    def test_a_kext_pinned_with_another_kind(self):
        self.provenance['Foo.kext']['kind'] = 'oclp-payload'
        self.assertIn("kext Foo.kext: pinned with kind 'oclp-payload', not 'user-efi'", self.problems())

    def test_identity_must_be_there_and_is_never_named(self):
        self.rewrite_config(lambda c: c['PlatformInfo']['Generic'].update(MLB='', ROM=b''))
        bad = self.problems()
        self.assertEqual([b for b in bad if 'Generic' in b],
                         ['PlatformInfo.Generic.MLB is empty or missing', 'PlatformInfo.Generic.ROM is empty or missing'])

    def test_required_files(self):
        (self.root/'EFI/BOOT/BOOTx64.efi').unlink()
        self.assertIn('reference has no EFI/BOOT/BOOTx64.efi', self.problems())

    def test_pending_fails_unless_allowed(self):
        self.pins['pending'] = {'EFI/OC/Tools/T.efi': 'unreadable when pinned'}
        del self.pins['files']['EFI/OC/Tools/T.efi']
        self.assertEqual(self.problems(), ['pending pin EFI/OC/Tools/T.efi: unreadable when pinned'])
        self.assertEqual(self.problems(allow_pending=True), [])

    def test_no_pins(self):
        self.assertEqual(X['verify'](self.root, {}, {})[-1], 'the target has no platform_data.x509fa_efi pins (schema 1)')

    def test_the_pinned_provenance_satisfies_hao_opencores_own_check(self):
        """config_reasons.provenance_problems (hao-opencore) accepts the user-efi entries as they are made."""
        cfg = plistlib.loads((self.root/'EFI/OC/Config.plist').read_bytes())
        self.assertEqual(REASONS['provenance_problems'](cfg, self.root/'EFI/OC/Kexts', self.provenance), [])
        (self.root/'EFI/OC/Kexts/Foo.kext/Contents/MacOS/Foo').write_bytes(b'patched')
        bad = REASONS['provenance_problems'](cfg, self.root/'EFI/OC/Kexts', self.provenance)
        self.assertEqual(len(bad), 1)          # the bundle and its enabled plug-in entry share one bundle name
        self.assertIn('Foo.kext: files differ', bad[0])
        self.assertIn('Contents/MacOS/Foo', bad[0])


class Build(unittest.TestCase):
    def test_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder)/'ref')
            pins, provenance = pinned(root)
            before = LOCK['content_sha256'](str(root))
            out = Path(folder)/'out'
            summary = X['build_tree'](root, out, pins, provenance)
            self.assertEqual(LOCK['content_sha256'](str(root)), before)         # the reference is only read
            made = sorted(str(p.relative_to(out)) for p in out.rglob('*') if p.is_file())
            self.assertIn('EFI/OC/config.plist', made)
            self.assertNotIn('EFI/OC/Config.plist', made)
            self.assertFalse([m for m in made if '.DS_Store' in m or '/._' in m])
            self.assertTrue((out/'EFI/OC/Resources/Image').is_dir())            # an empty folder stays
            self.assertEqual((out/'EFI/OC/config.plist').read_bytes(), (root/'EFI/OC/Config.plist').read_bytes())
            for name in pins['files']:
                self.assertEqual((out/name).read_bytes(), (root/name).read_bytes())
            self.assertEqual(summary, dict(files=len(made), config_sha256_sans_identity=pins['config']['sha256'],
                                           pending_allowed=[], config_renamed=True, reproducible=True))
            # the copy is itself the pinned EFI
            self.assertEqual(X['verify'](out, pins, provenance), [])

    def test_a_lower_case_config_is_not_renamed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder)/'ref', config_name='config.plist')
            pins, provenance = pinned(root)
            summary = X['build_tree'](root, Path(folder)/'out', pins, provenance)
            self.assertFalse(summary['config_renamed'])

    def test_refusal_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder)/'ref')
            pins, provenance = pinned(root)
            (root/'EFI/OC/ACPI/SSDT-A.aml').write_bytes(b'edited')
            with self.assertRaisesRegex(ValueError, 'not the pinned one:\n  file EFI/OC/ACPI/SSDT-A.aml: differs'):
                X['build_tree'](root, Path(folder)/'out', pins, provenance)
            self.assertFalse((Path(folder)/'out').exists())

    def test_pending_is_recorded_as_not_reproducible(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder)/'ref')
            pins, provenance = pinned(root, {'EFI/OC/Tools/T.efi': 'unreadable'})
            with self.assertRaisesRegex(ValueError, 'pending pin EFI/OC/Tools/T.efi'):
                X['build_tree'](root, Path(folder)/'strict', pins, provenance)
            summary = X['build_tree'](root, Path(folder)/'loose', pins, provenance, allow_pending=True)
            self.assertEqual((summary['pending_allowed'], summary['reproducible']), (['EFI/OC/Tools/T.efi'], False))


class CommandLine(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = X['main']([str(a) for a in argv])
        return code, out.getvalue(), err.getvalue()

    def target(self, folder, platform=None):
        path = Path(folder)/'target.json'
        path.write_text(json.dumps(dict(model='x', platform_data=platform or {})))
        return path

    def test_scan_prints_the_pins(self):
        with tempfile.TemporaryDirectory() as folder:
            code, out, _ = self.run_cli('scan', make_reference(Path(folder)))
            data = json.loads(out)
            self.assertEqual((code, sorted(data), list(data['kext_provenance'])), (0, ['kext_provenance', 'x509fa_efi'], ['Foo.kext']))

    def test_pin_writes_additions_and_guards_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder)/'ref')
            target = self.target(folder, {'opencore_reasons': {'kept': 'yes'}, 'x509fa_efi': {'note': 'kept too'}})
            code, out, _ = self.run_cli('pin', root, '--target', target)       # no --write: a report only
            self.assertEqual(code, 0)
            self.assertIn('pins added, 0 changed, 0 dropped', out)
            self.assertNotIn('config', json.loads(target.read_text())['platform_data']['x509fa_efi'])
            self.assertEqual(self.run_cli('pin', root, '--target', target, '--write')[0], 0)
            data = json.loads(target.read_text())['platform_data']
            self.assertEqual((data['opencore_reasons'], data['x509fa_efi']['note']), ({'kept': 'yes'}, 'kept too'))
            self.assertEqual(self.run_cli('verify', root, '--target', target)[0], 0)
            # the reference moved: the pin must not follow silently
            (root/'EFI/OC/ACPI/SSDT-A.aml').write_bytes(b'edited')
            code, out, err = self.run_cli('pin', root, '--target', target, '--write')
            self.assertEqual(code, 1)
            self.assertIn('changed files:EFI/OC/ACPI/SSDT-A.aml', out)
            self.assertIn('--accept-changes', err)
            self.assertEqual(self.run_cli('verify', root, '--target', target)[0], 1)
            self.assertEqual(self.run_cli('pin', root, '--target', target, '--write', '--accept-changes')[0], 0)
            self.assertEqual(self.run_cli('verify', root, '--target', target)[0], 0)

    def test_pending_is_filled_by_a_later_pin_without_accept(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder)/'ref')
            target = self.target(folder)
            self.assertEqual(self.run_cli('pin', root, '--target', target, '--write',
                                          '--pending', 'EFI/OC/Tools/T.efi=damaged')[0], 0)
            code, out, _ = self.run_cli('verify', root, '--target', target)
            self.assertEqual((code, out.strip()), (1, 'pending pin EFI/OC/Tools/T.efi: damaged'))
            self.assertEqual(self.run_cli('verify', root, '--target', target, '--allow-pending')[0], 0)
            self.assertEqual(self.run_cli('pin', root, '--target', target, '--write')[0], 0)    # intact now
            self.assertEqual(json.loads(target.read_text())['platform_data']['x509fa_efi']['pending'], {})
            self.assertEqual(self.run_cli('verify', root, '--target', target)[0], 0)

    def test_sanitize(self):
        with tempfile.TemporaryDirectory() as folder:
            source, out = Path(folder)/'in.plist', Path(folder)/'out.plist'
            source.write_bytes(plistlib.dumps(config()))
            self.assertEqual(self.run_cli('sanitize', source, out)[0], 0)
            self.assertNotIn(SERIAL.encode(), out.read_bytes())
            self.assertEqual(plistlib.loads(out.read_bytes()), X['sanitized'](config()))


if __name__ == '__main__':
    unittest.main()
