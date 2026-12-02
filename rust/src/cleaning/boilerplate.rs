//! Exact port of `lcc.cleaning.boilerplate.remove_common_boilerplate`.

use std::collections::BTreeMap;
use std::sync::OnceLock;

use regex::Regex;
use rustc_hash::FxHashSet;
use serde::Serialize;

use crate::cleaning::normalize::CleaningStep;
use crate::cleaning::protected::extract_protected_regions;
use crate::py_compat::py_strip;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct BoilerplateResult {
    pub text: String,
    pub actions: Vec<CleaningStep>,
}

struct DefaultPatterns {
    email_signature: Regex,
    page_marker: Regex,
    email_reply_header: Regex,
}

fn patterns() -> &'static DefaultPatterns {
    static PATS: OnceLock<DefaultPatterns> = OnceLock::new();
    PATS.get_or_init(|| DefaultPatterns {
        email_signature: Regex::new(
            r"(?i)^sent from my (iphone|ipad|ipod|android|samsung|galaxy|mobile device|mobile|blackberry|huawei|pixel)\b.*$",
        )
        .expect("email_signature regex"),
        page_marker: Regex::new(r"(?i)^page\s+\d+(\s+of\s+\d+)?$").expect("page_marker regex"),
        email_reply_header: Regex::new(r"(?i)^on .+ wrote:$").expect("email_reply_header regex"),
    })
}

/// Exact match for `^([-=_*~])\1{3,}$`.
#[inline]
fn is_decorative_rule(s: &str) -> bool {
    let bytes = s.as_bytes();
    if bytes.len() < 4 {
        return false;
    }
    let first = bytes[0];
    matches!(first, b'-' | b'=' | b'_' | b'*' | b'~') && bytes.iter().all(|&b| b == first)
}

pub fn remove_common_boilerplate(text: &str) -> BoilerplateResult {
    let pats = patterns();
    let names = [
        "email_signature",
        "page_marker",
        "email_reply_header",
        "decorative_rule",
    ];
    let mut counts = [0usize; 4];

    let lines: Vec<&str> = text.split('\n').collect();
    let (ranges, _) = extract_protected_regions(&lines);
    let mut protected: FxHashSet<usize> = FxHashSet::default();
    for (start, end) in ranges {
        for idx in start..=end {
            protected.insert(idx);
        }
    }

    let mut kept: Vec<&str> = Vec::with_capacity(lines.len());
    for (index, &line) in lines.iter().enumerate() {
        let stripped = py_strip(line);
        let mut matched: Option<usize> = None;
        if !stripped.is_empty() && !protected.contains(&index) {
            if pats.email_signature.is_match(stripped) {
                matched = Some(0);
            } else if pats.page_marker.is_match(stripped) {
                matched = Some(1);
            } else if pats.email_reply_header.is_match(stripped) {
                matched = Some(2);
            } else if is_decorative_rule(stripped) {
                matched = Some(3);
            }
        }
        if let Some(m_idx) = matched {
            counts[m_idx] += 1;
        } else {
            kept.push(line);
        }
    }

    let mut actions = Vec::new();
    for (idx, &count) in counts.iter().enumerate() {
        if count > 0 {
            let name = names[idx];
            let mut m = BTreeMap::new();
            m.insert("removed_lines".to_string(), count);
            actions.push(CleaningStep {
                name: format!("remove_boilerplate:{name}"),
                detail: format!("Removed {count} boilerplate line(s) matching '{name}'."),
                metrics: m,
            });
        }
    }

    BoilerplateResult {
        text: kept.join("\n"),
        actions,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_boilerplate_respects_fences_and_3_dash_hr() {
        let raw = "Title\n====\n---\nSent from my iPhone\nPage 2 of 5\n```\n====\nSent from my iPhone\n```\nEnd";
        let res = remove_common_boilerplate(raw);
        assert_eq!(res.text, "Title\n---\n```\n====\nSent from my iPhone\n```\nEnd");
        assert_eq!(res.actions.len(), 3);
    }
}
