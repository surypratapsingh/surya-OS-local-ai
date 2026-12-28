# NOVA v0.1.0-rc1 (release candidate)

Status: candidate, not yet tagged. The tag `v0.1.0-rc1` goes on the `main` commit that merges this file, after the owner says yes. This file changes only docs, so the images below are the images of that commit; the `repro` run on it must print the same two hashes, or the tag waits.

Built from: `main` at `84828ed` (2026-12-13), the merge of PR #16. Toolchain: Rust 1.98.1 (pinned in `rust-toolchain.toml`), Limine v12.9.0.

## Image hashes (SHA-256)

| Artifact | SHA-256 | Where it was measured |
|---|---|---|
| `build/nova.hdd` (release image, BIOS and UEFI) | `ee1576670c81dfb365f7f4ed8df7928aa467d188bccca7c1c18512271aed15be` | `repro` run 49102884522: ubuntu-latest and windows-latest, `IDENTICAL`; a third build on a separate Linux cloud machine on 2026-12-13 gave the same hash |
| Kernel ELF `kernel/target/x86_64-unknown-none/release/nucleus` | `2eb4827aa3a26c6209f35a47d8564b9dce22ddf64f34480822710ad9f3e46cd2` | same three builds, `IDENTICAL` |
| `build/nova-selftest.hdd` (test image, `--features qemu-exit`) | `9fba5e321336fc7788b05c37c80c821b70d10fde18d45c5515ef00ad5fccc45b` | the cloud build only; `repro` does not hash it, so treat this one as unconfirmed |

Never ship `nova-selftest.hdd` to a user: its kernel can power the machine off on a guest write to port `0x501`.

## CI on 84828ed

- `check` run 49102884539: `check: ALL PASSED`, 15 of 15 stages. Boots: SeaBIOS/hdd, OVMF/hdd, SeaBIOS/selftest, OVMF/selftest all PASS, 440 Hz tone verified on both selftests. Extract: `docs/logs/ci-49102884539-boot.log`. **Correction 2026-12-28:** the two `OVMF` boots of this list ran under SeaBIOS, because the script did not pass the UEFI firmware (`docs/logs/uefi-boots.log`). This image itself has not been booted under UEFI; images installed from the same kernel sources were, by the update tests of the same run (`split-root-committed/OVMF`, `installed-r2/OVMF`).
- `repro` run 49102884522: Linux and Windows builds byte-identical (table above).
- `mathd` run 47351953036 (on 1e58639): success. The `mathd/` tree is identical on 1e58639 and 84828ed (tree `952bfab`), so the workflow did not need to run again.

## What is in this candidate

- **Nucleus kernel** (Rust, `no_std`, x86-64) booted by Limine from one image on BIOS and UEFI. Shell `nova>` with `help`, `clear`, `mem`, `time`, `ver`, `reboot`, `halt`. In-kernel SHA-256/512 and Ed25519 verifier, capability gate, ELF64 loader, PS/2 keyboard, HD Audio tone, USB mass storage read.
- **Trust and update tools** (`tools/`, Python stdlib only): signed manifests with replay and rollback protection, nesting-depth limit on manifest JSON (G1 fix, PR #20), A/B atomic install with a power-loss sweep, disk verifier and fuzzers.
- **mathd** (Rust, std only): parser, canonicaliser, evaluator, differentiator, verifier with strict domains (`ln(x^2) = 2*ln(x)` is Failed, Domain Mismatch), SymPy-checked corpus, type-enforced card store, `mathd-cli` Prove-it mode.
- **novacore** (Python stdlib only): local companion runtime, needs a local llama.cpp model to talk.

## Known limits (not in this candidate)

- **G3, K6 gate:** mathd test binaries do not yet run under Nucleus.
- **G4, N-series** (router, voice, MCP, desktop actions): merged with `main` on branch `int/n-series` (55a40fd); not in `main` because its N4c gate test fails on purpose until a router meets the gate. Owner decision.
- **C1 root key:** the owner has not generated it, so images are not signed by a production root.
- **W3 real hardware, D6 external security review:** owner-only, not done.
- Ring 0 only: no user-mode isolation yet.

## How to check an image yourself

```
bash scripts/build-disk.sh release
sha256sum build/nova.hdd
bash kernel/scripts/test-boot.sh hdd
```
