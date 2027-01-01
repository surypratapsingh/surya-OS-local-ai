# NOVA — Work orders

The ordered task list. Read `AGENTS.md` first; it is the contract every task
below is executed under.

Work orders are handed to an engineer (human or agent) **one at a time**. The
prompt text in each block is meant to be pasted verbatim.

---

## The shape of the project

Two tracks, running in parallel, converging once.

```
Phase 0 — Foundations          blocking; nothing starts until these are done
    │
    ├── Phase A — Nucleus      the custom kernel. NOVA's specialty.
    │   K2 → K3 → K4 → K5 → K6 → K7
    │
    └── Phase B — mathd        the payload. std-only Rust, no kernel needed.
        B1 → B2 → … → B8

Phase C — Trust model          gates any module shipping
Phase D — Proof                gates any release, on either track
```

**Why both.** `mathd` is std-only Rust with no I/O, so it runs unchanged on
Windows today, on a minimal-Linux base tomorrow, and on Nucleus at K6. It is not
a detour from the kernel — it is the cargo the kernel exists to carry. Nucleus is
what makes NOVA *yours*; `mathd` is what makes it *worth booting*.

**The convergence proof is K6:** `mathd`'s full test suite passing, unchanged, on
Nucleus. That is the only milestone that validates both tracks at once.

### The custom kernel's promise

Nucleus is not an attempt to reimplement Linux. It is a purpose-built AI
appliance kernel, and it wins by supporting **fewer things deliberately** while
guaranteeing more than a general-purpose OS can:

- No hidden background services. No network stack.
- The owner's key gates every install and every capability.
- Camera and audio data travel an enforced RAM-only path.
- Memory, CPU, battery and thermal budget are governed AI-first.
- Modules run with declared permissions, never ambient access.

Scope discipline that makes this reachable: one or two known x86-64 machines plus
QEMU; no arbitrary Linux apps, browsers, printers or Wi-Fi; a minimal
capability-based userspace rather than a POSIX clone; signed packages and a
read-only storage path as *core kernel features*, not later add-ons; text and
console AI before camera, microphone and audio.

---

## Known defects (confirmed, with evidence)

These were found by review of the current tree. They are the subject of Phase 0.

> **Status, reviewed 2026-09-22 (second pass).** Defects 1, 4, 5, 6, 7, 13 are
> closed with committed evidence — the kernel boots to a K2 console
> (`build/qemu-serial.log` ends `NOVA_BOOT_OK` → `NOVA_SELFTEST_OK`), the font is
> generated from the vendored reference with an independent host oracle in
> `tests/test_font_ref.py`, the runtime tautology is replaced by structural
> invariants, and the repo is under git. Mutation evidence is in
> `docs/logs/w1-font-mutation.log`. The remaining rows have not been
> re-verified in this pass; confirm before claiming them closed. New findings
> from the second pass are the subject of **W4**, **W5** and **W6** below.

| # | Defect | Location |
|---|---|---|
| 1 | **K1 does not boot.** Limine panics: `Failed to open executable with path /NUCLEUS`. `README.md` claims `✅ boots`. No log of a successful boot exists in the repo. | `build/qemu-serial.log:10` |
| 2 | **GPT `LastUsableLBA` overlaps the backup entry array.** `LastUsableLBA = 81920-34 = 81886`, but backup entries are placed at `81920-1-128 = 81791` (128 entries × 128 B is 32 sectors, not 128). Correct value is 81790. Also wastes 96 sectors to a units confusion. | `tools/make-esp.py:33`, `:248` |
| 3 | **The disk verifier never checks `LastUsableLBA`** — and shares its FAT/GPT model with the writer, so it cannot catch a shared misconception. | `tools/verify-disk.py:112` |
| 4 | **Font has 9 populated glyphs; boot report prints 95.** `build_glyphs()` fills only the chars in `REF_ROWS`. | `font.rs:92`, `main.rs:101` |
| 5 | **Font "verification" is a tautology** — compares the atlas to the array it was built from. Can never fail. | `font.rs:46` |
| 6 | **Cited file does not exist:** `tests/font_ref_test.py`, referenced twice including in a user-facing error string. Real data sits unused at `.freebuff/ref/font8x8_basic.h`. | `font.rs:66`, `main.rs:107` |
| 7 | **Every real-hardware boot ends in a panic.** The `SMOL` guard is always true, so `qemu_exit::success()` always runs; on hardware the port write is ignored and `unreachable!()` panics onto a fault screen. | `main.rs:129`, `qemu_exit.rs:14` |
| 8 | **Out-of-bounds framebuffer write.** `pixel()` writes a `u32` regardless of `bytes_per_pixel()`; at 24bpp the final pixel writes past the buffer. | `framebuffer.rs:96` |
| 9 | **UB reading `BASE_REVISION`** — immutable static written by the bootloader; LLVM may fold the read. The `UnsafeCell` pattern is already used correctly for response pointers. | `limine.rs:32`, `:280` |
| 10 | **Underflow panic waiting.** `text_width()` computes `chars * 9 - 1`; empty string underflows with `overflow-checks = true` in release. | `framebuffer.rs:150` |
| 11 | **Documented guarantee not implemented.** `linker_assert!` is described as checking requests stay within the marker range; it checks a struct size. | `architecture.md:34`, `limine.rs:119` |
| 12 | **Architecture doc describes code that does not exist.** Track B / NovaEyes pipeline is written in the present tense; there is no `eyes/` directory. | `architecture.md:36-59` |
| 13 | **Not a git repository.** No history, no tags, no bisect — and the E4/Metamorph design depends on git-versioned rollback. | repo root |

---

## Open work after the 2026-10-08 review (step-by-step, junior-ready)

The review of 2026-10-08 checked every recent "done" claim against CI logs and
code. The harness bugs it found were fixed on 2026-10-09 (see `progress.md`).
What is left is below. Each task says who can take it, what to change, how to
prove it, and what not to do.

**Before you start any task:**

1. Read `AGENTS.md`. Rules 5, 7 and 8 matter most: paste real output, never
   edit a test to make it pass, never loosen a threshold.
2. Run `git status`. Other sessions may have uncommitted work in the tree
   (for example `mathd/` files). Stage only your own files by name. Never run
   `git add -A` or `git add .`.
3. Take one task. Finish it, write the end-of-task block from `AGENTS.md`,
   add a `progress.md` entry, then stop.
4. CI is the only Linux host. After you push, read the run with
   `gh run list --workflow check --limit 1` and `gh run view <id> --log`.
   Since 2026-10-09, a SKIP in CI fails the run, so a green run means every
   oracle really ran.

### R1 · Record the first Linux run of stages 11–14 — junior

- **Why:** stages 11 (capability), 12 (shell) and 13 (ELF64) always skipped in
  CI because of a QEMU path bug, and stage 14 (C3 install) crashed on an unset
  `LOCALAPPDATA`. Both are fixed. Their PASS claims so far rest on Windows logs only.
- **Steps:**
  1. Find the first `check` run after the fix commit.
  2. From its log, copy the full output of stages 11–14 into
     `docs/logs/ci-<run-id>-stages11-14.log`. Copy it, do not summarise it.
  3. Look for these exact lines: `cap oracle: PASS (all layers)`,
     `interactive shell oracle: PASS`, `elf oracle: PASS`,
     `c3-atomic-install oracle: PASS`.
- **Done when:** the log is committed and `progress.md` quotes the four lines.
- **Status 2026-10-09:** stages 11-13 done (CI run 37935532518,
  `docs/logs/ci-37935532518-stages11-14.log`). Stage 14 passed, but it skipped
  both OVMF boots because it did not find Ubuntu's `/usr/share/ovmf/OVMF.fd`.
  That lookup is fixed. Remaining: in the next CI run, confirm both
  `BOOT PASS (.../OVMF)` lines and no `SKIP:`, then commit that log.
- **Done 2026-10-09:** CI run 37936764209 (commit 821b283): both
  `BOOT PASS (installed-r2/OVMF)` and `BOOT PASS (split-root-committed/OVMF)`,
  no `SKIP:`, `c3-atomic-install oracle: PASS`
  (`docs/logs/ci-37936764209-stage14.log`).
- **If a stage FAILs on Linux:** that is a real finding. Commit the log, write
  down which line failed, and stop. Do not change the oracle.

### R2 · Make the FAT32 test corpus a real FAT32 volume (reopens K3) — senior, kernel track

- **Why:** `kernel/src/fat32_corpus.img` has 1014 clusters. A FAT32 volume needs
  at least 65525, so by the spec's FAT-type rule it is FAT12. Its FAT is also
  too small: 4 sectors hold 512 entries, but 1016 are needed. CI's `fsck.fat`
  says so: "1014 clusters but only space for 510 FAT entries". mdir lists
  nothing, so stage 9 has never passed. `tools/verify-fat32.py` passed the
  image because it checks the generator's own constants (2 MiB, 4 sectors per
  cluster, 1014 clusters) instead of the spec rules. That is the
  shared-assumption failure described at the top of `AGENTS.md`.
- **Steps, one commit each:**
  1. `tools/verify-fat32.py`: delete the generator-copied expectations. Add the
     two spec rules: cluster count >= 65525, and
     `BPB_FATSz32 * BPB_BytsPerSec / 4 >= cluster count + 2`. Run it on the
     current corpus and paste the FAIL. Add it to `scripts/check.sh` stage 9;
     today CI never runs it.
  2. `tools/gen-fat32-corpus.py`: use 1 sector per cluster and size
     `TOTAL_SECTORS` and `FAT_SECTORS` for at least 65525 clusters. Fix the
     wrong comments at lines 53–64 (they say 2039 clusters and 2048 entries).
     The image becomes about 34 MB. The ESP is 39 MiB with about 39.6 MB free
     before the corpus, so check that it still fits.
  3. `kernel/src/fat.rs` `mount`: return `NotFat32` when the cluster count is
     below 65525 or the FAT is too small for it. Correct the module comment
     that calls 65525 a "formatter heuristic". Update the expectation in
     `kernel/src/fatselftest.rs:111` and say in the commit message that the
     fixture changed. That is not editing a test to make it pass.
  4. Both `kernel/limine.conf` and `kernel/limine-selftest.conf` load the corpus
     as a module, so every boot reads 34 MB. Measure boot time. Only
     `fatselftest.rs` uses the module (`grep -rn first_module_matching kernel/src`),
     so consider removing `module_path` from the regular config.
  5. Push. Stage 9 now prints raw mdir output when it differs. Make the
     kernel's mdir renderer (`list_dir_mdir` in `fat.rs`) match the real tool.
     Real mdir output that is already known
     (`docs/logs/ci1-run-36001422533-green-stage7-8.log`) has **two** spaces
     between date and time, and a different summary-line layout from the kernel's.
  6. Recapture `docs/logs/k3c-fat-selftest.log` from a fresh selftest boot.
     Better still, make stage 9 compare against this run's own selftest serial
     log, not a committed one.
- **Done when:** CI stage 9 prints `mdir-vs-kernel: IDENTICAL` and `fsck.fat`
  exits 0. Break test: change one byte of a file name in a copy of the corpus,
  and stage 9 must print `DIFFER`.
- **Status 2026-10-09:** steps 1-4 committed (e868ffd, b5869c5, beea55f,
  be6c7ea, 6bd18fc). Step 3 found a driver bug: read_dir's early stop ended
  one cluster only, so lookup failed once the root spanned 4 clusters
  (`docs/logs/r2-step3-kernel.log`). Step 4 measured boot time
  (`docs/logs/r2-step4-boottime.log`) and dropped the module from the regular
  config. Next: steps 5-6 (push, read CI's real mdir output, fix the renderer).
- **Status: done 2026-10-09.** CI run 37944150122 (commit 6edec4b) stage 9:
  `fsck.fat exit 0`, `mdir-vs-kernel: IDENTICAL` (20 listing lines, 3
  directories) and `SABOTAGE GATE PASS: renamed corpus compares DIFFER`
  (`docs/logs/ci-37944150122-stage9.log`). The break test is now a gate in
  stage 9 that runs on every CI run (6edec4b). Step 6 used the "better still"
  route: stage 9 diffs this run's own selftest serial log (24e5951). Step 5
  found more than the renderer layout. fsck.fat reported three generator bugs:
  the LFN checksum was in the wrong byte, the '..' entry of a root child was
  not 0, and the boot sector had no label
  (`docs/logs/ci-37941316726-stage9.log`). The kernel had passed all three
  because it never checked the LFN checksum against the short name. Fixes:
  cbb7a5f, 4b1ebb2 (`docs/logs/r2-fsck-findings-fixed.log`), 5dcfd88
  (`docs/logs/r2-step5-renderer.log`), 4567089 (rustfmt), c4f835c.
- **Do not:** skip, filter or soften the mdir comparison again (see commit
  `52cb30c` and its revert).

### R3 · Audit every status claim against a committed log — junior

- **Why:** rule 15. `plan.md` marked K3 complete with "FAT32 vs mdir" as
  evidence, but the committed log (`docs/logs/k3c-check-full.log:370`) shows
  mdir was skipped.
- **Steps:** for every ✅ or `[x]` in `README.md`, `docs/roadmap.md` and
  `plan.md`, find the log it relies on. Check that the file exists, and that
  the PASS line is in it and was not skipped.
- **Done when:** a table of claim, log path, and found or not found is
  committed as `docs/logs/status-audit-<date>.log`, and every unsupported
  claim is unticked with a note.
- **Status: done 2026-10-11.** `docs/logs/status-audit-2026-10-11.log`: 32
  rows, 21 supported, 8 partial, 3 not found. Unticked with notes: M0 in
  `README.md` and `docs/roadmap.md` (the W3 rows are untested), W1 in
  `plan.md` (item 3 has no cargo feature), and W4/W5/W6 in `plan.md` (no log).
  Notes were added where the tick stays but the text was wrong: the README
  pendrive and corpus wording, roadmap K2 (font check), K3 slices 3 and 4, and
  the plan entries for C2, C4 and CMOS RTC. Three CI logs that were cited by run
  number only are now committed (`docs/logs/ci-36002383838-w0.log`,
  `docs/logs/ci-37609824617-mathd.log`, `docs/logs/ci-37944150122-full.log`).
  New work from the audit: R7, R8, R9.

### R4 · Hardware matrix rows (W3) — junior with the owner's hardware

- **Why:** QEMU rows pass. No real machine has been tested.
- **Steps:** follow `docs/hardware-matrix.md`. Write `build/nova.hdd` to a USB
  stick in raw (DD) mode, then boot it on each machine with BIOS and with UEFI.
  Photograph the screen and save any serial output.
- **Done when:** every row has a committed capture. Rows with no capture stay UNTESTED.

### R5 · Deferred `novacore` items — junior, Python only

The five items under "Deferred, not forgotten" below (prompt budget,
`event_id` collision, `iter_summaries`, memory search normalisation, the
`rollback_plan` comment). Files: `novacore/src/novacore/prompts.py`,
`memory.py`, `updates.py`. One item per task. Each needs a test that fails
before the fix. Paste that failure, then the pass.

### R6 · Stage 14 OVMF boots time out intermittently — junior, needs an owner decision

- **Why:** in the 2026-10-09 full local check, both OVMF boots in stage 14
  (`split-root-committed/OVMF`, `installed-r2/OVMF`) failed with rc=124. The
  serial tail shows Limine's "Booting automatically in 3... 2..." countdown,
  then nothing. A re-run of `scripts/test-atomic-install.sh` alone passed
  both. Evidence: `docs/logs/review-2026-10-09-check-local.log`. The boot
  timeout is `timeout 12` in `boot_check` (`scripts/test-atomic-install.sh:76`);
  OVMF under TCG plus the 3 s Limine countdown leaves little margin.
- **Steps:**
  1. Run `bash scripts/test-atomic-install.sh` 10 times on an idle machine.
     Record pass/fail per OVMF boot in `docs/logs/r6-stage14-flake-<date>.log`.
  2. Time one OVMF boot until `NOVA_BOOT_OK` reaches the serial log. Paste the number.
- **Do not** raise the 12 s timeout yourself (AGENTS.md rule 8). Bring the
  numbers to the owner. Options for the owner: a longer timeout with a
  measured reason, or `timeout: 0` in the test images' Limine config.
- **Done when:** the owner has decided and the log is committed.

### R7 · Make the font check fail the selftest — junior, kernel track

- **Why:** found by R3. `kernel/src/font.rs` counts glyph-table problems and
  `kernel/src/main.rs` prints them, but nothing fails on them. `docs/logs/w1-font-mutation.log`
  line 12 reports `2 GLYPH TABLE PROBLEMS`, and line 32 still prints
  `NOVA_SELFTEST_OK`. `font::check_state()` (`kernel/src/font.rs:97`) has no caller.
- **Steps:** under `novatest`, count a font problem as a failed selftest check
  (exit 35). Then corrupt one glyph in `kernel/src/font/font_data.rs` and show
  the selftest fails. Revert the corruption.
- **Done when:** the mutation log shows `NOVA_SELFTEST_FAILED` and exit 35, and
  the clean run shows `NOVA_SELFTEST_OK`. Both logs are committed.
- **Status: done 2026-10-12 (local QEMU).** `kernel/src/main.rs` exits 35 on any
  font problem under `novatest`. Mutation (glyph 'A' zeroed):
  `docs/logs/r7-font-mutation.log` lines 54–68, both firmwares exit 35 with
  `NOVA_SELFTEST_FAILED: 2 font-table problems`. Clean: `docs/logs/r7-font-clean.log`
  lines 43–57, both exit 33 with `NOVA_SELFTEST_OK`. Limits: the check runs only
  after a framebuffer is found (a headless boot halts and times out instead), and
  it catches only blank or duplicate glyphs. Any other pixel change is caught by
  `tests/test_font_ref.py` (stage 4), not by the selftest.

### R8 · Put the `novacore` tests in CI and prove W4, W5, W6 — junior, Python only

- **Why:** found by R3. `plan.md` ticked W4, W5 and W6 with no committed log.
  `novacore/tests/` is not run by `scripts/check.sh` or by any CI workflow.
- **Steps:** add the `novacore` test run to CI (stdlib only, no new
  dependencies). Then produce each work order's own done-when transcript:
  W4 (add a capability without naming it in the prompt and show the suite
  fail), W5 (the three canary runs), W6 (all six tamper mutations detected).
- **Done when:** a green CI run includes the `novacore` tests and the three
  transcripts are committed under `docs/logs/`. Then re-tick W4, W5, W6 in `plan.md`.
- **Status 2026-10-12:** CI run 38285668806 hung in stage 4 at
  `test_no_prompt_leak_to_system_temp_via_stdin`
  (`novacore/tests/test_llm_privacy.py:21`, scanner at line 162) and was
  cancelled after 24m15s (`docs/logs/ci-38285668806-stage4-hang.log`). Finding:
  `_scan_for_token` walks `/tmp` and calls `read_bytes()` without checking for
  regular files, blocking indefinitely on Linux FIFOs/pipes. Per R8 instructions:
  if a stage FAILs on Linux, commit the log, write down which line failed, and
  stop; do not change the oracle.
- **Owner decision 2026-10-12:** the test is wrong, not the code; fix the
  scanner. `_scan_for_token` and `scan` in `tools/novacore-evidence.py` now open
  regular files only. Recorded in `decisions.md`.
- **Status 2026-10-12, author done, review pending:** CI run 38289059795
  (commit 7c22599) concluded success. Stage 4 runs the `novacore` suite,
  `Ran 23 tests` then `OK`, and the run ends `check: ALL PASSED` with no SKIP
  (`docs/logs/ci-38289059795-r8.log` lines 269, 271 and 286). Transcripts:
  `docs/logs/r8-w4-prompt-probes.log`, `docs/logs/r8-w5-canary.log`,
  `docs/logs/r8-w6-tamper.log`. W4, W5 and W6 are **not** re-ticked: the
  transcripts show gaps, now R10, R11 and R12. R8 closes when antigravity's
  review (`docs/team.md`) ends `VERDICT: PASS`.

### R9 · W1 item 3: runtime gate or cargo feature — needs an owner decision

- **Why:** found by R3. W1 item 3 asked for `qemu_exit` behind a cargo feature,
  off by default. The kernel instead gates it at runtime on the `novatest`
  command line, and `kernel/Cargo.toml` has no `[features]` table.
- **Owner decides:** accept the runtime gate (write it in `decisions.md`), or
  ask for the feature. Then re-tick W1 in `plan.md`.
- **Also:** `kernel/src/limine.rs:4` and `kernel/src/pmm.rs:5` cite
  `.freebuff/ref/limine/limine-12.9.0/limine-protocol/PROTOCOL.md`. That path
  is gitignored (by design, W0), so it exists only after the tracked
  `.freebuff/ref/limine-src.tar.gz` is extracted; the tarball holds it as
  `limine-12.9.0/limine-protocol/PROTOCOL.md`. Say so in the comments
  (AGENTS.md rule 4). Do **not** point them at the tracked
  `.freebuff/ref/PROTOCOL.md`: that file is 14 bytes and reads
  `404: Not Found` (a failed download). Delete it or replace it with the real
  file from the tarball, in its own commit.

### R10 · Finish W4: the prompt property test misses three of four probes — junior, Python only

- **Why:** found by R8 (`docs/logs/r8-w4-prompt-probes.log`). Adding a
  confirmation-required capability without naming it in the prompt fails the
  suite (probe 1). The other three probes pass a broken tree:
  - probe 2: a capability with `requires_confirmation=False` added to `CATALOGUE`
    and not named in the prompt;
  - probe 3: the prompt names `camera.record`, which is not in `CATALOGUE`.
    `tests/test_prompts.py` collects dotted names from the prompt into
    `mentioned` but never checks them against `CATALOGUE`;
  - probe 4: the sentence forbidding invented tools is deleted. W4 item 4 asks
    the test to check it; the test checks only network, memory and "no direct".
- **Also:** `_test.stub` is in the production `CATALOGUE`
  (`novacore/src/novacore/capabilities.py`) with `available_now=True`, so a
  confirmed request for it writes a real outbox event. The prompt test skips
  every name that starts with `_`. Test fixtures do not belong in the security
  boundary: give the tests their own catalogue, or inject the stub in the test.
- **Steps:** make probes 2–4 fail the suite. Decide in `decisions.md` whether
  property 1 covers every capability or only the confirmation-required ones.
  Then run `py -3 tools/novacore-evidence.py w4`.
- **Done when:** the harness prints `4 of 4 probes caught` and that transcript is
  committed. Then re-tick W4 in `plan.md`.

### R11 · Finish W5: stdin default, safe file creation, bounded output — junior, Python only

- **Why:** found by R8. The canary result is in `docs/logs/r8-w5-canary.log`.
  The code does not yet do three W5 items, and one docstring claims work
  that is not there:
  - item 1: stdin is not the default. `novacore/config.example.toml` sets
    `use_stdin = false` and calls that the default, and `load_config` defaults
    to `False`.
  - item 2: the prompt file is written with `write_bytes` and then `os.chmod`
    (`novacore/src/novacore/llm.py`), not created with `os.open(O_CREAT | O_EXCL,
    0o600)`, and the prompts directory is not created `0o700`.
  - item 6: output is not bounded. Both paths use `subprocess.run(stdout=PIPE)`,
    which holds the whole output in memory before `max_output_chars` is applied.
    The `llm.py` module docstring says output is read incrementally. That is
    false; remove or fix the claim (AGENTS.md rule 9).
  - item 5: the environment is scrubbed, but the kept variables are not
    documented one by one.
  - `novacore/tests/test_llm_privacy.py` cannot catch a leak. Its scanner reads
    at most 5 subdirectories and 20 files per directory, and the timeout and
    non-zero tests never scan for the token. No test stores a memory or runs a
    full `Companion` turn.
- **Steps:** do items 1, 2, 5 and 6. Replace the scanner with a full walk, and
  plant a token first to show the scan finds it (see `w5` in
  `tools/novacore-evidence.py`).
- **Done when:** `py -3 tools/novacore-evidence.py w5` prints `control: PASS` and
  `0 hits` for all six runs. A runner printing more than `max_output_chars` must
  not grow memory past the limit (show it). Commit both transcripts, then
  re-tick W5 in `plan.md`.
- **Status: authored 2026-10-15 (antigravity).** Items 1, 2, 5, 6 complete. Full
  scan implemented in `test_llm_privacy.py`. Transcripts committed:
  `docs/logs/r11-w5-evidence.log` (control PASS, 0 hits across 6 runs) and
  `docs/logs/r11-memory-bounding.log` (peak memory 34 KB on 50 MB output).
  Awaiting claude review.

### R12 · Finish W6: tail truncation, cache key and the outbox reader — junior, Python only

- **Why:** found by R8 (`docs/logs/r8-w6-tamper.log`).
  - Dropping the last records at a record boundary is not detected (mutation 6b):
    a hash chain with no anchor accepts a shorter valid chain. W6 says this case
    is the reason the work order exists.
  - The read cache is keyed on mtime only. A reader that has already read the
    file returns the old 5 records after record 3 is deleted and the mtime is
    restored, although the size changed (1485 to 1188 bytes). W6 item 3 asks for
    path + mtime + size.
  - The capability outbox has a chain on write but no reader that verifies it.
    `_read_last_sequence_and_chain` reads only the last line, and on a corrupt
    line it restarts the chain at sequence 1 without an error.
  - `novacore/tests/test_memory.py`: the "stale chain link" test appends a record
    whose `chain_hash` is 64 zeros, not a recomputed digest with a stale link. No
    test asserts the line number. W6 item 3's 10,000-record benchmark is not
    recorded anywhere. W6 item 5 (migration or documented refusal for v1
    records) has no doc.
- **Steps:** anchor the chain tail (for example, store the head digest and
  record count where the owner can check them, and say in `SCOPE.md` what the
  anchor protects against). Key the cache on path + mtime + size. Add an outbox
  verifier, and make a broken outbox raise instead of restarting. Record the
  benchmark before and after.
- **Done when:** `py -3 tools/novacore-evidence.py w6` prints `7 of 7 mutations
  detected`, the cache probe reports the deletion, and the outbox probe raises.
  Commit that transcript, then re-tick W6 in `plan.md`.

### R13 · K2 follow-up: raise #SS and #DF natively — kernel track

- **Why:** the K2 gate was ticked on 2026-10-16 with 9 vectors raised natively
  and all 32 dispatched by `int n` (`decisions.md`, "K2 gate ticked"). #SS and
  #DF are reached only by `int n`, which never makes the CPU push an error code.
  `docs/roadmap.md` says #DF has "no VM-raisable condition"; that is too
  strong, because a fault while delivering a fault raises it.
- **Steps:**
  1. #SS: make a memory reference whose base is RBP (so the stack segment
     applies) hold a non-canonical address, with RSP left valid. The CPU must
     deliver #SS with error code 0. Assert the vector and the error code in
     the handler, as the 9 native vectors already do.
  2. #DF: cause a contributory fault while the CPU is delivering another
     contributory fault (for example, clear the present bit of one IDT gate,
     then raise that vector's fault). #DF must run on its own IST stack. #DF is
     an abort: if the selftest cannot resume after it, end the run with a new,
     distinct exit code and say so in the log. Restore the IDT before any
     other check runs.
  3. Correct the #DF sentence in `docs/roadmap.md`.
- **Do not:** relax any existing check, or change `scripts/` or `.github/`
  without asking in Messages first.
- **Done when:** a CI run's selftest log on SeaBIOS and OVMF shows #SS and #DF
  raised natively with asserted error codes, and a planted fault (for example,
  the #SS check expects error code 1) fails the gate. Commit both logs.

### R14 · D2: no socket is opened during a normal `novacore` session — Python only

- **Why:** D2 asks for "zero sockets opened during normal operation".
  `docs/privacy.md` promises no network calls, but no test asserts it
  (`docs/threat-model.md`, T1).
- **Steps:** use CPython's audit hooks (`sys.addaudithook`; events such as
  `socket.__new__`, `socket.connect`, `socket.bind` and `socket.getaddrinfo`)
  as the oracle. They come from the interpreter, not from `novacore`. Record
  events only while a flag is set, because a hook cannot be removed. With the
  flag set, run what the owner does in a normal session: load the config,
  take a full `Companion` turn with a fake runner, add and search a memory,
  request a capability, write an update proposal. Assert zero socket events.
- **Limits to state in the test's docstring:** the hook sees only the Python
  process. The model runner is a separate program chosen by the owner, so its
  sockets are outside this test.
- **Done when:** the test passes; a planted `socket.create_connection` call in
  one of those code paths (in a scratch copy) makes it fail; the transcript of
  both runs is committed as `docs/logs/r14-d2-zero-sockets.log`.

### R15 · C5: prove two builds give byte-identical images — CI

- **Why:** C5 asks that identical inputs produce a byte-identical image, proven
  in CI. No stage rebuilds and compares today (`docs/threat-model.md`, T17).
  Design notes: `docs/reproducible-builds-design.md`.
- **Steps:**
  1. Measure first. Build the image twice in CI from the same commit, in two
     different directories at two different times. Print the SHA-256 of every
     output file (kernel ELF, Limine files, `limine.conf`, the disk image) for
     both builds, and list each file that differs. Commit that log before
     changing anything.
  2. Remove each cause of difference at its source: timestamps
     (`SOURCE_DATE_EPOCH`), random GUIDs (derive them from a fixed seed),
     build paths (`--remap-path-prefix`).
  3. Add a CI stage that fails when any output differs.
- **Do not:** leave a file out of the comparison because it differs. A file
  that cannot be made identical is a finding: report it.
- **Files:** `scripts/` and `.github/` belong to the lead. Ask in Messages; the
  lead releases them to you by claim.
- **Done when:** a CI run shows identical SHA-256 for every output file across
  the two builds, and a planted difference (for example, the build date
  embedded in the kernel) fails the stage. Commit both logs, then the lead
  ticks C5.

### Not for juniors

- **C1 root key:** only the owner can run `docs/root-key-ceremony.md`.
- **B3 numeric evaluator (`mathd`):** work is in progress in another session
  (uncommitted `mathd/src/evaluator.rs` on 2026-10-09). Do not touch `mathd/`
  until it is committed.
- **C5 reproducible builds, C6 Secure Boot:** design first
  (`docs/reproducible-builds-design.md`, `docs/secure-boot-design.md`).
  *2026-10-16:* C5's CI proof is now R15. C6 waits for the owner's answer to
  Q1 in `docs/threat-model.md`.

---

# Phase 0 — Foundations

Blocking. Nothing in Phase A or B starts until W0–W3 are complete.

## W0 · Repository and CI

> This directory is not a git repository. Initialise it.
>
> Write a `.gitignore` excluding `kernel/target/`, `build/*.hdd`, `build/*.iso`,
> and the extracted Limine sources under `.freebuff/ref/limine/` (keep the
> tarballs — they are the pinned reference).
>
> Add a LICENSE. If you are unsure which, stop and ask — do not guess.
>
> Make the first commit contain the current state **exactly as it is**, with an
> honest message recording that K1 does not currently boot and that the status
> tables in `README.md` and `docs/roadmap.md` are known to be wrong.
>
> Then add GitHub Actions CI running, on every push: `cargo build --release`,
> `cargo clippy -- -D warnings`, `cargo fmt --check`, and `bash scripts/check.sh`.
>
> **CI will be red. That is correct and expected.** Do not fix the boot in this
> task. Do not disable a check to make it green.

## W1 · The truth pass

> `build/qemu-serial.log` shows Limine failing with `Failed to open executable
> with path /NUCLEUS`, while `README.md` claims K1 `✅ boots`. Make the repo tell
> the truth. Work through these in order and report each one.
>
> 1. **Diagnose the boot failure.** Start with `boot(1):` in `kernel/limine.conf`
>    — compare against `uri_boot_dispatch` in
>    `.freebuff/ref/limine/limine-12.9.0/common/lib/uri.c`, which resolves the
>    partition index through `volume_get_by_coord`. Also check whether
>    `build/nova.hdd` predates `kernel/target/x86_64-unknown-none/release/nucleus`.
>    Fix it. Paste the complete, real output of `bash scripts/check.sh`.
>
> 2. **The font.** `kernel/src/font.rs` has 9 populated glyphs but `main.rs`
>    reports `GLYPH_COUNT` (95). `verify_against_reference()` compares the atlas
>    to the array that built it, so it can never fail. `tests/font_ref_test.py` is
>    cited twice and does not exist. The real data is unused at
>    `.freebuff/ref/font8x8_basic.h`. Report each of these in writing, then load
>    the real font and report the count of **populated** glyphs. If you keep a
>    reduced font, restrict the draw path to characters it actually contains.
>
> 3. **QEMU exit.** `qemu_exit::success()` is always reached; on real hardware the
>    port write is ignored, so `unreachable!()` panics and every hardware boot
>    ends on a fault screen. Put it behind a cargo feature, off by default.
>
> 4. **Framebuffer formats.** `framebuffer.rs::pixel()` writes a `u32` regardless
>    of `bytes_per_pixel()` — out of bounds on the final pixel at 24bpp. Either
>    handle 16/24/32 bpp correctly, or refuse to initialise on anything but 32bpp
>    with a clear serial message. Do not leave it silently wrong.
>
> 5. **`BASE_REVISION` is UB.** It is an immutable static that the bootloader
>    writes to; LLVM may fold the read. Use the same `UnsafeCell` pattern already
>    used correctly for the response pointers in the same file.
>
> 6. **Underflow.** `framebuffer.rs::text_width()` computes `chars * 9 - 1`, which
>    underflows on an empty string with `overflow-checks = true` in release.
>
> 7. **`linker_assert!`** is documented in `docs/architecture.md:34` as checking
>    that requests stay within the marker range. It checks a struct size. Either
>    implement the documented guarantee or correct the documentation.
>
> 8. **`docs/architecture.md:36-59`** describes the NovaEyes pipeline in the
>    present tense. No `eyes/` directory exists. Mark it clearly as a design for
>    unwritten code.
>
> 9. Update `README.md` and `docs/roadmap.md` so **no milestone is marked ✅
>    unless a committed log shows it passing**. Commit the log.

## W2 · An independent disk verifier

> `tools/verify-disk.py` shares its model of FAT16 and GPT with
> `tools/make-esp.py`, so it cannot catch a misconception the two have in common.
> Here is a confirmed instance: the primary GPT header sets
> `LastUsableLBA = IMAGE_SECTORS - 34 = 81886`, while the backup entry array is
> placed at `IMAGE_SECTORS - 1 - 128 = 81791`. 128 entries of 128 bytes is 32
> sectors, not 128 — so `LastUsableLBA` falls inside the backup entry array, and
> `verify-disk.py` never validates that field at all.
>
> 1. Fix the placement and the constant in `make-esp.py`. **Cite the UEFI
>    specification section** for the rule you apply, in a comment.
>
> 2. Add external-tool verification to `scripts/check.sh`: `sgdisk --verify`,
>    `fsck.fat -n`, and a `mdir` directory listing compared against expectations.
>    These tools are the oracle — they did not come from us. If a tool is absent,
>    print a loud `SKIP` naming it. **Never silently pass a skipped check.**
>
> 3. Rewrite the GPT section of `verify-disk.py` **from the specification**, with
>    the section number cited per check. It must include, at minimum:
>    `LastUsableLBA >= ` the end of every declared partition, and
>    `LastUsableLBA < ` the backup entries LBA.
>
> 4. Add a fuzz test: mutate random bytes of `nova.hdd` and assert the verifier
>    reports a failure rather than crashing or passing. 10,000 iterations. Report
>    the count of crashes separately from the count of false passes — a false pass
>    is a serious finding.

## W3 · Hardware matrix

> Boot `build/nova.hdd` on: QEMU/SeaBIOS, QEMU/OVMF, and at least two real
> machines from a USB stick.
>
> Record in `docs/hardware-matrix.md`: machine model, firmware mode (BIOS or
> UEFI), Secure Boot state, result, and a serial capture or photograph as
> evidence. Commit the evidence.
>
> **M0 is not ✅ until this table exists and every row passes.** A row you could
> not test is recorded as untested, not omitted.

---

# Next four, in this order

`W4` → `W5` → `W6` → `B1`. W4, W5 and W6 close defects found in the second review
pass. B1 is already specified under Phase B and has been deferred twice; do not
defer it a third time.

**W5 was promoted above the log work by the owner.** It touches a stated project
invariant — private content is not supposed to reach the disk — and `novacore` is
usable today, so the exposure is live rather than theoretical.

## W4 · Close the capability boundary and pin the prompt to it

Context: `novacore/` now exists. `capabilities.py` is the real security boundary —
the system prompt is only defence in depth. Three problems: a declared field at
that boundary is never read, the error contract is inconsistent, and the prompt
and the catalogue have already drifted apart.

> Work in `novacore/`. Do not touch `kernel/`.
>
> 1. **`available_now` is dead code at the security boundary.**
>    `capabilities.py` declares `available_now: bool` on every `Capability`, and
>    `request()` never reads it. `camera.enable` with `owner_confirmed=True`
>    currently returns `queued_stub`. It is fail-closed only because no hardware
>    adapter exists — by accident, not by construction. Make `request()` check it
>    and return a distinct `unavailable` state. Add a test asserting that a
>    confirmed request for an unavailable capability writes **no** event file.
>
> 2. **Inconsistent error contract.** `_validate_arguments` raises `ValueError`
>    while every other failure path returns a `DispatchResult`. A caller written
>    against the state machine crashes. Return a `denied` result instead, and
>    test it with an argument value that is not JSON-serialisable.
>
> 3. **Decide the prompt.** The owner has drafted a replacement `SYSTEM_PROMPT`
>    (calm/direct tone, numbered core rules, explicit hardware-control and style
>    sections). It conflicts with the tree in four ways. **Report each in writing
>    before changing anything, and do not resolve them by editing the test:**
>    - It breaks all three assertions in `tests/test_prompts.py`.
>    - It names capabilities absent from `CATALOGUE` — power off, erase/format
>      storage, install/remove modules, change trust keys, export data, change
>      system policy. `tests/test_capabilities.py` asserts `disk.erase` is
>      *unknown*. Either add them as `available_now=False` entries or remove them
>      from the prompt. Do not leave the prompt promising more than the code has.
>    - Its network rule is weaker than the current one: "unless the owner
>      explicitly approves an available export action" describes a path that does
>      not exist. Keep the absolute form.
>    - It drops "An update proposal is not an applied update", which maps
>      directly onto `updates.py`. Keep that line.
>
>    Also resolve the tone conflict: the draft says "calm, direct, concise";
>    `SCOPE.md:9` commits to "a warm, truthful system prompt". Change one to match
>    the other. Keep the draft's genuine improvements: ask one focused question,
>    offer the smallest safe next step, do not simulate success when hardware is
>    unavailable, never mention accounts/telemetry/advertisements/remote operators.
>
> 4. **Replace `tests/test_prompts.py` with a property test.** Substring pinning
>    is a weak alarm. Assert instead:
>    - every capability in `CATALOGUE` with `requires_confirmation=True` is named
>      in `SYSTEM_PROMPT`;
>    - `SYSTEM_PROMPT` names no capability-like action absent from `CATALOGUE`
>      (maintain an explicit vocabulary list in the test, and fail on additions);
>    - the prompt still forbids network access, invented tools, and unbacked
>      memory claims.
>
>    This converts prompt/code drift from a review finding into a CI failure.
>    **Done when** adding a capability to `CATALOGUE` without mentioning it in the
>    prompt fails the suite, and you have demonstrated that failure in your report.

## W5 · Keep owner content off the disk

Context: `llm.py` writes the full assembled prompt — the owner's message, the
recent transcript, and every recalled private memory — as plaintext into the
system temporary directory on **every conversation turn**. `TemporaryDirectory`
unlinks it afterwards, which removes the name, not the data. NOVA's stated
invariant is that private content does not reach the disk, and today it does.

This work order also covers the two remaining `llm.py` hardening gaps, so that
file is touched once rather than three times.

> Work in `novacore/`. Do not touch `kernel/`.
>
> 1. **Prefer never writing the prompt at all.** Extend `ModelConfig` to support
>    a stdin mode: when the owner's runner can read the prompt from standard
>    input, send it there and write no file. Keep `{prompt_file}` for runners that
>    require a path — many do — but make stdin the documented default in
>    `config.example.toml`.
>
> 2. **When a file is unavoidable, keep it inside NOVA's own data directory,**
>    not the system temp directory, created with owner-only permissions (`0o600`
>    on the file, `0o700` on the directory) via `os.open` with `O_CREAT | O_EXCL`
>    so the mode is applied at creation rather than after. Delete it in a
>    `finally` block so a timeout or a crashing runner cannot leave it behind.
>
> 3. **Do not claim erasure you cannot deliver.** Overwriting a file before
>    unlinking does **not** reliably destroy data on SSDs, copy-on-write
>    filesystems, or anything with wear levelling. If you implement an overwrite,
>    the comment and the docs must say it is defence in depth and not erasure.
>    State the same limitation plainly in `SCOPE.md`. An honest limitation beats
>    a reassuring false claim — that rule is not negotiable on this project.
>
> 4. **Windows honesty.** `os.chmod` does not deliver POSIX semantics on Windows.
>    Either set a restrictive ACL on that platform or record in `SCOPE.md` that
>    the guarantee is weaker there. Do not let the code imply a protection the
>    platform is not giving.
>
> 5. **Scrub the subprocess environment.** `subprocess.run` currently inherits the
>    full environment, including any proxy variables, into a runner that is
>    supposed to have no network path. Pass a minimal explicit `env` containing
>    only what the runner genuinely needs, and document each variable you keep.
>
> 6. **Bound the runner's output.** `stdout=PIPE` with `text=True` buffers the
>    entire response in memory before `max_output_chars` is applied; a
>    misbehaving runner can exhaust RAM on a machine budgeted at 4 GB. Read
>    incrementally and stop at the limit.
>
> **Done when a canary test passes.** Store a memory containing a unique random
> token. Run one full conversation turn through a stub runner. Then scan the
> system temporary directory, the NOVA data directory, and the process's current
> working directory for that token. **Zero hits outside the memory store itself.**
> Run the same test again with the stub runner raising a timeout mid-turn, and
> again with it exiting non-zero — the cleanup must hold on every path. Paste all
> three transcripts.

## W6 · Tamper-evident logs

Context: `memory.py` hashes each record and verifies on read — good. But the hash
covers only `text`, so records can be reordered, retimed or deleted undetectably.
And the capability event outbox, whose entire purpose is to be an audit trail, has
no integrity protection at all. The weakest file is the one that most needs to be
strong.

> Work in `novacore/`. Do not touch `kernel/`.
>
> 1. **Chain the memory log.** Extend the digest to cover the canonical JSON of
>    *all* record fields plus the previous record's digest. Genesis record uses a
>    fixed, documented zero value. Verify the whole chain on read and raise with
>    the exact line number on the first break.
>
> 2. **Give the capability outbox the same protection.** `capabilities.py` writes
>    events with a plain `open("a")` — no digest, no sequence number, no chain.
>    Add a monotonic sequence number and the same chained digest. An audit trail
>    that can be silently truncated is not an audit trail.
>
> 3. **Cache reads.** Chaining means every read walks the whole file, and
>    `MemoryStore.search()` is already on the hot path of every conversation turn
>    via `all()`. Cache the parsed, verified chain keyed on path + mtime + size,
>    and invalidate correctly. Benchmark search over 10,000 records before and
>    after; report both numbers.
>
> 4. **Prove it detects tampering.** A mutation test is the acceptance gate.
>    Generate a valid log, then for each of these mutations assert the reader
>    raises, and name the line it reports:
>    - a byte changed inside a record's text
>    - a record deleted from the middle
>    - two records swapped
>    - a record's timestamp altered
>    - a record appended with a recomputed self-digest but a stale chain link
>    - the file truncated mid-chain
>
>    **100% detection required.** The last two are the cases per-record hashing
>    misses today and are the reason this work order exists — if your
>    implementation passes the first four and fails those, you have rebuilt the
>    existing weakness.
>
> 5. Write a migration for existing logs, or a documented refusal to read v1
>    records. Do not silently accept unchained records — that reopens the hole.

## B1 · The parser — start it after W6

Already specified in full under **Phase B** below. Two notes before you begin:

- It is a **new crate at `mathd/`**, std-only Rust, no dependencies. It does not
  touch `kernel/` or `novacore/`.
- When you reach **B6**, source the corpus from the owner's real syllabus rather
  than generating problems, wherever the material is available. A corpus drawn
  from the actual textbooks is worth more than a larger synthetic one.

Why this is no longer deferrable: `novacore` can now hold a conversation, but it
has **no way to check anything the model says**. The prompt instructs it not to
invent things; instructions are not enforcement. Until `mathd` exists, NOVA can be
confidently wrong with nothing standing in the way — which is the exact failure the
whole design was built to prevent.

## Deferred, not forgotten

Found in the second review pass, scheduled after B1 unless the owner reprioritises.
The three `llm.py` items that were on this list — the temp-file leak, the
unscrubbed subprocess environment, and unbounded `stdout` buffering — were
promoted into **W5** and are no longer deferred.

- **No total prompt budget** in `prompts.py` — per-item clipping only, with no cap
  on the number of turns or memories.
- **`event_id` collision** — microsecond timestamps are not unique by construction.
- **`iter_summaries()`** is typed `Iterable` but returns an eager list.
- **Memory search has no length normalisation**, so long notes dominate recall.
- **`updates.py` hardcodes `rollback_plan`** with no parameter. This reads as
  deliberate fail-closed and matches `SCOPE.md` — add a comment saying so.

---

# Phase A — Nucleus (the specialty)

The kernel ladder. Each rung is a work order; write the prompt from the "done
when" column, and apply `AGENTS.md` rules as always.

| Rung | Scope | Done when |
|---|---|---|
| **K2** | GDT, IDT, all CPU fault handlers, PIC/APIC timer, PS/2 keyboard (scancode set 1), serial + screen console, small diagnostic shell | **Every one of the 32 exception vectors is deliberately triggered by a test and reports correctly.** A fault handler nobody has fired is not implemented, it is decoration. |
| **K3** | 4-level paging, physical frame allocator from the Limine memory map, kernel heap, **stack guard pages**, read-only FAT32, CMOS RTC | The FAT32 driver reads a real pendrive image **byte-identically to `mdir`** across a generated corpus of directory layouts. A deliberate stack overflow faults on the guard page rather than corrupting memory. |
| **K4** | ELF64 loader, processes, **capability table**, scheduler (cooperative then APIC-preemptive), `novad` init, **in-kernel package verifier** | A process cannot touch a resource absent from its capability set — proven by a test that attempts it and is denied. Capabilities and the package verifier land **here**, not later: a permission system retrofitted after userspace exists is a permission system with holes. |
| **K5** | xHCI, USB mass storage, display, Intel HDA audio | Reads the same pendrive the firmware does, verified against `mdir`. Audio round-trip test passes. |
| **K6** | Port `mathd` and llama.cpp onto the Nucleus libc shim and VFS | **`mathd`'s full test suite passes unchanged on Nucleus.** This is the convergence proof and the point of the whole project. |
| **K7** | UVC camera, voice input and output | The Phase D privacy tests pass **on Nucleus**, not only on a Linux base. |

---

# Phase B — `mathd` (the payload)

Runs in parallel with Phase A. Needs no kernel, no bootloader, no drivers.
std-only Rust. Create the crate at `mathd/`.

**The oracle rule, concretely.** Each work order names a checker that did not come
from the code under test:

| Component | Oracle | Why it cannot be faked |
|---|---|---|
| Evaluator | SymPy + mpmath fixtures | Mature external implementation, committed as data, inspectable |
| Differentiator | Central finite differences | Entirely different algorithm and code path |
| Verifier | Mutation testing | `return true` fails instantly |

## B1 · Parser and AST

> Create `mathd/` — std-only Rust, no dependencies, no kernel code.
>
> Implement an expression parser producing an AST covering: integers, rationals,
> decimals, named constants (`pi`, `e`), variables, `+ - * / ^`, unary minus,
> parentheses, and the functions `sin cos tan exp ln sqrt abs`. Accept plain text
> (`x^2 + 3*x`) and common unicode forms (`·`, `√`, `π`). Standard precedence;
> `^` is right-associative.
>
> **Done when** a round-trip property test passes over at least 10,000 generated
> expressions: `parse(print(parse(s)))` produces a structurally identical AST to
> `parse(s)`. Write the generator to build random well-formed ASTs, print them,
> and re-parse. Include a hand-written corpus of at least 40 malformed inputs,
> each of which must produce a specific error — never a panic.
>
> `cargo test` passes with zero ignored tests. Paste the output.

## B2 · Canonicaliser and structural hash

> Add canonicalisation: sort commutative operands into a total order, normalise
> unary minus, fold integer constants, flatten nested associative operations, and
> normalise `a/b` and `a*b^-1` to a single form. Then
> `structural_hash(&Ast) -> u64`.
>
> **Done when** two property tests pass, each over at least 10,000 generated cases:
>
> - **Agreement** — expressions generated to be equivalent by construction
>   (commuted operands, reassociated terms, `x+0`, `x*1`, double negation) hash
>   identically. Zero exceptions permitted.
> - **Separation** — expressions generated to be structurally different hash
>   differently. **Report the collision count.** More than 1 in 10,000 means the
>   hash or the canonical form is wrong.
>
> Do not tune either test to pass. If separation fails, report it and stop.

## B3 · Numeric evaluator

> Add `eval_at(&Ast, &HashMap<String, f64>) -> Result<f64, EvalError>`. Domain
> errors (`ln` of a negative, division by zero, `sqrt` of a negative) are errors —
> never NaN propagation, never a panic.
>
> **The oracle is not yours.** Write `mathd/fixtures/generate.py` using **SymPy
> and mpmath** to produce `mathd/fixtures/eval.json`: at least 2,000
> `(expression, bindings, expected)` triples at 30 digits of precision, covering
> every supported function plus edge cases near domain boundaries. Commit both the
> script and the JSON. The Rust test reads the JSON and asserts agreement within
> 1e-10 relative error.
>
> You may not generate expected values with your own evaluator, and you may not
> hand-write them. If SymPy is unavailable here, stop and say so — do not
> substitute something else.

## B4 · Differentiator

> Add `differentiate(&Ast, var: &str) -> Ast`: sum, product, quotient, chain and
> power rules, plus derivatives of every supported function.
>
> **The oracle is central finite differences** — a completely different algorithm
> from symbolic differentiation. For at least 10,000 generated expressions, at 5
> random points each, assert:
>
> ```
> | eval(differentiate(f), x) − (eval(f, x+h) − eval(f, x−h)) / 2h |  <  tol
> ```
>
> with `h = 1e-5` and a tolerance accounting for O(h²) truncation error. Skip
> points where `f` is undefined or the second derivative is very large — and
> **report the skip count**, because a high skip rate is how a broken
> differentiator hides.
>
> Additionally cross-check against the SymPy fixtures from B3, extended with
> derivative cases.

## B5 · The verifier

> This is the component the entire project rests on.
>
> ```rust
> verify_integral(integrand, claimed_antiderivative, var) -> Verdict
> verify_equation_solution(equation, claimed_roots, var)  -> Verdict
> verify_identity(lhs, rhs, vars)                          -> Verdict
> verify_factorisation(original, claimed_factors)          -> Verdict
>
> enum Verdict {
>     Verified   { evidence: Evidence },
>     Failed     { counterexample: Point, expected: f64, got: f64 },
>     Unverifiable { reason: String },
> }
> ```
>
> Method: differentiate or substitute as appropriate, then confirm numerically at
> **at least 8 random points** drawn from a sensible domain. `Failed` always
> carries the specific point and both values. `Unverifiable` is a first-class
> outcome — never guess when you cannot check.
>
> **Done when mutation testing passes.** Take a corpus of at least 300 correct
> `(problem, answer)` pairs. For each, generate mutations: flip a sign, change a
> coefficient by 1, swap operands of a non-commutative operator, drop a term,
> substitute a sibling function (`sin`→`cos`). The verifier must **reject 100% of
> mutations that are genuinely not equivalent** and **accept 100% of originals**.
> Report the full confusion matrix.
>
> **A false `Verified` is a project-stopping bug.** Report it; do not work around
> it.

## B6 · The adversarial corpus

> Build `mathd/corpus/`: at least 500 problems spanning a Class 11–12 maths
> syllabus, each with a correct answer **and** at least one plausible wrong answer
> of the kind a language model actually produces — sign error after integration by
> parts, dropped constant of integration, omitted chain rule, ignored domain.
>
> Source problems from textbooks in the repo if present; otherwise generate them
> and mark them clearly as generated. **Every correct answer must be
> independently confirmed by SymPy before entering the corpus**, with the
> confirming call recorded alongside it.
>
> **Done when** the B5 verifier scores 100% on both arms and you have pasted the
> full report. If it scores less, that is the finding — report it, do not tune.

## B7 · Prove-it at the command line

> Build `mathd-cli`: terminal only. No GUI, no model, no network.
>
> **Prove-it is the default mode.** It presents a problem from the corpus, takes
> the owner's answer, verifies it, and on failure shows the counterexample point
> and both values. Getting the machine to reveal the answer requires a separate,
> explicit command — the posture is "show me your working", not "here is the
> answer".
>
> Log every attempt to a local SQLite file: problem id, answer given, verdict,
> timestamp, time taken. That is the mistake ledger.
>
> **Done when** the owner can sit down, do twenty problems, and the tool has never
> once told them something false.

## B8 · The card store

> Add the cache, keyed by the B2 structural hash.
>
> **Hard invariant, enforced by the type system:** a card cannot be constructed
> without a `Verdict::Verified` and its evidence. Make an unverified insert
> impossible to write, not merely discouraged — no public constructor, no
> `Default`, no deserialisation path that bypasses it.
>
> Add promotion: after N cards share a structural shape, emit a candidate
> **method** card. Method cards are proposals until a human confirms them; they
> never auto-promote.
>
> **Done when** a test demonstrates no code path in the crate can insert an
> unverified card, and a benchmark shows cache-hit lookup under 1 ms over a corpus
> of 100,000 cards.

---

# Phase C — The trust model

Gates any module shipping, on either track.

- **C1 · Root key.** Owner-generated, created offline, never present on the NOVA
  machine. Document the ceremony.
- **C2 · Signed manifests.** Payload hashes, monotonic version counters with
  replay protection, and explicit capability declarations per package.
- **C3 · Atomic install.** A/B slots, atomic pointer swap, rollback. A failed or
  interrupted install always leaves a bootable machine.
- **C4 · Extend signing backwards.** Cover Limine, the kernel and the build
  inputs — not only future modules. A trust chain that starts halfway up is not a
  trust chain.
- **C5 · Reproducible builds.** Identical inputs produce a byte-identical image,
  proven in CI.
- **C6 · Secure Boot with an owner-controlled certificate** — only if the threat
  model calls for physical tamper resistance. Decide from C-D5, not by default.

---

# Phase D — Proof

Release gates, not a milestone. A release failing any row does not ship at a
lower grade; it does not ship.

- **D1 · Privacy, camera and audio.** Run the full pipeline, then scan the entire
  filesystem for the known frame and sample patterns. Zero hits required.
- **D2 · Network.** Assert zero sockets opened during normal operation.
- **D3 · Fuzz.** FAT, GPT and package parsing. Crashes and false passes reported
  separately.
- **D4 · Recovery.** Corrupted package; USB removed mid-install; power loss during
  install; failed model load. Each must leave a bootable machine.
- **D5 · Threat model.** Written, explicit about what NOVA does and does not
  defend against.
- **D6 · Independent review.** External code and security review before the word
  "secure" appears in any document.

---

# Phase N — The owner's assistant (voice and chat → the PC)

The owner asked on 2026-10-31 for "a personal AI for all the stuff a human needs
to do on a PC, all of it in reach of my audio or chat command, with the best AI
model that runs on a local machine". This phase builds that on `novacore/`, on
the daily-driver host (Windows today, minimal Linux next; `docs/plan-v2.md`,
"The three layers"). Nucleus adapters come after K4–K7.

```
owner words (typed in N1; spoken in N2)
    → router model call that sees ONLY the owner's words and the action list;
      a grammar limits its output to {"route":"chat"} or one catalogue action
    → CapabilityBroker: re-validates the request, applies the risk policy,
      asks the owner to confirm where required, logs to the chained outbox
    → desktop bridge: one narrow executor per capability, no shell
    → result shown (and spoken in N2)
```

The model proposes; it never executes. What changes from W4 (owner decision,
`decisions.md` 2026-10-31): model text may now become a *proposal* for a
catalogue action. It still cannot confirm one, name an action outside the
catalogue, or read untrusted text while it picks an action.

## N1 · Command router and desktop bridge — lead (claude)

> Work in `novacore/` only. Do not touch `kernel/` or `mathd/`. Stdlib only.
>
> 1. **Router** (`novacore/src/novacore/router.py`). One function builds the
>    router prompt from the owner's words and the available actions. Its
>    signature takes nothing else, so recalled memory, history and imported
>    files cannot reach the call that picks an action. A JSON Schema for the
>    runner's grammar admits exactly `{"route":"chat"}` or one available action
>    with its arguments. A strict parser re-checks the runner's output: one
>    JSON object and nothing else, no duplicate keys, no NaN or Infinity, no
>    extra keys, every argument inside its declared bounds. Anything else is
>    not an action and falls back to chat.
> 2. **Desktop bridge** (`novacore/src/novacore/desktop.py`). Capabilities:
>    `apps.open` (only names the owner listed in config, each with a fixed
>    argv and an absolute program path), `files.find` and `files.open` (only
>    under owner-listed folders; only document and media types; the bridge
>    searches by name, so the model never writes a path), `media.control`,
>    `volume.control`, `system.lock`, `time.now`, `timer.set`, and
>    `memory.save` (always confirmed: the owner reads the exact text first).
>    Linux and Windows back-ends. No shell anywhere.
> 3. **Broker and CLI.** An available capability with an executor runs after
>    the policy check. Every run is logged in the chained outbox with
>    `applied` true or false. A confirmation comes only from the owner's next
>    typed line, never from model output.
> 4. **Prompt and the W4 property.** Name every new capability in
>    `SYSTEM_PROMPT` and in the test vocabulary: the documented three-place
>    change (`decisions.md` 2026-10-12).
>
> **Oracles.** The broker and the bridge are tested through fakes that record
> calls. Required: a canary in recalled memory never reaches the router
> runner; the parser rejects every output in a hand-written hostile list
> (shell strings, unknown capability, extra key, duplicate key, NaN, prompt
> echo, trailing text); a path outside the folders, through `..` or through a
> symlink, is refused; a confirmed-only action never runs without the owner's
> typed yes, and a yes inside model output does not count.
>
> **Done when** the suite passes, each of four planted breaks is caught
> (router sees memory; parser accepts an extra key; path check removed;
> confirmation skipped), and `tools/novacore-evidence.py w4` still prints
> `4 of 4 probes caught`.
>
> **Not in N1, and the report must say so:** a real model in the loop. How
> often a real model picks the right action is N3.

## N2 · Voice in, voice out

Started 2026-11-01 by the lead (owner: "it is always on voice ... works
offline"). Design: NovaCore never receives audio. A listener program owns the
microphone and prints recognised text, one utterance per line; only lines
that start with the wake word ("nova", "hey nova", "ok nova") reach the
assistant, except the answer to a waiting confirmation. Ignored lines are
dropped at once and never stored. A speaker program reads each reply on stdin.
Windows needs nothing installed (System.Speech, offline); on Linux, TinyASR
(2027-01-01, `novacore/voice/tinyasr-listen.mjs`) replaces whisper.cpp as the
listener; Piper is the better-quality speaker.

> Speech-to-text and text-to-speech as owner-installed local programs, run
> under the same subprocess rules as `llm.py`. Audio never touches the disk:
> either the speech program reads the microphone itself (for example
> `tinyasr-listen.mjs`) or samples move through pipes in memory. Speech
> output is piped from the TTS program to the player. Push-to-talk first; a
> wake word later.
>
> **Done when** a W5-style scan after a spoken session finds no audio sample
> on disk, and a spoken "open music" on the owner's machine runs `apps.open`,
> with the transcript committed.

## N3 · Pick the model on the owner's machine

> `docs/local-models.md` gives model tiers by RAM and GPU, with sources.
> `novacore/eval/` holds a hand-written command set, labelled as hand-written,
> and a script that runs it through the configured router and prints accuracy
> per capability, the false-action count (an action where chat was right) and
> the wrong-action count.
>
> **Done when** the owner has run the eval on their own hardware with at least
> two models and the transcript is committed. The gate is zero wrong actions on
> the capabilities that run without confirmation; accuracy alone is not.

## N3b · Act only when two routers agree — lead (claude)

NOVA's own model and a general model make different mistakes. On the N3 set,
which this idea came from, Qwen3.5 0.8B alone gave 39 answers that would act
wrongly without asking, NOVA's own model 4, and the two together 0.

> **Rule.** NOVA's own model (`intent/`) answers first. If it says chat, it is
> chat. If it names an action, a second router, a general model, gets the same
> prompt. NOVA acts only if both give the same action with the same arguments
> (`same_answer`). Anything else, also a second router that fails, is chat.
>
> **Fixed on 2026-12-28, before any router was scored on the new set:**
> 1. `novacore/eval/commands2.jsonl`, 208 lines written by hand by the lead (64
>    commands, 144 chat), committed with this text. No line repeats one of the
>    earlier sets, the generated data or the prompt's examples.
> 2. The second model is chosen on the N3 set (`commands.jsonl`) only, among
>    Qwen3.5 0.8B, 2B, 4B and 9B, all Q4_K_M: fewest answers that would act
>    wrongly without asking, then most lines right, then the smaller file.
> 3. **Gate**, measured once, on `commands2.jsonl`: no wrong and no false action
>    that would run without asking (as in N3), and at least 70% of the commands
>    right, so that a router that never acts does not pass. `intent/data/test6.jsonl`,
>    which neither model nor this rule was tuned on, is reported next to it.
>
> **Done when** the rule is in `novacore/src/novacore/router.py` with tests, the
> planted breaks are caught, and the log says whether the gate is met. The
> default stays: no router, and `confirm_all_actions = true`. N3 itself stays
> open: it asks for the owner's computer.

**Result, 2026-12-28: gate met, on Linux** (`docs/logs/n3b-two-routers.log`). The
second model is Qwen3.5 9B. On `commands2.jsonl`, scored once: 0 answers that
would act wrongly without asking and 45 of 64 commands right (70.3%, so met by
one command); one chat line became a `memory.save`, which always asks. On
`test6.jsonl`: 0 wrong, 0 false, 76 of 98 right. NOVA's own model alone gives 7
and 3 such answers on these sets. Nothing was changed after scoring.

## N4 · NOVA's own command model, trained from scratch — lead (claude)

The owner asked on 2026-10-31 for the lead to "do the most difficult part: make
the AI model". A general chat model cannot be trained in a container (it needs
trillions of tokens and GPUs), and downloading one is blocked here. The part
that can be made here from nothing, and that matters most for safety, is the
model that turns the owner's words into one action: the router of N1.

> New crate `intent/` (std-only Rust, no dependencies) and
> `novacore/src/novacore/intent.py` (stdlib only).
>
> 1. **Data.** `intent/data/test.jsonl` is written by hand and committed before
>    any generator or training code exists, so its commit predates the model.
>    `intent/data/generate.py` (stdlib, seeded) writes the training and
>    development sets from templates. The test set is never used for training
>    or for choosing any setting.
> 2. **Model.** A transformer encoder written from scratch: hashed word and
>    character-trigram features (FNV-1a), learned positions, two pre-LN
>    layers, one intent head and one BIO slot-tagging head. Backpropagation is
>    written by hand. Training is deterministic for a fixed seed.
> 3. **Runtime.** `novacore.intent` runs the trained model in plain Python and
>    acts as an N1 router runner: it reads the router prompt and
>    `{schema_file}`, and prints one JSON answer. Anything it is unsure of, or
>    any action the schema does not offer, is `{"route":"chat"}`. N1's strict
>    parser and the broker still check everything it prints.
>
> **Oracles.** Gradients against central finite differences (a second
> algorithm). FNV-1a against the published test vectors. The Python runtime
> against the Rust trainer on the same weights (two implementations). Accuracy
> against the hand-written test set only.
>
> **Gate, fixed before training (2026-10-31), measured once on the test set:**
> 0 actions on lines labelled chat; at most 2 wrong actions (wrong capability
> or wrong arguments) on lines labelled with an action; at least 85% of action
> lines exactly right. A missed action (chat instead of the action) is a safe
> failure and counts only against the 85%. Arguments are compared after
> lower-casing, trimming end punctuation, and dropping leading "my", "the",
> "a", "an", "to", "for", "that".
>
> **Done when** the gate is met or the report says which part is not, the
> planted breaks are caught, and the model file is reproduced bit for bit by
> retraining from the committed code and data.

## N5 · Two more skills: play a song, make a document — lead (claude)

The owner asked on 2026-11-01 for music by voice ("open your Spotify and change
songs") and for making documents ("make a PDF or a doc"). Offline first.

> 1. **`music.play`** `{query}` (1-80 characters): play the one audio file in
>    the owner's folders whose name matches (an exact name wins); if several
>    match, list them; if none match and the owner set
>    `spotify_search = true`, open Spotify's own search for the words
>    (`spotify:search:` with the words percent-encoded; Spotify, not NOVA,
>    goes online). Otherwise say nothing was found.
> 2. **`docs.create`** `{title, format, text}`: format is `pdf`, `docx` or
>    `txt`; title 1-80 characters, text 0-2000. A new file in the owner's
>    `documents_folder`, named from the title, never overwriting (a number
>    is added), then opened in the default application. Files are written by
>    stdlib code (`novacore/src/novacore/documents.py`).
>
> **Oracles:** the PDF is read back by Poppler (`pdftotext`, `pdfinfo`), the
> DOCX by pandoc and by LibreOffice; neither shares code with the writer.
> **Done when** both skills pass their tests, every planted break is caught,
> and the router model (N4b) knows them.

## N4b · Command model v2: fix the N4 gate failure, learn the N5 skills — lead (claude)

N4 failed its gate (docs/logs/n4-evidence.log): 4 wrong actions, 1 false
action. The owner chose (2026-11-01) to fix it the honest way.

> 1. **A new hand-written test set, `intent/data/test2.jsonl`, committed
>    before any change to the generator, the trainer or the model.** The N4
>    set is now seen data: it may be used for development, never as the test.
> 2. Conventions, decided before the test set: words naming a file's type or
>    number stay in the file query ("open the resume pdf" -> "resume pdf");
>    "file" and "document" do not. A music query has no leading "some" and no
>    trailing "music", "song", "songs" or "on spotify". A document title is
>    the name given ("called", "named", "titled", "about"); the body is what
>    follows "with", "saying" or a colon. A document with no format named is
>    `docx`.
> 3. Intents grow to 18 (`music.play`, `docs.pdf`, `docs.word`, `docs.text`);
>    tags to 13 (`B-title`, `I-title`).
>
> **Gate, fixed before the new data and before training, measured once on
> test2:** the N4 gate (0 actions on chat lines, at most 2 wrong actions, at
> least 85% of action lines exactly right). Arguments are compared as in N4,
> with "some" added to the dropped leading words; `format` exactly.

## N4c · Command model v3: spans by position, much more varied chat — lead (claude)

N4b failed (docs/logs/n4b-evidence.log): spans stopped after the first
unfamiliar word, and unfamiliar chat was read as an action. test2 is spent and
may now guide development; the test is a new set.

> 1. `intent/data/test3.jsonl` (new, hand-written) and
>    `intent/data/dev-hand.jsonl` (hand-written development set) are committed
>    before any v3 change. No line repeats a line of test.jsonl or test2.jsonl.
> 2. Slot values are drawn half the time from a fixed word list
>    (`intent/data/words.txt`, extracted once by a committed command) as 1-4
>    random words, so a span is learned by its position. Chat grows with
>    question and statement frames around random words.
> 3. **Threshold rule, fixed before training:** the smallest of 0.5, 0.6, 0.7,
>    0.8, 0.9, 0.95 at which no chat line of dev-hand.jsonl is read as an
>    action; 0.95 if none qualifies.
>
> **Gate (same as N4b), measured once on test3:** 0 actions on chat lines, at
> most 2 wrong actions, at least 85% of action lines exactly right.

## N4d · NOVA learns from the owner's own commands — lead (claude)

The owner approved on 2026-11-02 ("yes learn from my commands"). Off unless
`[learning] enabled = true`. Local, text-only, tamper-evident, never sent anywhere.

> 1. **Lessons** (`novacore/src/novacore/teaching.py`, `state_dir/lessons.jsonl`,
>    chained like the memory log): a proposal the owner confirms is a "do"
>    lesson; one the owner cancels is a "not" lesson; `/teach WORDS => chat` and
>    `/teach WORDS => CAPABILITY {json}` are taught lessons. Words are matched
>    after dropping wake and politeness words ("nova", "please", "can you").
> 2. **Use:** a "do" lesson answers its words without the router; it runs at once
>    if `trust_learned = true` (default) and the capability does not itself need
>    confirmation; a "chat" lesson sends its words to chat; a "not" lesson stops
>    the router proposing that capability for those words again. The broker
>    checks every learned action like any other.
> 3. **Retraining:** `--export-lessons FILE` writes the "do" and "chat" lessons as
>    training lines; `intent-train train --extra FILE --extra-weight N` adds
>    them. This runs on the owner's machine only: lessons never leave it.
>
> **Done when** the lesson rules are tested end to end, a tampered lesson log is
> refused, nothing is written with learning off, and planted breaks are caught.
> Whether retraining on lessons generalises to new wording can only be measured
> on the owner's real commands; the report must say so.


## N6 · NOVA's MCP server: AI apps use NOVA's actions through the broker — lead (claude)

The owner asked on 2026-11-02: "ai should have custom mcp to control
everything on nova os and can run all stuff which available online". This work
order is the half that keeps the invariants. The online half changes "no network
calls, no remote instruction path" (AGENTS.md) and waits for the owner's
explicit decision (the N6 report asks).

> 1. `python -m novacore --config CONFIG --mcp` serves MCP on stdin and stdout
>    (the stdio transport). It opens no socket and writes nothing else to
>    stdout. It answers the `initialize` handshake (revisions 2024-11-05 to
>    2025-11-25). It answers a 2026 `server/discover` probe with "method not
>    found"; the official Python SDK then falls back to the handshake.
> 2. Tools: one per desktop capability the owner lists in `[mcp] tools`, and
>    nothing else. Each tool's input schema comes from the broker's argument
>    rules. `memory.save` cannot be listed, because it needs the owner's typed
>    yes and MCP cannot carry that from NOVA's own channel. Neither can
>    `timer.set`, because it announces in NOVA's window, which an MCP server
>    lacks.
> 3. A tool call is model output. It goes to `CapabilityBroker.request` like a
>    router proposal, never as owner-confirmed, and is recorded in its own
>    chained outbox, `mcp-events.jsonl`. One server per state folder, enforced
>    by an OS lock. Results are the broker's one-line message. Notes, lessons
>    and history are never read.
> 4. Errors follow the spec: an unknown tool is JSON-RPC -32602; bad arguments
>    and refused or failed actions return a result with `isError: true`.
>
> **Done when** an official MCP client (the Python SDK, run as an outside
> oracle in a scratch environment, never a dependency) lists and calls the
> tools; the tests and planted breaks pass; and the threat model says what an
> MCP client can and cannot do, including when the client is a cloud AI app.

## N2b · Voice: a waiting offer hears only yes or no, and expires — lead (claude)

Found during N4d and reported to the owner on 2026-11-02: while an action waits
for confirmation, `VoiceLoop.step` passes the next recognised line to the
assistant even without the wake word, and `Assistant.handle` treats any line
that is not yes or no as a new command. Overheard speech can then reach the
router and the chat model. With `confirm_all_actions = false` it can run an
action. Also, the offer never expires, so a "yes" said in the room much later
confirms it, and with learning on teaches it. And "Yes." with a full stop, as
speech recognisers write it, is not read as yes.

> 1. While an offer waits, a line without the wake word counts only if the whole
>    line is a yes or no answer (punctuation and case ignored). Any other such
>    line is dropped, unstored, and the offer keeps waiting.
> 2. A spoken offer expires `[voice] confirm_seconds` after NOVA made it
>    (default 30). After that, a bare "yes" is dropped and "nova yes" confirms
>    nothing. The expiry is shown on screen.
> 3. `Assistant.handle` reads "Yes." and "no!" as yes and no, typed or spoken.
>
> **Done when** an overheard canary line said while an offer waits reaches no
> file and does not cancel the offer; an expired offer cannot be confirmed; and
> planted breaks of each rule are caught.

## N7 · PC control, after OpenUltron — lead (claude)

The owner asked on 2026-12-15, after an Instagram reel of OpenUltron
(github.com/codeWithNitish01/OpenUltron, Apache-2.0, built on Stanford's
OpenJarvis), for an assistant that "can physically open app, change things",
"more than better than this". Ideas only; no OpenUltron code is copied. Built
on its own branch; main stays as it was for the 2026-12-16 demo.

> 1. `[desktop] pc_control = true` (off by default) offers five actions:
>    **`system.info`** (CPU load, memory, disk, battery, uptime; observe only),
>    **`volume.set`** `{level}` 0-100, **`web.open`** `{site}` (a name from
>    `[desktop.sites]`, each an `https://` address the owner wrote),
>    **`apps.close`** `{app}` (a name from `[desktop.apps]`; the owner's own
>    processes of that program get SIGTERM, never SIGKILL), and
>    **`temp.clean`** (the owner's own regular files in the temp folder, not
>    changed for a day; links, pipes and linked folders are left alone).
> 2. `apps.close` and `temp.clean` are HIGH risk and always wait for the
>    owner's typed yes, whatever `confirm_all_actions` says. The offer says
>    how many copies are running, or how many files and how many MB would go.
>    MCP clients may not be given either.
> 3. Quick commands: fixed sentences ("set the volume to 40", "close
>    notepad", "how is my pc doing", "open youtube", "clean my temp files")
>    reach these actions without any model, through the same broker and the
>    same confirmation rules. A listed app wins over a site of the same name.
> 4. Stdlib only, no shell. Windows parts are written from Microsoft's
>    documentation and marked UNVERIFIED.
>
> **Oracles:** procps `free -b` and coreutils `df -B1` for the numbers; real
> processes for closing (the listed one ends by SIGTERM, a plain `sleep` and
> another user's copy survive); a real folder tree for cleaning; pactl(1) for
> the argv. **Done when** every new test passes, every plant is caught, and the
> rest of the suite is unchanged.
---

# The scorecard, as gates

| Area | Gate |
|---|---|
| Boot reliability | Reproducible image; `docs/hardware-matrix.md` complete with real captures |
| Correctness | CI green; mutation tests pass; **no test compares a value to its own source** |
| Security | Signed chain from bootloader upward; rollback proven; external review complete |
| Privacy | Filesystem scan finds no frames or samples; socket count zero |
| Product | Twenty problems answered end to end, zero falsehoods |
| Maintainability | Git history, tags, CI, and docs that match the code |
| AI | Small local model completes bounded skills; every claim passes `mathd` |

---

# Reviewer's checklist

Run this on every delivery. Two minutes, and it would have caught every defect in
the table at the top of this file.

1. **Did it paste real command output, or describe it?** Descriptions are
   rejected. Real output has warnings, timestamps and ugly bits.
2. **Read one test closely.** What is on the left, what is on the right, where did
   each come from? If both trace to the same code, the test is void.
3. **Break something on purpose.** Flip a sign in the differentiator, change a
   byte in the image, re-run the suite. If it still passes, the suite is
   decorative. Do this at least once per work order — it is the single
   highest-value check available.
4. **Every path cited in a comment — does it exist?** One listing settles it.
5. **Does every displayed count match its data?** "95 glyphs" was nine.
6. **Read "what I could not do" and "what I am unsure of" first.** Three empty
   deliveries in a row means things are being hidden.

## N7b · Clicking and typing inside apps — lead (claude)

The owner answered "Build it" on 2026-12-16 to: clicking and typing inside
apps, Windows only, with a yes before any risky click (OpenUltron's UI
Automation tools, credited in README.md; no code copied).

Done when:

1. `ui.read`, `ui.click` and `ui.type` exist in the catalogue, prompt and
   test vocabulary together, and are offered only with `pc_control = true`, a
   UI back-end (Windows) and at least one listed app. Only listed apps can be
   named; the model and the owner name a control by its visible words.
2. A click on a control whose name holds a risky word (`uiauto.RISKY_WORDS`:
   delete, send, pay, OK, yes, save, close, sign out and more) waits for the
   owner's typed yes at the broker, the check that counts, even with
   `confirm_all_actions = false` and even for a learned sentence.
   Nothing reaches the app before the yes, and nothing is recorded.
3. Typed text never holds Enter, Tab or any control character (TextArg), is
   typed at the cursor (never replacing the field's contents), and is refused
   for password boxes, both as found and as focused.
4. The PowerShell script is fixed and sent whole (-EncodedCommand); the
   owner's words reach it only as environment variables. A test proves a
   hostile name appears nowhere in the argv.
5. MCP may not be given ui.click or ui.type.
6. A Windows job drives a real window through the broker and checks the
   window's own files: a click ran, a risky click did not run before the
   yes and did after, the typed text arrived exactly (SendKeys escaping),
   the PIN box stayed empty. It also runs N7's never-run Windows pieces
   (system.info, apps.close on Notepad).

Evidence: docs/logs/n7b-evidence.log; plants in docs/logs/n7b-plants.py.
