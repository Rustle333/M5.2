#!/usr/bin/env python3
"""
Check / correct the EPROM checksums of the Bosch M5.2 (87C196KN) DME, 0261203667 family.

All checksums are CRC-16/XMODEM (poly 0x1021, init 0x0000, no reflection, no final xor), computed by the
on-chip OTP routine 0x2900. Three CRCs exist (CPU addresses; full read: file offset = CPU address for 0x4000-0xBFFF,
banked pages at file 0x0C000-0x1BFFF; 16 KB partial: file offset = CPU address - 0x8000):

  program   FIXED segment from the ROM header (0x4006 start / 0x4008 length) + code pages bank 3,0,1,2
            (file 0x0C000-0x1BFFF), stored little-endian at 0x4000.            -> full reads only
  map area  [0x8002, map_crc) : map directory + maps, CRC stored BIG-endian at map_crc
  cal code  [code_start, code_end) in the calibration page, CRC stored little-endian at code_end
            (checked by checksum_cal_block_a9d8 in bank 1; arguments are LD RWE4,#start / LD RWE6,#len)

The two calibration CRC locations depend on the software version (ID at CPU 0xBCF2):
  SW 40 (EU)   map CRC 0xA9D6, code 0xA9D8-0xB970
  SW 34 (EU)   map CRC 0xA9D4, code 0xA9D6-0xB96E
  SW 23 (USA)  map CRC 0xA279, code 0xA27C-0xB9FA
These were derived from the dumps in github.com/Rustle333/M5.2. For a full read the code-block range is also
re-derived from the checker instruction and must agree with the table, otherwise the script refuses to write.

The three CRCs don't overlap and none covers another's storage, so they can be fixed in any order.

Usage:
  checksums.py check <bin> [<bin> ...]              report; exit 1 if any mismatch
  checksums.py fix   <bin> [-o OUT] [--in-place]     write corrected copy (default <bin stem>.crcfixed.bin)
      --in-place writes over <bin> after saving <bin>.bak.  Never touches the input otherwise.
"""
import argparse, os, re, shutil, sys

LAYOUTS = {
    b"40": dict(map_crc=0xA9D6, code_start=0xA9D8, code_end=0xB970),
    b"34": dict(map_crc=0xA9D4, code_start=0xA9D6, code_end=0xB96E),
    b"23": dict(map_crc=0xA279, code_start=0xA27C, code_end=0xB9FA),
}
HW_ID = b"0261203667"
CHECKER = re.compile(rb"\xa1(..)\xe4\xa1(..)\xe6\x01\xe8\xef", re.S)   # LD RWE4,#start; LD RWE6,#len; CLR RWE8; LCALL


def crc16_xmodem(data, crc=0):
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


class Image:
    def __init__(self, path):
        self.path = path
        self.d = bytearray(open(path, "rb").read())
        if len(self.d) == 0x20000:
            self.kind, self.cal = "full", 0x8000
        elif len(self.d) == 0x4000:
            self.kind, self.cal = "partial", 0x0000
        else:
            raise SystemExit(f"{path}: size {len(self.d)} is neither a 128 KB full read nor a 16 KB partial")
        self.sw = bytes(self.d[self.c(0xBCF2):self.c(0xBCF4)])
        self.hw = bytes(self.d[self.c(0xBFF0):self.c(0xBFFA)])

    def c(self, cpu):                      # CPU calibration address -> file offset
        return self.cal + (cpu - 0x8000)

    def u16le(self, off): return int.from_bytes(self.d[off:off + 2], "little")
    def u16be(self, off): return int.from_bytes(self.d[off:off + 2], "big")

    def layout(self):
        """Return (layout dict or None, list of warnings/errors)."""
        problems = []
        if self.hw != HW_ID:
            problems.append(f"hardware id {self.hw!r} is not {HW_ID!r}")
        lay = LAYOUTS.get(self.sw)
        if lay is None:
            problems.append(f"unknown software id {self.sw!r}: calibration CRC locations unknown")
            return None, problems
        if self.kind == "full":
            found = [(int.from_bytes(m.group(1), "little"), int.from_bytes(m.group(2), "little"))
                     for m in CHECKER.finditer(self.d, 0xC000, 0x1C000)]
            found = [(s, n) for s, n in found if 0x8000 <= s < 0xC000]
            want = (lay["code_start"], lay["code_end"] - lay["code_start"])
            if want not in found:
                problems.append(f"cal-code checker in the code says {[(hex(s), hex(n)) for s, n in found]}, "
                                f"table says ({hex(want[0])}, {hex(want[1])}): layout mismatch")
                return None, problems
        return lay, problems

    def entries(self, lay):
        """[(name, store_off, endian, computed)] for every CRC this image carries."""
        out = []
        if self.kind == "full":
            s, n = self.u16le(0x4006), self.u16le(0x4008)
            if not (0x4002 <= s and s + n <= 0x8000):
                raise SystemExit(f"{self.path}: implausible FIXED segment in ROM header: 0x{s:04X}+0x{n:04X}")
            out.append(("program", 0x4000, "little", crc16_xmodem(bytes(self.d[s:s + n]) + bytes(self.d[0xC000:0x1C000]))))
        if lay:
            out.append(("map area", self.c(lay["map_crc"]), "big",
                        crc16_xmodem(bytes(self.d[self.c(0x8002):self.c(lay["map_crc"])]))))
            out.append(("cal code", self.c(lay["code_end"]), "little",
                        crc16_xmodem(bytes(self.d[self.c(lay["code_start"]):self.c(lay["code_end"])]))))
        return out

    def stored(self, off, endian):
        return self.u16le(off) if endian == "little" else self.u16be(off)


def describe(img):
    print(f"{img.path}: {img.kind} read, HW {img.hw.decode(errors='replace')}, SW {img.sw.decode(errors='replace')}")


def cmd_check(paths):
    bad = False
    for p in paths:
        img = Image(p); describe(img)
        lay, probs = img.layout()
        for x in probs: print("  !", x)
        for name, off, endian, calc in img.entries(lay):
            st = img.stored(off, endian)
            ok = st == calc; bad |= not ok
            print(f"  {name:9s} @file 0x{off:05X} ({endian[0].upper()}E)  stored 0x{st:04X}  computed 0x{calc:04X}  "
                  f"{'OK' if ok else 'MISMATCH'}")
        if lay is None:
            print("  (calibration CRCs not checked)"); bad = True
    return 1 if bad else 0


def cmd_fix(path, out, in_place, force_unknown_hw):
    img = Image(path); describe(img)
    lay, probs = img.layout()
    for x in probs: print("  !", x)
    if lay is None:
        raise SystemExit("refusing to write: calibration layout not recognised (see above)")
    if img.hw != HW_ID and not force_unknown_hw:
        raise SystemExit("refusing to write: unexpected hardware id (use --force-hw if you are sure)")
    changed = 0
    for name, off, endian, calc in img.entries(lay):
        st = img.stored(off, endian)
        if st != calc:
            img.d[off:off + 2] = calc.to_bytes(2, endian); changed += 1
            print(f"  {name:9s} @file 0x{off:05X}: 0x{st:04X} -> 0x{calc:04X}")
        else:
            print(f"  {name:9s} @file 0x{off:05X}: 0x{st:04X} already correct")
    # re-verify from the written bytes before saving
    for name, off, endian, calc in img.entries(lay):
        assert img.stored(off, endian) == calc, f"internal error: {name} still wrong"
    if in_place:
        dst = path
        bak = path + ".bak"
        shutil.copy2(path, bak); print(f"  backup: {bak}")
    else:
        stem, ext = os.path.splitext(path)
        dst = out or f"{stem}.crcfixed{ext or '.bin'}"
        if os.path.abspath(dst) == os.path.abspath(path):
            raise SystemExit("output equals input; use --in-place to overwrite deliberately")
    with open(dst, "wb") as fh:
        fh.write(img.d)
    print(f"  {changed} checksum(s) corrected -> {dst}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("check"); c.add_argument("bins", nargs="+")
    f = sub.add_parser("fix"); f.add_argument("bin"); f.add_argument("-o", "--output")
    f.add_argument("--in-place", action="store_true"); f.add_argument("--force-hw", action="store_true")
    a = ap.parse_args()
    if a.cmd == "check": sys.exit(cmd_check(a.bins))
    if a.cmd == "fix": sys.exit(cmd_fix(a.bin, a.output, a.in_place, a.force_hw))
    # backwards compatible: `checksums.py <bin>` == check
    if len(sys.argv) == 2 and os.path.isfile(sys.argv[1]): sys.exit(cmd_check([sys.argv[1]]))
    ap.print_help(); sys.exit(2)


if __name__ == "__main__":
    main()
