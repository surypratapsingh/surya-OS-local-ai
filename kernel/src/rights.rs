//! K6-20: the rights the processor can enforce between programs and the kernel.
//!
//! - NX: a page that is not code cannot run (Intel SDM Vol. 3, 4.6.1). Which
//!   pages of a program are code: `paging::Access`.
//! - SMEP: the kernel cannot run a program's page. Nothing here ever should, so
//!   an attempt is a bug or an attack, and faults.
//! - SMAP: the kernel cannot read or write a program's page by the program's own
//!   address. It never does: `proc::copy_from_user` and `copy_to_user` check the
//!   page's rights and then use the direct map. A program could switch SMAP off
//!   with the AC flag; every way into the kernel clears that flag (idt.rs, and
//!   SFMASK in linux.rs).
//! - UMIP: a program cannot ask where the kernel's descriptor tables are.
//!
//! What the processor does not have stays off, and the boot report says so.

use core::arch::asm;
use core::arch::x86_64::{__cpuid, __cpuid_count};
use core::ptr::{addr_of, addr_of_mut};

const MSR_EFER: u32 = 0xC000_0080;
const EFER_NXE: u64 = 1 << 11;
const CR4_UMIP: u64 = 1 << 11;
const CR4_SMEP: u64 = 1 << 20;
const CR4_SMAP: u64 = 1 << 21;
/// RFLAGS: direction, alignment check.
const DF: u64 = 1 << 10;
const AC: u64 = 1 << 18;

#[derive(Clone, Copy)]
pub struct Rights {
    pub nx: bool,
    pub smep: bool,
    pub smap: bool,
    pub umip: bool,
}

static mut ON: Rights = Rights {
    nx: false,
    smep: false,
    smap: false,
    umip: false,
};

/// Before the first page table entry with the NX bit: without EFER.NXE that bit
/// is reserved and the entry faults.
pub fn init() {
    let max = __cpuid(0).eax;
    let max_ext = __cpuid(0x8000_0000).eax;
    let more = if max >= 7 {
        __cpuid_count(7, 0)
    } else {
        __cpuid(0)
    };
    let has = |bit: bool| max >= 7 && bit;
    let on = Rights {
        nx: max_ext >= 0x8000_0001 && __cpuid(0x8000_0001).edx & (1 << 20) != 0,
        smep: has(more.ebx & (1 << 7) != 0),
        smap: has(more.ebx & (1 << 20) != 0),
        umip: has(more.ecx & (1 << 2) != 0),
    };
    unsafe {
        if on.nx {
            crate::proc::wrmsr(MSR_EFER, crate::proc::rdmsr(MSR_EFER) | EFER_NXE);
        }
        let mut cr4: u64;
        asm!("mov {}, cr4", out(reg) cr4, options(nomem, nostack));
        for (has, bit) in [
            (on.smep, CR4_SMEP),
            (on.smap, CR4_SMAP),
            (on.umip, CR4_UMIP),
        ] {
            if has {
                cr4 |= bit;
            }
        }
        asm!("mov cr4, {}", in(reg) cr4, options(nostack));
        *addr_of_mut!(ON) = on;
    }
    let word = |on| if on { "on" } else { "NOT on this processor" };
    sprintln!(
        "rights:      NX {}; SMEP {}; SMAP {}; UMIP {}",
        word(on.nx),
        word(on.smep),
        word(on.smap),
        word(on.umip)
    );
}

pub fn on() -> Rights {
    unsafe { *addr_of!(ON) }
}

/// The ways from a program into the kernel.
#[derive(Clone, Copy)]
pub enum Way {
    Int80 = 0,
    Syscall = 1,
    Timer = 2,
    Fault = 3,
}

/// Per way: how often, and which of DF and AC were ever still set.
static mut ENTRIES: [(u64, u64); 4] = [(0, 0); 4];

/// Called first thing in the Rust code behind each way in. The self-test below
/// reads what it noted; it costs one read of the flags.
#[inline]
pub fn entered(way: Way) {
    let flags: u64;
    unsafe {
        asm!("pushfq", "pop {}", out(reg) flags, options(preserves_flags));
        let entry = &mut (*addr_of_mut!(ENTRIES))[way as usize];
        entry.0 += 1;
        entry.1 |= flags & (DF | AC);
    }
}

pub fn entries(way: Way) -> (u64, u64) {
    unsafe { (*addr_of!(ENTRIES))[way as usize] }
}

/// Two free pages of the lower half, in the kernel's own address space.
const PROBE: u64 = 0x007E_0000;

/// The kernel itself touches a page that belongs to a program.
pub fn selftest(check: &mut dyn FnMut(bool, &str)) {
    use crate::paging::{self, Access};
    use crate::{idt, limine, pmm};
    let (Some(hhdm), Some(page), Some(next)) = (
        limine::hhdm_offset(),
        pmm::alloc_frame(),
        pmm::alloc_frame(),
    ) else {
        return check(false, "no memory for the probe of SMEP and SMAP");
    };
    let cr3 = paging::current_cr3();
    unsafe {
        // The last 3 bytes of the first page: nop, nop, nop; the second one: ret.
        core::ptr::write_bytes((hhdm + page) as *mut u8, 0x90, 4096);
        core::ptr::write_bytes((hhdm + next) as *mut u8, 0xC3, 4096);
    }
    let mapped = paging::map_user_page(cr3, PROBE, page, Access::Execute).is_ok()
        && paging::map_user_page(cr3, PROBE + 4096, next, Access::Execute).is_ok();
    // The kernel may run the second page; a fault skips the 3 bytes before it
    // (idt::ADVANCE_TABLE).
    paging::hide_user_page(cr3, PROBE + 4096);
    // No probe may be `readonly` or `nomem`: the fault writes idt.rs's record.
    let probe = |fire: &dyn Fn()| {
        let _ = idt::native_seen(14);
        idt::set_resume_mode(true);
        fire();
        idt::set_resume_mode(false);
        let what = idt::native_details(14);
        let _ = idt::native_seen(14);
        what
    };
    let on = on();
    if on.smep {
        let got = probe(&|| unsafe {
            asm!("call {}", in(reg) PROBE + 4093, clobber_abi("sysv64"));
        });
        // Present, supervisor, instruction fetch (SDM Vol. 3, 4.7).
        check(
            mapped && got == Some((0x11, PROBE + 4093)),
            "the kernel cannot run a program's page (SMEP)",
        );
    } else {
        sprintln!("linux gate:  SKIP SMEP: this processor does not have it");
    }
    if on.smap {
        let got = probe(&|| unsafe {
            asm!("mov rax, [rax]", inout("rax") PROBE => _, options(nostack));
        });
        check(
            mapped && got == Some((0x1, PROBE)),
            "the kernel cannot read a program's page by its address (SMAP)",
        );
        let got = probe(&|| unsafe {
            // The probe's page is not writable; that alone would be the same
            // fault, so give the right to write first.
            let _ = paging::map_user_page(cr3, PROBE, page, Access::Write);
            paging::tlb_flush_all();
            asm!("mov [rax], rcx", in("rax") PROBE, in("rcx") 0u64, options(nostack));
        });
        check(
            mapped && got == Some((0x3, PROBE)),
            "the kernel cannot write a program's page by its address (SMAP)",
        );
    } else {
        sprintln!("linux gate:  SKIP SMAP: this processor does not have it");
    }
    paging::unmap_user_page(cr3, PROBE);
    paging::unmap_user_page(cr3, PROBE + 4096);
}
