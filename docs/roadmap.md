# NOVA — Roadmap

Status marks: ✅ done (cites committed evidence under `docs/logs/`) · 🔨 in progress · ⏳ planned
Evidence set: `docs/logs/w1-check-pass.txt` (full 6-stage gate),
`docs/logs/w1-qemu-typing.log` (BIOS boot + interactive shell session),
`docs/logs/w1-font-mutation.log` (deliberate glyph corruption caught by the runtime check),
`docs/logs/w2-fuzz-10k.log` (10,000-iteration verifier fuzz: 0 false passes, 0 crashes —
**void**, see K1.5 below; the valid rerun is `docs/logs/w2r-fuzz-10k.log`),
`docs/logs/w2-detection-demo.log` (the pre-W2 layout defect, reintroduced and caught),
`docs/logs/w2-check-full.log` (full 8-stage gate).
R3 audit 2026-10-11: every ✅ below was checked against its log; per-claim findings are in
`docs/logs/status-audit-2026-10-11.log`.
Ladders: **K** = Nucleus kernel · **E** = NovaEyes/NovaCore AI core · **M** = owner-facing
milestones (what you can hold and use). K and E are how we get there; M is the product.

## Track A — Nucleus kernel (`kernel/`)

- ✅ **K1 — It boots.** Limine v12.9.0 (UEFI+BIOS) loads a Rust `no_std` ELF at the canonical
  higher-half base; boot report on serial (`COM1`, ends in `NOVA_BOOT_OK`); NOVA logo drawn to
  the framebuffer with the embedded 8×8 font; clean CI exit under QEMU (`isa-debug-exit`, 33).
  Evidence: `docs/logs/w1-check-pass.txt` (both firmware paths, regular + selftest).
- ✅ **K1.5 — The pendrive.** `build/nova.hdd`: GPT + FAT16 ESP + BIOS-boot partition, built by
  a pure-Python tool (`tools/make-esp.py`), verified structurally by `tools/verify-disk.py`
  (49 checks, GPT layer rewritten from UEFI 2.10 §5.2–§5.3 with the section cited per check —
  including `LastUsableLBA < backup-entries LBA`, the exact check that was missing when the
  layout was wrong), byte-exact file round-trip, BIOS stages installed by `limine bios-install`.
  Boots SeaBIOS and UEFI from one image. `make disk` / `make check`.
  Evidence: `docs/logs/w2-check-full.log` stages 3–5; fuzz after the W2-R repair in
  `docs/logs/w2r-fuzz-10k.log` (10,000 single-byte mutations, clean-baseline gate:
  302 detected, 9,698 legitimate passes — 9,453 in no-invariant space, 245 in
  presence-only regions — 0 exact-invariant false passes, 0 crashes, 54/54 map-sanity).
  The pre-W2-R `docs/logs/w2-fuzz-10k.log` is void: its 10,000/10,000 was an artifact
  (the verifier crashed on the unmutated image; `docs/logs/w2r-fuzz-10k-defects.log`),
  and the honest rerun exposed two real coverage-map defects that W2-R fixed.
  The old defect proven detectable in `docs/logs/w2-detection-demo.log`.
  External oracles (`sgdisk --verify`, `fsck.fat -n`, `mdir` listing vs build inputs)
  run as check stage 7 — skipped loudly on machines without them (the final verdict
  line then counts the skips); they run for real in CI, which installs
  gdisk/dosfstools/mtools. First fully green run: Actions run 36001422533,
  all oracle checks ok — `docs/logs/ci1-run-36001422533-green-stage7-8.log`.
  The oracles found two real builder defects on their first CI execution
  (dot entries written as eleven spaces; boot-sector volume label without a
  matching root entry), both fixed in CI-1.
- ✅ **K2 — Console.** PS/2 keyboard polling (ports 0x60/0x64) with correct controller
  translation handling (the double-translation bug found and fixed via a QEMU monitor probe),
  scancode set 1 → ASCII with Shift/CapsLock, 95-glyph font verified byte-for-byte against
  the reference by `tests/test_font_ref.py` (host) plus a structural runtime check that was
  proven to fire by deliberately corrupting a glyph (`docs/logs/w1-font-mutation.log`),
  format-correct 16/24/32-bpp framebuffer writes, text console with scrolling + serial mirror,
  tiny shell (`help`, `clear`, `mem`, `ver`, `reboot`, `halt`). Interactive typing verified in
  QEMU via monitor `sendkey` (`docs/logs/w1-qemu-typing.log`). CI selftest image (`novatest`
  cmdline → clean exit 33) plus regular-image prompt check.
  **Exception gate (the K2 work-order gate): MET with one documented environment skip.**
  All 32 exception vectors have live gates. 11 are fired NATIVELY (12 with #XM on hardware/KVM) — the CPU raises them —
  and asserted against pre-written predictions including exact error codes and CR2:
  #DE(0) div-by-zero, #DB(1) single-step, #BP(3) int3, #UD(6) ud2, #NM(7) TS-set x87,
  #DF(8) with code 0 (contributory fault during contributory delivery, on IST1),
  #NP(11) with error code 0x28 (not-present data descriptor),
  #SS(12) with code 0 (non-canonical RBP-relative memory reference),
  #GP(13) with code 0x30 (beyond-limit selector), #PF(14) with code 0 and CR2 = the probe address, #MF(16)
  0/0 with CW.IM unmasked (delivered on `wait`). The remaining 20 vectors (including
  #MC/#AC and the reserved vectors, which have no VM-raisable condition) are
  exercised through their real gate entry via a dispatcher that synthesizes the SDM
  Vol. 3 §6.14.2 `int n` frame — asserted gate reachability, honestly NOT claimed as
  CPU-generated faults. The #XM(19) trigger (`divps` 0/0, MXCSR.IM unmasked) is correct
  per SDM Vol. 1 §10.5.3, but QEMU TCG does not deliver unmasked SSE exceptions
  (qemu-project/qemu#215): under QEMU it is recorded as a loud SKIP and counted, never
  as a pass; it fires on KVM/real hardware. Result: 50 checks passed, 0 failed, 1 skip,
  exit 33, on SeaBIOS (`docs/logs/k2-exception-gate-qemu-selftest.log`; the run called OVMF there
  was SeaBIOS too, and the first one under OVMF is in `docs/logs/uefi-boots.log`).
  The suite was proven able to fail: flipping the #GP prediction to 0 produced
  `NOVA_SELFTEST_FAILED` and exit 35 (`docs/logs/k2-exception-gate-mutation-proof.log`).
  The gate work also closed real kernel gaps: a GDT/TSS now exists (IST1→#DF, IST2→#MC),
  and CR0.MP/NE/EM plus CR4.OSFXSR/OSXMMEXCPT are set at boot — Limine leaves them
  clear, so SSE instructions raised #UD before this work.
  Note: `qemu_exit` remains compiled into the binary but is reachable only when the
  bootloader passes the `novatest` command line (`main.rs`), so real-hardware boots idle at
  the shell instead of exiting; a cargo-feature gate is planned with the K2 exception-test
  work.
  **R3 audit 2026-10-11:** the font runtime check prints its problem count but never
  fails the selftest. In `docs/logs/w1-font-mutation.log`, line 12 reports
  `2 GLYPH TABLE PROBLEMS` and line 32 still prints `NOVA_SELFTEST_OK`;
  `font::check_state()` (`kernel/src/font.rs:97`) has no caller. So "caught" above means
  "printed", not "failed the gate". The exception-gate log is one serial capture with no
  firmware name and no exit code; both firmware paths pass the selftest in CI run
  37944150122 (`docs/logs/ci-37944150122-full.log` lines 478 and 487).
  **Fixed 2026-10-12 by R7:** under `novatest`, a font problem now fails the selftest
  (exit 35). With glyph 'A' zeroed, both firmwares print `NOVA_SELFTEST_FAILED: 2
  font-table problems` and exit 35 (`docs/logs/r7-font-mutation.log`); the clean table
  exits 33 with `NOVA_SELFTEST_OK` (`docs/logs/r7-font-clean.log`).
- ✅ **K3 — Memory + files (slice 1 landed: allocator, paging, heap).** A physical frame
  allocator chains every `LIMINE_MEMMAP_USABLE` frame from the Limine map (129,621 frames
  under QEMU; the 4 MiB boot stack sits in a bootloader-reclaimable region, so the probe
  checks prove it is never handed out). The kernel builds its own 4-level page tables while
  Limine's are live, inheriting every present PML4 entry by reference (framebuffer, direct
  map, and kernel mapping survive the CR3 switch), puts its mappings under the highest free
  PML4 slot, and switches CR3 to them at boot. A boundary-tag kernel heap owns a 32 MiB
  window backed by contiguous 2 MiB runs (`alloc_run_2m`) mapped with PD-level PS=1 leaves.
  A memory selftest gate runs in five phases around the CR3 switch — allocator
  vs the memory map, software walks pre-switch, heap invariants re-derived from raw window
  bytes, CPU-visible round-trips post-switch, then stack guard pages — and exits 33 together
  with the exception gate in one boot (`docs/logs/k3a-exception-and-memory-gate.log`),
  27-pass/1-fail with exit 35 when an expectation is mutated
  (`docs/logs/k3a-memory-gate-mutation-proof.log`). The cross-check oracle caught a real
  defect: the walk's 2 MiB base mask was one hex digit short, which only showed because the
  CPU's writes and the software walk disagreed.
- ✅ **K3 — Memory + files (slice 2 landed: boot-stack guard pages).** The page below the
  boot stack is mapped not-present on every boot (copy-then-edit machinery in `paging.rs`:
  the owning PDPT/PD/PT is privatized verbatim, 1 GiB / 2 MiB leaves are split, the edit is
  software-verified against pre-edit translations, and the TLB is flushed with a PGE-aware
  full reload — Limine's tables are never written). #PF is routed to IST3, so the first
  IST-consuming delivery in this kernel's history is exercised by fire: arming it exposed
  two latent K2 bugs — the TSS descriptor dropped `base[31:24]` and the TSS struct's layout
  put every IST field 4 bytes off the CPU's fixed offsets — both fixed with a compile-time
  size assertion and a descriptor readback. Under `novatest`, phase 5 overflows the real
  stack deliberately: the #PF arrives with `cr2 == guard + 0xFF8` and error code `0x2`
  (not-present write), the last legal store lands at the stack's last legal address, and the
  physical page below the guard is byte-identical to a pre-probe copy. Evidence:
  `docs/logs/k3b-selftest.log` (exit 33; mem gate 36 passed / 0 failed),
  `docs/logs/k3b-guard-mutation-proof.log` (mutated cr2 expectation → exit 35, 35/36).
  Still open for the K3 gate: read-only FAT32 verified byte-identically to `mdir` over a
  generated corpus, CMOS RTC.
- ✅ **K3 — Memory + files (slice 3 landed: read-only FAT32 + mdir-format corpus).** A
  deterministic stdlib-only generator (`tools/gen-fat32-corpus.py`, spec-cited, sha256-stamped)
  builds a 2 MiB FAT32 image (1014 clusters, fixed 2026-09-01 12:34:56 stamp) covering 15
  directory-layout cases — volume label, plain 8.3, lowercase and mixed-case LFN, 2- and 3-slot
  LFN, RO|HIDDEN, unicode names, nested directories, an empty dir, and a 64-LFN-entry directory —
  with per-case expectations in `tools/fat32-corpus-manifest.json`. The image rides into the
  kernel as a Limine module (`module_path: boot(1):/fat32-corpus.img`, 4 KiB-aligned per
  PROTOCOL.md "Module Feature"), where a read-only driver (`kernel/src/fat.rs`: BPB validation,
  cluster-chain walk with a step budget, LFN reconstruction with checksum validation and UTF-8
  surrogate rejection, and an exact `mdir`-format port from the vendored mtools `dir.c`/`config.c`
  defaults — 24-hour clock, `am_pm = ' '`) passes a 22-check fat gate
  (`kernel/src/fatselftest.rs`). Layered oracles: `tools/verify-fat32.py` re-derives the
  filesystem from the FAT32 spec independently of both the generator and the driver and renders
  the same FATLIST blocks — the kernel's serial output and the checker agree byte-for-byte
  (3 dirs, 16 file lines, including the trailing am_pm space). Mutation proof: cutting the chain
  walk after the first cluster fails the gate 20/22 with exit 35
  (`docs/logs/k3c-chain-mutation-proof.log`). The 9-stage `scripts/check.sh` regenerates the
  corpus and `cmp`s it byte-identical, then runs `fsck.fat -n` and the real `mdir` against the
  kernel's listing — both oracles run only in CI; without mtools locally they SKIP loudly.
  Evidence: `docs/logs/k3c-fat-selftest.log` (exit 33; fat gate 22 passed / 0 failed),
  `docs/logs/k3c-verify-fat32.log`, `docs/logs/k3c-check-full.log`.
  Still open for the K3 gate: CMOS RTC.
  **R3 audit 2026-10-11:** this ✅ was unsupported when it was written. The cited
  `docs/logs/k3c-check-full.log` skipped mdir (line 370) and ends `check: FAILURES`
  (line 373), and CI printed `mdir-vs-kernel: DIFFER` until R2. Several details above
  describe the pre-R2 code and are wrong: a 1014-cluster image is FAT12 by cluster count,
  not FAT32; the driver did not validate the LFN checksum against the short name until
  4b1ebb2; the listing was not an exact `dir.c` port (the layout was copied from real mdir
  output in 5dcfd88). Today the corpus is 66,000 clusters (34,336,768 bytes) and the ✅
  rests on CI run 37944150122 stage 9: `fsck.fat exit 0`, `mdir-vs-kernel: IDENTICAL`
  over 20 listing lines in 3 directories, and `SABOTAGE GATE PASS`
  (`docs/logs/ci-37944150122-stage9.log`).
  **2026-12-27, damaged and unusual volumes:** a sector that cannot be read is an error and no longer
  zeros; directory loops end after 65,536 entries; empty files, names of 255 characters, characters
  outside the BMP (emoji) and ".." up to the root work; reserved FAT bits are ignored; a listing that
  does not fit is an error, not a halt (`docs/logs/k3e-fat-damaged-volumes.log`).
  **Same day:** a memory frame freed twice is refused, and so is a signed manifest that is not for
  `novad` alone (`docs/logs/k4e-parser-findings.log`).
- ✅ **K3 — Memory + files (slice 4 landed: CMOS RTC — K3 gate complete).** A driver
  (`kernel/src/rtc.rs`, ports 0x70/0x71) reads the MC146818-compatible clock UIP-safely with a
  bounded wait, re-reads until the ticking registers stabilise, and decodes BCD-vs-binary,
  12h-vs-24h and the century register from the chip's own Register B / status D at runtime
  (ACPI 0x32 when plausible, documented 2000+yy fallback when not — printed either way).
  The gate (`kernel/src/rtcselftest.rs`, 6 checks) compares the decoder against hand-written
  golden tables (19-row hour table from the Register B rules; BCD round-trip against an
  independent in-file encoder; epoch + weekday anchors including the INT32_MAX boundary day
  2038-01-19), checks live ranges, cross-checks the chip's weekday register (1=Sunday) against
  Hinnant's days_from_civil, and validates the RFC-3339-style evidence rendering; the
  update-cycle format invariant is skipped loudly when UIE is off. The strongest oracle is
  external: the gate prints `RTC_READ UTC <epoch>` and `kernel/scripts/test-rtc.sh` (check
  stage 10) brackets it between host-UTC samples around the QEMU run (`-rtc base=utc`, ±120 s
  tolerance) — guest within +5…+7 s of the host on every run. Three mutation proofs:
  a wrong hand-table value → exit 35, 1/6 (`docs/logs/k3d-mutation-hourtable.log`); a BCD
  decode corrupted to `v & 0x0E` → exit 35, 3/6 with the weekday cross-check firing
  (`docs/logs/k3d-mutation-bcd.log`); an epoch bug (hour × 60) that leaves all six in-kernel
  checks green and is caught ONLY by the bracket — OUT OF BRACKET by −31855 s
  (`docs/logs/k3d-mutation-epoch.log`), which is the layering working as designed. The
  failing runs also exposed and fixed five defects in the gate's own hand data (two wrong
  12h-binary table rows, a 1=Sunday mapping error, a days-vs-epoch comparison bug, a
  self-contradictory render predicate). Evidence: `docs/logs/k3d-selftest.log` (exit 33;
  rtc gate 6 passed / 0 failed), `docs/logs/k3d-rtc-bracket.log`,
  `docs/logs/k3d-check-full.log` (10 stages). Nothing remains open for the K3 gate.
  **R3 audit 2026-10-11:** `docs/logs/k3d-check-full.log` ends `check: FAILURES` (line
  390). Its stage 4 host tests failed (line 264, `FAILED (failures=3, errors=12)`: the
  trust tests lacked the new `bootchain` manifest field). Its stage 10 did print
  `IN BRACKET` (line 388). A fully green run with stage 10 `IN BRACKET` and zero SKIP is
  CI run 37944150122 (`docs/logs/ci-37944150122-full.log` line 528).
- ⏳ **K4 — Userspace.** ELF64 loader, syscalls (`read`/`write`/`exit`/`spawn`), cooperative
  then preemptive scheduling (APIC timer), `novad` init + user shell, in-kernel package
  verifier. **First slice landed (K4a capability table):** deny-by-default capability set,
  wildcard forms unrepresentable, vocabulary in the exact `namespace:permission` grammar
  C2 signs; the K4 done-when is met — an fs:read-only subject attempting the camera is
  denied (in-kernel gate 22 checks; host oracle recomputes 80 probe lines and verifies the
  vocabulary in a real signed manifest; 4 mutation proofs in `docs/logs/k4a-cap-mutations.log`).
  Evidence: `docs/logs/k4a-check-full.log` (11 stages). Loader, processes, scheduler,
  `novad` and the in-kernel package verifier remain.
- ⏳ **K5 — Devices + native AI.** xHCI USB stack, UVC webcam class driver, Intel HDA audio
  out; port llama.cpp + Piper (C/C++ on the Nucleus libc shim + VFS) and TinyASR (Rust).
- ⏳ **K6 — NovaCore on Nucleus.** The AI brain runs on the owner's own kernel. NOVA is whole.
  **First slices (K6-8, K6-9):** unmodified static Linux programs run in ring 3: `mathd-cli` and
  all 12 of `mathd`'s test binaries, 101 of 102 tests, output and exit codes equal to the same files
  on Linux (`docs/logs/k6-8-linux-programs.log`, `docs/logs/k6-9-all-mathd-binaries.log`). The one
  left starts python (K6-12 below). **K6-10:** programs may have threads (16 at most, one
  CPU); a thread test program and the same 12 binaries on four test threads match Linux
  (`docs/logs/k6-10-threads.log`). **K6-11:** a program with the new `process:spawn` capability can
  start other programs from the boot image and talk to them through pipes; a test program matches
  Linux line by line (`docs/logs/k6-11-spawn.log`). **K6-12:** unmodified CPython 3.13.1, built static, runs from its
  own test image: a probe of its library, files, child processes and threads matches Linux line by
  line, and so does `mathd`'s 102nd test (`docs/logs/k6-12-python.log`). It is run by hand
  (`scripts/test-k6-python.sh`), not in CI. **K6-13:** NovaCore's own 38 test files run on Nucleus:
  508 of 537 tests ok, 20 skipped, 9 not ok; 536 have the same verdict as on Linux, and the one that
  differs needs a network socket, which Nucleus refuses (`docs/logs/k6-13-novacore.log`). The
  faults a review found in K6-12, two of which let a program halt the machine, are fixed
  (`docs/logs/k6-13-review-fixes.log`). Also by
  hand (`scripts/test-k6-novacore.sh`). **K6-14:** process
  groups and sessions, so that a hung model runner and all it started can be stopped
  (`docs/logs/k6-14-groups.log`; NovaCore's tests then numbered 566, 565 as on Linux). **K6-15:**
  llama.cpp runs on Nucleus: the same static `llama-completion` writes the same text as on Linux in
  12 of 12 runs, also where a JSON schema limits it, and NovaCore uses it to turn typed words into an
  action that runs after a yes (`docs/logs/k6-15-llama.log`; by hand, `scripts/test-k6-llama.sh`).
  The test model is a small one with random weights (a trained one: K6-19). NovaCore's
  tests now number 569, 568 as on Linux. **K6-16:** a program that copied backwards at the wrong moment could damage another one's
  memory, and any program could stop the machine with 3 bytes; both fixed, with a test for each way
  into the kernel (`docs/logs/k6-16-direction-flag.log`). **K6-17:** programs read the files of a
  FAT32 pendrive below `/disk`, read-only, with the same bytes, listings and errors as on Linux, and
  llama.cpp loads its small test model from there (`docs/logs/k6-17-disk.log`; by hand,
  `scripts/test-k6-disk.sh`). So a model no longer has to be part of the boot image; no real pendrive
  has been read. **K6-18:** programs may use AVX where the processor has it, and each thread keeps its
  registers (`docs/logs/k6-18-avx.log`; check 8 tests it on every push). **K6-19:** a trained language
  model, SmolLM2-135M, runs on Nucleus from a pendrive image and gives the same answers as on Linux,
  in QEMU (`docs/logs/k6-19-real-model.log`; by hand, `scripts/test-k6-model.sh`). It is too small to
  be of use to NovaCore. **K6-20:** only a program's code can run, not its data, stack or heap, and
  where the processor can enforce it, the kernel can neither run a program's memory nor touch it by
  the program's own address (`docs/logs/k6-20-memory-rights.log`; check 8 tests it on every push).
  **K6-21:** speech to text: TinyASR reads the speech model and a recording from a pendrive image and
  writes the same text as on Linux, and NovaCore sets a timer from a spoken command and a spoken yes,
  in QEMU (`docs/logs/k6-21-voice.log`; by hand, `scripts/test-k6-voice.sh`). The sound comes from a
  file: Nucleus has no microphone driver (K5).
  K6's own gate, the full suite, is open.

## Track B — NovaEyes → NovaCore AI core (`eyes/` → `novacore/`)

- ⏳ **E0 — Eyes open.** Camera → YuNet face detection → HSEmotion 8-emotion classification →
  time-aware spoken greeting (Piper) → local text journal. Tier-aware performance. Frames
  never touch disk.
- ⏳ **E1 — Ears + brain.** Wake word, TinyASR STT, Qwen-class Q4 model via llama.cpp,
  tool-calling planner bound to the skill library.
- ⏳ **E2 — Shuttle.** ed25519-signed pendrive packages + the demand list (see plan-v2);
  packer runs on any net machine the owner controls, verifier runs locally.
- ⏳ **E3 — Thrift.** Resource governor: battery/thermal awareness, model cascade, idle-time
  deferral of heavy work (indexing, transcription).
- ⏳ **E4 — Case memory + Metamorph.** Solved-problem replay (semantic cache); nightly
  reflection proposing prompt/skill/schedule improvements, sandboxed, git-versioned rollback.
- ⏳ **E5 — Shell.** Voice-first simple GUI: status orb, emotion readout, clock, notifications,
  privacy shutter tile. Simple enough for a beginner, loved by a student.

## Track M — Owner milestones

- 🔨 **M0 — The stick exists.** **Unticked by the R3 audit 2026-10-11.** W3
  (`docs/work-orders.md`) says M0 is not ✅ until the hardware matrix exists and every row
  passes; rows 3–5 of `docs/hardware-matrix.md` (real machines) are UNTESTED, and this
  entry cited no log. The QEMU parts are backed by `docs/logs/ci-37944150122-full.log`
  (stage 5: 52 checks, line 356; stage 8: SeaBIOS boot, line 461) and, for UEFI,
  `docs/logs/uefi-boots.log`.
  `nova.hdd` builds, verifies, boots (QEMU-verified BIOS+UEFI);
  write with Rufus/`dd` to any 64 MB+ pendrive (untested on real hardware). Boot-chain trust pins
  (`tools/manifest/bootchain.sha256`, `scripts/trust.sh`) hash every third-party binary that
  enters the image; Limine itself verifies the kernel: `scripts/build-disk.sh` substitutes a
  real 128-hex-char blake2b-512 digest of the kernel ELF into the config's `path:` line (no
  algorithm prefix — vendored `uri.c` panics otherwise), and `verify-disk.py` section 7
  re-derives the digest with hashlib and cross-checks it against the embedded config. Stage 5
  grew from 50 to 52 checks; the config oracle compares against the builder's substituted
  sidecar (`build/limine.conf.<image>`), never the raw `kernel/limine.conf`.
  `scripts/check.sh` runs trust → build → images → host tests → structural verify → QEMU
  boot tests, and `.github/workflows/check.yml` runs it all on every push.
- ⏳ **M1 — Daily driver.** Minimal-Linux image (Buildroot): boots real laptops to the NOVA
  shell with NovaEyes running; camera, mic, audio, keyboard all live. ~300 MB, no daemons.
- ⏳ **M2 — Study pipeline.** maths-pack indexing (PDF + video + handwriting), study_session
  skill, quizzes, charts, case memory.
- ⏳ **M3 — Module manager.** Demand list → signed shuttle → install → capability registry;
  music, emulator/game cores, and Linux-app modules ride the same protocol.
- ⏳ **M4 — Self-improvement.** Metamorph nightly reflection with sandboxed validation and
  rollback; the OS visibly gets better at serving its owner.
- ⏳ **M5 — The full circle.** NovaCore runs on Nucleus; the Linux scaffolding retires.
