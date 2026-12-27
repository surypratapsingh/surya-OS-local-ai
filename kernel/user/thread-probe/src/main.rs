//! K6-10: threads through Rust's std and through musl's pthread calls. Prints
//! what each step gave. Nothing here says what is right: tools/check-k6-run.py
//! runs the same file on Linux and compares the output, so every line must be
//! the same on every correct run, whatever order the threads run in.

use std::cell::Cell;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering::SeqCst};
use std::sync::{mpsc, Arc, Barrier, Condvar, Mutex, Once, RwLock};
use std::thread;
use std::time::{Duration, Instant};

fn syscall(n: u64, a: [u64; 6]) -> i64 {
    let r: i64;
    unsafe {
        std::arch::asm!("syscall", inlateout("rax") n => r, in("rdi") a[0], in("rsi") a[1],
            in("rdx") a[2], in("r10") a[3], in("r8") a[4], in("r9") a[5],
            out("rcx") _, out("r11") _);
    }
    r
}

fn futex(word: &AtomicU32, op: u64, val: u64, arg4: u64, word2: u64, val3: u64) -> i64 {
    syscall(202, [word as *const _ as u64, op, val, arg4, word2, val3])
}

/// A sum whose last bits change if the x87/SSE state of threads gets mixed.
fn series(seed: u64) -> u64 {
    let mut x = seed as f64 + 0.5;
    let mut sum = 0.0f64;
    for i in 1..400_000u32 {
        x = (x * 1.000_001 + 1.0 / i as f64) % 97.0;
        sum += x.sqrt();
    }
    sum.to_bits()
}

extern "C" {
    fn pthread_mutex_lock(m: *mut u64) -> i32;
    fn pthread_mutex_unlock(m: *mut u64) -> i32;
    fn pthread_cond_wait(c: *mut u64, m: *mut u64) -> i32;
    fn pthread_cond_signal(c: *mut u64) -> i32;
    fn pthread_cond_broadcast(c: *mut u64) -> i32;
}

/// All zero is PTHREAD_MUTEX_INITIALIZER and PTHREAD_COND_INITIALIZER in musl.
static mut MUTEX: [u64; 8] = [0; 8];
static mut COND: [u64; 8] = [0; 8];
static mut STAGE: u32 = 0;
static mut WAITING: u32 = 0;

fn c_wait_for(stage: u32) -> i32 {
    let (m, c) = (&raw mut MUTEX as *mut u64, &raw mut COND as *mut u64);
    let mut errors = 0;
    unsafe {
        errors |= pthread_mutex_lock(m);
        (&raw mut WAITING).write_volatile((&raw const WAITING).read_volatile() + 1);
        while (&raw const STAGE).read_volatile() < stage {
            errors |= pthread_cond_wait(c, m);
        }
        errors |= pthread_mutex_unlock(m);
    }
    errors
}

fn main() {
    std::panic::set_hook(Box::new(|_| {})); // its text holds a thread number

    println!("join: {:?}", thread::spawn(|| 6 * 7).join().ok());
    println!("panic is an error: {}", thread::spawn(|| panic!("x")).join().is_err());
    println!("named: {:?}", thread::Builder::new().name("worker".into())
        .spawn(|| thread::current().name().map(String::from)).map(|h| h.join().unwrap()));

    let total = Arc::new(Mutex::new(0u64));
    let handles: Vec<_> = (0..8u64).map(|i| {
        let total = total.clone();
        thread::spawn(move || for k in 0..2000 { *total.lock().unwrap() += i * k; })
    }).collect();
    handles.into_iter().for_each(|h| h.join().unwrap());
    println!("mutex: {}", total.lock().unwrap());

    // The second thread never gives the CPU away: only preemption ends this.
    let (stop, spun) = (AtomicBool::new(false), AtomicU64::new(0));
    thread::scope(|s| {
        s.spawn(|| while !stop.load(SeqCst) { spun.fetch_add(1, SeqCst); });
        while spun.load(SeqCst) == 0 {}
        stop.store(true, SeqCst);
    });
    println!("spinning thread ran: {}", spun.load(SeqCst) > 0);

    let alone: Vec<u64> = (0..4).map(series).collect();
    let together: Vec<u64> = thread::scope(|s| {
        let h: Vec<_> = (0..4).map(|i| s.spawn(move || series(i))).collect();
        h.into_iter().map(|h| h.join().unwrap()).collect()
    });
    println!("floating point: {alone:x?} same in threads: {}", alone == together);

    thread_local!(static LOCAL: Cell<u32> = const { Cell::new(1) });
    LOCAL.set(5);
    let locals: Vec<u32> = (0..6).map(|i| thread::spawn(move || {
        let before = LOCAL.get();
        LOCAL.set(before + i);
        thread::yield_now();
        LOCAL.get()
    })).collect::<Vec<_>>().into_iter().map(|h| h.join().unwrap()).collect();
    println!("thread locals: {locals:?} main: {}", LOCAL.get());

    let (tx, rx) = mpsc::channel();
    for i in 0..4u32 {
        let tx = tx.clone();
        thread::spawn(move || for k in 0..50 { tx.send(i * 100 + k).unwrap(); });
    }
    drop(tx);
    let mut got: Vec<u32> = rx.iter().collect();
    got.sort();
    println!("channel: {} sum {}", got.len(), got.iter().sum::<u32>());

    let (barrier, leaders) = (Barrier::new(5), AtomicU32::new(0));
    let (once, ran) = (Once::new(), AtomicU32::new(0));
    thread::scope(|s| for _ in 0..5 {
        s.spawn(|| {
            for _ in 0..20 {
                if barrier.wait().is_leader() { leaders.fetch_add(1, SeqCst); }
            }
            once.call_once(|| { ran.fetch_add(1, SeqCst); });
        });
    });
    println!("barrier leaders: {} once: {}", leaders.load(SeqCst), ran.load(SeqCst));

    let map = RwLock::new(vec![0u32; 4]);
    thread::scope(|s| for i in 0..4usize {
        let map = &map;
        s.spawn(move || for _ in 0..200 {
            map.write().unwrap()[i] += 1;
            assert!(map.read().unwrap()[i] > 0);
        });
    });
    println!("rwlock: {:?}", map.read().unwrap());

    let pair = (Mutex::new(false), Condvar::new());
    let start = Instant::now();
    let r = pair.1.wait_timeout(pair.0.lock().unwrap(), Duration::from_millis(30)).unwrap();
    let took = start.elapsed();
    println!("condvar timed out: {} in time: {}", r.1.timed_out(), took >= Duration::from_millis(30) && took < Duration::from_secs(3));
    drop(r);
    thread::scope(|s| {
        s.spawn(|| { *pair.0.lock().unwrap() = true; pair.1.notify_one(); });
        let ok = pair.1.wait_while(pair.0.lock().unwrap(), |ready| !*ready).unwrap();
        println!("condvar woken: {}", *ok);
    });
    let start = Instant::now();
    thread::sleep(Duration::from_millis(20));
    let slept = start.elapsed();
    println!("sleep: {}", slept >= Duration::from_millis(20) && slept < Duration::from_secs(10));
    // Three sleeps side by side take about as long as one, not three.
    let start = Instant::now();
    thread::scope(|s| for _ in 0..3 { s.spawn(|| thread::sleep(Duration::from_millis(400))); });
    println!("sleeps overlap: {}", start.elapsed() < Duration::from_millis(1100));

    // More threads than fit at once, one after another.
    println!("200 in turn: {}", (0..200u64).map(|i| thread::spawn(move || i).join().unwrap()).sum::<u64>());

    // musl's own condition variables (what C and C++ programs use).
    let (m, c) = (&raw mut MUTEX as *mut u64, &raw mut COND as *mut u64);
    let errors: i32 = thread::scope(|s| {
        let h: Vec<_> = (0..5).map(|i| s.spawn(move || c_wait_for(1 + i % 2))).collect();
        for stage in 1..=2 {
            loop {
                unsafe {
                    pthread_mutex_lock(m);
                    let all = (&raw const WAITING).read_volatile() == 5;
                    if all { (&raw mut STAGE).write_volatile(stage); pthread_cond_broadcast(c); }
                    pthread_mutex_unlock(m);
                    if all { break; }
                }
                thread::yield_now();
            }
            unsafe { pthread_cond_signal(c); }
        }
        h.into_iter().map(|h| h.join().unwrap()).sum()
    });
    println!("pthread_cond: errors {errors}");

    // The futex call itself. 128 = private.
    let word = AtomicU32::new(7);
    println!("futex wrong value: {}", futex(&word, 128, 8, 0, 0, 0));
    println!("futex wake nobody: {}", futex(&word, 129, 1, 0, 0, 0));
    println!("futex misaligned: {}", syscall(202, [&word as *const _ as u64 + 1, 128, 7, 0, 0, 0]));
    println!("futex bad address: {}", syscall(202, [0x1000, 128, 7, 0, 0, 0]));
    println!("futex kernel address: {}", syscall(202, [0xFFFF_8000_0000_0000, 128, 7, 0, 0, 0]));
    println!("futex empty mask: {}", futex(&word, 137, 7, 0, 0, 0));
    let (short, bad) = ([0i64, 5_000_000], [0i64, 1_000_000_000]);
    println!("futex time out: {}", futex(&word, 128, 7, short.as_ptr() as u64, 0, 0));
    println!("futex bad time: {}", futex(&word, 128, 7, bad.as_ptr() as u64, 0, 0));
    println!("futex past deadline: {}", futex(&word, 137, 7, short.as_ptr() as u64, 0, 1));
    println!("sleep bad time: {}", syscall(35, [bad.as_ptr() as u64, 0, 0, 0, 0, 0]));

    let (a, b) = (AtomicU32::new(0), AtomicU32::new(0));
    thread::scope(|s| {
        let h: Vec<_> = (0..4).map(|_| s.spawn(|| futex(&a, 128, 0, 0, 0, 0))).collect();
        thread::sleep(Duration::from_millis(300)); // all four wait by now
        println!("requeue, stale value: {}", futex(&a, 132, 1, 2, &b as *const _ as u64, 9));
        println!("requeue, wake 1 move 2: {}", futex(&a, 132, 1, 2, &b as *const _ as u64, 0));
        println!("left on the first: {}", futex(&a, 129, 9, 0, 0, 0));
        println!("moved to the second: {}", futex(&b, 129, 9, 0, 0, 0));
        println!("waits returned: {:?}", h.into_iter().map(|h| h.join().unwrap()).collect::<Vec<_>>());
    });
    let masks = AtomicU32::new(0);
    thread::scope(|s| {
        let h = [1u64, 2].map(|bit| { let masks = &masks; s.spawn(move || futex(masks, 137, 0, 0, 0, bit)) });
        thread::sleep(Duration::from_millis(300));
        println!("wake by mask: {}", futex(&masks, 138, 9, 0, 0, 2));
        println!("the other one: {}", futex(&masks, 138, 9, 0, 0, 0xFFFF_FFFF));
        println!("waits returned: {:?}", h.map(|h| h.join().unwrap()));
    });

    // A page taken away and given back keeps its bytes.
    unsafe {
        let p = syscall(9, [0, 4096, 3, 0x22, u64::MAX, 0]) as u64;
        *(p as *mut u64) = 0x1234;
        let none = syscall(10, [p, 4096, 0, 0, 0, 0]);
        let write = syscall(1, [1, p, 8, 0, 0, 0]);
        let back = syscall(10, [p, 4096, 3, 0, 0, 0]);
        println!("PROT_NONE: {none} write from it: {write} back: {back} value {:#x}", *(p as *const u64));
        println!("mprotect after munmap: {} {}", syscall(11, [p, 4096, 0, 0, 0, 0]), syscall(10, [p, 4096, 0, 0, 0, 0]));
    }

    // One thread waits in read while another runs with the direction flag set, as
    // memmove does. A timer tick then goes from the second to the first, inside the
    // kernel, whose copy must still run forwards.
    let mut ends = [0i32; 2];
    println!("pipe: {}", syscall(22, [ends.as_mut_ptr() as u64, 0, 0, 0, 0, 0]));
    let heard = AtomicU32::new(0);
    let whole = thread::scope(|s| {
        let reader = s.spawn(|| {
            let mut whole = 0;
            for round in 1..=20u8 {
                let mut buf = [0xEEu8; 192];
                let n = syscall(0, [ends[0] as u64, buf.as_mut_ptr() as u64 + 64, 64, 0, 0, 0]);
                let mut want = [0xEEu8; 192];
                want[64..128].fill(round);
                whole += (n == 64 && buf == want) as u32;
                heard.store(round as u32, SeqCst);
            }
            whole
        });
        for round in 1..=20u8 {
            thread::sleep(Duration::from_millis(5)); // the reader waits by now
            let data = [round; 64];
            assert_eq!(syscall(1, [ends[1] as u64, data.as_ptr() as u64, 64, 0, 0, 0]), 64);
            unsafe {
                std::arch::asm!("std", "2:", "pause", "cmp dword ptr [{word}], {round:e}", "jne 2b", "cld",
                    word = in(reg) &heard, round = in(reg) round as u32);
            }
        }
        reader.join().unwrap()
    });
    println!("read next to a backward copy: {whole} of 20 right");

    // The process ends with exit_group while another thread still runs.
    thread::spawn(|| loop { thread::yield_now(); });
    std::process::exit(3);
}
