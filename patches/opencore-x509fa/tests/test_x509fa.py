"""patches/opencore-x509fa on the real sanitized config of the owner's EFI and the real pins of the x509fa target, with a
made-up OCLP payload (the real source is in the store). Nothing here has been booted."""
import copy
import hashlib
import io
import json
from pathlib import Path
import plistlib
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

HERE = Path(__file__).resolve().parent
RECIPE = HERE.parent
TOP = RECIPE.parents[1]
X = runpy.run_path(str(RECIPE/'src/x509fa.py'))
MODULE = runpy.run_path(str(TOP/'tools/x509fa-efi/x509fa_efi.py'))
REASONS = runpy.run_path(str(TOP/'patches/hao-opencore/src/config_reasons.py'))
PATCHES = runpy.run_path(str(TOP/'pipeline/patches.py'))
TARGET = json.loads((TOP/'pipeline/targets/x509fa.json').read_text())
DATA = TARGET['platform_data']
REAL = json.loads((RECIPE/'src/data.json').read_text())
GOLDEN = plistlib.loads((TOP/'tools/x509fa-efi/tests/golden/config.sans-identity.plist').read_bytes())
APPLE = X['APPLE']
IDENTITY = dict(SystemSerialNumber='C02MADEUPSER1', MLB='C02MADEUPMLB000001', SystemUUID='11111111-2222-3333-4444-555555555555',
                ROM=b'\x01\x02\x03\x04\x05\x06')

BUNDLE = {'Contents/Info.plist': b'made-up info', 'Contents/MacOS/CryptexFixup': b'made-up executable'}


def with_identity(config):
    config = copy.deepcopy(config)
    config['PlatformInfo']['Generic'].update(IDENTITY)
    return config


def payload(files=BUNDLE, prefix='CryptexFixup.kext/'):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        for path, content in files.items():
            z.writestr(prefix + path, content)
        z.writestr(prefix + 'Contents/MacOS/CryptexFixup.dSYM/Contents/Info.plist', b'debug symbols')
    return out.getvalue()


def test_data(blob=None, files=BUNDLE):
    """data.json with the pins of the made-up payload."""
    data = copy.deepcopy(REAL)
    blob = blob if blob is not None else payload(files)
    data['cryptexfixup']['oclp_payload_zip_sha256'] = hashlib.sha256(blob).hexdigest()
    data['cryptexfixup']['files'] = {p: hashlib.sha256(c).hexdigest() for p, c in files.items()}
    return data


FAKE_NETS = [('fake-net-a', 'fake-pass-a'), ('fake-net-b', 'fake-pass-b')]
WIFI_KEYS = ['ssid', 'password']
WIFI_INFO = 'EFI/OC/Kexts/itlwm.kext/Contents/Info.plist'


def wifi_plist(nets=FAKE_NETS, mutate=None):
    data = {'CFBundleIdentifier': 'com.example.itlwm', 'IOKitPersonalities': {'itlwm': {
        'IOClass': 'itlwm', 'IOProbeScore': 2000,
        'WiFiConfig': {'WiFi_%d' % (i + 1): {'ssid': a, 'password': b} for i, (a, b) in enumerate(nets)}}},
        'Notes': {'password': 'not-a-network-entry'}}
    if mutate:
        mutate(data)
    return plistlib.dumps(data)


def wifi_pin(raw=None):
    """The redacted pin of an itlwm-shaped plist, made with the x509fa-efi tool."""
    raw = raw or wifi_plist()
    return {'itlwm.kext': {'kind': 'user-efi', 'files': {}, 'redacted': {'Contents/Info.plist': dict(
        rule='plist-redact', keys=WIFI_KEYS, sha256=MODULE['redacted_sha256'](raw, WIFI_KEYS),
        blanked_sha256=hashlib.sha256(MODULE['blanked_bytes'](raw, WIFI_KEYS)).hexdigest())}}}


def oclp_tar(path, blob):
    with tarfile.open(path, 'w') as tar:
        info = tarfile.TarInfo(REAL['cryptexfixup']['oclp_source_member'])
        info.size = len(blob)
        tar.addfile(info, io.BytesIO(blob))
    return path


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.esp = self.root/'esp'
        (self.esp/'EFI/OC/Kexts').mkdir(parents=True)
        self.blob = payload()
        self.tar = oclp_tar(self.root/'oclp.tar', self.blob)
        self.data = test_data(self.blob)
        self.target = self.root/'target-data.json'
        target = copy.deepcopy(DATA)
        target['x509fa_efi']['kexts'] = wifi_pin()                     # the real kext pins hold the owner's plist's hashes
        self.target.write_text(json.dumps(target))
        (self.esp/WIFI_INFO).parent.mkdir(parents=True)
        (self.esp/WIFI_INFO).write_bytes(wifi_plist())
        self.write_config(with_identity(GOLDEN))

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, config):
        (self.esp/'EFI/OC/config.plist').write_bytes(plistlib.dumps(config))

    def config(self):
        return plistlib.loads((self.esp/'EFI/OC/config.plist').read_bytes())

    def run_recipe(self, record=None, data=None):
        return X['apply'](self.esp, self.tar, self.target, record, data or self.data)


class BootArgs(unittest.TestCase):
    def config(self, args):
        return {'NVRAM': {'Add': {APPLE: {'boot-args': args}}}}

    def test_appends_only_what_is_missing_and_keeps_every_other_argument_in_order(self):
        config = self.config('-v keepsyms=1 debug=0x100 alcid=48 revpatch=sbvmm')
        added = X['ensure_boot_args'](config, ['alcid=48', 'ipc_control_port_options=0', '-crypt_force_avx'])
        self.assertEqual(added, ['ipc_control_port_options=0', '-crypt_force_avx'])
        self.assertEqual(config['NVRAM']['Add'][APPLE]['boot-args'],
                         '-v keepsyms=1 debug=0x100 alcid=48 revpatch=sbvmm ipc_control_port_options=0 -crypt_force_avx')

    def test_is_idempotent_and_never_duplicates(self):
        config = self.config('alcid=48')
        wanted = ['alcid=48', '-crypt_force_avx']
        X['ensure_boot_args'](config, wanted)
        again = X['ensure_boot_args'](config, wanted)
        self.assertEqual(again, [])
        self.assertEqual(config['NVRAM']['Add'][APPLE]['boot-args'], 'alcid=48 -crypt_force_avx')

    def test_another_value_of_the_same_key_is_refused_not_overwritten(self):
        config = self.config('alcid=12 keepsyms=1')
        with self.assertRaisesRegex(SystemExit, 'already has alcid=12, the recipe wants alcid=48'):
            X['ensure_boot_args'](config, ['alcid=48'])
        self.assertEqual(config['NVRAM']['Add'][APPLE]['boot-args'], 'alcid=12 keepsyms=1')

    def test_a_flag_is_not_confused_with_a_key_value(self):
        config = self.config('-crypt_force_avx_other x=1')
        self.assertEqual(X['ensure_boot_args'](config, ['-crypt_force_avx']), ['-crypt_force_avx'])

    def test_missing_boot_args_are_created(self):
        config = {}
        X['ensure_boot_args'](config, ['a=1'])
        self.assertEqual(config['NVRAM']['Add'][APPLE]['boot-args'], 'a=1')


class Base(Fixture):
    def test_the_pinned_reference_config_is_accepted_whatever_its_identity(self):
        X['check_base'](with_identity(GOLDEN), DATA)
        other = copy.deepcopy(GOLDEN)
        other['PlatformInfo']['Generic'].update(SystemSerialNumber='C02OTHERSER99', ROM=b'\x09' * 6)
        X['check_base'](other, DATA)

    def test_any_other_change_is_refused_and_names_the_section(self):
        for edit, section in ((lambda c: c['Kernel']['Quirks'].update(AppleXcpmCfgLock=False), 'Kernel'),
                              (lambda c: c['UEFI']['Drivers'].pop(), 'UEFI'),
                              (lambda c: c['PlatformInfo']['Generic'].update(SystemProductName='MacBookPro16,2'), 'PlatformInfo'),
                              (lambda c: c['NVRAM']['Add'][APPLE].update({'boot-args': 'x'}), 'NVRAM')):
            config = with_identity(GOLDEN)
            edit(config)
            self.write_config(config)
            with self.assertRaisesRegex(SystemExit, 'not the pinned reference EFI config \\(differs in: %s\\)' % section):
                self.run_recipe()
            self.assertFalse((self.esp/'EFI/OC/Kexts/CryptexFixup.kext').exists())

    def test_a_target_without_the_pin_is_refused(self):
        self.target.write_text(json.dumps({}))
        with self.assertRaisesRegex(SystemExit, 'not the x509fa target'):
            self.run_recipe()


class Cryptex(Fixture):
    def test_the_bundle_is_written_exactly_and_loaded_right_after_lilu(self):
        record = self.run_recipe()
        bundle = self.esp/'EFI/OC/Kexts/CryptexFixup.kext'
        written = {str(p.relative_to(bundle)): p.read_bytes() for p in bundle.rglob('*') if p.is_file()}
        self.assertEqual(written, BUNDLE)                                  # no dSYM, nothing else
        add = [k['BundlePath'] for k in self.config()['Kernel']['Add']]
        self.assertEqual(add[add.index('Lilu.kext') + 1], 'CryptexFixup.kext')
        self.assertEqual(add.count('CryptexFixup.kext'), 1)
        entry = next(k for k in self.config()['Kernel']['Add'] if k['BundlePath'] == 'CryptexFixup.kext')
        self.assertEqual(entry, REAL['cryptexfixup']['entry'])
        self.assertTrue(entry['Enabled'])
        self.assertEqual(record['cryptexfixup']['inserted_at_kernel_add_index'], add.index('CryptexFixup.kext'))

    def test_a_changed_file_in_the_payload_is_refused_before_anything_is_written(self):
        bad = payload(dict(BUNDLE, **{'Contents/MacOS/CryptexFixup': b'tampered'}))
        self.tar = oclp_tar(self.root/'bad.tar', bad)
        before = (self.esp/'EFI/OC/config.plist').read_bytes()
        with self.assertRaisesRegex(SystemExit, 'payload zip is not the pinned one'):
            self.run_recipe()
        data = test_data(bad, BUNDLE)                                         # the zip matches, the file does not
        data['cryptexfixup']['files'] = {p: hashlib.sha256(c).hexdigest() for p, c in BUNDLE.items()}
        with self.assertRaisesRegex(SystemExit, 'CryptexFixup.kext differs from its pin: Contents/MacOS/CryptexFixup'):
            self.run_recipe(data=data)
        self.assertEqual((self.esp/'EFI/OC/config.plist').read_bytes(), before)
        self.assertFalse((self.esp/'EFI/OC/Kexts/CryptexFixup.kext').exists())

    def test_an_extra_or_missing_file_is_refused(self):
        extra = payload(dict(BUNDLE, **{'Contents/Resources/extra': b'x'}))
        self.tar = oclp_tar(self.root/'extra.tar', extra)
        data = test_data(extra, BUNDLE)
        with self.assertRaisesRegex(SystemExit, 'differs from its pin: Contents/Resources/extra'):
            self.run_recipe(data=data)

    def test_a_payload_that_is_not_in_the_source_is_refused(self):
        with tarfile.open(self.root/'empty.tar', 'w'):
            pass
        self.tar = self.root/'empty.tar'
        with self.assertRaisesRegex(SystemExit, 'is not in the OCLP source'):
            self.run_recipe()

    def test_without_lilu_it_is_refused(self):
        config = with_identity(GOLDEN)
        config['Kernel']['Add'] = [k for k in config['Kernel']['Add'] if k['BundlePath'] != 'Lilu.kext']
        with self.assertRaisesRegex(SystemExit, 'loads no Lilu.kext'):
            X['add_cryptexfixup'](config, REAL['cryptexfixup'])

    def test_a_copy_already_there_is_replaced(self):
        stale = self.esp/'EFI/OC/Kexts/CryptexFixup.kext/Contents/old'
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b'stale')
        self.run_recipe()
        self.assertFalse(stale.exists())
        config = self.config()
        config['Kernel']['Add'].append(dict(REAL['cryptexfixup']['entry']))        # a second entry elsewhere
        X['add_cryptexfixup'](config, REAL['cryptexfixup'])
        self.assertEqual([k['BundlePath'] for k in config['Kernel']['Add']].count('CryptexFixup.kext'), 1)


class Edits(Fixture):
    def test_sip_and_the_delete_keys(self):
        before = self.config()
        self.assertEqual(before['NVRAM']['Add'][APPLE]['csr-active-config'], b'\x00\x00\x00\x00')
        self.assertNotIn('csr-active-config', before['NVRAM']['Delete'][APPLE])
        record = self.run_recipe()
        after = self.config()
        self.assertEqual(after['NVRAM']['Add'][APPLE]['csr-active-config'], bytes.fromhex('03080000'))
        self.assertEqual(sorted(after['NVRAM']['Delete'][APPLE]), sorted(before['NVRAM']['Delete'][APPLE] + ['csr-active-config']))
        self.assertIn('boot-args', after['NVRAM']['Delete'][APPLE])
        self.assertEqual(record['sip'], dict(before='00000000', after='03080000'))
        self.assertEqual(record['nvram_delete_added'], ['csr-active-config'])

    def test_the_boot_args_of_the_reference_survive_and_the_missing_ones_are_added(self):
        self.run_recipe()
        args = self.config()['NVRAM']['Add'][APPLE]['boot-args'].split()
        ref = GOLDEN['NVRAM']['Add'][APPLE]['boot-args'].split()
        self.assertEqual(args[:len(ref)], ref)                                 # every reference argument, same order
        self.assertEqual(args[len(ref):], ['ipc_control_port_options=0', '-crypt_force_avx'])
        self.assertEqual(args.count('alcid=48'), 1)

    def test_nothing_outside_the_declared_places_changes(self):
        before = with_identity(GOLDEN)
        self.run_recipe()
        after = self.config()
        self.assertEqual(X['canonical'](X['without_declared'](before, REAL)), X['canonical'](X['without_declared'](after, REAL)))
        for section in ('ACPI', 'Booter', 'DeviceProperties', 'Misc', 'PlatformInfo', 'UEFI'):
            self.assertEqual(X['canonical'](before[section]), X['canonical'](after[section]), section)
        for part in ('Patch', 'Block', 'Quirks', 'Emulate', 'Force', 'Scheme'):
            self.assertEqual(X['canonical'](before['Kernel'].get(part)), X['canonical'](after['Kernel'].get(part)), part)

    def test_the_smbios_identity_is_untouched_byte_for_byte(self):
        self.run_recipe()
        generic = self.config()['PlatformInfo']['Generic']
        for key, value in IDENTITY.items():
            self.assertEqual(generic[key], value, key)
        self.assertEqual(generic['SystemProductName'], 'MacBookPro15,2')
        self.assertEqual(self.config()['PlatformInfo'], with_identity(GOLDEN)['PlatformInfo'])

    def test_no_driver_is_added_and_the_apfs_settings_stay(self):
        before = with_identity(GOLDEN)
        self.run_recipe()
        after = self.config()
        self.assertEqual(after['UEFI']['Drivers'], before['UEFI']['Drivers'])
        self.assertEqual(after['UEFI']['APFS'], before['UEFI']['APFS'])
        self.assertFalse([p for p in (self.esp/'EFI/OC/Drivers').glob('*')] if (self.esp/'EFI/OC/Drivers').exists() else [])

    def test_an_edit_outside_the_declared_places_is_caught(self):
        before, after = with_identity(GOLDEN), with_identity(GOLDEN)
        after['Kernel']['Quirks']['AppleXcpmCfgLock'] = False
        self.assertNotEqual(X['canonical'](X['without_declared'](before, REAL)), X['canonical'](X['without_declared'](after, REAL)))
        after = with_identity(GOLDEN)
        after['PlatformInfo']['Generic']['SystemProductName'] = 'iMac20,1'
        self.assertNotEqual(X['canonical'](X['without_declared'](before, REAL)), X['canonical'](X['without_declared'](after, REAL)))

    def test_a_second_run_changes_nothing(self):
        self.run_recipe()
        once = (self.esp/'EFI/OC/config.plist').read_bytes()
        with self.assertRaisesRegex(SystemExit, 'not the pinned reference EFI config'):
            self.run_recipe()                                  # it only runs on the base ESP: the pin no longer holds
        self.assertEqual((self.esp/'EFI/OC/config.plist').read_bytes(), once)


class Record(Fixture):
    def test_the_record_holds_hashes_and_no_identity(self):
        record = self.run_recipe(self.root/'record.json')
        text = (self.root/'record.json').read_text()
        for secret in (IDENTITY['SystemSerialNumber'], IDENTITY['MLB'], IDENTITY['SystemUUID'], IDENTITY['ROM'].hex()):
            self.assertNotIn(secret, text)
        self.assertEqual(json.loads(text), record)
        pinned = DATA['x509fa_efi']['config']['sha256']
        self.assertEqual(record['config_sha256_sans_identity']['before'], pinned)
        self.assertEqual(record['config_sha256_sans_identity']['pinned'], pinned)
        self.assertNotEqual(record['config_sha256_sans_identity']['after'], pinned)
        self.assertEqual(record['cryptexfixup']['files'], {p: hashlib.sha256(c).hexdigest() for p, c in BUNDLE.items()})
        self.assertEqual(record['script_sha256'], hashlib.sha256((RECIPE/'src/x509fa.py').read_bytes()).hexdigest())
        self.assertEqual(record['boot_args_added'], ['ipc_control_port_options=0', '-crypt_force_avx'])
        for section in ('PlatformInfo', 'UEFI', 'ACPI', 'Booter', 'DeviceProperties', 'Misc'):
            self.assertIn(section, record['untouched'])
        self.assertNotIn('NVRAM', record['untouched'])
        self.assertNotIn('Kernel', record['untouched'])
        self.assertIn('nothing here has been booted', record['scope'])


class Blanking(Fixture):
    """itlwm's Wi-Fi networks are blanked in the image's ESP, and only they."""
    def test_the_networks_are_blanked_to_exactly_the_pinned_bytes(self):
        raw = (self.esp/WIFI_INFO).read_bytes()
        record = self.run_recipe()
        now = (self.esp/WIFI_INFO).read_bytes()
        pinned = wifi_pin()['itlwm.kext']['redacted']['Contents/Info.plist']['blanked_sha256']
        self.assertEqual(hashlib.sha256(now).hexdigest(), pinned)
        value = plistlib.loads(now)
        for net in value['IOKitPersonalities']['itlwm']['WiFiConfig'].values():
            self.assertEqual((net['ssid'], net['password']), ('', ''))
        self.assertEqual(value['Notes'], {'password': 'not-a-network-entry'})
        for secret in (b'fake-net-a', b'fake-pass-a', b'fake-net-b', b'fake-pass-b'):
            self.assertNotIn(secret, now)
        before = plistlib.loads(raw)
        self.assertEqual(X['canonical'](X['redact_plist'](before, WIFI_KEYS)), X['canonical'](value))   # nothing else moved
        self.assertEqual(record['blanked_files'], {WIFI_INFO: pinned})

    def test_another_owners_network_gives_the_same_blanked_bytes(self):
        self.run_recipe()
        first = (self.esp/WIFI_INFO).read_bytes()
        shutil.rmtree(self.esp/'EFI/OC/Kexts/CryptexFixup.kext')                 # start over from a base ESP
        self.write_config(with_identity(GOLDEN))
        (self.esp/WIFI_INFO).write_bytes(wifi_plist([('my-home-network', 'my-secret-pw-1'), ('', 'x')]))
        self.run_recipe()
        self.assertEqual((self.esp/WIFI_INFO).read_bytes(), first)                # same file, whoever's network it was

    def test_a_different_number_of_networks_is_not_only_credentials(self):
        (self.esp/WIFI_INFO).write_bytes(wifi_plist([('a', 'b')] * 4))
        with self.assertRaisesRegex(SystemExit, 'differs from its pin in more than its credentials'):
            self.run_recipe()

    def test_any_other_difference_is_refused_before_anything_is_written(self):
        for mutate in (lambda d: d['IOKitPersonalities']['itlwm'].update(IOProbeScore=1),
                       lambda d: d.update(Extra=True),
                       lambda d: d['IOKitPersonalities']['itlwm']['WiFiConfig'].update(WiFi_9={'ssid': 'a', 'password': 'b'}),
                       lambda d: d['Notes'].update(password='changed')):
            (self.esp/WIFI_INFO).write_bytes(wifi_plist(mutate=mutate))
            config_before = (self.esp/'EFI/OC/config.plist').read_bytes()
            with self.assertRaisesRegex(SystemExit, 'differs from its pin in more than its credentials'):
                self.run_recipe()
            self.assertEqual((self.esp/'EFI/OC/config.plist').read_bytes(), config_before)
            self.assertFalse((self.esp/'EFI/OC/Kexts/CryptexFixup.kext').exists())

    def test_a_bad_missing_or_unpinned_file_is_refused(self):
        (self.esp/WIFI_INFO).write_bytes(b'not a plist')
        with self.assertRaisesRegex(SystemExit, 'is not a readable plist'):
            self.run_recipe()
        (self.esp/WIFI_INFO).unlink()
        with self.assertRaisesRegex(SystemExit, 'is pinned redacted and is not in the ESP'):
            self.run_recipe()

    def test_a_pin_whose_blanked_bytes_do_not_match_is_refused(self):
        target = json.loads(self.target.read_text())
        target['x509fa_efi']['kexts']['itlwm.kext']['redacted']['Contents/Info.plist']['blanked_sha256'] = '0' * 64
        self.target.write_text(json.dumps(target))
        with self.assertRaisesRegex(SystemExit, 'blanked is not the pinned bytes'):
            self.run_recipe()
        self.assertIn(b'fake-pass-a', (self.esp/WIFI_INFO).read_bytes())          # nothing was written

    def test_a_target_with_no_redacted_file_blanks_nothing(self):
        target = json.loads(self.target.read_text())
        target['x509fa_efi']['kexts'] = {}
        self.target.write_text(json.dumps(target))
        raw = (self.esp/WIFI_INFO).read_bytes()
        record = self.run_recipe()
        self.assertEqual((self.esp/WIFI_INFO).read_bytes(), raw)
        self.assertEqual(record['blanked_files'], {})

    def test_the_record_holds_no_whole_file_hash_and_no_network(self):
        raw = (self.esp/WIFI_INFO).read_bytes()
        self.run_recipe(self.root/'record.json')
        text = (self.root/'record.json').read_text()
        for secret in ('fake-net-a', 'fake-pass-a', hashlib.sha256(raw).hexdigest()):
            self.assertNotIn(secret, text)

    def test_hao_opencores_whole_file_check_passes_on_the_blanked_copy(self):
        self.run_recipe()
        (self.esp/'EFI/OC/Kexts/itlwm.kext/Contents/MacOS').mkdir(parents=True, exist_ok=True)
        (self.esp/'EFI/OC/Kexts/itlwm.kext/Contents/MacOS/itlwm').write_bytes(b'itlwm binary')
        kexts = json.loads(self.target.read_text())['x509fa_efi']['kexts']
        kexts['itlwm.kext']['files'] = {'Contents/MacOS/itlwm': hashlib.sha256(b'itlwm binary').hexdigest()}
        view = MODULE['assembly_provenance'](kexts)
        config = {'Kernel': {'Add': [dict(Enabled=True, BundlePath='itlwm.kext')]}}
        self.assertEqual(REASONS['provenance_problems'](config, self.esp/'EFI/OC/Kexts', view), [])


class SameFunctionsAsTheTool(unittest.TestCase):
    def test_redaction_and_blanking_agree_with_tools_x509fa_efi(self):
        samples = [wifi_plist(), wifi_plist([('\u00e9t\u00e9 \u7f51', 'p\u00e4ss "<&>')]),
                   plistlib.dumps({'ssid': b'raw', 'password': b'data', 'k': [1, 2.5, True, 'x', b'\x00']}),
                   plistlib.dumps({'a': {'ssid': 's'}, 'b': [{'ssid': 'x', 'password': 'y', 'e': 1}]}), plistlib.dumps({})]
        for raw in samples:
            value = plistlib.loads(raw)
            self.assertEqual(X['canonical'](X['redact_plist'](value, WIFI_KEYS)), MODULE['canonical'](MODULE['redact_plist'](value, WIFI_KEYS)))
            self.assertEqual(plistlib.dumps(X['redact_plist'](value, WIFI_KEYS)), MODULE['blanked_bytes'](raw, WIFI_KEYS))


class NoOutputDir(Fixture):
    def test_an_empty_record_path_writes_no_record_and_still_applies(self):
        """apply.sh passes "" when PATCH_OUTPUT_DIR is unset."""
        record = self.run_recipe('')
        self.assertEqual(record['boot_args_added'], ['ipc_control_port_options=0', '-crypt_force_avx'])
        self.assertEqual([p.name for p in self.root.iterdir() if p.suffix == '.json' and p.name != 'target-data.json'], [])


class WithHaoOpencore(Fixture):
    """The recipe's output through hao-opencore's own config script and reasons check."""
    @staticmethod
    def hao_script():
        text = (TOP/'patches/hao-opencore/apply.sh').read_text()
        return text.split("<<'PYCONFIG'\n", 1)[1].split('\nPYCONFIG', 1)[0]

    def hao(self):
        path = self.esp/'EFI/OC/config.plist'
        subprocess.run([sys.executable, '-I', '-', str(path)], input=self.hao_script().encode(), check=True, capture_output=True)
        return self.config()

    def test_final_boot_args(self):
        self.run_recipe()
        args = self.hao()['NVRAM']['Add'][APPLE]['boot-args'].split()
        self.assertEqual(args, ['keepsyms=1', 'alcid=48', 'revpatch=sbvmm', 'ipc_control_port_options=0', '-crypt_force_avx',
                                '-lilubetaall', 'amfi_get_out_of_my_way=1', 'amfi_force_policy=8', 'auxKCAtBoot=false'])
        for dropped in ('-v', 'debug=0x100'):
            self.assertNotIn(dropped, args)
        self.assertNotIn('-lilubetaall', GOLDEN['NVRAM']['Add'][APPLE]['boot-args'])

    def test_every_element_of_the_final_config_has_a_reason(self):
        self.run_recipe()
        final = self.hao()
        self.assertEqual(REASONS['missing'](final, REASONS['load_reasons'](data=DATA), DATA), [])

    def test_the_final_config_asks_for_the_image_sip_and_replaces_the_stored_value(self):
        self.run_recipe()
        final = self.hao()
        self.assertEqual(final['NVRAM']['Add'][APPLE]['csr-active-config'].hex(), '03080000')
        self.assertIn('csr-active-config', final['NVRAM']['Delete'][APPLE])

    def test_without_the_recipe_hao_opencore_leaves_the_reference_sip_and_lacks_the_arguments(self):
        final = self.hao()                                                   # what the owner's EFI would get alone
        args = final['NVRAM']['Add'][APPLE]['boot-args'].split()
        self.assertEqual(final['NVRAM']['Add'][APPLE]['csr-active-config'], b'\x00\x00\x00\x00')
        self.assertNotIn('ipc_control_port_options=0', args)
        self.assertNotIn('-crypt_force_avx', args)
        self.assertNotIn('CryptexFixup.kext', [k['BundlePath'] for k in final['Kernel']['Add']])


class DataAndWiring(unittest.TestCase):
    def test_the_cryptexfixup_pin_is_hao_opencores_pin(self):
        pin = json.loads((TOP/'patches/hao-opencore/src/kext-provenance.json').read_text())['CryptexFixup.kext']
        self.assertEqual(REAL['cryptexfixup']['files'], pin['files'])
        self.assertEqual(REAL['cryptexfixup']['pinned_by'], 'patches/hao-opencore/src/kext-provenance.json, CryptexFixup.kext')
        self.assertIn('CryptexFixup-v1.0.5-RELEASE.zip', pin['source'])
        self.assertIn(REAL['cryptexfixup']['oclp_source_member'].split('/')[-1], pin['source'])

    def test_the_entry_is_the_one_generic_uses(self):
        text = (TOP/'patches/opencore-generic/src/generic.py').read_text()
        entry = REAL['cryptexfixup']['entry']
        self.assertIn("Arch='x86_64', BundlePath='CryptexFixup.kext', Comment='CryptexFixup', Enabled=True", text)
        self.assertIn("MaxKernel='', MinKernel='%s'" % entry['MinKernel'], text)
        self.assertIn(REAL['cryptexfixup']['oclp_source_member'], text)

    def test_the_arguments_and_their_reasons(self):
        ensure = REAL['boot_args']['ensure']
        self.assertEqual([a['arg'] for a in ensure], ['alcid=48', 'ipc_control_port_options=0', '-crypt_force_avx'])
        for item in ensure:
            self.assertGreater(len(item['reason']), 60, item['arg'])
            self.assertTrue(item['source'], item['arg'])
        hao = json.loads((TOP/'patches/hao-opencore/edits/config.json').read_text())
        arg_reasons = next(e for e in hao['edits'] if e['id'] == 'boot-args')['arg_reasons']
        self.assertEqual(ensure[1]['reason'], arg_reasons['ipc_control_port_options=0'])      # the same words, not a copy of an idea
        self.assertIn('alcid=48', GOLDEN['NVRAM']['Add'][APPLE]['boot-args'].split())            # in the pinned reference
        for arg in REAL['boot_args']['left_to_hao_opencore']:
            self.assertIn(arg, GOLDEN['NVRAM']['Add'][APPLE]['boot-args'].split())

    def test_the_sip_value_is_the_one_hao_opencore_documents(self):
        reasons = json.loads((TOP/'patches/hao-opencore/src/config-reasons.json').read_text())
        self.assertIn('nvram-add:%s:csr-active-config=%s' % (APPLE, REAL['sip']['csr_active_config']), reasons)
        self.assertIn('nvram-delete:%s:csr-active-config' % APPLE, reasons)

    def test_the_cited_sources_exist(self):
        source = REAL['cryptexfixup']['upstream']
        for key in ('release_zip_sha256', 'source_file_sha256', 'source_commit'):
            self.assertRegex(source[key], r'^[0-9a-f]{40,64}$', key)
        self.assertRegex(REAL['cryptexfixup']['oclp_payload_zip_sha256'], r'^[0-9a-f]{64}$')

    def test_the_identity_keys_match_the_x509fa_efi_tool(self):
        self.assertEqual(tuple(X['IDENTITY_KEYS']), tuple(MODULE['IDENTITY_KEYS']))
        self.assertEqual(X['sections'](GOLDEN), DATA['x509fa_efi']['config']['sections'])
        self.assertEqual(hashlib.sha256(X['canonical'](X['sanitized'](GOLDEN))).hexdigest(), DATA['x509fa_efi']['config']['sha256'])
        self.assertEqual(X['canonical'](X['sanitized'](with_identity(GOLDEN))), MODULE['canonical'](MODULE['sanitized'](with_identity(GOLDEN))))

    def test_the_recipe_is_declared_for_this_target_only(self):
        patch = json.loads((RECIPE/'patch.json').read_text())
        self.assertEqual((patch['pack'], patch['stage'], patch['inputs'], patch['validated']), ('x509fa', 'post', ['oclp_source'], False))
        self.assertEqual(patch['requires']['firmware'], ['none'])
        self.assertIn('avx2', patch['requires']['cpu'])
        self.assertTrue((TOP/'pipeline/inputs/common/oclp_source').exists())
        order = [l.split('#')[0].strip() for l in (TOP/'pipeline/order.txt').read_text().splitlines()]
        self.assertEqual(order.index('opencore-x509fa') + 1, order.index('hao-opencore'))          # right before hao-opencore
        self.assertGreater(order.index('opencore-x509fa'), order.index('opencore-generic'))

    def test_the_recipe_runs_only_in_the_x509fa_profile(self):
        names = PATCHES['generate'](str(TOP/'pipeline/profiles/x509fa-efi.json'))
        self.assertIn('opencore-x509fa', names)
        self.assertLess(names.index('opencore-x509fa'), names.index('hao-opencore'))
        for profile in sorted((TOP/'pipeline/profiles').glob('*.json')):
            if profile.stem != 'x509fa-efi':
                self.assertNotIn('opencore-x509fa', PATCHES['generate'](str(profile)), profile.stem)

    def test_apply_sh_calls_the_script_with_the_pinned_inputs(self):
        text = (RECIPE/'apply.sh').read_text()
        self.assertIn('"$P/src/x509fa.py" "$ESP" "$P/inputs/oclp_source" "$HAO_TARGET_DATA" "$RECORD"', text)
        self.assertIn('RECORD="$PATCH_OUTPUT_DIR/opencore-x509fa.json"', text)
        self.assertIn('plutil -lint "$ESP/EFI/OC/config.plist"', text)
        self.assertEqual(subprocess.run(['sh', '-n', str(RECIPE/'apply.sh')]).returncode, 0)


if __name__ == '__main__':
    unittest.main()
