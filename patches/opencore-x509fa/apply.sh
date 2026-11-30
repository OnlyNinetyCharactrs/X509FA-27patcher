#!/bin/sh
# opencore-x509fa (post, right before hao-opencore; pack x509fa): the ASUS VivoBook X509FA's part of OpenCore. The ESP's
# config is the owner's own EFI (build-efi.py, base x509fa). This adds CryptexFixup (pinned OCLP bytes), the boot-args the
# image needs and this EFI lacks (ipc_control_port_options=0, -crypt_force_avx; alcid=48 is kept), SIP 0x803 and the
# NVRAM.Delete keys that make them apply, and proves it changed nothing else (SMBIOS identity, drivers, APFS settings,
# kernel patches). hao-opencore then adds the Darwin 27 parts and checks every element's reason.
set -eu
# The kit's Python for the Mac the assembly runs on (golden-image.py sets OCLP_PYTHON); the builder VM's share copy
# for the legacy runner.
PY=${OCLP_PYTHON:-/private/var/ssdshare/py/bin/python3.12}
RECORD=
[ -z "${PATCH_OUTPUT_DIR:-}" ] || RECORD="$PATCH_OUTPUT_DIR/opencore-x509fa.json"
"$PY" -I "$P/src/x509fa.py" "$ESP" "$P/inputs/oclp_source" "$HAO_TARGET_DATA" "$RECORD"
plutil -lint "$ESP/EFI/OC/config.plist"
