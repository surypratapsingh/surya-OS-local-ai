//! K6-18: does every thread and every program have its own AVX registers? Like
//! the other probes it says what it saw, and tools/check-k6-run.py runs the
//! same file on Linux and compares. It needs a processor with AVX, and it starts
//! itself again with a word as the argument.

use std::arch::asm;
use std::sync::Barrier;
use std::thread;

/// What one thread keeps in registers: 16 AVX registers, a number on the x87
/// stack, and the two control words (which round differently in each thread).
#[repr(C, align(32))]
#[derive(Clone, Copy, PartialEq)]
struct Held {
    ymm: [[u8; 32]; 16],
    x87: i64,
    mxcsr: u32,
    fcw: u16,
}

const NOTHING: Held = Held { ymm: [[0; 32]; 16], x87: 0, mxcsr: 0, fcw: 0 };

fn pattern(seed: u8) -> Held {
    let mut held = NOTHING;
    for (i, register) in held.ymm.iter_mut().enumerate() {
        for (j, byte) in register.iter_mut().enumerate() {
            *byte = seed ^ (i * 32 + j) as u8;
        }
    }
    held.x87 = seed as i64 * 1_000_000_007;
    // Rounding control: bits 13 and 14 of MXCSR, 10 and 11 of the control word.
    held.mxcsr = 0x1F80 | (seed as u32 & 3) << 13;
    held.fcw = 0x37F | (seed as u16 & 3) << 10;
    held
}

/// Load `held`, spend `rounds` rounds of `spin` steps and a sched_yield, and
/// store what the registers hold then. All in one piece of assembly, so that no
/// compiled code comes between.
#[inline(never)]
fn hold(held: &Held, rounds: u64, spin: u64) -> Held {
    let mut after = NOTHING;
    unsafe {
        asm!(
            "ldmxcsr [{from} + 520]", "fldcw [{from} + 524]", "fild qword ptr [{from} + 512]",
            "vmovdqa ymm0, [{from}]", "vmovdqa ymm1, [{from} + 32]",
            "vmovdqa ymm2, [{from} + 64]", "vmovdqa ymm3, [{from} + 96]",
            "vmovdqa ymm4, [{from} + 128]", "vmovdqa ymm5, [{from} + 160]",
            "vmovdqa ymm6, [{from} + 192]", "vmovdqa ymm7, [{from} + 224]",
            "vmovdqa ymm8, [{from} + 256]", "vmovdqa ymm9, [{from} + 288]",
            "vmovdqa ymm10, [{from} + 320]", "vmovdqa ymm11, [{from} + 352]",
            "vmovdqa ymm12, [{from} + 384]", "vmovdqa ymm13, [{from} + 416]",
            "vmovdqa ymm14, [{from} + 448]", "vmovdqa ymm15, [{from} + 480]",
            "2:", "mov {left}, {spin}",
            "3:", "dec {left}", "jnz 3b",
            "mov eax, 24", "syscall", // sched_yield
            "dec {rounds}", "jnz 2b",
            "vmovdqa [{to}], ymm0", "vmovdqa [{to} + 32], ymm1",
            "vmovdqa [{to} + 64], ymm2", "vmovdqa [{to} + 96], ymm3",
            "vmovdqa [{to} + 128], ymm4", "vmovdqa [{to} + 160], ymm5",
            "vmovdqa [{to} + 192], ymm6", "vmovdqa [{to} + 224], ymm7",
            "vmovdqa [{to} + 256], ymm8", "vmovdqa [{to} + 288], ymm9",
            "vmovdqa [{to} + 320], ymm10", "vmovdqa [{to} + 352], ymm11",
            "vmovdqa [{to} + 384], ymm12", "vmovdqa [{to} + 416], ymm13",
            "vmovdqa [{to} + 448], ymm14", "vmovdqa [{to} + 480], ymm15",
            "stmxcsr [{to} + 520]", "fnstcw [{to} + 524]", "fistp qword ptr [{to} + 512]",
            "fldcw [{usual} + 4]", "ldmxcsr [{usual}]", "vzeroupper",
            from = in(reg) held, to = in(reg) &mut after, usual = in(reg) &[0x1F80u32, 0x37F],
            rounds = inout(reg) rounds => _, spin = in(reg) spin, left = out(reg) _,
            out("rax") _, out("rcx") _, out("r11") _,
            out("ymm0") _, out("ymm1") _, out("ymm2") _, out("ymm3") _, out("ymm4") _, out("ymm5") _,
            out("ymm6") _, out("ymm7") _, out("ymm8") _, out("ymm9") _, out("ymm10") _, out("ymm11") _,
            out("ymm12") _, out("ymm13") _, out("ymm14") _, out("ymm15") _,
            out("st(0)") _, out("st(1)") _, out("st(2)") _, out("st(3)") _,
            out("st(4)") _, out("st(5)") _, out("st(6)") _, out("st(7)") _,
            options(nostack),
        );
    }
    after
}

/// How many bytes of the upper halves are not 0.
#[inline(never)]
fn upper_halves() -> usize {
    let mut upper = [[0u8; 16]; 16];
    unsafe {
        asm!(
            "vextractf128 [{0}], ymm0, 1", "vextractf128 [{0} + 16], ymm1, 1",
            "vextractf128 [{0} + 32], ymm2, 1", "vextractf128 [{0} + 48], ymm3, 1",
            "vextractf128 [{0} + 64], ymm4, 1", "vextractf128 [{0} + 80], ymm5, 1",
            "vextractf128 [{0} + 96], ymm6, 1", "vextractf128 [{0} + 112], ymm7, 1",
            "vextractf128 [{0} + 128], ymm8, 1", "vextractf128 [{0} + 144], ymm9, 1",
            "vextractf128 [{0} + 160], ymm10, 1", "vextractf128 [{0} + 176], ymm11, 1",
            "vextractf128 [{0} + 192], ymm12, 1", "vextractf128 [{0} + 208], ymm13, 1",
            "vextractf128 [{0} + 224], ymm14, 1", "vextractf128 [{0} + 240], ymm15, 1",
            in(reg) &mut upper, options(nostack),
        );
    }
    upper.iter().flatten().filter(|&&b| b != 0).count()
}

/// MXCSR and the x87 control word.
fn control() -> (u32, u16) {
    let (mut mxcsr, mut fcw) = (0, 0);
    unsafe {
        asm!("stmxcsr [{}]", "fnstcw [{}]", in(reg) &mut mxcsr, in(reg) &mut fcw, options(nostack));
    }
    (mxcsr, fcw)
}

fn set_control(mxcsr: u32, fcw: u16) {
    unsafe { asm!("ldmxcsr [{}]", "fldcw [{}]", in(reg) &mxcsr, in(reg) &fcw, options(nostack)) };
}

/// End, or become this program again, with every register full.
fn leave_full(call: u64, a: [u64; 3]) -> ! {
    unsafe {
        asm!(
            "vmovdqa ymm0, [{0}]", "vmovdqa ymm1, [{0}]", "vmovdqa ymm2, [{0}]", "vmovdqa ymm3, [{0}]",
            "vmovdqa ymm4, [{0}]", "vmovdqa ymm5, [{0}]", "vmovdqa ymm6, [{0}]", "vmovdqa ymm7, [{0}]",
            "vmovdqa ymm8, [{0}]", "vmovdqa ymm9, [{0}]", "vmovdqa ymm10, [{0}]", "vmovdqa ymm11, [{0}]",
            "vmovdqa ymm12, [{0}]", "vmovdqa ymm13, [{0}]", "vmovdqa ymm14, [{0}]", "vmovdqa ymm15, [{0}]",
            "syscall", "ud2",
            in(reg) &pattern(0xA5), in("rax") call, in("rdi") a[0], in("rsi") a[1], in("rdx") a[2],
            options(noreturn),
        );
    }
}

fn main() {
    if !std::arch::is_x86_feature_detected!("avx") {
        println!("no AVX");
        return;
    }
    // Compiled code here uses SSE only, which leaves the upper halves alone.
    let (upper, (mxcsr, fcw)) = (upper_halves(), control());
    let word = std::env::args().nth(1).unwrap_or_default();
    println!("at the start: {upper} bytes in the upper halves, control words {mxcsr:x} {fcw:x} {word}");
    if !word.is_empty() {
        leave_full(231, [0; 3]); // exit_group(0)
    }

    set_control(0x7F80, 0xF7F); // round toward zero
    let inherited = thread::spawn(control).join().unwrap();
    set_control(mxcsr, fcw);
    println!("control words of a new thread: {inherited:x?}");

    for (what, rounds, spin) in [("given up", 2_000, 1), ("taken away", 1, 10_000_000)] {
        let together = Barrier::new(6);
        let kept: Vec<bool> = thread::scope(|s| {
            let threads: Vec<_> = (0..6u8).map(|i| {
                let together = &together;
                s.spawn(move || {
                    let held = pattern(i * 37 + 1);
                    together.wait();
                    hold(&held, rounds, spin) == held
                })
            }).collect();
            threads.into_iter().map(|t| t.join().unwrap()).collect()
        });
        println!("registers kept while the processor is {what}: {kept:?}");
    }

    let path = c"/proc/self/exe".as_ptr() as u64;
    let argv = [path, c"after execve".as_ptr() as u64, 0];
    leave_full(59, [path, argv.as_ptr() as u64, 0]); // execve
}
