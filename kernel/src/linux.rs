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
//! Scope: one thread, read-only files, no signals. The calls below are the ones
//! `strace` shows a static musl `mathd-cli --claim` and mathd's test
//! binaries making (`ledger` excepted, it writes); every other number is logged and answered -ENOSYS.
//! `clone` answers -EAGAIN, Linux's answer at the thread limit; the limit here
//! is one. (Rust's test harness then runs each test on its main thread.)
//! The files are boot modules named by the module FILES.TXT, and opening one
//! needs the `fs:read` capability. Signals are never delivered: a fault kills
//! the process (`proc::handle_user_fault`), so the three signal calls only
//! answer what a program without handlers would see.
//!
//! References: System V AMD64 ABI appendix A.2 (Linux conventions: number in
//! rax, arguments in rdi rsi rdx r10 r8 r9, rcx and r11 destroyed); Intel SDM
//! Vol. 3 section 5.8.8 (SYSCALL, STAR, LSTAR, SFMASK).
//!
//! Known limits, on purpose: the kernel does not set NX on user pages (it does
//! not for native processes either), so PROT_EXEC requests are refused rather
//! than pretending to control them; and PROT_NONE frees the page, so making it
//! accessible again fails with -ENOMEM.

use crate::cap::CapSet;
use crate::proc::{self, LinuxAuxv, ProcessState};
use crate::{elf, paging, pmm};
use core::ptr::addr_of_mut;

const PAGE: u64 = 4096;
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

/// Largest single mapping request.
const MAX_RANGE: u64 = 0x4000_0000;

const EPERM: i64 = -1;
const ENOENT: i64 = -2;
const EACCES: i64 = -13;
const EMFILE: i64 = -24;
const EROFS: i64 = -30;
const ENAMETOOLONG: i64 = -36;
const EBADF: i64 = -9;
const EAGAIN: i64 = -11;
const ENOMEM: i64 = -12;
const EFAULT: i64 = -14;
const ENODEV: i64 = -19;
const EINVAL: i64 = -22;
const ENOTTY: i64 = -25;
const ENOSYS: i64 = -38;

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

/// x87, MMX and SSE registers as the System V ABI says a program starts
/// (section 3.4.1: FCW 0x37F, MXCSR 0x1F80), and nothing of the last program
/// left in them.
pub fn reset_fpu() {
    #[repr(align(16))]
    struct Image([u8; 512]);
    let mut image = Image([0; 512]);
    image.0[0..2].copy_from_slice(&0x037Fu16.to_le_bytes());
    image.0[24..28].copy_from_slice(&0x1F80u32.to_le_bytes());
    unsafe {
        core::arch::asm!("fxrstor [{}]", in(reg) image.0.as_ptr(), options(nostack, readonly));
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
    _a6: u64,
) -> i64 {
    let cur = proc::current_process_mut();
    cur.last_syscall_cs = 0x3B;
    if !cur.linux {
        return ENOSYS;
    }
    match num {
        1 => proc::sys_write(a1, a2, a3),
        0 => sys_read(a1, a2, a3),
        2 => sys_open(a1, a2),
        3 => sys_close(a1),
        4 => sys_stat(a1, a2),
        5 => sys_fstat(a1, a2),
        7 => sys_poll(a1, a2, a3),
        8 => sys_lseek(a1, a2, a3),
        9 => sys_mmap(a1, a2, a3, a4, a5),
        10 => sys_mprotect(a1, a2, a3),
        11 => sys_munmap(a1, a2),
        12 => sys_brk(a1),
        13 => zero_out(a3, 32), // rt_sigaction: old action = default
        14 => zero_out(a3, 8),  // rt_sigprocmask: old mask = empty
        72 => sys_fcntl(a1, a2),
        131 => sys_sigaltstack(a2), // old stack = none
        16 if a1 <= 2 => ENOTTY,    // ioctl: the console is not a terminal
        16 => EBADF,
        24 => 0,
        25 => ENOMEM,               // mremap: cannot grow in place; callers then copy
        39 | 186 => cur.pid as i64, // getpid, gettid: one thread per process
        56 => EAGAIN,               // clone
        60 | 231 => proc::exit_current(a1 & 0xFF), // Linux keeps the low 8 bits
        158 => sys_arch_prctl(a1, a2),
        218 => proc::sys_set_tid_address(a1),
        228 => proc::sys_clock_gettime(a1, a2),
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

// ---------------------------------------------------------------------------
// Files: boot modules, read-only
// ---------------------------------------------------------------------------

pub const MAX_FILES: usize = 8;
const PATH_MAX: usize = 512;

/// An open file: a boot module's bytes and the read position.
#[derive(Clone, Copy)]
pub struct File {
    data: &'static [u8],
    pos: usize,
}

fn module_bytes(needle: &str) -> Option<&'static [u8]> {
    let m = crate::limine::first_module_matching(needle)?;
    Some(unsafe { core::slice::from_raw_parts(m.address as *const u8, m.size as usize) })
}

/// The bytes at `path`. FILES.TXT gives the working directory on its first
/// line, then one `absolute path<TAB>module name` per line. Paths are compared
/// as written: no links, no "." or "..".
fn lookup(path: &[u8]) -> Result<&'static [u8], i64> {
    let table = module_bytes("/FILES.TXT").ok_or(ENOENT)?;
    let mut lines = table.split(|&b| b == b'\n');
    let cwd = lines.next().unwrap_or(&[]);
    for line in lines {
        let mut parts = line.split(|&b| b == b'\t');
        let (full, name) = match (parts.next(), parts.next()) {
            (Some(f), Some(n)) => (f, n),
            _ => continue,
        };
        let same = if path.first() == Some(&b'/') {
            full == path
        } else {
            full.strip_prefix(cwd).and_then(|r| r.strip_prefix(b"/")) == Some(path)
        };
        if same {
            let name = core::str::from_utf8(name).map_err(|_| ENOENT)?;
            return module_bytes(name).ok_or(ENOENT);
        }
    }
    Err(ENOENT)
}

/// Capability check, then copy the path in and look it up.
fn file_at(path_ptr: u64) -> Result<&'static [u8], i64> {
    if !proc::current_process()
        .caps
        .grants(crate::cap::Resource::FsRead)
    {
        return Err(EACCES);
    }
    let mut path = [0u8; PATH_MAX];
    for i in 0..PATH_MAX {
        let at = path_ptr.checked_add(i as u64).ok_or(EFAULT)?;
        if proc::copy_from_user(at, &mut path[i..i + 1]).is_err() {
            return Err(EFAULT);
        }
        if path[i] == 0 {
            return lookup(&path[..i]);
        }
    }
    Err(ENAMETOOLONG)
}

fn file(fd: u64) -> Result<&'static mut File, i64> {
    let i = (fd as usize).checked_sub(3).ok_or(EBADF)?;
    let slot = proc::current_process_mut().linux_files.get_mut(i);
    slot.and_then(|s| s.as_mut()).ok_or(EBADF)
}

fn sys_open(path: u64, flags: u64) -> i64 {
    const O_ACCMODE: u64 = 3;
    const O_CREAT: u64 = 0x40;
    const O_TRUNC: u64 = 0x200;
    let data = match file_at(path) {
        Ok(d) => d,
        Err(ENOENT) if flags & O_CREAT != 0 => return EROFS,
        Err(e) => return e,
    };
    if flags & (O_ACCMODE | O_TRUNC) != 0 {
        return EROFS;
    }
    let files = &mut proc::current_process_mut().linux_files;
    match files.iter().position(|f| f.is_none()) {
        Some(i) => {
            files[i] = Some(File { data, pos: 0 });
            i as i64 + 3
        }
        None => EMFILE,
    }
}

fn sys_close(fd: u64) -> i64 {
    if fd <= 2 {
        return ENOSYS; // the console descriptors cannot be closed
    }
    match file(fd) {
        Ok(_) => {
            proc::current_process_mut().linux_files[fd as usize - 3] = None;
            0
        }
        Err(e) => e,
    }
}

fn sys_read(fd: u64, buf: u64, count: u64) -> i64 {
    if fd == 0 {
        return 0; // no input: end of file
    }
    let f = match file(fd) {
        Ok(f) => f,
        Err(e) => return e,
    };
    let rest = f.data.get(f.pos..).unwrap_or(&[]);
    let n = rest.len().min(count.min(usize::MAX as u64) as usize);
    if n > 0 && proc::copy_to_user(buf, &rest[..n]).is_err() {
        return EFAULT;
    }
    f.pos += n;
    n as i64
}

fn sys_lseek(fd: u64, offset: u64, whence: u64) -> i64 {
    let f = match file(fd) {
        Ok(f) => f,
        Err(e) => return e,
    };
    let base = match whence {
        0 => 0,
        1 => f.pos as i64,
        2 => f.data.len() as i64,
        _ => return EINVAL,
    };
    match base.checked_add(offset as i64) {
        Some(p) if p >= 0 => {
            f.pos = p as usize;
            p
        }
        _ => EINVAL,
    }
}

/// F_GETFD, F_SETFD, F_GETFL. There is no exec, so close-on-exec has no effect.
fn sys_fcntl(fd: u64, cmd: u64) -> i64 {
    if fd > 2 {
        if let Err(e) = file(fd) {
            return e;
        }
    }
    match cmd {
        1..=3 => 0,
        _ => EINVAL,
    }
}

/// struct stat for x86-64 (144 bytes): st_nlink at 16, st_mode at 24,
/// st_size at 48, st_blksize at 56, st_blocks at 64.
fn put_stat(out: u64, mode: u32, size: u64) -> i64 {
    let mut st = [0u8; 144];
    st[16] = 1;
    st[24..28].copy_from_slice(&mode.to_le_bytes());
    st[48..56].copy_from_slice(&size.to_le_bytes());
    st[56..64].copy_from_slice(&PAGE.to_le_bytes());
    st[64..72].copy_from_slice(&size.div_ceil(512).to_le_bytes());
    if proc::copy_to_user(out, &st).is_err() {
        return EFAULT;
    }
    0
}

const S_IFREG_RO: u32 = 0o100444;
const S_IFCHR: u32 = 0o020620;

fn sys_stat(path: u64, out: u64) -> i64 {
    match file_at(path) {
        Ok(data) => put_stat(out, S_IFREG_RO, data.len() as u64),
        Err(e) => e,
    }
}

fn sys_fstat(fd: u64, out: u64) -> i64 {
    if fd <= 2 {
        return put_stat(out, S_IFCHR, 0);
    }
    match file(fd) {
        Ok(f) => put_stat(out, S_IFREG_RO, f.data.len() as u64),
        Err(e) => e,
    }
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

/// Descriptors 0 to 2 are open; 1 and 2 are always writable; 0 never has
/// input. Nothing can become ready later, so a call that would wait for ever
/// is refused.
fn sys_poll(fds: u64, n: u64, timeout: u64) -> i64 {
    if n > 16 {
        return EINVAL;
    }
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
        let events = u16::from_le_bytes([p[4], p[5]]);
        let revents: u16 = match fd {
            i32::MIN..=-1 => 0,
            0 => 0,
            1 | 2 => events & 0x4, // POLLOUT
            _ => 0x20,             // POLLNVAL
        };
        if revents != 0 {
            ready += 1;
        }
        p[6..8].copy_from_slice(&revents.to_le_bytes());
        if proc::copy_to_user(at, &p).is_err() {
            return EFAULT;
        }
    }
    if ready == 0 && (timeout as i32) < 0 {
        return EINVAL;
    }
    ready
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

/// Real random bytes when the CPU has RDRAND. Without it, only a caller that
/// says GRND_INSECURE gets bytes; any other gets -EAGAIN, never weak bytes.
fn sys_getrandom(buf: u64, len: u64, flags: u64) -> i64 {
    const GRND_INSECURE: u64 = 4;
    let len = len.min(256);
    let mut done = 0;
    while done < len {
        let mut block = [0u8; 32];
        for w in block.as_chunks_mut::<8>().0 {
            match rdrand() {
                Some(v) => w.copy_from_slice(&v.to_le_bytes()),
                None if flags & GRND_INSECURE != 0 => {
                    w.copy_from_slice(&insecure_block()[..8]);
                }
                None => return EAGAIN,
            }
        }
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
/// is at most MAX_RANGE. The cap matters: ranges are walked page by page with
/// interrupts off, so one munmap of the whole address space would hang the
/// machine.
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
    let mut page = start;
    while page < end {
        let _ = paging::unmap_user_page(cr3, page);
        page += PAGE;
    }
}

/// Map zeroed pages over [start, end). On failure nothing stays mapped there.
fn map_zeroed(cr3: u64, start: u64, end: u64, writable: bool) -> Result<(), i64> {
    let mut page = start;
    while page < end {
        let frame = pmm::alloc_frame();
        let ok = match frame {
            Some(f) => {
                pmm::zero_frame(f);
                paging::map_user_page(cr3, page, f, writable).is_ok()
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
    if prot != proc::PROT_NONE {
        let writable = prot & proc::PROT_WRITE != 0;
        if let Err(e) = map_zeroed(cur.cr3, start, end, writable) {
            return e;
        }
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
    if prot == proc::PROT_NONE {
        unmap_range(cr3, start, end);
        return 0;
    }
    let mut page = start;
    while page < end {
        let frame = match paging::translate_cr3(cr3, page) {
            Some(f) => f,
            None => return ENOMEM,
        };
        if paging::map_user_page(cr3, page, frame, prot & proc::PROT_WRITE != 0).is_err() {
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

/// Load a static ET_EXEC image and start it with `argv` (argv[0] included)
/// and an empty environment. Returns the PID, ready to run.
pub fn spawn_elf(
    name: &str,
    caps: CapSet,
    image: &[u8],
    argv: &[&str],
) -> Result<usize, &'static str> {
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

    let pid = proc::alloc_linux_process(name, caps)?;
    match build_space(pid, image, &loads[..n], argv, entry, phdr, phnum) {
        Ok(rsp) => {
            let p = proc::get_process_mut(pid).ok_or("no process")?;
            p.linux = true;
            p.heap_base = (image_end + PAGE - 1) & !(PAGE - 1);
            p.brk = p.heap_base;
            p.mmap_cur = MMAP_BASE;
            p.ustack_top = STACK_TOP;
            p.context.rip = entry;
            p.context.rsp = rsp;
            p.context.rflags = 0x202;
            p.state = ProcessState::Ready;
            proc::write_initial_frame(p.kstack_top, entry, rsp);
            p.kstack_cur_rsp = p.kstack_top - 160;
            Ok(pid)
        }
        Err(e) => {
            unsafe { proc::cleanup_process(pid) };
            Err(e)
        }
    }
}

type Load = (usize, u64, u64, u64, u64, u32);

fn build_space(
    pid: usize,
    image: &[u8],
    loads: &[Load],
    argv: &[&str],
    entry: u64,
    phdr: u64,
    phnum: u64,
) -> Result<u64, &'static str> {
    let cr3 = proc::get_process(pid).ok_or("no process")?.cr3;
    let hhdm = crate::limine::hhdm_offset().ok_or("HHDM required")?;
    for &(_, vaddr, off, filesz, memsz, flags) in loads {
        let writable = flags & PF_W != 0;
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
            if let Err(e) = paging::map_user_page(cr3, page, frame, writable) {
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
        phdr,
        phent: 56,
        phnum,
        pagesz: PAGE,
        entry,
    };
    let rsp = proc::setup_linux_stack_at(frame, top_page, argv, &[], &auxv)?;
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
