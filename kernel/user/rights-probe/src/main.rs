//! K6-20 probe: which of a program's pages can run. It prints what it sees and
//! judges nothing: the same file runs on Linux and on Nucleus and
//! tools/check-k6-run.py compares the output.
//!
//! It starts itself (/proc/self/exe) once per place with a word that says where.
//! The copy puts a small function there, calls it, and ends with its result, or
//! is ended by a signal.

use std::os::unix::process::ExitStatusExt;
use std::process::{Command, Stdio};

/// mov eax, 42; ret
const CODE: [u8; 6] = [0xB8, 42, 0, 0, 0, 0xC3];

/// In the read-only data, in the data, and in the zeroed data. Used by address
/// only, so that none is optimised into another place.
static CONSTANT: [u8; 6] = CODE;
static mut DATA: [u8; 6] = CODE;
static mut ZEROED: [u8; 6] = [0; 6];

const PAGE: usize = 4096;
const NONE: i32 = 0;
const READ: i32 = 1;
const WRITE: i32 = 2;

extern "C" {
    fn mmap(addr: *mut u8, len: usize, prot: i32, flags: i32, fd: i32, off: i64) -> *mut u8;
    fn mprotect(addr: *mut u8, len: usize, prot: i32) -> i32;
    fn own_page() -> i32;
}

// A function with a page of its own, so that its page can lose rights while the
// rest of the program keeps running.
std::arch::global_asm!(
    ".text",
    ".balign 4096",
    ".globl own_page",
    "own_page:",
    "mov eax, 42",
    "ret",
    ".balign 4096"
);

fn run(at: *const u8) -> i32 {
    let f: extern "C" fn() -> i32 = unsafe { std::mem::transmute(std::hint::black_box(at)) };
    f()
}

fn put(at: *mut u8) -> *const u8 {
    unsafe { at.copy_from_nonoverlapping(CODE.as_ptr(), CODE.len()) };
    at
}

fn pages(n: usize) -> *mut u8 {
    // MAP_PRIVATE | MAP_ANONYMOUS
    unsafe { mmap(std::ptr::null_mut(), n * PAGE, READ | WRITE, 0x22, -1, 0) }
}

fn rights(at: *mut u8, prot: i32) {
    assert_eq!(unsafe { mprotect(at, PAGE, prot) }, 0);
}

fn child(word: &str) -> i32 {
    match word {
        "code" => unsafe { own_page() },
        "stack" => run(put([0u8; 64].as_mut_ptr())),
        "stack of a thread" => std::thread::spawn(|| run(put([0u8; 64].as_mut_ptr())))
            .join()
            .unwrap(),
        "heap" => run(put(vec![0u8; 64].leak().as_mut_ptr())),
        "large heap" => run(put(vec![0u8; 1 << 20].leak().as_mut_ptr())),
        "mapping" => run(put(pages(3).wrapping_add(PAGE))),
        "constant" => run(&raw const CONSTANT as *const u8),
        "data" => run(&raw const DATA as *const u8),
        "zeroed data" => run(put(&raw mut ZEROED as *mut u8)),
        "mapping made read-only" => {
            let at = pages(1);
            put(at);
            rights(at, READ);
            run(at)
        }
        "mapping hidden and shown" => {
            let at = pages(1);
            put(at);
            rights(at, NONE);
            rights(at, READ | WRITE);
            // Still there, and still writable.
            assert_eq!(unsafe { *at }, CODE[0]);
            run(put(at))
        }
        "code made read-only" => {
            assert_eq!(unsafe { own_page() }, 42);
            rights(own_page as *mut u8, READ);
            unsafe { own_page() }
        }
        "code made writable" => {
            rights(own_page as *mut u8, READ | WRITE);
            run(put(own_page as *mut u8))
        }
        other => panic!("unknown word {other}"),
    }
}

fn main() {
    if let Some(word) = std::env::args().nth(1) {
        std::process::exit(child(&word));
    }
    for word in [
        "code",
        "stack",
        "stack of a thread",
        "heap",
        "large heap",
        "mapping",
        "constant",
        "data",
        "zeroed data",
        "mapping made read-only",
        "mapping hidden and shown",
        "code made read-only",
        "code made writable",
    ] {
        let s = Command::new("/proc/self/exe")
            .arg(word)
            .stdin(Stdio::null())
            .status()
            .unwrap();
        println!("{word}: result {:?} signal {:?}", s.code(), s.signal());
    }
}
