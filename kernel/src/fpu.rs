//! K6-18: the x87, SSE and AVX registers of the programs.
//!
//! The kernel is compiled without any of them (target x86_64-unknown-none), so
//! they only change hands where programs do: a new program starts with fresh
//! ones (`reset`), and a thread keeps its own while others run (`save` and
//! `restore`, linuxthread.rs). The exception entry in idt.rs saves the first 512
//! bytes once more for the self-test's handlers; that leaves the upper halves of
//! the AVX registers alone.
//!
//! With AVX, XSAVE and XRSTOR move the state, without it FXSAVE and FXRSTOR.
//! Larger registers (AVX-512, AMX) stay off: XCR0 tells programs so, and using
//! them is an invalid instruction.
//!
//! Reference: Intel SDM Vol. 1, chapter 13; section numbers below are its.

use core::arch::asm;
use core::arch::x86_64::{__cpuid, __cpuid_count};
use core::ptr::addr_of_mut;

/// The legacy region, the header and the upper halves of 16 AVX registers
/// (13.4).
const AREA: usize = 512 + 64 + 256;
/// XCR0 and the instruction mask: x87, SSE, AVX (13.1).
const COMPONENTS: u32 = 0b111;
const CR4_OSXSAVE: u64 = 1 << 18;

/// XSAVE wants a multiple of 64, FXSAVE one of 16. All zero is a valid place to
/// save to: the header's reserved bytes must be 0 to restore (13.8.1).
#[repr(C, align(64))]
#[derive(Clone, Copy)]
pub struct Registers([u8; AREA]);

pub const EMPTY: Registers = Registers([0; AREA]);

/// What a program starts with (System V ABI, x86-64, 3.4.1): FCW 0x37F, MXCSR
/// 0x1F80, everything else 0. The header says that no component is saved here,
/// so XRSTOR gives each its initial state, and only MXCSR comes from the area.
const START: Registers = {
    let mut area = [0; AREA];
    area[0] = 0x7F;
    area[1] = 0x03;
    area[24] = 0x80;
    area[25] = 0x1F;
    Registers(area)
};

static mut AVX: bool = false;

/// Whether the processor has AVX and says so the way this file expects.
fn cpu_has_avx() -> bool {
    let has = __cpuid(1).ecx;
    if has & (1 << 26) == 0 || has & (1 << 28) == 0 {
        return false; // XSAVE, AVX
    }
    // Where the upper halves are saved, and how many bytes (13.4.3).
    let upper = __cpuid_count(0xD, 2);
    (upper.ebx, upper.eax) == (512 + 64, 256)
}

/// Programs see by CPUID and XGETBV what is on (13.2, 13.3).
pub fn init() {
    let avx = cpu_has_avx();
    unsafe {
        let mut cr4: u64;
        asm!("mov {}, cr4", out(reg) cr4, options(nomem, nostack));
        // Off without AVX, also where the firmware had left it on.
        cr4 = cr4 & !CR4_OSXSAVE | if avx { CR4_OSXSAVE } else { 0 };
        asm!("mov cr4, {}", in(reg) cr4, options(nomem, nostack));
        if avx {
            asm!("xsetbv", in("ecx") 0, in("eax") COMPONENTS, in("edx") 0, options(nomem, nostack));
        }
        *addr_of_mut!(AVX) = avx;
    }
}

pub fn avx() -> bool {
    unsafe { AVX }
}

pub fn save(to: &mut Registers) {
    let area = to.0.as_mut_ptr();
    unsafe {
        if AVX {
            asm!("xsave64 [{}]", in(reg) area, in("eax") COMPONENTS, in("edx") 0, options(nostack));
        } else {
            asm!("fxsave64 [{}]", in(reg) area, options(nostack));
        }
    }
}

pub fn restore(from: &Registers) {
    let area = from.0.as_ptr();
    unsafe {
        if AVX {
            asm!("xrstor64 [{}]", in(reg) area, in("eax") COMPONENTS, in("edx") 0, options(nostack, readonly));
        } else {
            asm!("fxrstor64 [{}]", in(reg) area, options(nostack, readonly));
        }
    }
}

/// Before a program starts: nothing of the last one is left.
pub fn reset() {
    restore(&START);
}
