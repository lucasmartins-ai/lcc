//! Exact port of `lcc.cleaning.normalize._extract_protected_regions` and `placeholder_prefix`.

use std::sync::OnceLock;

use regex::Regex;

use crate::py_compat::py_strip;

const PLACEHOLDER_PREFIX: &str = "\x00__LCC_PROTECTED_BLOCK_";

fn table_delim_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^[ \t]*\|?([ \t]*:?-{1,}:?[ \t]*\|)+[ \t]*:?-{1,}:?[ \t]*\|?[ \t]*$")
            .expect("valid table delimiter regex")
    })
}

/// Match `^[ \t]{0,3}(`{3,}|~{3,})(.*)$` and return `(fence_char, fence_len)`.
#[inline]
fn match_fence_start(line: &str) -> Option<(u8, usize)> {
    let bytes = line.as_bytes();
    let mut i = 0;
    while i < bytes.len() && i < 3 && (bytes[i] == b' ' || bytes[i] == b'\t') {
        i += 1;
    }
    if i >= bytes.len() {
        return None;
    }
    let ch = bytes[i];
    if ch != b'`' && ch != b'~' {
        return None;
    }
    let start = i;
    while i < bytes.len() && bytes[i] == ch {
        i += 1;
    }
    let count = i - start;
    if count >= 3 {
        Some((ch, count))
    } else {
        None
    }
}

/// Deterministic placeholder prefix that does not occur in `text`.
pub fn placeholder_prefix(text: &str) -> String {
    let mut prefix = PLACEHOLDER_PREFIX.to_string();
    let mut salt = 0usize;
    while text.contains(prefix.as_str()) {
        salt += 1;
        prefix = format!("\x00__LCC_PROTECTED_BLOCK_{salt}_");
    }
    prefix
}

/// Identify inclusive line ranges `[start_idx, end_idx]` for fenced code blocks and Markdown tables.
pub fn extract_protected_regions(lines: &[&str]) -> (Vec<(usize, usize)>, Vec<String>) {
    let mut protected_ranges: Vec<(usize, usize)> = Vec::new();
    let n = lines.len();
    let mut i = 0usize;

    while i < n {
        if let Some((fence_byte, fence_len)) = match_fence_start(lines[i]) {
            let fence_char = fence_byte as char;
            let start_i = i;
            i += 1;
            while i < n {
                let close_line = py_strip(lines[i]);
                if close_line.len() >= fence_len
                    && close_line.bytes().all(|b| b == fence_byte)
                    && close_line.chars().all(|c| c == fence_char)
                {
                    i += 1;
                    break;
                }
                i += 1;
            }
            protected_ranges.push((start_i, i - 1));
            continue;
        }
        i += 1;
    }

    let in_code_block = |line_idx: usize| -> bool {
        protected_ranges
            .iter()
            .any(|&(start, end)| start <= line_idx && line_idx <= end)
    };

    let mut table_ranges: Vec<(usize, usize)> = Vec::new();
    let table_re = table_delim_re();
    let mut i = 0usize;
    while i < n {
        if in_code_block(i) {
            i += 1;
            continue;
        }
        let line = lines[i];
        if line.contains('|') && table_re.is_match(line) {
            let mut start_t = i;
            while start_t > 0 && !in_code_block(start_t - 1) {
                let prev_line = py_strip(lines[start_t - 1]);
                if !prev_line.is_empty() && prev_line.contains('|') {
                    start_t -= 1;
                } else {
                    break;
                }
            }
            let mut end_t = i;
            while end_t + 1 < n && !in_code_block(end_t + 1) {
                let next_line = py_strip(lines[end_t + 1]);
                if !next_line.is_empty() && next_line.contains('|') {
                    end_t += 1;
                } else {
                    break;
                }
            }
            table_ranges.push((start_t, end_t));
            i = end_t + 1;
            continue;
        }
        i += 1;
    }

    let mut all_ranges = protected_ranges;
    all_ranges.extend(table_ranges);
    all_ranges.sort_by_key(|r| r.0);

    let blocks = all_ranges
        .iter()
        .map(|&(start, end)| lines[start..=end].join("\n"))
        .collect();
    (all_ranges, blocks)
}
