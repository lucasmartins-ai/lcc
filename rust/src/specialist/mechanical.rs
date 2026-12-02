//! Exact port of `lcc.relevance.compactor._score_mechanically(..., fold=False)` as called by
//! `lcc.relevance.specialist._mechanical`.

use std::sync::OnceLock;

use regex::Regex;
use rustc_hash::{FxHashMap, FxHashSet};

const STOPWORDS: &[&str] = &[
    "about", "after", "also", "and", "are", "can", "for", "from", "has", "have", "how", "into",
    "its", "our", "should", "that", "the", "their", "this", "was", "what", "when", "where",
    "which", "who", "why", "with",
];

fn is_stopword(term: &str) -> bool {
    STOPWORDS.binary_search(&term).is_ok()
}

fn quoted_speech_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r#"(?i)[\u{201c}"'][^"\u{201c}\u{201d}]{12,}[\u{201d}"']|\b(?:wrote|said|reported|stated|asked|complained|replied)\b[^.]{0,40}:"#,
        )
        .expect("quoted_speech_re")
    })
}

fn supersession_cue_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(?:revised|revision|superseded|supersedes|corrected|correction|amended|amendment|restated|restatement|down from|up from|scratch that|on second thought|changed (?:my|our) minds?|change of plans?|mudei de ideia|mudamos de ideia|pensando melhor|esquece isso|em vez de|ao inv[eé]s de)\b",
        )
        .expect("supersession_cue_re")
    })
}

/// Extract lexical terms with `fold=False` (exact match to `_WORD_RE = [A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)?`
/// over `text.lower()`, stripping `'`, len >= 3, not in `_STOPWORDS`).
fn scan_lexical_terms_unfolded<F: FnMut(&str)>(text: &str, mut visit: F) {
    let owned;
    let lowered: &str = if text.is_ascii() {
        owned = text.to_ascii_lowercase();
        &owned
    } else {
        owned = text.to_lowercase();
        &owned
    };
    let bytes = lowered.as_bytes();
    let n = bytes.len();
    let mut i = 0usize;
    while i < n {
        if bytes[i].is_ascii_alphanumeric() {
            let start = i;
            i += 1;
            while i < n && bytes[i].is_ascii_alphanumeric() {
                i += 1;
            }
            if i + 1 < n
                && (bytes[i] == b'-' || bytes[i] == b'\'')
                && bytes[i + 1].is_ascii_alphanumeric()
            {
                i += 2;
                while i < n && bytes[i].is_ascii_alphanumeric() {
                    i += 1;
                }
            }
            let term = lowered[start..i].trim_matches('\'');
            if term.len() >= 3 && !is_stopword(term) {
                visit(term);
            }
        } else {
            i += 1;
        }
    }
}

/// Exact table for `round(min(1.0, overlap / denominator), 2)` in Python (`denominator in 1..=6`).
#[inline(always)]
fn mechanical_overlap_score(overlap: usize, denominator: usize) -> f64 {
    let k = overlap.min(denominator);
    match (k, denominator) {
        (0, _) => 0.0,
        (a, b) if a == b => 1.0,
        (1, 2) => 0.5,
        (1, 3) => 0.33,
        (2, 3) => 0.67,
        (1, 4) => 0.25,
        (2, 4) => 0.5,
        (3, 4) => 0.75,
        (1, 5) => 0.2,
        (2, 5) => 0.4,
        (3, 5) => 0.6,
        (4, 5) => 0.8,
        (1, 6) => 0.17,
        (2, 6) => 0.33,
        (3, 6) => 0.5,
        (4, 6) => 0.67,
        (5, 6) => 0.83,
        _ => ((k as f64 / denominator as f64).min(1.0) * 100.0).round() / 100.0,
    }
}

/// Exact port of `specialist._mechanical(goal, texts)`.
/// Returns `(lcc_overlap, lcc_protected)` for each block.
pub fn score_mechanically_for_specialist(goal: &str, texts: &[&str]) -> Vec<(f64, bool)> {
    let n = texts.len();
    if n == 0 {
        return Vec::new();
    }

    let mut question_terms: FxHashSet<String> = FxHashSet::default();
    scan_lexical_terms_unfolded(goal, |t| {
        if !question_terms.contains(t) {
            question_terms.insert(t.to_string());
        }
    });

    if question_terms.is_empty() {
        return vec![(1.0, false); n];
    }

    let denominator = question_terms.len().min(6).max(1);
    let quoted_re = quoted_speech_re();
    let sup_re = supersession_cue_re();

    // Intern non-question terms with len >= 4 so distinctive-term closure is linear & allocation-light.
    let mut intern: FxHashMap<String, u32> = FxHashMap::default();
    let mut term_df: Vec<usize> = Vec::new();

    let mut scores: Vec<f64> = Vec::with_capacity(n);
    let mut protected: Vec<bool> = Vec::with_capacity(n);
    let mut block_cand_terms: Vec<Vec<u32>> = Vec::with_capacity(n);

    // Reusable per-block deduplication sets.
    let mut seen_q: FxHashSet<&str> = FxHashSet::default();
    let mut seen_cand: FxHashSet<u32> = FxHashSet::default();

    for &text in texts {
        seen_q.clear();
        seen_cand.clear();
        let mut cands: Vec<u32> = Vec::new();

        scan_lexical_terms_unfolded(text, |t| {
            if let Some(qt) = question_terms.get(t) {
                seen_q.insert(qt.as_str());
            } else if t.len() >= 4 {
                let id = if let Some(&existing) = intern.get(t) {
                    existing
                } else {
                    let next_id = term_df.len() as u32;
                    intern.insert(t.to_string(), next_id);
                    term_df.push(0);
                    next_id
                };
                if seen_cand.insert(id) {
                    term_df[id as usize] += 1;
                    cands.push(id);
                }
            }
        });

        let score = mechanical_overlap_score(seen_q.len(), denominator);
        let prot = quoted_re.is_match(text);
        scores.push(score);
        protected.push(prot);
        block_cand_terms.push(cands);
    }

    // Distinctive terms: 1 < df <= max(2, n // 2)
    let ceiling = (n / 2).max(2);
    let is_distinctive: Vec<bool> = term_df
        .iter()
        .map(|&df| df > 1 && df <= ceiling)
        .collect();

    // Filter each block's candidate terms down to distinctive terms only.
    for cands in &mut block_cand_terms {
        cands.retain(|&id| is_distinctive[id as usize]);
    }

    // Initial kept/seen set: score > 0.0 or protected
    let mut seen: Vec<bool> = (0..n)
        .map(|i| scores[i] > 0.0 || protected[i])
        .collect();

    // Exact 1-hop dependency closure using set-distributivity identity:
    // union_{s in frontier} (T[s] & T[b]) == (union_{s in frontier} T[s]) & T[b].
    let mut frontier_terms: FxHashSet<u32> = FxHashSet::default();
    for (i, &is_kept) in seen.iter().enumerate() {
        if is_kept {
            for &id in &block_cand_terms[i] {
                frontier_terms.insert(id);
            }
        }
    }

    let mut pulled_hop1: Vec<usize> = Vec::new();
    if !frontier_terms.is_empty() {
        for (i, cands) in block_cand_terms.iter().enumerate() {
            if seen[i] || cands.len() < 2 {
                continue;
            }
            let mut common = 0usize;
            for &id in cands {
                if frontier_terms.contains(&id) {
                    common += 1;
                    if common >= 2 {
                        pulled_hop1.push(i);
                        break;
                    }
                }
            }
        }
    }

    for &i in &pulled_hop1 {
        protected[i] = true;
        seen[i] = true;
        for &id in &block_cand_terms[i] {
            frontier_terms.insert(id);
        }
    }

    // Supersession pass: unseen block with distinctive terms, supersession cue, and >=1 term in seen.
    if !frontier_terms.is_empty() {
        for (i, cands) in block_cand_terms.iter().enumerate() {
            if seen[i] || cands.is_empty() {
                continue;
            }
            if sup_re.is_match(texts[i]) && cands.iter().any(|id| frontier_terms.contains(id)) {
                protected[i] = true;
            }
        }
    }

    scores.into_iter().zip(protected).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_stopwords_sorted() {
        for w in STOPWORDS.windows(2) {
            assert!(w[0] < w[1], "STOPWORDS must be sorted for binary_search");
        }
    }

    #[test]
    fn test_empty_question_keeps_all() {
        let res = score_mechanically_for_specialist("a to of", &["hello world", "foo bar"]);
        assert_eq!(res, vec![(1.0, false), (1.0, false)]);
    }

    #[test]
    fn test_dependency_closure_and_supersession() {
        let texts = [
            "The router budget policy controls memory limits for widgets.",
            "The alpha pipeline triggered throttle in production.",
            "The alpha pipeline failed with throttle and budget warning.",
            "Revised figure: alpha now uses 42.",
            "Unrelated filler paragraph one about weather.",
            "Unrelated filler paragraph two about cooking.",
        ];
        let res = score_mechanically_for_specialist("router budget", &texts);
        assert!(res[0].0 > 0.0);
        assert!(res[2].0 > 0.0);
        // Block 1 shares alpha + pipeline + throttle (distinctive terms) with kept block 2
        assert!(res[1].1);
        // Block 3 has supersession cue "Revised" + shared term "alpha"
        assert!(res[3].1);
        assert!(!res[4].1);
        assert!(!res[5].1);
    }
}
