//! K6-10, K6-11: threads and child processes of a Linux program: `clone`,
//! `futex`, `wait4`, `kill`, exit, sleeping, and switching on one CPU.
//!
//! One Linux program runs at a time, with the programs it started
//! (`proc::run_user_process` returns when the first one has ended, which also
//! ends all others), so there is one thread table. The process slot in proc.rs keeps
//! what threads share: address space, capabilities, files. A slot here keeps
//! what they do not: kernel stack, FS base, x87/SSE registers, waiting state.
//!
//! Switching happens on kernel stacks: a thread that gives up the CPU stops
//! inside `switch_stack` and carries on from there. Interrupts are off in the
//! kernel from entry to `iretq`, so nothing here runs twice at once. The APIC
//! timer preempts a thread only while it is in ring 3, and only runs once a
//! program has started a second thread.
//!
//! Behaviour follows the Linux manual pages clone(2), futex(2),
//! set_tid_address(2), _exit(2), vfork(2), wait(2) and kill(2). A child process
//! starts as with vfork: it uses its parent's memory, and the calling thread
//! waits, until the child calls execve or ends. Rust's std, musl's posix_spawn
//! and Python's subprocess start programs this way. Not provided: a fork that
//! copies memory, signal handlers (a signal only ever ends a process), process
//! groups, priority inheritance, more than one CPU.

use crate::cap::Resource;
use crate::linux::{EACCES, EAGAIN, ECHILD, EFAULT, EINVAL, ENOSYS, EPERM, ESRCH};
use crate::proc::{self, ProcessExitReason, ProcessState};
use core::ptr::{addr_of, addr_of_mut};

/// Threads of the running program and all its children together.
pub const MAX_THREADS: usize = 16;
const ETIMEDOUT: i64 = -110;
/// About 1 ms on QEMU's 1 GHz APIC clock with the divide-by-16 of apic.rs;
/// longer on hardware with a slower clock.
const TICK: u32 = 62_500;
pub const NEVER: u64 = u64::MAX;
/// What linux.rs's `syscall` entry pushes: 12 registers and the iretq frame.
const ENTRY_FRAME: u64 = 17 * 8;

/// What a waiting thread waits for: a futex word (the space is the address
/// space's page table, never this small), or one of these.
pub const ON_NOTHING: u64 = 0;
/// Any pipe changing: the waiter looks again.
pub const ON_PIPES: u64 = 1;
/// A child ending; the address is the parent's PID.
const ON_CHILD: u64 = 2;
/// A lock on a file was given back (linuxfs.rs, flock).
pub const ON_LOCKS: u64 = 4;
/// The child with this PID calling execve or ending.
const ON_VFORK: u64 = 3;

#[derive(Clone, Copy, PartialEq, Eq)]
enum State {
    Free,
    Ready,
    Running,
    /// Until a wake on (`wait_space`, `wait_addr`) or `deadline`.
    Waiting,
}

#[repr(C, align(16))]
#[derive(Clone, Copy)]
struct Fpu([u8; 512]);

#[derive(Clone, Copy)]
struct Thread {
    state: State,
    pid: usize,
    tid: u32,
    kstack_top: u64,
    /// Kernel stack pointer while not running.
    ksp: u64,
    fs_base: u64,
    clear_tid: u64,
    wait_space: u64,
    wait_addr: u64,
    wait_mask: u32,
    deadline: u64,
    timed_out: bool,
    fpu: Fpu,
}

const EMPTY: Thread = Thread {
    state: State::Free,
    pid: 0,
    tid: 0,
    kstack_top: 0,
    ksp: 0,
    fs_base: 0,
    clear_tid: 0,
    wait_space: ON_NOTHING,
    wait_addr: 0,
    wait_mask: 0,
    deadline: NEVER,
    timed_out: false,
    fpu: Fpu([0; 512]),
};

static mut THREADS: [Thread; MAX_THREADS] = [EMPTY; MAX_THREADS];
static mut CURRENT: usize = 0;
/// PID of the program `run_user_process` runs.
static mut ROOT: usize = 0;
static mut NEXT_TID: u32 = 0;
static mut TIMER_ON: bool = false;
/// Switches made by the timer, for the selftest's report.
static mut PREEMPTED: u64 = 0;

fn table() -> &'static mut [Thread; MAX_THREADS] {
    unsafe { &mut *addr_of_mut!(THREADS) }
}

fn current() -> &'static mut Thread {
    unsafe { &mut table()[CURRENT] }
}

pub fn preempted() -> u64 {
    unsafe { *addr_of!(PREEMPTED) }
}

extern "C" {
    fn linux_switch_stack(save: *mut u64, to: u64);
    fn linux_child_return();
}

core::arch::global_asm!(
    ".section .text",
    ".globl linux_switch_stack",
    "linux_switch_stack:",
    "    push rbp",
    "    push rbx",
    "    push r12",
    "    push r13",
    "    push r14",
    "    push r15",
    "    mov [rdi], rsp",
    "    mov rsp, rsi",
    "    pop r15",
    "    pop r14",
    "    pop r13",
    "    pop r12",
    "    pop rbx",
    "    pop rbp",
    "    ret",
);

// ---------------------------------------------------------------------------
// Program start and end (proc::run_user_process)
// ---------------------------------------------------------------------------

/// The program's first thread runs on the process's own kernel stack.
pub fn begin(pid: usize, kstack_top: u64) {
    let t = &mut table()[0];
    *t = EMPTY;
    t.state = State::Running;
    t.pid = pid;
    t.tid = pid as u32;
    t.kstack_top = kstack_top;
    crate::linuxfs::begin(pid);
    if let Some(p) = proc::get_process_mut(pid) {
        p.pgid = pid;
        p.sid = pid;
    }
    unsafe {
        ROOT = pid;
        CURRENT = 0;
        // Never equal to a PID, and new for every thread of the program.
        NEXT_TID = 1000;
        PREEMPTED = 0;
    }
}

/// Back on the kernel's own stack and page table: stop the timer, end the
/// programs the first one started, free the thread stacks.
pub fn end() {
    unsafe {
        if TIMER_ON {
            crate::apic::stop_timer();
            TIMER_ON = false;
        }
        CURRENT = 0;
    }
    for pid in 1..proc::MAX_PROCS {
        if proc::get_process(pid).is_some_and(|p| p.linux && p.parent != 0) {
            unsafe { proc::cleanup_process(pid) };
        }
    }
    // Children whose parent ended before them.
    for i in 0..MAX_THREADS {
        let (pid, state) = (table()[i].pid, table()[i].state);
        if state != State::Free && pid != unsafe { ROOT } && proc::get_process(pid).is_some() {
            unsafe { proc::cleanup_process(pid) };
        }
    }
    crate::linuxfs::end();
    for t in table()[1..].iter_mut() {
        proc::free_process_kstack(t.kstack_top);
        *t = EMPTY;
    }
    table()[0] = EMPTY;
}

// ---------------------------------------------------------------------------
// Switching
// ---------------------------------------------------------------------------

fn now_ns() -> u64 {
    let (s, ns) = proc::monotonic_now();
    s.saturating_mul(1_000_000_000).saturating_add(ns)
}

/// Threads whose deadline has passed become ready. Returns whether any thread
/// is still waiting for a time.
fn expire() -> bool {
    if !table()
        .iter()
        .any(|t| t.state == State::Waiting && t.deadline != NEVER)
    {
        return false;
    }
    let now = now_ns();
    let mut left = false;
    for t in table().iter_mut() {
        if t.state == State::Waiting && t.deadline != NEVER {
            if t.deadline <= now {
                t.state = State::Ready;
                t.timed_out = true;
            } else {
                left = true;
            }
        }
    }
    left
}

fn next_ready() -> Option<usize> {
    let cur = unsafe { CURRENT };
    (1..=MAX_THREADS)
        .map(|i| (cur + i) % MAX_THREADS)
        .find(|&i| table()[i].state == State::Ready)
}

fn switch(to: usize) {
    let from = unsafe { CURRENT };
    let next = &mut table()[to];
    next.state = State::Running;
    if to == from {
        return;
    }
    unsafe {
        let prev = &mut *addr_of_mut!(THREADS[from]);
        prev.fs_base = proc::rdmsr(proc::MSR_FS_BASE);
        core::arch::asm!("fxsave [{}]", in(reg) prev.fpu.0.as_mut_ptr(), options(nostack));
        CURRENT = to;
        core::arch::asm!("fxrstor [{}]", in(reg) next.fpu.0.as_ptr(), options(nostack, readonly));
        proc::wrmsr(proc::MSR_FS_BASE, next.fs_base);
        if next.pid != proc::current_pid() {
            proc::set_current_pid(next.pid);
            proc::load_cr3(proc::current_process().cr3);
        }
        proc::current_process_mut().fs_base = next.fs_base;
        crate::gdt::set_tss_rsp0(next.kstack_top);
        linux_switch_stack(&mut prev.ksp, next.ksp);
    }
}

/// Run other threads until this one is ready again. Its state is already set.
fn give_up() {
    loop {
        let timed = expire();
        if let Some(i) = next_ready() {
            switch(i);
            return;
        }
        if !timed {
            // Linux would let such a program hang. Nothing else can run here,
            // so waiting for ever would hang the machine: end the program.
            sprintln!("linux: every thread waits for ever; ending the program");
            end_program(128 + 9);
        }
        core::hint::spin_loop();
    }
}

/// Wait for a wake or the deadline. True if the deadline came first.
pub fn wait(space: u64, addr: u64, mask: u32, deadline: u64) -> bool {
    let t = current();
    t.wait_space = space;
    t.wait_addr = addr;
    t.wait_mask = mask;
    t.deadline = deadline;
    t.timed_out = false;
    t.state = State::Waiting;
    give_up();
    let t = current();
    t.wait_space = ON_NOTHING;
    t.wait_addr = 0;
    t.deadline = NEVER;
    t.timed_out
}

pub fn yield_now() -> i64 {
    current().state = State::Ready;
    give_up();
    0
}

/// Timer interrupt from ring 3. False: no Linux program has threads now.
pub fn tick() -> bool {
    if unsafe { !TIMER_ON } {
        return false;
    }
    current().state = State::Ready;
    expire();
    if let Some(i) = next_ready() {
        unsafe {
            if i != CURRENT {
                PREEMPTED += 1;
            }
        }
        switch(i);
    }
    true
}

// ---------------------------------------------------------------------------
// clone, execve and exit
// ---------------------------------------------------------------------------

const CLONE_SETTLS: u64 = 0x8_0000;
const CLONE_PARENT_SETTID: u64 = 0x10_0000;
const CLONE_CHILD_CLEARTID: u64 = 0x20_0000;
/// VM, FS, FILES, SIGHAND, THREAD, SYSVSEM: what "a thread" means.
const THREAD_FLAGS: u64 = 0x100 | 0x200 | 0x400 | 0x800 | 0x1_0000 | 0x4_0000;
/// DETACHED (0x400000) has had no effect since Linux 2.6.2; musl sets it.
const KNOWN: u64 =
    THREAD_FLAGS | CLONE_SETTLS | CLONE_PARENT_SETTID | CLONE_CHILD_CLEARTID | 0x40_0000;

/// CLONE_VM | CLONE_VFORK | SIGCHLD: vfork, or posix_spawn with its own stack.
pub const VFORK: u64 = 0x100 | 0x4000 | 17;

pub fn clone(flags: u64, stack: u64, ptid: u64, ctid: u64, tls: u64) -> i64 {
    if flags == VFORK {
        return vfork(stack);
    }
    if flags & THREAD_FLAGS != THREAD_FLAGS {
        return EAGAIN; // a fork that copies memory: not provided
    }
    if flags & !KNOWN != 0 || stack == 0 || stack >= crate::uaccess::USER_TOP {
        return EINVAL;
    }
    if flags & CLONE_SETTLS != 0 && tls >= crate::uaccess::USER_TOP {
        return EPERM; // would fault in wrmsr, in ring 0
    }
    let tid = unsafe {
        NEXT_TID += 1;
        NEXT_TID
    };
    let child = match new_thread(proc::current_pid(), tid, Some(stack)) {
        Some(t) => t,
        None => return EAGAIN,
    };
    if flags & CLONE_SETTLS != 0 {
        child.fs_base = tls;
    }
    if flags & CLONE_CHILD_CLEARTID != 0 {
        child.clear_tid = ctid;
    }
    if flags & CLONE_PARENT_SETTID != 0 {
        // As on Linux, a bad address here does not undo the clone.
        let _ = proc::copy_to_user(ptid, &tid.to_le_bytes());
    }
    tid as i64
}

/// A ready thread that leaves the kernel as the calling one will, but with
/// rax = 0 and its own stack pointer. None: no slot or no memory.
fn new_thread(pid: usize, tid: u32, stack: Option<u64>) -> Option<&'static mut Thread> {
    let slot = table().iter().position(|t| t.state == State::Free)?;
    // An ended thread leaves its kernel stack to the next one in the slot.
    let mut top = table()[slot].kstack_top;
    if top == 0 {
        top = proc::alloc_kstack_slot(proc::MAX_PROCS + slot).ok()?;
    }
    let parent = current();
    let child = &mut table()[slot];
    *child = EMPTY;
    child.pid = pid;
    child.tid = tid;
    child.kstack_top = top;
    unsafe {
        child.fs_base = proc::rdmsr(proc::MSR_FS_BASE);
        core::arch::asm!("fxsave [{}]", in(reg) child.fpu.0.as_mut_ptr(), options(nostack));
        let frame = top - ENTRY_FRAME;
        core::ptr::copy_nonoverlapping(
            (parent.kstack_top - ENTRY_FRAME) as *const u64,
            frame as *mut u64,
            17,
        );
        if let Some(stack) = stack {
            *((top - 16) as *mut u64) = stack; // rsp in the iretq frame
        }
        // What linux_switch_stack pops: six registers, then its return address.
        core::ptr::write_bytes((frame - 56) as *mut u64, 0, 6);
        *((frame - 8) as *mut u64) = linux_child_return as *const () as usize as u64;
        child.ksp = frame - 56;
        child.state = State::Ready;
        if !TIMER_ON {
            TIMER_ON = true;
            crate::apic::start_timer(TICK);
        }
    }
    Some(child)
}

/// `stack` 0 keeps the caller's: the child then runs on it while the caller
/// waits, as vfork(2) says.
pub fn vfork(stack: u64) -> i64 {
    if !proc::current_process().caps.grants(Resource::ProcessSpawn) {
        return EPERM;
    }
    if stack >= crate::uaccess::USER_TOP {
        return EINVAL;
    }
    let pid = match proc::alloc_linux_child() {
        Ok(pid) => pid,
        Err(_) => return EAGAIN,
    };
    let stack = if stack == 0 { None } else { Some(stack) };
    if new_thread(pid, pid as u32, stack).is_none() {
        unsafe { proc::cleanup_process(pid) };
        return EAGAIN;
    }
    crate::linuxfs::share_with_child(pid);
    wait(ON_VFORK, pid as u64, u32::MAX, NEVER);
    pid as i64
}

/// The current process runs a new image from here on: this thread is its only
/// one and starts at `entry`. `cr3` is the new, filled address space.
pub fn start_image(cr3: u64, entry: u64, rsp: u64) {
    let me = unsafe { CURRENT };
    let p = proc::current_process_mut();
    end_borrowers(p.pid);
    for (i, t) in table().iter_mut().enumerate() {
        if i != me && t.pid == p.pid {
            t.state = State::Free;
        }
    }
    let old = p.cr3;
    p.cr3 = cr3;
    proc::load_cr3(cr3);
    if p.borrowed {
        p.borrowed = false;
        wake(ON_VFORK, p.pid as u64, u32::MAX, u32::MAX);
    } else {
        unsafe { crate::paging::destroy_user_space(old) };
    }
    p.fs_base = 0;
    let t = current();
    t.tid = p.pid as u32;
    t.clear_tid = 0;
    unsafe {
        proc::wrmsr(proc::MSR_FS_BASE, 0);
        // Registers zero, then the iretq frame: rip, cs, rflags, rsp, ss.
        let frame = (t.kstack_top - ENTRY_FRAME) as *mut u64;
        core::ptr::write_bytes(frame, 0, 12);
        *frame.add(12) = entry;
        *frame.add(14) = 0x202;
        *frame.add(15) = rsp;
    }
    crate::linux::reset_fpu();
}

pub fn gettid() -> i64 {
    current().tid as i64
}

pub fn set_tid_address(addr: u64) -> i64 {
    current().clear_tid = addr;
    gettid()
}

/// exit(2): end this thread. The process ends with its last thread, and
/// with that thread's exit code (seen on Linux 6.18: linuxselftest.rs).
pub fn exit_thread(code: u64) -> i64 {
    let t = current();
    if t.clear_tid != 0 && proc::copy_to_user(t.clear_tid, &0u32.to_le_bytes()).is_ok() {
        wake(proc::current_process().cr3, t.clear_tid, 1, u32::MAX);
    }
    if table()
        .iter()
        .filter(|other| other.state != State::Free && other.pid == t.pid)
        .count()
        == 1
    {
        end_process(ProcessExitReason::Exited(code));
    }
    t.state = State::Free;
    give_up();
    ENOSYS // not reached: nothing switches to a free slot
}

/// End the whole run with this exit code of the first program.
fn end_program(code: u64) -> ! {
    proc::set_current_pid(unsafe { ROOT });
    proc::exit_current(code)
}

/// End the current process, all its threads included.
pub fn end_process(why: ProcessExitReason) -> ! {
    let pid = proc::current_pid();
    if pid == unsafe { ROOT } {
        end_program(match why {
            ProcessExitReason::Exited(code) => code,
            // A fault of the first program does not come here (proc.rs).
            ProcessExitReason::Killed(signal) => 128 + signal,
            _ => 128 + 9,
        });
    }
    finish(pid, why);
    loop {
        give_up(); // returns to nobody: this thread's slot is free
    }
}

/// A write to a pipe nobody reads: SIGPIPE ends the process, unless it asked
/// to ignore that signal (Rust's std and Python do).
pub fn broken_pipe() {
    if !proc::current_process().sigpipe_ignored {
        end_process(ProcessExitReason::Killed(13));
    }
}

/// Children still using this process's memory cannot outlive it.
fn end_borrowers(pid: usize) {
    for child in 1..proc::MAX_PROCS {
        if proc::get_process(child).is_some_and(|c| c.borrowed && c.parent == pid) {
            finish(child, ProcessExitReason::Killed(9));
        }
    }
}

/// Take everything from a child process and tell its parent.
fn finish(pid: usize, why: ProcessExitReason) {
    end_borrowers(pid);
    for t in table().iter_mut().filter(|t| t.pid == pid) {
        t.state = State::Free;
    }
    crate::linuxfs::close_all(pid);
    for child in 1..proc::MAX_PROCS {
        if let Some(c) = proc::get_process_mut(child).filter(|c| c.linux && c.parent == pid) {
            c.parent = 0; // nobody will wait for it
            if c.state == ProcessState::Exited {
                unsafe { proc::cleanup_process(child) };
            }
        }
    }
    let p = match proc::get_process_mut(pid) {
        Some(p) => p,
        None => return,
    };
    if p.borrowed {
        p.borrowed = false;
        wake(ON_VFORK, pid as u64, u32::MAX, u32::MAX);
    } else {
        if pid == proc::current_pid() {
            proc::load_cr3(crate::paging::kernel_pml4());
        }
        unsafe { crate::paging::destroy_user_space(p.cr3) };
    }
    p.cr3 = 0;
    p.exit_reason = why;
    p.state = ProcessState::Exited;
    if p.parent == 0 {
        unsafe { proc::cleanup_process(pid) };
    } else {
        wake(ON_CHILD, p.parent as u64, u32::MAX, u32::MAX);
    }
}

/// The status word of wait(2): exit code in bits 8 to 15, or the signal that
/// Linux sends for the fault.
fn wait_status(why: ProcessExitReason) -> u32 {
    match why {
        ProcessExitReason::Exited(code) => (code as u32 & 0xFF) << 8,
        ProcessExitReason::Killed(signal) => signal as u32,
        ProcessExitReason::Fault { vector, .. } => match vector {
            0 | 16 | 19 => 8, // SIGFPE
            1 | 3 => 5,       // SIGTRAP
            6 => 4,           // SIGILL
            17 => 7,          // SIGBUS
            _ => 11,          // SIGSEGV
        },
        ProcessExitReason::None => 0,
    }
}

/// `usage` is filled with zeros: times are not counted.
pub fn wait4(which: u64, status: u64, options: u64, usage: u64) -> i64 {
    const WNOHANG: u64 = 1;
    let me = proc::current_pid();
    let which = which as i32;
    let group = match which {
        0 => proc::current_process().pgid,
        _ => which.unsigned_abs() as usize,
    };
    loop {
        let mut any = false;
        for pid in 1..proc::MAX_PROCS {
            let child = match proc::get_process(pid) {
                Some(p) if p.linux && p.parent == me => p,
                _ => continue,
            };
            let wanted = match which {
                -1 => true,
                1.. => which as usize == pid,
                _ => child.pgid == group,
            };
            if !wanted {
                continue;
            }
            any = true;
            if child.state != ProcessState::Exited {
                continue;
            }
            let word = wait_status(child.exit_reason);
            if (status != 0 && proc::copy_to_user(status, &word.to_le_bytes()).is_err())
                || (usage != 0 && proc::copy_to_user(usage, &[0u8; 144]).is_err())
            {
                return EFAULT;
            }
            unsafe { proc::cleanup_process(pid) };
            return pid as i64;
        }
        if !any {
            return ECHILD;
        }
        if options & WNOHANG != 0 {
            return 0;
        }
        wait(ON_CHILD, me as u64, u32::MAX, NEVER);
    }
}

/// kill, and tkill or tgkill to the caller itself. No program here has signal
/// handlers, so SIGABRT, SIGKILL and SIGTERM do what they do by default.
/// 0 and a PID below -1 mean a process group; -1, every process, finds none.
pub fn kill(pid: u64, signal: u64) -> i64 {
    let me = proc::current_process();
    let group = match pid as i32 {
        -1 => return ESRCH,
        0 => me.pgid,
        one @ 1.. => return kill_one(one as usize, signal),
        many => many.unsigned_abs() as usize,
    };
    let member = |pid: usize| proc::get_process(pid).is_some_and(|p| p.linux && p.pgid == group);
    let mut result = ESRCH;
    // The caller last: it does not come back.
    let others = (1..proc::MAX_PROCS).filter(|&pid| pid != me.pid);
    for pid in others.chain([me.pid]) {
        // Looked up only now: the end of one process can free another.
        if member(pid) && result != 0 {
            result = kill_one(pid, signal);
        } else if member(pid) {
            kill_one(pid, signal);
        }
    }
    result
}

/// The group or session of a process; 0 is the caller.
pub fn group_of(pid: u64, which: fn(&proc::Process) -> usize) -> i64 {
    let pid = match pid as i32 {
        0 => proc::current_pid(),
        pid => pid.max(0) as usize,
    };
    match proc::get_process(pid) {
        Some(p) if p.linux => which(p) as i64,
        _ => ESRCH,
    }
}

/// Is a process of `session` (of any, if None) in this group?
fn group_exists(group: usize, session: Option<usize>) -> bool {
    (1..proc::MAX_PROCS).any(|pid| {
        proc::get_process(pid)
            .is_some_and(|p| p.linux && p.pgid == group && session.is_none_or(|sid| p.sid == sid))
    })
}

/// setsid(2): a new session and group. There is no terminal to leave.
pub fn setsid() -> i64 {
    let me = proc::current_process_mut();
    if group_exists(me.pid, None) {
        return EPERM;
    }
    me.pgid = me.pid;
    me.sid = me.pid;
    me.pid as i64
}

/// setpgid(2): the caller, or a child of it that has not run execve yet.
pub fn setpgid(pid: u64, group: u64) -> i64 {
    let (me, sid) = (proc::current_pid(), proc::current_process().sid);
    let pid = if pid as i32 == 0 {
        me as i32
    } else {
        pid as i32
    };
    let group = if group as i32 == 0 { pid } else { group as i32 };
    if group < 0 {
        return EINVAL;
    }
    let group = group as usize;
    let p = match proc::get_process_mut(pid.max(0) as usize) {
        Some(p) if p.linux && (p.pid == me || p.parent == me) => p,
        _ => return ESRCH,
    };
    if p.pid != me && p.sid != sid {
        return EPERM;
    }
    if p.pid != me && !p.borrowed {
        return EACCES;
    }
    if p.sid == p.pid || (group != p.pid && !group_exists(group, Some(sid))) {
        return EPERM;
    }
    p.pgid = group;
    0
}

fn kill_one(pid: usize, signal: u64) -> i64 {
    let target = match proc::get_process(pid) {
        Some(p) if p.linux => p,
        _ => return ESRCH,
    };
    if signal == 0 {
        return 0;
    }
    if !matches!(signal, 6 | 9 | 15) {
        return EINVAL;
    }
    if target.state == ProcessState::Exited {
        return 0; // ended, not yet waited for
    }
    let me = proc::current_process();
    if target.pid == me.pid {
        end_process(ProcessExitReason::Killed(signal));
    }
    if me.cr3 == target.cr3 {
        return EPERM; // before execve: it would take away our own memory
    }
    if target.pid == unsafe { ROOT } {
        end_program(128 + signal);
    }
    finish(target.pid, ProcessExitReason::Killed(signal));
    0
}

// ---------------------------------------------------------------------------
// futex and sleeping
// ---------------------------------------------------------------------------

/// Wake up to `n` threads waiting on (`space`, `addr`) whose mask shares a bit.
pub fn wake(space: u64, addr: u64, n: u32, mask: u32) -> i64 {
    let mut woken = 0;
    let cur = unsafe { CURRENT };
    for i in 1..MAX_THREADS {
        let t = &mut table()[(cur + i) % MAX_THREADS];
        if woken < n
            && t.state == State::Waiting
            && t.wait_space == space
            && t.wait_addr == addr
            && t.wait_mask & mask != 0
        {
            t.state = State::Ready;
            woken += 1;
        }
    }
    woken as i64
}

/// struct timespec to nanoseconds; Err(EINVAL) as futex(2) and nanosleep(2).
fn read_time(ptr: u64) -> Result<u64, i64> {
    let mut b = [0u8; 16];
    proc::copy_from_user(ptr, &mut b).map_err(|_| EFAULT)?;
    let word = |i: usize| {
        let mut w = [0u8; 8];
        w.copy_from_slice(&b[i..i + 8]);
        i64::from_le_bytes(w)
    };
    let (s, ns) = (word(0), word(8));
    if s < 0 || !(0..1_000_000_000).contains(&ns) {
        return Err(EINVAL);
    }
    // One below NEVER, which means "no deadline".
    Ok((s as u64)
        .saturating_mul(1_000_000_000)
        .saturating_add(ns as u64)
        .min(NEVER - 1))
}

/// `ms` from now as a deadline; negative: never.
pub fn in_milliseconds(ms: i32) -> u64 {
    match u64::try_from(ms) {
        Ok(ms) => now_ns().saturating_add(ms * 1_000_000),
        Err(_) => NEVER,
    }
}

/// A time on `clock` as a deadline on the monotonic clock.
fn deadline(clock: u64, time: u64, absolute: bool) -> u64 {
    let since = if absolute && clock == proc::CLOCK_REALTIME {
        let base = proc::RTC_BASE_EPOCH.load(core::sync::atomic::Ordering::Relaxed);
        time.saturating_sub(base.saturating_mul(1_000_000_000))
    } else if absolute {
        time
    } else {
        now_ns().saturating_add(time)
    };
    since.min(NEVER - 1)
}

pub fn futex(addr: u64, op: u64, val: u64, arg4: u64, addr2: u64, val3: u64) -> i64 {
    const WAIT: u64 = 0;
    const WAKE: u64 = 1;
    const REQUEUE: u64 = 3;
    const CMP_REQUEUE: u64 = 4;
    const WAIT_BITSET: u64 = 9;
    const WAKE_BITSET: u64 = 10;
    const PRIVATE: u64 = 128;
    const REALTIME: u64 = 256;
    let (op, realtime) = (op & 0xFFFF_FFFF & !PRIVATE & !REALTIME, op & REALTIME != 0);
    let (val, mask) = (val as u32, val3 as u32);
    let space = proc::current_process().cr3;
    if !addr.is_multiple_of(4) {
        return EINVAL;
    }
    if addr >= crate::uaccess::USER_TOP {
        return EFAULT;
    }
    if matches!(op, WAIT_BITSET | WAKE_BITSET) && mask == 0 {
        return EINVAL;
    }
    let is = |want: u32| {
        let mut now = [0u8; 4];
        match proc::copy_from_user(addr, &mut now) {
            Err(_) => EFAULT,
            Ok(()) if u32::from_le_bytes(now) != want => EAGAIN,
            Ok(()) => 0,
        }
    };
    match op {
        WAIT | WAIT_BITSET => {
            let until = if arg4 == 0 {
                NEVER
            } else {
                match read_time(arg4) {
                    // WAIT takes a length of time, WAIT_BITSET a point in time.
                    Ok(t) => deadline(!realtime as u64, t, op == WAIT_BITSET),
                    Err(e) => return e,
                }
            };
            let e = is(val);
            if e != 0 {
                return e;
            }
            let mask = if op == WAIT { u32::MAX } else { mask };
            if wait(space, addr, mask, until) {
                ETIMEDOUT
            } else {
                0
            }
        }
        WAKE => wake(space, addr, val, u32::MAX),
        WAKE_BITSET => wake(space, addr, val, mask),
        REQUEUE | CMP_REQUEUE => {
            if !addr2.is_multiple_of(4) || (val as i32) < 0 || (arg4 as i32) < 0 {
                return EINVAL;
            }
            if op == CMP_REQUEUE {
                let e = is(mask);
                if e != 0 {
                    return e;
                }
            }
            let woken = wake(space, addr, val, u32::MAX);
            let mut moved = 0;
            for t in table().iter_mut() {
                if moved < arg4 as u32
                    && t.state == State::Waiting
                    && t.wait_space == space
                    && t.wait_addr == addr
                {
                    t.wait_addr = addr2;
                    moved += 1;
                }
            }
            // futex(2): REQUEUE counts woken threads, CMP_REQUEUE both.
            woken + if op == CMP_REQUEUE { moved as i64 } else { 0 }
        }
        _ => ENOSYS,
    }
}

/// clock_nanosleep; nanosleep is the same with the monotonic clock. No signal
/// can cut a sleep short, so the "time left" argument is never written.
pub fn sleep(clock: u64, flags: u64, time: u64) -> i64 {
    if clock != proc::CLOCK_REALTIME && clock != proc::CLOCK_MONOTONIC {
        return EINVAL;
    }
    match read_time(time) {
        Ok(t) => {
            wait(ON_NOTHING, 0, 0, deadline(clock, t, flags & 1 != 0));
            0
        }
        Err(e) => e,
    }
}
