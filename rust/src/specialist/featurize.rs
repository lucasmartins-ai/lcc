//! Exact port of `lcc.relevance.specialist.featurize` (50 float32 features per block).

use std::sync::OnceLock;

use regex::Regex;
use rustc_hash::{FxHashMap, FxHashSet};
use serde::{Deserialize, Serialize};

use crate::py_compat::{blake2b_8, py_splitlines, py_strip};
use crate::specialist::mechanical::score_mechanically_for_specialist;

pub const N_FEATURES: usize = 50;

pub const COL_POS: usize = 0;
pub const COL_FROM_END_LOG: usize = 1;
pub const COL_TOK_AFTER_FRAC: usize = 2;
pub const COL_MSG_FROM_END_LOG: usize = 3;
pub const COL_MSG_POS: usize = 4;
pub const COL_LOG_CHARS: usize = 5;
pub const COL_N_LINES_LOG: usize = 6;
pub const COL_KIND_USER_TEXT: usize = 7;
pub const COL_KIND_ASST_TEXT: usize = 8;
pub const COL_KIND_ASST_TOOL_USE: usize = 9;
pub const COL_KIND_USER_TOOL_RESULT: usize = 10;
pub const COL_KIND_UNKNOWN: usize = 11;
pub const COL_TOOL_READ: usize = 12;
pub const COL_TOOL_EDIT: usize = 13;
pub const COL_TOOL_SHELL: usize = 14;
pub const COL_TOOL_SEARCH: usize = 15;
pub const COL_TOOL_WEB: usize = 16;
pub const COL_TOOL_AGENT: usize = 17;
pub const COL_TOOL_PLAN: usize = 18;
pub const COL_TOOL_SKILL: usize = 19;
pub const COL_TOOL_MCP: usize = 20;
pub const COL_TOOL_OTHER: usize = 21;
pub const COL_HAS_HEADER: usize = 22;
pub const COL_IS_ERROR: usize = 23;
pub const COL_IS_GIT: usize = 24;
pub const COL_CODE_FRAC: usize = 25;
pub const COL_BM25_GOAL: usize = 26;
pub const COL_BM25_GOAL_RANK: usize = 27;
pub const COL_BM25_RECENT: usize = 28;
pub const COL_BM25_RECENT_RANK: usize = 29;
pub const COL_KEYS_LOG: usize = 30;
pub const COL_GOAL_HITS: usize = 31;
pub const COL_RECENT_HITS: usize = 32;
pub const COL_LATER_REF: usize = 33;
pub const COL_LATER_REF_FRAC: usize = 34;
pub const COL_LATER_ASST_REF: usize = 35;
pub const COL_LATEST_HOLDER: usize = 36;
pub const COL_UNIQUE_KEYS: usize = 37;
pub const COL_SUPERSEDED_PATH: usize = 38;
pub const COL_DUP_LATER: usize = 39;
pub const COL_DUP_EARLIER: usize = 40;
pub const COL_SAME_KIND_AFTER_LOG: usize = 41;
pub const COL_TURNS_AFTER_LOG: usize = 42;
pub const COL_GOAL_CHARS_LOG: usize = 43;
pub const COL_GOAL_KEYS: usize = 44;
pub const COL_GOAL_QUESTION: usize = 45;
pub const COL_N_BLOCKS_LOG: usize = 46;
pub const COL_GOAL_BM25_MAX_LOG: usize = 47;
pub const COL_LCC_OVERLAP: usize = 48;
pub const COL_LCC_PROTECTED: usize = 49;

#[derive(Debug, Clone, Deserialize, Serialize, Default)]
pub struct BlockMeta {
    #[serde(default)]
    pub message_index: i64,
    #[serde(default)]
    pub role: Option<String>,
    #[serde(default)]
    pub kind: Option<String>,
    #[serde(default)]
    pub tool: Option<String>,
    #[serde(default)]
    pub starts_part: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ToolGroup {
    Read,
    Edit,
    Shell,
    Search,
    Web,
    Agent,
    Plan,
    Skill,
    Mcp,
    Other,
}

impl ToolGroup {
    #[inline(always)]
    pub fn feature_col(self) -> usize {
        match self {
            ToolGroup::Read => COL_TOOL_READ,
            ToolGroup::Edit => COL_TOOL_EDIT,
            ToolGroup::Shell => COL_TOOL_SHELL,
            ToolGroup::Search => COL_TOOL_SEARCH,
            ToolGroup::Web => COL_TOOL_WEB,
            ToolGroup::Agent => COL_TOOL_AGENT,
            ToolGroup::Plan => COL_TOOL_PLAN,
            ToolGroup::Skill => COL_TOOL_SKILL,
            ToolGroup::Mcp => COL_TOOL_MCP,
            ToolGroup::Other => COL_TOOL_OTHER,
        }
    }
}

const TOOL_GROUPS: &[(ToolGroup, &[&str])] = &[
    (
        ToolGroup::Read,
        &["Read", "read_file", "view_image", "NotebookRead", "cat"],
    ),
    (
        ToolGroup::Edit,
        &[
            "Edit",
            "MultiEdit",
            "Write",
            "write_file",
            "patch",
            "apply_patch",
            "NotebookEdit",
            "str_replace",
        ],
    ),
    (
        ToolGroup::Shell,
        &[
            "Bash",
            "exec_command",
            "terminal",
            "execute_code",
            "write_stdin",
            "shell",
            "BashOutput",
        ],
    ),
    (
        ToolGroup::Search,
        &[
            "Grep",
            "Glob",
            "search_files",
            "ToolSearch",
            "tool_search",
            "LS",
            "list_files",
        ],
    ),
    (
        ToolGroup::Web,
        &[
            "WebFetch",
            "WebSearch",
            "web_search",
            "web_fetch",
            "browser",
            "chrome",
            "playwright",
            "vision",
        ],
    ),
    (
        ToolGroup::Agent,
        &["Agent", "Task", "delegate_task", "subagent"],
    ),
    (
        ToolGroup::Plan,
        &[
            "TodoWrite",
            "update_plan",
            "ExitPlanMode",
            "AskUserQuestion",
            "todo",
        ],
    ),
    (ToolGroup::Skill, &["skill_view", "Skill", "skill_manage"]),
];

pub fn tool_group(tool: Option<&str>) -> Option<ToolGroup> {
    let tool = tool?;
    if tool.is_empty() {
        return None;
    }
    let tool_lower = tool.to_lowercase();
    if tool.starts_with("mcp__") {
        for &(group, names) in TOOL_GROUPS {
            if group == ToolGroup::Web
                && names
                    .iter()
                    .any(|n| tool_lower.contains(&n.to_lowercase()))
            {
                return Some(ToolGroup::Web);
            }
        }
        return Some(ToolGroup::Mcp);
    }
    for &(group, names) in TOOL_GROUPS {
        if names.contains(&tool)
            || names
                .iter()
                .any(|n| n.len() > 4 && tool_lower.contains(&n.to_lowercase()))
        {
            return Some(group);
        }
    }
    Some(ToolGroup::Other)
}

struct FeatureRegexes {
    header: Regex,
    token: Regex,
    key: Regex,
    error: Regex,
    git: Regex,
}

fn regexes() -> &'static FeatureRegexes {
    static RE: OnceLock<FeatureRegexes> = OnceLock::new();
    RE.get_or_init(|| FeatureRegexes {
        header: Regex::new(r"(?m)^\[m(\d{4,}) (user|assistant) ([a-z_]+)(?: ([^\]\n]*))?\]$")
            .expect("header"),
        token: Regex::new(r"\w+").expect("token"),
        key: Regex::new(r"[\w./~@-]{6,}").expect("key"),
        error: Regex::new(
            r"(?i)Traceback \(most recent|\b(?:Error|Exception|FAILED|FATAL|panic):|\berror(?:\[| TS\d|:)|exit code [1-9]|Exit code [1-9]|\bfailed\b|command not found|No such file",
        )
        .expect("error"),
        git: Regex::new(
            r"(?m)^diff --git|^commit [0-9a-f]{7}|^@@ |\bgit (?:status|diff|log|commit|push|add|checkout|rebase)\b",
        )
        .expect("git"),
    })
}

#[inline(always)]
fn has_camel_case(s: &str) -> bool {
    let bytes = s.as_bytes();
    for w in bytes.windows(2) {
        if w[0].is_ascii_lowercase() && w[1].is_ascii_uppercase() {
            return true;
        }
    }
    false
}

#[inline(always)]
fn is_ascii_key_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'/' | b'~' | b'@' | b'-')
}

#[inline(always)]
fn trim_key_ascii(s: &str) -> &str {
    s.trim_matches(|c: char| matches!(c, '.' | ',' | '-' | '~'))
}

fn process_key_token(raw: &str, out: &mut FxHashSet<String>) {
    let t = trim_key_ascii(raw);
    let char_len = if t.is_ascii() {
        t.len()
    } else {
        t.chars().count()
    };
    if char_len < 6 {
        return;
    }
    if let Some((_, base)) = t.rsplit_once('/') {
        if !out.contains(t) {
            out.insert(t.to_string());
        }
        let base_len = if base.is_ascii() {
            base.len()
        } else {
            base.chars().count()
        };
        if base_len >= 6 && !out.contains(base) {
            out.insert(base.to_string());
        }
    } else {
        let keep = t.contains('_')
            || t.contains('.')
            || has_camel_case(t)
            || if t.is_ascii() {
                let mut d = false;
                let mut a = false;
                for b in t.bytes() {
                    d |= b.is_ascii_digit();
                    a |= b.is_ascii_alphabetic();
                    if d && a {
                        break;
                    }
                }
                d && a
            } else {
                let mut d = false;
                let mut a = false;
                for c in t.chars() {
                    d |= c.is_numeric();
                    a |= c.is_alphabetic();
                    if d && a {
                        break;
                    }
                }
                d && a
            };
        if keep && !out.contains(t) {
            out.insert(t.to_string());
        }
    }
}

/// Exact port of `specialist.keys(text)`.
pub fn extract_keys(text: &str) -> FxHashSet<String> {
    let mut out: FxHashSet<String> = FxHashSet::default();
    if text.is_ascii() {
        let bytes = text.as_bytes();
        let n = bytes.len();
        let mut i = 0usize;
        while i < n {
            if is_ascii_key_byte(bytes[i]) {
                let start = i;
                i += 1;
                while i < n && is_ascii_key_byte(bytes[i]) {
                    i += 1;
                }
                if i - start >= 6 {
                    process_key_token(&text[start..i], &mut out);
                }
            } else {
                i += 1;
            }
        }
    } else {
        let key_re = &regexes().key;
        for m in key_re.find_iter(text) {
            process_key_token(m.as_str(), &mut out);
        }
    }
    out
}

/// Collect unique lowercased `\w+` tokens into a set.
fn collect_query_terms(text: &str, out: &mut Vec<String>) {
    if text.is_ascii() {
        let bytes = text.as_bytes();
        let n = bytes.len();
        let mut i = 0usize;
        while i < n {
            if bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_' {
                let start = i;
                i += 1;
                while i < n && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
                    i += 1;
                }
                out.push(text[start..i].to_ascii_lowercase());
            } else {
                i += 1;
            }
        }
    } else {
        let lowered = text.to_lowercase();
        let tok_re = &regexes().token;
        for m in tok_re.find_iter(&lowered) {
            out.push(m.as_str().to_string());
        }
    }
}

fn bm25(
    q_terms_sorted_unique: &[String],
    postings: &FxHashMap<String, Vec<(usize, usize)>>,
    lens: &[usize],
    avg: f64,
) -> Vec<f64> {
    const K1: f64 = 1.5;
    const B: f64 = 0.75;
    let n = lens.len();
    let mut out = vec![0.0f64; n];
    for t in q_terms_sorted_unique {
        let Some(post) = postings.get(t) else {
            continue;
        };
        if post.is_empty() {
            continue;
        }
        let df = post.len() as f64;
        let idf = (1.0 + ((n as f64) - df + 0.5) / (df + 0.5)).ln();
        for &(i, f_int) in post {
            let f = f_int as f64;
            out[i] += idf * f * (K1 + 1.0) / (f + K1 * (1.0 - B + B * (lens[i] as f64) / avg));
        }
    }
    out
}

fn rank01(x: &[f64]) -> Vec<f64> {
    let n = x.len();
    if n < 2 {
        return vec![0.0; n];
    }
    let mut ordered = x.to_vec();
    ordered.sort_by(f64::total_cmp);
    let denom = (n - 1) as f64;
    x.iter()
        .map(|&v| (ordered.partition_point(|&u| u < v) as f64) / denom)
        .collect()
}

#[inline(always)]
fn is_code_line(line: &str) -> bool {
    line.bytes().any(|b| {
        matches!(
            b,
            b'{' | b'}' | b';' | b'=' | b'(' | b')' | b'<' | b'>' | b'[' | b']'
        )
    })
}

/// Exact port of `lcc.relevance.specialist.featurize(goal, texts, meta)`.
/// Returns one `[f64; 50]` row per block, with every value rounded through `f32` (`_f32`).
pub fn featurize(goal: &str, texts: &[&str], meta: &[BlockMeta]) -> Vec<[f64; N_FEATURES]> {
    let n = texts.len();
    assert_eq!(meta.len(), n, "featurize needs one BlockMeta per block");
    if n == 0 {
        return Vec::new();
    }

    let re = regexes();
    let lcc = score_mechanically_for_specialist(goal, texts);

    let mut bodies: Vec<String> = Vec::with_capacity(n);
    let mut chars: Vec<f64> = Vec::with_capacity(n);
    for &t in texts {
        let char_count = if t.is_ascii() {
            t.len()
        } else {
            t.chars().count()
        };
        chars.push((char_count.max(1)) as f64);

        let body = if t.contains("[m") {
            let stripped_hdr = re.header.replace_all(t, "");
            py_strip(&stripped_hdr).to_string()
        } else {
            py_strip(t).to_string()
        };
        bodies.push(body);
    }

    let ks: Vec<FxHashSet<String>> = bodies.iter().map(|b| extract_keys(b)).collect();
    let goal_k = extract_keys(goal);

    let text_idx: Vec<usize> = meta
        .iter()
        .enumerate()
        .filter_map(|(i, m)| {
            if m.kind.as_deref() == Some("text")
                && matches!(m.role.as_deref(), Some("user") | Some("assistant"))
            {
                Some(i)
            } else {
                None
            }
        })
        .collect();
    let recent_start = text_idx.len().saturating_sub(3);
    let recent_idx = &text_idx[recent_start..];
    let recent = recent_idx
        .iter()
        .map(|&i| bodies[i].as_str())
        .collect::<Vec<_>>()
        .join("\n");
    let mut recent_k: FxHashSet<String> = FxHashSet::default();
    for &i in recent_idx {
        for x in &ks[i] {
            if !recent_k.contains(x) {
                recent_k.insert(x.clone());
            }
        }
    }

    let mut last: FxHashMap<&str, usize> = FxHashMap::default();
    let mut last_asst: FxHashMap<&str, usize> = FxHashMap::default();
    let mut last_rw: FxHashMap<&str, usize> = FxHashMap::default();
    let mut df_k: FxHashMap<&str, usize> = FxHashMap::default();

    let tool_groups: Vec<Option<ToolGroup>> =
        meta.iter().map(|m| tool_group(m.tool.as_deref())).collect();

    for (i, k) in ks.iter().enumerate() {
        let is_asst_text =
            meta[i].role.as_deref() == Some("assistant") && meta[i].kind.as_deref() == Some("text");
        let is_rw_tool = meta[i].kind.as_deref() == Some("tool_use")
            && matches!(tool_groups[i], Some(ToolGroup::Read | ToolGroup::Edit));
        for x in k {
            let xs = x.as_str();
            *df_k.entry(xs).or_insert(0) += 1;
            last.insert(xs, i);
            if is_asst_text {
                last_asst.insert(xs, i);
            }
            if is_rw_tool && (xs.contains('/') || xs.contains('.')) {
                last_rw.insert(xs, i);
            }
        }
    }

    let mut hashes: Vec<Option<[u8; 8]>> = Vec::with_capacity(n);
    let mut first_h: FxHashMap<[u8; 8], usize> = FxHashMap::default();
    let mut last_h: FxHashMap<[u8; 8], usize> = FxHashMap::default();
    for (i, b) in bodies.iter().enumerate() {
        let b_char_len = if b.is_ascii() {
            b.len()
        } else {
            b.chars().count()
        };
        if b_char_len >= 40 {
            let h = blake2b_8(b.as_bytes());
            first_h.entry(h).or_insert(i);
            last_h.insert(h, i);
            hashes.push(Some(h));
        } else {
            hashes.push(None);
        }
    }

    let mut q_goal_raw: Vec<String> = Vec::new();
    collect_query_terms(goal, &mut q_goal_raw);
    q_goal_raw.sort();
    q_goal_raw.dedup();

    let mut q_recent_raw: Vec<String> = Vec::new();
    collect_query_terms(&recent, &mut q_recent_raw);
    q_recent_raw.sort();
    q_recent_raw.dedup();

    let mut qset: FxHashSet<&str> = FxHashSet::default();
    for t in &q_goal_raw {
        qset.insert(t.as_str());
    }
    for t in &q_recent_raw {
        qset.insert(t.as_str());
    }

    let mut postings: FxHashMap<String, Vec<(usize, usize)>> = FxHashMap::default();
    let mut lens: Vec<usize> = Vec::with_capacity(n);
    let mut doc_tf: FxHashMap<&str, usize> = FxHashMap::default();
    let mut tok_buf = String::with_capacity(64);

    for (i, body) in bodies.iter().enumerate() {
        doc_tf.clear();
        let mut doc_len = 0usize;
        if body.is_ascii() {
            let bytes = body.as_bytes();
            let blen = bytes.len();
            let mut p = 0usize;
            while p < blen {
                if bytes[p].is_ascii_alphanumeric() || bytes[p] == b'_' {
                    let start = p;
                    p += 1;
                    while p < blen && (bytes[p].is_ascii_alphanumeric() || bytes[p] == b'_') {
                        p += 1;
                    }
                    doc_len += 1;
                    if !qset.is_empty() {
                        tok_buf.clear();
                        for &b in &bytes[start..p] {
                            tok_buf.push((b.to_ascii_lowercase()) as char);
                        }
                        if let Some(&qkey) = qset.get(tok_buf.as_str()) {
                            *doc_tf.entry(qkey).or_insert(0) += 1;
                        }
                    }
                } else {
                    p += 1;
                }
            }
        } else {
            let lowered = body.to_lowercase();
            for m in re.token.find_iter(&lowered) {
                doc_len += 1;
                if let Some(&qkey) = qset.get(m.as_str()) {
                    *doc_tf.entry(qkey).or_insert(0) += 1;
                }
            }
        }
        lens.push(doc_len);
        for (&t, &f) in &doc_tf {
            if let Some(vec) = postings.get_mut(t) {
                vec.push((i, f));
            } else {
                postings.insert(t.to_string(), vec![(i, f)]);
            }
        }
    }

    let sum_lens: usize = lens.iter().sum();
    let avg = if sum_lens == 0 {
        1.0
    } else {
        (sum_lens as f64) / (n as f64)
    };
    let bg = bm25(&q_goal_raw, &postings, &lens, avg);
    let br = bm25(&q_recent_raw, &postings, &lens, avg);
    let bg_rank = rank01(&bg);
    let br_rank = rank01(&br);

    let m_arr: Vec<f64> = meta.iter().map(|m| m.message_index as f64).collect();
    let m_last = m_arr
        .iter()
        .copied()
        .fold(f64::NEG_INFINITY, f64::max);

    let total_chars: f64 = chars.iter().sum();
    let mut tok_after = vec![0.0f64; n];
    let mut running = 0.0f64;
    for i in (0..n).rev() {
        tok_after[i] = running / total_chars;
        running += chars[i];
    }

    let mut kind_count_after: FxHashMap<(Option<&str>, Option<&str>, Option<&str>), usize> =
        FxHashMap::default();
    let mut same_after = vec![0.0f64; n];
    let mut turns_after = vec![0.0f64; n];
    let user_text_key = (Some("user"), Some("text"), None);
    for i in (0..n).rev() {
        let kk = (
            meta[i].role.as_deref(),
            meta[i].kind.as_deref(),
            meta[i].tool.as_deref(),
        );
        same_after[i] = *kind_count_after.get(&kk).unwrap_or(&0) as f64;
        turns_after[i] = *kind_count_after.get(&user_text_key).unwrap_or(&0) as f64;
        if meta[i].starts_part || i == 0 || meta[i].message_index != meta[i - 1].message_index {
            *kind_count_after.entry(kk).or_insert(0) += 1;
        }
    }

    let goal_char_len = if goal.is_ascii() {
        goal.len()
    } else {
        goal.chars().count()
    };
    let goal_chars_log = (goal_char_len as f64).ln_1p();
    let goal_keys = (goal_k.len() as f64).ln_1p();
    let goal_question = if goal.contains('?') { 1.0 } else { 0.0 };
    let n_blocks_log = (n as f64).ln_1p();
    let bg_max = bg.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let goal_bm25_max_log = bg_max.ln_1p();

    let mut rows: Vec<[f64; N_FEATURES]> = Vec::with_capacity(n);
    let pos_denom = (n.saturating_sub(1).max(1)) as f64;
    let msg_denom = m_last.max(1.0);

    for i in 0..n {
        let mut row = [0.0f64; N_FEATURES];
        let mt = &meta[i];
        let k = &ks[i];
        let body = bodies[i].as_str();

        row[COL_POS] = (i as f64) / pos_denom;
        row[COL_FROM_END_LOG] = ((n - 1 - i) as f64).ln_1p();
        row[COL_TOK_AFTER_FRAC] = tok_after[i];
        row[COL_MSG_FROM_END_LOG] = (m_last - m_arr[i]).ln_1p();
        row[COL_MSG_POS] = m_arr[i] / msg_denom;
        row[COL_LOG_CHARS] = chars[i].ln();
        row[COL_BM25_GOAL] = bg[i].ln_1p();
        row[COL_BM25_GOAL_RANK] = bg_rank[i];
        row[COL_BM25_RECENT] = br[i].ln_1p();
        row[COL_BM25_RECENT_RANK] = br_rank[i];
        row[COL_SAME_KIND_AFTER_LOG] = same_after[i].ln_1p();
        row[COL_TURNS_AFTER_LOG] = turns_after[i].ln_1p();
        row[COL_GOAL_CHARS_LOG] = goal_chars_log;
        row[COL_GOAL_KEYS] = goal_keys;
        row[COL_GOAL_QUESTION] = goal_question;
        row[COL_N_BLOCKS_LOG] = n_blocks_log;
        row[COL_GOAL_BM25_MAX_LOG] = goal_bm25_max_log;
        row[COL_LCC_OVERLAP] = lcc[i].0;
        row[COL_LCC_PROTECTED] = if lcc[i].1 { 1.0 } else { 0.0 };

        let kind_col = match (mt.role.as_deref(), mt.kind.as_deref()) {
            (Some("user"), Some("text")) => COL_KIND_USER_TEXT,
            (Some("assistant"), Some("text")) => COL_KIND_ASST_TEXT,
            (Some("assistant"), Some("tool_use")) => COL_KIND_ASST_TOOL_USE,
            (Some("user"), Some("tool_result")) => COL_KIND_USER_TOOL_RESULT,
            _ => COL_KIND_UNKNOWN,
        };
        row[kind_col] = 1.0;

        if let Some(group) = tool_groups[i] {
            row[group.feature_col()] = 1.0;
        }
        row[COL_HAS_HEADER] = if mt.starts_part { 1.0 } else { 0.0 };

        let n_newlines = body.bytes().filter(|&b| b == b'\n').count();
        row[COL_N_LINES_LOG] = (n_newlines as f64).ln_1p();
        row[COL_IS_ERROR] = if re.error.is_match(body) { 1.0 } else { 0.0 };
        row[COL_IS_GIT] = if re.git.is_match(body) { 1.0 } else { 0.0 };

        let lines = py_splitlines(body);
        if lines.is_empty() {
            row[COL_CODE_FRAC] = 0.0;
        } else {
            let code_lines = lines.iter().filter(|&&l| is_code_line(l)).count();
            row[COL_CODE_FRAC] = (code_lines as f64) / (lines.len() as f64);
        }

        row[COL_KEYS_LOG] = (k.len() as f64).ln_1p();
        if !k.is_empty() {
            let mut later = 0usize;
            let mut goal_hits = 0usize;
            let mut recent_hits = 0usize;
            let mut later_asst = 0usize;
            let mut latest_holder = 0usize;
            let mut unique_keys = 0usize;
            let mut superseded = false;

            for x in k {
                let xs = x.as_str();
                let lx = last[xs];
                let df = df_k[xs];
                if lx > i {
                    later += 1;
                }
                if goal_k.contains(xs) {
                    goal_hits += 1;
                }
                if recent_k.contains(xs) {
                    recent_hits += 1;
                }
                if last_asst.get(xs).is_some_and(|&idx| idx > i) {
                    later_asst += 1;
                }
                if lx == i && df > 1 {
                    latest_holder += 1;
                }
                if df == 1 {
                    unique_keys += 1;
                }
                if !superseded
                    && (xs.contains('/') || xs.contains('.'))
                    && last_rw.get(xs).is_some_and(|&idx| idx > i)
                {
                    superseded = true;
                }
            }

            row[COL_GOAL_HITS] = (goal_hits as f64).ln_1p();
            row[COL_RECENT_HITS] = (recent_hits as f64).ln_1p();
            row[COL_LATER_REF] = (later as f64).ln_1p();
            row[COL_LATER_REF_FRAC] = (later as f64) / (k.len() as f64);
            row[COL_LATER_ASST_REF] = (later_asst as f64).ln_1p();
            row[COL_LATEST_HOLDER] = (latest_holder as f64).ln_1p();
            row[COL_UNIQUE_KEYS] = (unique_keys as f64).ln_1p();
            row[COL_SUPERSEDED_PATH] = if superseded { 1.0 } else { 0.0 };
        }

        if let Some(h) = hashes[i] {
            row[COL_DUP_LATER] = if last_h[&h] > i { 1.0 } else { 0.0 };
            row[COL_DUP_EARLIER] = if first_h[&h] < i { 1.0 } else { 0.0 };
        }

        // Exact `_f32(row)` rounding as at training time.
        for val in &mut row {
            *val = (*val as f32) as f64;
        }
        rows.push(row);
    }

    rows
}
