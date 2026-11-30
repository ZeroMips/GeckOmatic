#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# GeckOS terminal codes (third_party/GeckOS-V2/include/tcdefs.i65) to ANSI/VT100, for the console tools (consolehub, gkterm). The GeckOS console
# is a full-screen terminal protocol: codes $80-$9F move the cursor, clear, insert/delete, set position, attribute and colour (some with parameter
# bytes). A normal terminal shows them as garbage. The decoder is stateful (a parameter can arrive in the next chunk).
#
#   dec = TcDecoder(); text = dec.feed(raw_bytes)      # bytes in, bytes out
#
# Windows (TC_WLO/TC_WRU/TC_WCLS), TC_EOL and the echo mode codes have no VT100 equivalent that is worth tracking and are dropped; the
# bell, backspace, tab, LF, CR pass through, FF clears the screen. Real ANSI escapes (ESC, 27) pass through untouched.

# GeckOS colour -> xterm 256 colour index
COLOURS = {
    0: 16,    # black
    1: 240,   # dark grey
    2: 18,    # dark blue
    3: 75,    # light blue
    4: 28,    # dark green
    5: 82,    # light green
    6: 30,    # dark cyan
    7: 87,    # light cyan
    8: 124,   # dark red
    9: 203,   # light red
    10: 90,   # dark purple
    11: 141,  # light purple
    12: 130,  # brown
    13: 226,  # yellow
    14: 250,  # light grey
    15: 231,  # white
}

SIMPLE = {
    0x80: b"\x1b[D",         # cursor left
    0x81: b"\x1b[C",         # cursor right
    0x82: b"\x1b[A",         # cursor up
    0x83: b"\x1b[B",         # cursor down
    0x84: b"\x1b[H",         # home
    0x85: b"\x1b[H\x1b[2J",  # clear window
    0x86: b"\x1b[P",         # delete character
    0x87: b"\x1b[@",         # insert space
    0x8c: b"\x1b[K",         # clear to end of line
    0x8d: b"\x1b[M",         # delete line
    0x8e: b"\x1b[L",         # insert line
}
DROP = {0x88, 0x89, 0x8a, 0x8b, 0x8f, 0x90, 0x9c, 0x9d, 0x9e}      # windows, EOL, echo mode, C128 keys
PARAMS = {0x91: 2, 0x92: 1, 0x93: 1}                               # CPOS row col, ATTR byte, FGCOL byte

class TcDecoder:
    def __init__(self):
        self.pending = []        # parameter bytes still to come: [code, collected...]
        self.attr = 0
        self.fg = None

    def sgr(self):
        codes = ["0"]
        if self.attr & 0x40: codes.append("7")        # reverse
        if self.attr & 0x20: codes.append("4")        # underline
        if self.attr & 0x10: codes.append("5")        # blink
        if self.fg is not None: codes.append("38;5;%d" % COLOURS.get(self.fg & 15, 231))
        return ("\x1b[" + ";".join(codes) + "m").encode()

    def feed(self, data):
        out = bytearray()
        for b in data:
            if self.pending:
                self.pending.append(b)
                code = self.pending[0]
                if len(self.pending) - 1 == PARAMS[code]:
                    p = self.pending[1:]
                    self.pending = []
                    if code == 0x91:                                   # cursor position: row, column (0 based)
                        out += b"\x1b[%d;%dH" % (p[0] + 1, p[1] + 1)
                    elif code == 0x92:
                        self.attr = p[0]
                        out += self.sgr()
                    elif code == 0x93:
                        self.fg = None if p[0] & 0x80 else p[0]        # TC_COL_DEFAULT
                        out += self.sgr()
                continue
            if b in SIMPLE:
                out += SIMPLE[b]
            elif b in PARAMS:
                self.pending = [b]
            elif b in DROP or b == 0:                                  # NUL: padding some programs send
                pass
            elif b == 12:                                              # form feed: clear the screen
                out += b"\x1b[H\x1b[2J"
            elif b == 11:                                              # vertical tab: down
                out += b"\x1b[B"
            elif b >= 0x80:
                out += b"?"                                            # an undefined control code
            else:
                out.append(b)
        return bytes(out)
