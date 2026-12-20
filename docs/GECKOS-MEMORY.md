# GeckOS process memory layout (LiteX port, 6502 + MMU)

How a GeckOS task sees memory on this port and where every byte comes from: the physical map, the block allocator, the per-task address map, what lives in a task's first 4 KB, how the loader places a program, and the limits that follow.
Written from the sources (GeckOS V2 `kernel/`, `arch/csa65/kernel/kenv.a65`, `lib6502/`, our `os/arch/litex/`) and checked on the running Colorlight i9 (2026-12-01). Every statement carries a tag:

- **[src]** read in the source (file named), not run;
- **[board]** observed on the i9: MMU dumps (`gk.py cpu mmu`), physical memory reads, the allocator's bitmaps, test programs of known size;
- **[open]** not verified.

Numbers are for the i9 build (`os_i9br`: `LX_MAIN_RAM_BLOCKS=64`, 360 KB disk image, floppy reader); `os/Makefile` computes the same layout for other builds.

## 1 The MMU and the block size

The 6502 sees 64 KB, split into **sixteen 4 KB blocks** (`BLKSIZ = $1000`). The MMU (`gateware/mmu.py`, register compatible with the CS/A65 MMU) has 16 byte-wide registers at `$EFF0-$EFFF`, one per CPU block; each holds the number of one of **256 physical 4 KB blocks (1 MB)**. A write takes effect at once; at reset the map is the identity. **[src]** `os/arch/litex/litex.i65`

Everything below is about these 4 KB blocks. A *page* in kernel and library code is 256 bytes (the 6502 page); `SBRK` takes pages and hands out blocks.

## 2 Physical memory (1 MB)

| Blocks | Physical | What | Evidence |
|---|---|---|---|
| `$00` | `$00000` | BRAM block 0: the **system page**, the kernel's own zero page, stack and data (section 5) | [src] `SYSPAGE`, `kenv.a65` |
| `$01-$07` | `$01000-$07FFF` | BRAM handed to the block allocator after a RAM test (`startmem`): the fast task memory. **All seven are in use at the prompt** (by the system tasks, presumably: the bitmap does not say by whom) | [board] allocator bitmap |
| `$08-$0F` | `$08000-$0FFFF` | BRAM, the OS image: `lxrom` (devices, system tasks) from `$8000`, `lxlib` (lib6502) from `$C800`, `lxkernel` from `$E200`; the BIOS copies them from the flash | [board] BIOS log |
| `$10-$4F` | `$10000-$4FFFF` | main RAM (SDRAM), 64 blocks = 256 KB, pool 1 (`LX_MAIN_RAM_BLOCKS`) | [board] bitmap |
| `$50-$A9` | `$50000-$A9FFF` | the **RAM disk** (FAT image, `LX_DISK_BLOCK = $50`, 360 KB = 90 blocks), not managed by the allocator | [board] `gk.py fs --src ram ls` |
| `$AA-$EA` | `$AA000-$EAFFF` | main RAM above the disk, 65 blocks = 260 KB, pool 2 (`LX_RAM2_FIRST`) | [board] bitmap |
| `$EB-$ED` | `$EB000-$EDFFF` | floppy track cache (the drive's DMA target, not allocated) | [src] `LX_FLOPPY_BLOCK` |
| `$EE-$EF` | | Ethernet MAC SRAM | [src] `os/Makefile` |
| `$F0-$FF` | `$F0000-$FFFFF` | SPI flash window (read only) | [src] `litex.i65` |

The SDRAM is 8 MB; the 8-bit block numbers reach only its first 1 MB. **[src]** BRAM is much faster than SDRAM for the soft 6502 (3 against about 15 system clocks per bus cycle since the BRAM fast path, 7 against 14 before; `docs/measurements.md`).

## 3 The block allocator

The kernel keeps two 256-bit bitmaps in its zero page (`MEMVAL` at `$0C`, `MEMFRE` at `$2C`, 32 bytes each): which blocks exist and which are free. `startmem` registers the blocks of section 2 with `ENMEM` during boot; `getmem` hands out one block, `fremem` takes it back. **[src]** `kenv.a65`, `os/arch/litex/kernel/kinit.a65`

- **Registered: 136 blocks (544 KB)** = `$01-$07` + `$10-$4F` + `$AA-$EA`. At the shell prompt **125 are free**: 11 blocks = 44 KB are in use by the system (the 7 BRAM blocks and `$18-$1B`; `init`, `fsdev`, `fsfat` and `lsh` are what runs, but which block belongs to which is not recorded in the bitmap). **[board]** (read from the bitmaps with the CPU halted)
- `getmem` scans the bitmap from block 0 up and, in the first byte that has a free block, takes the **highest-numbered** free block of that byte. **[src]** On the board a program started at the prompt received `$17, $16, $15, $14, $13, $12, $11, $10` and then, because `$18-$1B` were taken, `$1F, $1E, $1D, $1C`. **[board]**
- The physical blocks of one task are therefore **neither contiguous nor in order**; the MMU makes them one run in the task's address space. When the task ends its blocks go back to the pool.
- Because all BRAM is in use at the prompt, **user programs run from SDRAM** (the slow path).
- Nothing limits how many blocks a task may take except the size of its address map (section 4).

## 4 The environment of a task: the address map

Every task has an **environment** (`envTab` entry, 14 bytes). Tasks of one process share it; **a program started from the shell gets a fresh one**. **[src]** `kenv.a65`

```
TE_NTASKS  0     number of tasks using the environment
TE_MMU     1     12 bytes: physical block of CPU $0000, $1000, ... $B000
TE_RAMLEN  13    number of RAM blocks the environment owns
```

The scheduler writes the 12 bytes into the MMU registers `$EFF0-$EFFB` when it switches to a task (`memtask2`). The upper four blocks, **CPU `$C000-$FFFF`, are the same for every task**: `TE_MMU_LEN = 12` ("rest is lib, I/O, kernel"). **[src]** Complete map of a running program (`ged`, 12 blocks) **[board]**:

```
CPU          physical   what
$0000-$0FFF  $17000     block 0: zero page, stack, PCBUF, lib data, start of the heap   (section 5)
$1000-$1FFF  $16000     heap: the program starts at $05CE in the first block and continues here (section 6)
$2000-$2FFF  $15000     heap
$3000-$3FFF  $14000     heap  (inferred from the allocation order: the halted map showed the system page here, the kernel's `mempage` 3 window)
$4000-$4FFF  $13000     heap
$5000-$5FFF  $12000     heap
$6000-$6FFF  $11000     heap
$7000-$7FFF  $10000     heap
$8000-$8FFF  $1F000     heap
$9000-$9FFF  $1E000     heap
$A000-$AFFF  $1D000     heap
$B000-$BFFF  $1C000     heap (the program ends at $B8C3, 1844 free bytes follow)
$C000-$DFFF  $0C000-    lib6502 ($C800-$E1xx)
$E000-$FFFF  $0E000-    kernel ($E200-$FFFF), I/O window $E800-$EFFF (CSRs, MMU at $EFF0)
```

A smaller program has fewer blocks: `bigbss` (17 KB of bss) had CPU `$0000-$5FFF` -> `$17, $16, $15, $14, $13, $12` and **`$6000-$BFFF` -> `$0F000`** **[board]**: the entries a task does not own point to physical block `$0F` (`kgetenv` fills all 12 with `$0F`, "kernel ROM page"), which is the top BRAM block, the kernel itself. **A write beyond the task's memory writes into the kernel**; the CS/A65 had a ROM there, this port has RAM and no write protection. **[src]**

**Since 2026-12-20 those entries point to a scratch block instead** (`LX_SCRATCH_BLOCK`, `os/Makefile`: the last block of the SDRAM pool, taken from it; `$EA` on the i9; `$0F` only when the SoC has no second RAM pool). `kgetenv` and `sbrk`'s shrink path in the port's `kernel/kenv.a65` use it. A stray write now lands in a block nobody uses, the kernel stays intact; the program is still wrong, but the system survives it.

**The write trap** (gateware, `cpu_ctrl_wprot*` CSRs, `gateware/cpu_ctrl.py` `add_wprot`): `cpu_ctrl_wprot` = enable (bit 0) and a physical 4 KB block (bits 8-15); the CPU bridge drops every 6502 write into that block and counts it (`cpu_ctrl_wprot_count`, `cpu_ctrl_wprot_first`: CPU address, data, valid bit 24; writing `cpu_ctrl_wprot` clears both). Only the CPU's BRAM fast path is checked (the kernel block is BRAM); host and DMA writes pass. With the bus trace's physical address trigger (`bustrace_phys_value`/`bustrace_phys_mask`, `tools/geckos_target.py` `trace_arm(phys=..., phys_mask=...)`) the CPU halts at the first write into the block and the trace shows the instructions before it. Open: on the board `cpu_ctrl_wprot_first` read as empty once although the count was 1.

**Found with it (2026-12-20): a kernel bug, not a memory layout problem.** With 60 frame signals a second (`a:display`), xoboing wrote into the kernel block after 2 to 30 runs. The trap stopped the CPU a few instructions after a signal handler had returned into xoboing: `sigirq` (`kernel/tasks.a65`) stored the interrupted thread's Y in `TH_PAR` (where the resume loads X) and X in `TH_PAR+1`, because `pirq` pushes A, X, Y and the first pull is Y. Every signal that reached a thread preempted by an interrupt swapped its X and Y. The port carries the fixed copy `os/arch/litex/kernel/tasks.a65` until upstream PR fachat/GeckOS-V2#123 is merged; 40 runs with the trap on afterwards, no write into the kernel.

### Entering the kernel

A system call goes through `memsys`: it saves the registers, maps the system page (BRAM block 0) at CPU `$0000` so that the kernel has its own zero page, stack and data, and `memtask` puts the task's map back. While the kernel runs, the task's block 0 is reachable at **CPU `$3000`** (`mempage = 3`): the kernel saves the thread and task state there (`THREADSAVE`, `TASKSAVE`). The task's `PCBUF` is mapped to `SYSBUF = $1200` for the kernel (`MAPSYSBUF`); `FORK` and `SEND` copy between two tasks' `PCBUF` through the windows `$1200` and `$2200`. **[src]**

### How an environment is made (`FORK`)

`kgetenv(A = RAM in 256-byte units, Y = shared 256-byte units from the top)` finds a free `envTab` slot, fills the 12 entries with `$0F`, copies the shared entries from the parent (init programs get `FORK_SHARED = $80`), takes `(A + 15) / 16` blocks with `getmem` for the first entries (all or nothing) and clears the environment's `ENVSAVE`. **[src]** lib6502 forks every program with `FORK_SIZE = >Memend = $10`: **one block**. The rest is `SBRK`. **[src]** `lib6502/libexec.a65`, `os/arch/litex/lxlib.a65`

`SBRK(top, in pages)` makes the environment `ceil(top / 16)` blocks big, taking more blocks or returning some, and returns the new top. **It does not check the 12-block limit** (`sbrk` stores the new block number at `TE_MMU + RAMLEN`, which for a 13th block is the `RAMLEN` byte itself). **[src]** Nothing in the programs seen reaches that (section 8).

## 5 Block 0 of a task: `$0000-$0FFF`

| CPU | Size | What | Evidence |
|---|---|---|---|
| `$0000-$003F` | 64 B | system zero page: library and kernel scratch; `ENVSAVE $02`, `TASKSAVE $04`, `THREADSAVE $06` are the environment / task / thread pointers the kernel swaps in `setthread` | [src] `kdefs.i65`, `libdef.a65` |
| `$0040-$00FF` | 192 B | **user zero page**, handed out in units of **4 bytes** by `zalloc` (`zmem`, one owner byte per unit); a program's zero segment goes here (`zlen` of the o65 file; **`Zerostart = $40`**). A C program takes 32 bytes: the llvm-mos registers `rc0-rc31` sit at `$40-$5F`, `rc0/rc1` = the soft stack pointer | [board] |
| `$0100-$01FF` | 256 B | the 6502 stack (return addresses, interrupts); each thread's stack pointer is saved in `threadTab` (`TH_SP`, starts at `$FF`) | [src] `kenv.a65` |
| `$0200-$02FF` | 256 B | **`PCBUF`**, the send/receive buffer for `FORK`, `SEND`, `DEVCMD`, file names, `GETINFO` (here: the command line of the fork: `ged`, `c:t.txt`); also the transfer buffer of `Fread`/`Fwrite` (`GETBLK`/`PUTBLK`), so its content does not survive a file read or write | [board] |
| `$0300-$033F` | 64 B | **`zmem`**, the zero-page owner table: byte `n` = owner of zero-page bytes `4n..4n+3` (`0` free, `$FF` blocked, otherwise task id + 1). Units 0-15 (`$00-$3F`) are blocked, `ged` held units 16-23 (`$40-$5F`) as owner `$39` | [board] |
| `$0340-$03FF` | 192 B | the library's other data: loader variables (`header` at `$0348`, `memory`, `textm`, `datam`, `bssd`, `zerod` ...) | [board] `lxlib.lab` |
| `$0400-$05C5` | 446 B | **the task structure of lib6502** (`LT_SLEN`, a heap block of its own: header at `$0400`, data from `$0408`): signal handler table (12), thread count, initial stack, the file table with 16 modes + 16 read streams + 16 write streams, the current directory (64), the command line (128) and the environment list (192) | [board] heap chain, [src] `libdef.a65` |
| `$05C6-$0FFF` | 2610 B | the **rest of the first block**: a free heap chunk (`Memstart = $0400`, `Memend = $1000`); the program is placed here and extends the chunk (section 6) | [board] |

The same *addresses* in the **kernel's** view (the system page, BRAM block 0) hold the kernel's tables, a different physical block that no task sees: kernel zero-page variables `$00-$AF` (`MEMVAL $0C`, `MEMFRE $2C`, `SEMOWN`, `DZ` ...), `Xenv $0300`, `taskTab $0310`, `taskTab2 $03E2`, `threadTab $04B4`, `envTab $0535`, the streams `STRM $0613`, `DEVTAB $0691`. **[board]** `lxkernel.lab`

## 6 The heap (`libmem`) and the program

Everything a task allocates, **including the program itself**, comes from one heap that starts at `$0400` and ends at the top of the environment. **[src]** `lib6502/libmem.a65`

- The heap is a linked list of blocks with an **8-byte header**: next pointer (2), magic `$AF98` (2), length (2), owner task (1), flag (1; 0 = free). `malloc` takes the **first free block that fits**, splits it, and merges neighbours on `mfree`; lengths are multiples of 8. If nothing fits at the end of the list it asks `SBRK` for the missing pages (`LIBMEM_ALLOC_SBRK`). **[src]**
- When the program ends, everything allocated through lib6502 is freed, the zero-page units too, and the environment's blocks return to the allocator. **[src]**

**Loading an o65 program** (`lib6502/libloader.a65`): the loader makes **one `malloc` for text + data + bss together** (segments aligned as the file says), loads text and data into it and relocates. The base addresses in the o65 file are only the frame of reference of the relocation tables (our C programs are linked at `$1000`, `sdk/gk.ld`). The zero segment goes to `zalloc`. The program starts at the **first byte of the text** with the argument pointer in A/Y. **[src]**

Where the block lands follows from first-fit **[board]**:

- The free chunk behind the task structure is the **rest of the first block** (2610 bytes at `$05C6`). A program that fits into it runs at `$05CE` (`lsmem`: 1627 bytes); a bigger one is put there too, **and the block is extended** with `SBRK` (the kernel adds the 4 KB blocks behind it), so the program runs at **`$05CE`** and the hole is not lost. `ged` (43 196 bytes) occupies `$05CE-$B889`, its soft stack top is at the end. **[board]** (2026-12-05)
- **History:** until 2026-12-05 every program above 2610 bytes was put at `$1008` and the 2610 bytes stayed unused. Cause: two bugs in the upstream `lib6502/libmem.a65` (`malloc`, the path for "no block is big enough, the last one is free"): `ldy LM_FL` loads Y from zero page address 7 instead of the constant 7 (the flag test then always saw a used block and the free last block was never extended), and a `clc` before the high byte addition threw away the carry (the size asked from `SBRK` was one page too small and `malloc` asked again for ever). Both were fixed in a port copy of the file and are upstream since fachat/GeckOS-V2#113 (with realloc fixes); the copy is gone since the submodule moved to 2497d7e (2026-12-11); the kernel's `sbrk` also refuses requests above 12 blocks now (it wrote a 13th block number behind the environment's table).

## 7 Limits

- **The size of one program** (text + data + bss + soft stack) is at most **`$C000 - $05CE = 47 666` bytes**. **[board]** (2026-12-05) A program of 47 660 bytes loads and runs, one of 47 700 bytes is refused at once with `OUT OF MEMORY` (`E_NOMEM`, -4). (Before the `libmem` fixes: 45 048 bytes, from `$1008`.) The simulation's smaller RAM pool refuses earlier: the board is the reference.
- That is **all of the memory a task can have**: 48 KB (12 blocks) minus the 446 + 8 bytes of the task structure and its 8 byte header and the `$0400` start of the heap, minus whatever the program `malloc`s at run time (open files, `gk_*` buffers). A large buffer therefore belongs in the bss and counts against the same 47 KB; **there is no way to get more than 12 blocks** (`TE_MMU_LEN`) in this kernel without an mmap-style API (a per-environment pool of extra blocks and a call that maps one into a window page, the shape of the GeckOS-NG "mapped buffer").
- The **stack** is the 6502's single page (`$0100`): deep call chains do not fit; C data goes on the soft stack in the program's bss (`__gk_stack_size`, 1 KB default). **[src]**
- **Zero page**: 192 bytes for all programs of the system together are shared out of the per-task `zmem`; each task has its own page, so a C program has all but its own 32 bytes (6-8 units) free. **[src]**
- **No protection**: the 6502 can write every block in its map, and the unused entries of the 12 point at the kernel's top BRAM block (section 4). **[src]**
- **The running system uses 44 KB** of the pool at the prompt (7 BRAM blocks and `$18-$1B`). **[board]**
- To go beyond 47 KB per program the kernel API has to change: the `GeckOS-NG` buffer design (map blocks into the task on demand, zero copy between tasks) is the right shape for it.

## 8 Tools

| What | How |
|---|---|
| the active address map | `gk.py cpu halt; gk.py cpu mmu; gk.py cpu resume`: the map of whatever runs at the moment of the halt (while the kernel runs, CPU `$0000` shows the system page) |
| a physical block | `gk.py mem read phys 0x17000 4096` (CPU halted for consistency) |
| the allocator | halt, `gk.py mem read phys 0x0 192`: `MEMVAL` at `$0C`, `MEMFRE` at `$2C` |
| a task's heap | read its blocks in CPU order and follow the chain from `$0400` (next, magic `AF98`, length, owner, flag), as in this document's measurements |
| free memory of the shell's child | `lsmem` (statistics of the running `lsmem` task only: `# zp blk min max totl`; the `-` line is what is still free in its first block: 188 bytes of zero page and 975 bytes of heap); `lsmem -c` prints the chain, `-z` the zero page |
| labels | `build/os_i9br/lxkernel.lab`, `lxlib.lab` (`--labels` for `gk.py`) |

After copying a file into the RAM disk from the host, restart the kernel (`gk.py cpu reboot --no-bootrom`), see `docs/GECKOS-SDK.md`.

## 9 Open points

1. The maps and sizes of the system tasks (`init`, `fsdev`, `fsfat`, `lsh`): which ones share an environment, why `$18-$1B` are held.
2. Where exactly the kernel refuses the 13th block (`sbrk` has no check; the loader reports `E_NOMEM`).
3. What a write into the `$0F` alias does to the kernel (not tried on purpose).
4. Threads (`FORKT`): their stacks in the single stack page.
