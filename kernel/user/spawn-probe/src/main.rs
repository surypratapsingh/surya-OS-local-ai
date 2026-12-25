//! K6-11 probe: starting programs, pipes and descriptors, through Rust's std
//! and musl. It prints what it sees and judges nothing: the same file runs on
//! Linux and on Nucleus and tools/check-k6-run.py compares the output. PIDs,
//! times and orders that may differ between two correct runs are not printed.
//!
//! It starts itself (/proc/self/exe) with a word that says what to do.

use std::io::{ErrorKind, Read, Write};
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::process::{Child, Command, ExitStatus, Stdio};

const ME: &str = "/proc/self/exe";

extern "C" {
    fn signal(n: i32, handler: usize) -> usize;
    fn pipe2(fds: *mut i32, flags: i32) -> i32;
    fn dup(fd: i32) -> i32;
    fn dup2(old: i32, new: i32) -> i32;
    fn dup3(old: i32, new: i32, flags: i32) -> i32;
    fn close(fd: i32) -> i32;
    fn read(fd: i32, buf: *mut u8, n: usize) -> isize;
    fn write(fd: i32, buf: *const u8, n: usize) -> isize;
    fn fcntl(fd: i32, cmd: i32, arg: i32) -> i32;
    fn poll(fds: *mut [i16; 4], n: u64, timeout: i32) -> i32;
    fn waitpid(pid: i32, status: *mut i32, options: i32) -> i32;
    fn kill(pid: i32, signal: i32) -> i32;
    fn syscall(n: i64, ...) -> i64;
    fn lseek(fd: i32, offset: i64, whence: i32) -> i64;
}

static WORD: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);

const O_NONBLOCK: i32 = 0x800;
const O_CLOEXEC: i32 = 0x8_0000;

/// The call's result, or the error it left.
fn r(v: impl Into<i64>) -> String {
    match v.into() {
        -1 => format!("{:?}", std::io::Error::last_os_error().raw_os_error()),
        v => v.to_string(),
    }
}

fn me(args: &[&str]) -> Command {
    let mut c = Command::new(ME);
    c.args(args);
    c
}

fn ended(s: ExitStatus) -> String {
    format!("code {:?} signal {:?}", s.code(), s.signal())
}

/// What the started copy does.
fn child(args: &[String]) {
    match args[0].as_str() {
        "show" => {
            println!("child args {:?}", &args[1..]);
            println!("child cwd {:?}", std::env::current_dir());
            let mut vars: Vec<_> = std::env::vars().collect();
            vars.sort();
            println!("child env {vars:?}");
            let mut input = String::new();
            println!(
                "child stdin {:?} {input:?}",
                std::io::stdin().read_to_string(&mut input)
            );
            eprintln!("child stderr");
            std::process::exit(3);
        }
        "say" => println!("{}", args[1]),
        "copy" => {
            let n = std::io::copy(&mut std::io::stdin(), &mut std::io::stdout());
            eprintln!("copied {n:?}");
        }
        "sum" => {
            let mut all = Vec::new();
            std::io::stdin().read_to_end(&mut all).unwrap();
            println!(
                "{} bytes, sum {}",
                all.len(),
                all.iter().map(|&b| b as u64).sum::<u64>()
            );
        }
        "abort" => std::process::abort(),
        "null" => unsafe { std::ptr::null_mut::<u32>().write_volatile(1) },
        "ud2" => unsafe { std::arch::asm!("ud2") },
        "wait" => drop(std::io::stdin().read_line(&mut String::new())),
        "spin" => loop {
            std::hint::spin_loop();
        },
        "exit" => std::process::exit(args[1].parse().unwrap()),
        // Write until the other end is gone; with "die", keep SIGPIPE deadly.
        "flood" => {
            if args[1] == "die" {
                unsafe { signal(13, 0) };
            }
            loop {
                if let Err(e) = std::io::stdout().write_all(&[b'x'; 5000]) {
                    eprintln!("flood stopped: {:?}", e.kind());
                    std::process::exit(4);
                }
            }
        }
        // Start one of our own and pass its answer on.
        "nest" => {
            let depth: u32 = args[1].parse().unwrap();
            println!("depth {depth}");
            if depth > 0 {
                let s = me(&["nest", &(depth - 1).to_string()]).status().unwrap();
                std::process::exit(s.code().unwrap() + 1);
            }
        }
        // End at once; the grandchild still holds our stdout.
        "orphan" => {
            me(&["late", "from the orphan"]).spawn().unwrap();
            println!("parent of the orphan ends");
        }
        "late" => {
            std::thread::sleep(std::time::Duration::from_millis(30));
            println!("{}", args[1]);
        }
        // Become another program while a second thread runs: same process.
        "become" => {
            std::thread::spawn(|| {
                std::thread::sleep(std::time::Duration::from_millis(20));
                println!("a thread outlived exec");
            });
            let id = std::process::id().to_string();
            panic!(
                "exec returned: {}",
                me(&["same", &id]).arg0("new name").exec()
            );
        }
        "same" => {
            std::thread::sleep(std::time::Duration::from_millis(60));
            println!(
                "same pid {}, name {:?}",
                args[1] == std::process::id().to_string(),
                std::env::args().next()
            );
        }
        // Two copies of this program have WORD at the same address.
        "futex wait" => {
            println!("waiting");
            let limit = [0i64, 200_000_000];
            println!(
                "woken {}",
                r(unsafe { syscall(202, &WORD, 128, 0, limit.as_ptr()) })
            );
        }
        "futex wake" => println!("woke {}", r(unsafe { syscall(202, &WORD, 129, 1) })),
        "file" => {
            std::fs::write("shared.txt", "written by the child").unwrap();
            // Descriptor 9 was left open for us; 10 was marked close-on-exec.
            println!(
                "inherited {}",
                r(unsafe { write(9, b"-child".as_ptr(), 6) } as i64)
            );
            println!(
                "not inherited {}",
                r(unsafe { write(10, b"no".as_ptr(), 2) } as i64)
            );
        }
        other => panic!("unknown word {other}"),
    }
}

fn output(c: &mut Command) {
    let o = c.output().unwrap();
    println!("{}", ended(o.status));
    print!("{}", String::from_utf8(o.stdout).unwrap());
    print!("{}", String::from_utf8(o.stderr).unwrap());
}

fn starting() {
    println!("== arguments, environment, directory, exit code");
    let mut c = me(&["show", "two words", "", "\u{3c0}=3"])
        .env("NAME", "value")
        .env("EMPTY", "")
        .current_dir("/")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    c.stdin.take().unwrap().write_all(b"hello\nchild").unwrap();
    let o = c.wait_with_output().unwrap();
    println!("{} {:?}", ended(o.status), String::from_utf8(o.stdout));
    println!("{:?}", String::from_utf8(o.stderr));
    println!("== inherited output, in order");
    for i in 0..3 {
        println!("before {i}");
        println!(
            "{}",
            ended(me(&["say", &format!("child {i}")]).status().unwrap())
        );
    }
    println!("== nothing for input, output thrown away");
    println!(
        "{}",
        ended(
            me(&["show"])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .unwrap()
        )
    );
    println!("== exit codes");
    for code in ["0", "1", "255", "256", "-1"] {
        println!("{code}: {}", ended(me(&["exit", code]).status().unwrap()));
    }
}

fn refusals() {
    println!("== programs that do not start");
    std::fs::write("data", "just text").unwrap();
    std::fs::create_dir("dir").unwrap();
    for name in [
        "/none",
        "none",
        "./data",
        "./dir",
        "./data/below",
        "/proc/self/exe/below",
    ] {
        println!(
            "{name}: {:?}",
            Command::new(name).status().map_err(|e| e.kind())
        );
    }
    println!(
        "{:?}",
        me(&["say", "x"])
            .current_dir("/none")
            .status()
            .map_err(|e| e.kind())
    );
    println!(
        "{:?}",
        me(&["say", "x"])
            .current_dir("data")
            .status()
            .map_err(|e| e.kind())
    );
    println!(
        "no children left: {}",
        r(unsafe { waitpid(-1, std::ptr::null_mut(), 0) })
    );
}

fn signals() {
    println!("== ended by a signal");
    for word in ["abort", "null", "ud2"] {
        println!(
            "{word}: {}",
            ended(me(&[word]).stderr(Stdio::null()).status().unwrap())
        );
    }
    for word in ["wait", "spin"] {
        let mut c = me(&[word]).stdin(Stdio::piped()).spawn().unwrap();
        println!("{word}: not ended {:?}", c.try_wait().unwrap().is_none());
        println!("exists {}", r(unsafe { kill(c.id() as i32, 0) }));
        c.kill().unwrap();
        println!("{}", ended(c.wait().unwrap()));
        println!("gone {}", r(unsafe { kill(c.id() as i32, 0) }));
    }
    let mut c = me(&["wait"]).stdin(Stdio::piped()).spawn().unwrap();
    println!("terminate {}", r(unsafe { kill(c.id() as i32, 15) }));
    println!("{}", ended(c.wait().unwrap()));
    println!("== a pipe nobody reads");
    for how in ["error", "die"] {
        let mut c = me(&["flood", how])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let mut some = [0u8; 100_000];
        c.stdout.take().unwrap().read_exact(&mut some).unwrap();
        println!("{} x", some.iter().filter(|&&b| b == b'x').count());
        let o = c.wait_with_output().unwrap();
        println!(
            "{how}: {} {:?}",
            ended(o.status),
            String::from_utf8(o.stderr)
        );
    }
}

fn data() {
    println!("== much data through two pipes");
    let mut c = me(&["copy"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut to = c.stdin.take().unwrap();
    let sent: Vec<u8> = (0..700_001u32)
        .map(|i| (i * 7 / 5 + i / 4096) as u8)
        .collect();
    let copy = sent.clone();
    let t = std::thread::spawn(move || {
        for (i, part) in copy.chunks(9973).enumerate() {
            to.write_all(part).unwrap();
            if i % 7 == 0 {
                std::thread::yield_now();
            }
        }
    });
    let o = c.wait_with_output().unwrap();
    t.join().unwrap();
    println!(
        "{} equal {} {:?}",
        ended(o.status),
        o.stdout == sent,
        String::from_utf8(o.stderr)
    );
    println!("== child to child");
    let mut a = me(&["copy"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let b = me(&["sum"])
        .stdin(a.stdout.take().unwrap())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    a.stdin.take().unwrap().write_all(&sent[..200_000]).unwrap();
    println!(
        "{:?}",
        String::from_utf8(b.wait_with_output().unwrap().stdout)
    );
    println!("{}", ended(a.wait().unwrap()));
}

fn many() {
    println!("== nested");
    println!("{}", ended(me(&["nest", "4"]).status().unwrap()));
    println!("== six at the same time");
    let mut all: Vec<Child> = (0..6)
        .map(|_| {
            me(&["sum"])
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .unwrap()
        })
        .collect();
    for (i, c) in all.iter_mut().enumerate() {
        c.stdin
            .take()
            .unwrap()
            .write_all(&vec![i as u8; 1000 * i])
            .unwrap();
    }
    for c in all.drain(..).rev() {
        print!(
            "{}",
            String::from_utf8(c.wait_with_output().unwrap().stdout).unwrap()
        );
    }
    println!("== started by four threads");
    let threads: Vec<_> = (0..4)
        .map(|i| {
            std::thread::spawn(move || {
                (0..5)
                    .map(|j| {
                        me(&["exit", &(i * 10 + j).to_string()])
                            .status()
                            .unwrap()
                            .code()
                            .unwrap()
                    })
                    .collect::<Vec<_>>()
            })
        })
        .collect();
    for t in threads {
        println!("{:?}", t.join().unwrap());
    }
    println!("== any child");
    let mut codes = Vec::new();
    for code in ["5", "6", "7"] {
        #[allow(clippy::zombie_processes)] // waited for below, by waitpid(-1)
        me(&["exit", code]).spawn().unwrap();
    }
    for _ in 0..3 {
        let mut status = 0;
        unsafe { waitpid(-1, &mut status, 0) };
        codes.push(status);
    }
    codes.sort();
    println!(
        "{codes:?} then {}",
        r(unsafe { waitpid(-1, std::ptr::null_mut(), 0) })
    );
    println!("== a grandchild that outlives its parent");
    output(&mut me(&["orphan"]));
    println!("== the same address in two programs");
    let mut c = me(&["futex wait"]).stdout(Stdio::piped()).spawn().unwrap();
    let mut first = [0u8; 8];
    c.stdout.as_mut().unwrap().read_exact(&mut first).unwrap();
    std::thread::sleep(std::time::Duration::from_millis(20));
    output(&mut me(&["futex wake"]));
    println!(
        "{first:?} {:?}",
        String::from_utf8(c.wait_with_output().unwrap().stdout)
    );
    println!("== exec in place");
    output(&mut me(&["become"]));
}

fn descriptors() {
    println!("== descriptors");
    let mut p = [0i32; 2];
    let mut buf = [0u8; 16];
    unsafe {
        println!(
            "pipe2 {} bad flags {}",
            r(pipe2(p.as_mut_ptr(), O_NONBLOCK)),
            r(pipe2(p.as_mut_ptr(), 1))
        );
        let [rd, wr] = p;
        println!("empty {}", r(read(rd, buf.as_mut_ptr(), 16) as i64));
        println!(
            "wrong end {} {}",
            r(write(rd, buf.as_ptr(), 1) as i64),
            r(read(wr, buf.as_mut_ptr(), 1) as i64)
        );
        println!("seek {}", r(lseek(rd, 0, 0)));
        println!("flags {} {}", r(fcntl(rd, 3, 0)), r(fcntl(wr, 1, 0)));
        let mut total = 0;
        loop {
            let n = write(wr, [7u8; 4096].as_ptr(), 4096);
            if n < 0 {
                break;
            }
            total += n;
        }
        println!("full at {total}: {}", r(write(wr, buf.as_ptr(), 1) as i64));
        let look = |fd: i32, events: i16, ms: i32| {
            let mut f = [fd as i16, 0, events, 0];
            let n = poll(&mut f, 1, ms);
            format!("{n}:{:#x}", f[3])
        };
        println!(
            "poll full: read end {} write end {}",
            look(rd, 1, 0),
            look(wr, 4, 10)
        );
        while read(rd, buf.as_mut_ptr(), 16) > 0 {}
        println!(
            "poll empty: read end {} write end {}",
            look(rd, 1, 10),
            look(wr, 4, -1)
        );
        println!(
            "dup2 {} {} {}",
            r(dup2(wr, 20)),
            r(dup2(wr, wr) - wr),
            r(dup2(25, 21))
        );
        println!("dup3 {} {}", r(dup3(wr, wr, 0)), r(dup3(wr, 21, O_CLOEXEC)));
        println!(
            "cloexec {} {} {}",
            r(fcntl(20, 1, 0)),
            r(fcntl(21, 1, 0)),
            r(fcntl(22, 1, 0))
        );
        println!("dupfd {} {}", r(fcntl(wr, 0, 24)), r(fcntl(24, 1030, 24)));
        println!("cloexec {} {}", r(fcntl(24, 1, 0)), r(fcntl(25, 1, 0)));
        for fd in [wr, 20, 21, 24] {
            close(fd);
        }
        println!(
            "one writer left {} {}",
            r(read(rd, buf.as_mut_ptr(), 1) as i64),
            look(rd, 1, 0)
        );
        close(25);
        println!(
            "none left {} {}",
            r(read(rd, buf.as_mut_ptr(), 1) as i64),
            look(rd, 1, -1)
        );
        println!("close {} {}", r(close(rd)), r(close(rd)));
        println!("poll closed {}", look(rd, 1, -1));
        println!("lowest first {}", r(dup(1) - rd));
        close(rd);
    }
    println!("== files shared with a child");
    use std::os::fd::AsRawFd;
    let mut f = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(true)
        .open("both")
        .unwrap();
    f.write_all(b"parent").unwrap();
    unsafe {
        dup2(f.as_raw_fd(), 9);
        dup3(f.as_raw_fd(), 10, O_CLOEXEC);
        output(&mut me(&["file"]));
        close(9);
        close(10);
    }
    f.write_all(b"-parent").unwrap();
    println!(
        "{:?} {:?}",
        std::fs::read_to_string("both"),
        std::fs::read_to_string("shared.txt")
    );
    println!("== working directory");
    let home = std::env::current_dir().unwrap();
    std::env::set_current_dir("dir").unwrap();
    println!("{:?}", std::env::current_dir().unwrap().strip_prefix(&home));
    println!("{:?}", std::fs::read_to_string("../data"));
    std::fs::write("here", "x").unwrap();
    println!(
        "{:?}",
        std::env::set_current_dir("../none").map_err(|e| e.kind())
    );
    println!(
        "{:?}",
        std::env::set_current_dir("here").map_err(|e| e.kind()) == Err(ErrorKind::NotADirectory)
    );
    std::env::set_current_dir("..").unwrap();
    println!(
        "{:?} {}",
        std::fs::metadata("dir/here").map(|m| m.len()).ok(),
        std::env::current_dir().unwrap() == home
    );
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if !args.is_empty() {
        return child(&args);
    }
    starting();
    refusals();
    signals();
    data();
    many();
    descriptors();
    println!("== the end, with a child still running");
    me(&["late", "never seen"])
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
}
