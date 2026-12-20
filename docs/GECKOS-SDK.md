# GeckOS SDK manual (C and assembly for GeckOS on the LiteX 6502 SoC)

This is the reference for programs that run **on** GeckOS V2 (OS/A65) on the soft 6502 of this project. `docs/GECKOS-DEV.md` is the short how-to (build, run, debug); this manual describes the
programming model, the C API (`sdk/gk.h`), the assembly interface (lib6502), the build tools, the limits and the error codes. Statements marked **[verified]** were run in the Verilator simulation of
the SoC (`tools/gkrun.py`); **[not verified]** means taken from the GeckOS documentation or source and not exercised here. Nothing has run on hardware yet (the OS itself has not, see `os/README.md`).

Contents: 1 Quick start · 2 Program model · 3 C API · 4 libc · 5 Assembly (xa65) · 6 Build tools · 7 Files and devices · 8 Error codes · 9 Limits · 10 Examples · Appendix A lib6502 call table · B Source map

## 1 Quick start

```sh
source env.sh                                  # puts xa65 on the PATH; the llvm-mos SDK comes from setup/setup.sh (deps/llvm-mos-sdk), mtools and verilator from the system
tools/gkrun.py examples/hello.c --cmd "hello a b"      # build, boot the simulated SoC, type "hello a b" at the GeckOS shell
tools/gkrun.py examples/hellos.a65 --cmd hellos        # the same in assembly
tools/gkrun.py examples/hello.c --shell                # interactive: your terminal is the GeckOS console (Ctrl-C ends it)
tools/gkcc.py examples/hello.c -o build/gkdev/bin/hello    # only build: the result is a relocatable o65 file
```

A GeckOS program is one file on the FAT disk of the system; the shell (`lsh`) starts it by its name. `gkrun` puts the programs you give it on the disk image and boots the system; the boot takes about a
minute of wall-clock time and **loading is slow in the simulation: about 5 s per KB of file** (a program with `printf` is 9 KB: about 45 s).

Minimal C program:

```c
#include <stdio.h>
#include "gk.h"

int main(int argc, char **argv) {
    printf("%s: %d argument(s)\n", argv[0], argc - 1);
    return 0;                                   /* the exit code */
}
```

Minimal assembly program (xa65):

```
#include "lib6502.i65"
main    .(
        ldy #0
l0      lda msg,y
        beq done
        ldx #STDOUT
        sec                     ; block until written
        jsr fputc               ; preserves X and Y
        iny
        bne l0
done    rts
        .data
msg     .asc "hello", 13, 10, 0
        .)
```

## 2 Program model

**File format.** A program is an **o65** relocatable file (`third_party/GeckOS-V2/doc/fileformat.html`). The loader of lib6502 reads its header, allocates room for the segments in the task's address space
and relocates the code, so a program does not know where it runs. The segments are *text* (code and read-only data), *data* (initialized), *bss* (zero filled; **the loader does not clear it**: `crt0` does for C),
and *zero* (the zero page). The only import is **`LIB6502`**, the base address of the library's jump table: system calls are `jsr LIB6502+offset` (Appendix A).

**Start.** Execution begins at the **first byte of the text segment** with the 6502 registers `A` (low) / `Y` (high) pointing at the *argument block*: the program name, a 0, each argument, a 0, and a final extra 0
(`name\0arg1\0arg2\0\0`). A program ends with `rts` from its entry, with the `term` call (A = exit code) or by returning from `main` in C (the value is the exit code).

**Standard streams.** Three streams are open at the start: `STDIN` = `$fd`, `STDOUT` = `$fe`, `STDERR` = `$ff` (file numbers). The console is the UART. All open files
are closed and all memory allocated through lib6502 is freed when the task ends.

**Address space of a task** (details, measured on the board: `docs/GECKOS-MEMORY.md`). The 6502 sees 64 KB: sixteen 4 KB pages that the MMU maps to physical blocks. The loader places the segments in the task's pages; link-time addresses (text at `0x1000`, see
`sdk/gk.ld`) are only a frame of reference for the relocation tables. Nothing may depend on an absolute address of the program. Hardware (CSRs at `$E800-$EFFF`) is not reachable from a user task
(see Limits). The machine stack of the 6502 is one 256-byte page; C data and deep call chains belong on the soft stack (below).

**C runtime.** `sdk/crt0.S` (linked first) saves A/Y, sets the llvm-mos *soft stack pointer* (`rc0/rc1`, a 1 KB region at the end of the bss, `__gk_stack_size` overrides it), clears the bss and calls
`__gk_crt` (`sdk/libgk.c`), which builds `argv` (at most 16 arguments) and calls `main`. The return value of `main` goes to `gk_exit`. **Zero page:** the 32 imaginary registers `rc0`-`rc31` of llvm-mos (the
zero segment; only as many bytes as used are requested; `tools/elf2o65.py` prints the number) and nothing else; initialized zero-page data is refused by the linker.

**llvm-mos calling convention** (matters for assembly that C calls): 8-bit and 16-bit integers in `A`, `X` (16 bit: low in A, high in X), **pointers in the zero page pairs `rc2/rc3`, `rc4/rc5`, ...**, further
integers in `rc6`...; results in `A` (8 bit) or `A/X` (16 bit). The first pointer is `rc2/rc3`, not A/X. `rc0/rc1` is the soft stack pointer. `sdk/libgk.s` is a worked example.

## 3 C API (`sdk/gk.h`, `sdk/libgk.s`, `sdk/libgk.c`)

All functions return an `int`: **`>= 0` is the value, `< 0` is the GeckOS error code** (`GK_E_*`, section 8). File numbers are small integers (`gk_open` returns them); the standard streams are the constants below.

```c
#define GK_STDIN  0xfd
#define GK_STDOUT 0xfe
#define GK_STDERR 0xff
#define GK_OPEN_RD 0     /* read only      */
#define GK_OPEN_WR 1     /* write only (creates the file) */
#define GK_OPEN_RW 2     /* read and write */
#define GK_OPEN_AP 3     /* append         */
#define GK_E_NOTIMP (-1)  #define GK_E_NOMEM (-4)  #define GK_E_EOF (-10)  #define GK_E_FNOFIL (-36)
struct gk_iov { void *buf; unsigned len; };
```

| Function | Description | Status |
|---|---|---|
| `int gk_open(const char *name, char mode)` | Opens `name` (section 7: `Device:directory/file`, relative to the current directory) with `GK_OPEN_*`; returns the file number or an error. The open-mode bits `$80` (truncate), `$40` (exclusive), `$20` (no create) of lib6502 can be or'ed to `mode`. | read and `GK_OPEN_WR` **[verified]** (simulation): `GK_OPEN_WR` creates a *new* file and fails with `E_FILEXIST` (-38) if it exists (fsfat has no overwrite mode behind lib6502: delete first, see `gk_fcmd`); a file that was just closed stays locked for a moment: `gk_open` returns `GK_E_FLOCKED` (-41), retry after `gk_yield()` (one retry was enough) |
| `int gk_close(char fd)` | Closes a file; pushes pending data first. 0 or an error. | **[verified]** |
| `int gk_read(int fd, void *buf, unsigned len)` | Blocking read of up to `len` bytes; returns the bytes read, **0 at the end of the file**, or an error if nothing was read. May return fewer than `len` (a console returns one line, a file the rest of the file). | **[verified]** (file) |
| `int gk_write(int fd, const void *buf, unsigned len)` | Blocking write; returns the bytes written or an error. | **[verified]** (console) |
| `int gk_getc(char fd)` | One byte (blocking); `GK_E_EOF` at the end. | **[verified]** |
| `int gk_getc_nb(char fd)` | One byte without blocking; `GK_E_EOF` at the end, another negative code when nothing is there yet. | **[verified]** (simulation: `xoboing` polls its standard input) |
| `int gk_putc(char fd, char c)` | One byte (blocking); returns `c`. Writes to the console are raw: **a line end is CR LF** (13, 10). | **[verified]** |
| `int gk_fcmd(char op, const char *names)` | lib6502 `fcmd`: `GK_FC_DELETE`, `GK_FC_RENAME` (`names` = `"old",0,"new bare name",0`: the second name has no drive or directory), `GK_FC_MKDIR`, `GK_FC_RMDIR`. 0 or an error. Like `gk_open` it can return `GK_E_FLOCKED` right after a close. | see `examples/ged.c` |
| `void gk_exit(char code)` | Ends the program (`term`), never returns. `main` returning calls it. | **[verified]** |
| `int gk_frame_start(char fd)` | `fd` is the open `a:display`: installs a SIG_USR1 handler that counts frames and writes `"S"` and the task number to the device, which then sends the task SIG_USR1 at every vertical blank (the device reads its stream from the timer tick: the first signal comes within 20 ms). 0 or an error. Needs Xosera's interrupt in the gateware (`XOSERA_IRQ` in `csr.csv`); without it no signal arrives. | **[verified]** (simulation and i9: `frames 240` counts 240 in 4 s) |
| `unsigned gk_frames(void)` | Frames counted since `gk_frame_start`. | **[verified]** |
| `void gk_wait_frames(unsigned char n)` | Sleeps (task paused, no CPU time) until `n` more frames have begun. A frame that begins between the test and the pause makes it sleep one frame longer. | **[verified]** (xoboing at 59.3 Hz on the i9, telnet and ping unaffected; polling `XR_SCANLINE` lost 40 % of the pings) |
| `void gk_pause(void)` | Sleeps until any signal arrives (kernel `JOBCMD` `JC_PAUSE`). | **[verified]** |
| `char gk_getpid(void)` | The program's task number (kernel `GETPID`). Programs that call `gk_getpid` or `gk_pause` import `OSA2KERNEL` (the kernel's jump table) besides `LIB6502`; the loader binds both. | **[verified]** |
| `void gk_yield(void)` | Gives the CPU to the scheduler (a busy loop waiting for another task should call it; not needed otherwise: the scheduler pre-empts). | **[not verified]** |
| `int __gk_fread(char fd, struct gk_iov *iov)`, `__gk_fwrite` | The raw blocking calls behind `gk_read`/`gk_write`; the `iov` (buffer, length) is advanced by what was transferred (lib6502 semantics, including "bytes may have been read although an error such as EOF is returned"). | **[verified]** |
| `void gk_trace(char c)` | Debug: writes a letter directly to the console UART behind the OS. **Hangs in a user task** (a task cannot reach the I/O page): do not use. | no |

Errors you will meet: `GK_E_EOF` (-10) from `gk_getc` at the end of a file; opening a missing file returned **-96** in the simulation and on the board (also from `gk_fcmd` delete of a missing file) (the file system task reports a customized code; the GeckOS documentation says
`E_FNOFIL` -36 / `E_NOTFOUND`; test for `fd < 0`, not for a particular value).

## 4 The C library (llvm-mos libc)

The SDK's libc is linked with the console hooks of `libgk.c`:

| Works **[verified]** | Notes |
|---|---|
| `putchar`, `puts`, `printf` (`%s %c %d %u %x %ld`) | `'\n'` is sent as CR LF; `printf` adds about 6 KB of code. Integer formats only: floating point output is not available. |
| `getchar` | blocking on `STDIN`; returns -1 at EOF or on an error. |
| `exit`, return from `main` | exit code. |
| string.h, ctype.h, stdlib.h without the heap (`atoi`, `strtol`, `qsort`, `abs` ...) | pure functions of the SDK's libc. **[not verified one by one]** |

Not available: `malloc`/`free` of the libc (no heap is set up; section 9 for the lib6502 `malloc`), `fopen`/`FILE` streams, `scanf`, floating point `printf`, `time`, `rand` seeding from hardware. Use `gk_open`/`gk_read` for files.

## 5 Assembly (xa65)

`tools/gkcc.py prog.a65 -o out` runs `xa -R -LLIB6502` (relocatable output, `LIB6502` an undefined label) with the include path of GeckOS. A program is **one source file**:

```
#include "lib6502.i65"         ; the call names (fopen, fputc, ...), STDIN/STDOUT/STDERR, OPEN_*, FC_*, FD_* ... and E_* from kdefs.i65
main    .( ... rts .)          ; the entry: the first code in the file; A/Y = argument block
```

Calling convention of lib6502 (details per call in `third_party/GeckOS-V2/doc/lib6502/*.1.adoc` and Appendix A): arguments in `A`, `X`, `Y` and the carry; **carry set on return = error, `A` = error code**; most calls may
change all registers (`fgetc`/`fputc` preserve X and Y). The carry on *entry* is often the "block" flag (`sec` = wait). Pointers to structures are passed in `A` (low) / `Y` (high). The three structures you need:

- **fread / fwrite**: `A/Y` -> `.word buffer, length`; on return the structure is advanced (address increased, length reduced by what was transferred): call again with the same structure to continue.
- **fseek**: `A/Y` -> `.byt mode` (0 from the start, 1 from the end (negative offset), 2 relative) `.word offset_lo, offset_hi`; `E_NOSEEK` for character devices, `E_ILLPAR` for a position outside the file.
- **freaddir**: `A/Y` -> a buffer of `FD_NAME + MAX_FILENAME` bytes; the entry is `FD_VALID` (word of valid bits `FDV_*`), `FD_PERM` (word, `S_IF*`/`S_I*` bits), `FD_OWNER`, `FD_GROUP`, `FD_LENGTH` (4 bytes),
  `FD_MDATE` (6 bytes: year-1990, month, day, hour, minute, second), then the 0-terminated name at `FD_NAME`. **Use the offsets of `include/lib6502.i65` (`FD_NAME` = 18)**, not the ones in the older man page text (13).

Assembly and C mix: `tools/gkcc.py` accepts `.s` files (llvm-mos assembly) next to `.c`; for xa65 only the single-file `.a65` form is supported. The example `examples/hellos.a65` is the smallest program;
the stock programs in `third_party/GeckOS-V2/apps/` and `sysapps/` (`ls`, `cat`, `wc`, `hexdump`, `more`, ...) are the best further manual.

## 6 Build tools

**`tools/gkcc.py SOURCES -o OUTPUT [--elf] [--stack N] [-X OPT]`**

- `.c` / `.s` files (several allowed): `mos-common-clang -Os -mcpu=mos6502` (NMOS 6502, no 65C02 opcodes) with `sdk/crt0.S`, `sdk/libgk.s`, `sdk/libgk.c`, the linker script `sdk/gk.ld` and `--emit-relocs`; then `tools/elf2o65.py` converts the ELF
  into an o65 file. Include `"gk.h"` for the GK API; the include path has `sdk/`.
- one `.a65`: `xa -R -LLIB6502`.
- `-X OPT` passes an option to the compiler/assembler (repeatable), e.g. `-X=-DGK_DEBUG`, `-X=-Wl,--defsym=__gk_stack_size=512` (soft stack size; the linker script reads that symbol, **[not verified]**). `--elf` keeps `OUTPUT.elf` for `llvm-objdump -d`, `llvm-nm`, `llvm-readelf`.
  `--stack N` writes a stack size into the o65 header (informational; the loader does not use it **[verified: no effect]**).
- `OUTPUT` is the **name the program gets on the disk** (`hello` -> typed as `hello`).

**`tools/gkrun.py SOURCES [--cmd CMD]... [--shell] [--timeout S] [--boot-timeout S] [--rebuild-sim] [--trace-adr ADDR]`**

- SOURCES: `.c`, `.s`, `.a65`, prebuilt `.o65` files (name = file name without extension) or directories of those. All go on the disk.
- It compiles the simulator once (`build/gkdev/sim`, ~15 s, `-O3`), builds GeckOS for it, writes the memory images (`sim_bram6502.init`, `sim_main_ram.init`; the model reads them at start, no recompilation) and boots.
  `--cmd` lines are typed at the shell prompt (`#`) and the output up to the next prompt is printed; `--shell` connects your terminal. `--timeout` (default 240 s) is per command and must cover the program's **load time**;
  `--boot-timeout` covers the boot. Work directory `build/gkdev/`.

**Makefiles: `sdk/gk.mk`.** A project Makefile lists the programs and includes the fragment; it finds the SDK checkout from its own location (or `GKROOT`):

```make
PROGS      = hello calc tool             # one o65 program (one file on the GeckOS disk) per name
calc_SRC   = calc.c util.c util.s        # sources of a program; default: <name>.c, else <name>.a65, else <name>.s
hello_ARGS = a b                         # arguments that `make run` types after the program name
include /path/to/GeckOmatic/sdk/gk.mk  # or $(GKROOT)/sdk/gk.mk with GKROOT set before
```

| Target | |
|---|---|
| `make` | builds `build/<name>.o65` for every program (`OUT` changes the directory); rebuilt when a source, one of the `*.h` of the directory, `<name>_DEPS`, the Makefile or the SDK changes |
| `make run`, `make run-calc ARGS="x y"` | boots the simulated SoC and runs all programs / one program (`gkrun.py`) |
| `make shell` | interactive console of the simulated system with the programs on the disk |
| `make disk` | the programs under their disk names (no extension) in `build/disk/`: `make -C os ... EXTRA_DISK_FILES="$(wildcard build/disk/*)"` puts them on the system disk |
| `make floppy` | `build/floppy.img`, a FAT12 floppy with the programs (`FLOPPY_FORMAT=1440` or `720`, docs/FLOPPY.md) |
| `make clean` | removes `OUT` |

More variables: `GKFLAGS` / `<name>_GKFLAGS` (options for `gkcc.py`, e.g. `-X=-DDEBUG`), `RUN_FILES` (more files for the disk of `run`/`floppy`), `GKRUN_FLAGS` (e.g. `--timeout 400`). A program of several C/assembly sources
is one `gkcc.py` call (the sources are linked together); an xa65 `.a65` program is a single source file. `source env.sh` of the SDK checkout first (xa65 on the PATH). `examples/Makefile` is a complete example (`make -C examples`).

**`tools/elf2o65.py`** converts a linked ELF (with relocations) to o65: segments, 16-bit relocations (`WORD`, `HIGH`+low byte, `LOW`), the `LIB6502` import, the zero page segment (`__rcN` symbols).
**`tools/mkfloppy.py`** makes FAT12 floppy images with the programs (docs/FLOPPY.md).

## 7 Files and devices

Names are `Device:directory/file`; the directory separator is `/`, `*` and `?` are wildcards in directory listings (escape with `\`). A name without a device and without a leading `/` is relative to the
task's current directory. The disk of the simulation is the FAT image built by `make -C os` (`os/README.md`); the boot disk holds `lsh`, `ls`, `cat`, `wc`, `hexdump`, ... and `board.txt`. The network device of
the Ethernet driver is `a:eth0` (docs/NETWORKING.md); the filesystem is FAT (fsfat) with 8.3-style names. Writing to the RAM disk of the simulation works as on any block device **[not verified from C]**.

## 8 Error codes (`include/kdefs.i65`)

| Code | Name | Meaning |
|---|---|---|
| 0 | E_OK | no error |
| -1 | E_NOTIMP | not implemented |
| -2 | E_CONFIG | not available in this configuration |
| -3 | E_ILLPAR | illegal parameter |
| -4 | E_NOMEM | no more memory |
| -5..-9 | E_NOSTR, E_SFULL, E_SEMPTY, E_SLWM, E_SHWM | stream handling (no stream, full, empty, low/high water mark) |
| -10 | E_EOF | last byte read, the other side has closed (end of file) |
| -11 | E_NUL | nobody is listening on the stream |
| -12..-15 | E_NODEV, E_DON, E_DOFF, E_NOTX | devices |
| -16..-18 | E_NOENV, E_NOSEM, E_SEMSET | environment id, semaphores |
| -21, -22 | E_NOTASK, E_INT | no free task; interrupted system call |
| -23, -24 | E_ILLSIG, E_TRYAGAIN | illegal signal; try again |
| -32..-44 | E_FNODRV, E_FNOPATH, E_FILLNAM, E_FNAMLEN, E_FNOFIL (-36), E_FWPROT, E_FILEXIST, E_FDISKFULL, E_FDNEMPTY, E_FLOCKED, E_FMEDIA, E_FLOGICAL, E_FINTERNAL | file system |
| -64 | E_ILLADDR | illegal address for `mfree` |
| -65 | E_NOFILE | illegal or closed file number |
| -66 | E_NOSEEK | file cannot be sought |
| -67, -68 | E_NOREAD, E_NOWRITE | a read/write would block |
| -69 | E_FVERSION | file version not supported |
| -96 | E_LASTERR | base for customized codes (seen for "file not found" by the fsfat task in the simulation) |

lib6502 returns these as the (negative) value in `A` with the carry set; the C wrappers sign-extend them into an `int`. The man pages also mention `E_EMPTY`, `E_NOTFOUND`, `E_PERMISSION`, `E_DIRECTORY`, `E_NOTDIR`, `E_WERROR`, `E_LOCKED`, `E_ILLPID`: look up the numeric values in `kdefs.i65` in the version you build against.

## 9 Limits and things to know

- **Size:** a bare program is about 0.5 KB (assembly) to 1.7 KB (C, no libc output); `printf` brings it to 9 KB. The loader reads byte by byte through the file system task, so load time counts (simulation: 5 s/KB; not measured on hardware).
- **Zero page:** 32 bytes for the llvm-mos registers (used bytes only), so a C program leaves the rest of the zero page to the system.
- **Program size:** one task has twelve 4 KB blocks (`$0000-$BFFF`); the program (text + data + bss + soft stack) is one heap block that starts at `$05CE` and extends the heap to the end of the 12th block, so it can be **at most 47 666 bytes** (measured on the i9: 47 660 loads, 47 700 is refused at once with `OUT OF MEMORY`, `E_NOMEM` -4; it was 45 048 before the `libmem` fixes of 2026-12-05). Everything the program allocates at run time comes out of the same memory. Full layout: `docs/GECKOS-MEMORY.md`. `ged` is 17 KB of code plus its 22000 byte buffer and 4 KB of other data.
- **Copying programs into the running RAM disk on the board** (`gk.py fs --src ram put prog.o65 /PROG` with the CPU halted): fsfat caches the FAT, so afterwards **resume and restart the kernel** with `gk.py cpu reboot --no-bootrom` (not the boot ROM: that reloads the disk from the flash). Without the restart a program longer than one cluster is read truncated and exits with the code 4 (`04 UNKNOWN`), which looks like a C runtime problem and is not (found 2026-12-01).
- **Stack:** 1 KB soft stack by default for C data; the machine stack is one 256-byte page (return addresses, interrupts), keep call depth small. Large local arrays belong in static storage (bss) or the soft stack with `__gk_stack_size` raised.
- **No heap in C.** The libc `malloc` is not wired up. lib6502 offers `malloc`/`mfree`/`realloc` (Appendix A, memory freed at exit) but they are not wrapped in `gk.h` **[not verified]**.
- **4 open files** at most (measured in the simulation 2026-12-06: the fifth `gk_open` fails with -36, a missing file gives -96); a program that needs more must close files or merge streams (`native/gkasm/tmps.c`).
- **16 arguments** at most; `argv[0]` is the program name.
- **Not wrapped in C yet** (assembly can call them, `jsr LIB6502+offset`): `fseek`, `pipe`, `flock`, `fcntl`, `fcmd` (delete, rename, mkdir, rmdir), `dup`/`stddup`, `fopendir`/`freaddir`, `fgetattr`/`fsetattr`, `chdir`/`cwd`, network calls,
  `exec`/`forkto`/`forkthread`/`kill`, semaphores, signals (except the frame counter of `gk_frame_start`), send/receive, environment. Wrappers are one 6502 function each (`sdk/libgk.s` shows the pattern: map the C arguments to the registers, `jsr LIB6502+offset`,
  carry -> negative `int`). Whether the port's lib6502 implements a call is in `third_party/GeckOS-V2/lib6502/lib*.a65` (calls that are not return `E_NOTIMP`).
- **16-bit address space**, NMOS 6502 only (`-mcpu=mos6502`), no hardware multiply, 8x8->16 and 16-bit arithmetic are library calls: keep inner loops in 8 bits.
- **Hardware access:** a program talks to devices through files (`a:eth0`, the console, the disk). The I/O window `$E800-$EFFF` is mapped in every task, but the CSRs belong to the drivers. The exception is Xosera's device port at `$EFA0`: a graphics program first opens `a:display` for writing. That makes the console leave Xosera alone until the file is closed (`demos/xoboing`, docs/PLAN-xosera-console.md); write `"K"` to it before closing if the program has put the console's text pages (VRAM `$0000-$3FFF`) back, otherwise they are cleared. A program that wants to run once per frame calls `gk_frame_start(fd)` and then `gk_wait_frames(1)` instead of polling `XR_SCANLINE`: polling keeps the CPU busy and slows every other task (network, shells).
- **Simulation speed:** the simulated 6502 runs at about 1 MHz of wall-clock speed; boot ~1 min.
- **File read speed:** about 4.5 KB/s on the board since the BRAM fast path of the CPU bridge (2026-12-01; 3 KB/s before), from the RAM disk and from the floppy alike (`examples/rdtest.c` measures it): GeckOS V2 moves every byte through a kernel stream (`PUTC` in `fsfat`, `GETC` in the program, a 64 byte buffer), and the soft 6502 spends 3 sys clocks per BRAM bus cycle (7 before) and about 15 per SDRAM cycle (task memory is SDRAM, so SDRAM is now 60% of the clocks). Programs that read a lot should be small and read in large `gk_read` blocks, but the stream rate is the limit. `wc` counts in 16 bits.

## 10 Examples (`examples/`)

| File | Shows |
|---|---|
| `hello.c` | `printf`, `argc/argv`: `hello a b` |
| `args.c` | the raw argument block and `argv` without `printf` (a debugging aid: `putchar` only) |
| `mycat.c` | `gk_open`/`gk_read`/`gk_close`, error handling: `mycat board.txt` |
| `printf.c` | formats `%s %c %d %u %x %ld` |
| `hellos.a65` | an assembly program with `fputc` |
| `ged.c` | **a nano-like full-screen text editor** (`ged file`): gap buffer of 22000 bytes, VT100 screen with a shadow copy (only changed characters are sent, the scroll region scrolls), arrows/Home/End/PgUp/PgDn/Del, `^O` write, `^X` exit, `^W` search, `^K` cut, `^U` paste, `^G` position. Saves through a temporary file (`GED.TMP`), delete and `gk_fcmd` rename, so a full disk keeps the old file. Verified on the i9 (2026-12-01): loads in 10 s, a key echoes in about 0.16 s, a save takes 1.2 s. Host test with a VT100 emulator and a random-session model: `tests/test_ged.py` |
| `frames.c` | `frames [n]` (default 5, at most 255): opens `a:display`, `gk_frame_start`, `gk_wait_frames(n)`, prints the frames counted; the frame signals of the display |
| `rdtest.c` | reads a file in 1 KB blocks and prints its length and a checksum: a data check and speed test of the block drivers (`rdtest d:blocks.bin`) |

Tests: `python3 -m pytest -q tests/test_elf2o65.py tests/test_gkdev.py` (builds the examples; `RUN_SIM=1` also boots them, about 5 minutes).

## Appendix A: lib6502 call table

Offsets from `LIB6502` (`include/lib6502.i65`; `jsr LIB6502+offset` or the names from the include file). `X`/`Y`/`A` are inputs unless marked ->; **C=1 on return is an error (A = code)**. "C in" is the block flag.
Wrapped = has a C function in `gk.h`. Full descriptions: `third_party/GeckOS-V2/doc/lib6502/` and `doc/lib6502.html`.

| Off | Name | Input -> Output | Wrapped |
|---|---|---|---|
| 0 | `fopen` | A/Y name, X mode -> X file number | `gk_open` |
| 3 | `fclose` | X file | `gk_close` |
| 6 | `fgetc` | X file, C in -> A byte | `gk_getc` |
| 9 | `fputc` | X file, A byte, C in | `gk_putc` |
| 12 | `fread` | X file, A/Y -> `.word buf,len` (advanced), C in | `gk_read` |
| 15 | `fwrite` | same | `gk_write` |
| 18 | `fseek` | X file, A/Y -> `.byt mode; .word lo,hi` | - |
| 21 | `pipe` | -> X read end, Y write end | - |
| 24 | `flock` | X file, A op (`LOCK_SH/EX/UN`), C in | - |
| 27 | `fcntl` | X file, A op (`FC_PUSH/PULL/RCHECK/WCHECK`) | - |
| 30 | `fcmd` | X op (`FC_RENAME 16, DELETE 17, MKDIR 18, RMDIR 19, FORMAT 20, CHKDSK 21`), A/Y `name,0[,name2,0]` | - |
| 33 | `stddup` | X old stdio, Y new file -> X old file | - |
| 36 | `dup` | X file -> X new file | - |
| 39 | `fopendir` | A/Y path with optional filter -> X dir file | - |
| 42 | `freaddir` | X dir file, A/Y buffer | - |
| 45 / 48 | `fgetattr` / `fsetattr` | attributes (chmod/chown) | - |
| 51 / 54 | `chdir` / `cwd` | current directory | - |
| 57, 60, 63 | `connect`, `listen`, `accept` | network | - |
| 66 | `malloc` | A/Y length -> A/Y block | - |
| 69 | `mfree` | A/Y block | - |
| 72 | `realloc` | A/Y block, X = zero-page address of the new length | - |
| 75 | `exec` | A/Y `name,0[,arg,0...],0` (replaces the program) | - |
| 78 | `forkto` | A/Y -> `.byt STDIN,STDOUT,STDERR` + exec struct -> X/Y pid | - |
| 81 | `forkthread` | A/Y entry -> X thread number | - |
| 84 | `term` | A exit code | `gk_exit` |
| 87 | `kill` | A code, X/Y pid (`MYTASK` = -1) | - |
| 90 | `getpid` | -> X/Y pid | - |
| 93 | `yield` | | `gk_yield` |
| 96-108 | `semget`, `semfre`, `semgetnamed`, `psem`, `vsem` | semaphores | - |
| 111, 114 | `signal`, `sendsignal` | signals (`SIG_USR1..4`, `SIG_CHLD`) | - |
| 117, 120 | `send`, `receive` | messages (preliminary, per the GeckOS notes) | - |
| 123-132 | `getenv`, `putenv`, `getenvp`, `getos` | environment | - |

Files opened by a task share their seek pointers with duplicates; `forkto` duplicates only STDIN/STDOUT/STDERR into the child (the parent has to close its copies).

## Appendix B: source map

| Path | What |
|---|---|
| `sdk/gk.h` | C API |
| `sdk/crt0.S` | start-up: soft stack, bss, argument pointer |
| `sdk/libgk.s`, `sdk/libgk.c` | lib6502 wrappers, `__gk_crt` (argv), libc console hooks |
| `sdk/gk.ld` | linker script (text at `0x1000`, zero page after `rc31`, `LIB6502 = 0`, 1 KB stack in the bss) |
| `tools/gkcc.py`, `tools/elf2o65.py`, `tools/gkrun.py` | build, ELF to o65, simulation runner |
| `sdk/gk.mk`, `examples/Makefile` | Makefile fragment for programs of your own, and its use for the examples |
| `third_party/GeckOS-V2/include/lib6502.i65`, `kdefs.i65` | call names, constants, error codes |
| `third_party/GeckOS-V2/doc/` | GeckOS manuals (lib6502 man pages, streams, devices, signals, semaphores, o65 file format) |
| `os/` | the LiteX port of GeckOS (`os/README.md`) |
