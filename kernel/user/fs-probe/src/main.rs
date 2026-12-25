//! K6-9: file calls through Rust's std. Prints what each one did. Nothing here
//! says what is right: tools/check-k6-run.py runs the same file on Linux and
//! compares the output.

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};

fn show<T: std::fmt::Debug>(what: &str, r: std::io::Result<T>) {
    match r {
        Ok(v) => println!("{what}: {v:?}"),
        Err(e) => println!("{what}: errno {:?}", e.raw_os_error()),
    }
}

/// FNV-1a, to print large contents in short.
fn hash(data: &[u8]) -> u64 {
    data.iter().fold(0xcbf29ce484222325, |h, b| (h ^ *b as u64).wrapping_mul(0x100000001b3))
}

fn names(dir: &str) -> std::io::Result<Vec<(String, bool)>> {
    let mut v = Vec::new();
    for e in fs::read_dir(dir)? {
        let e = e?;
        v.push((e.file_name().to_string_lossy().into_owned(), e.file_type()?.is_dir()));
    }
    v.sort();
    Ok(v)
}

fn len(path: &str) -> std::io::Result<(u64, bool)> {
    fs::metadata(path).map(|m| (m.len(), m.is_dir()))
}

fn main() {
    show("mkdir without parent", fs::create_dir("d/e"));
    show("mkdir all", fs::create_dir_all("d/e"));
    show("mkdir again", fs::create_dir("d"));
    show("read missing", fs::read("d/none"));

    let big: Vec<u8> = (0..300_001u32).map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8).collect();
    show("write big", fs::write("d/big", &big));
    show("big size", len("d/big"));
    show("read big", fs::read("d/big").map(|v| (v.len(), hash(&v), v == big)));
    show("write shorter", fs::write("d/big", b"short"));
    show("read shorter", fs::read_to_string("./d/../d//big"));

    show("append", OpenOptions::new().append(true).open("d/big").and_then(|mut f| f.write_all(b" and more")));
    show("read appended", fs::read_to_string("d/big"));
    show("seek", (|| {
        let mut f = OpenOptions::new().read(true).write(true).create_new(true).open("d/hole")?;
        f.seek(SeekFrom::Start(9000))?;
        f.write_all(b"end")?;
        f.seek(SeekFrom::Start(4094))?;
        f.write_all(b"cross")?;
        f.seek(SeekFrom::End(-4))?;
        let mut tail = [0u8; 8];
        let n = f.read(&mut tail)?;
        f.rewind()?;
        let mut all = Vec::new();
        f.read_to_end(&mut all)?;
        Ok((n, tail, all.len(), hash(&all)))
    })());
    show("create new again", OpenOptions::new().write(true).create_new(true).open("d/hole").map(|_| ()));
    show("read a write-only file", File::create("d/w").and_then(|mut f| f.read(&mut [0u8; 4])));
    show("write a read-only file", File::open("d/w").and_then(|mut f| f.write(b"x")));

    show("list", names("d"));
    show("file as dir", fs::write("d/big/x", b""));
    show("dir as file", fs::write("d/e", b""));
    show("list a file", names("d/big"));
    show("rmdir a file", fs::remove_dir("d/big"));
    show("unlink a dir", fs::remove_file("d/e"));
    show("rmdir full", fs::remove_dir("d"));
    show("rename over", fs::rename("d/hole", "d/big"));
    show("rename missing", fs::rename("d/hole", "d/big"));
    show("renamed size", len("d/big"));
    show("list", names("d"));
    show("remove all", fs::remove_dir_all("d"));
    show("gone", len("d"));
}
