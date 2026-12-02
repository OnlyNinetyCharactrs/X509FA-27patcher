"""The x509fa EFI backend: pin, verify and copy the ASUS VivoBook X509FA's own OpenCore EFI.

Used by pipeline/stages/build-efi.py (efi_build base "x509fa") and, on its own, to make and check the pins:

  x509fa_efi.py scan REFERENCE [--pending PATH[=WHY]]...
        print the pins a reference EFI would get (nothing is written)
  x509fa_efi.py pin REFERENCE --target TARGET.json [--pending PATH[=WHY]]... [--write] [--accept-changes]
        compare the reference with the pins in the target; --write adds new pins and fills pending ones;
        a pin that would change or go away needs --accept-changes as well
  x509fa_efi.py verify REFERENCE --target TARGET.json [--allow-pending]
        every problem between the reference and the target's pins, one per line; exit 1 if there is one
  x509fa_efi.py sanitize CONFIG OUT
        CONFIG with the machine identity blanked (what the repository may hold)

REFERENCE is a folder holding EFI/ (BOOT and OC) as it is on the machine's EFI partition. It is only read.

What is pinned, in the target's platform_data:
- "x509fa_efi": the SHA256 of the config with the machine identity blanked (whole and per top-level section), every
  Booter, Kernel and UEFI quirk, each DeviceProperties entry, and every file under EFI/ that is not inside a kext;
- "x509fa_efi.kexts": for each kext bundle of the reference, the SHA256 of each file in it; kind "user-efi";
- "kext_provenance": the same, as hao-opencore's config_reasons.py checks it when the image is assembled (see
  assembly_provenance): a redacted file there is the one with its secrets blanked, which opencore-x509fa writes.
A file that holds secrets the owner must be free to change is pinned redacted (REDACTED_FILES: itlwm's Info.plist, which
stores the Wi-Fi networks): the plist is read, the "ssid" and "password" values of each network entry are replaced by
empty ones, and the SHA256 of what is left is pinned, under "redacted" in the bundle's entry (with "blanked_sha256", the
SHA256 of that blanked plist written out, which is what the image's ESP holds). Every
other key, value, type and entry stays covered, so a network's credentials may change and nothing else in the file may.
No hash of the whole file is ever kept, and a file that cannot be read as a plist is a failure, not a fallback.
A file whose SHA256 could not be taken is listed under "pending" instead. Pending is not trusted: verify refuses it
unless it is allowed, and a build that allowed it is recorded as not reproducible.

The machine identity (serial, MLB, system UUID, ROM) is never pinned and never written to a record. The build copies
it with the rest of the config, and checks only that it is there.
"""
import argparse
import copy
import datetime
import hashlib
import json
from pathlib import Path
import plistlib
import shutil
import sys

SCHEMA = 1
IDENTITY_KEYS = ('SystemSerialNumber', 'MLB', 'BoardSerialNumber', 'ChassisSerialNumber', 'SystemUUID',
                 'PlatformUUID', 'ROM')
GENERIC_IDENTITY = ('SystemSerialNumber', 'MLB', 'SystemUUID', 'ROM')    # what PlatformInfo.Generic needs
REQUIRED = ('EFI/BOOT/BOOTx64.efi', 'EFI/OC/OpenCore.efi')
CONFIG = 'EFI/OC/config.plist'
KEXTS = 'EFI/OC/Kexts'
QUIRK_SECTIONS = ('Booter', 'Kernel', 'UEFI')
KIND = 'user-efi'
NETWORK_KEYS = ('ssid', 'password')
REDACT_RULE = 'plist-redact'
REDACTED_FILES = {'itlwm.kext': {'Contents/Info.plist': NETWORK_KEYS}}      # kext bundle -> file in it -> keys to redact
ENTRIES = (('ACPI', 'Add', 'EFI/OC/ACPI'), ('UEFI', 'Drivers', 'EFI/OC/Drivers'), ('Misc', 'Tools', 'EFI/OC/Tools'))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def plain(value):
    """A plist value as JSON-able data that means the same on every Python (bytes and dates tagged)."""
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
    raise TypeError('unsupported plist value %r' % type(value).__name__)


def canonical(value):
    """The bytes a pin hashes: sorted keys, no whitespace."""
    return json.dumps(plain(value), sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def blank(value):
    return b'' if isinstance(value, (bytes, bytearray)) else ''


def redact_plist(value, keys):
    """A copy of VALUE in which every dict that holds all of KEYS has their values replaced by empty ones of the same
    type (text by '', data by b''); every other key, value, type and entry is as it was. A dict with only some of KEYS
    is not a network entry and is left whole. The input is not changed."""
    if isinstance(value, dict):
        out = {k: redact_plist(v, keys) for k, v in value.items()}
        if all(k in out for k in keys):
            for k in keys:
                if isinstance(out[k], (str, bytes, bytearray)):
                    out[k] = blank(out[k])
        return out
    if isinstance(value, list):
        return [redact_plist(v, keys) for v in value]
    return value


def redacted_sha256(data, keys):
    """SHA256 of the plist DATA after redact_plist: the same for any credentials, different for anything else.
    Raises ValueError when DATA is not a plist (there is no whole-file fallback)."""
    try:
        value = plistlib.loads(data)
    except Exception as error:
        raise ValueError('not a readable plist (%s)' % type(error).__name__) from None
    return digest(canonical(redact_plist(value, keys)))


def blanked_bytes(data, keys):
    """The plist DATA written out with its secrets blanked (redact_plist), in plistlib's XML form: what opencore-x509fa
    puts in the image's ESP. Its bytes do not depend on the credentials, so their SHA256 may be pinned."""
    try:
        value = plistlib.loads(data)
    except Exception as error:
        raise ValueError('not a readable plist (%s)' % type(error).__name__) from None
    return plistlib.dumps(redact_plist(value, keys))


def assembly_provenance(kexts):
    """The kext provenance hao-opencore's check sees when the image is assembled, from the reference's KEXTS pins: a
    redacted file is pinned whole as its blanked bytes (opencore-x509fa writes them); nothing else differs."""
    out = {}
    for name, entry in kexts.items():
        entry = copy.deepcopy(entry)
        for inside, r in entry.pop('redacted', {}).items():
            entry['files'][inside] = r['blanked_sha256']
        entry['files'] = dict(sorted(entry['files'].items()))
        out[name] = entry
    return out


def sanitized(config):
    """A copy of CONFIG with every machine identity value under PlatformInfo blanked (same type, empty)."""
    out = copy.deepcopy(config)

    def walk(node):
        if isinstance(node, dict):
            for key in list(node):
                if key in IDENTITY_KEYS:
                    node[key] = blank(node[key])
                else:
                    walk(node[key])
        elif isinstance(node, list):
            for item in node:
                walk(item)
    if isinstance(out.get('PlatformInfo'), dict):
        walk(out['PlatformInfo'])
    return out


def identity_problems(config):
    """Names (never values) of identity fields the config needs and does not have: with PlatformInfo.Automatic,
    OpenCore reads them from Generic and an empty one leaves the machine without an identity."""
    info = config.get('PlatformInfo', {})
    if info.get('Automatic') is not True:
        return []
    generic = info.get('Generic', {})
    return ['PlatformInfo.Generic.%s is empty or missing' % k for k in GENERIC_IDENTITY if not generic.get(k)]


def is_junk(name):
    return name == '.DS_Store' or name.startswith('._')


def entries(root):
    """[(relative path, Path, is_dir)] of everything under ROOT/EFI, sorted; junk skipped, links refused."""
    base = Path(root) / 'EFI'
    out = []
    for path in sorted(base.rglob('*')):
        if is_junk(path.name):
            continue
        if path.is_symlink():
            raise ValueError('%s is a link: an EFI partition holds none' % path.relative_to(root))
        out.append((str(path.relative_to(root)), path, path.is_dir()))
    return out


def find_config(root):
    """The config file under EFI/OC however the partition spells its name (FAT does not care), as a Path."""
    found = [p for p in (Path(root) / 'EFI/OC').iterdir() if p.name.lower() == 'config.plist' and p.is_file()]
    if len(found) != 1:
        raise ValueError('%s: want one EFI/OC/config.plist, found %d' % (root, len(found)))
    return found[0]


def load_config(root):
    return plistlib.loads(find_config(root).read_bytes())


def kext_bundle(path):
    return path.split('/Contents/')[0]


def is_kext_member(relative):
    parts = relative.split('/')
    return relative.startswith(KEXTS + '/') and len(parts) > 4 and parts[3].endswith('.kext')


def quirk_pins(config):
    return {s: dict(sorted(config.get(s, {}).get('Quirks', {}).items())) for s in QUIRK_SECTIONS}


def device_pins(config):
    return {path: digest(canonical(props))
            for path, props in sorted(config.get('DeviceProperties', {}).get('Add', {}).items())}


def config_pins(config):
    clean = sanitized(config)
    return dict(sha256=digest(canonical(clean)), sections={k: digest(canonical(v)) for k, v in sorted(clean.items())})


def version_of(bundle):
    """CFBundleShortVersionString of a kext folder, or None when its Info.plist is not a readable plist."""
    try:
        return plistlib.loads((bundle / 'Contents/Info.plist').read_bytes()).get('CFBundleShortVersionString')
    except Exception:
        return None


def upstream_of(name, hashes, known):
    """What hao-opencore's own pins say about kext NAME when its files (HASHES) are exactly the pinned ones: where the
    pinned bytes come from. {} when NAME is not pinned there or differs (the reference's copy is then only "as found")."""
    entry = (known or {}).get(name)
    if not entry or entry.get('files') != hashes:
        return {}
    return {k: v for k, v in dict(pin=name, kind=entry.get('kind'), release=entry.get('release'),
                                  source=entry.get('source')).items() if v}


def pin(root, pending=None, known=None):
    """The pins of the reference under ROOT: (pins for platform_data["x509fa_efi"], kext provenance).
    PENDING {relative path: why}: files present whose bytes are not trusted; they are left out of both.
    KNOWN {kext: entry}: hao-opencore's pins (src/kext-provenance.json); a kext whose files equal its pin there gets an
    "upstream" field saying where those bytes come from."""
    root, pending = Path(root), dict(pending or {})
    config = load_config(root)
    files, kexts, redacted = {}, {}, {}
    for relative, path, is_dir in entries(root):
        if is_dir or relative in pending or relative.lower() == CONFIG.lower():
            continue
        if is_kext_member(relative):
            bundle, inside = relative.split('/')[3], '/'.join(relative.split('/')[4:])
            keys = REDACTED_FILES.get(bundle, {}).get(inside)
            if keys:
                try:
                    content = path.read_bytes()
                    sha, blanked = redacted_sha256(content, keys), digest(blanked_bytes(content, keys))
                except ValueError as error:
                    raise ValueError('%s cannot be pinned: %s' % (relative, error)) from None
                redacted.setdefault(bundle, {})[inside] = dict(rule=REDACT_RULE, keys=list(keys), sha256=sha,
                                                               blanked_sha256=blanked)
                kexts.setdefault(bundle, {})
                continue
            kexts.setdefault(bundle, {})[inside] = digest(path.read_bytes())
        else:
            files[relative] = digest(path.read_bytes())
    provenance = {}
    for name, hashes in sorted(kexts.items()):
        entry = dict(files=dict(sorted(hashes.items())), kind=KIND,
                     note='pinned as found in the reference EFI; not compared with the upstream release',
                     source='the VivoBook X509FA reference EFI (docs: tools/x509fa-efi/README.md)')
        if name in redacted:
            entry['redacted'] = dict(sorted(redacted[name].items()))
        upstream = upstream_of(name, dict(sorted(hashes.items())), known)
        if upstream:
            entry['upstream'] = upstream
        version = version_of(root / KEXTS / name)
        if version:
            entry['version'] = version
        provenance[name] = entry
    pins = dict(schema=SCHEMA, config=config_pins(config), quirks=quirk_pins(config),
                device_properties=device_pins(config), files=dict(sorted(files.items())),
                pending=dict(sorted(pending.items())), kexts=provenance)
    return pins, provenance


def diff(have, want, label):
    """Problems between two flat {key: value} maps: have (the reference) against want (the pins)."""
    bad = []
    for key in sorted(set(have) | set(want)):
        if key not in want:
            bad.append('%s %s: in the reference, not pinned' % (label, key))
        elif key not in have:
            bad.append('%s %s: pinned, not in the reference' % (label, key))
        elif have[key] != want[key]:
            bad.append('%s %s: differs from its pin' % (label, key))
    return bad


def enabled_problems(root, config):
    """Enabled config entries whose file is not there."""
    bad = []
    for section, key, folder in ENTRIES:
        for item in config.get(section, {}).get(key, []):
            if item.get('Enabled') and not (Path(root) / folder / item['Path']).is_file():
                bad.append('%s.%s: %s is enabled and %s/%s is not in the reference' % (
                    section, key, item['Path'], folder, item['Path']))
    for item in config.get('Kernel', {}).get('Add', []):
        if not item.get('Enabled'):
            continue
        bundle = Path(root) / KEXTS / kext_bundle(item['BundlePath'])
        if not bundle.is_dir():
            bad.append('Kernel.Add: %s is enabled and not in the reference' % item['BundlePath'])
            continue
        top = Path(root) / KEXTS / item['BundlePath']
        for field in ('ExecutablePath', 'PlistPath'):
            if item.get(field) and not (top / item[field]).is_file():
                bad.append('Kernel.Add: %s is enabled and its %s %s is not in the reference' % (
                    item['BundlePath'], field, item[field]))
    return bad


def verify(root, pins, provenance=None, allow_pending=False):
    """Every problem between the reference under ROOT and the pins, as strings (empty: it is the pinned EFI).
    PROVENANCE is the reference's kext pins (the pins' "kexts" when not given)."""
    root, bad = Path(root), []
    if provenance is None:
        provenance = (pins or {}).get('kexts') or {}
    missing = [r for r in REQUIRED if not (root / r).is_file()]
    bad += ['reference has no %s' % r for r in missing]
    try:
        config = load_config(root)
    except (ValueError, OSError, plistlib.InvalidFileException) as error:
        return bad + [str(error)]
    if not isinstance(pins, dict) or pins.get('schema') != SCHEMA:
        return bad + ['the target has no platform_data.x509fa_efi pins (schema %d)' % SCHEMA]
    bad += identity_problems(config)
    pending = pins.get('pending', {})
    if pending and not allow_pending:
        bad += ['pending pin %s: %s' % (p, why) for p, why in sorted(pending.items())]
    try:
        fresh, fresh_provenance = pin(root, pending)
    except ValueError as error:
        return bad + [str(error)]
    if fresh['config']['sha256'] != pins['config']['sha256']:
        sections = pins['config']['sections']
        changed = [k for k in sorted(set(sections) | set(fresh['config']['sections']))
                   if sections.get(k) != fresh['config']['sections'].get(k)]
        bad.append('config differs from its pin (identity not compared) in: %s' % ', '.join(changed))
    for section in QUIRK_SECTIONS:
        have, want = fresh['quirks'].get(section, {}), pins['quirks'].get(section, {})
        for name in sorted(set(have) | set(want)):
            if have.get(name) != want.get(name):
                bad.append('%s quirk %s: reference %r, pinned %r' % (section, name, have.get(name), want.get(name)))
    bad += diff(fresh['device_properties'], pins['device_properties'], 'DeviceProperties')
    bad += diff(fresh['files'], pins['files'], 'file')
    bad += enabled_problems(root, config)
    for name in sorted(set(fresh_provenance) | set(provenance)):
        have, want = fresh_provenance.get(name), provenance.get(name)
        if have is None:
            if any(i.get('Enabled') and kext_bundle(i['BundlePath']) == name for i in config['Kernel']['Add']):
                bad.append('kext %s: pinned, not in the reference' % name)
        elif want is None:
            bad.append('kext %s: in the reference, no provenance pinned' % name)
        elif want.get('kind') != KIND:
            bad.append('kext %s: pinned with kind %r, not %r' % (name, want.get('kind'), KIND))
        else:
            bad += diff(have['files'], want['files'], 'kext %s file' % name)
            now = {p: json.dumps(r, sort_keys=True) for p, r in have.get('redacted', {}).items()}
            pinned = {p: json.dumps(r, sort_keys=True) for p, r in want.get('redacted', {}).items()}
            bad += diff(now, pinned, 'kext %s redacted file' % name)
            bad += ['kext %s file %s: pinned both whole and redacted' % (name, p)
                    for p in sorted(set(want['files']) & set(pinned))]
    return bad


def build_tree(root, out, pins, provenance, allow_pending=False):
    """Copy the reference under ROOT to the new folder OUT (EFI/ as it is, the config named config.plist), after
    verifying it; return a summary for the build record. The reference is never written."""
    root, out = Path(root), Path(out)
    problems = verify(root, pins, provenance, allow_pending)
    if problems:
        raise ValueError('the reference EFI is not the pinned one:\n  ' + '\n  '.join(problems))
    out.mkdir(parents=True, exist_ok=False)
    config = find_config(root)
    copied = 0
    for relative, path, is_dir in entries(root):
        target = out / (CONFIG if path == config else relative)
        if is_dir:
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            copied += 1
    pending = sorted(pins.get('pending', {}))
    hidden = redacted_paths(provenance)
    return dict(files=copied, redacted_files=sorted(hidden), config_sha256_sans_identity=pins['config']['sha256'], pending_allowed=pending,
                config_renamed=config.name != 'config.plist', reproducible=not pending)


def redacted_paths(provenance):
    """{path under the reference root: its redacted SHA256} of every file the provenance pins redacted."""
    return {'%s/%s/%s' % (KEXTS, name, inside): r['sha256']
            for name, entry in provenance.items() for inside, r in entry.get('redacted', {}).items()}


HAO_PINS = Path(__file__).resolve().parents[2]/'patches/hao-opencore/src/kext-provenance.json'


def known_pins(path=HAO_PINS):
    """hao-opencore's kext pins, or {} when this checkout has none."""
    try:
        return json.loads(Path(path).read_text())
    except OSError:
        return {}


def parse_pending(items):
    out = {}
    for item in items or []:
        path, _, why = item.partition('=')
        out[path] = why or 'its bytes could not be read intact when the pins were made'
    return out


def target_data(path):
    data = json.loads(Path(path).read_text())
    platform = data.setdefault('platform_data', {})
    return data, platform


def flat(pins, provenance):
    """{key: value} of every pin, to see what a new pin set adds, changes or drops."""
    out = {}
    for name in ('quirks', 'device_properties', 'files'):
        for key, value in pins.get(name, {}).items():
            out['%s:%s' % (name, key)] = value
    if 'config' in pins:
        out['config'] = pins['config']['sha256']
    for name, entry in provenance.items():
        for key, value in entry['files'].items():
            out['kext:%s/%s' % (name, key)] = value
        for key, r in entry.get('redacted', {}).items():
            out['kext:%s/%s (redacted)' % (name, key)] = r['sha256']
            if 'blanked_sha256' in r:
                out['kext:%s/%s (blanked)' % (name, key)] = r['blanked_sha256']
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('scan', 'pin', 'verify', 'sanitize'))
    parser.add_argument('reference', type=Path)
    parser.add_argument('out', nargs='?', type=Path, help='sanitize: where to write')
    parser.add_argument('--target', type=Path)
    parser.add_argument('--pending', action='append', default=[])
    parser.add_argument('--write', action='store_true')
    parser.add_argument('--accept-changes', action='store_true')
    parser.add_argument('--allow-pending', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'sanitize':
        if args.out is None:
            parser.error('sanitize needs CONFIG and OUT')
        args.out.write_bytes(plistlib.dumps(sanitized(plistlib.loads(args.reference.read_bytes()))))
        return 0
    if args.command == 'scan':
        pins, provenance = pin(args.reference, parse_pending(args.pending), known_pins())
        print(json.dumps(dict(x509fa_efi=pins, kext_provenance=provenance), indent=1, sort_keys=True))
        return 0
    if args.target is None:
        parser.error('%s needs --target' % args.command)
    data, platform = target_data(args.target)
    pins = platform.get('x509fa_efi', {})
    provenance = pins.get('kexts') or platform.get('kext_provenance', {})      # the older layout kept them in the latter
    if args.command == 'verify':
        problems = verify(args.reference, pins, provenance, args.allow_pending)
        print('\n'.join(problems) if problems else 'x509fa-efi: the reference is the pinned EFI')
        return 1 if problems else 0
    new, new_provenance = pin(args.reference, parse_pending(args.pending), known_pins())
    old = flat(pins, provenance)
    now = flat(new, new_provenance)
    added = sorted(set(now) - set(old))
    changed = sorted(k for k in set(now) & set(old) if now[k] != old[k])
    gone = sorted(set(old) - set(now))
    print('x509fa-efi: %d pins added, %d changed, %d dropped' % (len(added), len(changed), len(gone)))
    for label, keys in (('changed', changed), ('dropped', gone)):
        for key in keys:
            print('  %s %s' % (label, key))
    if not args.write:
        return 0
    if (changed or gone) and not args.accept_changes:
        print('x509fa-efi: not written: a pin would change or go away (--accept-changes to take it)', file=sys.stderr)
        return 1
    keep = {k: v for k, v in pins.items() if k not in new}
    platform['x509fa_efi'] = dict(keep, **new)
    platform['kext_provenance'] = assembly_provenance(new_provenance)
    args.target.write_text(json.dumps(data, indent=1) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
