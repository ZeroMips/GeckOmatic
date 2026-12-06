#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Command line editing and history of lsh (os/arch/litex/apps/lsh-history.patch) in the Verilator simulation: boots GeckOS (about a minute), types keys into the shell and follows
# the line on the screen (the editor only uses printable characters and BS).
#
#   RUN_SIM=1 python3 -m pytest -q tests/test_lsh_history.py

import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

UP, DOWN, RIGHT, LEFT = "\x1b[A", "\x1b[B", "\x1b[C", "\x1b[D"
HOME, END, DEL = "\x1b[H", "\x1b[F", "\x1b[3~"


class Screen:
    """The last line of what the console printed: BS moves the cursor left, CR to the start, characters overwrite."""
    def __init__(self, text):
        self.line, self.col = [], 0
        for c in text:
            if c == "\n":
                self.line, self.col = [], 0
            elif c == "\r":
                self.col = 0
            elif c == "\b":
                self.col = max(0, self.col - 1)
            elif c >= " ":
                while len(self.line) < self.col:
                    self.line.append(" ")
                if self.col < len(self.line):
                    self.line[self.col] = c
                else:
                    self.line.append(c)
                self.col += 1

    @property
    def text(self):
        return "".join(self.line).rstrip()


@unittest.skipUnless(os.environ.get("RUN_SIM"), "RUN_SIM=1 boots the Verilator simulation")
class TestLshHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gkrun
        gkrun.select_sim([], None, 0)
        gkrun.ensure_sim(False)
        gkrun.write_images(gkrun.build_os([]))
        cls.con = gkrun.Console()
        pos = cls.con.wait_for(r"sh v[^\r\n]*\r?\n(?:[^#]*)#", 240, idle=1.0)
        assert pos is not None, "the shell did not come up: " + cls.con.text[-500:]
        cls.mark = cls.con.text.rfind("\n") + 1

    @classmethod
    def tearDownClass(cls):
        cls.con.stop()

    def send(self, keys, wait=3.0):
        self.con.p.stdin.write(keys.encode())
        self.con.p.stdin.flush()
        self.con.last = __import__("time").time()
        self.con.wait_for(r"\Z", 600, idle=wait, start=len(self.con.text))
        return Screen(self.con.text[self.mark:]).text

    def run_line(self, line):
        """Types a line with Enter and waits for the next prompt."""
        n = len(self.con.text)
        self.con.p.stdin.write(line.encode() + b"\r")
        self.con.p.stdin.flush()
        end = self.con.wait_for(r"\r?\n#\s*$", 240, idle=2.0, start=n)
        assert end is not None, self.con.text[n:]
        self.mark = self.con.text.rfind("\n") + 1
        return self.con.text[n:]

    def test_editing_and_history(self):
        self.run_line("aa")
        self.run_line("bb")
        self.assertEqual(self.send(UP), "#bb")
        self.assertEqual(self.send(UP), "#aa")
        self.assertEqual(self.send(UP), "#aa")              # nothing older
        self.assertEqual(self.send(DOWN), "#bb")
        self.assertEqual(self.send(DOWN), "#")              # the empty line being typed
        self.assertEqual(self.send("cc"), "#cc")
        self.assertEqual(self.send(UP), "#bb")              # the line being typed is kept ...
        self.assertEqual(self.send(DOWN), "#cc")            # ... and comes back
        # insert and delete inside the line
        self.assertEqual(self.send(LEFT), "#cc")
        self.assertEqual(self.send("x"), "#cxc")
        self.assertEqual(self.send(HOME), "#cxc")
        self.assertEqual(self.send(DEL), "#xc")
        self.assertEqual(self.send(END), "#xc")
        self.assertEqual(self.send("\x7f"), "#x")           # backspace at the end
        self.assertEqual(self.send(LEFT + "y"), "#yx")
        self.assertEqual(self.send(END + "\x0b"), "#yx")    # ^K at the end of the line: nothing to kill
        self.assertEqual(self.send(HOME + RIGHT + "\x0b"), "#y")
        self.assertEqual(self.send("\x15"), "#")            # ^U
        # Enter with the cursor in the middle: the output starts on a new line, the line is the whole text
        self.assertEqual(self.send("zz" + LEFT), "#zz")
        out = self.run_line("")
        self.assertTrue(out.startswith("z\r\n"), out)    # the rest of the line is printed, the output starts on a new line
        self.assertEqual(self.send(UP), "#zz")              # stored as typed
        self.run_line("")                                   # (enter on the recalled line runs it again: stored once)
        self.assertEqual(self.send(UP), "#zz")
        self.assertEqual(self.send(UP), "#bb")              # not "#zz" twice


if __name__ == "__main__":
    unittest.main()
