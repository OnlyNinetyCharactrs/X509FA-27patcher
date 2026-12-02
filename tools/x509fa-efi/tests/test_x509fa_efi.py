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


FAKE = [('fake-net-one', 'fake-pass-one'), ('fake-net-two', 'fake-pass-two')]        # made-up credentials only


def wifi_data(networks=FAKE, mutate=None):
    """An itlwm-shaped Info.plist as data: WiFi_N entries holding ssid and password, and other content around them."""
    data = {'CFBundleIdentifier': 'com.example.itlwm', 'CFBundleShortVersionString': '2.3.0',
            'IOKitPersonalities': {'itlwm': {'IOClass': 'itlwm', 'IOProbeScore': 2000,
                                             'IOPCIPrimaryMatch': '0x00008086&0x0000ffff',
                                             'WiFiConfig': {'WiFi_%d' % (i + 1): {'ssid': a, 'password': b}
                                                            for i, (a, b) in enumerate(networks)}}},
            'Notes': {'password': 'not-a-network-entry'}}              # a dict with only one of the two keys
    if mutate:
        mutate(data)
    return data


def make_wifi_reference(root, data=None, raw=None):
    """make_reference plus an enabled itlwm.kext whose Info.plist is DATA (or the bytes RAW)."""
    cfg = config()
    cfg['Kernel']['Add'].append(dict(Enabled=True, BundlePath='itlwm.kext', ExecutablePath='Contents/MacOS/itlwm',
                                     PlistPath='Contents/Info.plist'))
    make_reference(root, cfg)
    kext = root/'EFI/OC/Kexts/itlwm.kext/Contents'
    (kext/'MacOS').mkdir(parents=True)
    (kext/'MacOS/itlwm').write_bytes(b'itlwm binary')
    (kext/'Info.plist').write_bytes(raw if raw is not None else plistlib.dumps(data or wifi_data()))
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


class UpstreamProvenance(unittest.TestCase):
    """A kext whose files are exactly hao-opencore's pinned ones says where those bytes come from."""
    def known(self, files):
        return {'Foo.kext': dict(kind='oclp-payload', release='https://example.test/release (identical)',
                                 source='https://example.test/source', files=files, note='n')}

    def test_a_matching_bundle_names_its_pinned_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder))
            _, bare = X['pin'](root)
            self.assertNotIn('upstream', bare['Foo.kext'])                       # no pins known: only "as found"
            _, provenance = X['pin'](root, known=self.known(bare['Foo.kext']['files']))
            self.assertEqual(provenance['Foo.kext']['upstream'], dict(
                pin='Foo.kext', kind='oclp-payload', release='https://example.test/release (identical)',
                source='https://example.test/source'))
            self.assertEqual(provenance['Foo.kext']['kind'], 'user-efi')           # still the reference's own copy
            self.assertEqual(provenance['Foo.kext']['files'], bare['Foo.kext']['files'])

    def test_a_different_or_unpinned_bundle_gets_none(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder))
            _, bare = X['pin'](root)
            files = dict(bare['Foo.kext']['files'])
            for known in ({'Foo.kext': dict(kind='k', files=dict(files, **{'Contents/MacOS/Foo': '0' * 64}))},
                          {'Foo.kext': dict(kind='k', files={k: v for k, v in files.items() if k != 'Contents/MacOS/Foo'})},
                          {'Other.kext': dict(kind='k', files=files)}, {}, None):
                self.assertNotIn('upstream', X['pin'](root, known=known)[1]['Foo.kext'])

    def test_verification_does_not_depend_on_it(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_reference(Path(folder))
            _, bare = X['pin'](root)
            pins, provenance = X['pin'](root, known=self.known(bare['Foo.kext']['files']))
            self.assertEqual(X['verify'](root, pins, provenance), [])
            provenance['Foo.kext'].pop('upstream')
            self.assertEqual(X['verify'](root, pins, provenance), [])

    def test_the_repos_own_pins_load(self):
        known = X['known_pins']()
        self.assertIn('CryptexFixup.kext', known)
        self.assertEqual(X['known_pins'](Path(tempfile.gettempdir())/'no-such-pins.json'), {})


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
            self.assertEqual(summary, dict(files=len(made), redacted_files=[],
                                           config_sha256_sans_identity=pins['config']['sha256'],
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


class Redaction(unittest.TestCase):
    """itlwm's Info.plist: the Wi-Fi credentials may change, nothing else in it may."""
    INFO = 'EFI/OC/Kexts/itlwm.kext/Contents/Info.plist'
    DIFFERS = 'kext itlwm.kext redacted file Contents/Info.plist: differs from its pin'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_wifi_reference(Path(self.tmp.name))
        self.pins, self.provenance = pinned(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data=None, raw=None):
        (self.root/self.INFO).write_bytes(raw if raw is not None else plistlib.dumps(data))

    def problems(self):
        return X['verify'](self.root, self.pins, self.provenance)

    def test_redact_plist_scope(self):
        keys = X['NETWORK_KEYS']
        data = wifi_data()
        out = X['redact_plist'](data, keys)
        nets = out['IOKitPersonalities']['itlwm']['WiFiConfig']
        self.assertEqual(nets, {'WiFi_1': {'ssid': '', 'password': ''}, 'WiFi_2': {'ssid': '', 'password': ''}})
        self.assertEqual(out['Notes'], {'password': 'not-a-network-entry'})        # one key only: not a network entry
        self.assertEqual(data['IOKitPersonalities']['itlwm']['WiFiConfig']['WiFi_1']['ssid'], 'fake-net-one')
        self.assertEqual(X['redact_plist']({'ssid': b'x', 'password': b'y', 'k': 1}, keys),
                         {'ssid': b'', 'password': b'', 'k': 1})                  # data stays data
        self.assertEqual({k: v for k, v in out.items() if k != 'IOKitPersonalities'},
                         {k: v for k, v in data.items() if k != 'IOKitPersonalities'})

    def test_the_pin_holds_no_whole_file_hash_and_no_credential(self):
        entry = self.provenance['itlwm.kext']
        self.assertEqual(sorted(entry['files']), ['Contents/MacOS/itlwm'])
        self.assertEqual(list(entry['redacted']), ['Contents/Info.plist'])
        pinned_info = entry['redacted']['Contents/Info.plist']
        self.assertEqual((pinned_info['rule'], pinned_info['keys']), ('plist-redact', ['ssid', 'password']))
        text = json.dumps([self.pins, self.provenance])
        raw = (self.root/self.INFO).read_bytes()
        for secret in ('fake-net-one', 'fake-pass-one', 'fake-net-two', 'fake-pass-two', X['digest'](raw)):
            self.assertNotIn(secret, text)
        self.assertNotIn(self.INFO, self.pins['files'])

    def test_changed_credentials_still_verify(self):
        variants = [
            FAKE[::-1],                                                          # swapped
            [('another-net', 'another-pass')] * 2,                               # same everywhere
            [('', ''), ('', '')],                                                # all cleared
            [('n' * 32, 'p' * 63), ('\u00e9t\u00e9 \u7f51\u7edc', 'p\u00e4ss w\u00f6rd "q" <&>')],   # long, unicode, markup
        ]
        for networks in variants:
            self.write(wifi_data(networks))
            self.assertEqual(self.problems(), [], networks)
        self.write(wifi_data(FAKE, lambda d: d['IOKitPersonalities']['itlwm']['WiFiConfig']['WiFi_1'].update(
            password='changed only the password')))
        self.assertEqual(self.problems(), [])

    def test_changing_credentials_does_not_move_the_pin(self):
        before = X['pin'](self.root)
        self.write(wifi_data([('x', 'y'), ('z', 'w')]))
        self.assertEqual(X['pin'](self.root), before)

    def test_the_build_copies_changed_credentials_untouched(self):
        self.write(wifi_data([('built-net', 'built-pass'), ('', '')]))
        reference = (self.root/self.INFO).read_bytes()
        out = Path(self.tmp.name)/'out'
        summary = X['build_tree'](self.root, out, self.pins, self.provenance)
        self.assertEqual((out/self.INFO).read_bytes(), reference)               # the machine's own file, as it is
        self.assertEqual(summary['redacted_files'], [self.INFO])

    def test_anything_else_changing_fails(self):
        def itlwm(d):
            return d['IOKitPersonalities']['itlwm']
        mutations = {
            'a number': lambda d: itlwm(d).update(IOProbeScore=2001),
            'a class name': lambda d: itlwm(d).update(IOClass='other'),
            'the bundle id': lambda d: d.update(CFBundleIdentifier='com.example.other'),
            'the version': lambda d: d.update(CFBundleShortVersionString='9.9.9'),
            'the match': lambda d: itlwm(d).update(IOPCIPrimaryMatch='0x00008086&0x00002725'),
            'a new top-level key': lambda d: d.update(Extra=True),
            'a new key beside the credentials': lambda d: itlwm(d)['WiFiConfig']['WiFi_1'].update(hidden=True),
            'a new network entry': lambda d: itlwm(d)['WiFiConfig'].update(WiFi_3={'ssid': 'a', 'password': 'b'}),
            'a removed network entry': lambda d: itlwm(d)['WiFiConfig'].pop('WiFi_2'),
            'a renamed credential key': lambda d: itlwm(d)['WiFiConfig']['WiFi_1'].update(
                SSID=itlwm(d)['WiFiConfig']['WiFi_1'].pop('ssid')),
            'a credential of another type': lambda d: itlwm(d)['WiFiConfig']['WiFi_1'].update(ssid=5),
            'a dict with one credential key only': lambda d: d['Notes'].update(password='changed'),
            'a removed key': lambda d: d.pop('Notes'),
        }
        for name, mutate in mutations.items():
            self.write(wifi_data(FAKE, mutate))
            self.assertIn(self.DIFFERS, self.problems(), name)
        # credentials and something else at once
        self.write(wifi_data([('new', 'new'), ('new', 'new')], lambda d: itlwm(d).update(IOProbeScore=1)))
        self.assertIn(self.DIFFERS, self.problems())

    def test_the_executable_is_still_pinned_whole(self):
        (self.root/'EFI/OC/Kexts/itlwm.kext/Contents/MacOS/itlwm').write_bytes(b'patched')
        self.assertIn('kext itlwm.kext file Contents/MacOS/itlwm: differs from its pin', self.problems())

    def test_an_unreadable_file_fails_and_does_not_fall_back_to_a_whole_file_hash(self):
        for raw in (b'', b'not a plist at all', b'<plist><dict>'):
            self.write(raw=raw)
            bad = self.problems()
            self.assertTrue(any('cannot be pinned: not a readable plist' in b for b in bad), (raw, bad))
        with self.assertRaisesRegex(ValueError, 'not a readable plist'):
            X['pin'](self.root)

    def test_formatting_is_not_content(self):
        """The pin covers what the plist says, not how it is written: the same data as a binary plist verifies."""
        self.write(raw=plistlib.dumps(wifi_data(), fmt=plistlib.FMT_BINARY))
        self.assertEqual(self.problems(), [])

    def test_a_pin_that_is_both_whole_and_redacted_is_refused(self):
        self.provenance['itlwm.kext']['files']['Contents/Info.plist'] = X['digest'](b'x')
        self.assertIn('kext itlwm.kext file Contents/Info.plist: pinned both whole and redacted', self.problems())

    def test_a_pin_made_with_other_keys_or_rule_does_not_match(self):
        self.provenance['itlwm.kext']['redacted']['Contents/Info.plist']['keys'] = ['ssid']
        self.assertIn(self.DIFFERS, self.problems())
        self.provenance['itlwm.kext']['redacted']['Contents/Info.plist']['keys'] = ['ssid', 'password']
        self.provenance['itlwm.kext']['redacted']['Contents/Info.plist']['rule'] = 'whole-file'
        self.assertIn(self.DIFFERS, self.problems())

    def test_a_missing_redacted_pin_is_found(self):
        del self.provenance['itlwm.kext']['redacted']
        self.assertIn('kext itlwm.kext redacted file Contents/Info.plist: in the reference, not pinned', self.problems())

    def test_the_command_line_moves_a_whole_file_pin_to_a_redacted_one(self):
        path = Path(self.tmp.name)/'target.json'
        whole = {k: dict(v) for k, v in self.provenance.items()}
        whole['itlwm.kext'] = dict(whole['itlwm.kext'], files=dict(
            whole['itlwm.kext']['files'], **{'Contents/Info.plist': X['digest'](plistlib.dumps(wifi_data()))}))
        del whole['itlwm.kext']['redacted']
        legacy = {k: v for k, v in self.pins.items() if k != 'kexts'}                 # the older layout: no kexts key
        path.write_text(json.dumps(dict(model='x', platform_data=dict(x509fa_efi=legacy, kext_provenance=whole))))

        def cli(*argv):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = X['main']([str(a) for a in argv])
            return code, out.getvalue(), err.getvalue()
        code, out, err = cli('pin', self.root, '--target', path, '--write')
        self.assertEqual(code, 1)                                              # a whole-file pin goes away: asked for
        self.assertIn('2 pins added, 0 changed, 1 dropped', out)                 # redacted and blanked in, whole out
        self.assertIn('--accept-changes', err)
        self.assertEqual(cli('pin', self.root, '--target', path, '--write', '--accept-changes')[0], 0)
        written = path.read_text()
        self.assertNotIn(X['digest'](plistlib.dumps(wifi_data())), written)    # the whole-file hash is gone
        for secret in ('fake-net-one', 'fake-pass-one'):
            self.assertNotIn(secret, written)
        self.assertEqual(cli('verify', self.root, '--target', path)[0], 0)


class AssemblyView(unittest.TestCase):
    """The reference pins and the provenance hao-opencore sees when the image is assembled."""
    INFO = 'EFI/OC/Kexts/itlwm.kext/Contents/Info.plist'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_wifi_reference(Path(self.tmp.name))
        self.pins, self.provenance = pinned(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_pins_keep_the_reference_view_and_the_redacted_entry_pins_the_blanked_file(self):
        self.assertIs(self.pins['kexts'], self.provenance)
        red = self.provenance['itlwm.kext']['redacted']['Contents/Info.plist']
        raw = (self.root/self.INFO).read_bytes()
        blanked = X['blanked_bytes'](raw, X['NETWORK_KEYS'])
        self.assertEqual(red['blanked_sha256'], X['digest'](blanked))
        self.assertNotEqual(red['blanked_sha256'], X['digest'](raw))
        value = plistlib.loads(blanked)
        for net in value['IOKitPersonalities']['itlwm']['WiFiConfig'].values():
            self.assertEqual((net['ssid'], net['password']), ('', ''))
        self.assertEqual(value['Notes'], {'password': 'not-a-network-entry'})         # a dict with one key is not a network

    def test_blanked_bytes_do_not_depend_on_the_credentials(self):
        one = X['blanked_bytes'](plistlib.dumps(wifi_data([('a', 'b'), ('c', 'd')])), X['NETWORK_KEYS'])
        two = X['blanked_bytes'](plistlib.dumps(wifi_data([('x' * 40, 'y' * 60), ('', 'z')])), X['NETWORK_KEYS'])
        self.assertEqual(one, two)
        changed = X['blanked_bytes'](plistlib.dumps(wifi_data(mutate=lambda d: d.update(Extra=1))), X['NETWORK_KEYS'])
        self.assertNotEqual(one, changed)
        with self.assertRaisesRegex(ValueError, 'not a readable plist'):
            X['blanked_bytes'](b'junk', X['NETWORK_KEYS'])

    def test_the_assembly_view_pins_the_blanked_file_whole_and_holds_no_redaction(self):
        view = X['assembly_provenance'](self.provenance)
        entry = view['itlwm.kext']
        self.assertNotIn('redacted', entry)
        self.assertEqual(entry['files']['Contents/Info.plist'], self.provenance['itlwm.kext']['redacted']['Contents/Info.plist']['blanked_sha256'])
        self.assertEqual(entry['files']['Contents/MacOS/itlwm'], self.provenance['itlwm.kext']['files']['Contents/MacOS/itlwm'])
        self.assertEqual(view['Foo.kext'], self.provenance['Foo.kext'])               # every other kext as it is
        self.assertIn('redacted', self.provenance['itlwm.kext'])                       # the input is not changed

    def test_the_blanked_esp_copy_satisfies_hao_opencores_whole_file_check(self):
        """Blank the file the way opencore-x509fa does, and hao-opencore's check passes on the assembly view."""
        raw = (self.root/self.INFO).read_bytes()
        (self.root/self.INFO).write_bytes(X['blanked_bytes'](raw, X['NETWORK_KEYS']))
        cfg = plistlib.loads((self.root/'EFI/OC/Config.plist').read_bytes())
        view = X['assembly_provenance'](self.provenance)
        self.assertEqual(REASONS['provenance_problems'](cfg, self.root/'EFI/OC/Kexts', view), [])
        (self.root/self.INFO).write_bytes(raw)                                          # credentials back in: refused
        self.assertEqual(len(REASONS['provenance_problems'](cfg, self.root/'EFI/OC/Kexts', view)), 1)

    def test_pin_writes_both_views_and_verify_reads_the_reference_one(self):
        path = Path(self.tmp.name)/'target.json'
        path.write_text(json.dumps(dict(model='x', platform_data={})))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(X['main'](['pin', str(self.root), '--target', str(path), '--write']), 0)
            self.assertEqual(X['main'](['verify', str(self.root), '--target', str(path)]), 0)
        data = json.loads(path.read_text())['platform_data']
        self.assertIn('redacted', data['x509fa_efi']['kexts']['itlwm.kext'])
        self.assertNotIn('redacted', data['kext_provenance']['itlwm.kext'])
        self.assertEqual(data['kext_provenance'], X['assembly_provenance'](data['x509fa_efi']['kexts']))
        text = json.dumps(data)
        for secret in ('fake-net-one', 'fake-pass-one', X['digest']((self.root/self.INFO).read_bytes())):
            self.assertNotIn(secret, text)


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
