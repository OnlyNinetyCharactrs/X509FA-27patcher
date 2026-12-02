# opencore-x509fa

The ASUS VivoBook X509FA's part of the image's OpenCore configuration (pack `x509fa`, post, right before
hao-opencore). The ESP's config is the owner's own working EFI, copied as it is and verified by the `x509fa` base of
`pipeline/stages/build-efi.py` (`tools/x509fa-efi`). This recipe adds the few things that EFI lacks for a macOS 27 image
and proves it changed nothing else.

**Nothing here has been built into an image or booted. It does not claim that macOS 27 runs on this laptop.**

## What it does

| change | why | provenance |
|---|---|---|
| `CryptexFixup.kext` in Kernel.Add, right after Lilu | hao-opencore expects OCLP's base config to load it; this EFI does not. Without its APFS patch the modified OS cryptex does not graft | the bytes hao-opencore pins (`kext-provenance.json`): upstream 1.0.5 release zip (sha256 `25041d94…`), OCLP 3.0.0-rc.5 payload zip (sha256 `12c97db5…`), files `e386c05d…` and `7d746c6a…`. Every hash is checked before anything is written |
| boot-arg `-crypt_force_avx` | the i7-8565U has AVX2, so CryptexFixup does nothing without it (see 1) | CryptexFixup 1.0.5 `kern_start.cpp` lines 96-103, 107-125 |
| boot-arg `ipc_control_port_options=0` | hao-opencore's declared boot-args carry it from OCLP's base config, which this EFI is not | same words as `hao-opencore/edits/config.json` (a test compares them) |
| boot-arg `alcid=48` (guard) | the reference's AppleALC layout. hao-opencore keeps it (it only drops its own list); this keeps it if that changes | the pinned reference config; `hao-opencore/apply.sh` (a test runs its script) |
| `csr-active-config` `03080000` (SIP 0x803) | the image installs modified System files and kexts. hao-opencore does not set it; this EFI's is `00000000` | `hao-opencore/src/config-reasons.json`, same value and words |
| itlwm's Wi-Fi networks blanked in the ESP | hao-opencore's check compares kext files whole; the networks cannot be pinned (they are the owner's) and should not be in an image anyway | the target's redacted pin and its `blanked_sha256` (`tools/x509fa-efi/README.md`); the recipe checks the plist is the pinned one apart from its credentials and blanks to exactly the pinned bytes |
| `NVRAM.Delete`: `boot-args`, `csr-active-config` | OpenCore sets a variable only if it is not present or is in Delete: the reference's boots have stored `00000000` | OpenCore 1.0.8 Configuration.pdf, NVRAM, Add |

Existing boot arguments are never removed, reordered or rewritten; a wanted `key=value` whose key is already set to
another value stops the recipe. The values are in `src/data.json`, each with its reason and source.

Before writing, the recipe checks that the ESP config is the pinned reference EFI's (SHA256 without the machine identity,
`platform_data.x509fa_efi.config`) and that the OCLP payload and each bundle file match their pins. After editing it
proves that the config, with those four places removed, is identical to the one that came in. So the SMBIOS identity, the
drivers, the APFS settings, the quirks and the kernel patches are not touched. The record written for the build's output
holds hashes and no identity.

## Investigation (2026-11-30)

### 1. Cryptex: CryptexFixup, and is `-crypt_force_avx` needed?

- CryptexFixup 1.0.5 is the newest release (tag `cd1cb635`, 2025-06-14, "Added constants for macOS 26 support"); its
  `kern_start.cpp` is unchanged at HEAD. The kext hao-opencore pins is byte-identical to that release (checked file by file).
- **Source, `pluginStart()`**: on a CPU with AVX2 and no `-crypt_force_avx`, it logs "skipping" and **returns before installing
  anything**. With the argument it installs (a) a userspace route of `_cs_validate_page` that swaps the installer's x86_64
  cryptex name (installer/updater only) and (b), on Ventura and newer, a route of `apfs._authenticate_root_hash` that disables
  APFS's root-hash validation. (b) is what lets the image's modified OS cryptex graft (hao-opencore config reasons).
- **Answer for the i7-8565U** (AVX2): `-crypt_force_avx` is necessary for CryptexFixup to do anything at all, so the APFS
  patch is never applied without it. The generic recipe sets it for the same reason. The argument cannot enable (b) alone.
- Version gate: the plugin's range ends at `KernelVersion::Tahoe` (Darwin 25); on macOS 27 it needs `-cryptbeta` or
  `-lilubetaall`, which hao-opencore adds. Lilu 1.7.2 (the reference's, byte-identical to hao-opencore's pin) has the same
  Tahoe ceiling; Lilu 1.7.3 exists upstream and is not pinned here, so it is not used.
- **Not established**: that `_authenticate_root_hash` exists in macOS 27's `apfs.kext` on this hardware. The repo records that
  the patch worked on 26B131 in QEMU (2026-11-17, a non-AVX2 virtual CPU); on AVX2 hardware nothing has run it.

### 2. Audio and boot-args

- **Correction of an earlier claim:** hao-opencore does not replace `boot-args` wholesale. `edits/config.json` is a
  declaration that tests compare with what `apply.sh`'s script writes; the script drops a fixed list (`-v`, `debug=0x100`, ...)
  and appends its own arguments. The reference's `alcid=48` survives it (tests run the script on the reference config).
- What is really missing from this EFI is what hao-opencore takes from the OCLP base: `ipc_control_port_options=0`, SIP 0x803,
  CryptexFixup. The recipe adds those.
- `-v` and `debug=0x100` are dropped by hao-opencore by design (end-user images). `revpatch=sbvmm` stays and does nothing:
  it is a RestrictEvents argument and this ESP has no RestrictEvents.
- AppleALC 1.9.x on macOS 27 and the Realtek codec's id are not verified.

### 3. SMBIOS: is `MacBookPro15,2` appropriate? (nothing is changed)

- **macOS 27 supports no Intel Mac**, so no Intel SMBIOS is "native" to it (Apple's compatibility list, reported by 9to5Mac,
  TidBITS, How-To Geek, MacSales). The question is only which model gets the fewest model-specific surprises.
- Tahoe (26) still supports four Intel models: MacBookPro16,1, the 13-inch MacBookPro 2020 with four Thunderbolt ports
  (`MacBookPro16,2`), iMac20,1/20,2 and MacPro7,1 (Dortania, "macOS 26: Tahoe"). `MacBookPro15,2` (Coffee Lake U, board id
  `Mac-827FB448E656EC26`) is on neither list. The hao pipeline's generic pack picks iMac20,1 for that reason ("Tahoe supports
  it natively": the donor kexts and OCLP's base config fit it).

| candidate | fits | against |
|---|---|---|
| `MacBookPro15,2` (now) | the owner's working EFI; same CPU generation family; changes nothing | not on Tahoe's list or 27's |
| `MacBookPro16,2` | the Tahoe-supported 13-inch laptop; the usual community choice for a laptop with an Intel iGPU, including a Tahoe Surface Laptop EFI | Ice Lake (Gen11) class, not UHD 620's; a new identity |
| `MacBookPro16,1` | Tahoe-supported | assumes a discrete GPU |
| `iMac20,1` | what the generic pack uses | a desktop: no battery or laptop power model |

- Sources are community material and one report of trouble with `MacBookPro15,2` on Tahoe (MacRumors); none is a test on this
  laptop. **Recommendation:** first boot with the identity unchanged, so a failure cannot be put down to the model. If it points
  to the model, try `MacBookPro16,2`. That needs a new serial, MLB, UUID and ROM from the owner's own tooling; this recipe
  generates none and a test checks the identity is untouched byte for byte.
- Model also decides whether macOS 27's userspace model-gate lists apply (Sidecar, AirPlay to Mac, Continuity Camera; see
  `golden-gate-userspace`). Those lists have not been read for this model, so `x509fa` has no model-gates data.

### 4. Kernel repairs inherited from the Ivy Bridge port

hao-opencore binds these to the image's BootKC on every image (`tools/kc-binder`):

| item | what the repo says it is | CPU-specific? | decision |
|---|---|---|---|
| Initialize early VM range | `kernel-foundation/early_vm.py`, "experimental early-VM repair"; reason: "so the Darwin 27 kernel starts on Ivy Bridge" | no CPU or model test in the producer | kept |
| Ascending early kernel-map bounds | reason: "on this Mac" | none found | kept |
| Bootstrap physical-page aliases + registration | `pv_bootstrap.py`, `bootstrap_pv_alias.S`: "PV bootstrap aliases before zone relocation removes its early mappings"; reason: "survive on Ivy Bridge" | memory-layout related, not a CPU feature | kept |
| IntelCommpage | re-creates the shared-region commpage mapping the Darwin 27 kernel dropped (adapted from xnu `vm_shared_region.c`) and fixes misaligned legacy-SSE `#GP` | no capability table; the SSE fault applies to every x86 CPU | kept |

- I searched all repair producers and the binder for CPU, feature, model and board-id conditionals (`avx`, `f16c`, `cpuid`,
  `ivy`, `haswell`, `skylake`, `sysctl`, `board`): none. Every recipe in this set declares `cpu: any`.
- So nothing can be shown unnecessary from the sources, and nothing shows a CPU dependence. "Found on Ivy Bridge" is where
  they were first needed, not proof of where they stop being needed. **They are left exactly as designed.** Removing any
  of them is a boot experiment, not a documentation question; the recipe does not touch `Kernel.Patch`, `Kernel.Block` or
  `Kernel.Quirks` (a test checks it).
- One hazard that is Ivy-only: the userspace README notes the AV1 software encoder runs AVX2 code without a CPU check, which
  kills the first encode on a CPU without AVX2. This CPU has AVX2.

### 5. APFS: is an extra driver needed?

- OpenCore 1.0.8 documents `EnableJumpstart`: "an APFS EFI driver is bundled in all bootable APFS containers", and loads it
  (subject to ScanPolicy). `MinDate` 0 means 2021-01-01 and `MinVersion` 0 means Big Sur or newer, so a macOS 27 driver is
  accepted. This EFI relies on that and boots Sequoia without an external `apfs.efi`.
- The repo's QEMU path does add one, because "host-created containers may lack a usable jumpstart driver" (an archived note,
  not in the repo). That concerns the image's container as `hao` makes it, not Apple's installer.
- **Decision: no driver is added.** It is not shown to be needed, and an extra driver is a change to a working boot path. The
  symptom that would settle it is no macOS volume in OpenCore's picker; the log shows whether the container's driver loaded.
  A test checks the recipe leaves `UEFI` (drivers and APFS) alone.

### Found while checking, beyond the five questions

- hao-opencore does not set SIP and expects 0x803 from the base config; the reference's is `00000000`.
- OpenCore sets an NVRAM value only if absent or in `Delete`; the reference's NVRAM already holds `csr-active-config=00000000`
  from earlier boots, so changing `Add` alone would silently not apply.

## What it does not do

SMBIOS, drivers, APFS, kernel repairs, quirks, ACPI, DeviceProperties, itlwm and Bluetooth are not touched. No RestrictEvents
and no other kext is added. The three Voodoo/Wi-Fi/audio kexts' behaviour on macOS 27 is not addressed.

## Verify

    python3 patches/opencore-x509fa/tests/test_x509fa.py

The tests run the recipe on the real sanitized config and the real pins of the x509fa target with a made-up OCLP payload, then
through hao-opencore's own config script and reasons check. To run it on the real payload, rebuild the pinned source (see Validation) and run
`python3 -I patches/opencore-x509fa/src/x509fa.py ESP oclp-source.tar TARGET_DATA.json RECORD.json` on a base ESP.

On a first boot, look for: CryptexFixup's log line that it forces the AVX patch (`log show` / `dmesg`, "Cryptex"); no graft
failure before userspace; the audio device (a layout was chosen); and in OpenCore's log whether the APFS driver loaded.

## Validation

NEEDS VALIDATION. Host-side only. What has run (2026-11-30): the unit tests; the recipe on the owner's real EFI (through the
strict x509fa base build) with the **real pinned `oclp_source`** (rebuilt by `pipeline/unpack/build-tools oclp-source-rebuild`
from upstream OCLP `e2107e05` and `target.patch`; its sha256 equals the row's `ff509df0…`), then hao-opencore's own config
script, its reasons check and `ocvalidate` 1.0.8. All real pins matched, every element has a reason, and 19 of 20 kext
bundles passed hao-opencore's provenance comparison; the twentieth, `itlwm.kext`, passed once the recipe blanked its
networks (the next revision, r2). No image has been assembled with this recipe and nothing has been booted on the VivoBook.
Whether CryptexFixup's APFS patch applies on macOS 27 on AVX2 hardware, whether the repairs are needed or harmless on
Whiskey Lake, and whether `MacBookPro15,2` is acceptable are open until a boot.

## Revisions

- r2 Blanks the Wi-Fi networks of each kext file the target pins redacted (itlwm's Info.plist) in the image's ESP, so
  hao-opencore's whole-file provenance check passes for all 20 enabled kext bundles on the real pinned inputs.
- r1 First revision: CryptexFixup (pinned), `-crypt_force_avx`, `ipc_control_port_options=0`, the `alcid=48` guard, SIP
  0x803 and the NVRAM.Delete keys; checks that the config is the pinned reference and that nothing else changed.
