//! Exact port of CPython's `difflib.SequenceMatcher(None, a, b, autojunk=True)`.
//!
//! Uses flat ASCII lookup arrays and generation-stamped scratch buffers for zero-allocation
//! matching in hot loops while preserving bit-for-bit parity with Python's `real_quick_ratio()`,
//! `quick_ratio()`, and `ratio()`.

use rustc_hash::FxHashMap;

#[inline(always)]
fn calculate_ratio(matches: usize, length: usize) -> f64 {
    if length != 0 {
        2.0 * (matches as f64) / (length as f64)
    } else {
        1.0
    }
}

/// Reusable scratch memory for `SequenceMatcher::ratio()` to avoid per-call allocations.
#[derive(Default)]
pub struct MatcherScratch {
    /// Generation-stamped DP buffers: `(gen, len)` per index in `b`.
    prev: Vec<(u32, usize)>,
    curr: Vec<(u32, usize)>,
    gen: u32,
    queue: Vec<(usize, usize, usize, usize)>,
    avail_unicode: FxHashMap<char, i32>,
}

impl MatcherScratch {
    pub fn new() -> Self {
        Self {
            prev: Vec::new(),
            curr: Vec::new(),
            gen: 1,
            queue: Vec::with_capacity(64),
            avail_unicode: FxHashMap::default(),
        }
    }

    #[inline]
    fn prepare(&mut self, lb: usize) {
        if self.prev.len() < lb {
            self.prev.resize(lb, (0, 0));
            self.curr.resize(lb, (0, 0));
        }
        if self.gen >= u32::MAX - 4 {
            for slot in &mut self.prev {
                slot.0 = 0;
            }
            for slot in &mut self.curr {
                slot.0 = 0;
            }
            self.gen = 1;
        }
    }

    #[inline(always)]
    fn next_gen(&mut self) -> u32 {
        if self.gen >= u32::MAX - 2 {
            for slot in &mut self.prev {
                slot.0 = 0;
            }
            for slot in &mut self.curr {
                slot.0 = 0;
            }
            self.gen = 1;
        }
        let g = self.gen;
        self.gen += 1;
        g
    }
}

/// Indexed second sequence `b` for repeated comparisons against different `a` sequences,
/// matching `SequenceMatcher(None, "", b)` with `set_seq1(a)` in `deduplicate.py`.
pub struct KeptSequence {
    b: Vec<char>,
    ascii_only: bool,
    /// `b2j` for ASCII chars 0..128 (empty vec if absent or purged as popular).
    b2j_ascii: Box<[Vec<usize>; 128]>,
    /// `b2j` for non-ASCII chars.
    b2j_unicode: FxHashMap<char, Vec<usize>>,
    /// Multiset counts of `b` (for `quick_ratio`), built lazily on first `quick_ratio` call.
    fullbcount_built: bool,
    bcount_ascii: [i32; 128],
    bcount_unicode: FxHashMap<char, i32>,
}

impl KeptSequence {
    pub fn new(b: Vec<char>) -> Self {
        let mut ascii_only = true;
        let mut b2j_ascii: Box<[Vec<usize>; 128]> = Box::new(std::array::from_fn(|_| Vec::new()));
        let mut b2j_unicode: FxHashMap<char, Vec<usize>> = FxHashMap::default();

        for (i, &ch) in b.iter().enumerate() {
            let cp = ch as u32;
            if cp < 128 {
                b2j_ascii[cp as usize].push(i);
            } else {
                ascii_only = false;
                b2j_unicode.entry(ch).or_default().push(i);
            }
        }

        // Exact CPython autojunk purge: if autojunk and len(b) >= 200, purge elements
        // with count > n // 100 + 1 from b2j.
        let n = b.len();
        if n >= 200 {
            let ntest = n / 100 + 1;
            for idxs in b2j_ascii.iter_mut() {
                if idxs.len() > ntest {
                    idxs.clear();
                }
            }
            if !b2j_unicode.is_empty() {
                b2j_unicode.retain(|_, idxs| idxs.len() <= ntest);
            }
        }

        Self {
            b,
            ascii_only,
            b2j_ascii,
            b2j_unicode,
            fullbcount_built: false,
            bcount_ascii: [0; 128],
            bcount_unicode: FxHashMap::default(),
        }
    }

    #[inline(always)]
    pub fn len(&self) -> usize {
        self.b.len()
    }

    #[inline(always)]
    pub fn real_quick_ratio(&self, la: usize) -> f64 {
        let lb = self.b.len();
        calculate_ratio(la.min(lb), la + lb)
    }

    fn ensure_fullbcount(&mut self) {
        if self.fullbcount_built {
            return;
        }
        for &ch in &self.b {
            let cp = ch as u32;
            if cp < 128 {
                self.bcount_ascii[cp as usize] += 1;
            } else {
                *self.bcount_unicode.entry(ch).or_insert(0) += 1;
            }
        }
        self.fullbcount_built = true;
    }

    pub fn quick_ratio(&mut self, a: &[char], a_ascii: bool, scratch: &mut MatcherScratch) -> f64 {
        self.ensure_fullbcount();
        let mut matches = 0usize;
        if a_ascii && self.ascii_only {
            let mut avail = self.bcount_ascii;
            for &ch in a {
                let slot = &mut avail[ch as usize];
                if *slot > 0 {
                    matches += 1;
                }
                *slot -= 1;
            }
        } else {
            let mut avail_ascii = self.bcount_ascii;
            scratch.avail_unicode.clear();
            for &ch in a {
                let cp = ch as u32;
                if cp < 128 {
                    let slot = &mut avail_ascii[cp as usize];
                    if *slot > 0 {
                        matches += 1;
                    }
                    *slot -= 1;
                } else {
                    let entry = scratch
                        .avail_unicode
                        .entry(ch)
                        .or_insert_with(|| *self.bcount_unicode.get(&ch).unwrap_or(&0));
                    if *entry > 0 {
                        matches += 1;
                    }
                    *entry -= 1;
                }
            }
        }
        calculate_ratio(matches, a.len() + self.b.len())
    }

    #[inline]
    fn b2j_slice(&self, ch: char) -> &[usize] {
        let cp = ch as u32;
        if cp < 128 {
            &self.b2j_ascii[cp as usize]
        } else {
            self.b2j_unicode.get(&ch).map_or(&[], Vec::as_slice)
        }
    }

    /// Exact port of CPython's `SequenceMatcher.find_longest_match` with `isjunk = None`.
    fn find_longest_match(
        &self,
        a: &[char],
        alo: usize,
        ahi: usize,
        blo: usize,
        bhi: usize,
        scratch: &mut MatcherScratch,
    ) -> (usize, usize, usize) {
        let b = &self.b;
        let mut besti = alo;
        let mut bestj = blo;
        let mut bestsize = 0usize;

        let mut g_prev = scratch.next_gen();
        for i in alo..ahi {
            let g_curr = scratch.next_gen();
            let idxs = self.b2j_slice(a[i]);
            if !idxs.is_empty() {
                let start = if idxs.len() > 8 && idxs[0] < blo {
                    idxs.partition_point(|&j| j < blo)
                } else {
                    0
                };
                for &j in &idxs[start..] {
                    if j < blo {
                        continue;
                    }
                    if j >= bhi {
                        break;
                    }
                    let prev_k = if j > 0 && scratch.prev[j - 1].0 == g_prev {
                        scratch.prev[j - 1].1
                    } else {
                        0
                    };
                    let k = prev_k + 1;
                    scratch.curr[j] = (g_curr, k);
                    if k > bestsize {
                        bestsize = k;
                        besti = i + 1 - k;
                        bestj = j + 1 - k;
                    }
                }
            }
            std::mem::swap(&mut scratch.prev, &mut scratch.curr);
            g_prev = g_curr;
        }

        // Extend best match by equal elements on both sides (isjunk is None -> no junk).
        while besti > alo && bestj > blo && a[besti - 1] == b[bestj - 1] {
            besti -= 1;
            bestj -= 1;
            bestsize += 1;
        }
        while besti + bestsize < ahi && bestj + bestsize < bhi && a[besti + bestsize] == b[bestj + bestsize]
        {
            bestsize += 1;
        }

        (besti, bestj, bestsize)
    }

    /// Exact port of CPython's `SequenceMatcher.ratio()`.
    pub fn ratio(&self, a: &[char], scratch: &mut MatcherScratch) -> f64 {
        let la = a.len();
        let lb = self.b.len();
        if la == 0 && lb == 0 {
            return 1.0;
        }
        if la == 0 || lb == 0 {
            return 0.0;
        }
        scratch.prepare(lb);
        scratch.queue.clear();
        scratch.queue.push((0, la, 0, lb));
        let mut total_matches = 0usize;

        while let Some((alo, ahi, blo, bhi)) = scratch.queue.pop() {
            let (i, j, k) = self.find_longest_match(a, alo, ahi, blo, bhi, scratch);
            if k != 0 {
                total_matches += k;
                if alo < i && blo < j {
                    scratch.queue.push((alo, i, blo, j));
                }
                if i + k < ahi && j + k < bhi {
                    scratch.queue.push((i + k, ahi, j + k, bhi));
                }
            }
        }
        calculate_ratio(total_matches, la + lb)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ratio_pair(a: &str, b: &str) -> (f64, f64, f64) {
        let ac: Vec<char> = a.chars().collect();
        let bc: Vec<char> = b.chars().collect();
        let mut kept = KeptSequence::new(bc);
        let mut scratch = MatcherScratch::new();
        (
            kept.real_quick_ratio(ac.len()),
            kept.quick_ratio(&ac, a.is_ascii(), &mut scratch),
            kept.ratio(&ac, &mut scratch),
        )
    }

    #[test]
    fn test_basic_ratios() {
        let (rqr, qr, r) = ratio_pair("abcd", "bcde");
        assert_eq!(rqr, 1.0);
        assert_eq!(qr, 0.75);
        assert_eq!(r, 0.75);
    }

    #[test]
    fn test_autojunk_long_strings() {
        let a = "a".repeat(250) + "xyz";
        let b = "a".repeat(250) + "xyw";
        let (_, _, r) = ratio_pair(&a, &b);
        // With autojunk, 'a' is popular (> 253//100 + 1 = 3), 'x'/'y' anchor and extend across all 'a's!
        assert!((r - (2.0 * 252.0 / 506.0)).abs() < 1e-12);
    }
}
