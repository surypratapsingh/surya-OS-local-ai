//! K6-8 gate, guest half: run the static musl programs the selftest image
//! carries and print what they write, between markers.
//!
//! `run_programs` judges nothing. The verdict is tools/check-k6-run.py: it runs the
//! SAME program files on Linux with the same arguments and compares output and
//! exit code. (A kernel-side "expected" string would only repeat our own idea
//! of the right answer.)
//!
//! `run_hostile` does judge: tiny hand-assembled programs that misbehave, and
//! broken images. Each expects a refusal and a kernel that carries on.

use crate::cap::CapSet;
use crate::proc::{self, ProcessExitReason};
use crate::{limine, linux, linuxthread, pmm};

fn module(name: &str) -> Option<&'static [u8]> {
    let m = limine::first_module_matching(name)?;
    Some(unsafe { core::slice::from_raw_parts(m.address as *const u8, m.size as usize) })
}

fn run_one(label: &str, caps: CapSet, image: &'static [u8], argv: &[&str]) {
    sprintln!("K6_RUN_BEGIN {}", label);
    let pid = match linux::spawn_elf(argv[0], caps, image, argv) {
        Ok(pid) => {
            if let Some(p) = proc::get_process_mut(pid) {
                p.image = image;
            }
            pid
        }
        Err(e) => {
            sprintln!("K6_RUN_END {} not-started: {}", label, e);
            return;
        }
    };
    match proc::run_user_process(pid) {
        ProcessExitReason::Exited(code) => sprintln!("K6_RUN_END {} exit={}", label, code),
        other => sprintln!("K6_RUN_END {} killed: {:?}", label, other),
    }
    let _ = proc::reap_process(pid);
}

/// A one-segment ET_EXEC image at 0x400000 holding `code` (gABI chapters 4
/// and 5: 64-byte header, one 56-byte program header, then the code).
struct Tiny([u8; 256]);

const TINY_CODE: usize = 120;

impl Tiny {
    fn new(code: &[u8]) -> Self {
        let mut b = [0u8; 256];
        b[..7].copy_from_slice(&[0x7F, b'E', b'L', b'F', 2, 1, 1]);
        b[16] = 2; // ET_EXEC
        b[18] = 62; // EM_X86_64
        b[20] = 1; // EV_CURRENT
        b[24..32].copy_from_slice(&(0x40_0000 + TINY_CODE as u64).to_le_bytes());
        b[32] = 64; // e_phoff
        b[54] = 56; // e_phentsize
        b[56] = 1; // e_phnum
        b[64] = 1; // PT_LOAD
        b[68] = 5; // PF_R | PF_X
        b[80..88].copy_from_slice(&0x40_0000u64.to_le_bytes()); // p_vaddr
        b[96..104].copy_from_slice(&256u64.to_le_bytes()); // p_filesz
        b[104..112].copy_from_slice(&4096u64.to_le_bytes()); // p_memsz
        b[112..120].copy_from_slice(&4096u64.to_le_bytes()); // p_align
        b[TINY_CODE..TINY_CODE + code.len()].copy_from_slice(code);
        Tiny(b)
    }
}

/// exit(rax): mov edi, eax; mov eax, 60; syscall
const EXIT_RAX: [u8; 9] = [0x89, 0xC7, 0xB8, 60, 0, 0, 0, 0x0F, 0x05];

fn run_code(code: &[u8]) -> ProcessExitReason {
    run_code_with(CapSet::new(), code)
}

fn run_code_with(caps: CapSet, code: &[u8]) -> ProcessExitReason {
    static mut IMAGE: Tiny = Tiny([0; 256]);
    // One program runs at a time, so nothing else reads the last image.
    let image: &'static [u8] = unsafe {
        let slot = &mut *core::ptr::addr_of_mut!(IMAGE);
        *slot = Tiny::new(code);
        &slot.0
    };
    match linux::spawn_elf("tiny", caps, image, &["tiny"]) {
        Ok(pid) => {
            if let Some(p) = proc::get_process_mut(pid) {
                p.image = image;
            }
            let why = proc::run_user_process(pid);
            let _ = proc::reap_process(pid);
            why
        }
        Err(e) => {
            sprintln!("  info  tiny program refused: {}", e);
            ProcessExitReason::None
        }
    }
}

/// `code` followed by EXIT_RAX.
struct WithExit([u8; 128]);

fn with_exit(code: &[u8]) -> WithExit {
    let mut b = [0u8; 128];
    b[..code.len()].copy_from_slice(code);
    b[code.len()..code.len() + 9].copy_from_slice(&EXIT_RAX);
    WithExit(b)
}

/// Run `code`, then exit with the low 8 bits of what it left in rax.
fn rax_after(code: &[u8]) -> ProcessExitReason {
    run_code(&with_exit(code).0)
}

/// The exit reason for a call that returned `-errno`.
fn errno(n: i64) -> ProcessExitReason {
    ProcessExitReason::Exited((-n) as u64 & 0xFF)
}

/// One system call with four arguments, then exit(rax): movabs rdi, rsi, rdx
/// and r10; mov eax, nr; syscall.
fn one_call(caps: CapSet, nr: u32, args: [u64; 4]) -> ProcessExitReason {
    one_call_with(caps, nr, args, b"")
}

/// `one_call`, with `text` (and its NUL) at TEXT_AT, after the 47 + 9 bytes of
/// code, for an argument to name.
fn one_call_with(caps: CapSet, nr: u32, args: [u64; 4], text: &[u8]) -> ProcessExitReason {
    let mut code = [0u8; 47];
    for (i, (op, arg)) in [[0x48, 0xBF], [0x48, 0xBE], [0x48, 0xBA], [0x49, 0xBA]]
        .iter()
        .zip(args)
        .enumerate()
    {
        code[i * 10..i * 10 + 2].copy_from_slice(op);
        code[i * 10 + 2..i * 10 + 10].copy_from_slice(&arg.to_le_bytes());
    }
    code[40] = 0xB8;
    code[41..45].copy_from_slice(&nr.to_le_bytes());
    code[45..].copy_from_slice(&[0x0F, 0x05]);
    let mut all = with_exit(&code).0;
    all[56..56 + text.len()].copy_from_slice(text);
    run_code_with(caps, &all)
}

/// `bytes` at c[*n..].
fn put(c: &mut [u8], n: &mut usize, bytes: &[u8]) {
    c[*n..*n + bytes.len()].copy_from_slice(bytes);
    *n += bytes.len();
}

/// mov edi, a; mov esi, b; mov eax, nr; syscall.
fn put_call(c: &mut [u8], n: &mut usize, nr: u8, a: u8, b: u8) {
    put(c, n, &[0xbf, a, 0, 0, 0, 0xbe, b, 0, 0, 0]);
    put(c, n, &[0xb8, nr, 0, 0, 0, 0xf, 5]);
}

const TEXT_AT: u64 = 0x40_0000 + TINY_CODE as u64 + 56;

/// fd = open("/dev/null", O_WRONLY); r = system call `nr`(fd, at, n);
/// exit(r >> shift). `list` lies at NULL_LIST.
fn on_null(caps: CapSet, nr: u8, at: u64, n: u64, shift: u8, list: [u64; 4]) -> ProcessExitReason {
    let mut b = [0u8; 103];
    b[..23].copy_from_slice(&[
        0xB8, 2, 0, 0, 0, 0xBF, 0xB5, 0, 0x40, 0, 0xBE, 1, 0, 0, 0, 0x31, 0xD2, 0x0F, 5, 0x89,
        0xC7, 0x48, 0xBE,
    ]);
    b[23..31].copy_from_slice(&at.to_le_bytes());
    b[31..33].copy_from_slice(&[0x48, 0xBA]);
    b[33..41].copy_from_slice(&n.to_le_bytes());
    b[41..52].copy_from_slice(&[0xB8, nr, 0, 0, 0, 0x0F, 5, 0x48, 0xC1, 0xF8, shift]);
    b[52..61].copy_from_slice(&EXIT_RAX);
    b[61..71].copy_from_slice(b"/dev/null\0");
    for (slot, v) in b[71..].as_chunks_mut::<8>().0.iter_mut().zip(list) {
        *slot = v.to_le_bytes();
    }
    run_code_with(caps, &b)
}

/// open(`dir`, O_DIRECTORY), getdents64 into the stack, exit(bytes). With
/// `make`, that file is created first and stays open. The strings lie after the
/// code, 90 and 106 bytes into it, and the code is 69 bytes at most.
fn list_dir(caps: CapSet, dir: &[u8], make: Option<&[u8]>) -> ProcessExitReason {
    const DIR_AT: usize = 90;
    const MAKE_AT: usize = 106;
    let at = |off: usize| ((0x40_0000 + TINY_CODE + off) as u32).to_le_bytes();
    let mut code = [0u8; 136];
    let mut n = 0;
    let mut emit = |bytes: &[u8]| {
        code[n..n + bytes.len()].copy_from_slice(bytes);
        n += bytes.len();
    };
    if make.is_some() {
        // mov eax, 2; mov edi, file; mov esi, O_WRONLY | O_CREAT; xor edx, edx; syscall
        emit(&[0xB8, 2, 0, 0, 0, 0xBF]);
        emit(&at(MAKE_AT));
        emit(&[0xBE, 0x41, 0, 0, 0, 0x31, 0xD2, 0x0F, 5]);
    }
    // mov eax, 2; mov edi, dir; mov esi, O_DIRECTORY; xor edx, edx; syscall
    emit(&[0xB8, 2, 0, 0, 0, 0xBF]);
    emit(&at(DIR_AT));
    emit(&[0xBE, 0, 0, 1, 0, 0x31, 0xD2, 0x0F, 5]);
    // mov edi, eax; mov eax, 217; lea rsi, [rsp-1024]; mov edx, 1024; syscall
    emit(&[
        0x89, 0xC7, 0xB8, 217, 0, 0, 0, 0x48, 0x8D, 0xB4, 0x24, 0, 0xFC, 0xFF, 0xFF, 0xBA, 0, 4, 0,
        0, 0x0F, 5,
    ]);
    emit(&EXIT_RAX);
    code[DIR_AT..DIR_AT + dir.len()].copy_from_slice(dir);
    if let Some(file) = make {
        code[MAKE_AT..MAKE_AT + file.len()].copy_from_slice(file);
    }
    run_code_with(caps, &code)
}

const NULL_LIST: u64 = 0x40_0000 + TINY_CODE as u64 + 71;

fn run_hostile() -> (u64, u64) {
    let (mut passed, mut failed) = (0, 0);
    let mut check = |ok: bool, what: &str| {
        sprintln!("  {}  k6-8: {}", if ok { "ok  " } else { "FAIL" }, what);
        if ok {
            passed += 1;
        } else {
            failed += 1;
        }
    };
    let free_before = pmm::frames_free();

    // mov eax, 2; mov edi, 5; int 0x80 (native exit(5) if it were served)
    let r = rax_after(&[0xB8, 2, 0, 0, 0, 0xBF, 5, 0, 0, 0, 0xCD, 0x80]);
    check(r == errno(38), "int 0x80 from a Linux program is -ENOSYS");

    // mov eax, 57; syscall (Linux fork, not provided)
    let r = rax_after(&[0xB8, 57, 0, 0, 0, 0x0F, 0x05]);
    check(r == errno(38), "a call that is not provided is -ENOSYS");

    // mov eax, 60; mov edi, 7; syscall; mov rdi, rax; mov eax, 2; int 0x80
    let native = [
        0xB8, 60, 0, 0, 0, 0xBF, 7, 0, 0, 0, 0x0F, 0x05, 0x48, 0x89, 0xC7, 0xB8, 2, 0, 0, 0, 0xCD,
        0x80,
    ];
    let r = proc::spawn_user("native", CapSet::new(), &native).map(|pid| {
        let why = proc::run_user_process(pid);
        let _ = proc::reap_process(pid);
        why
    });
    check(
        r == Ok(ProcessExitReason::Exited(-38i64 as u64)),
        "syscall from a native process is -ENOSYS",
    );

    // xor esp, esp; mov eax, 60; mov edi, 9; syscall
    let r = run_code(&[0x31, 0xE4, 0xB8, 60, 0, 0, 0, 0xBF, 9, 0, 0, 0, 0x0F, 0x05]);
    check(
        r == ProcessExitReason::Exited(9),
        "syscall with a null user stack uses the kernel stack",
    );

    // mov eax, 11; mov edi, 0x10000; mov rsi, 0x7FFFFFFE0000; syscall
    let r = rax_after(&[
        0xB8, 11, 0, 0, 0, 0xBF, 0, 0, 1, 0, 0x48, 0xBE, 0, 0, 0xFE, 0xFF, 0xFF, 0x7F, 0, 0, 0x0F,
        0x05,
    ]);
    check(
        r == errno(22),
        "munmap of the whole address space is refused",
    );

    // mov eax, 158; mov edi, 0x1002; mov rsi, 1 << 63; syscall
    let r = rax_after(&[
        0xB8, 158, 0, 0, 0, 0xBF, 2, 0x10, 0, 0, 0x48, 0xBE, 0, 0, 0, 0, 0, 0, 0, 0x80, 0x0F, 0x05,
    ]);
    check(
        r == errno(1),
        "a non-canonical FS base is refused, not loaded",
    );

    // mov eax, 318; mov rdi, 0xFFFF800000000000; mov esi, 8; mov edx, 4; syscall
    let r = rax_after(&[
        0xB8, 62, 1, 0, 0, 0x48, 0xBF, 0, 0, 0, 0, 0, 0x80, 0xFF, 0xFF, 0xBE, 8, 0, 0, 0, 0xBA, 4,
        0, 0, 0, 0x0F, 0x05,
    ]);
    check(r == errno(14), "getrandom into kernel memory is -EFAULT");

    // mov byte ptr [0x400000], 1
    let r = run_code(&[0xC6, 0x04, 0x25, 0, 0, 0x40, 0, 1]);
    check(
        matches!(
            r,
            ProcessExitReason::Fault {
                vector: 14,
                code: 7,
                cr2: 0x40_0000,
                ..
            }
        ),
        "a write to the program's read-only text kills it",
    );

    // push 0x7F80; ldmxcsr [rsp]; mov eax, 0 (round toward zero, then leave)
    let r = rax_after(&[
        0x68, 0x80, 0x7F, 0, 0, 0x0F, 0xAE, 0x14, 0x24, 0xB8, 0, 0, 0, 0,
    ]);
    // push 0; stmxcsr [rsp]; mov eax, [rsp]; shr eax, 8
    let s = rax_after(&[
        0x6A, 0, 0x0F, 0xAE, 0x1C, 0x24, 0x8B, 0x04, 0x24, 0xC1, 0xE8, 8,
    ]);
    check(
        r == ProcessExitReason::Exited(0) && s == ProcessExitReason::Exited(0x1F),
        "a rounding mode set by one program does not reach the next",
    );

    // mov eax, 2; mov edi, 0x400000; xor esi, esi; syscall (open, no fs:read)
    let r = rax_after(&[
        0xB8, 2, 0, 0, 0, 0xBF, 0, 0, 0x40, 0, 0x31, 0xF6, 0x0F, 0x05,
    ]);
    check(
        r == errno(13),
        "open without the fs:read capability is -EACCES",
    );

    // Same call for writing: esi = O_WRONLY | O_CREAT
    let caps = CapSet::from_manifest(&[("fs:read", true)]).unwrap_or(CapSet::new());
    let mut code = [0u8; 23];
    code[..14].copy_from_slice(&[0xB8, 2, 0, 0, 0, 0xBF, 0, 0, 0x40, 0, 0xBE, 0x41, 0, 0]);
    code[14..17].copy_from_slice(&[0, 0x0F, 0x05]);
    code[17..].copy_from_slice(&[0x90; 6]);
    let r = run_code_with(caps, &with_exit(&code).0);
    check(
        r == errno(13),
        "creating a file without fs:write is -EACCES",
    );

    // stat("corpus/domain_claims.jsonl"), exit with the low byte of st_size;
    // Limine's size for that module is the reference:
    // mov eax, 4; mov edi, path; lea rsi, [rsp-256]; syscall; mov eax, [rsp-208]
    if let Some(data) = module("/DOMAIN.TXT") {
        let head = [
            0xB8, 4, 0, 0, 0, 0xBF, 0x9C, 0, 0x40, 0, 0x48, 0x8D, 0xB4, 0x24, 0, 0xFF, 0xFF, 0xFF,
            0x0F, 0x05, 0x8B, 0x84, 0x24, 0x30, 0xFF, 0xFF, 0xFF,
        ];
        let path = b"corpus/domain_claims.jsonl";
        let mut code = [0u8; 63]; // the path's NUL is the last byte
        code[..27].copy_from_slice(&head);
        code[27..36].copy_from_slice(&EXIT_RAX);
        code[36..62].copy_from_slice(path);
        let caps = CapSet::from_manifest(&[("fs:read", true)]).unwrap_or(CapSet::new());
        let r = run_code_with(caps, &code);
        check(
            r == ProcessExitReason::Exited(data.len() as u64 & 0xFF),
            "stat reports the file's size",
        );
    }

    // fd = open("/a", O_WRONLY | O_CREAT); write(fd, "/a", 2); exit(rax)
    let rw =
        CapSet::from_manifest(&[("fs:read", true), ("fs:write", true)]).unwrap_or(CapSet::new());
    let make = [
        0xB8, 2, 0, 0, 0, 0xBF, 0xA5, 0, 0x40, 0, 0xBE, 0x41, 0, 0, 0, 0x0F, 0x05, 0x89, 0xC7,
        0xBE, 0xA5, 0, 0x40, 0, 0xBA, 2, 0, 0, 0, 0xB8, 1, 0, 0, 0, 0x0F, 0x05,
    ];
    let mut code = with_exit(&make).0;
    code[45..47].copy_from_slice(b"/a");
    let r = run_code_with(rw, &code);
    // The next process: stat("/a", rsp - 256)
    let look = [
        0xB8, 4, 0, 0, 0, 0xBF, 0x95, 0, 0x40, 0, 0x48, 0x8D, 0xB4, 0x24, 0, 0xFF, 0xFF, 0xFF,
        0x0F, 0x05,
    ];
    let mut code = with_exit(&look).0;
    code[29..31].copy_from_slice(b"/a");
    let s = run_code_with(rw, &code);
    check(
        r == ProcessExitReason::Exited(2) && s == errno(2),
        "a file left behind is gone with its process",
    );

    // K6-13: a directory that exists because boot files are below it can be
    // listed. A linux_dirent64 is (19 + name + NUL) rounded up to 8 bytes
    // (getdents64(2)): "." and ".." are 24 each, "k13" 24, and the three
    // names below corpus/ (18, 19, 19 bytes) 40 each.
    let r = list_dir(rw, b"/tmp", None);
    check(
        r == ProcessExitReason::Exited(48),
        "an empty boot-file directory lists . and ..",
    );
    let r = list_dir(rw, b"/tmp", Some(b"/tmp/k13"));
    check(
        r == ProcessExitReason::Exited(72),
        "a file made in a boot-file directory is listed in it",
    );
    let corpus = ["/GTRUTH.TXT", "/WRONG.TXT", "/DOMAIN.TXT"];
    if corpus.iter().all(|m| module(m).is_some()) {
        let r = list_dir(rw, b"corpus", None);
        check(
            r == ProcessExitReason::Exited(168),
            "the boot files below a directory are listed in it",
        );
    }

    // Fill 992 KiB of stack with ones, then exit:
    // std; lea rdi, [rsp-8]; mov ecx, 0x1F000; mov rax, -1; rep stosq
    let r = rax_after(&[
        0xFD, 0x48, 0x8D, 0x7C, 0x24, 0xF8, 0xB9, 0, 0xF0, 1, 0, 0x48, 0xC7, 0xC0, 0xFF, 0xFF,
        0xFF, 0xFF, 0xF3, 0x48, 0xAB,
    ]);
    // The next program gets those frames. Scan its page past the file bytes:
    // mov edi, 0x400100; mov ecx, 0xF00; xor eax, eax; repe scasb; setne al
    let s = rax_after(&[
        0xBF, 0, 1, 0x40, 0, 0xB9, 0, 0x0F, 0, 0, 0x31, 0xC0, 0xF3, 0xAE, 0x0F, 0x95, 0xC0,
    ]);
    check(
        r == ProcessExitReason::Exited(0xFF) && s == ProcessExitReason::Exited(0),
        "memory past the file bytes is zero, not the last program's data",
    );

    // Threads (linuxthread.rs). THREAD below is CLONE_VM | FS | FILES |
    // SIGHAND | THREAD | SYSVSEM. The exit codes of "last" and the kill of
    // "fault" are what Linux 6.18 gives for the same bytes.
    // clone(SIGCHLD): a new process
    let r = rax_after(&[0xb8, 0x38, 0, 0, 0, 0xbf, 0x11, 0, 0, 0, 0x31, 0xf6, 0xf, 5]);
    check(r == errno(11), "fork by clone is -EAGAIN");

    // clone(THREAD | SETTLS, stack, 0, 0, tls = 1 << 63)
    let r = rax_after(&[
        0xb8, 0x38, 0, 0, 0, 0xbf, 0, 0xf, 0xd, 0, 0xbe, 0, 0, 0x50, 0, 0x49, 0xb8, 0, 0, 0, 0, 0,
        0, 0, 0x80, 0xf, 5,
    ]);
    check(
        r == errno(1),
        "a thread with a non-canonical FS base is refused",
    );

    // Start threads that spin until clone fails; exit_group(how many)
    let r = run_code(&[
        0x31, 0xdb, 0xb8, 0x38, 0, 0, 0, 0xbf, 0, 0xf, 5, 0, 0x48, 0x8d, 0xb4, 0x24, 0, 0xff, 0xff,
        0xff, 0xf, 5, 0x85, 0xc0, 0x74, 6, 0x78, 6, 0xff, 0xc3, 0xeb, 0xe2, 0xeb, 0xfe, 0x89, 0xdf,
        0xb8, 0xe7, 0, 0, 0, 0xf, 5,
    ]);
    check(
        r == ProcessExitReason::Exited(linuxthread::MAX_THREADS as u64 - 1),
        "threads stop at the limit and the first one still runs",
    );

    // futex(0x400000, WAIT | PRIVATE, its value, no time limit)
    let r = run_code(&[
        0xb8, 0xca, 0, 0, 0, 0xbf, 0, 0, 0x40, 0, 0xbe, 0x80, 0, 0, 0, 0xba, 0x7f, 0x45, 0x4c,
        0x46, 0x45, 0x31, 0xd2, 0xf, 5,
    ]);
    check(
        r == ProcessExitReason::Exited(137),
        "a program whose every thread waits for ever is ended",
    );

    // The first thread does exit(5), the second later exit(9)
    let r = run_code(&[
        0xb8, 0x38, 0, 0, 0, 0xbf, 0, 0xf, 5, 0, 0x48, 0x8d, 0xb4, 0x24, 0, 0xff, 0xff, 0xff, 0xf,
        5, 0x85, 0xc0, 0x74, 0xc, 0xbf, 5, 0, 0, 0, 0xb8, 0x3c, 0, 0, 0, 0xf, 5, 0xb9, 0, 0, 0, 1,
        0xe2, 0xfe, 0xbf, 9, 0, 0, 0, 0xb8, 0x3c, 0, 0, 0, 0xf, 5,
    ]);
    check(
        r == ProcessExitReason::Exited(9),
        "the last thread to exit ends the program with its code",
    );

    // The second thread runs ud2 while the first spins
    let r = run_code(&[
        0xb8, 0x38, 0, 0, 0, 0xbf, 0, 0xf, 5, 0, 0x48, 0x8d, 0xb4, 0x24, 0, 0xff, 0xff, 0xff, 0xf,
        5, 0x85, 0xc0, 0x74, 2, 0xeb, 0xfe, 0xf, 0xb,
    ]);
    check(
        matches!(r, ProcessExitReason::Fault { vector: 6, .. }),
        "a fault in one thread ends the whole program",
    );

    // mremap(0x500000, 0x1000, 0x2000, 0), where nothing is mapped
    let r = rax_after(&[
        0xb8, 0x19, 0x0, 0x0, 0x0, 0xbf, 0x0, 0x0, 0x50, 0x0, 0xbe, 0x0, 0x10, 0x0, 0x0, 0xba, 0x0,
        0x20, 0x0, 0x0, 0x45, 0x31, 0xd2, 0xf, 0x5,
    ]);
    check(
        r == errno(14),
        "mremap of an address that is not mapped is -EFAULT",
    );
    // p = mmap of two pages; mremap(p, 0x2000, 0x1000, 0) == p or exit(1);
    // write to p + 0xFFF, then to p + 0x1000
    let r = run_code(&[
        0x31, 0xff, 0xbe, 0x0, 0x20, 0x0, 0x0, 0xba, 0x3, 0x0, 0x0, 0x0, 0x41, 0xba, 0x22, 0x0,
        0x0, 0x0, 0x49, 0xc7, 0xc0, 0xff, 0xff, 0xff, 0xff, 0x45, 0x31, 0xc9, 0xb8, 0x9, 0x0, 0x0,
        0x0, 0xf, 0x5, 0x48, 0x89, 0xc3, 0x48, 0x89, 0xc7, 0xbe, 0x0, 0x20, 0x0, 0x0, 0xba, 0x0,
        0x10, 0x0, 0x0, 0x45, 0x31, 0xd2, 0xb8, 0x19, 0x0, 0x0, 0x0, 0xf, 0x5, 0x48, 0x39, 0xd8,
        0x75, 0xe, 0xc6, 0x83, 0xff, 0xf, 0x0, 0x0, 0x1, 0xc6, 0x83, 0x0, 0x10, 0x0, 0x0, 0x1,
        0xbf, 0x1, 0x0, 0x0, 0x0, 0xb8, 0x3c, 0x0, 0x0, 0x0, 0xf, 0x5,
    ]);
    check(
        matches!(r, ProcessExitReason::Fault { vector: 14, cr2, .. } if cr2 & 0xFFF == 0),
        "mremap to a smaller size takes the rest away",
    );

    // The calls Python needs (K6-12). KERNEL is an address no program may
    // name; 0x400000 holds the program's ELF header, a path that is not there.
    // tests/linux_errno_ref.py asks Linux for the same calls.
    const KERNEL: u64 = 0xFFFF_8000_0000_0000;
    const HERE: u64 = -100i64 as u64; // AT_FDCWD
    const EMPTY: u64 = 0x40_0007; // a zero byte in the ELF header: ""
    const OUT: u64 = 0x7FFF_FFFE_0000; // in the stack
    let none = CapSet::new();
    for (what, caps, nr, args, want) in [
        (
            "writev, list in the kernel",
            none,
            20,
            [1, KERNEL, 1, 0],
            14,
        ),
        (
            "writev, more than 1024 parts",
            none,
            20,
            [1, 0, 1025, 0],
            22,
        ),
        (
            "mremap of the kernel",
            none,
            25,
            [KERNEL, 4096, 4096, 0],
            14,
        ),
        ("mremap to size 0", none, 25, [0x50_0000, 4096, 0, 0], 22),
        (
            "prlimit, answer into the kernel",
            none,
            302,
            [0, 3, 0, KERNEL],
            14,
        ),
        ("prlimit of limit 16", none, 302, [0, 16, 0, 0], 22),
        (
            "prlimit of another process",
            none,
            302,
            [999_999, 3, 0, 0],
            3,
        ),
        (
            "utimensat, path in the kernel",
            rw,
            280,
            [HERE, KERNEL, 0, 0],
            14,
        ),
        (
            "utimensat of a closed descriptor",
            rw,
            280,
            [9999, 0, 0, 0],
            9,
        ),
        (
            "chmod, path in the kernel",
            rw,
            90,
            [KERNEL, 0o600, 0, 0],
            14,
        ),
        (
            "readlink, path in the kernel",
            rw,
            89,
            [KERNEL, 0, 8, 0],
            14,
        ),
        (
            "mremap with an unknown flag",
            none,
            25,
            [0x50_0000, 4096, 4096, 0x80],
            22,
        ),
        (
            "mremap FIXED without MAYMOVE",
            none,
            25,
            [0x50_0000, 4096, 4096, 2],
            22,
        ),
        (
            "newfstatat with an unknown flag",
            rw,
            262,
            [HERE, EMPTY, OUT, 0x4000_0000],
            22,
        ),
        (
            "newfstatat of a closed descriptor itself",
            rw,
            262,
            [9999, EMPTY, OUT, 0x1000],
            9,
        ),
        (
            "newfstatat of a descriptor itself",
            none,
            262,
            [1, EMPTY, OUT, 0x1000],
            0,
        ),
        (
            "newfstatat of the working directory itself",
            rw,
            262,
            [HERE, EMPTY, OUT, 0x1000],
            0,
        ),
        (
            "newfstatat of no path, without the flag",
            rw,
            262,
            [HERE, EMPTY, OUT, 0],
            2,
        ),
        (
            "open of a directory that is not there",
            rw,
            2,
            [0x40_0000, 0x1_0000, 0, 0],
            2,
        ),
        ("access, path in the kernel", rw, 21, [KERNEL, 0, 0, 0], 14),
        (
            "access of a path that is not there",
            rw,
            21,
            [0x40_0000, 0, 0, 0],
            2,
        ),
        (
            "access with an unknown mode bit",
            rw,
            21,
            [0x40_0000, 8, 0, 0],
            22,
        ),
        (
            "faccessat of a path that is not there",
            rw,
            269,
            [HERE, 0x40_0000, 0, 0],
            2,
        ),
        (
            "faccessat2 with an unknown flag",
            rw,
            439,
            [HERE, 0x40_0000, 0, 0x4000_0000],
            22,
        ),
        (
            "writev with no parts, closed descriptor",
            none,
            20,
            [9999, 0, 0, 0],
            9,
        ),
        (
            "readv with no parts, closed descriptor",
            none,
            19,
            [9999, 0, 0, 0],
            9,
        ),
        (
            "readv with no parts, write-only descriptor",
            none,
            19,
            [1, 0, 0, 0],
            9,
        ),
        (
            "writev with no parts, read-only descriptor",
            none,
            20,
            [0, 0, 0, 0],
            9,
        ),
        (
            "readv with no parts, readable descriptor",
            none,
            19,
            [0, 0, 0, 0],
            0,
        ),
        ("readlink with size 0", rw, 89, [KERNEL, 0, 0, 0], 22),
        (
            "readlink of a path that is not there, size 0",
            rw,
            89,
            [0x40_0000, 0, 0, 0],
            22,
        ),
        (
            "utimensat of no path at the working directory",
            rw,
            280,
            [HERE, 0, 0, 0],
            14,
        ),
        (
            "prlimit of limit 16 with a new value",
            none,
            302,
            [0, 16, 0x40_0000, 0],
            22,
        ),
        (
            "prlimit of limit 16, another process",
            none,
            302,
            [999_999, 16, 0, 0],
            3,
        ),
        (
            "statfs, path in the kernel",
            rw,
            137,
            [KERNEL, OUT, 0, 0],
            14,
        ),
        (
            "statfs of a path that is not there",
            rw,
            137,
            [0x40_0000, OUT, 0, 0],
            2,
        ),
        ("flock of a closed descriptor", none, 73, [9999, 2, 0, 0], 9),
        ("flock with no operation", none, 73, [1, 0, 0, 0], 22),
        (
            "flock with shared and exclusive",
            none,
            73,
            [1, 3, 0, 0],
            22,
        ),
        // The rest are rules of Nucleus, not of Linux.
        (
            "mremap to a fixed address",
            none,
            25,
            [0x50_0000, 8192, 4096, 3],
            22,
        ),
        ("chmod without fs:write", none, 90, [0x40_0000, 0, 0, 0], 13),
        (
            "utimensat without fs:write",
            none,
            280,
            [HERE, 0x40_0000, 0, 0],
            13,
        ),
        ("setting a limit", none, 302, [0, 3, 0x40_0000, 0], 1),
        ("access without fs:read", none, 21, [0x40_0000, 0, 0, 0], 13),
        (
            "faccessat without fs:read",
            none,
            269,
            [HERE, 0x40_0000, 0, 0],
            13,
        ),
        (
            "faccessat2 without fs:read",
            none,
            439,
            [HERE, 0x40_0000, 0, 0],
            13,
        ),
        (
            "readlink without fs:read",
            none,
            89,
            [0x40_0000, 0, 8, 0],
            13,
        ),
        (
            "newfstatat without fs:read",
            none,
            262,
            [HERE, 0x40_0000, OUT, 0],
            13,
        ),
        ("fchmod without fs:write", none, 91, [1, 0o600, 0, 0], 13),
        (
            "statfs without fs:read",
            none,
            137,
            [0x40_0000, OUT, 0, 0],
            13,
        ),
        (
            "utimensat of no path, without fs:write",
            none,
            280,
            [HERE, 0, 0, 0],
            13,
        ),
    ] {
        check(one_call(caps, nr, args) == errno(want), what);
    }
    // access(2): the first row is what Linux answers too (tests/linux_errno_ref.py).
    // The others are what Nucleus reports for its own files: it is the owner of
    // them all and /dev/null is 0620, as stat says.
    for (what, caps, nr, args, text, want) in [
        (
            "access below /dev/null",
            rw,
            21,
            [TEXT_AT, 0, 0, 0],
            b"/dev/null/x".as_slice(),
            20,
        ),
        (
            "access of /tmp to read, write and search",
            rw,
            21,
            [TEXT_AT, 7, 0, 0],
            b"/tmp".as_slice(),
            0,
        ),
        (
            "access of a file not in /tmp",
            rw,
            21,
            [TEXT_AT, 0, 0, 0],
            b"/tmp/none".as_slice(),
            2,
        ),
        (
            "access of /dev/null to search",
            rw,
            21,
            [TEXT_AT, 1, 0, 0],
            b"/dev/null".as_slice(),
            13,
        ),
        (
            "access of /dev/null to write",
            rw,
            21,
            [TEXT_AT, 2, 0, 0],
            b"/dev/null".as_slice(),
            0,
        ),
        (
            "faccessat of /tmp to write",
            rw,
            269,
            [HERE, TEXT_AT, 2, 0],
            b"/tmp".as_slice(),
            0,
        ),
        (
            "statfs of /tmp",
            rw,
            137,
            [TEXT_AT, OUT, 0, 0],
            b"/tmp".as_slice(),
            0,
        ),
        (
            "statfs of /tmp, answer into the kernel",
            rw,
            137,
            [TEXT_AT, KERNEL, 0, 0],
            b"/tmp".as_slice(),
            14,
        ),
        (
            "faccessat2 of /tmp, AT_EACCESS",
            rw,
            439,
            [HERE, TEXT_AT, 4, 0x200],
            b"/tmp".as_slice(),
            0,
        ),
    ] {
        check(one_call_with(caps, nr, args, text) == errno(want), what);
    }
    // The files below the home directory are the boot image: read-only.
    let image = [
        ("access of a boot file to read", 4, 0),
        ("access of a boot file to write", 2, 30),
        ("access of a boot file to run", 1, 13),
    ];
    if module("/DOMAIN.TXT").is_some() {
        for (what, mode, want) in image {
            let args = [TEXT_AT, mode, 0, 0];
            let r = one_call_with(rw, 21, args, b"corpus/domain_claims.jsonl");
            check(r == errno(want), what);
        }
    }
    // Lengths whose sum or cast overflows, on /dev/null, which never looks at
    // the bytes. 0x7F is the top of 0x7FFFF000, the most one call moves.
    const LONGEST: u64 = i64::MAX as u64;
    const BASE: u64 = 0x40_0000;
    for (what, nr, at, n, shift, list, want) in [
        (
            "writev, two parts of the greatest length",
            20,
            NULL_LIST,
            2,
            0,
            [BASE, LONGEST, BASE, LONGEST],
            errno(14),
        ),
        (
            "writev, second part of length -1",
            20,
            NULL_LIST,
            2,
            0,
            [BASE, 5, BASE, u64::MAX],
            errno(22),
        ),
        (
            "writev, more than 0x7FFFF000 bytes in all",
            20,
            NULL_LIST,
            2,
            24,
            [BASE, 0x7FFF_F000, BASE, 0x100_0000],
            ProcessExitReason::Exited(0x7F),
        ),
        (
            "write of length -5",
            1,
            BASE,
            -5i64 as u64,
            0,
            [0; 4],
            errno(14),
        ),
        (
            "write of more than 0x7FFFF000 bytes",
            1,
            BASE,
            1 << 40,
            24,
            [0; 4],
            ProcessExitReason::Exited(0x7F),
        ),
    ] {
        check(on_null(rw, nr, at, n, shift, list) == want, what);
    }
    // fd = open("/a", O_RDWR | O_CREAT, 0600); lseek(fd, 1 << 20, SEEK_SET);
    // write(fd, "/a", 0); lseek(fd, 1 << 19, SEEK_SET); read(fd, rsp - 64, 1)
    let r = run_code_with(
        rw,
        &[
            0xb8, 2, 0, 0, 0, 0xbf, 0xd9, 0, 0x40, 0, 0xbe, 0x42, 0, 0, 0, 0xba, 0x80, 1, 0, 0,
            0xf, 5, 0x89, 0xc3, 0x89, 0xdf, 0xbe, 0, 0, 0x10, 0, 0x31, 0xd2, 0xb8, 8, 0, 0, 0, 0xf,
            5, 0x89, 0xdf, 0xbe, 0xd9, 0, 0x40, 0, 0x31, 0xd2, 0xb8, 1, 0, 0, 0, 0xf, 5, 0x89,
            0xdf, 0xbe, 0, 0, 8, 0, 0x31, 0xd2, 0xb8, 8, 0, 0, 0, 0xf, 5, 0x89, 0xdf, 0x48, 0x8d,
            0x74, 0x24, 0xc0, 0xba, 1, 0, 0, 0, 0x31, 0xc0, 0xf, 5, 0x89, 0xc7, 0xb8, 0x3c, 0, 0,
            0, 0xf, 5, 0x2f, 0x61, 0,
        ],
    );
    check(
        r == ProcessExitReason::Exited(0),
        "an empty write far past the end does not make the file longer",
    );
    // pipe(fds); write(fds[1], 0x400000, 5); readv(fds[0], parts of 5 and 1, 2)
    let r = rax_after(&[
        0x48, 0x8d, 0x7c, 0x24, 0xf0, 0xb8, 0x16, 0, 0, 0, 0xf, 5, 0x8b, 0x7c, 0x24, 0xf4, 0x8b,
        0x5c, 0x24, 0xf0, 0xbe, 0, 0, 0x40, 0, 0xba, 5, 0, 0, 0, 0xb8, 1, 0, 0, 0, 0xf, 5, 0x6a, 1,
        0x54, 0x6a, 5, 0x54, 0x48, 0x89, 0xe6, 0x89, 0xdf, 0xba, 2, 0, 0, 0, 0xb8, 0x13, 0, 0, 0,
        0xf, 5,
    ]);
    check(
        r == ProcessExitReason::Exited(5),
        "readv does not wait for a second part once it has the first",
    );

    // pipe(fds); fchmod(fds[0], 0600): Linux answers 0 (tests/linux_errno_ref.py)
    let pipe_fchmod = [
        0x48, 0x8d, 0x7c, 0x24, 0xf0, 0xb8, 0x16, 0, 0, 0, 0xf, 5, 0x8b, 0x7c, 0x24, 0xf0, 0xbe,
        0x80, 1, 0, 0, 0xb8, 0x5b, 0, 0, 0, 0xf, 5,
    ];
    check(
        run_code_with(rw, &with_exit(&pipe_fchmod).0) == ProcessExitReason::Exited(0),
        "fchmod of a pipe is 0",
    );
    // mkdir("/m", 07777); stat("/m", rsp - 256); exit((st_mode >> 9) & 7).
    // Linux keeps only the sticky bit (1): tests/linux_errno_ref.py prints 0o1755.
    let mkdir = [
        0xb8, 0x53, 0, 0, 0, 0xbf, 0xb3, 0, 0x40, 0, 0xbe, 0xff, 0xf, 0, 0, 0xf, 5, 0xb8, 4, 0, 0,
        0, 0xbf, 0xb3, 0, 0x40, 0, 0x48, 0x8d, 0xb4, 0x24, 0, 0xff, 0xff, 0xff, 0xf, 5, 0x8b, 0x84,
        0x24, 0x18, 0xff, 0xff, 0xff, 0xc1, 0xe8, 9, 0x83, 0xe0, 7,
    ];
    let mut code = with_exit(&mkdir).0;
    code[59..61].copy_from_slice(b"/m");
    check(
        run_code_with(rw, &code) == ProcessExitReason::Exited(1),
        "mkdir drops the set-uid and set-gid bits and keeps the sticky bit",
    );

    // flock(2): two opens of "/f" are two open files. open twice (fds 3 and 4);
    // flock(3, first); [close(3);] flock(4, second); exit(rax). Each answer is
    // what Linux gives for the same calls (tests/linux_errno_ref.py).
    const LOCK_SH: u8 = 1;
    const LOCK_EX: u8 = 2;
    const LOCK_NB: u8 = 4;
    let open = [
        0xb8, 2, 0, 0, 0, 0xbf, 0xe6, 0, 0x40, 0, 0xbe, 0x42, 0, 0, 0, 0xba, 0x80, 1, 0, 0, 0xf, 5,
    ];
    for (what, first, close_first, second, want) in [
        (
            "flock, a second open asks for exclusive",
            LOCK_EX,
            false,
            LOCK_EX | LOCK_NB,
            errno(11),
        ),
        (
            "flock, a lock is gone when its only descriptor closes",
            LOCK_EX,
            true,
            LOCK_EX | LOCK_NB,
            ProcessExitReason::Exited(0),
        ),
        (
            "flock, two opens ask for shared",
            LOCK_SH,
            false,
            LOCK_SH | LOCK_NB,
            ProcessExitReason::Exited(0),
        ),
        (
            "flock, shared then exclusive",
            LOCK_SH,
            false,
            LOCK_EX | LOCK_NB,
            errno(11),
        ),
    ] {
        let mut c = [0u8; 104];
        let mut n = 0;
        put(&mut c, &mut n, &open);
        put(&mut c, &mut n, &open);
        put_call(&mut c, &mut n, 73, 3, first);
        if close_first {
            put_call(&mut c, &mut n, 3, 3, 0); // close(3)
        }
        put_call(&mut c, &mut n, 73, 4, second);
        let mut code = with_exit(&c[..n]).0;
        code[110..112].copy_from_slice(b"/f");
        check(run_code_with(rw, &code) == want, what);
    }

    // Child processes (K6-11). mov eax, 58; syscall (vfork)
    const VFORK: [u8; 7] = [0xB8, 58, 0, 0, 0, 0x0F, 0x05];
    check(
        rax_after(&VFORK) == errno(1),
        "vfork without process:spawn is -EPERM",
    );
    // clone(CLONE_VM | CLONE_VFORK | SIGCHLD, 0)
    let r = rax_after(&[
        0xB8, 56, 0, 0, 0, 0xBF, 0x11, 0x41, 0, 0, 0x31, 0xF6, 0x0F, 5,
    ]);
    check(
        r == errno(1),
        "a child by clone without process:spawn is -EPERM",
    );
    // execve(path at 0x400000, 0, 0): the permission comes before the path
    let exec = [
        0xB8, 59, 0, 0, 0, 0xBF, 0, 0, 0x40, 0, 0x31, 0xF6, 0x31, 0xD2, 0x0F, 5,
    ];
    let r = run_code_with(rw, &with_exit(&exec).0);
    check(r == errno(1), "execve without process:spawn is -EPERM");
    let spawn = CapSet::from_manifest(&[("process:spawn", true)]).unwrap_or(CapSet::new());
    let r = run_code_with(spawn, &with_exit(&exec).0);
    check(r == errno(13), "execve without fs:read is -EACCES");

    // vfork; the child tries open(0x400000, O_RDONLY) and exits with the
    // result; wait4(-1, rsp - 64, 0, 0); exit(the byte above the signal)
    let r = run_code_with(
        spawn,
        &[
            0xB8, 58, 0, 0, 0, 0x0F, 5, 0x85, 0xC0, 0x75, 0x17, 0xB8, 2, 0, 0, 0, 0xBF, 0, 0, 0x40,
            0, 0x31, 0xF6, 0x0F, 5, 0x89, 0xC7, 0xB8, 60, 0, 0, 0, 0x0F, 5, 0xBF, 0xFF, 0xFF, 0xFF,
            0xFF, 0x48, 0x8D, 0x74, 0x24, 0xC0, 0x31, 0xD2, 0x4D, 0x31, 0xD2, 0xB8, 61, 0, 0, 0,
            0x0F, 5, 0x0F, 0xB6, 0x7C, 0x24, 0xC1, 0xB8, 60, 0, 0, 0, 0x0F, 5,
        ],
    );
    check(r == errno(13), "a child has no permission its parent lacks");

    // Every child starts the next until vfork fails; each then exits with 77
    let r = run_code_with(
        spawn,
        &[
            0xB8, 58, 0, 0, 0, 0x0F, 5, 0x85, 0xC0, 0x74, 0xF5, 0xBF, 77, 0, 0, 0, 0xB8, 60, 0, 0,
            0, 0x0F, 5,
        ],
    );
    check(
        r == ProcessExitReason::Exited(77),
        "endless children stop at the limit and the first program goes on",
    );

    // vfork; the child runs ud2; the parent exits with 5
    let r = run_code_with(
        spawn,
        &[
            0xB8, 58, 0, 0, 0, 0x0F, 5, 0x85, 0xC0, 0x75, 2, 0x0F, 0x0B, 0xBF, 5, 0, 0, 0, 0xB8,
            60, 0, 0, 0, 0x0F, 5,
        ],
    );
    check(
        r == ProcessExitReason::Exited(5),
        "a fault in a child before execve leaves its parent running",
    );

    // vfork; the child stores 7 on the stack both use, and the parent exits
    // with what it finds there
    let r = run_code_with(
        spawn,
        &[
            0xb8, 0x3a, 0x0, 0x0, 0x0, 0xf, 0x5, 0x85, 0xc0, 0x75, 0x9, 0xc6, 0x44, 0x24, 0x9c,
            0x7, 0x31, 0xff, 0xeb, 0x5, 0xf, 0xb6, 0x7c, 0x24, 0x9c, 0xb8, 0x3c, 0x0, 0x0, 0x0,
            0xf, 0x5,
        ],
    );
    check(
        r == ProcessExitReason::Exited(7),
        "vfork's parent waits and shares its memory with the child",
    );

    // First run: arch_prctl(SET_FS, 0x400078), rbx = r12 = 1, then
    // execve("/proc/self/exe", [path, path], 0). With argc = 2: exit(1) if
    // rbx or r12 is not zero, else read fs:[0], which faults at the FS base.
    let both = CapSet::from_manifest(&[("fs:read", true), ("process:spawn", true)])
        .unwrap_or(CapSet::new());
    let r = run_code_with(
        both,
        &[
            0x83, 0x3c, 0x24, 0x2, 0x74, 0x3b, 0xbf, 0x2, 0x10, 0x0, 0x0, 0xbe, 0x78, 0x0, 0x40,
            0x0, 0xb8, 0x9e, 0x0, 0x0, 0x0, 0xf, 0x5, 0xbb, 0x1, 0x0, 0x0, 0x0, 0x41, 0xbc, 0x1,
            0x0, 0x0, 0x0, 0x6a, 0x0, 0xb8, 0xd7, 0x0, 0x40, 0x0, 0x50, 0x50, 0x48, 0x89, 0xe6,
            0x31, 0xd2, 0x48, 0x89, 0xc7, 0xb8, 0x3b, 0x0, 0x0, 0x0, 0xf, 0x5, 0xbf, 0x63, 0x0,
            0x0, 0x0, 0xeb, 0x17, 0x4c, 0x9, 0xe3, 0xbf, 0x1, 0x0, 0x0, 0x0, 0x75, 0xd, 0x64, 0x8b,
            0x4, 0x25, 0x0, 0x0, 0x0, 0x0, 0xbf, 0x62, 0x0, 0x0, 0x0, 0xb8, 0x3c, 0x0, 0x0, 0x0,
            0xf, 0x5, 0x2f, 0x70, 0x72, 0x6f, 0x63, 0x2f, 0x73, 0x65, 0x6c, 0x66, 0x2f, 0x65, 0x78,
            0x65, 0x0,
        ],
    );
    check(
        matches!(
            r,
            ProcessExitReason::Fault {
                vector: 14,
                cr2: 0,
                ..
            }
        ),
        "execve leaves nothing of the old program in rbx, r12 or the FS base",
    );

    // vfork in a vfork; the innermost child does kill(getpid() - 1, SIGKILL),
    // its parent, and exits with the result; the others pass it on by wait4.
    let r = run_code_with(
        spawn,
        &[
            0xb8, 0x3a, 0x0, 0x0, 0x0, 0xf, 0x5, 0x85, 0xc0, 0x75, 0x2a, 0xb8, 0x3a, 0x0, 0x0, 0x0,
            0xf, 0x5, 0x85, 0xc0, 0x75, 0x1f, 0xb8, 0x27, 0x0, 0x0, 0x0, 0xf, 0x5, 0x8d, 0x78,
            0xff, 0xbe, 0x9, 0x0, 0x0, 0x0, 0xb8, 0x3e, 0x0, 0x0, 0x0, 0xf, 0x5, 0x89, 0xc7, 0xb8,
            0x3c, 0x0, 0x0, 0x0, 0xf, 0x5, 0xbf, 0xff, 0xff, 0xff, 0xff, 0x48, 0x8d, 0x74, 0x24,
            0xc0, 0x31, 0xd2, 0x45, 0x31, 0xd2, 0xb8, 0x3d, 0x0, 0x0, 0x0, 0xf, 0x5, 0xf, 0xb6,
            0x7c, 0x24, 0xc1, 0xb8, 0x3c, 0x0, 0x0, 0x0, 0xf, 0x5,
        ],
    );
    check(
        r == errno(1),
        "a child cannot kill a process whose memory it runs in",
    );

    // kill(target, SIGKILL): the kernel's own PID or group, everybody, nobody
    let mut quiet = true;
    for target in [0u32, u32::MAX, 0x7FFF_FFFF] {
        // mov edi, target; mov esi, 9; mov eax, 62; syscall
        let mut code = [
            0xBF, 0, 0, 0, 0, 0xBE, 9, 0, 0, 0, 0xB8, 62, 0, 0, 0, 0x0F, 5,
        ];
        code[1..5].copy_from_slice(&target.to_le_bytes());
        quiet &= run_code_with(spawn, &with_exit(&code).0) == errno(3);
    }
    check(quiet, "kill reaches no kernel process, group or unused PID");

    // wait4(-1, 0, 0, 0) with no child
    let r = rax_after(&[
        0xB8, 61, 0, 0, 0, 0xBF, 0xFF, 0xFF, 0xFF, 0xFF, 0x31, 0xF6, 0x31, 0xD2, 0x4D, 0x31, 0xD2,
        0x0F, 5,
    ]);
    check(
        r == errno(10),
        "waiting without a child is -ECHILD, not for ever",
    );

    let ok = Tiny::new(&EXIT_RAX).0;
    let refused = |edit: &dyn Fn(&mut [u8; 256])| {
        let mut b = ok;
        edit(&mut b);
        linux::spawn_elf("bad", CapSet::new(), &b, &["bad"]).is_err()
    };
    let kernel_half = 0xFFFF_FFFF_8000_0000u64.to_le_bytes();
    check(
        refused(&|b| {
            b[80..88].copy_from_slice(&kernel_half);
            b[24..32].copy_from_slice(&kernel_half);
        }),
        "an image for the kernel half is refused",
    );
    check(
        refused(&|b| b[104..112].copy_from_slice(&u64::MAX.to_le_bytes())),
        "a segment that wraps the address space is refused",
    );
    check(
        refused(&|b| b[68] = 6),
        "an entry point in a segment without PF_X is refused",
    );
    check(
        refused(&|b| b[16] = 3),
        "a position-independent image is refused",
    );
    check(
        linux::spawn_elf("short", CapSet::new(), &ok[..63], &["short"]).is_err(),
        "a truncated image is refused",
    );
    // Refused only after the address space was built (argv must fit one page).
    let long = [b'a'; 5000];
    let long = core::str::from_utf8(&long).unwrap_or("");
    check(
        linux::spawn_elf("args", CapSet::new(), &ok, &[long]).is_err(),
        "arguments that do not fit are refused",
    );
    check(
        pmm::frames_free() == free_before,
        "every frame came back after the refusals and kills",
    );
    (passed, failed)
}

pub fn run() -> (u64, u64) {
    sprintln!("linux gate:  static Linux programs in ring 3 (K6-8)");
    let (passed, failed) = run_hostile();
    sprintln!("linux gate:  {} checks passed, {} failed", passed, failed);
    if module("PYTHON.ELF").is_some() {
        run_python();
    } else {
        run_programs();
    }
    (passed, failed)
}

/// The Python image (kernel/limine-python.conf); tools/check-k6-python.py has
/// the same runs and compares them with Linux.
fn run_python() {
    let caps = CapSet::from_manifest(&[
        ("fs:read", true),
        ("fs:write", true),
        ("process:spawn", true),
    ])
    .unwrap_or(CapSet::new());
    let free_before = pmm::frames_free();
    let python = "/usr/bin/python3";
    for (label, name, argv) in [
        ("python-probe", "PYTHON.ELF", &[python, "/probe.py"][..]),
        (
            "python-error",
            "PYTHON.ELF",
            &[python, "-c", "import nothing"],
        ),
        // The one test of mathd that starts Python, which starts mathd-cli.
        (
            "ledger-python",
            "LEDGER.TST",
            &["/ledger.test", "--test-threads=1", "python"],
        ),
    ] {
        if let Some(image) = module(name) {
            run_one(label, caps, image, argv);
        }
    }
    sprintln!(
        "K6_PYTHON_DONE frames_free_before={} frames_free_after={}",
        free_before,
        pmm::frames_free()
    );
}

fn run_programs() {
    let (hello, mathd, claims) = match (
        module("HELLO.ELF"),
        module("MATHD.ELF"),
        module("CLAIMS.TXT"),
    ) {
        (Some(h), Some(m), Some(c)) => (h, m, c),
        _ => {
            sprintln!("K6_RUN_SKIPPED: this image carries no Linux programs");
            return;
        }
    };
    let free_before = pmm::frames_free();
    run_one(
        "hello",
        CapSet::new(),
        hello,
        &["hello-musl", "one", "two words"],
    );
    if let Some(fsprobe) = module("FSPROBE.ELF") {
        let caps = CapSet::from_manifest(&[("fs:read", true), ("fs:write", true)])
            .unwrap_or(CapSet::new());
        run_one("fsprobe", caps, fsprobe, &["fs-probe"]);
    }
    if let Some(threads) = module("THREADS.ELF") {
        run_one("threads", CapSet::new(), threads, &["thread-probe"]);
        sprintln!(
            "linux gate:  the timer switched threads {} times",
            linuxthread::preempted()
        );
    }
    if let Some(spawn) = module("SPAWN.ELF") {
        let caps = CapSet::from_manifest(&[
            ("fs:read", true),
            ("fs:write", true),
            ("process:spawn", true),
        ])
        .unwrap_or(CapSet::new());
        run_one("spawn", caps, spawn, &["spawn-probe"]);
    }
    // mathd's own test binaries, unmodified: every module named *.TST.
    let mut tests = 0u64;
    for i in 0..limine::module_count() {
        let m = match limine::module_info(i) {
            Some(m) => m,
            None => continue,
        };
        let path = core::str::from_utf8(&m.path[..m.path_len]).unwrap_or("");
        let name = path.rsplit('/').next().unwrap_or("");
        if !name.ends_with(".TST") {
            continue;
        }
        tests += 1;
        let image = unsafe { core::slice::from_raw_parts(m.address as *const u8, m.size as usize) };
        let caps = CapSet::from_manifest(&[("fs:read", true), ("fs:write", true)])
            .unwrap_or(CapSet::new());
        run_one(
            name,
            caps,
            image,
            &[name, "--test-threads=1", "--skip", "python"],
        );
        let mut label = Label::new();
        let _ = core::fmt::Write::write_fmt(&mut label, format_args!("{}@4", name));
        run_one(
            label.as_str(),
            caps,
            image,
            &[name, "--test-threads=4", "--skip", "python"],
        );
    }
    let mut n = 0u64;
    for line in claims.split(|&b| b == b'\n') {
        let claim = match core::str::from_utf8(line) {
            Ok(s) if !s.is_empty() => s,
            _ => continue,
        };
        n += 1;
        // The label is the line number; core::fmt needs no allocation.
        let mut buf = Label::new();
        let _ = core::fmt::Write::write_fmt(&mut buf, format_args!("{}", n));
        run_one(
            buf.as_str(),
            CapSet::new(),
            mathd,
            &["mathd-cli", "--claim", claim],
        );
    }
    sprintln!(
        "K6_RUN_DONE tests={} claims={} frames_free_before={} frames_free_after={}",
        tests,
        n,
        free_before,
        pmm::frames_free()
    );
}

struct Label {
    b: [u8; 20],
    n: usize,
}

impl Label {
    fn new() -> Self {
        Label { b: [0; 20], n: 0 }
    }
    fn as_str(&self) -> &str {
        core::str::from_utf8(&self.b[..self.n]).unwrap_or("?")
    }
}

impl core::fmt::Write for Label {
    fn write_str(&mut self, s: &str) -> core::fmt::Result {
        for &c in s.as_bytes() {
            *self.b.get_mut(self.n).ok_or(core::fmt::Error)? = c;
            self.n += 1;
        }
        Ok(())
    }
}
