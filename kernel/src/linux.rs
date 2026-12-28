//! K6-8: run unmodified static Linux x86-64 programs (musl) in ring 3.
//!
//! What was missing until now: a Linux program enters the kernel with the
//! `syscall` instruction, not `int 0x80`, and it uses Linux's numbers. The
//! native table behind `int 0x80` cannot serve it, because the two disagree
//! (Linux 2 is `open`, native 2 is `exit`). So a process started here is
//! marked `linux`, enters through `linux_syscall_entry`, and is answered only
//! by `linux_dispatch` below. A native process that executes `syscall` gets
//! -ENOSYS.
//!
//! Scope: threads as in linuxthread.rs, files as in linuxfs.rs, no signals.
//! The calls below are the ones `strace` shows the programs of the K6 gate
//! making; every other number is logged and answered -ENOSYS.
//! A program with `process:spawn` can start another (K6-11): vfork and
//! `execve` of a boot module. Signals are never delivered to a handler: a fault
//! kills the process (`proc::handle_user_fault`), so the signal calls only
//! answer what a program without handlers would see; ignoring SIGPIPE is the
//! one setting that is kept.
//!
//! References: System V AMD64 ABI appendix A.2 (Linux conventions: number in
//! rax, arguments in rdi rsi rdx r10 r8 r9, rcx and r11 destroyed); Intel SDM
//! Vol. 3 section 5.8.8 (SYSCALL, STAR, LSTAR, SFMASK).
//!
//! Known limits, on purpose: only the image's code segments can run (K6-20), so
//! PROT_EXEC requests are refused, and so is a segment that is both writable and
//! executable; and a PROT_NONE page is backed by a frame from the start, so a
//! large reservation costs that much memory.

use crate::cap::{CapSet, Resource};
use crate::linuxfs as fs;
use crate::linuxthread as threads;
use crate::paging::Access;
use crate::proc::{self, LinuxAuxv, ProcessExitReason, ProcessState};
use crate::{elf, paging, pmm, rights};
use core::ptr::addr_of_mut;

pub const PAGE: u64 = 4096;
/// Program images must lie in [IMAGE_MIN, IMAGE_MAX).
const IMAGE_MIN: u64 = 0x1_0000;
const IMAGE_MAX: u64 = 0x1000_0000;
/// The heap may grow from the end of the image up to here.
const HEAP_MAX: u64 = 0x4000_0000;
/// Anonymous mappings. Addresses are handed out upwards and not reused; the
/// frames behind them are freed by munmap.
const MMAP_BASE: u64 = 0x1_0000_0000;
const MMAP_MAX: u64 = 0x100_0000_0000;
/// 1 MiB stack; the page below it stays unmapped.
const STACK_TOP: u64 = 0x7FFF_FFFF_0000;
const STACK_PAGES: u64 = 256;

/// Largest single mapping request, 16 GiB: the data a program works on can be
/// one piece, and larger than the 1 GiB this was until K6-19.
const MAX_RANGE: u64 = 0x4_0000_0000;

const AT_FDCWD: u64 = -100i64 as u64;
const AT_REMOVEDIR: u64 = 0x200;

pub const EPERM: i64 = -1;
pub const ESRCH: i64 = -3;
pub const E2BIG: i64 = -7;
pub const ENOEXEC: i64 = -8;
pub const ECHILD: i64 = -10;
pub const ENFILE: i64 = -23;
pub const EPIPE: i64 = -32;
pub const ERANGE: i64 = -34;
pub const ENOENT: i64 = -2;
pub const EACCES: i64 = -13;
pub const EMFILE: i64 = -24;
pub const EROFS: i64 = -30;
pub const EXDEV: i64 = -18;
pub const ENAMETOOLONG: i64 = -36;
pub const EBADF: i64 = -9;
pub const EAGAIN: i64 = -11;
pub const ENOMEM: i64 = -12;
pub const EFAULT: i64 = -14;
pub const ENODEV: i64 = -19;
pub const EINVAL: i64 = -22;
pub const EIO: i64 = -5;
pub const ENOTTY: i64 = -25;
pub const EEXIST: i64 = -17;
pub const ENOTDIR: i64 = -20;
pub const EISDIR: i64 = -21;
pub const EFBIG: i64 = -27;
pub const ENOSPC: i64 = -28;
pub const ESPIPE: i64 = -29;
pub const ENOTEMPTY: i64 = -39;
pub const ENOSYS: i64 = -38;
const EOPNOTSUPP: i64 = -95;
pub const ELOOP: i64 = -40;
pub const ENXIO: i64 = -6;
const AT_SYMLINK_NOFOLLOW: u64 = 0x100;

const PF_X: u32 = 1;
const PF_W: u32 = 2;

// ---------------------------------------------------------------------------
// The `syscall` instruction
// ---------------------------------------------------------------------------

const MSR_EFER: u32 = 0xC000_0080;
const MSR_STAR: u32 = 0xC000_0081;
const MSR_LSTAR: u32 = 0xC000_0082;
const MSR_SFMASK: u32 = 0xC000_0084;
const EFER_SCE: u64 = 1;
/// Cleared on entry: TF, IF, DF, NT, AC.
const SFMASK: u64 = 0x100 | 0x200 | 0x400 | 0x4000 | 0x4_0000;

/// `syscall` does not switch stacks. One CPU, and interrupts stay off from
/// entry to `iretq`, so one scratch slot is enough.
static mut USER_RSP: u64 = 0;
static mut KSTACK_TOP: u64 = 0;

extern "C" {
    fn linux_syscall_entry();
}

// Returns with iretq, not sysretq: sysretq with a non-canonical return
// address faults in ring 0 on Intel CPUs.
core::arch::global_asm!(
    ".section .text",
    ".globl linux_syscall_entry",
    "linux_syscall_entry:",
    "    mov [rip + {user_rsp}], rsp",
    "    mov rsp, [rip + {kstack}]",
    "    push 0x33",
    "    push qword ptr [rip + {user_rsp}]",
    "    push r11",
    "    push 0x3B",
    "    push rcx",
    "    push rdi",
    "    push rsi",
    "    push rdx",
    "    push r10",
    "    push r8",
    "    push r9",
    "    push rbx",
    "    push rbp",
    "    push r12",
    "    push r13",
    "    push r14",
    "    push r15",
    // Seventh C argument on the stack; this also aligns it to 16 bytes.
    "    push r9",
    "    mov r9, r8",
    "    mov r8, r10",
    "    mov rcx, rdx",
    "    mov rdx, rsi",
    "    mov rsi, rdi",
    "    mov rdi, rax",
    "    call {dispatch}",
    "    add rsp, 8",
    "    jmp 2f",
    // A new thread starts here (linuxthread.rs): clone returns 0 in it.
    ".globl linux_child_return",
    "linux_child_return:",
    "    xor eax, eax",
    "2:",
    "    pop r15",
    "    pop r14",
    "    pop r13",
    "    pop r12",
    "    pop rbp",
    "    pop rbx",
    "    pop r9",
    "    pop r8",
    "    pop r10",
    "    pop rdx",
    "    pop rsi",
    "    pop rdi",
    // As after sysretq, and so that no kernel value is left in them.
    "    mov rcx, [rsp]",
    "    mov r11, [rsp + 16]",
    "    iretq",
    user_rsp = sym USER_RSP,
    kstack = sym KSTACK_TOP,
    dispatch = sym linux_dispatch
);

/// Turn on the `syscall` instruction. STAR[47:32] = 0x08 gives CS 0x08 and
/// SS 0x10 on entry; STAR[63:48] is only used by sysret, which is not used.
pub fn init() {
    unsafe {
        proc::wrmsr(MSR_STAR, 0x08u64 << 32);
        proc::wrmsr(MSR_LSTAR, linux_syscall_entry as *const () as usize as u64);
        proc::wrmsr(MSR_SFMASK, SFMASK);
        proc::wrmsr(MSR_EFER, proc::rdmsr(MSR_EFER) | EFER_SCE);
    }
}

/// Called with every TSS.rsp0 change, so both ways into ring 0 use the
/// current process's kernel stack.
pub fn set_kernel_stack(top: u64) {
    unsafe {
        *addr_of_mut!(KSTACK_TOP) = top;
    }
}

extern "C" fn linux_dispatch(
    num: u64,
    a1: u64,
    a2: u64,
    a3: u64,
    a4: u64,
    a5: u64,
    a6: u64,
) -> i64 {
    rights::entered(rights::Way::Syscall);
    let cur = proc::current_process_mut();
    cur.last_syscall_cs = 0x3B;
    if !cur.linux {
        return ENOSYS;
    }
    match num {
        1 => fs::write(a1, a2, a3),
        0 => fs::read(a1, a2, a3),
        2 => fs::openat(AT_FDCWD, a1, a2, a3),
        3 => fs::close(a1),
        4 => fs::stat(AT_FDCWD, a1, a2, 0),
        6 => fs::stat(AT_FDCWD, a1, a2, AT_SYMLINK_NOFOLLOW),
        262 => fs::stat(a1, a2, a3, a4),
        21 => fs::access(AT_FDCWD, a1, a2),
        269 => fs::access(a1, a2, a3),
        73 => fs::flock(a1, a2),
        88 => fs::symlink(a1, AT_FDCWD, a2),
        266 => fs::symlink(a1, a2, a3),
        133 => fs::mknod(AT_FDCWD, a1, a2),
        259 => fs::mknod(a1, a2, a3),
        92 | 94 => fs::chown(Some(a1), 0, a2, a3),
        93 => fs::chown(None, a1, a2, a3),
        137 => fs::statfs(Some(a1), 0, a2),
        138 => fs::statfs(None, a1, a2),
        5 => fs::fstat(a1, a2),
        7 => sys_poll(a1, a2, a3),
        8 => fs::lseek(a1, a2, a3),
        9 => sys_mmap(a1, a2, a3, a4, a5),
        10 => sys_mprotect(a1, a2, a3),
        11 => sys_munmap(a1, a2),
        12 => sys_brk(a1),
        13 => sys_sigaction(a1, a2, a3),
        14 => zero_out(a3, 8), // rt_sigprocmask: old mask = empty
        22 => fs::pipe2(a1, 0),
        293 => fs::pipe2(a1, a2),
        32 => fs::fcntl(a1, 0, 0), // dup = F_DUPFD from 0
        33 => fs::dup_to(a1, a2, 0, true),
        292 => fs::dup_to(a1, a2, a3, false),
        72 => fs::fcntl(a1, a2, a3),
        79 => fs::getcwd(a1, a2),
        80 => fs::chdir(a1),
        74 | 75 => 0, // fsync, fdatasync: files are RAM, as on tmpfs
        19 => sys_vectored(a1, a2, a3, false),
        20 => sys_vectored(a1, a2, a3, true),
        82 => fs::rename(a1, a2),
        83 => fs::mkdir(a1, a2),
        90 => fs::chmod(a1, a2),
        280 => fs::utimens(a1, a2, a3, a4),
        91 => fs::fchmod(a1, a2),
        95 => fs::umask(a1),
        84 => fs::unlinkat(AT_FDCWD, a1, AT_REMOVEDIR),
        89 => fs::readlink(AT_FDCWD, a1, a2, a3),
        267 => fs::readlink(a1, a2, a3, a4),
        // The same user as in the auxiliary vector (proc.rs).
        102 | 104 | 107 | 108 => 1000,
        // sendfile and epoll_create1: callers fall back to read and poll.
        40 | 291 => ENOSYS,
        188..=199 => EOPNOTSUPP, // files have no extended attributes
        87 => fs::unlinkat(AT_FDCWD, a1, 0),
        131 => sys_sigaltstack(a2), // old stack = none
        16 => fs::ioctl(a1, a2, a3),
        24 => threads::yield_now(),
        35 => threads::sleep(proc::CLOCK_MONOTONIC, 0, a1),
        25 => sys_mremap(a1, a2, a3, a4),
        97 => sys_prlimit(0, a1, 0, a2), // getrlimit
        99 => sys_sysinfo(a1),
        302 => sys_prlimit(a1, a2, a3, a4),
        // The owner is sovereign: no program has a network.
        41 | 53 => EACCES, // socket, socketpair
        109 => threads::setpgid(a1, a2),
        111 => cur.pgid as i64, // getpgrp
        112 => threads::setsid(),
        121 => threads::group_of(a1, |p| p.pgid), // getpgid
        124 => threads::group_of(a1, |p| p.sid),  // getsid
        39 => cur.pid as i64,
        56 => threads::clone(a1, a2, a3, a4, a5),
        58 => threads::vfork(0),
        59 => sys_execve(a1, a2, a3),
        61 => threads::wait4(a1, a2, a3, a4),
        62 => threads::kill(a1, a2),
        // tkill and tgkill only to the calling thread, as raise and abort do.
        200 if a1 as i64 == threads::gettid() => threads::kill(cur.pid as u64, a2),
        234 if a2 as i64 == threads::gettid() => threads::kill(a1, a3),
        200 | 234 => ESRCH,
        60 => threads::exit_thread(a1 & 0xFF),
        231 => threads::end_process(ProcessExitReason::Exited(a1 & 0xFF)), // Linux keeps the low 8 bits
        157 if a1 == 15 => 0, // prctl(PR_SET_NAME): the name is not kept
        158 => sys_arch_prctl(a1, a2),
        186 => threads::gettid(),
        202 => threads::futex(a1, a2, a3, a4, a5, a6),
        204 => sys_sched_getaffinity(a2, a3),
        217 => fs::getdents64(a1, a2, a3),
        218 => threads::set_tid_address(a1),
        228 => proc::sys_clock_gettime(a1, a2),
        230 => threads::sleep(a1, a2, a3),
        257 => fs::openat(a1, a2, a3, a4),
        263 => fs::unlinkat(a1, a2, a3),
        318 => sys_getrandom(a1, a2, a3),
        _ => {
            sprintln!(
                "linux: PID {} ({}) syscall {} -> -ENOSYS",
                cur.pid,
                cur.name_str(),
                num
            );
            ENOSYS
        }
    }
}

// ---------------------------------------------------------------------------
// Calls
// ---------------------------------------------------------------------------

fn zero_out(ptr: u64, len: usize) -> i64 {
    if ptr != 0 && proc::copy_to_user(ptr, &[0u8; 32][..len]).is_err() {
        return EFAULT;
    }
    0
}

/// rt_sigaction. The old action is "default" for all but SIGPIPE. A SIGPIPE
/// handler would never run, so it counts as ignoring the signal: the writer
/// then sees -EPIPE.
fn sys_sigaction(signal: u64, new: u64, old: u64) -> i64 {
    const SIGPIPE: u64 = 13;
    let mut was = [0u8; 32]; // the handler is the first word; 1 = ignore
    let cur = proc::current_process_mut();
    if signal == SIGPIPE {
        was[0] = cur.sigpipe_ignored as u8;
    }
    let mut handler = [0u8; 8];
    if new != 0 {
        if proc::copy_from_user(new, &mut handler).is_err() {
            return EFAULT;
        }
        if signal == SIGPIPE {
            cur.sigpipe_ignored = handler != [0; 8];
        }
    }
    if old != 0 && proc::copy_to_user(old, &was).is_err() {
        return EFAULT;
    }
    0
}

/// stack_t { ss_sp, ss_flags = SS_DISABLE (2), ss_size }.
fn sys_sigaltstack(old: u64) -> i64 {
    let mut st = [0u8; 24];
    st[8] = 2;
    if old != 0 && proc::copy_to_user(old, &st).is_err() {
        return EFAULT;
    }
    0
}

/// A bad FS base would fault in wrmsr, in ring 0, so refuse it here.
fn sys_arch_prctl(code: u64, addr: u64) -> i64 {
    if code == proc::ARCH_SET_FS && addr >= crate::uaccess::USER_TOP {
        return EPERM;
    }
    proc::sys_arch_prctl(code, addr)
}

/// sysinfo(2): struct sysinfo of linux/sysinfo.h, 112 bytes, with the memory
/// counted in pages of `mem_unit` bytes. Load averages, swap and shared memory
/// do not exist here and are 0 (K6-15).
fn sys_sysinfo(out: u64) -> i64 {
    let mut info = [0u8; 112];
    let mut put = |at: usize, v: u64| info[at..at + 8].copy_from_slice(&v.to_le_bytes());
    put(0, proc::monotonic_now().0); // uptime
    put(32, pmm::frames_usable()); // totalram
    put(40, pmm::frames_free()); // freeram
    let procs = (1..proc::MAX_PROCS)
        .filter(|&pid| proc::get_process(pid).is_some())
        .count();
    put(80, procs as u64); // procs, 16 bits
    put(104, PAGE); // mem_unit, 32 bits
    if proc::copy_to_user(out, &info).is_err() {
        return EFAULT;
    }
    0
}

/// One CPU: bit 0 of an 8-byte mask. Linux returns the bytes it wrote.
fn sys_sched_getaffinity(len: u64, mask: u64) -> i64 {
    if len < 8 {
        return EINVAL;
    }
    if proc::copy_to_user(mask, &1u64.to_le_bytes()).is_err() {
        return EFAULT;
    }
    8
}

/// readv and writev: one read or write for each struct iovec { base, len }
/// until one is short. As on Linux, every part is checked before anything
/// moves and the total is at most MAX_RW (readv(2), read(2) NOTES), so it
/// cannot overflow. An error after some bytes gives the bytes.
fn sys_vectored(fd: u64, list: u64, n: u64, write: bool) -> i64 {
    const POLLIN: u16 = 1;
    if !fs::is_open_fd(fd) {
        return EBADF;
    }
    if n > 1024 {
        return EINVAL;
    }
    let part = |i: u64| -> Result<(u64, u64), i64> {
        let mut iov = [0u8; 16];
        let at = list.checked_add(i * 16).ok_or(EFAULT)?;
        proc::copy_from_user(at, &mut iov).map_err(|_| EFAULT)?;
        let (base, len) = (u64_at(&iov, 0), u64_at(&iov, 8));
        if len > i64::MAX as u64 {
            return Err(EINVAL);
        }
        Ok((base, fs::user_count(base, len)? as u64))
    };
    let mut asked = 0u64;
    for i in 0..n {
        match part(i) {
            Ok((_, len)) => asked = asked.saturating_add(len),
            Err(e) => return e,
        }
    }
    if write {
        if let Err(e) = fs::wait_for_room(fd, asked) {
            return e;
        }
    }
    let mut total = 0i64;
    for i in 0..n {
        // Checked again: another thread may have changed the list since.
        let (base, len) = match part(i) {
            Ok(p) => p,
            Err(e) => return if total > 0 { total } else { e },
        };
        let len = len.min(fs::MAX_RW - total as u64);
        if len == 0 {
            continue;
        }
        // readv does not wait on an empty pipe once it has some bytes.
        if !write && total > 0 && fs::ready(fd as i32, POLLIN) == 0 {
            break;
        }
        let done = if write {
            fs::write(fd, base, len)
        } else {
            fs::read(fd, base, len)
        };
        if done < 0 {
            return if total > 0 { total } else { done };
        }
        total += done;
        if (done as u64) < len {
            break;
        }
    }
    total
}

fn sys_poll(fds: u64, n: u64, timeout: u64) -> i64 {
    if n > 32 {
        return EINVAL;
    }
    let until = threads::in_milliseconds(timeout as i32);
    loop {
        let mut ready = 0;
        for i in 0..n {
            let at = match fds.checked_add(i * 8) {
                Some(a) => a,
                None => return EFAULT,
            };
            let mut p = [0u8; 8]; // struct pollfd { int fd; short events, revents; }
            if proc::copy_from_user(at, &mut p).is_err() {
                return EFAULT;
            }
            let fd = i32::from_le_bytes([p[0], p[1], p[2], p[3]]);
            let revents = fs::ready(fd, u16::from_le_bytes([p[4], p[5]]));
            if revents != 0 {
                ready += 1;
            }
            p[6..8].copy_from_slice(&revents.to_le_bytes());
            if proc::copy_to_user(at, &p).is_err() {
                return EFAULT;
            }
        }
        if ready != 0 || timeout as i32 == 0 || threads::wait(threads::ON_PIPES, 0, u32::MAX, until)
        {
            return ready;
        }
    }
}

fn rdrand() -> Option<u64> {
    // CPUID.01H:ECX bit 30.
    if core::arch::x86_64::__cpuid(1).ecx & (1 << 30) == 0 {
        return None;
    }
    for _ in 0..10 {
        let v: u64;
        let ok: u8;
        unsafe {
            core::arch::asm!("rdrand {v}", "setc {ok}", v = out(reg) v, ok = out(reg_byte) ok,
                options(nomem, nostack));
        }
        if ok != 0 {
            return Some(v);
        }
    }
    None
}

/// 32 bytes hashed from the time stamp counter and a counter. NOT fit for
/// keys: it only varies hash seeds and the like from run to run.
fn insecure_block() -> [u8; 32] {
    static mut COUNT: u64 = 0;
    let mut seed = [0u8; 16];
    unsafe {
        let c = addr_of_mut!(COUNT);
        *c += 1;
        seed[..8].copy_from_slice(&(*c).to_le_bytes());
    }
    seed[8..].copy_from_slice(&proc::rdtsc().to_le_bytes());
    crate::trust::sha256(&seed)
}

/// 32 random bytes; None on a CPU without RDRAND.
pub fn random_block() -> Option<[u8; 32]> {
    let mut block = [0u8; 32];
    for w in block.as_chunks_mut::<8>().0 {
        w.copy_from_slice(&rdrand()?.to_le_bytes());
    }
    Some(block)
}

/// Real random bytes when the CPU has RDRAND. Without it, only a caller that
/// says GRND_INSECURE gets bytes; any other gets -EAGAIN, never weak bytes.
fn sys_getrandom(buf: u64, len: u64, flags: u64) -> i64 {
    const GRND_INSECURE: u64 = 4;
    let len = len.min(256);
    let mut done = 0;
    while done < len {
        let block = match random_block() {
            Some(b) => b,
            None if flags & GRND_INSECURE != 0 => insecure_block(),
            None => return EAGAIN,
        };
        let n = (len - done).min(32);
        let at = match buf.checked_add(done) {
            Some(a) => a,
            None => return EFAULT,
        };
        if proc::copy_to_user(at, &block[..n as usize]).is_err() {
            return EFAULT;
        }
        done += n;
    }
    len as i64
}

/// Page-align a user range; None unless it lies in [IMAGE_MIN, stack top) and
/// is at most MAX_RANGE. The cap matters: ranges that have page tables are
/// walked page by page with interrupts off, and nothing else runs meanwhile.
fn user_range(addr: u64, len: u64) -> Option<(u64, u64)> {
    let end = addr.checked_add(len.checked_add(PAGE - 1)? & !(PAGE - 1))?;
    if len == 0
        || len > MAX_RANGE
        || !addr.is_multiple_of(PAGE)
        || addr < IMAGE_MIN
        || end > STACK_TOP
    {
        return None;
    }
    Some((addr, end))
}

fn unmap_range(cr3: u64, start: u64, end: u64) {
    const TABLE: u64 = 512 * PAGE; // what one page table covers
    let mut page = start;
    while page < end {
        if page == start || page.is_multiple_of(TABLE) {
            page = paging::skip_unmapped(cr3, page, end);
            if page >= end {
                break;
            }
        }
        let _ = paging::unmap_user_page(cr3, page);
        page += PAGE;
    }
}

/// PROT_NONE: the pages keep their contents, and neither the program nor a
/// copy to or from it (uaccess.rs) can reach them until mprotect.
fn hide_range(cr3: u64, start: u64, end: u64) {
    let mut page = start;
    while page < end {
        paging::hide_user_page(cr3, page);
        page += PAGE;
    }
}

/// Map zeroed pages over [start, end). On failure nothing stays mapped there.
fn map_zeroed(cr3: u64, start: u64, end: u64, writable: bool) -> Result<(), i64> {
    // What cannot fit is refused at once, not after filling all memory.
    if (end - start) / PAGE > pmm::frames_free() {
        return Err(ENOMEM);
    }
    let mut page = start;
    while page < end {
        let frame = pmm::alloc_frame();
        let ok = match frame {
            Some(f) => {
                pmm::zero_frame(f);
                paging::map_user_page(cr3, page, f, Access::data(writable)).is_ok()
            }
            None => false,
        };
        if !ok {
            if let Some(f) = frame {
                pmm::free_frame(f);
            }
            unmap_range(cr3, start, page);
            return Err(ENOMEM);
        }
        page += PAGE;
    }
    Ok(())
}

fn sys_brk(new: u64) -> i64 {
    let cur = proc::current_process_mut();
    if new < cur.heap_base || new > HEAP_MAX {
        return cur.brk as i64;
    }
    let old_end = (cur.brk + PAGE - 1) & !(PAGE - 1);
    let new_end = (new + PAGE - 1) & !(PAGE - 1);
    if new_end > old_end {
        if map_zeroed(cur.cr3, old_end, new_end, true).is_err() {
            return cur.brk as i64;
        }
    } else {
        unmap_range(cur.cr3, new_end, old_end);
    }
    cur.brk = new;
    new as i64
}

fn sys_mmap(addr: u64, len: u64, prot: u64, flags: u64, _fd: u64) -> i64 {
    const MAP_FIXED: u64 = 0x10;
    const MAP_ANONYMOUS: u64 = 0x20;
    if flags & MAP_ANONYMOUS == 0 {
        return ENODEV; // no file mappings
    }
    if prot & proc::PROT_EXEC != 0 {
        return EPERM;
    }
    let cur = proc::current_process_mut();
    let (start, end) = if flags & MAP_FIXED != 0 {
        match user_range(addr, len) {
            Some(r) => r,
            None => return EINVAL,
        }
    } else {
        if len == 0 {
            return EINVAL;
        }
        // The address is only a hint; it is ignored.
        match user_range(cur.mmap_cur, len) {
            Some((s, e)) if e <= MMAP_MAX => (s, e),
            _ => return ENOMEM,
        }
    };
    unmap_range(cur.cr3, start, end);
    let writable = prot & proc::PROT_WRITE != 0;
    if let Err(e) = map_zeroed(cur.cr3, start, end, writable) {
        return e;
    }
    if prot == proc::PROT_NONE {
        hide_range(cur.cr3, start, end);
    }
    if flags & MAP_FIXED == 0 || (start < MMAP_MAX && end > cur.mmap_cur) {
        cur.mmap_cur = end.max(cur.mmap_cur);
    }
    start as i64
}

fn sys_munmap(addr: u64, len: u64) -> i64 {
    match user_range(addr, len) {
        Some((s, e)) => {
            unmap_range(proc::current_process().cr3, s, e);
            0
        }
        None => EINVAL,
    }
}

/// Shrinks in place; growing is -ENOMEM, and callers then copy. An address
/// that is not mapped is -EFAULT, as on Linux: musl's pthread_getattr_np looks
/// for the end of the stack with calls that go on while they give -ENOMEM.
/// MREMAP_FIXED and MREMAP_DONTUNMAP are not provided and are -EINVAL, as an
/// unknown flag is on Linux.
fn sys_mremap(addr: u64, old_len: u64, new_len: u64, flags: u64) -> i64 {
    const MREMAP_MAYMOVE: u64 = 1;
    if flags & !MREMAP_MAYMOVE != 0 {
        return EINVAL;
    }
    if new_len == 0 || old_len == 0 || !addr.is_multiple_of(PAGE) {
        return EINVAL;
    }
    let Some((start, end)) = user_range(addr, old_len) else {
        return EFAULT;
    };
    let cr3 = proc::current_process().cr3;
    if paging::translate_cr3(cr3, start).is_none() {
        return EFAULT;
    }
    match user_range(addr, new_len) {
        Some((_, new_end)) if new_end <= end => {
            unmap_range(cr3, new_end, end);
            start as i64
        }
        _ => ENOMEM,
    }
}

/// The limits this kernel has: stack size and descriptors. They are fixed.
fn sys_prlimit(pid: u64, which: u64, new: u64, old: u64) -> i64 {
    const RLIMIT_STACK: u64 = 3;
    const RLIMIT_NOFILE: u64 = 7;
    if pid != 0 && pid != proc::current_pid() as u64 {
        return ESRCH;
    }
    let limit = match which {
        RLIMIT_STACK => STACK_PAGES * PAGE,
        RLIMIT_NOFILE => fs::MAX_FILES as u64,
        0..=15 => u64::MAX,
        _ => return EINVAL,
    };
    if new != 0 {
        return EPERM;
    }
    let mut out = [0u8; 16]; // soft, hard
    out[..8].copy_from_slice(&limit.to_le_bytes());
    out[8..].copy_from_slice(&limit.to_le_bytes());
    if old != 0 && proc::copy_to_user(old, &out).is_err() {
        return EFAULT;
    }
    0
}

fn sys_mprotect(addr: u64, len: u64, prot: u64) -> i64 {
    if len == 0 {
        return 0;
    }
    if prot & proc::PROT_EXEC != 0 {
        return EPERM;
    }
    let (start, end) = match user_range(addr, len) {
        Some(r) => r,
        None => return EINVAL,
    };
    let cr3 = proc::current_process().cr3;
    let mut page = start;
    if prot == proc::PROT_NONE {
        while page < end {
            if paging::translate_cr3(cr3, page).is_none() {
                return ENOMEM;
            }
            hide_range(cr3, page, page + PAGE);
            page += PAGE;
        }
        return 0;
    }
    while page < end {
        let frame = match paging::translate_cr3(cr3, page) {
            Some(f) => f,
            None => return ENOMEM,
        };
        let access = Access::data(prot & proc::PROT_WRITE != 0);
        if paging::map_user_page(cr3, page, frame, access).is_err() {
            return ENOMEM;
        }
        page += PAGE;
    }
    paging::tlb_flush_all();
    0
}

// ---------------------------------------------------------------------------
// Starting a program
// ---------------------------------------------------------------------------

fn u64_at(b: &[u8], off: usize) -> u64 {
    let mut t = [0u8; 8];
    t.copy_from_slice(&b[off..off + 8]);
    u64::from_le_bytes(t)
}

/// What the ELF headers say about a program that may be started.
struct Program {
    entry: u64,
    loads: [Load; elf::MAX_SEGMENTS],
    n: usize,
    phdr: u64,
    phnum: u64,
    /// First page after the image.
    end: u64,
}

fn check_image(image: &[u8]) -> Result<Program, &'static str> {
    let (entry, loads, n) = elf::parse(image).map_err(|e| e.name())?;
    let phoff = u64_at(image, 32);
    let phnum = u16::from_le_bytes([image[56], image[57]]) as u64;
    let mut phdr = 0;
    let mut image_end = 0;
    let mut entry_ok = false;
    for &(_, vaddr, off, filesz, memsz, flags) in &loads[..n] {
        let end = vaddr.checked_add(memsz).ok_or("segment wraps")?;
        if vaddr < IMAGE_MIN || end > IMAGE_MAX {
            return Err("segment outside the program area");
        }
        if flags & (PF_W | PF_X) == PF_W | PF_X {
            return Err("a segment is both writable and executable");
        }
        if phoff >= off && phoff + phnum * 56 <= off + filesz {
            phdr = vaddr + (phoff - off);
        }
        if flags & PF_X != 0 && entry >= vaddr && entry < vaddr + filesz {
            entry_ok = true;
        }
        image_end = image_end.max(end);
    }
    if !entry_ok {
        return Err("entry point is not in an executable segment");
    }
    Ok(Program {
        entry,
        loads,
        n,
        phdr,
        phnum,
        end: (image_end + PAGE - 1) & !(PAGE - 1),
    })
}

fn set_memory(p: &mut proc::Process, program: &Program) {
    p.heap_base = program.end;
    p.brk = program.end;
    p.mmap_cur = MMAP_BASE;
    p.ustack_top = STACK_TOP;
}

/// Load a static ET_EXEC image and start it with `argv` (argv[0] included)
/// and an empty environment. Returns the PID, ready to run.
pub fn spawn_elf(
    name: &str,
    caps: CapSet,
    image: &[u8],
    argv: &[&str],
) -> Result<usize, &'static str> {
    let program = check_image(image)?;
    let pid = proc::alloc_linux_process(name, caps)?;
    let p = proc::get_process_mut(pid).ok_or("no process")?;
    match build_space(p.cr3, image, &program, argv, &[]) {
        Ok(rsp) => {
            p.linux = true;
            set_memory(p, &program);
            p.context.rip = program.entry;
            p.context.rsp = rsp;
            p.context.rflags = 0x202;
            p.state = ProcessState::Ready;
            proc::write_initial_frame(p.kstack_top, program.entry, rsp);
            p.kstack_cur_rsp = p.kstack_top - 160;
            Ok(pid)
        }
        Err(e) => {
            unsafe { proc::cleanup_process(pid) };
            Err(e)
        }
    }
}

/// Copy the strings a NULL-terminated array of pointers names into `room`.
fn copy_strings(
    list: u64,
    room: &mut &'static mut [u8],
    out: &mut [&'static str; proc::MAX_ARGS],
) -> Result<usize, i64> {
    let mut count = 0;
    if list == 0 {
        return Ok(0);
    }
    loop {
        let mut ptr = [0u8; 8];
        let at = list.checked_add(count as u64 * 8).ok_or(EFAULT)?;
        proc::copy_from_user(at, &mut ptr).map_err(|_| EFAULT)?;
        let ptr = u64::from_le_bytes(ptr);
        if ptr == 0 {
            break;
        }
        if count == out.len() {
            return Err(E2BIG);
        }
        let mut n = 0;
        loop {
            let byte = room.get_mut(n..n + 1).ok_or(E2BIG)?;
            let at = ptr.checked_add(n as u64).ok_or(EFAULT)?;
            proc::copy_from_user(at, byte).map_err(|_| EFAULT)?;
            if byte[0] == 0 {
                break;
            }
            n += 1;
        }
        let (text, rest) = core::mem::take(room).split_at_mut(n + 1);
        *room = rest;
        out[count] = core::str::from_utf8(&text[..n]).map_err(|_| EINVAL)?;
        count += 1;
    }
    Ok(count)
}

/// execve(2). Arguments, environment and their tables must fit one page, and
/// be UTF-8. The capabilities stay as they are.
fn sys_execve(path: u64, argv: u64, envp: u64) -> i64 {
    // Interrupts are off and nothing below waits, so one buffer is enough.
    static mut TEXT: [u8; PAGE as usize] = [0; PAGE as usize];
    let start = || -> Result<(), i64> {
        let me = proc::current_process();
        if !me.caps.grants(Resource::ProcessSpawn) {
            return Err(EPERM);
        }
        let image = fs::program(path)?;
        let program = check_image(image).map_err(|_| ENOEXEC)?;
        let mut room: &'static mut [u8] = unsafe { &mut *addr_of_mut!(TEXT) };
        let (mut args, mut envs) = ([""; proc::MAX_ARGS], [""; proc::MAX_ARGS]);
        // As Linux does, no argv at all becomes one empty string.
        let argc = copy_strings(argv, &mut room, &mut args)?.max(1);
        let envc = copy_strings(envp, &mut room, &mut envs)?;
        let cr3 = proc::create_process_pml4().ok_or(ENOMEM)?;
        let rsp = match build_space(cr3, image, &program, &args[..argc], &envs[..envc]) {
            Ok(rsp) => rsp,
            Err(why) => {
                unsafe { paging::destroy_user_space(cr3) };
                return Err(if why.starts_with("out of memory") {
                    ENOMEM
                } else {
                    E2BIG
                });
            }
        };
        fs::close_on_exec();
        let p = proc::current_process_mut();
        p.set_name(args[0].rsplit('/').next().unwrap_or(""));
        p.image = image;
        set_memory(p, &program);
        threads::start_image(cr3, program.entry, rsp);
        Ok(())
    };
    start().err().unwrap_or(0)
}

type Load = (usize, u64, u64, u64, u64, u32);

fn build_space(
    cr3: u64,
    image: &[u8],
    program: &Program,
    argv: &[&str],
    envp: &[&str],
) -> Result<u64, &'static str> {
    let hhdm = crate::limine::hhdm_offset().ok_or("HHDM required")?;
    for &(_, vaddr, off, filesz, memsz, flags) in &program.loads[..program.n] {
        let access = if flags & PF_X != 0 {
            Access::Execute
        } else {
            Access::data(flags & PF_W != 0)
        };
        let end = vaddr + memsz;
        let mut page = vaddr & !(PAGE - 1);
        while page < end {
            // Two segments may meet inside one page; its rights would have to
            // be the union, so refuse instead (the linker keeps them apart).
            if paging::translate_cr3(cr3, page).is_some() {
                return Err("two segments share a page");
            }
            let frame = pmm::alloc_frame().ok_or("out of memory")?;
            pmm::zero_frame(frame);
            if let Err(e) = paging::map_user_page(cr3, page, frame, access) {
                pmm::free_frame(frame);
                return Err(e);
            }
            // The part of the file that belongs to this page.
            let from = page.max(vaddr);
            let to = (page + PAGE).min(vaddr + filesz);
            if from < to {
                let src = &image[(off + from - vaddr) as usize..(off + to - vaddr) as usize];
                unsafe {
                    core::ptr::copy_nonoverlapping(
                        src.as_ptr(),
                        (hhdm + frame + (from - page)) as *mut u8,
                        src.len(),
                    );
                }
            }
            page += PAGE;
        }
    }

    let bottom = STACK_TOP - STACK_PAGES * PAGE;
    map_zeroed(cr3, bottom, STACK_TOP, true).map_err(|_| "out of memory for the stack")?;
    let top_page = STACK_TOP - PAGE;
    let frame = paging::translate_cr3(cr3, top_page).ok_or("stack not mapped")?;
    let auxv = LinuxAuxv {
        phdr: program.phdr,
        phent: 56,
        phnum: program.phnum,
        pagesz: PAGE,
        entry: program.entry,
    };
    let rsp = proc::setup_linux_stack_at(frame, top_page, argv, envp, &auxv)?;
    // AT_RANDOM points at the last 16 bytes; vary them (insecure, see above).
    unsafe {
        core::ptr::copy_nonoverlapping(
            insecure_block().as_ptr(),
            (hhdm + frame + PAGE - 16) as *mut u8,
            16,
        );
    }
    Ok(rsp)
}
