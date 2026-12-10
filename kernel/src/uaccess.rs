//! User-pointer access rules behind `proc::copy_from_user` / `copy_to_user`
//! (audit item AG-NOVA AUDIT-4).
//!
//! Pure logic over `core` only: no kernel state, no globals. The kernel feeds
//! it a page-table reader; the host tests feed it a fake page table built
//! from the bit layout in the Intel SDM, not from this file. Host test:
//!
//!   rustc --edition 2021 --test kernel/src/uaccess.rs -o build/uaccess-test
//!   build/uaccess-test
//!
//! Without a native linker (Windows, no MSVC): build with
//! `--target wasm32-wasip1` and run with `node tools/wasi-run.mjs`.

/// First address above the lower canonical half (SDM Vol. 3 §4.5).
pub const USER_TOP: u64 = 0x0000_8000_0000_0000;
const PAGE: u64 = 4096;

// Paging-structure entry bits (SDM Vol. 3 §4.5, Tables 4-15 to 4-20).
const P: u64 = 1 << 0;
const RW: u64 = 1 << 1;
const US: u64 = 1 << 2;
const PS: u64 = 1 << 7;
const ADDR: u64 = 0x000F_FFFF_FFFF_F000;

/// Walk `va` from the PML4 at physical `root`, reading each 8-byte entry at a
/// physical address through `read`. Returns the physical address of `va` only
/// if the walk is present AND user-accessible AND (for `write`) writable at
/// EVERY level. SDM Vol. 3 §4.6.1: a user-mode address needs U/S=1 in every
/// paging-structure entry that controls its translation, and a write needs
/// R/W=1 in every one of them. 1 GiB (PDPTE) and 2 MiB (PDE) leaves end the
/// walk early (PS=1).
pub fn walk(read: &mut impl FnMut(u64) -> u64, root: u64, va: u64, write: bool) -> Option<u64> {
    if va >= USER_TOP {
        return None;
    }
    let need = P | US | if write { RW } else { 0 };
    let mut table = root & ADDR;
    // level 3 = PML4, 2 = PDPT, 1 = PD, 0 = PT
    for level in (0..4u32).rev() {
        let shift = 12 + 9 * level;
        let e = read(table + ((va >> shift) & 0x1FF) * 8);
        if e & need != need {
            return None;
        }
        if level == 0 || (level < 3 && e & PS != 0) {
            let mask = (1u64 << shift) - 1;
            return Some((e & ADDR & !mask) + (va & mask));
        }
        table = e & ADDR;
    }
    None
}

/// Split the user range `[va, va + len)` at page boundaries. For each piece,
/// translate its first byte with `xlate` and call `f(phys, buf_offset, n)`.
/// Returns `None` (copy refused) if the range leaves the lower half or any
/// page fails `xlate`; pieces before the failing page have already been
/// copied, as with Linux's partial copies. `len == 0` copies nothing.
pub fn for_each_chunk(
    va: u64,
    len: usize,
    mut xlate: impl FnMut(u64) -> Option<u64>,
    mut f: impl FnMut(u64, usize, usize),
) -> Option<()> {
    // Refuse an upper-half start even for len == 0 (the end check alone
    // would let va == USER_TOP, len 0 through), as the pre-AUDIT-4 code did.
    if va >= USER_TOP {
        return None;
    }
    let end = va.checked_add(len as u64).filter(|&e| e <= USER_TOP)?;
    let mut cur = va;
    while cur < end {
        let n = (PAGE - (cur & (PAGE - 1))).min(end - cur);
        let pa = xlate(cur)?;
        f(pa, (cur - va) as usize, n as usize);
        cur += n;
    }
    Some(())
}

#[cfg(test)]
mod tests {
    // Fake physical memory: a list of (physical address, 8-byte entry).
    // Entries are written from the SDM bit layout as literal numbers
    // (P=0x1, R/W=0x2, U/S=0x4, PS=0x80), not from the constants above, so a
    // wrong constant in the code under test cannot also fix the test.
    use super::*;
    use std::collections::HashMap;
    use std::vec::Vec;

    const ROOT: u64 = 0x1000;
    const PDPT: u64 = 0x2000;
    const PD: u64 = 0x3000;
    const PT: u64 = 0x4000;

    /// Map 4 KiB pages at va 0x40_0000 + i*0x1000 to phys 0x10_0000 + i*0x1000
    /// with the given leaf flags. Upper levels get `upper` flags.
    fn table(upper: u64, leaves: &[u64]) -> HashMap<u64, u64> {
        let mut m = HashMap::new();
        // va 0x40_0000: PML4 idx 0, PDPT idx 0, PD idx 2, PT idx 0..
        m.insert(ROOT, PDPT | upper);
        m.insert(PDPT, PD | upper);
        m.insert(PD + 2 * 8, PT | upper);
        for (i, &fl) in leaves.iter().enumerate() {
            m.insert(PT + i as u64 * 8, (0x10_0000 + i as u64 * 0x1000) | fl);
        }
        m
    }

    fn w(m: &HashMap<u64, u64>, va: u64, write: bool) -> Option<u64> {
        walk(&mut |pa| *m.get(&pa).unwrap_or(&0), ROOT, va, write)
    }

    fn copy(
        m: &HashMap<u64, u64>,
        va: u64,
        len: usize,
        write: bool,
    ) -> Option<Vec<(u64, usize, usize)>> {
        let mut got = Vec::new();
        for_each_chunk(
            va,
            len,
            |v| w(m, v, write),
            |pa, off, n| got.push((pa, off, n)),
        )?;
        Some(got)
    }

    #[test]
    fn user_rw_page_translates() {
        let m = table(0x7, &[0x7]);
        assert_eq!(w(&m, 0x40_0123, false), Some(0x10_0123));
        assert_eq!(w(&m, 0x40_0123, true), Some(0x10_0123));
    }

    #[test]
    fn kernel_address_refused_by_each_layer_alone() {
        // walk: an upper-half PML4 slot (index 256) whose whole path carries
        // U/S must still be refused, by the address check alone.
        let mut m = table(0x7, &[0x7]);
        m.insert(ROOT + 256 * 8, PDPT | 0x7);
        assert_eq!(w(&m, 0xFFFF_8000_0040_0000, false), None);
        // for_each_chunk: refuses upper-half ranges even with an xlate that
        // allows everything, and still allows a range ending exactly at the top.
        let any = |v: u64| Some(v);
        assert_eq!(
            for_each_chunk(0xFFFF_8000_0000_0000, 8, any, |_, _, _| {}),
            None
        );
        assert_eq!(
            for_each_chunk(0x0000_7FFF_FFFF_FFF0, 32, any, |_, _, _| {}),
            None
        );
        assert_eq!(
            for_each_chunk(0x0000_7FFF_FFFF_FFF0, 16, any, |_, _, _| {}),
            Some(())
        );
    }

    #[test]
    fn kernel_address_refused() {
        let m = table(0x7, &[0x7]);
        assert_eq!(w(&m, 0xFFFF_8000_0000_0000, false), None);
        assert_eq!(copy(&m, 0xFFFF_8000_0000_1000, 16, false), None);
        // Range that starts low but runs into the upper half.
        assert_eq!(copy(&m, 0x0000_7FFF_FFFF_FFF0, 32, false), None);
    }

    #[test]
    fn leaf_without_us_refused() {
        // Present + writable, U/S clear: a supervisor page in the low half.
        let m = table(0x7, &[0x3]);
        assert_eq!(w(&m, 0x40_0000, false), None);
        assert_eq!(copy(&m, 0x40_0000, 8, false), None);
    }

    #[test]
    fn upper_level_without_us_refused() {
        // Leaf has U/S but the PD entry above it does not (SDM §4.6.1).
        let mut m = table(0x7, &[0x7]);
        m.insert(PD + 2 * 8, PT | 0x3);
        assert_eq!(w(&m, 0x40_0000, false), None);
    }

    #[test]
    fn not_present_refused() {
        let m = table(0x7, &[0x6]);
        assert_eq!(w(&m, 0x40_0000, false), None);
    }

    #[test]
    fn write_to_read_only_refused() {
        // User, present, R/W clear.
        let m = table(0x7, &[0x5]);
        assert_eq!(w(&m, 0x40_0010, false), Some(0x10_0010));
        assert_eq!(w(&m, 0x40_0010, true), None);
        assert_eq!(copy(&m, 0x40_0010, 4, true), None);
        assert!(copy(&m, 0x40_0010, 4, false).is_some());
    }

    #[test]
    fn upper_level_read_only_refuses_write() {
        let mut m = table(0x7, &[0x7]);
        m.insert(PDPT, PD | 0x5);
        assert_eq!(w(&m, 0x40_0000, true), None);
    }

    #[test]
    fn copy_crosses_page_boundary_in_chunks() {
        // Two user pages backed by NON-adjacent frames, to show each page is
        // translated on its own.
        let mut m = table(0x7, &[0x7, 0x7]);
        m.insert(PT + 8, 0x20_0000 | 0x7);
        let got = copy(&m, 0x40_0FF0, 0x20, false).unwrap();
        assert_eq!(got, vec![(0x10_0FF0, 0, 0x10), (0x20_0000, 0x10, 0x10)]);
    }

    #[test]
    fn crossing_into_supervisor_page_refused() {
        let m = table(0x7, &[0x7, 0x3]);
        assert_eq!(copy(&m, 0x40_0FF0, 0x20, false), None);
    }

    #[test]
    fn huge_2m_user_leaf() {
        let mut m = HashMap::new();
        m.insert(ROOT, PDPT | 0x7);
        m.insert(PDPT, PD | 0x7);
        // PD idx 2 -> 2 MiB leaf at phys 0x4000_0000, PS=0x80.
        m.insert(PD + 2 * 8, 0x4000_0000 | 0x80 | 0x7);
        assert_eq!(w(&m, 0x41_2345, true), Some(0x4001_2345));
        m.insert(PD + 2 * 8, 0x4000_0000 | 0x80 | 0x3);
        assert_eq!(w(&m, 0x41_2345, false), None);
    }

    #[test]
    fn zero_length_at_or_past_user_top_refused() {
        // Even with an xlate that allows everything and nothing to copy.
        let any = |v: u64| Some(v);
        assert_eq!(
            for_each_chunk(0x0000_8000_0000_0000, 0, any, |_, _, _| {}),
            None
        );
        assert_eq!(
            for_each_chunk(0x0000_8000_0000_0001, 0, any, |_, _, _| {}),
            None
        );
        assert_eq!(
            for_each_chunk(0xFFFF_8000_0000_0000, 0, any, |_, _, _| {}),
            None
        );
        // Last lower-half byte, zero length: still allowed.
        assert_eq!(
            for_each_chunk(0x0000_7FFF_FFFF_FFFF, 0, any, |_, _, _| {}),
            Some(())
        );
    }

    #[test]
    fn zero_length_copy_ok() {
        let m = table(0x7, &[]);
        assert_eq!(copy(&m, 0x40_0000, 0, true), Some(vec![]));
        assert_eq!(copy(&m, 0, 0, false), Some(vec![]));
    }
}
