# x509fa-efi

The ASUS VivoBook X509FA's EFI backend. `pipeline/stages/build-efi.py` builds the image's base ESP from the
target's `"efi_build"`; for `pipeline/targets/x509fa.json` that is `"base": "x509fa"`: the machine's own working
OpenCore EFI, checked against pins and copied as it is.

This is the first, base-EFI-only stage. It makes a reproducible copy of the EFI that already works. It changes
nothing in that EFI and adds nothing for macOS 27 (see "Not done yet").

## What it does

`x509fa_efi.py` (stdlib only):

| command | what |
|---|---|
| `scan REFERENCE` | prints the pins a reference EFI would get |
| `pin REFERENCE --target T [--write]` | compares the reference with the target's pins; `--write` adds new pins and fills pending ones. A pin that would change or go away is written only with `--accept-changes` |
| `verify REFERENCE --target T [--allow-pending]` | every problem between the reference and the pins; exit 1 if any |
| `sanitize CONFIG OUT` | the config with its machine identity blanked |

`REFERENCE` is a folder holding `EFI/` as it is on the EFI partition. It is only ever read.

### What is pinned

In the target's `platform_data`:

- `x509fa_efi.config`: SHA256 of the config with serial, MLB, system UUID and ROM blanked, whole and per top-level
  section (so a failure names the section);
- `x509fa_efi.quirks`: every Booter, Kernel and UEFI quirk value;
- `x509fa_efi.device_properties`: SHA256 of each `DeviceProperties` entry;
- `x509fa_efi.files`: SHA256 of every file under `EFI/` that is not inside a kext (SSDTs, drivers, tools,
  OpenCore itself, flags files);
- `kext_provenance`: for each kext bundle the SHA256 of each of its files, `kind` `user-efi`. This is the format
  `patches/hao-opencore/src/config_reasons.py` already checks, so its `--kexts` step works unchanged;
- `opencore_reasons`: a reason for every element of the config (kexts, SSDTs, quirks, DeviceProperties, NVRAM,
  security), as the same checker requires. A reason that starts with `UNTRACED:` says what is not known yet.

`verify` also refuses an enabled SSDT, driver, tool or kext whose file is not there, any file that is not pinned,
and a config with an empty machine identity. The identity is never pinned, never written to a record, and copied
with the config.

### Redacted pins

`itlwm.kext/Contents/Info.plist` is the one file whose owner must be free to change part of it. It is not pinned whole.
`verify` and `pin` read it as a plist, replace the `ssid` and `password` values of every dict that holds both by
empty ones of the same type, and hash what is left (`kext_provenance.itlwm.kext.redacted`, rule `plist-redact`).

- Covered: every other key, value and type, the number of `WiFi_N` entries, any new key beside the credentials,
  and a dict that has only one of the two keys. Changing any of them fails verification.
- Not covered: the credentials, and how the plist is written (spacing, comments, XML or binary): the pin is of what
  the file says.
- A new or removed `WiFi_N` entry changes the pin: run `pin --write --accept-changes`. The pin holds no credential
  and no hash of the whole file, so that is safe to commit. A file that is not a readable plist fails; it never
  falls back to a whole-file hash.
- The build copies the file as it is, credentials included. Its record lists it under `redacted_files` with the
  redacted SHA256 only, never with a hash of the whole file.
- **Two views of the kext pins.** The reference view, `x509fa_efi.kexts`, pins `itlwm.kext/Contents/Info.plist` redacted
  (and its `blanked_sha256`); `verify`, `pin` and the build use it. `kext_provenance` is what hao-opencore's check reads
  when the image is assembled; `assembly_provenance` derives it from the first: the redacted file is pinned whole as its
  *blanked* bytes. hao-opencore's check compares whole files, so `opencore-x509fa` writes those blanked bytes into the
  image's ESP (the Wi-Fi networks emptied, everything else as it was, only after checking the file is the pinned plist
  apart from its credentials). The `blanked_sha256` is a hash of a file with no credentials in it. Consequence: the image's
  ESP does not carry the owner's network password; add networks after the first boot (HeliPort). The build of the
  reference copy itself is unchanged (credentials included); only the image's ESP is blanked.

### Pending pins

A file whose bytes could not be taken intact when the pins were made is listed under `x509fa_efi.pending` and left
out of `files` / `kext_provenance`. Pending fails closed: `verify`, the build and hao-opencore's provenance check
all refuse it. `--allow-pending` (build-efi.py and `verify`) lets a bring-up build go ahead; its record says
`"reproducible": false`.

Nothing is pending now. Three files were first pending, because the archive they were pinned from was damaged
(`EFI/OC/ACPI/SSDT-XOSI.aml`, the `AppleALC` binary, VoodooPS2Controller's `Info.plist`). They were restored from
a second copy of the same EFI only after that copy's CRC32 and size matched the ones the original archive itself
records for them; the restored tree then matched the archive's recorded CRC32 and size for all 72 files. The pin
run reported 3 added, 0 changed, 0 dropped.

## The reference EFI

- **OpenCore 1.0.8, not the pipeline's 1.0.5.** `OpenCore.efi`, `BOOTx64.efi`, `OpenRuntime.efi` and `OpenShell.efi`
  are byte-identical to OpenCore 1.0.8 DEBUG; `OpenCanopy.efi` and `OpenVariableRuntimeDxe.efi` to 1.0.8 RELEASE;
  `HfsPlus.efi` to the OcBinaryData build the `ocbinarydata_hfsplus` row pins. The config uses 1.0.8 keys that
  1.0.5's `ocvalidate` rejects (`HideVerbose` in `UEFI.Drivers`). So this base keeps the reference's own binaries
  and does not replace them with the `--opencore` archive, which is only recorded (with a warning when its version
  differs).
- **The config has four `ocvalidate` 1.0.8 findings.** `OpenCanopy.efi` is loaded while `PickerMode` is not
  `External`; `OpenVariableRuntimeDxe.efi` lacks `LoadEarly` and `OpenRuntime.efi` should load early and after it.
  They are recorded in `platform_data.x509fa_efi.validator_findings`. The EFI works as it is on Sequoia, so the
  build keeps the config byte for byte; changing it is the owner's decision.
- The config file is called `Config.plist` there; the build writes `config.plist`.
- **`itlwm.kext/Contents/Info.plist` holds the Wi-Fi networks** (an `ssid` and `password` per `WiFi_N` entry), so it is
  pinned redacted; see "Redacted pins".
- The `Resources` folders are empty in the copy the pins were made from. `PickerMode` is `Builtin`, so OpenCanopy
  is not drawing a picker.

## Wiring

- `pipeline/targets/x509fa.json`: the hardware facts the owner reported (CPU i7-8565U, UHD 620 8086:3EA0 /
  1043:1961, AX210 8086:2725 / 8086:0024, LPC 9D84, HDA 9DC8, SMBus 9DA3, host bridge 3E34, BIOS X509FA.306), the
  `x509fa` base and the pins. The CPU flags are Intel's documented set for the part, not a capture: confirm with
  `sysctl machdep.cpu.features machdep.cpu.leaf7_features` on the machine. GPU family `intel-cfl` is new in
  `pipeline/patches.py`.
- `packs/x509fa.json` (no recipe yet), `pipeline/profiles/x509fa-efi.json` and its generated set
  `pipeline/sets/x509fa-efi.txt`. The set is the OS layer without `opencore-generic` (which would replace the EFI's
  config with the QEMU reference's). The owner's `vivobook-x509fa` profile still targets `generic`, unchanged.
- `pipeline/golden-run` maps base `x509fa` to the row `x509fa_reference_efi`.

### The input row

`golden-run` reads the EFI from the row `x509fa_reference_efi`. `prepare-reference` makes it from the folder holding
`EFI/` (BOOT and OC), for example the mounted EFI partition or a copy of it:

    python3 tools/x509fa-efi/prepare-reference /path/to/folder-holding-EFI

`--dry-run` checks everything and writes nothing; `--json` prints the report as JSON; `--root` and `--target` name
another checkout or target (the defaults are this checkout and `pipeline/targets/x509fa.json`).

In this order, stopping at the first thing wrong and before anything is written:

1. the target must hold every pin (config, quirks, DeviceProperties, files, kexts) and none pending;
2. the folder is verified against those pins (`verify`; there is no way to allow pending pins);
3. what exists already is looked at. A sealed, intact input is reported and left alone (a second run changes
   nothing). A store copy with no row, an unsealed or malformed row, a row pointing elsewhere, a sealed row whose
   copy was changed or is gone, or another class entry for the row: all refused, never overwritten or repaired;
4. `EFI/` is copied to `store/artifacts/x509fa-reference-efi` (junk skipped, links refused, modes 0644/0755 so the
   same EFI always seals to the same hash) and the copy is verified again;
5. `pipeline/inputs/common/x509fa_reference_efi` is written and sealed with `pipeline/lock.py`;
6. the row is added to `pipeline/release-classes.json` as `dev-local`: never published, because the EFI holds the
   machine's identity and Wi-Fi networks, so a release cut refuses it and a dev candidate uses the Mac's store copy.

A failure in any step undoes what the run did: no row, no store copy and no class entry is left. The folder you name
is only read. Afterwards commit the row and the class entry; the store copy is not tracked.

**What the row's hash covers.** The row's `# hash: without` line leaves out the config (the identity) and itlwm's
`Info.plist` (the Wi-Fi networks), so the sha256 in git depends on neither: it is the same whatever the serial or the
networks. Those two files are still checked, by the target's pins (config with the identity blanked, itlwm's plist
redacted) when the build copies the EFI. The report names no identity, network or credential. The store copy does
hold them, as the EFI does; it stays on the Mac.

To replace a prepared input (a new serial, say) remove the row, its store copy and its class entry by hand and run the
tool again. It will say when the folder's config or itlwm plist is not the stored copy's, and will not touch it.

## Tests

    python3 tools/x509fa-efi/tests/test_x509fa_efi.py      # the module, on a made-up EFI
    python3 tools/x509fa-efi/tests/test_prepare_reference.py   # prepare-reference, in temporary checkouts
    python3 pipeline/tests/test_build_efi_x509fa.py        # the base in build-efi.py; the other bases unchanged
    python3 pipeline/tests/test_x509fa_target.py           # the committed target against the sanitized config

`tests/golden/config.sans-identity.plist` is the EFI's config with the identity blanked: it lets CI check that
every element has a reason and that the pins are the config's, without the EFI. It is not what the build copies.

## Not done yet

These are the next, separate steps (the pack `opencore-x509fa` takes the first three; see its README).

- **SIP.** The image needs `csr-active-config` 0x803; hao-opencore does not set it (it expects OCLP's or the QEMU
  reference's base config to carry it) and this EFI's is `00000000`.
- **CryptexFixup and `-crypt_force_avx`.** hao-opencore expects OCLP's base config to already load CryptexFixup; this
  EFI does not. On a CPU with AVX2 CryptexFixup does nothing without `-crypt_force_avx`.
- **`ipc_control_port_options=0`.** hao-opencore's declared `boot-args` carry it from OCLP's base config; this
  EFI's do not. `alcid=48` (AppleALC layout) is not lost: hao-opencore keeps boot arguments it does not know.
- **SMBIOS.** The reference sets `MacBookPro15,2`; Tahoe's supported list no longer has it and macOS 27 supports no
  Intel model at all. A change is the owner's decision (it needs a new identity).
- **Kernel repairs.** hao-opencore's repairs and IntelCommpage were found necessary on Ivy Bridge; whether Whiskey Lake
  needs them is not known and only a boot settles it.
- **Input and Wi-Fi on macOS 27.** itlwm, the Voodoo kexts and the AX210's Bluetooth are unverified there.
- **APFS driver.** The reference has none and OpenCore's jumpstart loads the driver bundled in the container; whether
  the image's host-made container needs one is untested.
- **A boot.** Nothing here has been built into an image or booted.
