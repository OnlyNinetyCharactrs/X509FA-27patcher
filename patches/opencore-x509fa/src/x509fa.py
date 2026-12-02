"""opencore-x509fa: the ASUS VivoBook X509FA's part of the image's OpenCore configuration.

Runs as a post recipe right before hao-opencore, on the ESP that pipeline/stages/build-efi.py (base x509fa) made from the
owner's own EFI. It does four things and proves it did nothing else:

1. CryptexFixup.kext, from the pinned OCLP source (the bytes hao-opencore's kext-provenance pins), loaded right after Lilu;
2. the boot-args this EFI lacks and the image needs, appended once each (existing arguments are never removed or reordered);
3. csr-active-config 0x803, which hao-opencore does not set;
4. NVRAM.Delete for boot-args and csr-active-config, so OpenCore replaces values an earlier boot stored;
5. the Wi-Fi networks of each kext file the target pins redacted (itlwm's Info.plist) blanked in the image's ESP, so
   the image does not carry the owner's network password and hao-opencore's whole-file check has pinned bytes to compare.

Everything is checked before anything is written: the config must be the pinned reference EFI's (its SHA256 without the
machine identity, platform_data.x509fa_efi.config), the OCLP payload and each file of the bundle must match their pinned
SHA256, no argument may clash with one already set, each redacted kext file must be the pinned plist apart from its
credentials and must blank to exactly the pinned bytes. After the edits the config, with those four places removed, must be
identical to the one that came in: the SMBIOS identity, the drivers, the APFS settings and the kernel patches are
never touched. A record of the run (hashes, no identity) is written for the build's output.

usage: x509fa.py ESP OCLP_SOURCE_TAR TARGET_DATA_JSON [RECORD_JSON]
"""
import copy
import datetime
import hashlib
import io
import json
import plistlib
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPLE = '7C436110-AB2A-4BBB-A880-FE41995C9F82'
CONFIG = 'EFI/OC/config.plist'
KEXTS = 'EFI/OC/Kexts'
IDENTITY_KEYS = ('SystemSerialNumber', 'MLB', 'BoardSerialNumber', 'ChassisSerialNumber', 'SystemUUID',
                 'PlatformUUID', 'ROM')                    # as tools/x509fa-efi (a test keeps the two in step)
NAME = 'opencore-x509fa'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def plain(value):
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return {'$data': bytes(value).hex()}
    if isinstance(value, datetime.datetime):
        return {'$date': value.isoformat()}
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError(type(value).__name__)


def canonical(value):
    return json.dumps(plain(value), sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def sanitized(config):
    """CONFIG with the machine identity under PlatformInfo blanked: what the base pin hashes."""
    out = copy.deepcopy(config)

    def walk(node):
        if isinstance(node, dict):
            for key in list(node):
                if key in IDENTITY_KEYS:
                    node[key] = b'' if isinstance(node[key], (bytes, bytearray)) else ''
                else:
                    walk(node[key])
        elif isinstance(node, list):
            for item in node:
                walk(item)
    if isinstance(out.get('PlatformInfo'), dict):
        walk(out['PlatformInfo'])
    return out


def sections(config):
    return {k: sha(canonical(v)) for k, v in sorted(sanitized(config).items())}


def load_data():
    return json.loads((HERE/'data.json').read_text())


def check_base(config, target):
    """Refuse unless CONFIG is the pinned reference EFI's (its identity does not count)."""
    pins = (target.get('x509fa_efi') or {}).get('config')
    if not pins:
        raise SystemExit('%s: the target has no x509fa_efi config pin: this is not the x509fa target' % NAME)
    if sha(canonical(sanitized(config))) != pins['sha256']:
        now = sections(config)
        differ = [k for k in sorted(set(now) | set(pins['sections'])) if now.get(k) != pins['sections'].get(k)]
        raise SystemExit('%s: the ESP config is not the pinned reference EFI config (differs in: %s)'
                         % (NAME, ', '.join(differ)))


def redact_plist(value, keys):
    """VALUE with, in every dict that holds all of KEYS, their values emptied (as tools/x509fa-efi; a test keeps the two in step)."""
    if isinstance(value, dict):
        out = {k: redact_plist(v, keys) for k, v in value.items()}
        if all(k in out for k in keys):
            for k in keys:
                if isinstance(out[k], (str, bytes, bytearray)):
                    out[k] = b'' if isinstance(out[k], (bytes, bytearray)) else ''
        return out
    if isinstance(value, list):
        return [redact_plist(v, keys) for v in value]
    return value


def load_plist(data, what):
    try:
        return plistlib.loads(data)
    except Exception as error:
        raise SystemExit('%s: %s is not a readable plist (%s)' % (NAME, what, type(error).__name__)) from None


def blanking_plan(esp, target):
    """[(path, blanked bytes)] for each kext file the target pins redacted. Refuses unless the file is the pinned plist
    apart from its credentials and blanks to exactly the pinned bytes; reads, writes nothing."""
    plan = []
    for name, entry in sorted(((target.get('x509fa_efi') or {}).get('kexts') or {}).items()):
        for inside, pin in sorted(entry.get('redacted', {}).items()):
            where = '%s/%s/%s' % (KEXTS, name, inside)
            path = esp/where
            if not path.is_file():
                raise SystemExit('%s: %s is pinned redacted and is not in the ESP' % (NAME, where))
            keys = pin['keys']
            value = load_plist(path.read_bytes(), where)
            if sha(canonical(redact_plist(value, keys))) != pin['sha256']:
                raise SystemExit('%s: %s differs from its pin in more than its credentials' % (NAME, where))
            blanked = plistlib.dumps(redact_plist(value, keys))
            if sha(blanked) != pin['blanked_sha256']:
                raise SystemExit('%s: %s blanked is not the pinned bytes (another plistlib?)' % (NAME, where))
            plan.append((path, where, blanked, pin['blanked_sha256']))
    return plan


def key_of(arg):
    key, eq, value = arg.partition('=')
    return (key, value) if eq else (arg, None)


def ensure_boot_args(config, wanted):
    """Append each of WANTED to boot-args if it is not there; never remove, reorder or rewrite an argument. A wanted
    key=value whose key is already set to another value is refused. Returns the arguments added."""
    nvram = config.setdefault('NVRAM', {}).setdefault('Add', {}).setdefault(APPLE, {})
    args = nvram.get('boot-args', '').split()
    added = []
    for want in wanted:
        key, value = key_of(want)
        clash = [a for a in args if value is not None and key_of(a)[0] == key and a != want]
        if clash:
            raise SystemExit('%s: boot-args already has %s, the recipe wants %s' % (NAME, clash[0], want))
        if want not in args:
            args.append(want)
            added.append(want)
    nvram['boot-args'] = ' '.join(args)
    return added


def set_sip(config, sip):
    """csr-active-config to the image's value; NVRAM.Delete lists the keys whose stored values must not win.
    Returns (before as hex or None, after as hex)."""
    nvram = config.setdefault('NVRAM', {}).setdefault('Add', {}).setdefault(APPLE, {})
    before = nvram.get('csr-active-config')
    nvram['csr-active-config'] = bytes.fromhex(sip['csr_active_config'])
    return (before.hex() if before is not None else None), sip['csr_active_config']


def ensure_delete(config, keys):
    delete = config.setdefault('NVRAM', {}).setdefault('Delete', {}).setdefault(APPLE, [])
    added = [k for k in keys if k not in delete]
    delete.extend(added)
    return added


def cryptex_files(oclp_tar, data):
    """{path in the bundle: bytes} of CryptexFixup.kext from the pinned OCLP payload, every hash checked."""
    spec = data['cryptexfixup']
    with tarfile.open(oclp_tar) as tar:
        try:
            member = tar.extractfile(spec['oclp_source_member'])
        except KeyError:
            member = None
        if member is None:
            raise SystemExit('%s: %s is not in the OCLP source' % (NAME, spec['oclp_source_member']))
        blob = member.read()
    if sha(blob) != spec['oclp_payload_zip_sha256']:
        raise SystemExit('%s: the OCLP payload zip is not the pinned one (sha256 %s)' % (NAME, sha(blob)))
    bundle, files = spec['bundle'], {}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for name in z.namelist():
            at = name.find(bundle + '/')
            if at < 0 or (at > 0 and name[at - 1] != '/') or name.endswith('/') or '.dSYM' in name:
                continue
            files[name[at + len(bundle) + 1:]] = z.read(name)
    have = {p: sha(b) for p, b in files.items()}
    if have != spec['files']:
        raise SystemExit('%s: %s differs from its pin: %s' % (NAME, bundle, ', '.join(sorted(
            k for k in set(have) | set(spec['files']) if have.get(k) != spec['files'].get(k)))))
    return files


def add_cryptexfixup(config, spec):
    """Kernel.Add entry right after Lilu (replacing one already there); returns its index."""
    add = config['Kernel']['Add']
    if spec['loaded_after'] not in [k['BundlePath'] for k in add]:
        raise SystemExit('%s: the config loads no %s; %s needs it' % (NAME, spec['loaded_after'], spec['bundle']))
    add[:] = [k for k in add if k['BundlePath'] != spec['bundle']]
    at = [k['BundlePath'] for k in add].index(spec['loaded_after']) + 1
    add.insert(at, dict(spec['entry']))
    return at


def without_declared(config, data):
    """CONFIG minus the places the recipe may change: the rest must come out of it as it went in."""
    out = copy.deepcopy(config)
    bundle = data['cryptexfixup']['bundle']
    out['Kernel']['Add'] = [k for k in out['Kernel']['Add'] if k['BundlePath'] != bundle]
    nvram = out.get('NVRAM', {})
    nvram.get('Add', {}).get(APPLE, {}).pop('boot-args', None)
    nvram.get('Add', {}).get(APPLE, {}).pop('csr-active-config', None)
    nvram.get('Delete', {}).pop(APPLE, None)
    return out


def apply(esp, oclp_tar, target_path, record_path=None, data=None):
    """Run the recipe on ESP; DATA is data.json (a test passes its own pins)."""
    esp = Path(esp)
    data, target = data or load_data(), json.loads(Path(target_path).read_text())
    config_path = esp/CONFIG
    config = plistlib.loads(config_path.read_bytes())
    before = copy.deepcopy(config)
    check_base(config, target)
    files = cryptex_files(oclp_tar, data)                  # everything is checked before anything is written
    blanking = blanking_plan(esp, target)
    added = ensure_boot_args(config, [a['arg'] for a in data['boot_args']['ensure']])
    sip_before, sip_after = set_sip(config, data['sip'])
    deleted = ensure_delete(config, list(data['nvram_delete']))
    position = add_cryptexfixup(config, data['cryptexfixup'])
    if canonical(without_declared(before, data)) != canonical(without_declared(config, data)):
        raise SystemExit('%s: the edits changed something outside the declared places (a bug)' % NAME)
    bundle = esp/KEXTS/data['cryptexfixup']['bundle']
    if bundle.exists():
        shutil.rmtree(bundle)
    for path, content in files.items():
        (bundle/path).parent.mkdir(parents=True, exist_ok=True)
        (bundle/path).write_bytes(content)
    for path, _, blanked, _ in blanking:
        path.write_bytes(blanked)
    config_path.write_bytes(plistlib.dumps(config))
    record = dict(
        schema=1, recipe=NAME, script_sha256=sha(Path(__file__).read_bytes()), data_sha256=sha(canonical(data)),
        oclp_source_sha256=sha(Path(oclp_tar).read_bytes()),
        config_sha256_sans_identity=dict(before=sha(canonical(sanitized(before))), after=sha(canonical(sanitized(config))),
                                         pinned=target['x509fa_efi']['config']['sha256']),
        cryptexfixup=dict(files={p: sha(b) for p, b in sorted(files.items())},
                          payload_zip_sha256=data['cryptexfixup']['oclp_payload_zip_sha256'],
                          inserted_at_kernel_add_index=position),
        blanked_files={where: pinned for _, where, _, pinned in blanking},
        boot_args_added=added, sip=dict(before=sip_before, after=sip_after), nvram_delete_added=deleted,
        untouched=sorted(k for k in before if sha(canonical(before[k])) == sha(canonical(config[k]))),
        scope='host-side checks only: nothing here has been booted')
    if record_path:
        Path(record_path).write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
    return record


def main(argv):
    if len(argv) not in (3, 4):
        raise SystemExit(__doc__.split('usage: ')[1])
    apply(*argv)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
