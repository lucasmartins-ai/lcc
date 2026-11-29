//! Exact port of `lcc.cleaning.deduplicate.deduplicate_paragraphs`.

use rustc_hash::{FxHashMap, FxHashSet};
use serde::Serialize;
use unicode_normalization::UnicodeNormalization;

use crate::cleaning::protected::extract_protected_regions;
use crate::py_compat::{is_py_space, py_rstrip, py_strip};
use crate::seq_matcher::{KeptSequence, MatcherScratch};

pub const NEAR_DUP_CHAR_BUDGET: i64 = 12_000_000;
const RATIO_WEIGHT: i64 = 4;
const PAIR_COST: i64 = 2;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct DedupMetrics {
    pub paragraphs_before: usize,
    pub paragraphs_after: usize,
    pub duplicates_removed: usize,
    pub near_duplicates_removed: usize,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct DedupResult {
    pub text: String,
    pub metrics: DedupMetrics,
    pub near_duplicate_budget_exhausted: bool,
}

/// Comparison key: Unicode NFC plus collapsed Python `\s+` -> `' '` and stripped.
fn normalize_key(paragraph: &str) -> String {
    let mut out = String::with_capacity(paragraph.len());
    let mut in_space = false;
    let mut started = false;

    if paragraph.is_ascii() {
        for b in paragraph.bytes() {
            if is_py_space(b as char) {
                if started {
                    in_space = true;
                }
            } else {
                if in_space {
                    out.push(' ');
                    in_space = false;
                }
                out.push(b as char);
                started = true;
            }
        }
    } else {
        for ch in paragraph.nfc() {
            if is_py_space(ch) {
                if started {
                    in_space = true;
                }
            } else {
                if in_space {
                    out.push(' ');
                    in_space = false;
                }
                out.push(ch);
                started = true;
            }
        }
    }
    out
}

#[inline(always)]
fn is_blank(line: &str) -> bool {
    line.bytes().all(|b| b == b' ' || b == b'\t')
}

fn split_paragraphs(text: &str) -> Vec<String> {
    let lines: Vec<&str> = text.split('\n').collect();
    let (ranges, _) = extract_protected_regions(&lines);
    let mut fence_end: FxHashMap<usize, usize> = FxHashMap::default();
    for (start, end) in ranges {
        fence_end.insert(start, end);
    }

    let mut paragraphs: Vec<String> = Vec::new();
    let mut current: Vec<&str> = Vec::new();
    let mut index = 0usize;
    let n = lines.len();

    while index < n {
        if let Some(&end) = fence_end.get(&index) {
            current.extend_from_slice(&lines[index..=end]);
            index = end + 1;
            continue;
        }
        let line = lines[index];
        if is_blank(line) {
            if !current.is_empty() {
                let joined = current.join("\n");
                let trimmed = py_rstrip(&joined);
                if !py_strip(trimmed).is_empty() {
                    paragraphs.push(trimmed.to_string());
                }
                current.clear();
            }
        } else {
            current.push(line);
        }
        index += 1;
    }
    if !current.is_empty() {
        let joined = current.join("\n");
        let trimmed = py_rstrip(&joined);
        if !py_strip(trimmed).is_empty() {
            paragraphs.push(trimmed.to_string());
        }
    }
    paragraphs
}

/// Remove duplicate paragraphs, matching `lcc.cleaning.deduplicate.deduplicate_paragraphs`
/// identically (including NFC keys, fenced code/table protection, `difflib.SequenceMatcher`
/// bounds, and `NEAR_DUP_CHAR_BUDGET`).
pub fn deduplicate_paragraphs(
    text: &str,
    remove_near_duplicates: bool,
    similarity_threshold: f64,
    min_near_dup_chars: usize,
    budget_limit: i64,
) -> DedupResult {
    let normalized_lf = if text.contains('\r') {
        text.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        text.to_string()
    };
    let paragraphs = split_paragraphs(&normalized_lf);
    let before = paragraphs.len();

    let mut seen_exact: FxHashSet<String> = FxHashSet::default();
    let mut kept: Vec<String> = Vec::with_capacity(before);
    let mut matchers: Vec<KeptSequence> = Vec::new();
    let mut scratch = MatcherScratch::new();

    let mut exact_removed = 0usize;
    let mut near_removed = 0usize;
    let mut budget = budget_limit;
    let mut exhausted = false;

    for paragraph in paragraphs {
        let key = normalize_key(&paragraph);
        if seen_exact.contains(&key) {
            exact_removed += 1;
            continue;
        }

        let mut is_near_duplicate = false;
        let key_char_len = if key.is_ascii() {
            key.len()
        } else {
            key.chars().count()
        };

        let lowered_chars: Option<(Vec<char>, bool)> = if remove_near_duplicates {
            let lowered = key.to_lowercase();
            let is_ascii = lowered.is_ascii();
            let chars: Vec<char> = lowered.chars().collect();
            Some((chars, is_ascii))
        } else {
            None
        };

        if remove_near_duplicates && !exhausted && key_char_len >= min_near_dup_chars {
            let (ref lowered, lowered_ascii) = *lowered_chars.as_ref().unwrap();
            let la = lowered.len();
            for matcher in &mut matchers {
                budget = budget.saturating_sub(PAIR_COST);
                if budget < 0 {
                    exhausted = true;
                    break;
                }
                if matcher.real_quick_ratio(la) < similarity_threshold {
                    continue;
                }
                let pair_len = la.saturating_add(matcher.len()).min(i64::MAX as usize) as i64;
                budget = budget.saturating_sub(pair_len);
                if budget < 0 {
                    exhausted = true;
                    break;
                }
                if matcher.quick_ratio(lowered, lowered_ascii, &mut scratch) < similarity_threshold {
                    continue;
                }
                budget = budget.saturating_sub(RATIO_WEIGHT.saturating_mul(pair_len));
                if budget < 0 {
                    exhausted = true;
                    break;
                }
                if matcher.ratio(lowered, &mut scratch) >= similarity_threshold {
                    is_near_duplicate = true;
                    break;
                }
            }
        }

        if is_near_duplicate {
            near_removed += 1;
            continue;
        }

        seen_exact.insert(key);
        kept.push(paragraph);
        if let Some((chars, _)) = lowered_chars {
            if chars.len() >= min_near_dup_chars {
                matchers.push(KeptSequence::new(chars));
            }
        }
    }

    let metrics = DedupMetrics {
        paragraphs_before: before,
        paragraphs_after: kept.len(),
        duplicates_removed: exact_removed,
        near_duplicates_removed: near_removed,
    };
    DedupResult {
        text: kept.join("\n\n"),
        metrics,
        near_duplicate_budget_exhausted: exhausted,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_exact_and_near_dedup() {
        let a = "The quick brown fox jumps over the lazy dog near the river bank.";
        let b = "The quick brown fox jumps over the lazy dog near the river banks.";
        let res = deduplicate_paragraphs(
            &format!("{a}\n\n{b}\n\n{a}"),
            true,
            0.95,
            40,
            NEAR_DUP_CHAR_BUDGET,
        );
        assert_eq!(res.metrics.paragraphs_before, 3);
        assert_eq!(res.metrics.paragraphs_after, 1);
        assert_eq!(res.metrics.duplicates_removed, 1);
        assert_eq!(res.metrics.near_duplicates_removed, 1);
        assert!(!res.near_duplicate_budget_exhausted);
    }

    #[test]
    fn test_nfc_nfd_exact_duplicate_keeps_first_bytes() {
        let nfc = "O relatório de exportação está pronto para revisão.";
        let nfd: String = nfc.nfd().collect();
        assert_ne!(nfc, nfd);
        let res = deduplicate_paragraphs(
            &format!("{nfd}\n\n{nfc}"),
            false,
            0.95,
            40,
            NEAR_DUP_CHAR_BUDGET,
        );
        assert_eq!(res.text, nfd);
        assert_eq!(res.metrics.duplicates_removed, 1);
    }

    #[test]
    fn test_budget_zero_exhausts() {
        let text = (0..5)
            .map(|n| format!("paragraph number {n} with enough characters to compare"))
            .collect::<Vec<_>>()
            .join("\n\n");
        let res = deduplicate_paragraphs(&text, true, 0.95, 40, 0);
        assert!(res.near_duplicate_budget_exhausted);
    }

    #[test]
    fn test_fenced_code_block_not_split() {
        let code = "```python\ndef f():\n    return 1\n\n    # same\n\ndef g():\n    return 1\n\n    # same\n```";
        let res = deduplicate_paragraphs(code, true, 0.95, 40, NEAR_DUP_CHAR_BUDGET);
        assert_eq!(res.text, code);
        assert_eq!(res.metrics.duplicates_removed, 0);
    }
}
