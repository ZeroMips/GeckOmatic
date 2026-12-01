#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# examples/ged.c, the nano-like editor: built for the host (tests/ged_host.c replaces the GeckOS calls), driven with key strokes, the screen read back through a small VT100 emulator
# (cursor addressing, erase, scroll region, index / reverse index) and the saved files checked.

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
UP, DOWN, RIGHT, LEFT = "\x1b[A", "\x1b[B", "\x1b[C", "\x1b[D"
HOME, END, PGUP, PGDN, DEL = "\x1b[H", "\x1b[F", "\x1b[5~", "\x1b[6~", "\x1b[3~"


class VT:
    """24x80 terminal: what ged uses of VT100."""
    def __init__(self):
        self.rows = [[" "] * 80 for _ in range(24)]
        self.r = self.c = 0
        self.top, self.bot = 0, 23

    def _scroll(self, up):
        t, b = self.top, self.bot
        if up:
            del self.rows[t]
            self.rows.insert(b, [" "] * 80)
        else:
            del self.rows[b]
            self.rows.insert(t, [" "] * 80)

    def feed(self, data):
        s = data.decode("latin-1")
        i = 0
        while i < len(s):
            ch = s[i]
            i += 1
            if ch == "\x1b":
                if s[i] == "[":
                    j = i + 1
                    while not s[j].isalpha():
                        j += 1
                    args, fin = s[i + 1:j], s[j]
                    i = j + 1
                    p = [int(x) if x else 0 for x in args.split(";")] if args else []
                    if fin == "H":
                        self.r = (p[0] if p else 1) - 1
                        self.c = (p[1] if len(p) > 1 else 1) - 1
                    elif fin == "K":
                        for x in range(self.c, 80):
                            self.rows[self.r][x] = " "
                    elif fin == "J":
                        self.rows = [[" "] * 80 for _ in range(24)]
                    elif fin == "r":
                        self.top, self.bot = (p[0] - 1, p[1] - 1) if p else (0, 23)
                        self.r = self.c = 0
                    elif fin == "m":
                        pass
                    else:
                        raise AssertionError("unknown CSI %r" % (args + fin))
                elif s[i] == "D":
                    i += 1
                    if self.r == self.bot:
                        self._scroll(True)
                    else:
                        self.r += 1
                elif s[i] == "M":
                    i += 1
                    if self.r == self.top:
                        self._scroll(False)
                    else:
                        self.r -= 1
                else:
                    raise AssertionError("unknown ESC %r" % s[i])
            elif ch == "\r":
                self.c = 0
            elif ch == "\n":
                self.r += 1
            else:
                assert self.c < 80, "write past the last column"
                self.rows[self.r][self.c] = ch
                self.c += 1

    def line(self, n):
        return "".join(self.rows[n - 1]).rstrip()

    def text(self):
        return [self.line(n) for n in range(2, 23)]


class Model:
    """Reference model of ged's editing (no tabs): text, cursor, goal column, cut buffer."""
    def __init__(self, s):
        self.s, self.pos, self.goal, self.cut, self.lastcut = s, 0, None, "", False

    def linecol(self):
        """(0 based line, 1 based screen column) of the cursor"""
        before = self.s[:self.pos]
        return before.count("\n"), len(before) - (before.rfind("\n") + 1) + 1

    def _ls(self, p):
        return self.s.rfind("\n", 0, p) + 1

    def _le(self, p):
        e = self.s.find("\n", p)
        return len(self.s) if e < 0 else e

    def insert(self, c):
        self.s = self.s[:self.pos] + c + self.s[self.pos:]
        self.pos += 1
        self.goal = None
        self.lastcut = False

    def _up(self):
        ls = self._ls(self.pos)
        if not ls:
            return
        if self.goal is None:
            self.goal = self.pos - ls
        pls = self._ls(ls - 1)
        self.pos = min(pls + self.goal, self._le(pls))

    def _down(self):
        e = self._le(self.pos)
        if e >= len(self.s):
            return
        if self.goal is None:
            self.goal = self.pos - self._ls(self.pos)
        self.pos = min(e + 1 + self.goal, self._le(e + 1))

    def key(self, k):
        vertical = k in ("up", "down")
        if not vertical:
            self.goal = None
        prevcut, self.lastcut = self.lastcut, False
        if k == "enter":
            self.insert("\n")
        elif k == "bs" and self.pos:
            self.s = self.s[:self.pos - 1] + self.s[self.pos:]
            self.pos -= 1
        elif k == "del" and self.pos < len(self.s):
            self.s = self.s[:self.pos] + self.s[self.pos + 1:]
        elif k == "left" and self.pos:
            self.pos -= 1
        elif k == "right" and self.pos < len(self.s):
            self.pos += 1
        elif k == "up":
            self._up()
        elif k == "down":
            self._down()
        elif k == "home":
            self.pos = self._ls(self.pos)
        elif k == "end":
            self.pos = self._le(self.pos)
        elif k in ("pgup", "pgdn"):
            for _ in range(20):
                (self._up if k == "pgup" else self._down)()
        elif k == "top":
            self.pos = 0
        elif k == "bottom":
            self.pos = len(self.s)
        elif k == "cut":
            ls, le = self._ls(self.pos), self._le(self.pos)
            le = min(le + 1, len(self.s))
            if le > ls:
                self.cut = (self.cut if prevcut else "") + self.s[ls:le]
                self.s = self.s[:ls] + self.s[le:]
                self.pos = ls
                self.lastcut = True
        elif k == "paste" and self.cut:
            self.s = self.s[:self.pos] + self.cut + self.s[self.pos:]
            self.pos += len(self.cut)


def build(d):
    exe = os.path.join(d, "ged")
    r = subprocess.run(["gcc", "-O1", "-Wall", "-I" + os.path.join(ROOT, "sdk"), "-o", exe, os.path.join(ROOT, "examples", "ged.c"), os.path.join(ROOT, "tests", "ged_host.c"), "-w"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return exe


@unittest.skipUnless(shutil.which("gcc"), "gcc needed")
class TestNed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="ged-")
        cls.exe = build(cls.d)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def run_ned(self, keys, path=None, content=None):
        """Runs ged on `path` (with `content`) fed with `keys`; returns (terminal, exit code)."""
        args = [self.exe]
        if path:
            args.append(path)
            if content is not None:
                with open(path, "wb") as f:
                    f.write(content)
        p = subprocess.run(args, input=keys.encode("latin-1"), capture_output=True, timeout=30)
        vt = VT()
        vt.feed(p.stdout)
        return vt, p.returncode

    def f(self, name):
        return os.path.join(self.d, name)

    def test_shows_file_and_title(self):
        # (no exit key: the end of the input quits like a vanished console, the screen is as it was)
        p = self.f("a.txt")
        with open(p, "wb") as fh:
            fh.write(b"hello\nworld\n\tTab\n")
        proc = subprocess.run([self.exe, p], input=b"", capture_output=True)
        # the quit sequence clears the screen: look at the stream before it
        stream = proc.stdout.rsplit(b"\x1b[r", 1)[0]
        vt = VT()
        vt.feed(stream)
        self.assertIn("File: " + p, vt.line(1))
        self.assertEqual(vt.text()[:3], ["hello", "world", "        Tab"])
        self.assertIn("^O", vt.line(24))
        self.assertIn("Read 17 bytes", vt.line(23))

    def test_type_and_save_new_file(self):
        p = self.f("new.txt")
        if os.path.exists(p):
            os.remove(p)
        vt, rc = self.run_ned("Hello\rWorld\x0f" + p + "\r\x18", None)
        self.assertEqual(open(p).read(), "Hello\nWorld")
        self.assertEqual(rc, 0)

    def test_edit_cursor_keys_backspace_delete(self):
        p = self.f("e.txt")
        keys = DOWN + END + "!" + HOME + DEL + UP + RIGHT + RIGHT + "\x7f" + "\x0f\r\x18"
        self.run_ned(keys, p, b"abc\nxyz\nlast\n")
        self.assertEqual(open(p).read(), "ac\nyz!\nlast\n")

    def test_join_and_split_lines(self):
        p = self.f("j.txt")
        keys = DOWN + "\x7f" + RIGHT + RIGHT + "\r" + "\x0f\r\x18"      # join "one" and "two", split "onetwo" after "onetw"
        self.run_ned(keys, p, b"one\ntwo\nthree\n")
        self.assertEqual(open(p).read(), "onetw\no\nthree\n")

    def test_cut_and_paste_lines(self):
        p = self.f("c.txt")
        keys = "\x0b\x0b" + DOWN + "\x15" + "\x0f\r\x18"           # cut two lines, move down, paste
        self.run_ned(keys, p, b"1\n2\n3\n4\n")
        self.assertEqual(open(p).read(), "3\n1\n2\n4\n")

    def test_save_over_existing_file_keeps_nothing_behind(self):
        p = self.f("o.txt")
        self.run_ned("X\x0f\r\x18", p, b"old\n")
        self.assertEqual(open(p).read(), "Xold\n")
        self.assertFalse(os.path.exists(self.f("GED.TMP")))

    def test_exit_asks_when_modified(self):
        p = self.f("m.txt")
        self.run_ned("Z\x18n", p, b"keep\n")
        self.assertEqual(open(p).read(), "keep\n")
        self.run_ned("Z\x18y\r", p)
        self.assertEqual(open(p).read(), "Zkeep\n")

    def test_scrolling_consistent_with_the_text(self):
        # 100 lines: the scroll region tricks must leave exactly the right lines on the screen
        p = self.f("s.txt")
        lines = [("line %d %s" % (i, "x" * (i % 7))).rstrip() for i in range(1, 101)]
        body = ("\n".join(lines) + "\n").encode()
        for keys, label in ((DOWN * 30, "down 30"), (DOWN * 60 + UP * 15, "down 60 up 15"), (PGDN * 2, "pgdn 2"), (PGDN * 3 + PGUP, "pgdn pgup"), ("\x1b\\", "top"), ("\x1b/", "bottom")):
            with open(p, "wb") as fh:
                fh.write(body)
            proc = subprocess.run([self.exe, p], input=keys.encode("latin-1"), capture_output=True)
            stream, _, _ = proc.stdout.rpartition(b"\x1b[r")
            vt = VT()
            vt.feed(stream)
            rows = vt.text()
            first = rows[0]
            self.assertIn(first, lines + [""], label)
            k = lines.index(first) if first else len(lines)
            expect = (lines + [""] * 30)[k:k + 21]
            self.assertEqual(rows, [e for e in expect], label)

    def test_cursor_position_and_long_lines(self):
        p = self.f("l.txt")
        content = ("a" * 150 + "\nshort\n").encode()
        with open(p, "wb") as fh:
            fh.write(content)
        proc = subprocess.run([self.exe, p], input=END.encode(), capture_output=True)
        stream, _, _ = proc.stdout.rpartition(b"\x1b[r")
        vt = VT()
        vt.feed(stream)
        # the cursor is at column 150: the view scrolled horizontally; the line shows the columns around it
        self.assertEqual(vt.line(2), "a" * (150 - ((150 // 40) * 40 - 20)))
        self.assertEqual((vt.r, vt.c), (1, 150 - ((150 // 40) * 40 - 20)))

    def test_search(self):
        p = self.f("f.txt")
        self.run_ned("\x17" + "wor\r" + "!" + "\x0f\r\x18", p, b"hello\nworld\n")
        self.assertEqual(open(p).read(), "hello\n!world\n")      # the cursor is at the start of the match

    def test_refuses_a_file_that_is_too_large(self):
        p = self.f("big.txt")
        with open(p, "wb") as fh:
            fh.write(b"x" * 22001)
        proc = subprocess.run([self.exe, p], input=b"", capture_output=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(b"too large", proc.stdout)
        with open(p, "wb") as fh:
            fh.write(b"x" * 22000)
        proc = subprocess.run([self.exe, p], input=b"\x18", capture_output=True)
        self.assertEqual(proc.returncode, 0)

    def test_dos_line_ends_survive(self):
        p = self.f("d.txt")
        self.run_ned("A\x0f\r\x18", p, b"x\r\ny\r\n")
        self.assertEqual(open(p, "rb").read(), b"Ax\r\ny\r\n")

    def test_random_sessions_against_a_model(self):
        import random
        rnd = random.Random(20261201)
        p = self.f("r.txt")
        for run in range(150):
            initial = "".join(rnd.choice(["abc", "x y", "", "hello", "0123456789"]) + "\n" for _ in range(rnd.randrange(0, 60)))
            keys, model = [], Model(initial)
            for _ in range(rnd.randrange(20, 250)):
                k = rnd.choice(["c", "c", "c", "enter", "bs", "del", "left", "right", "up", "up", "down", "down", "home", "end", "pgup", "pgdn", "cut", "paste", "top", "bottom"])
                if k == "c":
                    ch = rnd.choice("abcdefgh XYZ")
                    keys.append(ch)
                    model.insert(ch)
                else:
                    keys.append({"enter": "\r", "bs": "\x7f", "del": DEL, "left": LEFT, "right": RIGHT, "up": UP, "down": DOWN, "home": HOME, "end": END, "pgup": PGUP, "pgdn": PGDN,
                                 "cut": "\x0b", "paste": "\x15", "top": "\x1b\\", "bottom": "\x1b/"}[k])
                    model.key(k)
            keys = "".join(keys)
            with open(p, "wb") as fh:
                fh.write(initial.encode())
            # 1: no save, the input ends: the screen as it is after the last key
            proc = subprocess.run([self.exe, p], input=keys.encode("latin-1"), capture_output=True, timeout=30)
            vt = VT()
            vt.feed(proc.stdout.rpartition(b"\x1b[r")[0])
            lines = model.s.split("\n")
            rows = vt.text()
            ln, col = model.linecol()
            ok = any(rows == [x.rstrip() for x in (lines + [""] * 40)[t:t + 21]] and (vt.r, vt.c) == (ln - t + 1, col - 1) for t in range(len(lines)))
            self.assertTrue(ok, "run %d: screen %r cursor %r model line %d col %d" % (run, rows, (vt.r, vt.c), ln, col))
            # 2: save: the file is the model's text
            with open(p, "wb") as fh:
                fh.write(initial.encode())
            subprocess.run([self.exe, p], input=(keys + "\x0f\r\x18").encode("latin-1"), capture_output=True, timeout=30)
            self.assertEqual(open(p).read(), model.s, "run %d: file" % run)


if __name__ == "__main__":
    unittest.main()
