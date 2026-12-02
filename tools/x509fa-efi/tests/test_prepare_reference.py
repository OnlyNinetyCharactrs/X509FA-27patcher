"""tools/x509fa-efi/prepare-reference on made-up EFI folders in temporary checkouts.

Only invented credentials and identity values are used (test_x509fa_efi.py's); the owner's EFI is never needed.
    python3 tools/x509fa-efi/tests/test_prepare_reference.py
"""
import ast
import contextlib
import copy
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import re
import runpy
import shutil
import tempfile
import unittest
import warnings

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[2]
PR_PATH = HERE.parent/'prepare-reference'


def tool():
    loader = importlib.machinery.SourceFileLoader('prepare_reference_under_test', str(PR_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


PR = tool()
FIX = runpy.run_path(str(HERE/'test_x509fa_efi.py'))          # the made-up EFI, its fake credentials and identity
X = FIX['X']


def lock_for(root):
    """pipeline/lock.py as a module whose checkout is ROOT (a runpy copy would not see a changed TOP)."""
    spec = importlib.util.spec_from_file_location('lock_under_test', str(TOP/'pipeline/lock.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.TOP = str(root)
    return module


FAKE, SERIAL, MLB, UUID = FIX['FAKE'], FIX['SERIAL'], FIX['MLB'], FIX['UUID']
ROW, DEST = PR.ROW, PR.STORE_PATH
SECRETS = [s for pair in FAKE for s in pair] + [SERIAL, MLB, UUID, 'ROM']


def edit_config(source, change):
    """Rewrite the source's config after CHANGE(config) (its own config, so only that change is made)."""
    path = X['find_config'](source)
    cfg = plistlib.loads(path.read_bytes())
    change(cfg)
    path.write_bytes(plistlib.dumps(cfg))


def snapshot(root):
    """{relative path: (kind, bytes sha256, mode, mtime_ns)} of a tree, to prove it was not touched."""
    out = {}
    for path in sorted(Path(root).rglob('*')):
        st = path.lstat()
        body = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ''
        out[str(path.relative_to(root))] = (path.is_dir(), body, st.st_mode, st.st_mtime_ns)
    return out


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Env:
    """A temporary checkout (lock folder, a copy of release-classes.json, a target with the pins) and a source EFI."""

    def __init__(self, tmp, **wifi):
        self.tmp = Path(tmp)
        self.root = self.tmp/'repo'
        (self.root/'pipeline/inputs/common').mkdir(parents=True)
        (self.root/'pipeline/targets').mkdir(parents=True)
        shutil.copy(TOP/'pipeline/release-classes.json', self.root/'pipeline/release-classes.json')
        self.source = FIX['make_wifi_reference'](self.tmp/'efi', **wifi)
        self.pins = X['pin'](self.source)[0]
        self.write_target(self.pins)
        self.row = self.root/'pipeline/inputs/common'/ROW
        self.dest = self.root/DEST
        self.classes = self.root/'pipeline/release-classes.json'

    def write_target(self, pins):
        (self.root/'pipeline/targets/x509fa.json').write_text(
            json.dumps(dict(model='x509fa', platform_data=dict(x509fa_efi=pins)), indent=1))

    def run(self, *extra, source=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), warnings.catch_warnings():
            warnings.simplefilter('ignore', ResourceWarning)      # lock.rows() leaves the row files open (upstream)
            code = PR.main([str(source or self.source), '--root', str(self.root), *extra])
        return code, out.getvalue(), err.getvalue()

    def nothing_left(self, test):
        test.assertFalse(self.row.exists())
        test.assertFalse(os.path.lexists(self.dest))
        store = self.root/'store/artifacts'
        test.assertEqual(sorted(p.name for p in store.iterdir()) if store.exists() else [], [])
        test.assertNotIn(ROW, json.loads(self.classes.read_text())['rows'])


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.env = Env(t.name)
        self.original_classes = self.env.classes.read_text()


class Prepare(Case):
    def test_prepares_a_valid_reference(self):
        e = self.env
        before = snapshot(e.source)
        code, out, err = e.run()
        self.assertEqual((code, err), (0, ''), out)
        self.assertIn(': prepared', out)
        self.assertEqual(X['verify'](e.dest, e.pins, e.pins['kexts']), [])                  # the copy is the pinned EFI
        for junk in ('EFI/OC/.DS_Store', 'EFI/OC/Kexts/._Foo.kext'):
            self.assertFalse((e.dest/junk).exists(), junk)
        self.assertTrue((e.dest/'EFI/OC/Resources/Image').is_dir())
        self.assertEqual(snapshot(e.source), before)
        self.assertEqual(sorted(p.name for p in e.dest.parent.iterdir()), ['x509fa-reference-efi'])       # no partial left
        # the row is sealed by lock.py's own mechanism and resolves to the copy
        lock_dir = str(e.root/'pipeline/inputs/common')
        lock = lock_for(e.root)
        digest, path = lock.rows(lock_dir)[ROW]
        self.assertRegex(digest, r'^[0-9a-f]{64}$')
        self.assertEqual(lock.row_hash(lock_dir, ROW, path), digest)
        self.assertEqual(os.path.realpath(lock.path(lock_dir, ROW)), os.path.realpath(e.dest))
        self.assertIn(digest, out)

    def test_the_copy_is_what_the_build_takes(self):
        e = self.env
        e.run()
        built = e.tmp/'built'
        X['build_tree'](e.dest, built, e.pins, e.pins['kexts'])
        self.assertTrue((built/'EFI/OC/config.plist').is_file())

    def test_modes_are_normalised(self):
        e = self.env
        os.chmod(e.source/'EFI/OC/Drivers/X.efi', 0o600)
        os.chmod(e.source/'EFI/OC/Drivers', 0o700)
        e.run()
        self.assertEqual(oct((e.dest/'EFI/OC/Drivers/X.efi').stat().st_mode & 0o777), '0o644')
        self.assertEqual(oct((e.dest/'EFI/OC/Drivers').stat().st_mode & 0o777), '0o755')

    def test_dry_run_writes_nothing(self):
        e = self.env
        code, out, _ = e.run('--dry-run')
        self.assertEqual(code, 0)
        self.assertIn('would prepare', out)
        e.nothing_left(self)
        self.assertEqual(self.env.classes.read_text(), self.original_classes)

    def test_json_report(self):
        code, out, _ = self.env.run('--json')
        data = json.loads(out)
        self.assertEqual((code, data['result'], data['row'], data['path']), (0, 'prepared', ROW, DEST))


class Refusals(Case):
    def refused(self, *needles, source=None):
        e = self.env
        before = snapshot(source or e.source)
        code, out, err = e.run(source=source)
        self.assertEqual((code, out), (1, ''), err)
        for needle in needles:
            self.assertIn(needle, err)
        e.nothing_left(self)
        self.assertEqual(e.classes.read_text(), self.original_classes)
        self.assertEqual(snapshot(source or e.source), before)
        return err

    def test_missing_efi_files(self):
        (self.env.source/'EFI/BOOT/BOOTx64.efi').unlink()
        self.refused('reference has no EFI/BOOT/BOOTx64.efi')

    def test_no_efi_folder(self):
        empty = self.env.tmp/'empty'
        empty.mkdir()
        self.refused('has no EFI/ folder', source=empty)

    def test_missing_files_the_config_needs(self):
        (self.env.source/'EFI/OC/Drivers/X.efi').unlink()
        self.refused('X.efi')

    def test_a_modified_pinned_file(self):
        (self.env.source/'EFI/OC/Drivers/X.efi').write_bytes(b'changed')
        self.refused('not the pinned EFI', 'EFI/OC/Drivers/X.efi: differs from its pin')

    def test_a_modified_kext_file(self):
        (self.env.source/'EFI/OC/Kexts/Foo.kext/Contents/MacOS/Foo').write_bytes(b'changed')
        self.refused('kext Foo.kext file')

    def test_a_modified_config(self):
        edit_config(self.env.source, lambda cfg: cfg['Kernel']['Quirks'].update(AppleXcpmCfgLock=False))
        self.refused('Kernel quirk AppleXcpmCfgLock')

    def test_an_added_file_nobody_pinned(self):
        (self.env.source/'EFI/OC/Drivers/New.efi').write_bytes(b'new')
        self.refused('in the reference, not pinned')

    def test_a_link_is_refused(self):
        os.symlink('/etc/hosts', self.env.source/'EFI/OC/Drivers/Link.efi')
        self.refused('is a link')

    def test_an_unusual_config_spelling(self):
        os.rename(self.env.source/'EFI/OC/Config.plist', self.env.source/'EFI/OC/CONFIG.PLIST')
        self.refused('must be called Config.plist or config.plist')

    def test_a_config_without_identity(self):
        edit_config(self.env.source, lambda cfg: cfg['PlatformInfo']['Generic'].update(MLB=''))
        err = self.refused('PlatformInfo.Generic.MLB is empty or missing')
        self.assertNotIn(SERIAL, err)

    def test_missing_reference_pins(self):
        for key in PR.NEEDED_PINS:
            with self.subTest(missing=key):
                pins = copy.deepcopy(self.env.pins)
                del pins[key]
                self.env.write_target(pins)
                self.refused('the target lacks the pins: ' + key)

    def test_empty_pins_count_as_missing(self):
        pins = copy.deepcopy(self.env.pins)
        pins['kexts'] = {}
        self.env.write_target(pins)
        self.refused('lacks the pins: kexts')

    def test_no_pins_at_all(self):
        (self.env.root/'pipeline/targets/x509fa.json').write_text('{"platform_data": {}}')
        self.refused('has no platform_data.x509fa_efi pins')

    def test_pending_pins_are_never_allowed(self):
        pins = copy.deepcopy(self.env.pins)
        pins['pending'] = {'EFI/OC/Drivers/X.efi': 'unread'}
        del pins['files']['EFI/OC/Drivers/X.efi']
        self.env.write_target(pins)
        self.refused('pending pins')
        with self.assertRaises(SystemExit):                 # and there is no flag to allow them
            self.env.run('--allow-pending')

    def test_every_verification_is_strict(self):
        calls = []
        real = PR.load

        def load(path, name):
            module = real(path, name)
            if hasattr(module, 'verify'):
                inner = module.verify
                module.verify = lambda *a, **k: calls.append(k.get('allow_pending')) or inner(*a, **k)
            return module
        PR.load = load
        self.addCleanup(setattr, PR, 'load', real)
        self.assertEqual(self.env.run()[0], 0)
        self.assertEqual(calls, [False, False])              # the source, then its copy: never allow_pending

    def test_not_a_checkout(self):
        e = self.env
        shutil.rmtree(e.root/'pipeline/inputs')
        self.assertEqual(e.run()[0], 1)


class Existing(Case):
    def test_an_existing_destination_is_not_overwritten(self):
        e = self.env
        e.dest.mkdir(parents=True)
        (e.dest/'marker').write_text('mine')
        before = snapshot(e.dest)
        code, out, err = e.run()
        self.assertEqual(code, 1)
        self.assertIn('not overwritten', err)
        self.assertEqual(snapshot(e.dest), before)
        self.assertFalse(e.row.exists())
        self.assertEqual(e.classes.read_text(), self.original_classes)

    def test_an_existing_sealed_input_is_reported_and_kept(self):
        e = self.env
        self.assertEqual(e.run()[0], 0)
        kept = (snapshot(e.dest), e.row.read_text(), e.classes.read_text())
        code, out, err = e.run('--json')
        data = json.loads(out)
        self.assertEqual((code, err, data['result']), (0, '', 'already-prepared'))
        self.assertFalse(data['secret_files_differ'])
        self.assertEqual((snapshot(e.dest), e.row.read_text(), e.classes.read_text()), kept)
        self.assertIn('already prepared', e.run()[1])

    def test_a_sealed_input_whose_secrets_changed_is_flagged_not_replaced(self):
        e = self.env
        e.run()
        kept = snapshot(e.dest)
        edit_config(e.source, lambda cfg: cfg['PlatformInfo']['Generic'].update(SystemSerialNumber='C02OTHERSERIAL9'))
        code, out, _ = e.run('--json')
        self.assertEqual((code, json.loads(out)['secret_files_differ']), (0, True))
        self.assertEqual(snapshot(e.dest), kept)
        self.assertNotIn('C02OTHERSERIAL9', out)

    def test_a_sealed_input_that_was_changed_is_refused(self):
        e = self.env
        e.run()
        (e.dest/'EFI/OC/Drivers/X.efi').write_bytes(b'tampered')
        code, _, err = e.run()
        self.assertEqual(code, 1)
        self.assertIn('does not hold what', err)

    def test_a_sealed_row_without_its_store_copy_is_refused(self):
        e = self.env
        e.run()
        shutil.rmtree(e.dest)
        code, _, err = e.run()
        self.assertEqual(code, 1)
        self.assertIn('is not there', err)

    def test_an_unsealed_row_is_refused_and_kept(self):
        e = self.env
        e.row.write_text('- ' + DEST + '\n')
        code, _, err = e.run()
        self.assertEqual(code, 1)
        self.assertIn('unsealed', err)
        self.assertEqual(e.row.read_text(), '- ' + DEST + '\n')
        self.assertFalse(os.path.lexists(e.dest))

    def test_a_row_pointing_elsewhere_is_refused(self):
        e = self.env
        e.row.write_text('- store/artifacts/other\n')
        self.assertEqual(e.run()[0], 1)
        e.row.write_text('0' * 64 + ' store/artifacts/other\n')
        code, _, err = e.run()
        self.assertEqual(code, 1)
        self.assertIn('points elsewhere', err)

    def test_a_malformed_row_is_refused(self):
        e = self.env
        e.row.write_text('one two three four\n')
        code, _, err = e.run()
        self.assertEqual(code, 1)
        self.assertIn('cannot be read', err)

    def test_another_class_entry_is_left_alone(self):
        e = self.env
        data = json.loads(e.classes.read_text())
        data['rows'][ROW] = {'class': 'ours', 'publish': 'tar', 'reason': 'not this tool\'s'}
        e.classes.write_text(json.dumps(data, indent=1) + '\n')
        kept = e.classes.read_text()
        code, _, err = e.run()
        self.assertEqual(code, 1)
        self.assertIn('left alone', err)
        self.assertEqual(e.classes.read_text(), kept)
        self.assertFalse(e.row.exists() or os.path.lexists(e.dest))

    def test_a_missing_class_entry_of_a_prepared_input_is_added(self):
        e = self.env
        e.run()
        e.classes.write_text(self.original_classes)
        code, out, _ = e.run()
        self.assertEqual(code, 0)
        self.assertIn('missing class entry, added', out)
        self.assertEqual(json.loads(e.classes.read_text())['rows'][ROW], PR.CLASS_ENTRY)


class Failures(Case):
    def fail_with(self, **patches):
        e = self.env
        real = PR.load

        def load(path, name):
            module = real(path, name)
            for attribute, value in patches.items():
                if hasattr(module, attribute):
                    setattr(module, attribute, value)
            return module
        PR.load = load
        self.addCleanup(setattr, PR, 'load', real)

    def test_a_sealing_failure_leaves_nothing(self):
        self.fail_with(seal=lambda lock, name: (_ for _ in ()).throw(SystemExit('disk full')))
        before = snapshot(self.env.source)
        code, out, err = self.env.run()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('sealing failed: disk full', err)
        self.env.nothing_left(self)
        self.assertEqual(self.env.classes.read_text(), self.original_classes)
        self.assertEqual(snapshot(self.env.source), before)

    def test_a_seal_that_leaves_the_row_unsealed_leaves_nothing(self):
        self.fail_with(seal=lambda lock, name: 'did nothing')
        code, _, err = self.env.run()
        self.assertEqual(code, 1)
        self.assertIn('did not seal', err)
        self.env.nothing_left(self)

    def test_a_class_file_that_cannot_be_written_undoes_the_rest(self):
        e = self.env
        real = Path.write_text

        def write_text(path, data, *a, **k):
            if Path(path) == e.classes and ROW in data:
                raise OSError('read-only')
            return real(path, data, *a, **k)
        Path.write_text = write_text
        self.addCleanup(setattr, Path, 'write_text', real)
        with self.assertRaises(OSError):
            e.run()
        e.nothing_left(self)
        self.assertEqual(e.classes.read_text(), self.original_classes)

    def test_an_interrupt_leaves_nothing(self):
        def seal(lock, name):
            raise KeyboardInterrupt
        self.fail_with(seal=seal)
        with self.assertRaises(KeyboardInterrupt):
            self.env.run()
        self.env.nothing_left(self)

    def test_a_copy_that_does_not_verify_is_not_kept(self):
        real = PR.copy_efi

        def copy(x, source, out):
            result = real(x, source, out)
            (Path(out)/'EFI/OC/Drivers/X.efi').write_bytes(b'bit rot')
            return result
        PR.copy_efi = copy
        self.addCleanup(setattr, PR, 'copy_efi', real)
        code, _, err = self.env.run()
        self.assertEqual(code, 1)
        self.assertIn('the copy is not the pinned EFI', err)
        self.env.nothing_left(self)


class Reproducible(unittest.TestCase):
    def prepared(self, tmp, mutate=None, **wifi):
        e = Env(tmp, **wifi)
        if mutate:
            mutate(e)
        code, out, _ = e.run('--json')
        self.assertEqual(code, 0, out)
        return e, json.loads(out)

    def test_the_same_efi_seals_to_the_same_row_and_report(self):
        def different_files(e):                       # same bytes, other times and permissions
            for i, path in enumerate(sorted(e.source.rglob('*'))):
                os.utime(path, (1_000_000 + i, 2_000_000 + i))
                if path.is_file():
                    os.chmod(path, 0o600 if i % 2 else 0o664)
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            one, first = self.prepared(a)
            two, second = self.prepared(b, different_files)
            self.assertEqual(first, second)
            self.assertEqual(one.row.read_text(), two.row.read_text())
            self.assertEqual(one.classes.read_text(), two.classes.read_text())

    def test_the_hash_depends_on_neither_the_identity_nor_the_wifi_networks(self):
        def other_identity(e):
            edit_config(e.source, lambda cfg: cfg['PlatformInfo']['Generic'].update(
                SystemSerialNumber='C02ANOTHER0001', SystemUUID='99999999-8888-7777-6666-555555555555'))
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b, tempfile.TemporaryDirectory() as c:
            _, base = self.prepared(a)
            _, identity = self.prepared(b, other_identity)
            _, wifi = self.prepared(c, data=FIX['wifi_data']([('another-net', 'another-pass')]))
            self.assertEqual(base['sha256'], identity['sha256'])
            self.assertEqual(base['sha256'], wifi['sha256'])

    def test_any_other_change_changes_the_hash_and_is_refused_first(self):
        # the hash covers every file but the two secret ones; a change there never gets as far as sealing
        with tempfile.TemporaryDirectory() as a:
            e = Env(a)
            (e.source/'EFI/OC/ACPI/SSDT-A.aml').write_bytes(b'other')
            self.assertEqual(e.run()[0], 1)


class NoSecrets(Case):
    def test_no_credential_identity_or_derived_hash_is_written_or_printed(self):
        e = self.env
        plist = (e.source/'EFI/OC/Kexts/itlwm.kext/Contents/Info.plist').read_bytes()
        config = (e.source/'EFI/OC/Config.plist').read_bytes()
        derived = [sha(plist), sha(config)] + [sha(s.encode()) for pair in FAKE for s in pair] \
            + [sha(s.encode()) for s in (SERIAL, MLB, UUID)]
        outputs = []
        for args in (('--dry-run',), (), (), ('--json',)):                      # fresh, then already prepared
            code, out, err = e.run(*args)
            self.assertEqual(code, 0)
            outputs += [out, err]
        e.source.joinpath('EFI/OC/Drivers/X.efi').write_bytes(b'x')
        outputs += list(e.run()[1:])                                              # a refusal too
        tracked = [e.row.read_text(), e.classes.read_text(), (e.root/'pipeline/targets/x509fa.json').read_text()]
        for blob in outputs + tracked:
            for secret in SECRETS + derived:
                self.assertNotIn(secret, blob)
        # nothing outside the store holds them, byte for byte
        for path in e.root.rglob('*'):
            if path.is_file() and 'store' not in path.relative_to(e.root).parts:
                data = path.read_bytes()
                for secret in SECRETS[:-1]:
                    self.assertNotIn(secret.encode(), data, str(path))
        # the store copy does: that is the point of a private, never-published row
        self.assertIn(b'fake-pass-one', (e.dest/'EFI/OC/Kexts/itlwm.kext/Contents/Info.plist').read_bytes())


class Classification(Case):
    def test_the_row_is_dev_local_and_the_rest_of_the_file_is_untouched(self):
        e = self.env
        e.run()
        after = json.loads(e.classes.read_text())
        before = json.loads(self.original_classes)
        entry = after['rows'].pop(ROW)
        self.assertEqual(entry['class'], 'dev-local')
        self.assertIn('never published', entry['reason'])
        self.assertEqual(after, before)
        self.assertEqual(e.classes.read_text(), json.dumps(json.loads(e.classes.read_text()), indent=1) + '\n')

    def test_release_cut_only_takes_a_dev_local_row_into_a_dev_candidate(self):
        text = (TOP/'pipeline/release-cut').read_text()
        self.assertIn("elif kind == 'dev-local':", text)
        self.assertIn('cut only into a dev candidate', text)


class AssemblyResolution(Case):
    def test_golden_run_reads_the_row_this_tool_makes(self):
        text = (TOP/'pipeline/golden-run').read_text()
        mapping = ast.literal_eval(re.search(r'REFERENCE_ROWS=(\{.*?\})', text).group(1))
        self.assertEqual(mapping['x509fa'], ROW)
        target = json.loads((TOP/'pipeline/targets/x509fa.json').read_text())
        self.assertEqual(target['efi_build']['base'], 'x509fa')
        assembly = json.loads((TOP/'pipeline/assemblies/x509fa-26B131.json').read_text())
        self.assertEqual(assembly['target'], 'x509fa')

    def test_the_row_resolves_from_the_common_lock_where_golden_run_looks(self):
        e = self.env
        e.run()
        lock_dir = str(e.root/'pipeline/inputs/common')
        self.assertEqual(Path(lock_for(e.root).where(lock_dir, ROW)).resolve(), e.dest.resolve())
        self.assertTrue((e.dest/'EFI/OC/OpenCore.efi').is_file())
        self.assertEqual(PR.LOCK_FOLDER, 'pipeline/inputs/common')

    def test_the_committed_target_has_every_pin_the_tool_needs(self):
        pins = PR.pins_of(TOP/'pipeline/targets/x509fa.json', PR.load(PR.HERE/'x509fa_efi.py', 'x'))
        self.assertTrue(all(pins[k] for k in PR.NEEDED_PINS))
        self.assertEqual(pins['pending'], {})
        self.assertIn('itlwm.kext', pins['kexts'])
        self.assertIn('redacted', pins['kexts']['itlwm.kext'])               # the redacted pinning is what is used

    def test_the_hash_leaves_out_exactly_the_files_the_pins_cover_redacted(self):
        x = PR.load(PR.HERE/'x509fa_efi.py', 'x')
        self.assertEqual(PR.secret_files(x), ['EFI/OC/Config.plist', 'EFI/OC/Kexts/itlwm.kext/Contents/Info.plist',
                                              'EFI/OC/config.plist'])
        text = PR.row_text(x)
        self.env.row.write_text(text)
        self.assertEqual(tuple(lock_for(self.env.root).without(str(self.env.row.parent), ROW)), tuple(PR.secret_files(x)))


def setUpModule():
    warnings.filterwarnings('ignore', category=ResourceWarning)      # lock.py leaves some files open (upstream)


if __name__ == '__main__':
    unittest.main()
