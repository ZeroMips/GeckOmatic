#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The GeckOS console on Xosera (os/arch/litex/devices/con_xosera.a65, docs/PLAN-xosera-console.md): its VT100/ANSI subset against a reference model in
# Python. The Verilator simulation with Xosera (tools/gkrun.py --xosera, its own simulator build; the VRAM is dumped every ~30 ms of simulated time) boots
# GeckOS, `cat` sends test files to the screens video3/video4 (not the visible one: no cursor there) and every cell (character and colours) is compared.
#
#   python3 -m pytest -q tests/test_con_xosera.py              # the model alone
#   RUN_SIM=1 python3 -m pytest -q tests/test_con_xosera.py    # + the simulation (about 3 minutes)

import os
import subprocess
import sys
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

COLS, ROWS, DEF_FG = 80, 30, 7
XOBOING = os.path.join(ROOT, "build", "xoboing")
ANSI = [0, 4, 2, 6, 1, 5, 3, 7]      # ANSI colour -> Xosera's default (CGA order) palette


class Term:
    """What con_xosera.a65 makes of a byte stream: cells as words (background << 12 | foreground << 8 | character)."""
    def __init__(self):
        self.reset()
        self.cells = [0x0700 | 0x20] * (COLS * ROWS)

    def reset(self):
        self.col = self.row = 0
        self.fg, self.bg, self.bold, self.rev = DEF_FG, 0, False, False
        self.attr = DEF_FG
        self.est, self.p, self.np, self.private = 0, [0, 0, 0, 0], 0, False
        self.scol = self.srow = 0
        self.hidden = False

    def ccol(self):
        return min(self.col, COLS - 1)

    def fill(self, start, n):
        for i in range(start, start + n):
            self.cells[i] = self.attr << 8 | 0x20

    def dl(self, y):
        self.cells[y * COLS:(ROWS - 1) * COLS] = self.cells[(y + 1) * COLS:ROWS * COLS]
        self.fill((ROWS - 1) * COLS, COLS)

    def il(self, y):
        self.cells[(y + 1) * COLS:ROWS * COLS] = self.cells[y * COLS:(ROWS - 1) * COLS]
        self.fill(y * COLS, COLS)

    def lf(self):
        if self.row < ROWS - 1:
            self.row += 1
        else:
            self.dl(0)

    def nl(self):
        self.col = 0
        self.lf()

    def write(self, data):
        for b in data:
            self.byte(b)
        return self

    def byte(self, c):
        if self.est == 1:
            self.esc(c)
        elif self.est == 2:
            self.csi(c)
        elif c >= 32:
            if c == 127:
                return
            if self.col >= COLS:
                self.nl()
            self.cells[self.row * COLS + self.col] = self.attr << 8 | c
            self.col += 1
        elif c == 13:
            self.col = 0
        elif c == 10:
            self.nl()
        elif c == 8:
            self.col = max(self.ccol() - 1, 0)
        elif c == 9:
            t = self.ccol() | 7
            self.col = t if t >= COLS - 1 else t + 1
        elif c == 12:
            self.fill(0, COLS * ROWS)
            self.col = self.row = 0
        elif c == 27:
            self.est = 1

    def esc(self, c):
        self.est = 0
        c = chr(c)
        if c == "[":
            self.est, self.p, self.np, self.private = 2, [0, 0, 0, 0], 0, False
        elif c == "7":
            self.scol, self.srow = self.col, self.row
        elif c == "8":
            self.col, self.row = self.scol, self.srow
        elif c == "D":
            self.lf()
        elif c == "E":
            self.nl()
        elif c == "M":
            if self.row:
                self.row -= 1
            else:
                self.il(0)
        elif c == "c":
            self.reset()
            self.fill(0, COLS * ROWS)

    def n1(self):
        return self.p[0] or 1

    @staticmethod
    def clamp(p, limit):
        return min(max(p - 1, 0), limit - 1)

    def nrest(self):
        return min(self.n1(), COLS - self.ccol())

    def csi(self, c):
        if 0x30 <= c <= 0x39:
            v = self.p[self.np]
            self.p[self.np] = 255 if v >= 25 else v * 10 + (c - 0x30)
            return
        if c == 0x3b:
            self.np = min(self.np + 1, 3)
            return
        if c == 0x3f:
            self.private = True
            return
        if c < 0x40:
            if c < 0x20:
                self.est = 0
                self.byte(c)
            return
        self.est = 0
        f, p = chr(c), self.p
        cur = self.row * COLS + self.ccol()
        if f == "A":
            self.row = max(self.row - self.n1(), 0)
        elif f == "B":
            self.row = min(self.row + self.n1(), ROWS - 1)
        elif f == "C":
            self.col = min(self.ccol() + self.n1(), COLS - 1)
        elif f == "D":
            self.col = max(self.ccol() - self.n1(), 0)
        elif f in "Hf":
            self.col, self.row = self.clamp(p[1], COLS), self.clamp(p[0], ROWS)
        elif f == "G":
            self.col = self.clamp(p[0], COLS)
        elif f == "d":
            self.row = self.clamp(p[0], ROWS)
        elif f == "J":
            if p[0] == 0:
                self.fill(cur, COLS * ROWS - cur)
            elif p[0] == 1:
                self.fill(0, cur + 1)
            else:
                self.fill(0, COLS * ROWS)
        elif f == "K":
            start = self.row * COLS
            if p[0] == 0:
                self.fill(cur, COLS - self.ccol())
            elif p[0] == 1:
                self.fill(start, self.ccol() + 1)
            else:
                self.fill(start, COLS)
        elif f == "X":
            self.fill(cur, self.nrest())
        elif f == "P":
            n, line = self.nrest(), self.row * COLS
            self.cells[cur:line + COLS - n] = self.cells[cur + n:line + COLS]
            self.fill(line + COLS - n, n)
        elif f == "@":
            n, line = self.nrest(), self.row * COLS
            self.cells[cur + n:line + COLS] = self.cells[cur:line + COLS - n]
            self.fill(cur, n)
        elif f in "LM":
            for _ in range(self.n1()):
                (self.il if f == "L" else self.dl)(self.row)
            self.col = 0
        elif f == "s":
            self.scol, self.srow = self.col, self.row
        elif f == "u":
            self.col, self.row = self.scol, self.srow
        elif f in "hl":
            if p[0] == 25 and self.private:
                self.hidden = f == "l"
        elif f == "m":
            for v in p[:self.np + 1]:
                self.sgr(v)
            fg = self.fg | (8 if self.bold else 0)
            bg = self.bg
            if self.rev:
                fg, bg = bg, fg
            self.attr = bg << 4 | fg

    def sgr(self, v):
        if v == 0:
            self.fg, self.bg, self.bold, self.rev = DEF_FG, 0, False, False
        elif v == 1:
            self.bold = True
        elif v == 22:
            self.bold = False
        elif v == 7:
            self.rev = True
        elif v == 27:
            self.rev = False
        elif v == 39:
            self.fg = DEF_FG
        elif v == 49:
            self.bg = 0
        elif 30 <= v <= 37:
            self.fg = ANSI[v - 30]
        elif 40 <= v <= 47:
            self.bg = ANSI[v - 40]
        elif 90 <= v <= 97:
            self.fg = ANSI[v - 90] | 8
        elif 100 <= v <= 107:
            self.bg = ANSI[v - 100] | 8

    def text(self):
        return ["".join(chr(w & 0xff) for w in self.cells[r * COLS:(r + 1) * COLS]).rstrip() for r in range(ROWS)]


E = "\x1b["
ANSI1 = ("\x1b[2J\x1b[H"
         "Hello, world\n"
         f"{E}31mred{E}0m {E}1;32mbold green{E}0m {E}7mrev{E}27m {E}44;93mbright yellow on blue{E}m {E}105;30mmagenta{E}39;49m back\n"
         "tab\tstop\tx\t|\n"
         + "A" * 85 + "\n"
         f"0123456789abcdef{E}5D{E}2P{E}3@XYZ{E}2X\n"
         f"{E}10;20Hpos{E}12;1Hline12{E}13;1Hline13{E}14;1Hline14{E}15;1Hline15"
         f"{E}13;1H{E}L+{E}12;1H{E}M"
         f"{E}20;1Herase me{E}20;4H{E}K"
         f"{E}21;1Hkeep this text{E}21;5H{E}1K"
         f"{E}22;1Hwhole line{E}2K."
         f"{E}s{E}25;70Hsaved{E}u!"
         f"{E}3A^{E}2B{E}4Cv"
         f"\x1b7{E}30;1Hbottom\x1b8*"
         f"{E}26;1Hback\b\bXY\rCR"
         f"{E}1;79Hwrap"
         f"{E}5G{E}6dGd"
         f"{E}?25l{E}?25h{E}999;999H#{E}0;0H@"
         f"{E}24;1H{E}42m{E}K{E}2B{E}1;33mgreen line above{E}m"
         f"{E}28;10H{E}45m{E}3L{E}m{E}29;1Hafter insert\x7f"
         f"{E}9;1Hunknown {E}1;2;3;4;5qsequence{E}2;31\rCR in CSI")
ANSI2 = ("".join("line %02d %s\n" % (i, "-" * i) for i in range(40))
         + f"{E}5;1H\x1bMup{E}1;1H\x1bMtop\x1bDdown\x1bEnext"
         + f"{E}20;10H{E}J{E}3;10H{E}1J{E}30;1H\x1bD\x1bDend")


SPLASH_ROW, SPLASH_COL = 8, 10
SPLASH_FONT = {
    "G": [".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".###."],
    "e": [".....", ".....", ".###.", "#...#", "#####", "#....", ".###."],
    "c": [".....", ".....", ".###.", "#...#", "#....", "#...#", ".###."],
    "k": ["#....", "#....", "#..#.", "#.#..", "##...", "#.#..", "#..#."],
    "O": [".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."],
    "m": [".....", ".....", "##.#.", "#.#.#", "#.#.#", "#.#.#", "#.#.#"],
    "a": [".....", ".....", ".###.", "....#", ".####", "#...#", ".####"],
    "t": [".#...", ".#...", "####.", ".#...", ".#...", ".#..#", "..##."],
    "i": ["..#..", ".....", ".##..", "..#..", "..#..", "..#..", ".###."],
}


def splash_cells():
    """{cell index: word} of the splash (con_xosera.a65 xc_splash): every logo cell is glyph 1 (upper half block), foreground =
    the top pixel's colour, background = the bottom one's; Geck light green (10), O yellow (14), matic light cyan (11)."""
    cells = {}
    for i, (ch, col) in enumerate(zip("GeckOmatic", [10] * 4 + [14] + [11] * 5)):
        rows = SPLASH_FONT[ch] + ["....."]
        for r in range(4):
            for x in range(6):
                top = x < 5 and rows[2 * r][x] == "#"
                bot = x < 5 and rows[2 * r + 1][x] == "#"
                cells[(SPLASH_ROW + r) * COLS + SPLASH_COL + 6 * i + x] = ((col if bot else 0) << 12) | ((col if top else 0) << 8) | 1
    for row, text, colour in ((SPLASH_ROW + 6, "6502  *  GeckOS/A65  *  LiteX  *  Xosera", 7), (SPLASH_ROW + 9, "starting ...", 8)):
        c0 = 40 - len(text) // 2
        for j, ch in enumerate(text):
            cells[row * COLS + c0 + j] = colour << 8 | ord(ch)
    return cells


def vram_sum(words):
    """The checksum of `xoboing -c` (rotate left by one, xor the word)."""
    s = 0
    for w in words:
        s = ((s << 1 | s >> 15) & 0xffff) ^ w
    return s


class TestModel(unittest.TestCase):
    def test_simple_lines(self):
        t = Term().write(b"ab\ncd\x1b[2;5Hx\x1b[31my")
        self.assertEqual(t.text()[:3], ["ab", "cd  xy", ""])
        self.assertEqual(t.cells[COLS + 5], 0x0400 | ord("y"))     # ANSI red = palette 4

    def test_wrap_and_scroll(self):
        t = Term().write(b"x" * 80 + b"\n" + b"".join(b"%d\n" % i for i in range(40)))
        self.assertEqual(t.text()[0], "11")      # 80 x on line 0, \n defers past the pending wrap: line 1 = "0"
        self.assertEqual((t.row, t.col), (29, 0))

    def test_reverse_and_bold(self):
        t = Term().write(b"\x1b[1;7;34ma")
        self.assertEqual(t.cells[0] >> 8, 0x9 << 4 | 0)      # bold blue (1 | 8) as background, black foreground


@unittest.skipUnless(os.environ.get("RUN_SIM"), "RUN_SIM=1 boots the Verilator simulation with Xosera")
class TestConXoseraSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gkrun
        cls.gk = gkrun
        d = os.path.join(gkrun.WORK, "con_xosera")
        os.makedirs(d, exist_ok=True)
        files = []
        for name, text in (("ansi1.txt", ANSI1), ("ansi2.txt", ANSI2)):
            files.append(os.path.join(d, name))
            open(files[-1], "wb").write(text.encode("latin-1"))
        subprocess.run(["make", "-C", os.path.join(ROOT, "demos", "xoboing"), "gk", "OUT=" + XOBOING], check=True, stdout=subprocess.DEVNULL)
        files.append(os.path.join(XOBOING, "gk", "xoboing"))
        gkrun.select_sim([], xosera=True)
        gkrun.ensure_sim(False)
        gkrun.write_images(gkrun.build_os(files))
        cls.con = gkrun.Console()
        # the splash on video1, before any output there (the VRAM is dumped every half million pixel clocks)
        cls.splash = None
        end = time.time() + 240
        while time.time() < end and cls.splash is None:
            cls.con.pump()
            v = gkrun.read_vram()
            if v and "starting ..." in gkrun.read_screen(0, v)[SPLASH_ROW + 9]:
                cls.splash = v
            time.sleep(0.5)
        assert cls.con.wait_for(r"sh v[^\r\n]*\r?\n(?:[^#]*)#", 240, idle=1.0) is not None, "the shell did not come up: " + cls.con.text[-500:]
        # the second lsh comes up on video1 later (init prints "ok!" when it starts it): wait for its prompt on the screen
        end = time.time() + 240
        while time.time() < end:
            cls.con.pump()
            if cls.banner_row(gkrun.read_screen(0)) is not None:
                break
            time.sleep(1)
        else:
            raise AssertionError("no lsh prompt on video1: %r" % gkrun.read_screen(0)[:3])
        cls.con.wait_for(r"\Z", 30, idle=3.0, start=len(cls.con.text))      # init's messages on the serial console

    @staticmethod
    def banner_row(s):
        """The row of lsh's banner followed by its prompt on a screen (lsh starts with an empty line), or None."""
        for r in range(len(s) - 1):
            if s[r].startswith("sh v") and s[r + 1].rstrip() == "#":
                return r
        return None

    @classmethod
    def tearDownClass(cls):
        cls.con.stop()

    def run_cmd(self, cmd):
        n = len(self.con.text)
        self.con.type(cmd)
        end = self.con.wait_for(r"\r?\n#\s*$", 240, idle=2.0, start=n)
        self.assertIsNotNone(end, self.con.text[n:])

    def page_matches(self, page, want, timeout=20):
        """Waits for a VRAM dump in which page `page` equals the model; returns the last page seen."""
        end = time.time() + timeout
        while True:
            v = self.gk.read_vram()
            got = v[page * 0x1000:page * 0x1000 + COLS * ROWS] if v else None
            if got == want.cells or time.time() > end:
                return got
            time.sleep(1)

    def check(self, page, want, got):
        self.assertIsNotNone(got, "no VRAM dump")
        bad = [(i // COLS, i % COLS, "%04x" % got[i], "%04x" % want.cells[i]) for i in range(COLS * ROWS) if got[i] != want.cells[i]]
        if bad:
            gt = ["".join(chr(w & 0xff) for w in got[r * COLS:(r + 1) * COLS]).rstrip() for r in range(ROWS)]
            self.fail("%d cells differ (row, col, got, want), first: %s\ngot:\n%s\nwant:\n%s" % (
                len(bad), bad[:12], "\n".join("|" + l for l in gt), "\n".join("|" + l for l in want.text())))

    def test_1_ansi(self):
        self.run_cmd("cat c:ansi1.txt >a:video3")
        want = Term().write(ANSI1.encode("latin-1"))
        self.check(2, want, self.page_matches(2, want))

    def test_2_scroll(self):
        self.run_cmd("cat c:ansi2.txt >a:video4")
        want = Term().write(ANSI2.encode("latin-1"))
        self.check(3, want, self.page_matches(3, want))

    def test_4_xoboing(self):
        """xoboing claims Xosera through a:display, draws (the checksums of what it wrote, read back from VRAM), puts the text pages back."""
        n = len(self.con.text)
        self.run_cmd("xoboing 10 -c")
        out = self.con.text[n:]
        tiles = open(os.path.join(XOBOING, "tiles.bin"), "rb").read()
        bitmap = open(os.path.join(XOBOING, "bg_real.bin"), "rb").read()
        want = "tiles %04x bitmap %04x" % (vram_sum([tiles[i] << 8 | tiles[i + 1] for i in range(0, len(tiles), 2)]),
                                          vram_sum([0x100 | b for b in bitmap]))
        self.assertIn(want, out)
        for page, text in ((2, ANSI1), (3, ANSI2)):
            want = Term().write(text.encode("latin-1"))
            self.check(page, want, self.page_matches(page, want))
        self.test_3_video1_lsh()

    def test_5_xoboing_no_save(self):
        """Without the text pages saved (no "K"), the console clears its screens when the claim ends."""
        self.run_cmd("xoboing 2 -n")
        end = time.time() + 20
        while True:
            v = self.gk.read_vram()
            chars = [v[p * 0x1000 + i] & 0xff for p in range(4) for i in range(COLS * ROWS)]
            if set(chars) == {0x20} or time.time() > end:
                break
            time.sleep(1)
        self.assertEqual(set(chars), {0x20})

    def test_0_splash(self):
        """The GeckOmatic splash on video1 at power-up: the logo in half-block pixels (glyph 1), the two text lines."""
        self.assertIsNotNone(self.splash, "no VRAM dump with the splash")
        got = self.splash[:COLS * ROWS]
        want = splash_cells()
        bad = [(i // COLS, i % COLS, "%04x" % got[i], "%04x" % w) for i, w in want.items() if got[i] != w]
        self.assertEqual(bad, [])

    def test_3_video1_lsh(self):
        """The lsh on video1 is the visible screen: banner, prompt, and the cursor (colours swapped) behind the prompt."""
        v = self.gk.read_vram()
        r = self.banner_row(self.gk.read_screen(0, v))
        self.assertIsNotNone(r, self.gk.read_screen(0, v)[:4])
        cursor = [i for i in range(COLS * ROWS) if v[i] >> 8 == 0x70]
        self.assertEqual(len(cursor), 1)          # one cell black on white: the cursor, after the prompt
        self.assertEqual(cursor[0] // COLS, r + 1)
        self.assertGreater(cursor[0] % COLS, 0)
