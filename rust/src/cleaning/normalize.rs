//! Exact port of `lcc.cleaning.normalize.normalize_text`.

use std::collections::BTreeMap;

use rustc_hash::FxHashMap;
use serde::Serialize;

use crate::cleaning::protected::{extract_protected_regions, placeholder_prefix};
use crate::py_compat::{is_py_space, py_rstrip};

const BOM: char = '\u{feff}';

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct CleaningStep {
    pub name: String,
    pub detail: String,
    pub metrics: BTreeMap<String, usize>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct NormalizeResult {
    pub text: String,
    pub steps: Vec<CleaningStep>,
}

/// Exact equivalent of `re.compile(r"(?<=\S)[ \t]{2,}(?=\S)").sub(" ", body)`.
fn collapse_inner_runs(body: &str) -> String {
    let mut out = String::with_capacity(body.len());
    let chars: Vec<(usize, char)> = body.char_indices().collect();
    let n = chars.len();
    let mut i = 0usize;
    while i < n {
        let (byte_idx, ch) = chars[i];
        if ch == ' ' || ch == '\t' {
            let run_start = i;
            while i < n && (chars[i].1 == ' ' || chars[i].1 == '\t') {
                i += 1;
            }
            let run_len = i - run_start;
            let prev_non_ws = run_start > 0 && !is_py_space(chars[run_start - 1].1);
            let next_non_ws = i < n && !is_py_space(chars[i].1);
            if run_len >= 2 && prev_non_ws && next_non_ws {
                out.push(' ');
            } else {
                let end_byte = if i < n { chars[i].0 } else { body.len() };
                out.push_str(&body[byte_idx..end_byte]);
            }
        } else {
            out.push(ch);
            i += 1;
        }
    }
    out
}

/// Exact equivalent of `re.compile(r"\n{3,}").subn("\n\n", joined)`.
fn collapse_blank_runs(s: &str) -> (String, usize) {
    let mut out = String::with_capacity(s.len());
    let bytes = s.as_bytes();
    let mut i = 0usize;
    let mut runs = 0usize;
    let mut copy_from = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'\n' {
            let start = i;
            while i < bytes.len() && bytes[i] == b'\n' {
                i += 1;
            }
            if i - start >= 3 {
                out.push_str(&s[copy_from..start]);
                out.push_str("\n\n");
                copy_from = i;
                runs += 1;
            }
        } else {
            i += 1;
        }
    }
    out.push_str(&s[copy_from..]);
    (out, runs)
}

pub fn normalize_text(text: &str) -> NormalizeResult {
    let mut steps: Vec<CleaningStep> = Vec::new();
    let mut work = text;

    if let Some(rest) = work.strip_prefix(BOM) {
        work = rest;
        let mut m = BTreeMap::new();
        m.insert("bom".to_string(), 1);
        steps.push(CleaningStep {
            name: "strip_bom".to_string(),
            detail: "Removed a leading byte-order mark.".to_string(),
            metrics: m,
        });
    }

    let crlf = work.matches("\r\n").count();
    let cr_only = work.matches('\r').count() - crlf;
    let normalized = if crlf > 0 || cr_only > 0 {
        let mut m = BTreeMap::new();
        m.insert("crlf".to_string(), crlf);
        m.insert("cr".to_string(), cr_only);
        steps.push(CleaningStep {
            name: "normalize_line_endings".to_string(),
            detail: "Converted CR/CRLF line endings to LF.".to_string(),
            metrics: m,
        });
        work.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        work.to_string()
    };

    let raw_lines: Vec<&str> = normalized.split('\n').collect();
    let (all_ranges, blocks) = extract_protected_regions(&raw_lines);
    let prefix = placeholder_prefix(&normalized);

    let mut range_map: FxHashMap<usize, (usize, usize)> = FxHashMap::default();
    for (block_idx, &(start, end)) in all_ranges.iter().enumerate() {
        range_map.insert(start, (end, block_idx));
    }

    let mut trimmed = 0usize;
    let mut collapsed_lines = 0usize;
    let mut out_lines: Vec<String> = Vec::with_capacity(raw_lines.len());

    let mut line_idx = 0usize;
    let n = raw_lines.len();
    while line_idx < n {
        if let Some(&(end, block_idx)) = range_map.get(&line_idx) {
            out_lines.push(format!("{prefix}{block_idx}__\x00"));
            line_idx = end + 1;
            continue;
        }
        let line = raw_lines[line_idx];
        let stripped = py_rstrip(line);
        if stripped != line {
            trimmed += 1;
        }
        let lead_len = stripped
            .bytes()
            .take_while(|&b| b == b' ' || b == b'\t')
            .count();
        let lead = &stripped[..lead_len];
        let body = &stripped[lead_len..];
        let collapsed = collapse_inner_runs(body);
        if collapsed != body {
            collapsed_lines += 1;
        }
        let mut combined = String::with_capacity(lead.len() + collapsed.len());
        combined.push_str(lead);
        combined.push_str(&collapsed);
        out_lines.push(combined);
        line_idx += 1;
    }

    if trimmed > 0 {
        let mut m = BTreeMap::new();
        m.insert("lines".to_string(), trimmed);
        steps.push(CleaningStep {
            name: "strip_trailing_whitespace".to_string(),
            detail: "Removed trailing whitespace from lines.".to_string(),
            metrics: m,
        });
    }
    if collapsed_lines > 0 {
        let mut m = BTreeMap::new();
        m.insert("lines".to_string(), collapsed_lines);
        steps.push(CleaningStep {
            name: "collapse_inner_spaces".to_string(),
            detail: "Collapsed repeated interior spaces to a single space.".to_string(),
            metrics: m,
        });
    }

    let joined = out_lines.join("\n");
    let (joined, blank_runs) = collapse_blank_runs(&joined);
    if blank_runs > 0 {
        let mut m = BTreeMap::new();
        m.insert("runs".to_string(), blank_runs);
        steps.push(CleaningStep {
            name: "collapse_blank_lines".to_string(),
            detail: "Collapsed runs of blank lines to a single blank line.".to_string(),
            metrics: m,
        });
    }

    let mut result_text = joined.trim_matches('\n').to_string();
    for (block_idx, block) in blocks.iter().enumerate() {
        let ph = format!("{prefix}{block_idx}__\x00");
        result_text = result_text.replace(&ph, block);
    }

    NormalizeResult {
        text: result_text,
        steps,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_bom_crlf_and_protected_fence() {
        let raw = "\u{feff}Intro   here\r\n\r\n\r\n```python\nx   = 1\n```\r\n\r\nTail   end  ";
        let res = normalize_text(raw);
        assert_eq!(res.text, "Intro here\n\n```python\nx   = 1\n```\n\nTail end");
        let names: Vec<&str> = res.steps.iter().map(|s| s.name.as_str()).collect();
        assert!(names.contains(&"strip_bom"));
        assert!(names.contains(&"normalize_line_endings"));
        assert!(names.contains(&"collapse_inner_spaces"));
        assert!(names.contains(&"collapse_blank_lines"));
    }

    #[test]
    fn test_placeholder_collision_safe() {
        let raw = "x \x00__LCC_PROTECTED_BLOCK_0__\x00 y\n\n```\na  b\n```\n";
        let res = normalize_text(raw);
        assert_eq!(res.text, "x \x00__LCC_PROTECTED_BLOCK_0__\x00 y\n\n```\na  b\n```");
    }
}
