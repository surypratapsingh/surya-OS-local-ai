//! K6-9: the files a Linux program sees.
//!
//! Two kinds. Boot modules are read-only; the module FILES.TXT gives the
//! working directory on its first line, then one `absolute path<TAB>module`
//! per line, or `path<TAB>module<TAB>offset<TAB>length` for a part of a module
//! that holds many files. Everything a program creates lives in RAM: 256 files and
//! directories of at most 16 MiB, seen by it and the programs it started, and
//! gone when it ends. Nothing here ever reaches a disk. K6-17: a pendrive's
//! FAT32 volume can be read below /disk (disk.rs). K6-11 added pipes,
//! descriptors that a child inherits, and a working directory per process.
//!
//! Reading needs `fs:read`, creating, writing and removing need `fs:write`.
//! There are no hard links or owners, and one time per file. Two answers differ
//! from Linux and are meant to be loud: renaming a directory is -EPERM and
//! opening a named pipe is -ENXIO.
//!
//! Reference for calls, structures and error numbers: the Linux man-pages
//! project, section 2 (open, stat, getdents64, mkdir, rmdir, unlink, rename, pipe, dup, fcntl,
//! poll, chdir, getcwd) and pipe(7).

use crate::cap::Resource;
use crate::disk;
use crate::fat::{Cursor, FatError};
use crate::linux::{
    EACCES, EAGAIN, EBADF, EEXIST, EFAULT, EFBIG, EINVAL, EIO, EISDIR, ELOOP, EMFILE, ENAMETOOLONG,
    ENFILE, ENOENT, ENOMEM, ENOSPC, ENOTDIR, ENOTEMPTY, ENOTTY, ENXIO, EPERM, EPIPE, ERANGE, EROFS,
    ESPIPE, EXDEV, PAGE,
};
use crate::linuxthread as threads;
use crate::{pmm, proc};
use core::ptr::addr_of_mut;

/// Descriptors per process, and open files of all processes together.
pub const MAX_FILES: usize = 32;
const MAX_OPEN: usize = 64;
const PATH_MAX: usize = 256;
const NODES: usize = 256;
/// A file's pages are named in tables of 512, one page each.
const PER_TABLE: usize = PAGE as usize / 8;
const NODE_TABLES: usize = 8;
const NODE_PAGES: usize = NODE_TABLES * PER_TABLE;
/// The most one read or write moves, as on Linux (read(2), NOTES).
pub const MAX_RW: u64 = 0x7FFF_F000;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Free,
    File,
    Dir,
    /// A symbolic link; `target` is what it says.
    Link,
    /// A named pipe. It has a name and a type and cannot be opened.
    Fifo,
    /// A file that was removed while open: no name, freed by the last close.
    Nameless,
}

struct Node {
    kind: Kind,
    path: Path,
    target: Path,
    /// Permission bits. They are kept and reported; what a program may do is
    /// decided by its capabilities.
    mode: u32,
    /// Last change of the contents: seconds since 1970, nanoseconds.
    mtime: (u64, u64),
    size: usize,
    /// Frames that hold the tables. In both, 0 = never written, reads as zeros.
    tables: [u64; NODE_TABLES],
}

/// An absolute path without ".", ".." or empty components; "" is the root.
#[derive(Clone, Copy)]
struct Path {
    b: [u8; PATH_MAX],
    n: usize,
}

impl Path {
    const EMPTY: Path = Path {
        b: [0; PATH_MAX],
        n: 0,
    };

    fn bytes(&self) -> &[u8] {
        &self.b[..self.n]
    }

    fn parent(&self) -> &[u8] {
        let cut = self.bytes().iter().rposition(|&c| c == b'/').unwrap_or(0);
        &self.b[..cut]
    }

    /// Append the components of `rest` without looking at links.
    fn join(&mut self, rest: &[u8]) -> Result<(), i64> {
        for part in rest.split(|&c| c == b'/') {
            match part {
                b"" | b"." => {}
                b".." => self.n = self.parent().len(),
                _ => {
                    let end = self.n + 1 + part.len();
                    if end > PATH_MAX {
                        return Err(ENAMETOOLONG);
                    }
                    self.b[self.n] = b'/';
                    self.b[self.n + 1..end].copy_from_slice(part);
                    self.n = end;
                }
            }
        }
        Ok(())
    }
}

static mut RAM: [Node; NODES] = [const {
    Node {
        kind: Kind::Free,
        path: Path::EMPTY,
        target: Path::EMPTY,
        mode: 0,
        mtime: (0, 0),
        size: 0,
        tables: [0; NODE_TABLES],
    }
}; NODES];

fn ram() -> &'static mut [Node; NODES] {
    unsafe { &mut *addr_of_mut!(RAM) }
}

/// The entries of a table frame. Only called for a frame a node owns.
fn table_at(frame: u64) -> &'static mut [u64; PER_TABLE] {
    let hhdm = crate::limine::hhdm_offset().unwrap_or(0);
    unsafe { &mut *((hhdm + frame) as *mut [u64; PER_TABLE]) }
}

impl Node {
    /// The frame of a page; 0 if it was never written.
    fn frame(&self, page: usize) -> u64 {
        match self.tables[page / PER_TABLE] {
            0 => 0,
            t => table_at(t)[page % PER_TABLE],
        }
    }

    /// The same for writing: makes what is missing.
    fn frame_to_write(&mut self, page: usize) -> Result<u64, i64> {
        let new = || {
            let frame = pmm::alloc_frame().ok_or(ENOSPC)?;
            pmm::zero_frame(frame);
            Ok::<u64, i64>(frame)
        };
        let table = &mut self.tables[page / PER_TABLE];
        if *table == 0 {
            *table = new()?;
        }
        let slot = &mut table_at(*table)[page % PER_TABLE];
        if *slot == 0 {
            *slot = new()?;
        }
        Ok(*slot)
    }

    fn named(&self) -> bool {
        !matches!(self.kind, Kind::Free | Kind::Nameless)
    }

    fn free_data(&mut self) {
        for t in self.tables.iter_mut().filter(|t| **t != 0) {
            for &f in table_at(*t).iter().filter(|f| **f != 0) {
                pmm::free_frame(f);
            }
            pmm::free_frame(*t);
            *t = 0;
        }
        self.size = 0;
    }

    /// Take the name away, and the data unless the file is `open`.
    fn unlink(&mut self, open: bool) {
        if open {
            self.kind = Kind::Nameless;
            self.path = Path::EMPTY;
        } else {
            self.remove();
        }
    }

    fn remove(&mut self) {
        self.free_data();
        self.kind = Kind::Free;
        self.path = Path::EMPTY;
    }
}

#[derive(Clone, Copy)]
enum What {
    /// No input; output goes to the screen and the serial port.
    Console,
    /// /dev/null
    Null,
    /// /dev/urandom
    Random,
    Module(&'static [u8]),
    /// A file of the disk and where it was last read, or a directory, whose path
    /// is in DISK_PATHS.
    Disk(OnDisk, Cursor),
    Ram(usize),
    /// A directory of the boot image.
    ModuleDir(&'static [u8]),
    /// An open directory that has since been removed.
    Gone,
    Pipe(usize),
}

/// An open file: position and modes. Descriptors made by dup or inherited by
/// a child share one, as on Linux.
#[derive(Clone, Copy)]
struct File {
    what: What,
    /// Descriptors that name it; 0 = free.
    refs: u32,
    pos: usize,
    read: bool,
    write: bool,
    append: bool,
    nonblock: bool,
    /// flock(2): UNLOCKED, SHARED or EXCLUSIVE.
    lock: u64,
}

const UNLOCKED: u64 = 0;
const SHARED: u64 = 1;
const EXCLUSIVE: u64 = 2;

const NO_FILE: File = File {
    what: What::Gone,
    refs: 0,
    pos: 0,
    read: false,
    write: false,
    append: false,
    nonblock: false,
    lock: UNLOCKED,
};

#[derive(Clone, Copy)]
struct Descriptor {
    open: usize,
    cloexec: bool,
}

/// A pipe holds `PIPE_SIZE` bytes, like Linux's (pipe(7)): byte `n` of the
/// stream is at `n % PIPE_SIZE`.
struct Pipe {
    /// 0 = free slot.
    frames: [u64; PIPE_PAGES],
    taken: usize,
    put: usize,
    readers: u32,
    writers: u32,
    /// Permission bits, kept and reported like a file's.
    mode: u32,
}

const PIPES: usize = 16;
const PIPE_PAGES: usize = 16;
const PIPE_SIZE: usize = PIPE_PAGES * PAGE as usize;
/// Writes up to this size are not split up (pipe(7)).
const PIPE_BUF: usize = 4096;

static mut OPEN: [File; MAX_OPEN] = [NO_FILE; MAX_OPEN];
static mut FDS: [[Option<Descriptor>; MAX_FILES]; proc::MAX_PROCS] =
    [[None; MAX_FILES]; proc::MAX_PROCS];
static mut UMASKS: [u32; proc::MAX_PROCS] = [0o022; proc::MAX_PROCS];
static mut CWDS: [Path; proc::MAX_PROCS] = [Path::EMPTY; proc::MAX_PROCS];
/// Last change of the entries of a directory that is no RAM node
/// (`Target::ModuleDir`). One time for all of them: a change in /tmp shows in
/// / too, which is more than on Linux and never less.
static mut MODULE_DIRS_MTIME: (u64, u64) = (0, 0);
static mut PIPE: [Pipe; PIPES] = [const {
    Pipe {
        frames: [0; PIPE_PAGES],
        taken: 0,
        put: 0,
        readers: 0,
        writers: 0,
        mode: 0,
    }
}; PIPES];

fn opened() -> &'static mut [File; MAX_OPEN] {
    unsafe { &mut *addr_of_mut!(OPEN) }
}

fn fds(pid: usize) -> &'static mut [Option<Descriptor>; MAX_FILES] {
    unsafe { &mut (*addr_of_mut!(FDS))[pid] }
}

fn my_fds() -> &'static mut [Option<Descriptor>; MAX_FILES] {
    fds(proc::current_pid())
}

fn cwd(pid: usize) -> &'static mut Path {
    unsafe { &mut (*addr_of_mut!(CWDS))[pid] }
}

fn mask(pid: usize) -> &'static mut u32 {
    unsafe { &mut (*addr_of_mut!(UMASKS))[pid] }
}

fn pipe(i: usize) -> &'static mut Pipe {
    unsafe { &mut (*addr_of_mut!(PIPE))[i] }
}

/// A program starts: the console on 0, 1 and 2, no files of its own.
pub fn begin(pid: usize) {
    end();
    let _ = cwd(pid).join(home());
    for fd in 0..3 {
        opened()[fd] = File {
            what: What::Console,
            refs: 1,
            read: fd == 0,
            write: fd != 0,
            ..NO_FILE
        };
        fds(pid)[fd] = Some(Descriptor {
            open: fd,
            cloexec: false,
        });
    }
}

/// The program and everything it started have ended: forget all of it.
pub fn end() {
    for pid in 0..proc::MAX_PROCS {
        close_all(pid);
        *cwd(pid) = Path::EMPTY;
        *mask(pid) = 0o022;
    }
    for node in ram().iter_mut() {
        node.remove();
    }
    unsafe {
        MODULE_DIRS_MTIME = (0, 0);
    }
}

/// A new child has its parent's working directory and descriptors.
pub fn share_with_child(child: usize) {
    let me = proc::current_pid();
    *cwd(child) = *cwd(me);
    *mask(child) = *mask(me);
    *fds(child) = *fds(me);
    for d in fds(child).iter().flatten() {
        opened()[d.open].refs += 1;
    }
}

pub fn close_all(pid: usize) {
    for d in fds(pid).iter_mut() {
        drop_descriptor(d);
    }
}

/// execve: descriptors marked close-on-exec go, the others stay.
pub fn close_on_exec() {
    for d in my_fds().iter_mut().filter(|d| d.is_some_and(|d| d.cloexec)) {
        drop_descriptor(d);
    }
}

fn drop_descriptor(d: &mut Option<Descriptor>) {
    let open = match d.take() {
        Some(d) => d.open,
        None => return,
    };
    let f = &mut opened()[open];
    f.refs -= 1;
    if f.refs > 0 {
        return;
    }
    if let What::Ram(i) = f.what {
        if f.lock != UNLOCKED {
            threads::wake(threads::ON_LOCKS, 0, u32::MAX, u32::MAX);
        }
        if ram()[i].kind == Kind::Nameless && !is_open(i) {
            ram()[i].remove();
        }
    }
    if let What::Pipe(i) = f.what {
        let p = pipe(i);
        if f.read {
            p.readers -= 1;
        } else {
            p.writers -= 1;
        }
        if p.readers + p.writers == 0 {
            free_pipe(p);
        }
        threads::wake(threads::ON_PIPES, 0, u32::MAX, u32::MAX);
    }
}

fn free_pipe(p: &mut Pipe) {
    for frame in p.frames.iter_mut().filter(|f| **f != 0) {
        pmm::free_frame(*frame);
        *frame = 0;
    }
}

/// The lowest free descriptor from `from` on now names `open`.
fn add_descriptor(from: usize, open: usize, cloexec: bool) -> Result<usize, i64> {
    let fd = (from..MAX_FILES)
        .find(|&i| my_fds()[i].is_none())
        .ok_or(EMFILE)?;
    my_fds()[fd] = Some(Descriptor { open, cloexec });
    opened()[open].refs += 1;
    Ok(fd)
}

fn add_file(f: File, cloexec: bool) -> Result<usize, i64> {
    let open = opened().iter().position(|f| f.refs == 0).ok_or(ENFILE)?;
    opened()[open] = File { refs: 0, ..f };
    add_descriptor(0, open, cloexec)
}

/// What a path names.
#[derive(Clone, Copy)]
enum Target {
    /// /dev/null
    Null,
    /// /dev/urandom
    Random,
    Module(&'static [u8]),
    Disk(OnDisk),
    /// The disk could not be read, or makes no sense, on the way there.
    Unreadable,
    Ram(usize),
    /// A directory that exists because a module file is below it: its path.
    ModuleDir(&'static [u8]),
}

/// What is needed of a directory entry of the disk.
#[derive(Clone, Copy)]
struct OnDisk {
    /// First cluster of the data.
    first: u32,
    size: u32,
    dir: bool,
    ino: u64,
    written: u64,
}

/// Where the disk is seen.
const DISK: &[u8] = b"/disk";

/// The path of an open directory of the disk, by the number of the open file.
static mut DISK_PATHS: [Path; MAX_OPEN] = [Path::EMPTY; MAX_OPEN];

fn disk_path(open: usize) -> &'static mut Path {
    unsafe { &mut (*addr_of_mut!(DISK_PATHS))[open] }
}

fn on_disk(path: &[u8]) -> Option<Target> {
    let volume = disk::volume()?;
    if path == DISK {
        return Some(Target::Disk(OnDisk {
            first: volume.root_cluster(),
            size: 0,
            dir: true,
            ino: dir_ino(path),
            written: proc::boot_time(), // the root has no entry of its own
        }));
    }
    if !is_below(path, DISK) {
        return None;
    }
    match disk::lookup(&path[DISK.len() + 1..]) {
        Ok(e) => Some(Target::Disk(OnDisk {
            first: e.first_cluster,
            size: e.size,
            dir: e.is_dir(),
            ino: disk_ino(path),
            written: e.written(),
        })),
        Err(FatError::NotFound | FatError::NotADir) => None,
        Err(_) => Some(Target::Unreadable),
    }
}

/// The volume does not tell A from a, so the number must not either.
fn disk_ino(path: &[u8]) -> u64 {
    let mut lower = [0u8; PATH_MAX];
    lower[..path.len()].copy_from_slice(path);
    lower.make_ascii_lowercase();
    dir_ino(&lower[..path.len()])
}

/// -EROFS for a change to what the directory of `path` holds, if it is on the disk.
fn may_change(path: &Path) -> Result<(), i64> {
    match find(path.parent()) {
        Some(Target::Disk(d)) if d.dir => Err(EROFS),
        _ => Ok(()),
    }
}

fn module_bytes(needle: &str) -> Option<&'static [u8]> {
    let m = crate::limine::first_module_matching(needle)?;
    Some(unsafe { core::slice::from_raw_parts(m.address as *const u8, m.size as usize) })
}

fn table() -> &'static [u8] {
    module_bytes("/FILES.TXT").unwrap_or(&[])
}

/// The working directory a program starts in.
fn home() -> &'static [u8] {
    table().split(|&b| b == b'\n').next().unwrap_or(&[])
}

const SELF_EXE: &[u8] = b"/proc/self/exe";

fn is_below(path: &[u8], dir: &[u8]) -> bool {
    path.len() > dir.len() && path.starts_with(dir) && path[dir.len()] == b'/'
}

fn find(path: &[u8]) -> Option<Target> {
    let hit = ram()
        .iter()
        .position(|n| n.named() && n.path.bytes() == path);
    if let Some(i) = hit {
        return Some(Target::Ram(i));
    }
    if path == b"/dev/null" {
        return Some(Target::Null);
    }
    if path == b"/dev/urandom" {
        return Some(Target::Random);
    }
    let image = proc::current_process().image;
    if path == SELF_EXE && !image.is_empty() {
        return Some(Target::Module(image));
    }
    if path.is_empty() {
        return Some(Target::ModuleDir(b""));
    }
    if let Some(t) = on_disk(path) {
        return Some(t);
    }
    if path == home() {
        return Some(Target::ModuleDir(home()));
    }
    for (full, rest) in entries() {
        if full == path {
            return module_file(rest).map(Target::Module);
        }
        if is_below(full, path) {
            return Some(Target::ModuleDir(&full[..path.len()]));
        }
    }
    None
}

/// The rows of the table, path and what follows it. The first three are there
/// always, the third only for its directory, as is the disk's.
fn entries() -> impl Iterator<Item = (&'static [u8], &'static [u8])> {
    let rows = table().split(|&b| b == b'\n').skip(1).filter_map(|line| {
        let tab = line.iter().position(|&b| b == b'\t')?;
        Some((&line[..tab], &line[tab + 1..]))
    });
    [&b"/dev/null"[..], b"/dev/urandom", b"/tmp/"]
        .map(|path| (path, &b""[..]))
        .into_iter()
        .chain(disk::volume().map(|_| (&b"/disk/"[..], &b""[..])))
        .chain(rows)
}

/// `module` or `module<TAB>offset<TAB>length`.
fn module_file(row: &[u8]) -> Option<&'static [u8]> {
    let mut parts = row.split(|&b| b == b'\t');
    let data = module_bytes(core::str::from_utf8(parts.next()?).ok()?)?;
    let mut number = || {
        let part = core::str::from_utf8(parts.next()?).ok()?;
        part.parse::<usize>().ok()
    };
    match number() {
        None => Some(data),
        Some(from) => data.get(from..from.checked_add(number()?)?),
    }
}

/// The entry of `dir` that the path `full` goes through.
fn child_of<'a>(full: &'a [u8], dir: &[u8]) -> Option<(&'a [u8], bool)> {
    if !is_below(full, dir) {
        return None;
    }
    let rest = &full[dir.len() + 1..];
    let end = rest.iter().position(|&c| c == b'/');
    let name = &rest[..end.unwrap_or(rest.len())];
    (!name.is_empty()).then_some((name, end.is_some()))
}

/// Inode numbers only have to differ: RAM files have the small ones.
fn module_ino(data: &[u8]) -> u64 {
    data.as_ptr() as u64
}

/// FNV-1a over the path.
fn dir_ino(path: &[u8]) -> u64 {
    path.iter().fold(0xcbf2_9ce4_8422_2325, |h, &c| {
        (h ^ c as u64).wrapping_mul(0x100_0000_01b3)
    }) | 1 << 63
}

fn is_dir(t: Target) -> bool {
    match t {
        Target::Module(_) | Target::Null | Target::Random | Target::Unreadable => false,
        Target::ModuleDir(_) => true,
        Target::Disk(d) => d.dir,
        Target::Ram(i) => ram()[i].kind == Kind::Dir,
    }
}

/// -ENOENT, or -ENOTDIR when the path goes through a file.
fn missing(path: &Path) -> i64 {
    match find(path.parent()) {
        Some(Target::Unreadable) => EIO,
        Some(t) if !is_dir(t) => ENOTDIR,
        _ => ENOENT,
    }
}

fn need(r: Resource) -> Result<(), i64> {
    if proc::current_process().caps.grants(r) {
        Ok(())
    } else {
        Err(EACCES)
    }
}

const AT_FDCWD: i32 = -100;
const AT_SYMLINK_NOFOLLOW: u64 = 0x100;
const O_NONBLOCK: u64 = 0x800;
const O_CLOEXEC: u64 = 0x8_0000;

/// A path from user memory, made absolute, with every link followed.
fn path_at(dirfd: u64, ptr: u64) -> Result<Path, i64> {
    path_from(dirfd, ptr, true)
}

/// The same; a link in the last place is itself what is named.
fn link_at(dirfd: u64, ptr: u64) -> Result<Path, i64> {
    path_from(dirfd, ptr, false)
}

fn text(ptr: u64) -> Result<([u8; PATH_MAX], usize), i64> {
    let mut raw = [0u8; PATH_MAX];
    let mut n = 0;
    loop {
        if n == PATH_MAX {
            return Err(ENAMETOOLONG);
        }
        let at = ptr.checked_add(n as u64).ok_or(EFAULT)?;
        if proc::copy_from_user(at, &mut raw[n..n + 1]).is_err() {
            return Err(EFAULT);
        }
        if raw[n] == 0 {
            break;
        }
        n += 1;
    }
    if n == 0 {
        return Err(ENOENT);
    }
    Ok((raw, n))
}

fn path_from(dirfd: u64, ptr: u64, follow: bool) -> Result<Path, i64> {
    let (raw, n) = text(ptr)?;
    let mut path = Path::EMPTY;
    if raw[0] != b'/' {
        if dirfd as i32 == AT_FDCWD {
            path = *cwd(proc::current_pid());
        } else {
            match file(dirfd)?.what {
                What::Disk(d, _) if d.dir => path = *disk_path(descriptor(dirfd)?.open),
                What::Ram(i) if ram()[i].kind == Kind::Dir => path = ram()[i].path,
                What::ModuleDir(dir) => path.join(dir)?,
                What::Gone => return Err(ENOENT),
                _ => return Err(ENOTDIR),
            }
        }
    }
    walk(path, &raw[..n], follow)
}

/// `path` and then the components of `raw` (path_resolution(7)).
fn walk(mut path: Path, raw: &[u8], follow: bool) -> Result<Path, i64> {
    const MAX_LINKS: usize = 40;
    let mut rest = [0u8; 2 * PATH_MAX + 1];
    let mut end = raw.len();
    rest[..end].copy_from_slice(raw);
    let (mut at, mut links) = (0, 0);
    while at < end {
        let len = rest[at..end].iter().position(|&c| c == b'/');
        let next = at + len.unwrap_or(end - at);
        path.join(&rest[at..next])?;
        at = next + 1;
        let last = next == end;
        let link = ram()
            .iter()
            .find(|n| n.kind == Kind::Link && n.path.bytes() == path.bytes());
        let Some(link) = link.filter(|_| follow || !last) else {
            continue;
        };
        links += 1;
        if links > MAX_LINKS {
            return Err(ELOOP);
        }
        // Go on with the link's text, then what was left.
        let text = link.target.bytes();
        let left = end.saturating_sub(at);
        if left > PATH_MAX {
            return Err(ENAMETOOLONG);
        }
        path.n = match text[0] {
            b'/' => 0,
            _ => path.parent().len(),
        };
        if last {
            end = text.len();
        } else {
            rest.copy_within(at..end, text.len() + 1);
            rest[text.len()] = b'/';
            end = text.len() + 1 + left;
        }
        rest[..text.len()].copy_from_slice(text);
        at = 0;
    }
    Ok(path)
}

/// An entry was made, removed or renamed at `path`: its directory changed.
fn entry_changed(path: &Path) {
    let now = proc::realtime_now();
    match find(path.parent()) {
        Some(Target::Ram(i)) => ram()[i].mtime = now,
        _ => unsafe { MODULE_DIRS_MTIME = now },
    }
}

fn create(path: &Path, kind: Kind, mode: u64) -> Result<usize, i64> {
    may_change(path)?;
    match find(path.parent()) {
        Some(t) if is_dir(t) => {}
        _ => return Err(missing(path)),
    }
    let nodes = ram();
    let i = nodes
        .iter()
        .position(|n| n.kind == Kind::Free)
        .ok_or(ENOSPC)?;
    nodes[i].kind = kind;
    nodes[i].path = *path;
    nodes[i].mtime = proc::realtime_now();
    nodes[i].mode = mode as u32 & 0o7777 & !*mask(proc::current_pid());
    entry_changed(path);
    Ok(i)
}

fn descriptor(fd: u64) -> Result<&'static mut Descriptor, i64> {
    let slot = my_fds().get_mut(fd as u32 as usize);
    slot.and_then(|d| d.as_mut()).ok_or(EBADF)
}

fn file(fd: u64) -> Result<&'static mut File, i64> {
    Ok(&mut opened()[descriptor(fd)?.open])
}

fn is_open(node: usize) -> bool {
    opened()
        .iter()
        .any(|f| f.refs > 0 && matches!(f.what, What::Ram(i) if i == node))
}

fn ret(r: Result<i64, i64>) -> i64 {
    r.unwrap_or_else(|e| e)
}

// ---------------------------------------------------------------------------
// Calls
// ---------------------------------------------------------------------------

pub fn openat(dirfd: u64, path: u64, flags: u64, mode: u64) -> i64 {
    ret(open_inner(dirfd, path, flags, mode))
}

fn open_inner(dirfd: u64, ptr: u64, flags: u64, mode: u64) -> Result<i64, i64> {
    const O_CREAT: u64 = 0x40;
    const O_EXCL: u64 = 0x80;
    const O_TRUNC: u64 = 0x200;
    const O_APPEND: u64 = 0x400;
    const O_DIRECTORY: u64 = 0x1_0000;
    const O_NOFOLLOW: u64 = 0x2_0000;
    let (read, write) = match flags & 3 {
        0 => (true, false),
        1 => (false, true),
        2 => (true, true),
        _ => return Err(EINVAL),
    };
    if read {
        need(Resource::FsRead)?;
    }
    if write || flags & (O_CREAT | O_TRUNC) != 0 {
        need(Resource::FsWrite)?;
    }
    let new = flags & (O_CREAT | O_EXCL) == O_CREAT | O_EXCL;
    let follow = flags & O_NOFOLLOW == 0 && !new;
    let path = path_from(dirfd, ptr, follow)?;
    // Before anything is created or emptied.
    if my_fds().iter().all(|d| d.is_some()) {
        return Err(EMFILE);
    }
    if opened().iter().all(|f| f.refs > 0) {
        return Err(ENFILE);
    }
    let what = match find(path.bytes()) {
        Some(Target::Unreadable) => return Err(EIO),
        Some(_) if new => return Err(EEXIST),
        Some(Target::Ram(i)) if ram()[i].kind == Kind::Link => return Err(ELOOP),
        Some(t) if is_dir(t) => {
            if write || flags & (O_CREAT | O_TRUNC) != 0 {
                return Err(EISDIR);
            }
            match t {
                Target::Ram(i) => What::Ram(i),
                Target::ModuleDir(p) => What::ModuleDir(p),
                Target::Disk(d) => What::Disk(d, Cursor::START),
                _ => return Err(ENOTDIR), // is_dir knows only these three
            }
        }
        Some(_) if flags & O_DIRECTORY != 0 => return Err(ENOTDIR),
        Some(Target::Ram(i)) if ram()[i].kind == Kind::Fifo => return Err(ENXIO),
        Some(Target::Ram(i)) => {
            if flags & O_TRUNC != 0 {
                ram()[i].free_data();
                ram()[i].mtime = proc::realtime_now();
            }
            What::Ram(i)
        }
        Some(Target::Module(data)) => {
            if write || flags & O_TRUNC != 0 {
                return Err(EROFS);
            }
            What::Module(data)
        }
        Some(Target::Disk(d)) => {
            if write || flags & O_TRUNC != 0 {
                return Err(EROFS);
            }
            What::Disk(d, Cursor::START)
        }
        Some(Target::Null) => What::Null,
        Some(Target::Random) => What::Random,
        Some(Target::ModuleDir(_)) => return Err(EISDIR), // is_dir, above
        None if flags & O_CREAT != 0 && flags & O_DIRECTORY == 0 => {
            What::Ram(create(&path, Kind::File, mode)?)
        }
        None => return Err(missing(&path)),
    };
    let f = File {
        what,
        read,
        write,
        append: flags & O_APPEND != 0,
        nonblock: flags & O_NONBLOCK != 0,
        ..NO_FILE
    };
    let fd = add_file(f, flags & O_CLOEXEC != 0)?;
    if matches!(what, What::Disk(d, _) if d.dir) {
        *disk_path(descriptor(fd as u64)?.open) = path;
    }
    Ok(fd as i64)
}

pub fn close(fd: u64) -> i64 {
    match descriptor(fd) {
        Ok(_) => {
            drop_descriptor(&mut my_fds()[fd as u32 as usize]);
            0
        }
        Err(e) => e,
    }
}

/// dup2 (`same_ok`) and dup3.
pub fn dup_to(old: u64, new: u64, flags: u64, same_ok: bool) -> i64 {
    ret((|| {
        let open = descriptor(old)?.open;
        let to = new as u32 as usize;
        if flags & !O_CLOEXEC != 0 || (old as u32 == new as u32 && !same_ok) {
            return Err(EINVAL);
        }
        if to >= MAX_FILES {
            return Err(EBADF);
        }
        if old as u32 as usize != to {
            drop_descriptor(&mut my_fds()[to]);
            add_descriptor(to, open, flags & O_CLOEXEC != 0)?;
        }
        Ok(to as i64)
    })())
}

pub fn pipe2(out: u64, flags: u64) -> i64 {
    ret((|| {
        if flags & !(O_CLOEXEC | O_NONBLOCK) != 0 {
            return Err(EINVAL);
        }
        let i = (0..PIPES).find(|&i| pipe(i).frames[0] == 0).ok_or(ENFILE)?;
        let p = pipe(i);
        for frame in p.frames.iter_mut() {
            match pmm::alloc_frame() {
                Some(f) => *frame = f,
                None => {
                    free_pipe(p);
                    return Err(ENOMEM);
                }
            }
        }
        (p.taken, p.put, p.readers, p.writers) = (0, 0, 0, 0);
        p.mode = 0o600;
        let end = |read: bool| File {
            what: What::Pipe(i),
            read,
            write: !read,
            nonblock: flags & O_NONBLOCK != 0,
            ..NO_FILE
        };
        let cloexec = flags & O_CLOEXEC != 0;
        let r = add_file(end(true), cloexec).inspect_err(|_| free_pipe(p))?;
        p.readers = 1;
        let w = match add_file(end(false), cloexec) {
            Ok(w) => w,
            Err(e) => {
                drop_descriptor(&mut my_fds()[r]); // frees the pipe too
                return Err(e);
            }
        };
        p.writers = 1;
        let pair = (r as u64 | (w as u64) << 32).to_le_bytes();
        if proc::copy_to_user(out, &pair).is_err() {
            drop_descriptor(&mut my_fds()[r]);
            drop_descriptor(&mut my_fds()[w]);
            return Err(EFAULT);
        }
        Ok(0)
    })())
}

/// Part of the pipe's memory for stream byte `at`: at most `n` bytes, and not
/// past the end of a page.
fn pipe_bytes(p: &Pipe, at: usize, n: usize) -> Result<&'static mut [u8], i64> {
    let at = at % PIPE_SIZE;
    let off = at % PAGE as usize;
    frame_bytes(
        p.frames[at / PAGE as usize],
        off,
        n.min(PAGE as usize - off),
    )
}

fn pipe_changed() {
    threads::wake(threads::ON_PIPES, 0, u32::MAX, u32::MAX);
}

fn read_pipe(fd: u64, i: usize, buf: u64, count: usize) -> Result<i64, i64> {
    if count == 0 {
        return Ok(0);
    }
    loop {
        // Looked up again each time: another thread may have closed it.
        let f = file(fd)?;
        if !matches!(f.what, What::Pipe(j) if j == i) {
            return Err(EBADF);
        }
        let p = pipe(i);
        let n = (p.put - p.taken).min(count);
        if n > 0 {
            let mut done = 0;
            while done < n {
                let from = pipe_bytes(p, p.taken, n - done)?;
                let to = buf.checked_add(done as u64).ok_or(EFAULT)?;
                proc::copy_to_user(to, from).map_err(|_| EFAULT)?;
                p.taken += from.len();
                done += from.len();
            }
            pipe_changed();
            return Ok(n as i64);
        }
        if p.writers == 0 {
            return Ok(0);
        }
        if f.nonblock {
            return Err(EAGAIN);
        }
        threads::wait(threads::ON_PIPES, 0, u32::MAX, threads::NEVER);
    }
}

fn write_pipe(fd: u64, i: usize, buf: u64, count: usize) -> Result<i64, i64> {
    let mut done = 0;
    while done < count {
        let f = file(fd)?;
        if !matches!(f.what, What::Pipe(j) if j == i) {
            return Err(EBADF);
        }
        let p = pipe(i);
        if p.readers == 0 {
            threads::broken_pipe(); // returns if SIGPIPE is ignored
            return if done > 0 {
                Ok(done as i64)
            } else {
                Err(EPIPE)
            };
        }
        let room = PIPE_SIZE - (p.put - p.taken);
        // Only before the first byte: the loop goes from page to page, and what
        // it has put already is no longer part of the room.
        if room == 0 || (done == 0 && count <= PIPE_BUF && room < count) {
            if f.nonblock {
                return if done > 0 {
                    Ok(done as i64)
                } else {
                    Err(EAGAIN)
                };
            }
            threads::wait(threads::ON_PIPES, 0, u32::MAX, threads::NEVER);
            continue;
        }
        let to = pipe_bytes(p, p.put, room.min(count - done))?;
        let from = buf.checked_add(done as u64).ok_or(EFAULT)?;
        proc::copy_from_user(from, to).map_err(|_| EFAULT)?;
        p.put += to.len();
        done += to.len();
        pipe_changed();
    }
    Ok(done as i64)
}

/// Before a writev of `count` bytes in several parts: wait until a pipe has room
/// for all of them, so that no other writer gets between the parts. Like one
/// write, that holds for at most PIPE_BUF bytes (pipe(7)).
pub fn wait_for_room(fd: u64, count: u64) -> Result<(), i64> {
    loop {
        let f = file(fd)?;
        let What::Pipe(i) = f.what else {
            return Ok(());
        };
        let room = PIPE_SIZE - (pipe(i).put - pipe(i).taken);
        if !f.write || count > PIPE_BUF as u64 || count <= room as u64 || pipe(i).readers == 0 {
            return Ok(()); // the writes themselves have the answer
        }
        if f.nonblock {
            return Err(EAGAIN);
        }
        threads::wait(threads::ON_PIPES, 0, u32::MAX, threads::NEVER);
    }
}

/// poll(2) for one descriptor: which of `events` hold now, and errors.
pub fn ready(fd: i32, events: u16) -> u16 {
    const POLLIN: u16 = 1;
    const POLLOUT: u16 = 4;
    const POLLERR: u16 = 8;
    const POLLHUP: u16 = 0x10;
    const POLLNVAL: u16 = 0x20;
    if fd < 0 {
        return 0;
    }
    let f = match file(fd as u64) {
        Ok(f) => f,
        Err(_) => return POLLNVAL,
    };
    if let What::Pipe(i) = f.what {
        let p = pipe(i);
        if f.read {
            let data = if p.put > p.taken { events & POLLIN } else { 0 };
            return data | if p.writers == 0 { POLLHUP } else { 0 };
        }
        let room = if PIPE_SIZE - (p.put - p.taken) >= PIPE_BUF {
            events & POLLOUT
        } else {
            0
        };
        return room | if p.readers == 0 { POLLERR } else { 0 };
    }
    // Never waits: files, and the console, whose input is always at its end.
    events & (POLLIN | POLLOUT)
}

/// Neither the console nor a pipe is a terminal.
pub fn ioctl(fd: u64, request: u64, arg: u64) -> i64 {
    const FIONBIO: u64 = 0x5421;
    const FIONCLEX: u64 = 0x5450;
    const FIOCLEX: u64 = 0x5451;
    // linux/random.h: _IOR('R', 0, int), how many random bits there are (random(4)).
    // C++'s random_device::entropy asks; programs take the clock if it says 0.
    const RNDGETENTCNT: u64 = 0x8004_5200;
    ret((|| {
        let d = descriptor(fd)?;
        // An `unsigned int` for Linux; musl passes an int, with its sign extended.
        match request as u32 as u64 {
            RNDGETENTCNT if matches!(opened()[d.open].what, What::Random) => {
                let bits: i32 = crate::linux::random_block().map_or(0, |_| 256);
                proc::copy_to_user(arg, &bits.to_le_bytes()).map_err(|_| EFAULT)?;
            }
            FIONBIO => {
                let mut on = [0u8; 4];
                proc::copy_from_user(arg, &mut on).map_err(|_| EFAULT)?;
                opened()[d.open].nonblock = on != [0; 4];
            }
            FIONCLEX | FIOCLEX => d.cloexec = request as u32 as u64 == FIOCLEX,
            _ => return Err(ENOTTY),
        }
        Ok(0)
    })())
}

pub fn chdir(ptr: u64) -> i64 {
    ret((|| {
        need(Resource::FsRead)?;
        let path = path_at(AT_FDCWD as u64, ptr)?;
        match find(path.bytes()) {
            Some(t) if is_dir(t) => *cwd(proc::current_pid()) = path,
            Some(_) => return Err(ENOTDIR),
            None => return Err(missing(&path)),
        }
        Ok(0)
    })())
}

/// The length includes the final NUL, as the raw call's does.
pub fn getcwd(buf: u64, size: u64) -> i64 {
    ret((|| {
        let path = cwd(proc::current_pid());
        if find(path.bytes()).is_none() {
            return Err(ENOENT); // removed since
        }
        let name = if path.n == 0 { b"/" } else { path.bytes() };
        if size < name.len() as u64 + 1 {
            return Err(ERANGE);
        }
        proc::copy_to_user(buf, name).map_err(|_| EFAULT)?;
        let end = buf.checked_add(name.len() as u64).ok_or(EFAULT)?;
        proc::copy_to_user(end, &[0]).map_err(|_| EFAULT)?;
        Ok(name.len() as i64 + 1)
    })())
}

/// /proc/self/exe is not shown as a link, which nothing has needed.
pub fn readlink(dirfd: u64, path: u64, buf: u64, size: u64) -> i64 {
    ret((|| {
        need(Resource::FsRead)?;
        if size as i32 <= 0 {
            return Err(EINVAL);
        }
        let path = link_at(dirfd, path)?;
        match find(path.bytes()) {
            Some(Target::Ram(i)) if ram()[i].kind == Kind::Link => {
                let text = ram()[i].target.bytes();
                let n = text.len().min(size as usize);
                proc::copy_to_user(buf, &text[..n]).map_err(|_| EFAULT)?;
                Ok(n as i64)
            }
            Some(_) => Err(EINVAL),
            None => Err(missing(&path)),
        }
    })())
}

/// The program file at a path in user memory. Only boot modules can be run:
/// running what a program wrote is -EACCES, whatever its permission bits.
pub fn program(ptr: u64) -> Result<&'static [u8], i64> {
    need(Resource::FsRead)?;
    let path = path_at(AT_FDCWD as u64, ptr)?;
    match find(path.bytes()) {
        Some(Target::Module(data)) if is_program(data) => Ok(data),
        Some(_) => Err(EACCES),
        None => Err(missing(&path)),
    }
}

fn is_program(data: &[u8]) -> bool {
    data.starts_with(b"\x7FELF")
}

fn module_mode(data: &[u8]) -> u32 {
    S_IFREG | if is_program(data) { 0o555 } else { 0o444 }
}

pub fn is_open_fd(fd: u64) -> bool {
    descriptor(fd).is_ok()
}

/// `count` as Linux takes it: the whole buffer must lie in the lower half, and
/// one call moves at most MAX_RW bytes.
pub fn user_count(buf: u64, count: u64) -> Result<usize, i64> {
    let end = buf.checked_add(count).ok_or(EFAULT)?;
    if end > crate::uaccess::USER_TOP {
        return Err(EFAULT);
    }
    Ok(count.min(MAX_RW) as usize)
}

pub fn read(fd: u64, buf: u64, count: u64) -> i64 {
    ret(read_inner(fd, buf, count))
}

fn read_inner(fd: u64, buf: u64, count: u64) -> Result<i64, i64> {
    let f = file(fd)?;
    if !f.read {
        return Err(EBADF);
    }
    let count = user_count(buf, count)?;
    let n = match f.what {
        What::Console | What::Null => 0, // no input: end of file
        What::Pipe(i) => return read_pipe(fd, i, buf, count),
        What::Random => return read_random(buf, count),
        What::Module(data) => {
            let rest = data.get(f.pos..).unwrap_or(&[]);
            let n = rest.len().min(count);
            if n > 0 && proc::copy_to_user(buf, &rest[..n]).is_err() {
                return Err(EFAULT);
            }
            n
        }
        What::Ram(i) => {
            let node = &ram()[i];
            if node.kind == Kind::Dir {
                return Err(EISDIR);
            }
            let n = node.size.saturating_sub(f.pos).min(count);
            each_page(f.pos, n, |page, off, done, len| {
                let zeros = [0u8; 256];
                let to = buf.checked_add(done as u64).ok_or(EFAULT)?;
                let frame = node.frame(page);
                if frame != 0 {
                    let src = frame_bytes(frame, off, len)?;
                    return proc::copy_to_user(to, src).map_err(|_| EFAULT);
                }
                for at in (0..len).step_by(zeros.len()) {
                    let part = &zeros[..(len - at).min(zeros.len())];
                    proc::copy_to_user(to + at as u64, part).map_err(|_| EFAULT)?;
                }
                Ok(())
            })?;
            n
        }
        What::Disk(d, _) if d.dir => return Err(EISDIR),
        What::Disk(d, mut at) => {
            let n = read_disk(d, &mut at, f.pos, buf, count)?;
            f.what = What::Disk(d, at);
            n
        }
        What::Gone | What::ModuleDir(_) => return Err(EISDIR),
    };
    f.pos += n;
    Ok(n as i64)
}

/// As much as could be read, or the error if that is nothing.
fn read_disk(d: OnDisk, at: &mut Cursor, pos: usize, buf: u64, count: usize) -> Result<usize, i64> {
    // Interrupts are off and nothing below waits, so one buffer is enough.
    static mut PART: [u8; 32768] = [0; 32768];
    let part = unsafe { &mut *addr_of_mut!(PART) };
    let volume = disk::volume().ok_or(EIO)?;
    let count = count.min((d.size as usize).saturating_sub(pos));
    let mut done = 0;
    while done < count {
        // Up to a border of the buffer's size, so that sectors stay whole.
        let len = (part.len() - (pos + done) % part.len()).min(count - done);
        let read = volume.read_on(d.first, d.size, at, pos + done, &mut part[..len]);
        let given = read.map_err(|_| EIO).and_then(|n| {
            let to = buf.checked_add(done as u64).ok_or(EFAULT)?;
            proc::copy_to_user(to, &part[..n]).map_err(|_| EFAULT)?;
            Ok(n)
        });
        match given {
            Ok(n) if n == len => done += n,
            Ok(n) => return Ok(done + n),
            Err(e) if done == 0 => return Err(e),
            Err(_) => break,
        }
    }
    Ok(done)
}

/// Bytes from the CPU's random number generator, or -EIO if it has none: never
/// weak bytes (compare getrandom, linux.rs). A read may be short, and this one
/// ends after 64 KiB because nothing else runs in the meantime.
fn read_random(buf: u64, count: usize) -> Result<i64, i64> {
    let count = count.min(65536);
    for done in (0..count).step_by(32) {
        let block = crate::linux::random_block().ok_or(EIO)?;
        let to = buf.checked_add(done as u64).ok_or(EFAULT)?;
        proc::copy_to_user(to, &block[..(count - done).min(32)]).map_err(|_| EFAULT)?;
    }
    Ok(count as i64)
}

/// Split [pos, pos + n) at page borders: f(page, offset, done, len).
fn each_page(
    pos: usize,
    n: usize,
    mut f: impl FnMut(usize, usize, usize, usize) -> Result<(), i64>,
) -> Result<(), i64> {
    let page_size = PAGE as usize;
    let mut done = 0;
    while done < n {
        let off = (pos + done) % page_size;
        let len = (page_size - off).min(n - done);
        f((pos + done) / page_size, off, done, len)?;
        done += len;
    }
    Ok(())
}

fn frame_bytes(frame: u64, off: usize, len: usize) -> Result<&'static mut [u8], i64> {
    let hhdm = crate::limine::hhdm_offset().ok_or(EFAULT)?;
    Ok(unsafe { core::slice::from_raw_parts_mut((hhdm + frame) as *mut u8, PAGE as usize) })
        .map(|page| &mut page[off..off + len])
}

pub fn write(fd: u64, buf: u64, count: u64) -> i64 {
    ret(write_inner(fd, buf, count))
}

fn write_inner(fd: u64, buf: u64, count: u64) -> Result<i64, i64> {
    let f = file(fd)?;
    if !f.write {
        return Err(EBADF);
    }
    let count = user_count(buf, count)?;
    let i = match f.what {
        What::Ram(i) => i,
        // What a program writes to /dev/urandom does not change what it gives.
        What::Null | What::Random => return Ok(count as i64),
        What::Console => return Ok(proc::sys_write(1, buf, count as u64)),
        What::Pipe(i) => return write_pipe(fd, i, buf, count),
        _ => return Err(EBADF),
    };
    if count == 0 {
        return Ok(0); // also past the end: the file does not grow
    }
    let node = &mut ram()[i];
    if f.append {
        f.pos = node.size;
    }
    let n = (NODE_PAGES * PAGE as usize)
        .saturating_sub(f.pos)
        .min(count);
    if n == 0 {
        return Err(EFBIG);
    }
    each_page(f.pos, n, |page, off, done, len| {
        let from = buf.checked_add(done as u64).ok_or(EFAULT)?;
        let to = frame_bytes(node.frame_to_write(page)?, off, len)?;
        proc::copy_from_user(from, to).map_err(|_| EFAULT)
    })?;
    f.pos += n;
    node.size = node.size.max(f.pos);
    node.mtime = proc::realtime_now();
    Ok(n as i64)
}

fn size_of(f: &File) -> usize {
    match f.what {
        What::Module(data) => data.len(),
        What::Disk(d, _) => d.size as usize,
        What::Ram(i) => ram()[i].size,
        What::Gone
        | What::ModuleDir(_)
        | What::Null
        | What::Random
        | What::Console
        | What::Pipe(_) => 0,
    }
}

pub fn lseek(fd: u64, offset: u64, whence: u64) -> i64 {
    let f = match file(fd) {
        Ok(f) if matches!(f.what, What::Console | What::Pipe(_)) => return ESPIPE,
        // They have no position. 4 is the greatest `whence`, SEEK_HOLE.
        Ok(f) if matches!(f.what, What::Null | What::Random) && whence <= 4 => return 0,
        Ok(f) => f,
        Err(e) => return e,
    };
    let base = match whence {
        0 => 0,
        1 => f.pos as i64,
        2 => size_of(f) as i64,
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

/// F_DUPFD, F_GETFD, F_SETFD, F_GETFL, F_SETFL, F_DUPFD_CLOEXEC.
pub fn fcntl(fd: u64, cmd: u64, arg: u64) -> i64 {
    const O_APPEND: u64 = 0x400;
    ret((|| {
        let d = descriptor(fd)?;
        let f = &mut opened()[d.open];
        match cmd {
            0 | 1030 if arg >= MAX_FILES as u64 => return Err(EINVAL),
            0 | 1030 => return add_descriptor(arg as usize, d.open, cmd != 0).map(|n| n as i64),
            1 => return Ok(d.cloexec as i64),
            2 => d.cloexec = arg & 1 != 0,
            3 => {
                let mode = match (f.read, f.write) {
                    (true, true) => 2,
                    (_, w) => w as u64,
                };
                let append = if f.append { O_APPEND } else { 0 };
                let nonblock = if f.nonblock { O_NONBLOCK } else { 0 };
                return Ok((mode | append | nonblock) as i64);
            }
            4 => {
                f.append = arg & O_APPEND != 0;
                f.nonblock = arg & O_NONBLOCK != 0;
            }
            _ => return Err(EINVAL),
        }
        Ok(0)
    })())
}

const S_IFREG: u32 = 0o100000;
const DT_DIR: u8 = 4;
const DT_REG: u8 = 8;
const S_IFLNK: u32 = 0o120000;
const S_IFDIR: u32 = 0o040000;
const S_IFCHR: u32 = 0o020620;
const S_IFIFO: u32 = 0o010000;

/// struct stat for x86-64 (144 bytes): st_ino at 8, st_nlink at 16, st_mode at
/// 24, st_uid at 28, st_gid at 32, st_size at 48, st_blksize at 56, st_blocks at
/// 64, three times from 72.
fn put_stat(out: u64, ino: u64, mode: u32, size: u64, time: (u64, u64)) -> i64 {
    put_stat_links(out, 1, ino, mode, size, time)
}

fn put_stat_links(out: u64, links: u8, ino: u64, mode: u32, size: u64, time: (u64, u64)) -> i64 {
    let mut st = [0u8; 144];
    st[8..16].copy_from_slice(&ino.to_le_bytes());
    st[16] = links;
    st[24..28].copy_from_slice(&mode.to_le_bytes());
    st[28..32].copy_from_slice(&1000u32.to_le_bytes()); // as getuid
    st[32..36].copy_from_slice(&1000u32.to_le_bytes());
    st[48..56].copy_from_slice(&size.to_le_bytes());
    st[56..64].copy_from_slice(&PAGE.to_le_bytes());
    st[64..72].copy_from_slice(&size.div_ceil(512).to_le_bytes());
    // st_atim, st_mtim and st_ctim: only one time is kept.
    for at in [72, 88, 104] {
        st[at..at + 8].copy_from_slice(&time.0.to_le_bytes());
        st[at + 8..at + 16].copy_from_slice(&time.1.to_le_bytes());
    }
    if proc::copy_to_user(out, &st).is_err() {
        return EFAULT;
    }
    0
}

fn stat_ram(i: usize, out: u64) -> i64 {
    let node = &ram()[i];
    let mode = match node.kind {
        Kind::Dir => S_IFDIR | node.mode,
        Kind::Link => S_IFLNK | 0o777,
        Kind::Fifo => S_IFIFO | node.mode,
        _ => S_IFREG | node.mode,
    };
    let links = (node.kind != Kind::Nameless) as u8;
    put_stat_links(out, links, i as u64 + 1, mode, node.size as u64, node.mtime)
}

/// As a volume mounted with noexec: programs run from the boot image only.
const DISK_FILE_MODE: u32 = 0o644;

fn stat_disk(d: OnDisk, out: u64) -> i64 {
    let mode = match d.dir {
        true => S_IFDIR | 0o755,
        false => S_IFREG | DISK_FILE_MODE,
    };
    put_stat(out, d.ino, mode, d.size as u64, (d.written, 0))
}

/// stat, lstat and newfstatat. With
/// AT_EMPTY_PATH, "" means `dirfd` itself.
pub fn stat(dirfd: u64, path: u64, out: u64, flags: u64) -> i64 {
    const AT_EMPTY_PATH: u64 = 0x1000;
    // AT_NO_AUTOMOUNT and AT_STATX_SYNC_TYPE are about things that do not
    // exist here.
    const KNOWN: u64 = AT_EMPTY_PATH | AT_SYMLINK_NOFOLLOW | 0x800 | 0x6000;
    if flags & !KNOWN != 0 {
        return EINVAL;
    }
    let mut first = [1u8];
    if flags & AT_EMPTY_PATH != 0 && proc::copy_from_user(path, &mut first).is_err() {
        return EFAULT;
    }
    let empty = first[0] == 0;
    if empty && dirfd as i32 != AT_FDCWD {
        return fstat(dirfd, out);
    }
    let boot = (proc::boot_time(), 0);
    let dirs = unsafe { MODULE_DIRS_MTIME }.max(boot);
    if let Err(e) = need(Resource::FsRead) {
        return e;
    }
    let path = match path_from(dirfd, path, flags & AT_SYMLINK_NOFOLLOW == 0) {
        Ok(p) => p,
        Err(_) if empty => *cwd(proc::current_pid()),
        Err(e) => return e,
    };
    match find(path.bytes()) {
        Some(Target::Ram(i)) => stat_ram(i, out),
        Some(Target::Module(d)) => {
            put_stat(out, module_ino(d), module_mode(d), d.len() as u64, boot)
        }
        Some(Target::Disk(d)) => stat_disk(d, out),
        Some(Target::Unreadable) => EIO,
        Some(Target::Null) => put_stat(out, 104, S_IFCHR, 0, boot),
        Some(Target::Random) => put_stat(out, 105, S_IFCHR, 0, boot),
        Some(Target::ModuleDir(p)) => put_stat(out, dir_ino(p), S_IFDIR | 0o755, 0, dirs),
        None => missing(&path),
    }
}

pub fn fstat(fd: u64, out: u64) -> i64 {
    let boot = (proc::boot_time(), 0);
    match file(fd).map(|f| f.what) {
        Ok(What::Ram(i)) => stat_ram(i, out),
        Ok(What::Module(d)) => put_stat(out, module_ino(d), module_mode(d), d.len() as u64, boot),
        Ok(What::ModuleDir(p)) => {
            let dirs = unsafe { MODULE_DIRS_MTIME }.max(boot);
            put_stat(out, dir_ino(p), S_IFDIR | 0o755, 0, dirs)
        }
        Ok(What::Disk(d, _)) => stat_disk(d, out),
        Ok(What::Null) => put_stat(out, 104, S_IFCHR, 0, boot),
        Ok(What::Random) => put_stat(out, 105, S_IFCHR, 0, boot),
        Ok(What::Console) => put_stat(out, 102, S_IFCHR, 0, boot),
        Ok(What::Pipe(i)) => put_stat(out, 200 + i as u64, S_IFIFO | pipe(i).mode, 0, boot),
        Ok(What::Gone) => put_stat(out, 103, S_IFDIR | 0o755, 0, boot),
        Err(e) => e,
    }
}

/// umask(2): the bits taken from the mode of what this process creates.
pub fn umask(new: u64) -> i64 {
    core::mem::replace(mask(proc::current_pid()), new as u32 & 0o777) as i64
}

fn set_mode(what: Option<usize>, mode: u64) -> Result<i64, i64> {
    need(Resource::FsWrite)?;
    ram()[what.ok_or(EROFS)?].mode = mode as u32 & 0o7777;
    Ok(0)
}

/// access and faccessat. The mode bits answer for RAM files, as every file is
/// the program's own; nothing on the boot image can be written.
pub fn access(dirfd: u64, path: u64, want: u64) -> i64 {
    ret((|| {
        need(Resource::FsRead)?;
        if want > 7 {
            return Err(EINVAL);
        }
        let path = path_at(dirfd, path)?;
        let (mode, no) = match find(path.bytes()).ok_or_else(|| missing(&path))? {
            Target::Ram(i) => (ram()[i].mode >> 6, EACCES),
            Target::Null | Target::Random => (6, EACCES),
            Target::Unreadable => return Err(EIO),
            Target::ModuleDir(_) => (5, EROFS),
            Target::Disk(d) if d.dir => (5, EROFS),
            Target::Disk(_) => (DISK_FILE_MODE >> 6 & 5, EROFS),
            Target::Module(d) => (module_mode(d) >> 6, EROFS),
        };
        match want & !(mode as u64) {
            0 => Ok(0),
            2 => Err(no),
            _ => Err(EACCES),
        }
    })())
}

/// Is this path, or this descriptor if there is none, a file of the disk?
fn is_disk(path: Option<u64>, fd: u64) -> Result<bool, i64> {
    let Some(ptr) = path else {
        return Ok(matches!(file(fd)?.what, What::Disk(..)));
    };
    let path = path_at(AT_FDCWD as u64, ptr)?;
    match find(path.bytes()).ok_or_else(|| missing(&path))? {
        Target::Unreadable => Err(EIO),
        t => Ok(matches!(t, Target::Disk(_))),
    }
}

/// statfs and fstatfs: free memory, as on tmpfs (statfs(2), struct statfs). The
/// disk gives its size and nothing free, as nothing can be written to it.
pub fn statfs(path: Option<u64>, fd: u64, out: u64) -> i64 {
    const TMPFS_MAGIC: u64 = 0x0102_1994;
    const MSDOS_MAGIC: u64 = 0x4d44;
    ret((|| {
        need(Resource::FsRead)?;
        let there = is_disk(path, fd)?;
        let free = pmm::frames_free();
        let nodes = ram().iter().filter(|n| n.kind == Kind::Free).count() as u64;
        // type, bsize, blocks, bfree, bavail, files, ffree, fsid, namelen, frsize
        let mut words = [
            TMPFS_MAGIC,
            PAGE,
            pmm::frames_usable(),
            free,
            free,
            NODES as u64,
            nodes,
            0,
            PATH_MAX as u64 - 1,
            PAGE,
        ];
        if let (true, Some(volume)) = (there, disk::volume()) {
            let (cluster, count) = (volume.cluster_bytes() as u64, volume.count_of_clusters());
            words = [
                MSDOS_MAGIC,
                cluster,
                count as u64,
                0,
                0,
                0,
                0,
                0,
                255,
                cluster,
            ];
        }
        let mut b = [0u8; 120];
        for (to, word) in b.as_chunks_mut::<8>().0.iter_mut().zip(words) {
            *to = word.to_le_bytes();
        }
        proc::copy_to_user(out, &b).map_err(|_| EFAULT)?;
        Ok(0)
    })())
}

/// flock(2). The lock belongs to the open file, so a child shares it.
pub fn flock(fd: u64, op: u64) -> i64 {
    const LOCK_NB: u64 = 4;
    const LOCK_UN: u64 = 8;
    ret((|| {
        let want = match op & !LOCK_NB {
            LOCK_UN => UNLOCKED,
            l @ (SHARED | EXCLUSIVE) => l,
            _ => return Err(EINVAL),
        };
        loop {
            let open = descriptor(fd)?.open;
            let node = match opened()[open].what {
                What::Ram(i) => i,
                _ => return Ok(0), // read-only or not a file: nobody to keep out
            };
            let taken = opened().iter().enumerate().any(|(i, f)| {
                i != open
                    && f.refs > 0
                    && matches!(f.what, What::Ram(n) if n == node)
                    && (f.lock == EXCLUSIVE || f.lock == SHARED && want == EXCLUSIVE)
            });
            if want == UNLOCKED || !taken {
                opened()[open].lock = want;
                threads::wake(threads::ON_LOCKS, 0, u32::MAX, u32::MAX);
                return Ok(0);
            }
            if op & LOCK_NB != 0 {
                return Err(EAGAIN);
            }
            threads::wait(threads::ON_LOCKS, 0, u32::MAX, threads::NEVER);
        }
    })())
}

/// chown(2): every file is user 1000's, who may give none away.
pub fn chown(path: Option<u64>, fd: u64, user: u64, group: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?;
        if is_disk(path, fd)? {
            return Err(EROFS);
        }
        let own = |id: u64| matches!(id as u32, 1000 | u32::MAX);
        if own(user) && own(group) {
            Ok(0)
        } else {
            Err(EPERM)
        }
    })())
}

/// symlink and symlinkat: `text` is kept as it is.
pub fn symlink(target: u64, dirfd: u64, path: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?;
        let (b, n) = text(target)?;
        let path = link_at(dirfd, path)?;
        if find(path.bytes()).is_some() {
            return Err(EEXIST);
        }
        let i = create(&path, Kind::Link, 0o777)?;
        ram()[i].target = Path { b, n };
        ram()[i].size = n;
        Ok(0)
    })())
}

/// mknod and mknodat, for named pipes only.
pub fn mknod(dirfd: u64, path: u64, mode: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?;
        if mode as u32 & 0o170000 != S_IFIFO {
            return Err(EPERM);
        }
        let path = link_at(dirfd, path)?;
        if find(path.bytes()).is_some() {
            return Err(EEXIST);
        }
        create(&path, Kind::Fifo, mode).map(|_| 0)
    })())
}

/// utimensat(2): sets the one time kept, from times[1]. `path` 0 means `dirfd`.
pub fn utimens(dirfd: u64, path: u64, times: u64, flags: u64) -> i64 {
    const UTIME_NOW: u64 = 0x3FFF_FFFF;
    const UTIME_OMIT: u64 = 0x3FFF_FFFE;
    ret((|| {
        need(Resource::FsWrite)?;
        let i = if path == 0 && dirfd as i32 == AT_FDCWD {
            return Err(EFAULT);
        } else if path == 0 {
            match file(dirfd)?.what {
                What::Ram(i) => i,
                _ => return Err(EROFS),
            }
        } else {
            let path = path_from(dirfd, path, flags & AT_SYMLINK_NOFOLLOW == 0)?;
            match find(path.bytes()) {
                Some(Target::Ram(i)) => i,
                Some(_) => return Err(EROFS),
                None => return Err(missing(&path)),
            }
        };
        let mut t = [0u8; 16];
        if times == 0 {
            t[8..].copy_from_slice(&UTIME_NOW.to_le_bytes());
        } else {
            let at = times.checked_add(16).ok_or(EFAULT)?;
            proc::copy_from_user(at, &mut t).map_err(|_| EFAULT)?;
        }
        let word = |b: &[u8]| b.iter().rev().fold(0u64, |v, &x| v << 8 | x as u64);
        ram()[i].mtime = match (word(&t[..8]), word(&t[8..])) {
            (_, UTIME_NOW) => proc::realtime_now(),
            (_, UTIME_OMIT) => return Ok(0),
            (_, 1_000_000_000..) => return Err(EINVAL),
            time => time,
        };
        Ok(0)
    })())
}

pub fn chmod(path: u64, mode: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?; // before the answer says whether it exists
        let path = path_at(AT_FDCWD as u64, path)?;
        match find(path.bytes()) {
            Some(Target::Ram(i)) => set_mode(Some(i), mode),
            Some(_) => set_mode(None, mode),
            None => Err(missing(&path)),
        }
    })())
}

pub fn fchmod(fd: u64, mode: u64) -> i64 {
    ret(file(fd).and_then(|f| match f.what {
        What::Ram(i) => set_mode(Some(i), mode),
        What::Pipe(i) => {
            pipe(i).mode = mode as u32 & 0o7777;
            Ok(0)
        }
        _ => set_mode(None, mode),
    }))
}

pub fn mkdir(path: u64, mode: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?;
        let path = link_at(AT_FDCWD as u64, path)?;
        if find(path.bytes()).is_some() {
            return Err(EEXIST);
        }
        // mkdir(2): the set-user-ID and set-group-ID bits are not taken.
        create(&path, Kind::Dir, mode & 0o1777).map(|_| 0)
    })())
}

/// unlink, rmdir and unlinkat.
pub fn unlinkat(dirfd: u64, path: u64, flags: u64) -> i64 {
    const AT_REMOVEDIR: u64 = 0x200;
    ret((|| {
        need(Resource::FsWrite)?;
        let path = link_at(dirfd, path)?;
        may_change(&path)?;
        let want_dir = flags & AT_REMOVEDIR != 0;
        let t = find(path.bytes()).ok_or_else(|| missing(&path))?;
        match (want_dir, is_dir(t)) {
            (true, false) => return Err(ENOTDIR),
            (false, true) => return Err(EISDIR),
            _ => {}
        }
        let i = match t {
            Target::Ram(i) => i,
            _ => return Err(EROFS),
        };
        if want_dir {
            let full = ram()
                .iter()
                .any(|n| n.kind != Kind::Free && is_below(n.path.bytes(), path.bytes()));
            if full {
                return Err(ENOTEMPTY);
            }
            for f in opened().iter_mut().filter(|f| f.refs > 0) {
                if matches!(f.what, What::Ram(j) if j == i) {
                    f.what = What::Gone;
                }
            }
            ram()[i].remove();
        } else {
            ram()[i].unlink(is_open(i));
        }
        entry_changed(&path);
        Ok(0)
    })())
}

pub fn rename(from: u64, to: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?;
        let from = link_at(AT_FDCWD as u64, from)?;
        let to = link_at(AT_FDCWD as u64, to)?;
        match (may_change(&from), may_change(&to)) {
            (Ok(()), Ok(())) => {}
            (Err(_), Err(_)) => return Err(EROFS),
            _ => return Err(EXDEV),
        }
        let i = match find(from.bytes()).ok_or_else(|| missing(&from))? {
            Target::Ram(i) if ram()[i].kind != Kind::Dir => i,
            Target::Ram(_) => return Err(EPERM),
            _ => return Err(EROFS),
        };
        match find(to.bytes()) {
            Some(Target::Ram(j)) if j == i => return Ok(0),
            Some(t) if is_dir(t) => return Err(EISDIR),
            Some(Target::Ram(j)) => ram()[j].unlink(is_open(j)),
            Some(_) => return Err(EROFS),
            None => match find(to.parent()) {
                Some(t) if is_dir(t) => {}
                _ => return Err(missing(&to)),
            },
        }
        ram()[i].path = to;
        entry_changed(&from);
        entry_changed(&to);
        Ok(0)
    })())
}

/// struct linux_dirent64 { u64 ino; i64 off; u16 reclen; u8 type; char name[] }
pub fn getdents64(fd: u64, buf: u64, count: u64) -> i64 {
    ret((|| {
        let f = file(fd)?;
        let dir = match f.what {
            What::Disk(d, mut at) if d.dir => {
                let path = disk_path(descriptor(fd)?.open);
                let done = disk_entries(d, path, &mut at, &mut f.pos, buf, count);
                f.what = What::Disk(d, at);
                return done;
            }
            What::Ram(i) if ram()[i].kind == Kind::Dir => ram()[i].path.bytes(),
            What::ModuleDir(path) => path,
            What::Gone => return Err(ENOENT),
            _ => return Err(ENOTDIR),
        };
        // "." and "..", then the nodes, then the rows of the table (none of
        // them is below a directory in RAM).
        let mut done = 0u64;
        loop {
            const ROWS: usize = NODES + 2;
            let found: Option<(&[u8], u8)> = match f.pos {
                0 => Some((b".", DT_DIR)),
                1 => Some((b"..", DT_DIR)),
                2..ROWS => {
                    let n = &ram()[f.pos - 2];
                    let kind = match n.kind {
                        Kind::Dir => DT_DIR,
                        Kind::Link => 10,
                        Kind::Fifo => 1,
                        _ => DT_REG,
                    };
                    (n.named() && n.path.n > 0 && n.path.parent() == dir)
                        .then(|| (&n.path.bytes()[dir.len() + 1..], kind))
                }
                _ => {
                    let row = f.pos - ROWS;
                    let Some((full, _)) = entries().nth(row) else {
                        break;
                    };
                    let child = child_of(full, dir);
                    // A directory is in many rows and listed for the first.
                    child
                        .filter(|(name, _)| {
                            !entries().take(row).any(|(earlier, _)| {
                                child_of(earlier, dir).is_some_and(|c| c.0 == *name)
                            })
                        })
                        .map(|(name, below)| (name, if below { DT_DIR } else { DT_REG }))
                }
            };
            let Some((name, kind)) = found else {
                f.pos += 1;
                continue;
            };
            let next = f.pos as u64 + 1;
            if !put_entry(buf, count, &mut done, next, next, kind, name)? {
                break;
            }
            f.pos += 1;
        }
        Ok(done as i64)
    })())
}

/// Add one entry to a getdents64 buffer. False: it is full.
fn put_entry(
    buf: u64,
    count: u64,
    done: &mut u64,
    ino: u64,
    next: u64,
    kind: u8,
    name: &[u8],
) -> Result<bool, i64> {
    let len = (19 + name.len() + 1).next_multiple_of(8);
    if *done + len as u64 > count {
        return if *done == 0 { Err(EINVAL) } else { Ok(false) };
    }
    let mut head = [0u8; 19];
    head[..8].copy_from_slice(&ino.to_le_bytes());
    head[8..16].copy_from_slice(&next.to_le_bytes());
    head[16..18].copy_from_slice(&(len as u16).to_le_bytes());
    head[18] = kind;
    let to = buf.checked_add(*done).ok_or(EFAULT)?;
    let end = [0u8; 8];
    let name_end = 19 + name.len();
    for (at, bytes) in [
        (0, &head[..]),
        (19, name),
        (name_end, &end[..len - name_end]),
    ] {
        let to = to.checked_add(at as u64).ok_or(EFAULT)?;
        proc::copy_to_user(to, bytes).map_err(|_| EFAULT)?;
    }
    *done += len as u64;
    Ok(true)
}

/// getdents64 for a directory of the disk: at `pos` 0 ".", at 1 "..", and from 2
/// on what the volume has in its slots 0 and up.
fn disk_entries(
    d: OnDisk,
    path: &Path,
    at: &mut Cursor,
    pos: &mut usize,
    buf: u64,
    count: u64,
) -> Result<i64, i64> {
    let mut done = 0u64;
    for name in [&b"."[..], b".."].into_iter().skip(*pos) {
        if !put_entry(buf, count, &mut done, d.ino, *pos as u64 + 1, DT_DIR, name)? {
            return Ok(done as i64);
        }
        *pos += 1;
    }
    let volume = disk::volume().ok_or(EIO)?;
    let mut result = Ok(true);
    let read = volume.read_dir_from(d.first, at, *pos - 2, &mut |e, next| {
        // A directory other than the root has "." and ".." on the disk too.
        let name = e.name_str().as_bytes();
        if e.is_volume_label() || matches!(name, b"." | b"..") {
            return false;
        }
        let mut full = *path;
        // A name that makes too long a path can be listed, but not opened.
        let ino = full.join(name).map_or(1, |()| disk_ino(full.bytes()));
        let kind = if e.is_dir() { DT_DIR } else { DT_REG };
        let next = next + 2;
        result = put_entry(buf, count, &mut done, ino, next as u64, kind, name);
        if result == Ok(true) {
            *pos = next;
        }
        result != Ok(true)
    });
    if done == 0 {
        result?;
        read.map_err(|_| EIO)?;
    }
    Ok(done as i64)
}
