#!/usr/bin/env python3
"""
EWS immobilizer delete for the Bosch M5.2 DME (BMW M44, 0261203667, cal SW 40).

The engine only runs while R82 bit 1 (start permission) is set. A background job sets it every
10 ms, and the EWS verifier at BANK0 0xF470 is the only thing that clears it - when the car's EWS
code doesn't match the one this DME was married to. That's why a used DME won't start a different
car: it's still paired to the donor. This NOPs the three instructions in 0xF470 that clear the bit,
so permission is never taken away. By default it also skips the four fault-logging calls so you
don't get an immobilizer DTC; pass --keep-dtc to leave those alone.

It leaves the rest of 0xF470 intact - RD3 is shared with other subsystems, so blanking the whole
routine would break things. Only the clears (and optionally the fault reports) change. Program
checksum at 0x4000 is re-signed afterwards.

Notes:
  - Only SW40 full reads. The code lives in bank 0, which a 16 KB calibration partial doesn't have.
  - Stock bytes are verified before anything is written; an unknown version or an already-edited
    file is refused.
  - Input is never touched unless you pass --in-place (which writes a .bak first).
  - This removes the factory anti-theft. Your car, your call - and keep the original read.

Usage:
  ews_delete.py check <fullbin>
  ews_delete.py apply <fullbin> [-o OUT] [--in-place] [--keep-dtc]
"""
import argparse, os, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from checksums import Image, crc16_xmodem   # reuse layout detection + CRC + re-sign

NOP = 0xFD                                   # MCS-96 NOP (1 byte)

# SW40 patch sites (CPU address, file offset, original bytes, meaning). Verified against this dump and
# the 1439322 SW40 full read (identical program, program CRC 0xB224).
START_PERM_CLEARS = [            # ANDB R82,#0xFD  ->  NOP NOP NOP  : stop revoking start permission
    (0xF4AA, 0x134AA, bytes.fromhex("71fd82")),
    (0xF5F0, 0x135F0, bytes.fromhex("71fd82")),
    (0xF5F5, 0x135F5, bytes.fromhex("71fd82")),
]
FAULT3_REPORTS = [               # LCALL diag_fault_report(id 3)  ->  NOP NOP NOP  : don't log EWS DTC
    (0xF48A, 0x1348A, bytes.fromhex("ef6c60")),
    (0xF499, 0x13499, bytes.fromhex("ef5d60")),
    (0xF56F, 0x1356F, bytes.fromhex("ef875f")),
    (0xF621, 0x13621, bytes.fromhex("efd55e")),
]
PATCHED = bytes([NOP, NOP, NOP])


def require_sw40_full(img):
    if img.kind != "full":
        raise SystemExit(f"{img.path}: EWS delete needs a full 128 KB read "
                         "(the EWS routine is in bank 0, absent from a 16 KB calibration partial).")
    if img.sw != b"40":
        raise SystemExit(f"{img.path}: calibration SW {img.sw!r} is not supported; only SW '40' is verified. "
                         "The patch offsets differ per version; refusing to touch an unverified layout.")
    if img.hw != b"0261203667":
        raise SystemExit(f"{img.path}: unexpected hardware id {img.hw!r}; refusing.")


def site_state(d, sites):
    """-> ('orig'|'patched'|'unknown', details) for a group of patch sites."""
    orig = sum(1 for _, off, exp in sites if d[off:off + 3] == exp)
    done = sum(1 for _, off, _ in sites if d[off:off + 3] == PATCHED)
    if orig == len(sites): return "orig", ""
    if done == len(sites): return "patched", ""
    return "unknown", f"{orig} original, {done} patched, {len(sites) - orig - done} unrecognised"


def cmd_check(path):
    img = Image(path); require_sw40_full(img)
    print(f"{path}: full read, HW {img.hw.decode()}, SW {img.sw.decode()}")
    sp, spd = site_state(img.d, START_PERM_CLEARS)
    f3, f3d = site_state(img.d, FAULT3_REPORTS)
    print(f"  start-permission clears : {sp}{(' (' + spd + ')') if spd else ''}")
    print(f"  EWS fault-3 logging     : {'present' if f3=='orig' else 'suppressed' if f3=='patched' else 'unknown ('+f3d+')'}")
    if sp == "orig":
        print("  => EWS immobilizer is ACTIVE (stock). This ECU must be paired to the car's EWS to start.")
    elif sp == "patched":
        print("  => EWS immobilizer is DELETED (start permission can no longer be revoked).")
    else:
        print("  => state not recognised; the routine may already be modified differently. Not safe to auto-patch.")
    return 0 if sp in ("orig", "patched") else 1


def cmd_apply(path, out, in_place, keep_dtc):
    img = Image(path); require_sw40_full(img)
    print(f"{path}: full read, HW {img.hw.decode()}, SW {img.sw.decode()}")
    sites = list(START_PERM_CLEARS) + ([] if keep_dtc else list(FAULT3_REPORTS))

    sp, _ = site_state(img.d, START_PERM_CLEARS)
    if sp == "patched":
        print("  start permission already EWS-deleted; nothing to change there.")
    elif sp != "orig":
        raise SystemExit("  start-permission clears don't match the expected stock bytes; refusing "
                         "(file already modified or not a stock SW40 program).")

    changed = 0
    for cpu, off, exp in sites:
        cur = bytes(img.d[off:off + 3])
        if cur == exp:
            img.d[off:off + 3] = PATCHED; changed += 1
            print(f"  patch 0x{cpu:04X} (file 0x{off:05X}): {exp.hex(' ')} -> {PATCHED.hex(' ')}")
        elif cur == PATCHED:
            print(f"  patch 0x{cpu:04X}: already NOP")
        else:
            raise SystemExit(f"  0x{cpu:04X} (file 0x{off:05X}) has unexpected bytes {cur.hex(' ')} "
                             f"(expected {exp.hex(' ')}); refusing to write.")

    # verify: no reachable R82.1 clear remains among the patched sites
    assert all(bytes(img.d[off:off + 3]) == PATCHED for _, off, _ in START_PERM_CLEARS), "start-permission clear survived"

    # re-sign the program checksum (patch bytes live in bank 0, inside the 0x4000 program CRC)
    s, n = img.u16le(0x4006), img.u16le(0x4008)
    new = crc16_xmodem(bytes(img.d[s:s + n]) + bytes(img.d[0xC000:0x1C000]))
    old = img.u16le(0x4000)
    if new != old:
        img.d[0x4000:0x4002] = new.to_bytes(2, "little")
        print(f"  program checksum @0x4000: 0x{old:04X} -> 0x{new:04X}")

    if in_place:
        dst = path; shutil.copy2(path, path + ".bak"); print(f"  backup: {path}.bak")
    else:
        stem, ext = os.path.splitext(path)
        dst = out or f"{stem}.ewsdelete{ext or '.bin'}"
        if os.path.abspath(dst) == os.path.abspath(path):
            raise SystemExit("output equals input; use --in-place to overwrite deliberately")
    open(dst, "wb").write(img.d)
    print(f"  {changed} site(s) patched; EWS immobilizer deleted{' (DTC left in place)' if keep_dtc else ', fault logging suppressed'} -> {dst}")
    print("  Next: verify with  ews_delete.py check '" + dst + "'  and  checksums.py check '" + dst + "'.")
    print("  After flashing, clear stored fault codes once. Keep your original read as a backup.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("check"); c.add_argument("bin")
    a = sub.add_parser("apply"); a.add_argument("bin"); a.add_argument("-o", "--output")
    a.add_argument("--in-place", action="store_true"); a.add_argument("--keep-dtc", action="store_true")
    args = ap.parse_args()
    if args.cmd == "check": sys.exit(cmd_check(args.bin))
    if args.cmd == "apply": sys.exit(cmd_apply(args.bin, args.output, args.in_place, args.keep_dtc))
    ap.print_help(); sys.exit(2)


if __name__ == "__main__":
    main()
