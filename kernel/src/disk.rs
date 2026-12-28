//! K6-17: the pendrive, for Linux programs: its first FAT32 volume, seen
//! read-only below /disk (linuxfs.rs). Nothing here can write.
//!
//! Where the volume starts: the whole device is one (no partitions), or a
//! primary partition of an MBR (UEFI specification 5.2.1: entries of 16 bytes
//! from offset 446, first sector at +8), or a GPT partition (5.3.2 and 5.3.3:
//! header in sector 1, entries as it says, first sector at +32).

use crate::fat::{FatEntry, FatError, FatVolume};
use crate::xhci;
use core::ptr::{addr_of, addr_of_mut};

static mut VOLUME: Option<FatVolume> = None;
/// First sector of the volume on the device.
static mut START: u64 = 0;

fn read_sector(lba: u64, buf: &mut [u8; 512]) -> bool {
    xhci::read_sector_512(unsafe { START } + lba, buf)
}

fn read_sectors(lba: u64, buf: &mut [u8]) -> bool {
    let count = (buf.len() / 512) as u32;
    xhci::read_blocks(unsafe { START } + lba, count, buf).is_ok()
}

fn number(b: &[u8]) -> u64 {
    b.iter().rev().fold(0, |v, &x| v << 8 | x as u64)
}

/// Calls `f` with the first sector of everything that could be a volume, in the
/// order of the table, until it returns true.
pub fn candidates(
    read: &mut dyn FnMut(u64, &mut [u8; 512]) -> bool,
    f: &mut dyn FnMut(u64) -> bool,
) -> bool {
    let mut sector = [0u8; 512];
    if f(0) {
        return true;
    }
    if !read(0, &mut sector) || sector[510..] != [0x55, 0xAA] {
        return false;
    }
    let mut starts = [0u64; 4];
    for (start, entry) in starts.iter_mut().zip(sector[446..510].chunks(16)) {
        // Type 0xEE is the entry that stands for a whole GPT.
        if entry[4] != 0 && entry[4] != 0xEE {
            *start = number(&entry[8..12]);
        }
    }
    if starts.into_iter().any(|s| s != 0 && f(s)) {
        return true;
    }
    if !read(1, &mut sector) || !sector.starts_with(b"EFI PART") {
        return false;
    }
    let (table, count) = (number(&sector[72..80]), number(&sector[80..84]));
    let size = number(&sector[84..88]) as usize;
    if !matches!(size, 128 | 256 | 512) {
        return false;
    }
    let per_sector = 512 / size;
    // The specification asks for room for 128 entries of 128 bytes.
    for i in 0..count.min(128) as usize {
        let Some(lba) = table.checked_add((i / per_sector) as u64) else {
            return false;
        };
        if i % per_sector == 0 && !read(lba, &mut sector) {
            return false;
        }
        let entry = &sector[i % per_sector * size..][..size];
        let start = number(&entry[32..40]);
        // An entry that is not used has the type 0.
        if entry[..16] != [0; 16] && start != 0 && f(start) {
            return true;
        }
    }
    false
}

/// Look for a pendrive and its volume. Once found, it stays.
pub fn mount() {
    if volume().is_some() || crate::pci::find_device(0x0C, 0x03, 0x30).is_none() {
        return;
    }
    if !xhci::is_ready() {
        if let Err(e) = xhci::init() {
            sprintln!("disk:        no pendrive: {:?}", e);
            return;
        }
    }
    let sectors = xhci::get_total_sectors();
    if xhci::get_sector_size() != 512 {
        sprintln!(
            "disk:        sectors of {} bytes are not supported",
            xhci::get_sector_size()
        );
        return;
    }
    let found = candidates(
        &mut |lba, buf| xhci::read_sector_512(lba, buf),
        &mut |start| {
            if start >= sectors {
                return false;
            }
            unsafe { START = start };
            match FatVolume::attach_disk(read_sector, Some(read_sectors), sectors - start) {
                Ok(v) => {
                    unsafe { *addr_of_mut!(VOLUME) = Some(v) };
                    true
                }
                Err(_) => false,
            }
        },
    );
    if found {
        sprintln!(
            "disk:        FAT32 volume at sector {}, read-only as /disk",
            unsafe { START }
        );
    } else {
        sprintln!("disk:        no FAT32 volume on the pendrive");
    }
}

pub fn volume() -> Option<&'static FatVolume> {
    unsafe { (*addr_of!(VOLUME)).as_ref() }
}

/// The entry at `path`, which is relative to the volume and not empty.
pub fn lookup(path: &[u8]) -> Result<FatEntry, FatError> {
    let path = core::str::from_utf8(path).map_err(|_| FatError::NotFound)?;
    volume().ok_or(FatError::NotFound)?.lookup_path(path)
}
