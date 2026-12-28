//! Nucleus — the from-scratch kernel of the NOVA local-first AI OS.
//!
//! K3a: boot via Limine, serial + framebuffer + console, CPU exception
//! gates, PS/2 keyboard, an interactive shell, and the new memory layer
//! (frame allocator, own 4-level page tables, kernel heap). `novatest` on
//! the kernel command line (or typed at the prompt) runs both selftest
//! gates and exits cleanly under QEMU for CI.

#![no_std]
#![no_main]
#![forbid(non_ascii_idents)]
// K3+ API surface (ports, extra glyphs, exit helpers) is intentionally ahead
// of its use sites; dead_code is re-enabled per-module as things come online.
#![allow(dead_code)]

#[macro_use]
mod serial;
mod apic;
mod apps;
mod cap;
mod capselftest;
mod console;
mod disk;
mod draw;
mod elf;
mod elfselftest;
mod excselftest;
mod fat;
mod fatselftest;
mod font;
mod fpu;
mod framebuffer;
mod gdt;
mod hda;
mod hdaselftest;
mod heap;
mod idt;
mod keyboard;
mod limine;
mod linux;
mod linuxfs;
mod linuxselftest;
mod linuxthread;
mod memselftest;
mod paging;
mod panic;
mod pci;
mod pmm;
mod ports;
mod proc;
mod qemu_exit;
mod rights;
mod rtc;
mod rtcselftest;
mod sched;
mod shell;
mod test_root_key;
mod trust;
mod trustselftest;
mod uaccess;
mod xhci;
mod xhciselftest;

// Entry point: Limine jumps here with the boot-info pointer in `rdi`
// (System V first argument). Global asm keeps us on the stable toolchain.
core::arch::global_asm!(
    ".globl _start",
    "_start:",
    "and rsp, -16",
    "call {kmain}",
    "ud2",
    kmain = sym kmain
);

#[no_mangle]
extern "sysv64" fn kmain(_boot_info: *const u64) -> ! {
    serial::init();

    sprintln!();
    sprintln!("NOVA/Nucleus K3 boot report");
    sprintln!("==========================");
    sprintln!(
        "kernel:      nucleus {} ({})",
        env!("CARGO_PKG_VERSION"),
        build_profile()
    );
    sprintln!("arch:        x86-64, Limine boot protocol base revision 3");

    if limine::base_revision_supported() {
        sprintln!("base rev:    accepted by bootloader");
    } else {
        sprintln!("base rev:    NOT accepted (older bootloader?)");
    }

    if let Some((phys, virt)) = limine::executable_address() {
        sprintln!("loaded at:   phys={:#x} virt={:#x}", phys, virt);
    }
    if let Some(cmd) = limine::cmdline() {
        sprintln!("cmdline:     {}", cmd);
    }
    let autotest = limine::cmdline()
        .map(|c| c.split_whitespace().any(|t| t == "novatest"))
        .unwrap_or(false);

    // Memory map summary (usable / total).
    let mut usable: u64 = 0;
    let mut total: u64 = 0;
    let mut entries: u32 = 0;
    limine::for_each_memmap_entry(|e| {
        entries += 1;
        total += e.length;
        if e.ty == limine::MEMMAP_USABLE {
            usable += e.length;
        }
    });
    sprintln!(
        "memory:      {} entries, usable {} KiB / {} KiB",
        entries,
        usable / 1024,
        total / 1024
    );

    // GDT + TSS first: the exception gates reference its code selector, and
    // the #DF/#MC gates reference its IST stacks.
    gdt::init();
    sprintln!("gdt:         kernel GDT + TSS loaded (IST1=#DF, IST2=#MC, IST3=#PF)");

    // CPU exception gates go up before we touch anything adventurous.
    idt::init();
    sprintln!("idt:         all 32 exception gates armed");

    // K6-20: before any page table entry of ours.
    rights::init();

    // The memory layer (K3a): frame allocator from the Limine map, then our
    // own page tables built while Limine's are still live. Both run before
    // the exception selftest so the memory selftest can exercise the whole
    // stack in the same boot.
    // Limine gave us a 4 MiB stack; record the two 2 MiB windows that cover
    // it so the selftest can prove the allocator never hands them out.
    memselftest::capture_boot_stack(memselftest::read_rsp());
    pmm::init();
    paging::init();

    // K2 work-order gate (docs/work-orders.md, Phase A): every exception
    // vector deliberately triggered by a test. Runs only under the
    // `novatest` command line; any failed check exits 35, so CI can never
    // mistake a broken gate for a passing boot (which exits 33).
    if autotest {
        let (passed, failed) = excselftest::run();
        if failed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} exception-gate checks failed",
                failed,
                passed + failed
            );
            qemu_exit::failure();
        }

        // K3 memory gate phases 1-2 BEFORE the CR3 switch: the PMM works
        // through the direct map and the page-table checks are software
        // walks over our own tables, so neither needs the CPU to see our
        // mappings yet. The heap window lives under the kernel-managed PML4
        // slot, which the CPU can only reach after the switch - so the heap
        // and phases 3-4 follow paging::activate() below.
        memselftest::phase1();
        memselftest::phase2();
    }

    // Switch CR3 to the page tables WE built. Inherited PML4 entries keep
    // the kernel, direct map, and framebuffer alive across the switch.
    paging::activate();

    // The heap window needs the new CR3 (its PML4 slot exists only in our
    // tables), so the heap comes up immediately after the switch. Then the
    // K3b boot-stack guard: the page below the stack is mapped not-present
    // on every boot, so an overflow faults (#PF) instead of silently
    // corrupting memory. Runs before any deep call stacks exist.
    heap::init();
    memselftest::install_boot_guard();

    if autotest {
        memselftest::phase3();
        memselftest::phase4();
        memselftest::phase5();
        let (passed, failed) = memselftest::summary();
        if failed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} memory-gate checks failed",
                failed,
                passed + failed
            );
            qemu_exit::failure();
        }
    }

    // Initialize Local APIC and mask legacy 8259 PIC (K4-T).
    apic::init();
    // K6-8: the `syscall` instruction, for Linux programs.
    linux::init();
    fpu::init();

    if autotest {
        // K3 FAT32 gate: mounts the corpus module and checks entries,
        // contents and mdir-format listings (see fatselftest.rs for the
        // oracle layering).
        fatselftest::run();
        let (passed, failed) = fatselftest::summary();
        if failed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} fat-gate checks failed",
                failed,
                passed + failed
            );
            qemu_exit::failure();
        }

        // K3 RTC gate: the wall clock through ports 0x70/0x71, decoded per
        // the chip's own status registers and cross-checked against hand
        // golden tables; the epoch evidence line it prints is bracketed
        // against the host clock by kernel/scripts/test-rtc.sh (stage 10).
        rtcselftest::run();
        let (passed, failed) = rtcselftest::summary();
        if failed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} rtc-gate checks failed",
                failed,
                passed + failed
            );
            qemu_exit::failure();
        }

        // K4 capability gate: the deny-by-default capability table. The
        // named scenario in capselftest.rs IS the K4 done-when: a subject
        // whose manifest declares only fs:read attempts the camera and is
        // denied. The host-side vocabulary oracle is
        // kernel/scripts/test-cap.sh (check stage 11).
        capselftest::run();
        let (passed, failed) = capselftest::summary();
        if failed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} cap-gate checks failed",
                failed,
                passed + failed
            );
            qemu_exit::failure();
        }

        // K4b loader gate: parse/validate/stage of the committed ELF64
        // fixture (and its negatives), with staged-byte readback diffed
        // against the host oracle's committed digest. The harness that
        // runs the host side is kernel/scripts/test-elf64.sh (stage 13).
        elfselftest::run();
        trustselftest::run();
        let (tpassed, tfailed) = trustselftest::summary();
        if tfailed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} trust-gate checks failed",
                tfailed,
                tpassed + tfailed
            );
            qemu_exit::failure();
        }
        let (passed, failed) = elfselftest::summary();
        if failed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} elf-gate checks failed",
                failed,
                passed + failed
            );
            qemu_exit::failure();
        }

        // K6-8 gate: real static Linux programs in ring 3. The host side is
        // tools/check-k6-run.py (check stage 8b).
        let (lpassed, lfailed) = linuxselftest::run();
        if lfailed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} linux-gate checks failed",
                lfailed,
                lpassed + lfailed
            );
            qemu_exit::failure();
        }

        // K5a USB gate: xHCI and USB mass storage over PCI, reading FAT32 directly over USB.
        // It wants the corpus on the pendrive, so not in an image that lists its own runs
        // (linuxselftest.rs), which may have another one.
        if limine::first_module_matching("/RUNS.TXT").is_none() {
            xhciselftest::run();
        }
        let (upassed, ufailed) = xhciselftest::summary();
        if ufailed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} usb-gate checks failed",
                ufailed,
                upassed + ufailed
            );
            qemu_exit::failure();
        }

        // K5c Audio output gate: Intel HDA output driver playing generated 440 Hz tone.
        hdaselftest::run();
        let (hpassed, hfailed) = hdaselftest::summary();
        if hfailed != 0 {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} of {} hda-gate checks failed",
                hfailed,
                hpassed + hfailed
            );
            qemu_exit::failure();
        }
    }

    // Framebuffer.
    let fb_info = match limine::first_framebuffer() {
        Some(info) => info,
        None => shell::run_headless("no framebuffer"),
    };
    sprintln!(
        "framebuffer: {}x{} @ {}bpp, pitch={}, model={}",
        fb_info.width,
        fb_info.height,
        fb_info.bpp,
        fb_info.pitch,
        if fb_info.memory_model == 1 {
            "RGB"
        } else {
            "other"
        }
    );

    let fb = match framebuffer::Framebuffer::from_info(&fb_info) {
        Some(fb) => fb,
        None => shell::run_headless("unsupported framebuffer mode"),
    };
    panic::set_framebuffer(fb);

    // Structural sanity check on the embedded atlas: not a comparison against
    // its own source (that can never fail), but invariants that catch truncation
    // and bit rot. The byte-exact oracle is tests/test_font_ref.py at build time.
    let font_problems = font::verify_against_reference();
    if font_problems == 0 {
        sprintln!(
            "font:        embedded 8x8 atlas structurally valid ({} glyphs)",
            font::GLYPH_COUNT
        );
    } else {
        sprintln!(
            "font:        {} GLYPH TABLE PROBLEMS - regenerate via tools/gen-font.py",
            font_problems
        );
        // Under `novatest` a broken atlas fails the selftest (exit 35), like
        // every other gate; on a normal boot it stays a warning (R7).
        if autotest {
            sprintln!(
                "NOVA_SELFTEST_FAILED: {} font-table problems",
                font_problems
            );
            qemu_exit::failure();
        }
    }

    // Boot art fills the top half; the console takes over below it.
    fb.clear(&framebuffer::BG_COLOR);
    draw::draw_logo(&fb, &font::FONT);
    draw::draw_boot_line(&fb, &font::FONT, "NOVA Nucleus K3 - kernel is alive");
    draw::draw_version_tag(
        &fb,
        &font::FONT,
        concat!("nucleus ", env!("CARGO_PKG_VERSION"), " (K3b)"),
    );

    // Reserve the art region for the console's scroll region.
    let art_rows = (fb.height / 2 + 64) / console::CELL_H + 1;
    let mut con = console::Console::new(fb, &font::FONT, art_rows as usize);
    con.draw_status("NOVA Nucleus K2 - ready");

    // Memory map detail comes last so the serial log reads top-down.
    limine::for_each_memmap_entry(|e| {
        sprintln!(
            "  memmap:    base={:#018x} len={:#x} {}",
            e.base,
            e.length,
            limine::memmap_type_name(e.ty)
        );
    });

    sprintln!("NOVA_BOOT_OK");

    // Keyboard last: once the shell runs, the console is live.
    let mut kb = keyboard::Keyboard::new();
    kb.raw_echo = limine::cmdline()
        .map(|c| c.split_whitespace().any(|t| t == "novaraw"))
        .unwrap_or(false);
    kb.init();
    sprintln!("keyboard:    PS/2 poller ready");

    shell::run(&mut kb, con, autotest);
}

fn build_profile() -> &'static str {
    if cfg!(debug_assertions) {
        "debug"
    } else {
        "release"
    }
}
