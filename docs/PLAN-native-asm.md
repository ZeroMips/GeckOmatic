# Plan: a macro assembler and a linker that run on GeckOS

Status (2026-12-06): plan, nothing written yet. Decided with the user: the tools run **on the device itself** (a GeckOS program on the 6502), not only on the host. Related: `docs/GECKOS-DEV.md`
(how to build programs), `docs/GECKOS-SDK.md` (programming model, limits), `docs/GECKOS-MEMORY.md` (task memory), `tools/gkcc.py`, `third_party/xa65` (the host assembler used as the oracle).

## Goal
Assemble 6502 source with macros into relocatable o65 files and link several of them into a runnable GeckOS program, with tools that are themselves GeckOS programs
(`gkasm`, `gkld`). Edit (`ged`), assemble, link and run without a PC.

## What is there, and what limits the design
- **Host side:** `xa` (xa65, 8300 lines of C) writes o65; `ldo65`, `reloc65`, `file65` are in `third_party/xa65/xa`. xa has a C style preprocessor (`#define` with arguments, `#include`, `#if`,
  `#ifdef`, `#echo`) and no real macros. All of it is host only; porting it is not realistic (size, PC assumptions, 24-bit arithmetic only).
- **The sources of the port use the preprocessor a lot:** `os/` has 232 `#define`, 54 `#include`, about 70 `#if`/`#ifdef`/`#ifndef`/`#endif`, `#print`/`#echo`, and few directives (`.byt`, `.word`,
  `.text`, `.data`, `.asc`). A native tool that is "xa-compatible" must therefore include the preprocessor, not only the instruction set.
- **Program limit 47 666 bytes** (code, data, bss, soft stack; everything comes from one block, see `docs/GECKOS-SDK.md` section 9). No libc `malloc` (the lib6502 `malloc` exists, not wrapped, not verified).
  Tables are static arrays, so every table has a fixed size and an "out of memory" error with the table name.
- **No `fseek` wrapper** (lib6502 call 18 exists, one 6502 function in `sdk/libgk.s`, not verified). Two passes need a second read of every source: reopen or `fseek`.
- **Slow file I/O:** about 4.5 KB/s on the i9, 5 s/KB in the simulation. Sources are read in large `gk_read` blocks; the output is written in blocks; `#include`d files are read again in pass 2.
- **No hardware multiply, 8 bit CPU:** expression evaluation is 16 bit (xa does 24 bit: the oracle must not use values above 16 bits), inner loops (scanner, symbol lookup) stay in 8 bits.
- **Test oracle:** the host `xa` assembles the same source; for sources in the supported subset the o65 output must be **byte identical**. `third_party/xa65/xa/tests` (47 directories, each
  `tNN.a65` + `tNN.ok`) gives hundreds of small cases, `os/` and `examples/` are the large ones.

## Decisions
1. **Language and build:** C, llvm-mos, built by `tools/gkcc.py` (new source directory `native/`: `gkasm/`, `gkld/`, shared `o65.[ch]`, `sym.[ch]`). Kept portable: the same sources also build for the
   host with `cc` (`make -C native host`), so the logic is tested at PC speed first and on the 6502 second (the simulation runs at about 1 MHz).
2. **Source syntax:** the xa65 subset (see "Language" below), plus **real macros**. ca65 syntax was rejected: no oracle, and the whole `os/` tree is in xa syntax.
3. **Object format:** **o65 with undefined references and relocation tables**, exactly what `xa -c` writes. The linker reads that, the host `ldo65` can link the same files (cross test), and the final
   file is the o65 program the shell already starts. No new format.
4. **Passes:** preprocess while reading (one scanner over a stack of open files); pass 1 builds the symbol table and sizes, pass 2 emits code and relocations. Sources are read twice, not stored.
5. **Macros are stored as text** (one pool, fixed size), expanded by re-scanning with the parameters substituted. Nothing else is kept.

## Language (first version)
- **Instructions:** NMOS 6502 (no 65C02; the port is NMOS), all addressing modes, xa's forced zero page/absolute forms [VERIFY the exact syntax against `third_party/xa65/xa/src/xaa.c` when step 2 starts].
- **Segments:** `.text`, `.data`, `.bss`, `.zero`; `*=` only inside the supported forms. Scopes `.(` `.)`. Labels, local labels in scopes, `.byt`, `.word`, `.asc`, `.dsb`, `.fopt` as far as `os/` uses them.
- **Preprocessor:** `#include` (search path `-I`), `#define` with and without arguments, `#undef`, `#if`/`#ifdef`/`#ifndef`/`#else`/`#endif`, `#echo`/`#print`, `#error`, comments `;` and `/* */`.
- **New: macros.**
  ```
  .macro NAME p1, p2        ; parameters by name; \1 \2 by position also work
          lda p1
          sta p2
  .endmacro
  NAME src, dst             ; call: the name in the opcode column, arguments separated by commas
  ```
  `\@` in a label is replaced by the expansion counter (`loop\@`), so every expansion has its own labels; `.macro` bodies may call other macros (depth limit 8, error beyond); `.exitm`
  leaves an expansion; argument count is checked. Names are case sensitive like xa labels. [VERIFY: macro names must not collide with mnemonics or directives: error.]
- **Expressions:** `+ - * / & | ^ << >> < >` (low/high byte), comparison and `&&`/`||` as xa has them, 16 bit; symbols, `*` as the program counter; **no** floating point.
- **Imports and exports:** xa knows `.import`/`.importzp` (and `.proc`/`.endproc`, `.zeropage`); how it marks exported labels in `-c` mode is [VERIFY] in `xat.c`/`xao.c` before step 2. `gkasm` takes over exactly that, nothing of its own.
- **Not in the first version:** conditional macros, `.rept`.
- **Errors:** `file:line: message`, a count at the end, exit code 1; the listing option is a later item.

## The linker (`gkld`)
Input: any number of o65 files made by `gkasm` or `xa -c`. It merges the segments in command line order, resolves the undefined references against the exported globals, applies and rewrites the
relocation tables (segment-relative references stay relocatable), and writes one o65 file; the import of `LIB6502` is kept (the loader resolves it). Options the first version has: `-o`, `-U`
(accept `LIB6502` and others), `-v` (map), `-G` (no globals in the output) and library directories for `-l` (an archive of o65 files is a later item; a directory of o65 files is enough at the start).
Semantics are those of `ldo65` where the two overlap: cross test against it.

## Memory and speed budget (to measure, not to guess)
| Table | First size | Notes |
|---|---|---|
| symbol table | 600 symbols, hashed, names interned in a 6 KB pool | `os/` kernel needs more than that: the native tool is not meant for it; limits are `#define`s |
| macro pool | 4 KB | text of all macros |
| `#define` pool | 3 KB | `os/` needs about 232 defines |
| relocation list | in the output file: written as it is found, patched to the header in a second write | avoids a table in RAM |
| code buffer | 2 KB blocks, written through `gk_write` | |
| source buffers | 3 files open at once, 512 byte buffer each | include depth 3 |

Target: assemble `examples/hellos.a65` natively in the simulation within a few minutes of wall clock; measure bytes/s on the i9 and write them into `docs/measurements.md`.

## Steps
Every step is a commit with tests; host build first, then the GeckOS build, then the simulation (`RUN_SIM=1`).

1. **Scanner and expressions (host).** Tokens, `#define`/`#include`/`#if`, expression evaluator, tests against hand-written cases.
2. **Assembler core without macros (host).** Instruction table, addressing modes, segments, labels, scopes, o65 writer with relocation tables. Test: `native/tests/test_oracle.py` runs `xa -c` and
   `gkasm` on every case of `third_party/xa65/xa/tests` that stays inside the supported subset (the ones outside are listed with the reason, in `native/tests/SKIPPED`), on `examples/*.a65`, and compares the bytes.
3. **Macros (host).** The directive set above; tests with the expansion compared to the same program written out by hand (assembled with `xa`: byte identical).
4. **Linker (host).** `gkld` on o65 files from `xa -c` and `gkasm`; the output compared with `ldo65` for the same input and addresses; a program made of two `.a65` files runs in the simulation.
5. **GeckOS build.** `tools/gkcc.py` builds both tools; `fseek`/`malloc` wrappers in `sdk/` only if they are needed (reopen first); size check against the 47 666 bytes.
6. **Simulation tests.** `tests/test_gkdev.py`: boot, `gkasm hello.a65`, `gkld`, run the result, compare with the host build (`RUN_SIM=1`).
7. **Board.** The user runs the hardware steps (i9: copy the tools into the disk image, see `docs/GECKOS-DEV.md`), speed numbers into `docs/measurements.md`.
8. **Documentation.** A section in `docs/GECKOS-DEV.md` and `docs/GECKOS-SDK.md` (language, macros, limits, error messages), `CLAUDE.md` layout entry.

## Open questions
- How much of `os/` should assemble natively? Proposed: not the kernel (symbol and define count), but the example programs, the SDK assembly and user programs of a few KB; stated in the docs, the
  oracle list shows where the line is.
- Archives (`ar`-like) for libraries: needed only when there is a library that is bigger than a handful of files. Not planned.
- 65C02 and the W65C02S later: the instruction table is data, a CMOS table is a later switch.
- `.macro` with default arguments and `.if` inside a macro on the argument count: after the first version, if a program needs it.
