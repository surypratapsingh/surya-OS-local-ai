//! K6-9: the files a Linux program sees.
//!
//! Two kinds. Boot modules are read-only; the module FILES.TXT gives the
//! working directory on its first line, then one `absolute path<TAB>module`
//! per line. Everything a program creates lives in its own RAM: 16 files and
//! directories of at most 512 KiB, seen by no other process and gone when the
//! process is cleaned up. Nothing here ever reaches a disk.
//!
//! Reading needs `fs:read`, creating, writing and removing need `fs:write`.
//! There are no links, owners or times. Two answers differ from Linux and are
//! meant to be loud: removing or replacing a file that is open is -EBUSY, and
//! renaming a directory is -EPERM.
//!
//! Reference for calls, structures and error numbers: the Linux man-pages
//! project, section 2 (open, stat, getdents64, mkdir, rmdir, unlink, rename).

use crate::cap::Resource;
use crate::linux::{
    EACCES, EBADF, EBUSY, EEXIST, EFAULT, EFBIG, EINVAL, EISDIR, EMFILE, ENAMETOOLONG, ENOENT,
    ENOSPC, ENOSYS, ENOTDIR, ENOTEMPTY, EPERM, EROFS, ESPIPE, PAGE,
};
use crate::{pmm, proc};
use core::ptr::addr_of_mut;

pub const MAX_FILES: usize = 8;
const PATH_MAX: usize = 256;
const NODES: usize = 16;
const NODE_PAGES: usize = 128;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Free,
    File,
    Dir,
}

struct Node {
    kind: Kind,
    path: Path,
    size: usize,
    /// 0 = never written, reads as zeros.
    frames: [u64; NODE_PAGES],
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

    /// Append the components of `rest`. There are no links, so ".." is simply
    /// the component before.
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

static mut RAM: [[Node; NODES]; proc::MAX_PROCS] = [const {
    [const {
        Node {
            kind: Kind::Free,
            path: Path::EMPTY,
            size: 0,
            frames: [0; NODE_PAGES],
        }
    }; NODES]
}; proc::MAX_PROCS];

fn ram(pid: usize) -> &'static mut [Node; NODES] {
    unsafe { &mut (*addr_of_mut!(RAM))[pid] }
}

fn my_ram() -> &'static mut [Node; NODES] {
    ram(proc::current_process().pid)
}

impl Node {
    fn free_data(&mut self) {
        for f in self.frames.iter_mut().filter(|f| **f != 0) {
            pmm::free_frame(*f);
            *f = 0;
        }
        self.size = 0;
    }

    fn remove(&mut self) {
        self.free_data();
        self.kind = Kind::Free;
        self.path = Path::EMPTY;
    }
}

/// Called when a process slot is cleaned up.
pub fn clear(pid: usize) {
    for node in ram(pid).iter_mut() {
        node.remove();
    }
}

#[derive(Clone, Copy)]
enum What {
    Module(&'static [u8]),
    Ram(usize),
    /// An open directory that has since been removed.
    Gone,
}

/// An open file.
#[derive(Clone, Copy)]
pub struct File {
    what: What,
    pos: usize,
    read: bool,
    write: bool,
    append: bool,
}

/// What a path names.
#[derive(Clone, Copy)]
enum Target {
    Module(&'static [u8]),
    Ram(usize),
    /// A directory that exists because a module file is below it.
    ModuleDir,
}

fn module_bytes(needle: &str) -> Option<&'static [u8]> {
    let m = crate::limine::first_module_matching(needle)?;
    Some(unsafe { core::slice::from_raw_parts(m.address as *const u8, m.size as usize) })
}

fn table() -> &'static [u8] {
    module_bytes("/FILES.TXT").unwrap_or(&[])
}

fn cwd() -> &'static [u8] {
    table().split(|&b| b == b'\n').next().unwrap_or(&[])
}

fn is_below(path: &[u8], dir: &[u8]) -> bool {
    path.len() > dir.len() && path.starts_with(dir) && path[dir.len()] == b'/'
}

fn find(path: &[u8]) -> Option<Target> {
    let hit = my_ram()
        .iter()
        .position(|n| n.kind != Kind::Free && n.path.bytes() == path);
    if let Some(i) = hit {
        return Some(Target::Ram(i));
    }
    if path.is_empty() || path == cwd() {
        return Some(Target::ModuleDir);
    }
    for line in table().split(|&b| b == b'\n').skip(1) {
        let mut parts = line.split(|&b| b == b'\t');
        if let (Some(full), Some(name)) = (parts.next(), parts.next()) {
            if full == path {
                let name = core::str::from_utf8(name).ok()?;
                return module_bytes(name).map(Target::Module);
            }
            if is_below(full, path) {
                return Some(Target::ModuleDir);
            }
        }
    }
    None
}

fn is_dir(t: Target) -> bool {
    match t {
        Target::Module(_) => false,
        Target::ModuleDir => true,
        Target::Ram(i) => my_ram()[i].kind == Kind::Dir,
    }
}

/// -ENOENT, or -ENOTDIR when the path goes through a file.
fn missing(path: &Path) -> i64 {
    match find(path.parent()) {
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

/// Copy a path in from user memory and make it absolute.
fn path_at(dirfd: u64, ptr: u64) -> Result<Path, i64> {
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
    let mut path = Path::EMPTY;
    if raw[0] != b'/' {
        if dirfd as i32 == AT_FDCWD {
            path.join(cwd())?;
        } else {
            match file(dirfd)?.what {
                What::Ram(i) if my_ram()[i].kind == Kind::Dir => path = my_ram()[i].path,
                What::Gone => return Err(ENOENT),
                _ => return Err(ENOTDIR),
            }
        }
    }
    path.join(&raw[..n])?;
    Ok(path)
}

fn create(path: &Path, kind: Kind) -> Result<usize, i64> {
    match find(path.parent()) {
        Some(t) if is_dir(t) => {}
        _ => return Err(missing(path)),
    }
    let nodes = my_ram();
    let i = nodes
        .iter()
        .position(|n| n.kind == Kind::Free)
        .ok_or(ENOSPC)?;
    nodes[i].kind = kind;
    nodes[i].path = *path;
    Ok(i)
}

fn file(fd: u64) -> Result<&'static mut File, i64> {
    let i = (fd as usize).checked_sub(3).ok_or(EBADF)?;
    let slot = proc::current_process_mut().linux_files.get_mut(i);
    slot.and_then(|s| s.as_mut()).ok_or(EBADF)
}

fn is_open(node: usize) -> bool {
    let files = &proc::current_process().linux_files;
    files
        .iter()
        .flatten()
        .any(|f| matches!(f.what, What::Ram(i) if i == node))
}

fn ret(r: Result<i64, i64>) -> i64 {
    r.unwrap_or_else(|e| e)
}

// ---------------------------------------------------------------------------
// Calls
// ---------------------------------------------------------------------------

pub fn openat(dirfd: u64, path: u64, flags: u64) -> i64 {
    ret(open_inner(dirfd, path, flags))
}

fn open_inner(dirfd: u64, ptr: u64, flags: u64) -> Result<i64, i64> {
    const O_CREAT: u64 = 0x40;
    const O_EXCL: u64 = 0x80;
    const O_TRUNC: u64 = 0x200;
    const O_APPEND: u64 = 0x400;
    const O_DIRECTORY: u64 = 0x1_0000;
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
    let path = path_at(dirfd, ptr)?;
    let slot = proc::current_process()
        .linux_files
        .iter()
        .position(|f| f.is_none())
        .ok_or(EMFILE)?;
    let what = match find(path.bytes()) {
        Some(_) if flags & (O_CREAT | O_EXCL) == O_CREAT | O_EXCL => return Err(EEXIST),
        Some(t) if is_dir(t) => {
            if write || flags & (O_CREAT | O_TRUNC) != 0 {
                return Err(EISDIR);
            }
            match t {
                Target::Ram(i) => What::Ram(i),
                // Listing one would have to mix modules and RAM files.
                _ => return Err(EACCES),
            }
        }
        Some(_) if flags & O_DIRECTORY != 0 => return Err(ENOTDIR),
        Some(Target::Ram(i)) => {
            if flags & O_TRUNC != 0 {
                my_ram()[i].free_data();
            }
            What::Ram(i)
        }
        Some(Target::Module(data)) => {
            if write || flags & O_TRUNC != 0 {
                return Err(EROFS);
            }
            What::Module(data)
        }
        Some(Target::ModuleDir) => return Err(EACCES),
        None if flags & O_CREAT != 0 && flags & O_DIRECTORY == 0 => {
            What::Ram(create(&path, Kind::File)?)
        }
        None => return Err(missing(&path)),
    };
    proc::current_process_mut().linux_files[slot] = Some(File {
        what,
        pos: 0,
        read,
        write,
        append: flags & O_APPEND != 0,
    });
    Ok(slot as i64 + 3)
}

pub fn close(fd: u64) -> i64 {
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

pub fn read(fd: u64, buf: u64, count: u64) -> i64 {
    if fd == 0 {
        return 0; // no input: end of file
    }
    ret(read_inner(fd, buf, count))
}

fn read_inner(fd: u64, buf: u64, count: u64) -> Result<i64, i64> {
    let f = file(fd)?;
    if !f.read {
        return Err(EBADF);
    }
    let count = count as usize;
    let n = match f.what {
        What::Module(data) => {
            let rest = data.get(f.pos..).unwrap_or(&[]);
            let n = rest.len().min(count);
            if n > 0 && proc::copy_to_user(buf, &rest[..n]).is_err() {
                return Err(EFAULT);
            }
            n
        }
        What::Ram(i) => {
            let node = &my_ram()[i];
            if node.kind == Kind::Dir {
                return Err(EISDIR);
            }
            let n = node.size.saturating_sub(f.pos).min(count);
            each_page(f.pos, n, |page, off, done, len| {
                let zeros = [0u8; 256];
                let to = buf.checked_add(done as u64).ok_or(EFAULT)?;
                if node.frames[page] != 0 {
                    let src = frame_bytes(node.frames[page], off, len)?;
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
        What::Gone => return Err(EISDIR),
    };
    f.pos += n;
    Ok(n as i64)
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
    let i = match f.what {
        What::Ram(i) if f.write => i,
        _ => return Err(EBADF),
    };
    let node = &mut my_ram()[i];
    if f.append {
        f.pos = node.size;
    }
    let n = (NODE_PAGES * PAGE as usize)
        .saturating_sub(f.pos)
        .min(count as usize);
    if n == 0 && count > 0 {
        return Err(EFBIG);
    }
    each_page(f.pos, n, |page, off, done, len| {
        if node.frames[page] == 0 {
            let frame = pmm::alloc_frame().ok_or(ENOSPC)?;
            pmm::zero_frame(frame);
            node.frames[page] = frame;
        }
        let from = buf.checked_add(done as u64).ok_or(EFAULT)?;
        let to = frame_bytes(node.frames[page], off, len)?;
        proc::copy_from_user(from, to).map_err(|_| EFAULT)
    })?;
    f.pos += n;
    node.size = node.size.max(f.pos);
    Ok(n as i64)
}

fn size_of(f: &File) -> usize {
    match f.what {
        What::Module(data) => data.len(),
        What::Ram(i) => my_ram()[i].size,
        What::Gone => 0,
    }
}

pub fn lseek(fd: u64, offset: u64, whence: u64) -> i64 {
    if fd <= 2 {
        return ESPIPE;
    }
    let f = match file(fd) {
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

/// F_GETFD, F_SETFD, F_GETFL. There is no exec, so close-on-exec has no effect.
pub fn fcntl(fd: u64, cmd: u64) -> i64 {
    let mode = if fd <= 2 {
        2
    } else {
        match file(fd) {
            Ok(f) => match (f.read, f.write) {
                (true, true) => 2,
                (_, w) => w as i64,
            },
            Err(e) => return e,
        }
    };
    match cmd {
        1 | 2 => 0,
        3 => mode,
        _ => EINVAL,
    }
}

const S_IFREG: u32 = 0o100000;
const S_IFDIR: u32 = 0o040000;
const S_IFCHR: u32 = 0o020620;

/// struct stat for x86-64 (144 bytes): st_ino at 8, st_nlink at 16, st_mode at
/// 24, st_size at 48, st_blksize at 56, st_blocks at 64.
fn put_stat(out: u64, ino: u64, mode: u32, size: u64) -> i64 {
    let mut st = [0u8; 144];
    st[8..16].copy_from_slice(&ino.to_le_bytes());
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

fn stat_ram(i: usize, out: u64) -> i64 {
    let node = &my_ram()[i];
    let mode = match node.kind {
        Kind::Dir => S_IFDIR | 0o755,
        _ => S_IFREG | 0o644,
    };
    put_stat(out, i as u64 + 1, mode, node.size as u64)
}

/// stat and lstat: the same, as there are no links.
pub fn stat(path: u64, out: u64) -> i64 {
    if let Err(e) = need(Resource::FsRead) {
        return e;
    }
    let path = match path_at(AT_FDCWD as u64, path) {
        Ok(p) => p,
        Err(e) => return e,
    };
    match find(path.bytes()) {
        Some(Target::Ram(i)) => stat_ram(i, out),
        Some(Target::Module(d)) => put_stat(out, 100, S_IFREG | 0o444, d.len() as u64),
        Some(Target::ModuleDir) => put_stat(out, 101, S_IFDIR | 0o755, 0),
        None => missing(&path),
    }
}

pub fn fstat(fd: u64, out: u64) -> i64 {
    if fd <= 2 {
        return put_stat(out, 102, S_IFCHR, 0);
    }
    match file(fd).map(|f| f.what) {
        Ok(What::Ram(i)) => stat_ram(i, out),
        Ok(What::Module(d)) => put_stat(out, 100, S_IFREG | 0o444, d.len() as u64),
        Ok(What::Gone) => put_stat(out, 103, S_IFDIR | 0o755, 0),
        Err(e) => e,
    }
}

pub fn mkdir(path: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?;
        let path = path_at(AT_FDCWD as u64, path)?;
        if find(path.bytes()).is_some() {
            return Err(EEXIST);
        }
        create(&path, Kind::Dir).map(|_| 0)
    })())
}

/// unlink, rmdir and unlinkat.
pub fn unlinkat(dirfd: u64, path: u64, flags: u64) -> i64 {
    const AT_REMOVEDIR: u64 = 0x200;
    ret((|| {
        need(Resource::FsWrite)?;
        let path = path_at(dirfd, path)?;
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
            let full = my_ram()
                .iter()
                .any(|n| n.kind != Kind::Free && is_below(n.path.bytes(), path.bytes()));
            if full {
                return Err(ENOTEMPTY);
            }
            for f in proc::current_process_mut().linux_files.iter_mut().flatten() {
                if matches!(f.what, What::Ram(j) if j == i) {
                    f.what = What::Gone;
                }
            }
        } else if is_open(i) {
            return Err(EBUSY);
        }
        my_ram()[i].remove();
        Ok(0)
    })())
}

pub fn rename(from: u64, to: u64) -> i64 {
    ret((|| {
        need(Resource::FsWrite)?;
        let from = path_at(AT_FDCWD as u64, from)?;
        let to = path_at(AT_FDCWD as u64, to)?;
        let i = match find(from.bytes()).ok_or_else(|| missing(&from))? {
            Target::Ram(i) if my_ram()[i].kind == Kind::File => i,
            Target::Ram(_) => return Err(EPERM),
            _ => return Err(EROFS),
        };
        match find(to.bytes()) {
            Some(Target::Ram(j)) if j == i => return Ok(0),
            Some(t) if is_dir(t) => return Err(EISDIR),
            Some(Target::Ram(j)) if is_open(j) => return Err(EBUSY),
            Some(Target::Ram(j)) => my_ram()[j].remove(),
            Some(_) => return Err(EROFS),
            None => match find(to.parent()) {
                Some(t) if is_dir(t) => {}
                _ => return Err(missing(&to)),
            },
        }
        my_ram()[i].path = to;
        Ok(0)
    })())
}

/// struct linux_dirent64 { u64 ino; i64 off; u16 reclen; u8 type; char name[] }
pub fn getdents64(fd: u64, buf: u64, count: u64) -> i64 {
    ret((|| {
        let f = file(fd)?;
        let dir = match f.what {
            What::Ram(i) if my_ram()[i].kind == Kind::Dir => my_ram()[i].path,
            What::Gone => return Err(ENOENT),
            _ => return Err(ENOTDIR),
        };
        // Entries 0 and 1 are "." and "..", then the nodes in table order.
        let mut done = 0u64;
        while f.pos < NODES + 2 {
            let node = f.pos.checked_sub(2).map(|i| &my_ram()[i]);
            let (name, is_dir): (&[u8], bool) = match (f.pos, node) {
                (0, _) => (b".", true),
                (_, None) => (b"..", true),
                (_, Some(n)) => {
                    if n.kind == Kind::Free || n.path.parent() != dir.bytes() {
                        f.pos += 1;
                        continue;
                    }
                    (&n.path.bytes()[dir.n + 1..], n.kind == Kind::Dir)
                }
            };
            let len = (19 + name.len() + 1).next_multiple_of(8);
            if done + len as u64 > count {
                if done == 0 {
                    return Err(EINVAL);
                }
                break;
            }
            let mut e = [0u8; 19 + PATH_MAX + 8];
            e[..8].copy_from_slice(&(f.pos as u64 + 1).to_le_bytes());
            e[8..16].copy_from_slice(&(f.pos as u64 + 1).to_le_bytes());
            e[16..18].copy_from_slice(&(len as u16).to_le_bytes());
            e[18] = if is_dir { 4 } else { 8 }; // DT_DIR, DT_REG
            e[19..19 + name.len()].copy_from_slice(name);
            let to = buf.checked_add(done).ok_or(EFAULT)?;
            proc::copy_to_user(to, &e[..len]).map_err(|_| EFAULT)?;
            done += len as u64;
            f.pos += 1;
        }
        Ok(done as i64)
    })())
}
