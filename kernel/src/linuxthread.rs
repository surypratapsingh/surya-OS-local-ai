//! K6-10: threads of a Linux program: `clone` for threads, `futex`, thread
//! exit, sleeping, and switching between threads on one CPU.
//!
//! One Linux program runs at a time (`proc::run_user_process` returns when it
//! has ended), so there is one thread table. The process slot in proc.rs keeps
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
//! set_tid_address(2) and _exit(2). Not provided: processes (a clone without
//! CLONE_THREAD), signals, priority inheritance, more than one CPU.

use crate::linux::{EAGAIN, EFAULT, EINVAL, ENOSYS, EPERM};
use crate::proc;
use core::ptr::{addr_of, addr_of_mut};

/// Threads one program may have, the first one included.
pub const MAX_THREADS: usize = 16;
const ETIMEDOUT: i64 = -110;
/// About 1 ms on QEMU's 1 GHz APIC clock with the divide-by-16 of apic.rs;
/// longer on hardware with a slower clock.
const TICK: u32 = 62_500;
const NEVER: u64 = u64::MAX;
/// What linux.rs's `syscall` entry pushes: 12 registers and the iretq frame.
const ENTRY_FRAME: u64 = 17 * 8;

#[derive(Clone, Copy, PartialEq, Eq)]
enum State {
    Free,
    Ready,
    Running,
    /// Until a wake on `wait_addr` (0: none can come) or `deadline`.
    Waiting,
}

#[repr(C, align(16))]
#[derive(Clone, Copy)]
struct Fpu([u8; 512]);

#[derive(Clone, Copy)]
struct Thread {
    state: State,
    tid: u32,
    kstack_top: u64,
    /// Kernel stack pointer while not running.
    ksp: u64,
    fs_base: u64,
    clear_tid: u64,
    wait_addr: u64,
    wait_mask: u32,
    deadline: u64,
    timed_out: bool,
    fpu: Fpu,
}

const EMPTY: Thread = Thread {
    state: State::Free,
    tid: 0,
    kstack_top: 0,
    ksp: 0,
    fs_base: 0,
    clear_tid: 0,
    wait_addr: 0,
    wait_mask: 0,
    deadline: NEVER,
    timed_out: false,
    fpu: Fpu([0; 512]),
};

static mut THREADS: [Thread; MAX_THREADS] = [EMPTY; MAX_THREADS];
static mut CURRENT: usize = 0;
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
    t.tid = pid as u32;
    t.kstack_top = kstack_top;
    unsafe {
        CURRENT = 0;
        // Never equal to a PID, and new for every thread of the program.
        NEXT_TID = 1000;
        PREEMPTED = 0;
    }
}

/// Back on the kernel's own stack: stop the timer, free the thread stacks.
pub fn end() {
    unsafe {
        if TIMER_ON {
            crate::apic::stop_timer();
            TIMER_ON = false;
        }
        CURRENT = 0;
    }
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
            proc::exit_current(128 + 9);
        }
        core::hint::spin_loop();
    }
}

/// Wait for a wake or the deadline. True if the deadline came first.
fn wait(addr: u64, mask: u32, deadline: u64) -> bool {
    let t = current();
    t.wait_addr = addr;
    t.wait_mask = mask;
    t.deadline = deadline;
    t.timed_out = false;
    t.state = State::Waiting;
    give_up();
    let t = current();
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
// clone and exit
// ---------------------------------------------------------------------------

const CLONE_SETTLS: u64 = 0x8_0000;
const CLONE_PARENT_SETTID: u64 = 0x10_0000;
const CLONE_CHILD_CLEARTID: u64 = 0x20_0000;
/// VM, FS, FILES, SIGHAND, THREAD, SYSVSEM: what "a thread" means.
const THREAD_FLAGS: u64 = 0x100 | 0x200 | 0x400 | 0x800 | 0x1_0000 | 0x4_0000;
/// DETACHED (0x400000) has had no effect since Linux 2.6.2; musl sets it.
const KNOWN: u64 =
    THREAD_FLAGS | CLONE_SETTLS | CLONE_PARENT_SETTID | CLONE_CHILD_CLEARTID | 0x40_0000;

pub fn clone(flags: u64, stack: u64, ptid: u64, ctid: u64, tls: u64) -> i64 {
    if flags & THREAD_FLAGS != THREAD_FLAGS {
        return EAGAIN; // a new process: none can be made
    }
    if flags & !KNOWN != 0 || stack == 0 || stack >= crate::uaccess::USER_TOP {
        return EINVAL;
    }
    if flags & CLONE_SETTLS != 0 && tls >= crate::uaccess::USER_TOP {
        return EPERM; // would fault in wrmsr, in ring 0
    }
    let slot = match table().iter().position(|t| t.state == State::Free) {
        Some(i) => i,
        None => return EAGAIN,
    };
    // An ended thread leaves its kernel stack to the next one in the slot.
    let mut top = table()[slot].kstack_top;
    if top == 0 {
        top = match proc::alloc_kstack_slot(proc::MAX_PROCS + slot) {
            Ok(top) => top,
            Err(_) => return EAGAIN,
        };
    }
    let parent = current();
    let tid = unsafe {
        NEXT_TID += 1;
        NEXT_TID
    };
    let child = &mut table()[slot];
    *child = EMPTY;
    child.tid = tid;
    child.kstack_top = top;
    child.fs_base = if flags & CLONE_SETTLS != 0 {
        tls
    } else {
        unsafe { proc::rdmsr(proc::MSR_FS_BASE) }
    };
    if flags & CLONE_CHILD_CLEARTID != 0 {
        child.clear_tid = ctid;
    }
    unsafe {
        core::arch::asm!("fxsave [{}]", in(reg) child.fpu.0.as_mut_ptr(), options(nostack));
        // The child leaves the kernel as the parent will, with its own stack
        // pointer (fourth word of the iretq frame) and rax = 0.
        let frame = top - ENTRY_FRAME;
        core::ptr::copy_nonoverlapping(
            (parent.kstack_top - ENTRY_FRAME) as *const u64,
            frame as *mut u64,
            17,
        );
        *((top - 16) as *mut u64) = stack;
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
    if flags & CLONE_PARENT_SETTID != 0 {
        // As on Linux, a bad address here does not undo the clone.
        let _ = proc::copy_to_user(ptid, &tid.to_le_bytes());
    }
    tid as i64
}

pub fn gettid() -> i64 {
    current().tid as i64
}

pub fn set_tid_address(addr: u64) -> i64 {
    current().clear_tid = addr;
    gettid()
}

/// exit(2): end this thread. The program ends with its last thread, and
/// with that thread's exit code (seen on Linux 6.18: linuxselftest.rs).
pub fn exit_thread(code: u64) -> i64 {
    let t = current();
    if t.clear_tid != 0 && proc::copy_to_user(t.clear_tid, &0u32.to_le_bytes()).is_ok() {
        wake(t.clear_tid, 1, u32::MAX);
    }
    if table()
        .iter()
        .filter(|t| matches!(t.state, State::Ready | State::Running | State::Waiting))
        .count()
        == 1
    {
        proc::exit_current(code);
    }
    t.state = State::Free;
    give_up();
    ENOSYS // not reached: nothing switches to a free slot
}

// ---------------------------------------------------------------------------
// futex and sleeping
// ---------------------------------------------------------------------------

/// Wake up to `n` threads waiting on `addr` whose mask shares a bit.
fn wake(addr: u64, n: u32, mask: u32) -> i64 {
    let mut woken = 0;
    let cur = unsafe { CURRENT };
    for i in 1..MAX_THREADS {
        let t = &mut table()[(cur + i) % MAX_THREADS];
        if woken < n
            && t.state == State::Waiting
            && t.wait_addr == addr
            && addr != 0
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
            if wait(addr, mask, until) {
                ETIMEDOUT
            } else {
                0
            }
        }
        WAKE => wake(addr, val, u32::MAX),
        WAKE_BITSET => wake(addr, val, mask),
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
            let woken = wake(addr, val, u32::MAX);
            let mut moved = 0;
            for t in table().iter_mut() {
                if moved < arg4 as u32 && t.state == State::Waiting && t.wait_addr == addr {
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
            wait(0, 0, deadline(clock, t, flags & 1 != 0));
            0
        }
        Err(e) => e,
    }
}
