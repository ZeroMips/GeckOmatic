# Idea: a GEOS-like GUI on Xosera and GeckOS

Status: design notes from a discussion (2026-12-20), nothing built. Prerequisites that exist now: Xosera on the i9 (HDMI), the
`a:display` claim, frame signals at every vertical blank (`gk_frame_start`, `gk_wait_frames`), a USB keyboard. See
docs/PLAN-xosera-console.md.

## Fit

A good fit for the graphics, but the software stack would be all new.

**Xosera**
- 640x480 (or 848x480), 4096 colours. A 1 bpp 640x480 screen is 19,200 words: fits.
- **VRAM is the tight limit:** our build has 32K words (64 KB). The i9 uses 96 of its 108 block RAMs, so Xosera's full 128 KB does not
  fit. No double buffering at full resolution, no 4 bpp at 640x480. 320x240 at 4 bpp fits (19,200 words).
- Blitter: rectangle fills, copies, scrolling without the CPU (what GEOS spent most of its CPU time on).
- Playfield B over A: menus, the mouse pointer and dialogs over the desktop without redrawing underneath.
- Copper: split screens, a status bar in another mode.
- Text: cheap in tile mode (the console does it). Proportional fonts need bitmap mode, drawn by the CPU or the blitter.

**GeckOS**
- Preemptive multitasking, which GEOS never had. A display server task owns `a:display`; clients talk to it through streams or
  SEND/RECEIVE messages. Desk accessories are ordinary tasks.
- Event-driven redraw: the vertical blank signal.
- Limits: 48 KB address space per task; the soft 6502 needs about 3 bus clocks per cycle from BRAM; file I/O about 4.5 KB/s through the
  kernel streams (fonts and programs load slowly).

**Missing**
- Mouse: the USB host core does low-speed keyboards only; a mouse on port 2 is planned, not built.
- Software: no graphics library, window or menu system, font format. That is the bulk of the work. A GEOS-style design (one application
  plus desk accessories, regions, a menu bar) is manageable in C with llvm-mos.

## The 64 KB limit

Shapes the design, does not block it.
- **Per task, not per system:** each task gets its own 48 KB (`$0000-$BFFF`, about 47 KB for code, data, stack; docs/GECKOS-MEMORY.md);
  the i9 has 8 MB. Display server, desktop and each application get their own 48 KB, more than GEOS had (one app in about 23 KB).
- **Graphics take no CPU address space:** screen, fonts, icons, pointer live in Xosera's VRAM (or an SDRAM frame buffer), reached through
  Xosera's registers.
- **Where it pinches:**
  - Big applications (a word processor with a large document, a paint program with an off-screen buffer). Way out: map extra 4 KB blocks
    into a window page on demand, as the disk driver does with `SETBLK`; an SDK helper would let a program page through megabytes
    (bank switching).
  - llvm-mos code is about 1.5-2x the size of hand-written assembly; a GUI library linked into every application costs each one. Better:
    a shared library in ROM like lib6502, or the drawing code in the display server.
  - Xosera's 64 KB VRAM is the tighter limit (resolution, double buffering).

## SDRAM (i9) / DDR3 (Versa) as video memory

- **Not as Xosera's VRAM.** Xosera is built around block RAM with a fixed delay every clock; video fetch, blitter, copper and host port
  share it in fixed time slots. SDRAM has variable latency (row opens, refresh), wants bursts, and is the 6502's main memory too. Making
  Xosera tolerate that is a new memory architecture (line prefetch, request queues, a blitter cache), not a patch.
- Bandwidth is not the problem: the i9's SDR SDRAM peaks at about 200 MB/s (32 bit at 50 MHz); 640x480 at 8 bpp and 60 Hz needs about 18 MB/s.
- **What would work: a separate frame buffer playfield in SDRAM.** A DMA reader fetches each line in bursts into a small BRAM line buffer
  and mixes its pixels under or over Xosera's output (the reverse of the scanout capture). 640x480 at 4 or 8 bpp (150 or 300 KB) with
  double buffering; Xosera keeps its 64 KB for fonts, tiles, pointer and menus.
- Catch: Xosera's blitter cannot reach it. Drawing by the 6502 through the bridge (slow for big fills) or by a small fill/copy DMA engine
  (a modest gateware block).
- Fits a GEOS-style GUI: desktop and windows in the SDRAM frame buffer, pointer and menus on Xosera's playfields.

## Proposed architecture

- A display server task owns `a:display` and draws; applications send it drawing and window requests as messages.
- Drawing code lives in the server (or a ROM library), not in every application.
- A block-window helper in the SDK for applications with large data.
- Order, roughly: mouse on USB port 2 -> display server with a 1 bpp 640x480 bitmap, pointer on playfield B -> font format and text
  drawing -> menus and windows -> optionally the SDRAM frame buffer playfield.
