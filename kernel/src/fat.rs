//! Read-only FAT32 driver (K3 slice 3).
//!
//! Parses a FAT32 volume from a borrowed byte slice and answers three
//! questions: what is in a directory (with long-file-name reconstruction),
//! how long is a file, and what are its bytes. Written from the Microsoft
//! EFI FAT32 File System Specification, EFISP01 (fatgen103.doc):
//!
//! - BPB/EBPB fields:      sec 3.1 (offsets cited per use below)
//! - FAT32 determination:  sec 3.4.1 (cluster count from data sectors; the
//!   count alone decides the type, so below 65525 a volume is FAT12/16
//!   whatever its BPB says, and attach refuses it. An earlier comment here
//!   called 65525 a "formatter heuristic"; that was wrong, decisions.md
//!   2026-10-09)
//! - FAT entries:          sec 4.2 (32-bit entries, EOC = 0x0FFFFFF8..=FF)
//! - directory entries:    sec 5 (32 bytes; attr bits; NTRes case bits are
//!   the Windows extension honoured by mdir)
//! - LFN entries:          sec 6.2/6.3 (attr 0x0F, sequence numbering with
//!   0x40 on the last fragment, checksum over the 11 short-name bytes,
//!   name words at 1-10, 14-25, 28-31, 0x0000 terminator, 0xFFFF padding)
//! - dot entries:          sec 6.4 (first two entries of a subdirectory)
//!
//! Block IO is deliberately NOT here: the volume is mounted from a byte
//! slice (the corpus rides in via the bootloader's file loader, an
//! already-trusted path - limine.conf MODULE_PATH, PROTOCOL.md "Module
//! Feature"). A block-device front-end for real pendrives is a K5 concern
//! behind the same three entry points.
//!
//! The mdir renderer imitates GNU mtools `mdir` output. Its layout is
//! copied from real mdir runs (logs cited at list_dir_mdir); an earlier
//! version written from a reading of mtools dir.c got four things wrong.
//! The real tool is the oracle in CI (scripts/check.sh stage 9).

// The corpus image reaches the kernel as a bootloader module
// (limine.conf module_path; PROTOCOL.md "Module Feature" guarantees 4 KiB
// alignment and exclusive 4 KiB chunks for every loaded file), so there is
// no incbin/linker plumbing and no block IO: fatselftest mounts the
// module's (address, size) directly with FatVolume::attach.

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FatError {
    /// 0x55AA missing, impossible BPB fields, or arithmetic overflow while
    /// deriving the geometry.
    NotFat32,
    /// A cluster number outside [2, 2 + count_of_clusters).
    ClusterOutOfRange,
    /// FAT chain walked past the step budget (loop or corrupt FAT).
    ChainLoop,
    /// A name did not fit the 255-unit LFN buffer or the output buffer.
    NameTooLong,
    /// Entry not found.
    NotFound,
    /// read_dir on something that is not a directory chain.
    NotADir,
    /// read_file on a directory.
    WrongEntryKind,
    /// Output buffer too small.
    BufferTooSmall,
    /// LFN sequence/checksum inconsistency (spec sec 6.2).
    BadLfn,
    /// The device did not deliver a sector, or the volume names one past the
    /// end of the device. Never zeros in its place.
    ReadFailed,
}

// ---------------------------------------------------------------------------
// On-disk field offsets (FAT32 spec sec 3.1 and sec 5; cited per use)
// ---------------------------------------------------------------------------

const OFF_TRAIL_SIG: usize = 510; // 0x55AA
const OFF_BYTS_PER_SEC: usize = 11; // BPB_BytsPerSec
const OFF_SEC_PER_CLUS: usize = 13; // BPB_SecPerClus
const OFF_RSVD_SEC_CNT: usize = 14; // BPB_RsvdSecCnt (u16)
const OFF_NUM_FATS: usize = 16; // BPB_NumFATs
const OFF_ROOT_ENT_CNT: usize = 17; // BPB_RootEntCnt (u16; 0 for FAT32)
const OFF_TOT_SEC_16: usize = 19; // BPB_TotSec16 (u16)
const OFF_FATSZ_16: usize = 22; // BPB_FATSz16 (u16)
const OFF_TOT_SEC_32: usize = 32; // BPB_TotSec32 (u32)
const OFF_FATSZ_32: usize = 36; // BPB_FATSz32 (u32)
const OFF_ROOT_CLUS: usize = 44; // BPB_RootClus (u32)
const DIRENT_SIZE: usize = 32;

const ATTR_HIDDEN: u8 = 0x02;
const ATTR_SYSTEM: u8 = 0x04;
const ATTR_VOLUME_ID: u8 = 0x08;
const ATTR_DIRECTORY: u8 = 0x10;
const ATTR_LONG_NAME: u8 = 0x0F;
const ATTR_MASK: u8 = 0x3F; // sec 5: upper 2 attr bits are reserved
const NT_LOWER_BASE: u8 = 0x08; // NTRes: basename lowercase (Windows ext)
const NT_LOWER_EXT: u8 = 0x10; // NTRes: extension lowercase

const EOC_MIN: u32 = 0x0FFF_FFF8; // sec 4.2: F8..FF terminates a chain
const FREE_CLUSTER: u32 = 0x0000_0000;
/// sec 4.2: an entry has 28 bits; the high 4 are reserved and ignored on reading.
const ENTRY_MASK: u32 = 0x0FFF_FFFF;
/// sec 4.2: 0x0FFFFFF7 marks a bad cluster, so no cluster has that number or a
/// higher one; the first is number 2.
const MAX_CLUSTERS: u32 = 0x0FFF_FFF7 - 2;
/// "Other Notes Relating to FAT Directories": a directory has at most 65,536
/// entries of 32 bytes.
const DIR_MAX_BYTES: usize = 65_536 * DIRENT_SIZE;

/// Long names are at most 255 UTF-16 code units (sec 6.1), which take 20
/// slots of 13 units.
const LFN_MAX_CHARS: usize = 255;
const LFN_MAX_UNITS: usize = LFN_MAX_CHARS.div_ceil(13) * 13;

#[derive(Clone)]
pub struct FatEntry {
    /// Decoded name: LFN as UTF-8, or the 8.3 name with NTRes case applied
    /// (dot inserted positionally). 255 UTF-16 units encode to at most
    /// 765 UTF-8 bytes: three for a unit, or four for a surrogate pair.
    pub name: [u8; 768],
    pub name_len: usize,
    pub attr: u8,
    /// NTRes byte of the short entry (sec 5, Windows case extension).
    pub nt_res: u8,
    /// Size in bytes; 0 for directories.
    pub size: u32,
    /// First data cluster.
    pub first_cluster: u32,
    /// DIR_WrtTime / DIR_WrtDate (sec 5: time = h<<11|m<<5|s/2,
    /// date = (y-1980)<<9|m<<5|d). The listing used to print a constant
    /// copied from the generator instead of these.
    pub wrt_time: u16,
    pub wrt_date: u16,
    /// Raw 11-byte 8.3 field (spaces included) exactly as on disk.
    pub short: [u8; 11],
    /// True when an LFN record belonged to this entry (dir.c prints the
    /// long-name suffix whenever one exists, even if it equals the short
    /// name's case fold).
    pub had_lfn: bool,
}

impl FatEntry {
    pub fn is_dir(&self) -> bool {
        self.attr & ATTR_DIRECTORY != 0
    }
    pub fn is_volume_label(&self) -> bool {
        self.attr & ATTR_VOLUME_ID != 0
    }
    /// When it was last written, in seconds since 1970. The entry has local time
    /// and no zone (sec 5): taken as UTC, as the clock is here.
    pub fn written(&self) -> u64 {
        let (d, t) = (self.wrt_date as u32, self.wrt_time as u32);
        // Day and month start at 1; an entry without a date has 0 there.
        let days =
            crate::rtc::days_from_civil(1980 + (d >> 9), (d >> 5 & 15).max(1), (d & 31).max(1));
        days as u64 * 86_400
            + (t >> 11) as u64 * 3_600
            + (t >> 5 & 63) as u64 * 60
            + (t & 31) as u64 * 2
    }
    pub fn is_hidden_or_system(&self) -> bool {
        self.attr & (ATTR_HIDDEN | ATTR_SYSTEM) != 0
    }
    pub fn name_str(&self) -> &str {
        // The decoder only ever writes ASCII or well-formed UTF-8.
        core::str::from_utf8(&self.name[..self.name_len]).unwrap_or("?")
    }

    /// The 8.3 name with the dot inserted positionally and NTRes case
    /// applied (mdir prints the raw field split at 8|3, with case per its
    /// config; the LFN suffix is the caller's business).
    fn short_display(&self) -> ([u8; 8], [u8; 3]) {
        let mut base = [0u8; 8];
        let mut ext = [0u8; 3];
        for (i, c) in self.short.iter().take(8).enumerate() {
            base[i] = if self.nt_res & NT_LOWER_BASE != 0 {
                c.to_ascii_lowercase()
            } else {
                *c
            };
        }
        for (i, c) in self.short.iter().skip(8).enumerate() {
            ext[i] = if self.nt_res & NT_LOWER_EXT != 0 {
                c.to_ascii_lowercase()
            } else {
                *c
            };
        }
        (base, ext)
    }

    /// The suffix prints whenever an LFN record exists (from a reading of
    /// mtools dir.c, not checked on this host; CI stage 9 checks it).
    fn has_lfn_suffix(&self) -> bool {
        self.had_lfn
    }
}

// ---------------------------------------------------------------------------
// Volume
// ---------------------------------------------------------------------------

struct SectorCache(core::cell::UnsafeCell<(u64, [u8; 512])>);
unsafe impl Sync for SectorCache {}

static SECTOR_CACHE: SectorCache = SectorCache(core::cell::UnsafeCell::new((u64::MAX, [0u8; 512])));

pub enum FatStorage {
    Memory {
        img: *const u8,
        len: usize,
    },
    BlockDevice {
        read_sector: fn(lba: u64, buf: &mut [u8; 512]) -> bool,
        /// Many sectors at once, where the device can.
        read_sectors: Option<fn(lba: u64, buf: &mut [u8]) -> bool>,
        total_len: usize,
    },
}

impl FatStorage {
    fn byte(&self, off: usize) -> Result<u8, FatError> {
        match self {
            FatStorage::Memory { img, len } if off < *len => Ok(unsafe { *(*img).add(off) }),
            FatStorage::BlockDevice {
                read_sector,
                total_len,
                ..
            } if off < *total_len => {
                let lba = (off / 512) as u64;
                let (cached_lba, cache_buf) = unsafe { &mut *SECTOR_CACHE.0.get() };
                if *cached_lba != lba {
                    // A failed read may leave part of the new sector there.
                    *cached_lba = u64::MAX;
                    if !read_sector(lba, cache_buf) {
                        return Err(FatError::ReadFailed);
                    }
                    *cached_lba = lba;
                }
                Ok(cache_buf[off % 512])
            }
            _ => Err(FatError::ReadFailed),
        }
    }

    /// `out.len()` bytes from `off` on. Whole sectors do not go through the
    /// cache, which keeps the FAT sector of a file that is read on and on.
    fn bytes(&self, off: usize, out: &mut [u8]) -> Result<(), FatError> {
        let FatStorage::BlockDevice {
            read_sectors: Some(read_sectors),
            total_len,
            ..
        } = self
        else {
            for (i, b) in out.iter_mut().enumerate() {
                *b = self.byte(off + i)?;
            }
            return Ok(());
        };
        let head = (off.next_multiple_of(512) - off).min(out.len());
        let whole = (out.len() - head) / 512 * 512;
        let (first, rest) = out.split_at_mut(head);
        let (middle, last) = rest.split_at_mut(whole);
        for (i, b) in first.iter_mut().enumerate() {
            *b = self.byte(off + i)?;
        }
        if whole > 0 {
            let from = off + head;
            if from + whole > *total_len || !read_sectors((from / 512) as u64, middle) {
                return Err(FatError::ReadFailed);
            }
        }
        for (i, b) in last.iter_mut().enumerate() {
            *b = self.byte(off + head + whole + i)?;
        }
        Ok(())
    }
}

/// Where in its cluster chain a file was last read: `cluster` is number `index`
/// of the chain. Cluster 0: nowhere yet.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Cursor {
    index: usize,
    cluster: u32,
}

impl Cursor {
    pub const START: Cursor = Cursor {
        index: 0,
        cluster: 0,
    };
}

pub struct FatVolume {
    storage: FatStorage,
    /// A byte could not be read since `for_each_cluster` last looked.
    read_failed: core::cell::Cell<bool>,
    bytes_per_sector: u32,
    sec_per_clus: u32,
    num_fats: u32,
    fat_sectors: u32,
    root_cluster: u32,
    /// spec sec 3.4.1: count of clusters derived from the data sectors.
    count_of_clusters: u32,
    fat_offset: usize,
    data_offset: usize,
}

impl FatVolume {
    /// Parse the BPB and derive the geometry from an in-memory buffer.
    pub fn attach(img: *const u8, img_len: usize) -> Result<FatVolume, FatError> {
        Self::attach_storage(FatStorage::Memory { img, len: img_len })
    }

    /// Parse the BPB and derive the geometry from a sector-backed block device (e.g. USB).
    pub fn attach_device(
        read_sector: fn(lba: u64, buf: &mut [u8; 512]) -> bool,
        total_sectors: u64,
    ) -> Result<FatVolume, FatError> {
        Self::attach_disk(read_sector, None, total_sectors)
    }

    /// The same, for a device that can also read many sectors at once.
    pub fn attach_disk(
        read_sector: fn(lba: u64, buf: &mut [u8; 512]) -> bool,
        read_sectors: Option<fn(lba: u64, buf: &mut [u8]) -> bool>,
        total_sectors: u64,
    ) -> Result<FatVolume, FatError> {
        unsafe {
            let (cached_lba, _) = &mut *SECTOR_CACHE.0.get();
            *cached_lba = u64::MAX;
        }
        Self::attach_storage(FatStorage::BlockDevice {
            read_sector,
            read_sectors,
            total_len: (total_sectors as usize) * 512,
        })
    }

    /// Common BPB parser and geometry derivation. Every field is checked against
    /// the spec's constraints; any impossible value is NotFat32, never a
    /// silently garbled volume.
    fn attach_storage(storage: FatStorage) -> Result<FatVolume, FatError> {
        let img_len = match &storage {
            FatStorage::Memory { len, .. } => *len,
            FatStorage::BlockDevice { total_len, .. } => *total_len,
        };
        // All fields are in the first sector, whose end is read first.
        let rd = |off: usize| -> u8 { storage.byte(off).unwrap_or(0) };
        let rd16 = |off: usize| -> u32 { rd(off) as u32 | (rd(off + 1) as u32) << 8 };
        let rd32 = |off: usize| -> u32 { rd16(off) | rd16(off + 2) << 16 };

        if img_len >= 512 {
            storage.byte(OFF_TRAIL_SIG)?;
        }
        if img_len < 512 || rd(OFF_TRAIL_SIG) != 0x55 || rd(OFF_TRAIL_SIG + 1) != 0xAA {
            return Err(FatError::NotFat32);
        }
        let bytes_per_sector = rd16(OFF_BYTS_PER_SEC);
        if bytes_per_sector != 512 {
            // The corpus declares 512; other legal sizes would change the
            // sector arithmetic the image bounds provide. Refuse loudly.
            return Err(FatError::NotFat32);
        }
        let sec_per_clus = rd(OFF_SEC_PER_CLUS) as u32;
        if sec_per_clus == 0 || !sec_per_clus.is_power_of_two() || sec_per_clus > 128 {
            return Err(FatError::NotFat32);
        }
        let reserved_sectors = rd16(OFF_RSVD_SEC_CNT);
        let num_fats = rd16(OFF_NUM_FATS);
        if reserved_sectors == 0 || num_fats == 0 || num_fats > 4 {
            return Err(FatError::NotFat32);
        }
        if rd16(OFF_ROOT_ENT_CNT) != 0 {
            // sec 3.1: BPB_RootEntCnt must be 0 for FAT32.
            return Err(FatError::NotFat32);
        }
        let tot_sec = if rd16(OFF_TOT_SEC_16) == 0 {
            rd32(OFF_TOT_SEC_32)
        } else {
            rd16(OFF_TOT_SEC_16)
        };
        let fat_sectors = if rd16(OFF_FATSZ_16) == 0 {
            rd32(OFF_FATSZ_32)
        } else {
            rd16(OFF_FATSZ_16)
        };
        let root_cluster = rd32(OFF_ROOT_CLUS);
        if tot_sec == 0 || fat_sectors == 0 || root_cluster < 2 {
            return Err(FatError::NotFat32);
        }
        // spec sec 3.4.1: cluster count from the data sectors.
        // u64: num_fats * fat_sectors can exceed u32 (4 * 0x4000_0000), and
        // the release profile has overflow-checks, so u32 math would halt.
        let meta_sectors = reserved_sectors as u64 + num_fats as u64 * fat_sectors as u64;
        let data_sectors = (tot_sec as u64)
            .checked_sub(meta_sectors)
            .ok_or(FatError::NotFat32)? as u32;
        let count_of_clusters = data_sectors / sec_per_clus;
        // sec 3.4.1: fewer than 65525 clusters is FAT12/16, not FAT32.
        if !(65525..=MAX_CLUSTERS).contains(&count_of_clusters) {
            return Err(FatError::NotFat32);
        }
        // sec 4.2: one 4-byte entry per cluster, plus FAT[0] and FAT[1].
        if fat_sectors as u64 * bytes_per_sector as u64 / 4 < count_of_clusters as u64 + 2 {
            return Err(FatError::NotFat32);
        }

        let fat_offset = reserved_sectors as usize * bytes_per_sector as usize;
        let data_offset =
            fat_offset + num_fats as usize * fat_sectors as usize * bytes_per_sector as usize;
        if data_offset >= img_len {
            return Err(FatError::NotFat32);
        }
        Ok(FatVolume {
            storage,
            read_failed: core::cell::Cell::new(false),
            bytes_per_sector,
            sec_per_clus,
            num_fats,
            fat_sectors,
            root_cluster,
            count_of_clusters,
            fat_offset,
            data_offset,
        })
    }

    pub fn count_of_clusters(&self) -> u32 {
        self.count_of_clusters
    }
    pub fn root_cluster(&self) -> u32 {
        self.root_cluster
    }

    // -- raw access ---------------------------------------------------------
    #[inline]
    fn total_len(&self) -> usize {
        match &self.storage {
            FatStorage::Memory { len, .. } => *len,
            FatStorage::BlockDevice { total_len, .. } => *total_len,
        }
    }

    /// 0 for a byte that cannot be read: `for_each_cluster`, inside which all
    /// of these are, then ends with `ReadFailed`.
    #[inline]
    fn u8_at(&self, off: usize) -> u8 {
        self.storage.byte(off).unwrap_or_else(|_| {
            self.read_failed.set(true);
            0
        })
    }
    #[inline]
    fn u16_at(&self, off: usize) -> u16 {
        (self.u8_at(off) as u16) | (self.u8_at(off + 1) as u16) << 8
    }
    #[inline]
    fn u32_at(&self, off: usize) -> u32 {
        self.u16_at(off) as u32 | (self.u16_at(off + 2) as u32) << 16
    }

    /// FAT32 entry for `cluster` (sec 4.2: 4-byte LE entries, FAT[i] at
    /// FAT offset 4*i). Out-of-range clusters read as 0x0FFFFFFF, which the
    /// chain walk reports as an error.
    fn fat_entry(&self, cluster: u32) -> u32 {
        if cluster < 2 || cluster >= self.count_of_clusters + 2 {
            return 0x0FFF_FFFF;
        }
        self.u32_at(self.fat_offset + cluster as usize * 4) & ENTRY_MASK
    }

    /// Byte offset of `cluster`'s first byte in the image.
    fn cluster_offset(&self, cluster: u32) -> Result<usize, FatError> {
        if cluster < 2 || cluster >= self.count_of_clusters + 2 {
            return Err(FatError::ClusterOutOfRange);
        }
        let off = self.data_offset
            + (cluster - 2) as usize * self.sec_per_clus as usize * self.bytes_per_sector as usize;
        if off >= self.total_len() {
            return Err(FatError::ClusterOutOfRange);
        }
        Ok(off)
    }

    pub fn cluster_bytes(&self) -> usize {
        self.sec_per_clus as usize * self.bytes_per_sector as usize
    }

    /// `r`, or `ReadFailed` if a byte it was made from could not be read.
    fn checked<T>(&self, r: Result<T, FatError>) -> Result<T, FatError> {
        if self.read_failed.take() {
            return Err(FatError::ReadFailed);
        }
        r
    }

    /// Walk a FAT chain, calling `f` with the byte offset of each cluster.
    /// At most `bytes` of it are walked, rounded up to clusters: a loop or
    /// runaway chain is `ChainLoop`, never a hang.
    /// `f` returns `Ok(true)` to stop the whole walk. (A plain early return
    /// inside `f` only ended one cluster: read_dir then resumed in the next
    /// cluster, mid LFN run, and failed with BadLfn. It showed once the
    /// corpus root spanned 4 clusters, R2 2026-10-09.)
    fn for_each_cluster(
        &self,
        first: u32,
        bytes: usize,
        mut f: impl FnMut(usize, u32) -> Result<bool, FatError>,
    ) -> Result<(), FatError> {
        self.read_failed.set(false);
        let mut c = first;
        for _ in 0..bytes.div_ceil(self.cluster_bytes()) {
            if c < 2 || c >= self.count_of_clusters + 2 {
                return Err(FatError::ClusterOutOfRange);
            }
            let off = self.cluster_offset(c)?;
            if self.checked(f(off, c))? {
                return Ok(());
            }
            let next = self.checked(Ok(self.fat_entry(c)))?;
            if next >= EOC_MIN {
                return Ok(());
            }
            if next == FREE_CLUSTER {
                return Err(FatError::ChainLoop);
            }
            c = next;
        }
        Err(FatError::ChainLoop)
    }

    /// Read a whole file (bounded by its directory size field, sec 5). The
    /// on-disk chain must cover ceil(size / cluster) clusters, so a short
    /// chain is `ChainLoop`, not a silent truncation.
    pub fn read_file(&self, e: &FatEntry, out: &mut [u8]) -> Result<usize, FatError> {
        if e.is_dir() {
            return Err(FatError::WrongEntryKind);
        }
        let size = e.size as usize;
        if size > out.len() {
            return Err(FatError::BufferTooSmall);
        }
        if size == 0 {
            return Ok(0); // sec 5: an empty file has no cluster
        }
        let cb = self.cluster_bytes();
        let mut written = 0usize;
        self.for_each_cluster(e.first_cluster, size, |off, _| {
            let take = core::cmp::min(cb, size - written);
            for i in 0..take {
                out[written + i] = self.u8_at(off + i);
            }
            written += take;
            Ok(written == size)
        })?;
        if written < size {
            return Err(FatError::ChainLoop);
        }
        Ok(written)
    }

    /// Read file content starting at `offset` up to `out.len()` bytes.
    pub fn read_file_offset(
        &self,
        first_cluster: u32,
        size: u32,
        is_dir: bool,
        offset: usize,
        out: &mut [u8],
    ) -> Result<usize, FatError> {
        if is_dir {
            return Err(FatError::WrongEntryKind);
        }
        let size = size as usize;
        if offset >= size {
            return Ok(0);
        }
        let cb = self.cluster_bytes();
        let to_read = core::cmp::min(out.len(), size - offset);
        let mut read_bytes = 0usize;
        let mut file_pos = 0usize;
        self.for_each_cluster(first_cluster, size, |off, _| {
            let clus_start = file_pos;
            let clus_end = file_pos + cb;
            let target_start = offset + read_bytes;
            let target_end = offset + to_read;
            if target_start < clus_end && target_end > clus_start {
                let s = core::cmp::max(target_start, clus_start);
                let end = core::cmp::min(target_end, clus_end);
                let chunk_len = end - s;
                let clus_off = s - clus_start;
                for i in 0..chunk_len {
                    out[read_bytes + i] = self.u8_at(off + clus_off + i);
                }
                read_bytes += chunk_len;
            }
            file_pos += cb;
            Ok(read_bytes >= to_read)
        })?;
        if read_bytes < to_read {
            return Err(FatError::ChainLoop); // not an early end of the file
        }
        Ok(read_bytes)
    }

    /// The cluster after `c` in its chain. The end is `ChainLoop`: who asks has
    /// not come to the end of the file yet. One outside the volume is refused
    /// here, as `read_run` does not look at each cluster of a run again.
    fn next_cluster(&self, c: u32) -> Result<u32, FatError> {
        let next = self.checked(Ok(self.fat_entry(c)))?;
        if next >= EOC_MIN || next == FREE_CLUSTER {
            return Err(FatError::ChainLoop);
        }
        self.cluster_offset(next)?;
        Ok(next)
    }

    /// Like `read_file_offset`, for reading a large file piece by piece: `at`
    /// remembers the place in the chain, which is not walked from its start
    /// again, and clusters next to each other are read at once. Fewer bytes than
    /// asked for before the end of the file: the rest cannot be read.
    pub fn read_on(
        &self,
        first_cluster: u32,
        size: u32,
        at: &mut Cursor,
        offset: usize,
        out: &mut [u8],
    ) -> Result<usize, FatError> {
        let (size, cb) = (size as usize, self.cluster_bytes());
        if size.div_ceil(cb) > self.count_of_clusters as usize {
            return Err(FatError::ChainLoop); // longer than the volume
        }
        let want = out.len().min(size.saturating_sub(offset));
        self.read_failed.set(false);
        let mut done = 0;
        while done < want {
            match self.read_run(first_cluster, at, offset + done, &mut out[done..want]) {
                Ok(n) => done += n,
                Err(e) if done == 0 => return Err(e),
                Err(_) => break, // the next call says what is wrong
            }
        }
        Ok(done)
    }

    /// The part of `read_on` that lies in clusters next to each other. `out` is
    /// not empty and does not go past the end of the file.
    fn read_run(
        &self,
        first_cluster: u32,
        at: &mut Cursor,
        offset: usize,
        out: &mut [u8],
    ) -> Result<usize, FatError> {
        let cb = self.cluster_bytes();
        let (index, inside) = (offset / cb, offset % cb);
        if at.cluster == 0 || at.index > index {
            *at = Cursor {
                index: 0,
                cluster: first_cluster,
            };
        }
        while at.index < index {
            at.cluster = self.next_cluster(at.cluster)?;
            at.index += 1;
        }
        let from = self.cluster_offset(at.cluster)? + inside;
        let mut n = (cb - inside).min(out.len());
        while n < out.len() && self.next_cluster(at.cluster) == Ok(at.cluster + 1) {
            at.cluster += 1;
            at.index += 1;
            n = (n + cb).min(out.len());
        }
        self.storage.bytes(from, &mut out[..n])?;
        Ok(n)
    }

    /// Read file content starting at `offset` up to `out.len()` bytes.
    pub fn read_file_at(
        &self,
        e: &FatEntry,
        offset: usize,
        out: &mut [u8],
    ) -> Result<usize, FatError> {
        self.read_file_offset(e.first_cluster, e.size, e.is_dir(), offset, out)
    }

    /// Iterate the entries of the directory starting at `cluster` (the root
    /// directory: pass `root_cluster()`). LFN fragments are reassembled per
    /// sec 6.2/6.3; deleted (0xE5) and end (0x00) slots never surface.
    /// `f` returns true to stop early.
    pub fn read_dir(
        &self,
        cluster: u32,
        f: &mut dyn FnMut(&FatEntry) -> bool,
    ) -> Result<(), FatError> {
        self.read_dir_from(cluster, &mut { Cursor::START }, 0, &mut |e, _| f(e))
    }

    /// The same from slot number `start` on, a slot being 32 bytes. `f` is also
    /// given the number of the slot after the entry, which is where to go on;
    /// `at` remembers where in the chain that is.
    pub fn read_dir_from(
        &self,
        cluster: u32,
        at: &mut Cursor,
        start: usize,
        f: &mut dyn FnMut(&FatEntry, usize) -> bool,
    ) -> Result<(), FatError> {
        let slots = self.cluster_bytes() / DIRENT_SIZE;
        if at.cluster == 0 || at.index * slots > start {
            *at = Cursor { index: 0, cluster };
        }
        let (from, mut index) = (at.cluster, at.index);
        let rest = DIR_MAX_BYTES.saturating_sub(index * self.cluster_bytes());

        let mut lfn_units = [0u16; LFN_MAX_UNITS];
        let mut lfn_have = 0usize; // units assembled so far
        let mut lfn_seq_expected = 0u8;
        let mut lfn_checksum = 0u8;

        self.for_each_cluster(from, rest, |base, cluster| {
            *at = Cursor { index, cluster };
            let first_slot = index * slots;
            index += 1;
            for slot in start.saturating_sub(first_slot).min(slots)..slots {
                let off = base + slot * DIRENT_SIZE;
                let first = self.u8_at(off);
                if first == 0x00 {
                    // sec 5: first byte 0x00 = no further entries.
                    return Ok(true);
                }
                if first == 0xE5 {
                    // Deleted: skip, and drop any LFN run (its short entry
                    // is gone; a dangling run is not evidence).
                    lfn_have = 0;
                    continue;
                }
                let attr = self.u8_at(off + 11);
                if attr & ATTR_MASK == ATTR_LONG_NAME {
                    // sec 6.3: byte 0 is the sequence number; bit 0x40
                    // marks the LAST fragment, which comes first on disk.
                    let seq = first;
                    let chk = self.u8_at(off + 13);
                    if seq & 0x1F == 0 {
                        // Sequence numbers start at 1 (sec 6.2); 0 would
                        // underflow `ub` below.
                        return Err(FatError::BadLfn);
                    }
                    if seq & 0x40 != 0 {
                        lfn_checksum = chk;
                        lfn_seq_expected = seq & 0x1F;
                        lfn_have = lfn_seq_expected as usize * 13;
                        if lfn_have > LFN_MAX_UNITS {
                            return Err(FatError::NameTooLong);
                        }
                    } else if lfn_have == 0
                        || chk != lfn_checksum
                        || (seq & 0x1F) != lfn_seq_expected - 1
                    {
                        // Continuation must be the next lower sequence with
                        // the same checksum (sec 6.2 ordering rule).
                        return Err(FatError::BadLfn);
                    } else {
                        lfn_seq_expected = seq & 0x1F;
                    }
                    // Name words (sec 6.3): 5 units @ byte 1, 6 units @
                    // byte 14, 2 units @ byte 28 - 13 units per slot. The
                    // windows are 10/12/4 BYTES wide; the first draft of
                    // this loop read 10/12/4 UNITS and swept the attr/
                    // checksum bytes into the name (caught by the corpus
                    // selftest: every LFN decoded interleaved garbage).
                    let ub = (seq & 0x1F) as usize - 1;
                    let ub = ub * 13;
                    for k in 0..5u16 {
                        lfn_units[ub + k as usize] = self.u16_at(off + 1 + k as usize * 2);
                    }
                    for k in 0..6u16 {
                        lfn_units[ub + 5 + k as usize] = self.u16_at(off + 14 + k as usize * 2);
                    }
                    for k in 0..2u16 {
                        lfn_units[ub + 11 + k as usize] = self.u16_at(off + 28 + k as usize * 2);
                    }
                    continue;
                }
                // Short entry (sec 5).
                let mut e = FatEntry {
                    name: [0; 768],
                    name_len: 0,
                    attr,
                    nt_res: self.u8_at(off + 12),
                    size: self.u32_at(off + 28),
                    first_cluster: (self.u16_at(off + 20) as u32) << 16
                        | self.u16_at(off + 26) as u32,
                    wrt_time: self.u16_at(off + 22),
                    wrt_date: self.u16_at(off + 24),
                    short: [0; 11],
                    had_lfn: false,
                };
                for (i, slotb) in e.short.iter_mut().enumerate() {
                    *slotb = self.u8_at(off + i);
                }
                if attr & ATTR_VOLUME_ID != 0 {
                    // Volume label: 11 raw bytes, no LFN (sec 5).
                    e.name[..11].copy_from_slice(&e.short);
                    e.name_len = 11;
                } else if lfn_have > 0 && lfn_checksum == short_name_checksum(&e.short) {
                    // (This compared against the short entry's own byte 13,
                    // DIR_CrtTimeTenth, which is 0 in the corpus; so did
                    // the misplaced LFN checksum byte. fsck.fat caught it,
                    // CI 37941316726.)
                    // Assemble the LFN: units up to the 0x0000 terminator
                    // (sec 6.2), encoded as UTF-8. Half a surrogate pair is
                    // no character: BadLfn.
                    let units = &lfn_units[..lfn_have];
                    let len = units.iter().position(|u| matches!(u, 0x0000 | 0xFFFF));
                    let units = &units[..len.unwrap_or(lfn_have)];
                    if units.len() > LFN_MAX_CHARS {
                        return Err(FatError::NameTooLong);
                    }
                    let mut w = 0usize;
                    for c in char::decode_utf16(units.iter().copied()) {
                        let c = c.map_err(|_| FatError::BadLfn)?;
                        w += c.encode_utf8(&mut e.name[w..]).len();
                    }
                    e.name_len = w;
                    e.had_lfn = true;
                } else {
                    // Plain 8.3 with NTRes case (mdir honours the bits; no
                    // dot inserted - the renderer splits the raw field).
                    let mut w = 0usize;
                    for i in 0..8 {
                        let c = e.short[i];
                        if c == b' ' {
                            break;
                        }
                        e.name[w] = if e.nt_res & NT_LOWER_BASE != 0 {
                            c.to_ascii_lowercase()
                        } else {
                            c
                        };
                        w += 1;
                    }
                    for i in 8..11 {
                        let c = e.short[i];
                        if c == b' ' {
                            break;
                        }
                        if i == 8 {
                            // first extension char: insert the dot
                            e.name[w] = b'.';
                            w += 1;
                        }
                        e.name[w] = if e.nt_res & NT_LOWER_EXT != 0 {
                            c.to_ascii_lowercase()
                        } else {
                            c
                        };
                        w += 1;
                    }
                    e.name_len = w;
                }
                lfn_have = 0;
                if f(&e, first_slot + slot + 1) {
                    return Ok(true);
                }
            }
            Ok(false)
        })
    }

    /// Find a directory entry by exact or case-insensitive (decoded) name in `cluster`.
    pub fn lookup(&self, cluster: u32, name: &str) -> Result<FatEntry, FatError> {
        let mut found = None;
        self.read_dir(cluster, &mut |e| {
            // The volume label is not a file (sec 5).
            if !e.is_volume_label() && e.name_str().eq_ignore_ascii_case(name) {
                found = Some(e.clone());
                true
            } else {
                false
            }
        })?;
        found.ok_or(FatError::NotFound)
    }

    /// Lookup an entry by path (e.g. "SIMPLE.TXT", "/SIMPLE.TXT", or "projects/notes.txt").
    pub fn lookup_path(&self, path: &str) -> Result<FatEntry, FatError> {
        let trimmed = path.trim_matches('/');
        if trimmed.is_empty() {
            return Err(FatError::NotFound);
        }
        let mut cur_cluster = self.root_cluster();
        let mut comps = trimmed.split('/').filter(|s| !s.is_empty() && *s != ".");
        let mut cur_entry = None;
        while let Some(comp) = comps.next() {
            let entry = self.lookup(cur_cluster, comp)?;
            if entry.is_dir() {
                // sec 6.4: 0 in ".." means the root directory.
                cur_cluster = match entry.first_cluster {
                    0 if comp == ".." => self.root_cluster(),
                    c => c,
                };
            } else if comps.clone().next().is_some() {
                return Err(FatError::NotADir);
            }
            cur_entry = Some(entry);
        }
        cur_entry.ok_or(FatError::NotFound)
    }

    // -- mdir-format listing ------------------------------------------------
    //
    // Layout copied from real mdir output, not from a reading of dir.c
    // (that reading was wrong in four places): docs/logs/
    // ci-37941316726-stage9.log and ci1-run-36001422533-green-stage7-8.log.
    // Per line:
    //   base8 " " ext3 " " ("<DIR>    " | " " %8d) " " yyyy-mm-dd "  "
    //   %2d:%02d " " [" " longname]
    // "." and ".." are listed and counted. Summary:
    //   "      " %3d " file" ('s' | ' ') "       " dotted_num(13) " bytes"
    // `BufferTooSmall` when the listing does not fit in `out`.
    pub fn list_dir_mdir(&self, cluster: u32, out: &mut [u8]) -> Result<usize, FatError> {
        let mut w = 0usize;
        let mut files = 0u32;
        let mut bytes_total = 0u64;
        // The longest line without a long name: 8 + 1 + 3 + 1, a size of up to
        // 1 + 10, 1, a date of 10, 2, a time of 6, and 1 + 1 (long name, '\n').
        const ROW_MAX: usize = 45;
        // 6 + a count of up to 10 + 6 + 7, 20 digits in groups with 6 spaces,
        // and 7.
        const SUMMARY_MAX: usize = 62;
        let mut fits = true;
        self.read_dir(cluster, &mut |e| {
            // Volume labels appear only in the "Volume in drive" header
            // (dir.c print_volume_label), never as file rows.
            if e.is_volume_label() {
                return false;
            }
            // dir.c list_file: "if(!all && (entry->dir.attr & 0x6)) return 0;"
            if e.is_hidden_or_system() {
                return false;
            }
            if out.len() - w < ROW_MAX + e.name_len {
                fits = false;
                return true;
            }
            files += 1;
            let (base, ext) = e.short_display();
            for &c in base.iter() {
                out[w] = c;
                w += 1;
            }
            out[w] = b' ';
            w += 1;
            for &c in ext.iter() {
                out[w] = c;
                w += 1;
            }
            out[w] = b' ';
            w += 1;
            if e.is_dir() {
                // Real mdir: "<DIR>" plus 4 spaces, as wide as " %8d".
                out[w..w + 9].copy_from_slice(b"<DIR>    ");
                w += 9;
            } else {
                // " %8d": SPACE-padded 8-wide field (sizes of 10^8 and
                // beyond print at full width, overflowing the column).
                out[w] = b' ';
                w += 1;
                let mut num = [0u8; 12];
                let mut len = 0usize;
                let mut v = e.size;
                loop {
                    num[len] = b'0' + (v % 10) as u8;
                    v /= 10;
                    len += 1;
                    if v == 0 {
                        break;
                    }
                }
                num[..len].reverse();
                if len < 8 {
                    for _ in 0..8 - len {
                        out[w] = b' ';
                        w += 1;
                    }
                }
                out[w..w + len].copy_from_slice(&num[..len]);
                w += len;
                bytes_total += e.size as u64;
            }
            out[w] = b' ';
            w += 1;
            w = write_date(out, w, e.wrt_date);
            // Two spaces between date and time in real mdir.
            out[w..w + 2].copy_from_slice(b"  ");
            w += 2;
            w = write_time(out, w, e.wrt_time);
            if e.has_lfn_suffix() {
                out[w] = b' ';
                w += 1;
                for &c in &e.name[..e.name_len] {
                    out[w] = c;
                    w += 1;
                }
            }
            out[w] = b'\n';
            w += 1;
            false
        })?;
        if !fits || out.len() - w < SUMMARY_MAX {
            return Err(FatError::BufferTooSmall);
        }
        // Summary, as real mdir prints it: 6 spaces, %3d (SPACE-padded),
        // " file" + 's' or ' ', 7 spaces, dotted_num width 13, " bytes".
        out[w..w + 6].copy_from_slice(b"      ");
        w += 6;
        let mut num = [b' '; 10];
        let mut at = num.len();
        let mut v = files;
        while v > 0 || at == num.len() {
            at -= 1;
            num[at] = b'0' + (v % 10) as u8;
            v /= 10;
        }
        let num = &num[at.min(num.len() - 3)..];
        out[w..w + num.len()].copy_from_slice(num);
        w += num.len();
        out[w..w + 5].copy_from_slice(b" file");
        w += 5;
        out[w] = if files == 1 { b' ' } else { b's' };
        w += 1;
        out[w..w + 7].copy_from_slice(b"       ");
        w += 7;
        w = write_dotted_num(out, w, bytes_total, 13);
        out[w] = b' ';
        w += 1;
        out[w..w + 6].copy_from_slice(b"bytes\n");
        w += 6;
        Ok(w)
    }
}

/// Spec sec 6.2 ChkSum: Sum = ((Sum & 1) ? 0x80 : 0) + (Sum >> 1) + byte,
/// over the 11 short-name bytes; i.e. rotate right by one, then add.
fn short_name_checksum(short: &[u8; 11]) -> u8 {
    short
        .iter()
        .fold(0u8, |s, &b| s.rotate_right(1).wrapping_add(b))
}

/// mtools print_date with the default "yyyy-mm-dd" format string.
fn write_date(out: &mut [u8], w: usize, dos_date: u16) -> usize {
    let year = 1980 + (dos_date >> 9);
    let month = (dos_date >> 5) & 0x0F;
    let day = dos_date & 0x1F;
    out[w] = b'0' + (year / 1000) as u8;
    out[w + 1] = b'0' + (year / 100 % 10) as u8;
    out[w + 2] = b'0' + (year / 10 % 10) as u8;
    out[w + 3] = b'0' + (year % 10) as u8;
    out[w + 4] = b'-';
    out[w + 5] = b'0' + (month / 10) as u8;
    out[w + 6] = b'0' + (month % 10) as u8;
    out[w + 7] = b'-';
    out[w + 8] = b'0' + (day / 10) as u8;
    out[w + 9] = b'0' + (day % 10) as u8;
    w + 10
}
/// mtools print_time with the 24-hour clock: "%2d:%02d%c" where the last
/// %c is am_pm, which is ' ' (a SPACE) in 24-hour mode (dir.c print_time:
/// "else am_pm = ' '"). So every listing line ends "HH:MM " with a
/// trailing space, and an LFN suffix adds a second: "12:34  name".
fn write_time(out: &mut [u8], w: usize, dos_time: u16) -> usize {
    let hour = dos_time >> 11;
    let minute = (dos_time >> 5) & 0x3F;
    out[w] = if hour >= 10 {
        b'0' + (hour / 10) as u8
    } else {
        b' '
    };
    out[w + 1] = b'0' + (hour % 10) as u8;
    out[w + 2] = b':';
    out[w + 3] = b'0' + (minute / 10) as u8;
    out[w + 4] = b'0' + (minute % 10) as u8;
    out[w + 5] = b' '; // am_pm in 24-hour mode
    w + 6
}

/// Port of mtools dotted_num(bytes, width): a right-aligned field of
/// `width` chars, thousands groups separated by spaces, leading zeros
/// blanked. (dir.c: groups of three digits shifted right, separator ' ' -
/// "they please both Americans and Europeans".)
fn write_dotted_num(out: &mut [u8], mut w: usize, value: u64, width: usize) -> usize {
    // Render without separators first, then insert one space per group.
    let mut digits = [0u8; 20];
    let mut n = value;
    let mut len = 0usize;
    loop {
        digits[len] = b'0' + (n % 10) as u8;
        n /= 10;
        len += 1;
        if n == 0 {
            break;
        }
    }
    digits[..len].reverse();
    // Groups of three from the right; separators between groups.
    let groups = len.div_ceil(3);
    let sep_total = groups.saturating_sub(1);
    let total = len + sep_total;
    if total < width {
        for _ in 0..width - total {
            out[w] = b' ';
            w += 1;
        }
    }
    for (i, d) in digits[..len].iter().enumerate() {
        out[w] = *d;
        w += 1;
        let from_right = len - i - 1;
        if from_right > 0 && from_right.is_multiple_of(3) {
            out[w] = b' ';
            w += 1;
        }
    }
    w
}

/// Attach and return the active FAT32 volume from bootloader modules, if present.
pub fn get_active_fat_volume() -> Option<FatVolume> {
    if let Some(m) = crate::limine::first_module_matching("fat32-corpus.img") {
        if m.address != 0 && m.size > 0 && m.size <= 64 << 20 {
            if let Ok(v) = FatVolume::attach(m.address as *const u8, m.size as usize) {
                return Some(v);
            }
        }
    }
    if let Some(m) = crate::limine::first_module_matching("fat32") {
        if m.address != 0 && m.size > 0 && m.size <= 64 << 20 {
            if let Ok(v) = FatVolume::attach(m.address as *const u8, m.size as usize) {
                return Some(v);
            }
        }
    }
    None
}
