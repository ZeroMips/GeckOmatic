# Writing and running GeckOS programs (C and assembly)

This is the how-to; the reference (programming model, C API, assembly interface, lib6502 call table, error codes, limits) is `docs/GECKOS-SDK.md`.

Programs are **o65 files** (`third_party/GeckOS-V2/doc/fileformat.html`): relocatable, loaded by lib6502's loader, which moves the text, data, bss and zero-page segments to where the task has room.
They live on the FAT disk of the GeckOS system and are started from the `lsh` shell by name. This environment builds them from C or assembly and runs them in the Verilator simulation of the SoC.

```sh
source env.sh                                    # xa65 on the PATH (make -C third_party/xa65/xa once), llvm-mos from setup/setup.sh, mtools, verilator
tools/gkrun.py examples/hello.c --cmd "hello a b"
tools/gkrun.py examples/hellos.a65 --cmd hellos                      # assembly (xa65 syntax)
tools/gkrun.py examples/mycat.c examples/printf.c --cmd "mycat board.txt" --cmd printf    # several programs, several commands in one boot
tools/gkrun.py examples/hello.c --shell                              # interactive: your terminal is the GeckOS console (Ctrl-C ends it)
tools/gkcc.py examples/hello.c -o build/gkdev/bin/hello              # only build (C, .s llvm-mos assembly or one .a65)
make -C examples                                                     # or with your own Makefile: PROGS = hello ... / include .../sdk/gk.mk (docs/GECKOS-SDK.md, Makefiles)
```

`gkrun` compiles the simulator once (`build/gkdev/sim`, about 15 s, `-O3`), builds GeckOS for it (`make -C os OUT=build/gkdev/os`), puts your programs on the disk (`EXTRA_DISK_FILES`), writes the memory
images (the model reads `sim_bram6502.init` and `sim_main_ram.init` when it starts, no recompilation), boots (about a minute of wall-clock time to the shell prompt `#`), types your commands and prints
what the console shows until the prompt is back. **Loading a program is slow in the simulation: about 5 s per KB of file** (lib6502 reads it byte by byte through the file system task), so a C program with
`printf` (6 KB text, 9 KB file) needs 40 s; give `--timeout` room (default 240 s per command). A program that runs for a long time is simply slow: the simulated 6502 is about 1 MHz of wall-clock speed.

## C

```c
#include <stdio.h>
#include "gk.h"                         /* GeckOS calls: gk_open, gk_close, gk_read, gk_write, gk_putc, gk_getc, gk_exit, gk_yield */

int main(int argc, char **argv) {       /* argv[0] is the program name; the return value is the exit code */
    printf("%s %d\n", "hello", argc);   /* libc of the llvm-mos SDK; the console gets CR LF for '\n' */
    return 0;
}
```

`tools/gkcc.py` compiles with `mos-common-clang -Os -mcpu=mos6502` (NMOS 6502), links `sdk/crt0.S`, `sdk/libgk.s`, `sdk/libgk.c` with the linker script `sdk/gk.ld` and turns the ELF into o65 with `tools/elf2o65.py`.
`-X=-DNAME` passes options to the compiler, `--elf` keeps the ELF (`llvm-readelf`, `llvm-objdump -d`, `llvm-nm`).

How it fits together:
- lib6502 starts the program at the **first byte of its text** with A/Y pointing at the argument block (`name\0arg1\0arg2\0\0`): `crt0` (`.init.000`, linked first) sets the soft stack of llvm-mos (rc0/rc1, 1 KB in the bss),
  clears the bss (the loader does not), and `__gk_crt` builds `argv` and calls `main`. A return ends the program through `term`.
- lib6502 is reached through its jump table, `LIB6502 + offset` (`include/lib6502.i65`); in the o65 file that is an **undefined reference** (`LIB6502`) that the loader binds, `libgk.s` has the calls.
  Results of the `gk_*` functions are `int`: `>= 0` is the value, `< 0` the GeckOS error code (`GK_E_*`, `include/kdefs.i65`).
- The **zero page** is relocated like a segment: the 32 imaginary registers of llvm-mos (`rc0`-`rc31`) are the zero segment; only as many bytes as the program uses are requested (an `elf2o65` message tells it).
  `jmp (rcN)` and other 16-bit uses of those addresses are relocated as well (without that, `switch` jump tables in printf jumped through the wrong pointer).
- Limits: initialized zero-page data (`__attribute__((section(".zp.data")))`) is refused at link time (the zero segment has no contents in o65); 16-bit code only; no floating point printf; `malloc` and the heap are not set up.
- llvm-mos passes **integers in A/X and pointers in the zero page pairs rc2/rc3, rc4/rc5 ...**: write assembly that is called from C accordingly (see `sdk/libgk.s`).

## Assembly (xa65)

`tools/gkcc.py prog.a65 -o out` runs `xa -R -LLIB6502` with the GeckOS `include` directory: `#include "lib6502.i65"` gives `fopen`, `fputc` ... (`jsr fputc`, X = stream, A = byte, C = block; see `third_party/GeckOS-V2/doc/lib6502/`).
`main .( ... .)` is the entry, A/Y the argument block, `rts` ends the program. `examples/hellos.a65` is the smallest example; the stock programs in `third_party/GeckOS-V2/apps/` are the best manual.
llvm-mos assembly (`.s`, with `sdk/gk.ld`) works too and can be mixed with C.

## On the hardware

The same o65 files run on the Versa and the Colorlight i9: `make -C os OUT=... CSR_CSV=build/<soc>/csr.csv EXTRA_DISK_FILES="your programs"` makes the disk image with them, which is loaded like the stock disk
(os/README.md, `tools/flash_image.py` for the flash, the TFTP netboot of the boot firmware). `make -C os ... LX_NATIVE=1` puts the native assembler and linker on the disk too: `gkpp`, `gkasm`, `gkld` and the include files `lib6502.i65`, `kdefs.i65`, `inet.i65` (docs/PLAN-native-asm.md; llvm-mos needed, 130 KB of the 360 KB; the flash image of that disk is 616 KB). Floppy disks: drive `d:` reads FAT12 PC disks (HD and DD), and the BIOS can boot from one (docs/FLOPPY.md).

## Debugging

- `--trace-adr 0xADDR` (gkrun) logs every access to a CPU address in a separate, noisier simulator build; `sim/sim_geckos.py --trace` and `tools/symtrace.py` are the older tools. Remember the library's jump table is at `LIB6502` (printed
  by the OS build, 0xE179 now), a `jsr` there is a system call.
- A program that "hangs" in the simulation is usually still being loaded: wait longer before suspecting it.
- `gk_trace(c)` (`-X=-DGK_DEBUG` for the start-up letters) writes straight to the console UART; it only works if the task can reach the I/O page, which it cannot on this system (the call hangs): do not rely on it.

## Tests

`tests/test_elf2o65.py` (converter against xa's relocation tables, zero-page forms), `tests/test_gkdev.py` (builds the examples; with `RUN_SIM=1` boots them in the simulator, about 5 minutes).
