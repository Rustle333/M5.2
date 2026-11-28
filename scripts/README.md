# Scripts

Two Python helpers for the 0261203667 / SW40 DME. Checksums also handle SW34 and the USA 23
calibration. Standard library only, Python 3.8+, no dependencies.

- `checksums.py` checks and corrects the three EPROM CRCs (program, map area, cal code).
- `ews_delete.py` removes the EWS immobilizer check so a used DME starts in another car.

A "full read" is the 128 KB dump, a "partial" is the 16 KB calibration. EWS delete needs a full
read because the code sits in a banked page the partial doesn't contain. Checksums work on either.

The original file is never touched unless you pass `--in-place`, which writes a `.bak` first.

## Checksums

```
python3 scripts/checksums.py check <bin> [<bin> ...]
python3 scripts/checksums.py fix   <bin> [-o out.bin] [--in-place]
```

`check` prints stored vs. computed for each CRC and exits non-zero on any mismatch. `fix` writes a
corrected copy (default `<name>.crcfixed.bin`). Run it after editing a map by hand, since RomRaider
won't flash a dump whose CRCs don't match.

```
$ python3 scripts/checksums.py check "1439322 - EU m5.2 - fullread.bin"
1439322 - EU m5.2 - fullread.bin: full read, HW 0261203667, SW 40
  program   @file 0x04000 (LE)  stored 0xB224  computed 0xB224  OK
  map area  @file 0x0A9D6 (BE)  stored 0xAE6E  computed 0xAE6E  OK
  cal code  @file 0x0B970 (LE)  stored 0x8A83  computed 0x8A83  OK
```

All three are CRC-16/XMODEM (poly 0x1021, init 0). The cal-code range depends on the SW version.
The script reads the version from the ID at 0xBCF2 and, on a full read, cross-checks the range
against the checker instruction in the code before writing. Unknown HW/SW ids are refused.

## EWS delete

```
python3 scripts/ews_delete.py check <fullbin>
python3 scripts/ews_delete.py apply <fullbin> [-o out.bin] [--in-place] [--keep-dtc]
```

The DME only runs while start permission (R82 bit 1) is set. The EWS verifier at bank-0 0xF470
clears that bit when the car's rolling code doesn't match the one the DME was married to, which is
why a used DME won't start a different car. `apply` NOPs the three instructions that clear the bit,
so permission is never revoked, and unless you pass `--keep-dtc` it also NOPs the four fault-logging
calls. Then it re-signs the program checksum. Nothing else changes. It verifies the stock bytes
first and refuses anything that isn't an untouched SW40 full read.

```
$ python3 scripts/ews_delete.py apply mydump.bin
mydump.bin: full read, HW 0261203667, SW 40
  patch 0xF4AA (file 0x134AA): 71 fd 82 -> fd fd fd
  ...
  program checksum @0x4000: 0xB224 -> 0x....
  7 site(s) patched; EWS immobilizer deleted, fault logging suppressed -> mydump.ewsdelete.bin
```

Verify with `ews_delete.py check` and `checksums.py check`, then flash the full read. A 16 KB
calibration write won't carry the change.

### Before you flash
- Confirm EWS is actually the no-start cause. Read the fault memory for an immobilizer code. This
  patch does nothing for a crank sensor, fuel, wiring and so on.
- It removes the factory anti-theft. Only do this to a car you own.
- It's a static byte patch, verified but not bench-tested on a running ECU. Keep your original read.

### Patch sites (SW40)

| offset (file) | stock | meaning |
|---|---|---|
| 0x134AA, 0x135F0, 0x135F5 | `ANDB R82,#0xFD` | clear start permission, NOP x3 |
| 0x1348A, 0x13499, 0x1356F, 0x13621 | `LCALL diag_fault_report` (id 3) | log EWS DTC, NOP x3 (unless `--keep-dtc`) |

Offsets differ per SW version, which is why the script only touches SW40.
