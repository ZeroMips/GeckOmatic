// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! GeckOS terminal codes (third_party/GeckOS-V2/include/tcdefs.i65) to ANSI/VT100 for the console hub (replaces tools/tcterm.py). The GeckOS console is a
//! full-screen terminal protocol: codes $80-$9F move the cursor, clear, insert/delete, set position, attribute and colour (some with parameter bytes); a normal
//! terminal shows them as garbage. The decoder is stateful (a parameter can arrive in the next chunk).
//!
//! Windows (TC_WLO/TC_WRU/TC_WCLS), TC_EOL and the echo mode codes have no VT100 equivalent that is worth tracking and are dropped; the bell, backspace, tab, LF,
//! CR pass through, FF clears the screen. Real ANSI escapes (ESC, 27) pass through untouched.

/// GeckOS colour -> xterm 256 colour index
const COLOURS: [u8; 16] = [16, 240, 18, 75, 28, 82, 30, 87, 124, 203, 90, 141, 130, 226, 250, 231];

/// GeckOS terminal codes to ANSI; keeps the state a parameter byte needs when it arrives in the next chunk.
#[derive(Default)]
pub struct TcDecoder {
    pending: Vec<u8>, // [code, parameter bytes collected so far...]
    attr: u8,
    fg: Option<u8>,
}

fn simple(b: u8) -> Option<&'static [u8]> {
    Some(match b {
        0x80 => b"\x1b[D",        // cursor left
        0x81 => b"\x1b[C",        // cursor right
        0x82 => b"\x1b[A",        // cursor up
        0x83 => b"\x1b[B",        // cursor down
        0x84 => b"\x1b[H",        // home
        0x85 => b"\x1b[H\x1b[2J", // clear window
        0x86 => b"\x1b[P",        // delete character
        0x87 => b"\x1b[@",        // insert space
        0x8c => b"\x1b[K",        // clear to end of line
        0x8d => b"\x1b[M",        // delete line
        0x8e => b"\x1b[L",        // insert line
        _ => return None,
    })
}

/// Number of parameter bytes of a code that has any: CPOS row col, ATTR byte, FGCOL byte.
fn params(b: u8) -> Option<usize> {
    match b {
        0x91 => Some(2),
        0x92 | 0x93 => Some(1),
        _ => None,
    }
}

impl TcDecoder {
    /// A decoder with the default attributes.
    pub fn new() -> TcDecoder {
        TcDecoder::default()
    }

    fn sgr(&self) -> Vec<u8> {
        let mut s = String::from("\x1b[0");
        if self.attr & 0x40 != 0 {
            s += ";7"; // reverse
        }
        if self.attr & 0x20 != 0 {
            s += ";4"; // underline
        }
        if self.attr & 0x10 != 0 {
            s += ";5"; // blink
        }
        if let Some(fg) = self.fg {
            s += &format!(";38;5;{}", COLOURS[(fg & 15) as usize]);
        }
        s.push('m');
        s.into_bytes()
    }

    /// Converts a chunk of console output.
    pub fn feed(&mut self, data: &[u8]) -> Vec<u8> {
        let mut out = Vec::with_capacity(data.len());
        for &b in data {
            if !self.pending.is_empty() {
                self.pending.push(b);
                let code = self.pending[0];
                if self.pending.len() - 1 == params(code).unwrap() {
                    let p = self.pending[1..].to_vec();
                    self.pending.clear();
                    match code {
                        0x91 => out.extend_from_slice(format!("\x1b[{};{}H", p[0] as u32 + 1, p[1] as u32 + 1).as_bytes()), // row, column (0 based)
                        0x92 => {
                            self.attr = p[0];
                            out.extend(self.sgr());
                        }
                        _ => {
                            self.fg = if p[0] & 0x80 != 0 { None } else { Some(p[0]) }; // TC_COL_DEFAULT
                            out.extend(self.sgr());
                        }
                    }
                }
                continue;
            }
            if let Some(s) = simple(b) {
                out.extend_from_slice(s);
            } else if params(b).is_some() {
                self.pending = vec![b];
            } else if matches!(b, 0x88 | 0x89 | 0x8a | 0x8b | 0x8f | 0x90 | 0x9c | 0x9d | 0x9e | 0) {
                // windows, EOL, echo mode, C128 keys; NUL: padding some programs send
            } else if b == 12 {
                out.extend_from_slice(b"\x1b[H\x1b[2J"); // form feed: clear the screen
            } else if b == 11 {
                out.extend_from_slice(b"\x1b[B"); // vertical tab: down
            } else if b >= 0x80 {
                out.push(b'?'); // an undefined control code
            } else {
                out.push(b);
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plain_text_and_ansi_pass_through() {
        assert_eq!(TcDecoder::new().feed(b"Hello\r\n\x1b[1mbold\x1b[0m"), b"Hello\r\n\x1b[1mbold\x1b[0m");
    }

    #[test]
    fn cursor_and_clear_codes() {
        let mut d = TcDecoder::new();
        assert_eq!(d.feed(&[0x82, 0x83, 0x81, 0x80]), b"\x1b[A\x1b[B\x1b[C\x1b[D");
        assert_eq!(d.feed(&[0x85]), b"\x1b[H\x1b[2J");
        assert_eq!(d.feed(&[12]), b"\x1b[H\x1b[2J"); // form feed
        assert_eq!(d.feed(&[0x8c, 0x8d, 0x8e, 0x86, 0x87]), b"\x1b[K\x1b[M\x1b[L\x1b[P\x1b[@");
    }

    #[test]
    fn cursor_position_is_one_based_and_can_be_split() {
        let mut d = TcDecoder::new();
        assert_eq!(d.feed(&[0x91, 0, 0]), b"\x1b[1;1H");
        assert_eq!(d.feed(&[0x91, 3]), b""); // the column is in the next chunk
        assert_eq!(d.feed(&[5, b'X']), b"\x1b[4;6HX");
    }

    #[test]
    fn attribute_and_colour() {
        let mut d = TcDecoder::new();
        assert_eq!(d.feed(&[0x92, 0x40]), b"\x1b[0;7m"); // reverse
        assert_eq!(d.feed(&[0x93, 9]), b"\x1b[0;7;38;5;203m"); // light red
        assert_eq!(d.feed(&[0x93, 0x80, 0x92, 0x00]), b"\x1b[0;7m\x1b[0m"); // default colour, attributes off
        assert_eq!(d.feed(&[0x92, 0x30]), b"\x1b[0;4;5m"); // underline + blink
    }

    #[test]
    fn dropped_and_undefined_codes() {
        let mut d = TcDecoder::new();
        assert_eq!(d.feed(&[0x88, 0x89, 0x8a, 0x8b, 0x8f, 0x90, b'a']), b"a");
        assert_eq!(d.feed(&[0xa5]), b"?");
        assert_eq!(d.feed(b"a\x00b"), b"ab");
    }
}
