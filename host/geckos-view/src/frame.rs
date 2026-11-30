// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! The captured frame: 640x480 pixels of 16 bit, little endian, 0x0RGB (4 bits per colour), converted to 8-bit RGB (a 4-bit value v becomes v * 17) and
//! encoded as PNG for the browser (flat colours compress to about 10 KB).

use anyhow::Result;
use std::io::Write;

/// Screen width in pixels.
pub const WIDTH: usize = 640;
/// Screen height in pixels.
pub const HEIGHT: usize = 480;
/// Bytes per frame: 16 bits per pixel.
pub const FRAME_BYTES: usize = WIDTH * HEIGHT * 2;

/// The frame's 0x0RGB little-endian 16-bit pixels as 8-bit RGB.
pub fn rgb_from_words(raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(raw.len() / 2 * 3);
    for p in raw.chunks_exact(2) {
        out.push((p[1] & 15) * 17);
        out.push((p[0] >> 4) * 17);
        out.push((p[0] & 15) * 17);
    }
    out
}

/// A PNG (8-bit RGB) of `rgb`.
pub fn encode_png(width: usize, height: usize, rgb: &[u8]) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(16 * 1024);
    {
        let mut enc = png::Encoder::new(&mut out, width as u32, height as u32);
        enc.set_color(png::ColorType::Rgb);
        enc.set_depth(png::BitDepth::Eight);
        enc.set_compression(png::Compression::Fast);
        enc.set_filter(png::FilterType::Sub);
        let mut w = enc.write_header()?;
        w.write_image_data(rgb)?;
    }
    Ok(out)
}

/// The raw frame (16-bit little endian words, 0x0RGB) as a zlib stream, for the stream to the browser: the browser inflates it natively (DecompressionStream)
/// and expands the pixels itself, which costs a few ms where its PNG decoder needed about 40 ms for a 640x480 frame and became the limit of the frame rate.
pub fn compress_words(raw: &[u8]) -> Result<Vec<u8>> {
    let mut z = flate2::write::ZlibEncoder::new(Vec::with_capacity(32 * 1024), flate2::Compression::fast());
    z.write_all(raw)?;
    Ok(z.finish()?)
}

/// Row-run-length format for the stream (`rle16`): the browser decodes it with `fill()` into a buffer it keeps, with no per-frame allocation (the inflated frame of the
/// zlib format was a 614 KB buffer per frame, 37 MB/s of garbage, and the garbage collector froze the page for 200-300 ms about once a second). Per row: a tag byte,
/// 0 = the row equals the previous one (never in the first row); 1 = runs follow: (value u16 LE, length-1 u16 LE) until the row's 640 pixels are covered.
pub fn rle_encode(raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(48 * 1024);
    let row_bytes = WIDTH * 2;
    for y in 0..HEIGHT {
        let row = &raw[y * row_bytes..(y + 1) * row_bytes];
        if y > 0 && row == &raw[(y - 1) * row_bytes..y * row_bytes] {
            out.push(0);
            continue;
        }
        out.push(1);
        let px = |x: usize| u16::from_le_bytes([row[2 * x], row[2 * x + 1]]);
        let mut x = 0;
        while x < WIDTH {
            let v = px(x);
            let mut n = 1;
            while x + n < WIDTH && px(x + n) == v {
                n += 1;
            }
            out.extend_from_slice(&v.to_le_bytes());
            out.extend_from_slice(&((n - 1) as u16).to_le_bytes());
            x += n;
        }
    }
    out
}

/// The reference decoder of the format (the page has its own in JS); for the tests.
pub fn rle_decode(data: &[u8]) -> Result<Vec<u8>> {
    let mut out = vec![0u8; FRAME_BYTES];
    let (mut p, row_bytes) = (0usize, WIDTH * 2);
    for y in 0..HEIGHT {
        let tag = *data.get(p).ok_or_else(|| anyhow::anyhow!("truncated at row {y}"))?;
        p += 1;
        if tag == 0 {
            anyhow::ensure!(y > 0, "first row cannot repeat");
            out.copy_within((y - 1) * row_bytes..y * row_bytes, y * row_bytes);
            continue;
        }
        let mut x = 0;
        while x < WIDTH {
            let e = data.get(p..p + 4).ok_or_else(|| anyhow::anyhow!("truncated in row {y}"))?;
            p += 4;
            let n = u16::from_le_bytes([e[2], e[3]]) as usize + 1;
            anyhow::ensure!(x + n <= WIDTH, "run past the end of row {y}");
            for i in 0..n {
                out[y * row_bytes + 2 * (x + i)..y * row_bytes + 2 * (x + i) + 2].copy_from_slice(&e[0..2]);
            }
            x += n;
        }
    }
    anyhow::ensure!(p == data.len(), "{} bytes left over", data.len() - p);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reference(raw: &[u8]) -> Vec<u8> {
        let x = |v: u16| (v * 17) as u8;
        raw.chunks_exact(2)
            .flat_map(|p| {
                let c = u16::from_le_bytes([p[0], p[1]]);
                [x((c >> 8) & 15), x((c >> 4) & 15), x(c & 15)]
            })
            .collect()
    }

    #[test]
    fn conversion_equals_the_per_pixel_definition_including_the_unused_nibble() {
        let mut raw = Vec::new();
        let mut s = 12345u32;
        for _ in 0..4000 {
            s = s.wrapping_mul(1664525).wrapping_add(1013904223);
            raw.push((s >> 24) as u8);
        }
        assert_eq!(rgb_from_words(&raw), reference(&raw));
        assert_eq!(rgb_from_words(&[0x0f, 0x0f]), vec![255, 0, 255]);
    }

    #[test]
    fn png_roundtrip() {
        let (w, h) = (16usize, 8usize);
        let rgb: Vec<u8> = (0..w * h * 3).map(|i| (i * 7 % 251) as u8).collect();
        let png = encode_png(w, h, &rgb).unwrap();
        let dec = png::Decoder::new(std::io::Cursor::new(png));
        let mut r = dec.read_info().unwrap();
        let mut buf = vec![0; r.output_buffer_size()];
        let info = r.next_frame(&mut buf).unwrap();
        assert_eq!((info.width, info.height), (w as u32, h as u32));
        assert_eq!(&buf[..info.buffer_size()], &rgb[..]);
    }

    #[test]
    fn compressed_words_inflate_to_the_same_bytes_and_a_flat_frame_is_small() {
        use std::io::Read;
        let mut raw = vec![0xbbu8; FRAME_BYTES];
        for (i, b) in raw.iter_mut().enumerate().take(5000) {
            *b = (i * 7) as u8; // some noise
        }
        let z = compress_words(&raw).unwrap();
        assert_eq!(z[0], 0x78, "a zlib header, as DecompressionStream(\"deflate\") expects");
        let mut back = Vec::new();
        flate2::read::ZlibDecoder::new(&z[..]).read_to_end(&mut back).unwrap();
        assert!(back == raw);
        assert!(z.len() < 20_000, "{} bytes", z.len());
    }

    #[test]
    fn rle_roundtrips_flat_striped_noisy_and_repeated_rows() {
        let mut frames: Vec<Vec<u8>> = vec![vec![0xbb; FRAME_BYTES], vec![0u8; FRAME_BYTES]];
        let mut striped = vec![0u8; FRAME_BYTES];
        for y in 0..HEIGHT {
            for x in 0..WIDTH {
                let v: u16 = if x % 32 == 0 || y % 32 == 0 { 0x0b0b } else { 0x0bbb };
                striped[(y * WIDTH + x) * 2..(y * WIDTH + x) * 2 + 2].copy_from_slice(&v.to_le_bytes());
            }
        }
        frames.push(striped);
        let mut noisy = vec![0u8; FRAME_BYTES];
        let mut s = 99u32;
        for b in noisy.iter_mut() {
            s = s.wrapping_mul(1664525).wrapping_add(1013904223);
            *b = (s >> 24) as u8;
        }
        frames.push(noisy);
        for (i, f) in frames.iter().enumerate() {
            let e = rle_encode(f);
            assert!(rle_decode(&e).unwrap() == *f, "frame {i}");
        }
        assert!(rle_encode(&frames[0]).len() < 3_000, "flat");
        assert!(rle_encode(&frames[2]).len() < 40_000, "striped like the demo: {}", rle_encode(&frames[2]).len());
        assert!(rle_decode(&[1, 0, 0]).is_err());
    }

    #[test]
    fn a_flat_frame_compresses_small() {
        let raw = vec![0xbbu8; FRAME_BYTES];
        let png = encode_png(WIDTH, HEIGHT, &rgb_from_words(&raw)).unwrap();
        assert!(png.len() < 20_000, "{} bytes", png.len());
    }
}
