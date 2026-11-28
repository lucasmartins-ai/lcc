//! Frozen `specialist-v3` ensemble model (logistic regression + 350 depth-4 boosted trees).
//!
//! Embedded at compile time from `src/lcc/relevance/specialist_v3.json`.

use std::sync::OnceLock;

use serde::de::{self, Deserializer, Visitor};
use serde::Deserialize;

use crate::py_compat::sha256_hex;
use crate::specialist::featurize::{
    featurize, BlockMeta, COL_BM25_GOAL, COL_IS_ERROR, COL_LOG_CHARS, N_FEATURES,
};

const EMBEDDED_MODEL_JSON: &str = include_str!("../../../src/lcc/relevance/specialist_v3.json");

/// SHA-256 hex digest of the compile-time embedded `specialist_v3.json` bytes.
pub fn embedded_model_sha256_hex() -> &'static str {
    static DIGEST: OnceLock<String> = OnceLock::new();
    DIGEST.get_or_init(|| sha256_hex(EMBEDDED_MODEL_JSON.as_bytes()))
}

const EXPECTED_FEATURES: [&str; N_FEATURES] = [
    "pos",
    "from_end_log",
    "tok_after_frac",
    "msg_from_end_log",
    "msg_pos",
    "log_chars",
    "n_lines_log",
    "kind_user:text",
    "kind_assistant:text",
    "kind_assistant:tool_use",
    "kind_user:tool_result",
    "kind_unknown",
    "tool_read",
    "tool_edit",
    "tool_shell",
    "tool_search",
    "tool_web",
    "tool_agent",
    "tool_plan",
    "tool_skill",
    "tool_mcp",
    "tool_other",
    "has_header",
    "is_error",
    "is_git",
    "code_frac",
    "bm25_goal",
    "bm25_goal_rank",
    "bm25_recent",
    "bm25_recent_rank",
    "keys_log",
    "goal_hits",
    "recent_hits",
    "later_ref",
    "later_ref_frac",
    "later_asst_ref",
    "latest_holder",
    "unique_keys",
    "superseded_path",
    "dup_later",
    "dup_earlier",
    "same_kind_after_log",
    "turns_after_log",
    "goal_chars_log",
    "goal_keys",
    "goal_question",
    "n_blocks_log",
    "goal_bm25_max_log",
    "lcc_overlap",
    "lcc_protected",
];

#[derive(Debug, Clone)]
pub struct LrMember {
    mu: [f64; N_FEATURES],
    sd: [f64; N_FEATURES],
    beta: [f64; N_FEATURES],
    b0: f64,
}

#[derive(Debug, Clone)]
pub struct Tree4 {
    feats: [u8; 15],
    thrs: [f64; 15],
    leaves: [f64; 16],
}

#[derive(Debug, Clone)]
pub enum Tree {
    Depth4(Tree4),
    General {
        feats: Vec<usize>,
        thrs: Vec<f64>,
        leaves: Vec<f64>,
        depth: usize,
    },
}

#[derive(Debug, Clone)]
pub struct GbdtMember {
    base: f64,
    trees: Vec<Tree>,
}

#[derive(Debug, Clone)]
pub struct SpecialistModel {
    pub alpha: f64,
    pub k_goal: usize,
    pub k_err: usize,
    pub bonus: f64,
    lr: Vec<LrMember>,
    gbdt: Vec<GbdtMember>,
    n_members: f64,
}

/// Replace non-standard JSON `Infinity` / `-Infinity` / `NaN` tokens outside string literals
/// with sentinel strings so `serde_json` can parse Python-generated JSON cleanly.
fn sanitize_json_nonfinite(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len() + 4096);
    let bytes = raw.as_bytes();
    let n = bytes.len();
    let mut i = 0usize;
    let mut in_string = false;
    let mut escaped = false;

    while i < n {
        let b = bytes[i];
        if in_string {
            out.push(b as char);
            if escaped {
                escaped = false;
            } else if b == b'\\' {
                escaped = true;
            } else if b == b'"' {
                in_string = false;
            }
            i += 1;
            continue;
        }
        if b == b'"' {
            in_string = true;
            out.push('"');
            i += 1;
            continue;
        }
        if b == b'-' && raw[i..].starts_with("-Infinity") {
            out.push_str("\"-Infinity\"");
            i += 9;
            continue;
        }
        if b == b'I' && raw[i..].starts_with("Infinity") {
            out.push_str("\"Infinity\"");
            i += 8;
            continue;
        }
        if b == b'N' && raw[i..].starts_with("NaN") {
            out.push_str("\"NaN\"");
            i += 3;
            continue;
        }
        out.push(b as char);
        i += 1;
    }
    out
}

#[derive(Debug, Clone, Copy)]
struct FlexFloat(f64);

impl<'de> Deserialize<'de> for FlexFloat {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct FlexVisitor;
        impl<'de> Visitor<'de> for FlexVisitor {
            type Value = FlexFloat;
            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("a float or Infinity/-Infinity/NaN string")
            }
            fn visit_f64<E: de::Error>(self, v: f64) -> Result<Self::Value, E> {
                Ok(FlexFloat(v))
            }
            fn visit_i64<E: de::Error>(self, v: i64) -> Result<Self::Value, E> {
                Ok(FlexFloat(v as f64))
            }
            fn visit_u64<E: de::Error>(self, v: u64) -> Result<Self::Value, E> {
                Ok(FlexFloat(v as f64))
            }
            fn visit_str<E: de::Error>(self, v: &str) -> Result<Self::Value, E> {
                match v {
                    "Infinity" => Ok(FlexFloat(f64::INFINITY)),
                    "-Infinity" => Ok(FlexFloat(f64::NEG_INFINITY)),
                    "NaN" => Ok(FlexFloat(f64::NAN)),
                    other => Err(E::custom(format!("unexpected float string: {other}"))),
                }
            }
        }
        deserializer.deserialize_any(FlexVisitor)
    }
}

#[derive(Deserialize)]
struct RawTree {
    f: Vec<Vec<usize>>,
    t: Vec<Vec<FlexFloat>>,
    v: Vec<FlexFloat>,
}

#[derive(Deserialize)]
struct RawMember {
    kind: String,
    features: Vec<String>,
    mu: Option<Vec<f64>>,
    sd: Option<Vec<f64>>,
    beta: Option<Vec<f64>>,
    b0: Option<f64>,
    base: Option<f64>,
    n_trees: Option<usize>,
    trees: Option<Vec<RawTree>>,
}

#[derive(Deserialize)]
struct RawModel {
    kind: String,
    alpha: f64,
    k_goal: usize,
    k_err: usize,
    bonus: f64,
    members: Vec<RawMember>,
}

impl SpecialistModel {
    pub fn from_json_str(raw: &str) -> Result<Self, String> {
        let sanitized = sanitize_json_nonfinite(raw);
        let parsed: RawModel =
            serde_json::from_str(&sanitized).map_err(|e| format!("model parse error: {e}"))?;
        if parsed.kind != "v3" {
            return Err(format!("specialist model kind must be 'v3', got {}", parsed.kind));
        }
        if parsed.members.is_empty() {
            return Err("specialist model has no members".to_string());
        }

        let mut lr = Vec::new();
        let mut gbdt = Vec::new();

        for mem in parsed.members {
            if mem.features.len() != N_FEATURES
                || mem
                    .features
                    .iter()
                    .zip(EXPECTED_FEATURES.iter())
                    .any(|(a, b)| a != b)
            {
                return Err("specialist model feature list does not match code".to_string());
            }
            match mem.kind.as_str() {
                "lr" => {
                    let mu_v = mem.mu.ok_or("missing mu")?;
                    let sd_v = mem.sd.ok_or("missing sd")?;
                    let beta_v = mem.beta.ok_or("missing beta")?;
                    let b0 = mem.b0.ok_or("missing b0")?;
                    if mu_v.len() != N_FEATURES
                        || sd_v.len() != N_FEATURES
                        || beta_v.len() != N_FEATURES
                    {
                        return Err("LR parameter length mismatch".to_string());
                    }
                    let mut mu = [0.0; N_FEATURES];
                    let mut sd = [0.0; N_FEATURES];
                    let mut beta = [0.0; N_FEATURES];
                    mu.copy_from_slice(&mu_v);
                    sd.copy_from_slice(&sd_v);
                    beta.copy_from_slice(&beta_v);
                    lr.push(LrMember { mu, sd, beta, b0 });
                }
                "gbdt" => {
                    let base = mem.base.ok_or("missing base")?;
                    let raw_trees = mem.trees.ok_or("missing trees")?;
                    let limit = mem.n_trees.unwrap_or(raw_trees.len()).min(raw_trees.len());
                    let mut trees = Vec::with_capacity(limit);
                    for rt in raw_trees.into_iter().take(limit) {
                        let depth = rt.f.len();
                        let feats: Vec<usize> = rt.f.into_iter().flatten().collect();
                        let thrs: Vec<f64> = rt.t.into_iter().flatten().map(|x| x.0).collect();
                        let leaves: Vec<f64> = rt.v.into_iter().map(|x| x.0).collect();
                        if depth == 4 && feats.len() == 15 && thrs.len() == 15 && leaves.len() == 16
                        {
                            let mut f_arr = [0u8; 15];
                            for (dst, &src) in f_arr.iter_mut().zip(feats.iter()) {
                                *dst = src as u8;
                            }
                            let mut t_arr = [0.0; 15];
                            t_arr.copy_from_slice(&thrs);
                            let mut l_arr = [0.0; 16];
                            l_arr.copy_from_slice(&leaves);
                            trees.push(Tree::Depth4(Tree4 {
                                feats: f_arr,
                                thrs: t_arr,
                                leaves: l_arr,
                            }));
                        } else {
                            trees.push(Tree::General {
                                feats,
                                thrs,
                                leaves,
                                depth,
                            });
                        }
                    }
                    gbdt.push(GbdtMember { base, trees });
                }
                other => return Err(format!("unknown member kind: {other}")),
            }
        }

        let n_members = (lr.len() + gbdt.len()) as f64;
        Ok(Self {
            alpha: parsed.alpha,
            k_goal: parsed.k_goal,
            k_err: parsed.k_err,
            bonus: parsed.bonus,
            lr,
            gbdt,
            n_members,
        })
    }

    pub fn builtin() -> &'static Self {
        static MODEL: OnceLock<SpecialistModel> = OnceLock::new();
        MODEL.get_or_init(|| {
            Self::from_json_str(EMBEDDED_MODEL_JSON).expect("embedded specialist_v3.json is valid")
        })
    }

    /// Exact port of `SpecialistJudge.raw(rows)`.
    pub fn raw(&self, rows: &[[f64; N_FEATURES]]) -> Vec<f64> {
        let n = rows.len();
        let mut out = vec![0.0f64; n];

        for lr in &self.lr {
            for (r, x) in rows.iter().enumerate() {
                let mut acc = 0.0f64;
                for j in 0..N_FEATURES {
                    acc += (x[j] - lr.mu[j]) / lr.sd[j] * lr.beta[j];
                }
                out[r] += acc + lr.b0;
            }
        }

        for gbdt in &self.gbdt {
            for (r, x) in rows.iter().enumerate() {
                let mut s = gbdt.base;
                for tree in &gbdt.trees {
                    match tree {
                        Tree::Depth4(t) => {
                            let mut k = 0usize;
                            k = (k << 1) + 1 + usize::from(x[t.feats[k] as usize] > t.thrs[k]);
                            k = (k << 1) + 1 + usize::from(x[t.feats[k] as usize] > t.thrs[k]);
                            k = (k << 1) + 1 + usize::from(x[t.feats[k] as usize] > t.thrs[k]);
                            k = (k << 1) + 1 + usize::from(x[t.feats[k] as usize] > t.thrs[k]);
                            s += t.leaves[k - 15];
                        }
                        Tree::General {
                            feats,
                            thrs,
                            leaves,
                            depth,
                        } => {
                            let first_leaf = (1usize << depth) - 1;
                            let mut k = 0usize;
                            for _ in 0..*depth {
                                k = (k << 1) + 1 + usize::from(x[feats[k]] > thrs[k]);
                            }
                            s += leaves[k - first_leaf];
                        }
                    }
                }
                out[r] += s;
            }
        }

        for v in &mut out {
            *v /= self.n_members;
        }
        out
    }

    /// Exact port of `SpecialistJudge._floor(rows)`.
    pub fn floor(&self, rows: &[[f64; N_FEATURES]]) -> Vec<bool> {
        let n = rows.len();
        let mut mask = vec![false; n];
        if self.k_goal > 0 && n > 0 {
            let mut idx: Vec<usize> = (0..n).collect();
            idx.sort_by(|&a, &b| {
                rows[b][COL_BM25_GOAL]
                    .total_cmp(&rows[a][COL_BM25_GOAL])
                    .then_with(|| b.cmp(&a))
            });
            for &i in idx.iter().take(self.k_goal) {
                if rows[i][COL_BM25_GOAL] > 0.0 {
                    mask[i] = true;
                }
            }
        }
        if self.k_err > 0 {
            let errs: Vec<usize> = (0..n)
                .filter(|&i| rows[i][COL_IS_ERROR] > 0.0)
                .collect();
            let start = errs.len().saturating_sub(self.k_err);
            for &i in &errs[start..] {
                mask[i] = true;
            }
        }
        mask
    }

    /// Exact port of `SpecialistJudge._scored(rows)`.
    pub fn score_rows(&self, rows: &[[f64; N_FEATURES]]) -> (Vec<f64>, Vec<bool>) {
        let raw = self.raw(rows);
        let floor = self.floor(rows);
        let scores = (0..rows.len())
            .map(|i| {
                raw[i] - self.alpha * rows[i][COL_LOG_CHARS]
                    + if floor[i] { self.bonus } else { 0.0 }
            })
            .collect();
        (scores, floor)
    }

    /// Exact port of `SpecialistJudge.score_and_floor(goal, texts, meta)`.
    pub fn score_and_floor(
        &self,
        goal: &str,
        texts: &[&str],
        meta: &[BlockMeta],
    ) -> (Vec<f64>, Vec<bool>) {
        if texts.is_empty() {
            return (Vec::new(), Vec::new());
        }
        let rows = featurize(goal, texts, meta);
        self.score_rows(&rows)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_builtin_model_loads() {
        let model = SpecialistModel::builtin();
        assert_eq!(model.alpha, 0.5);
        assert_eq!(model.k_goal, 1);
        assert_eq!(model.k_err, 2);
        assert_eq!(model.bonus, 3.0);
        assert_eq!(model.lr.len(), 1);
        assert_eq!(model.gbdt.len(), 1);
        assert_eq!(model.gbdt[0].trees.len(), 350);
    }

    #[test]
    fn test_score_and_floor_smoke() {
        let model = SpecialistModel::builtin();
        let texts = [
            "[m0000 user text]\nFix the router cache_store budget policy.",
            "[m0001 assistant tool_use Bash]\n{\"command\": \"pytest -q\"}",
            "[m0002 user tool_result Bash]\nTraceback (most recent call last):\nValueError: bad\nexit code 1",
        ];
        let meta = [
            BlockMeta {
                message_index: 0,
                role: Some("user".into()),
                kind: Some("text".into()),
                tool: None,
                starts_part: true,
            },
            BlockMeta {
                message_index: 1,
                role: Some("assistant".into()),
                kind: Some("tool_use".into()),
                tool: Some("Bash".into()),
                starts_part: true,
            },
            BlockMeta {
                message_index: 2,
                role: Some("user".into()),
                kind: Some("tool_result".into()),
                tool: Some("Bash".into()),
                starts_part: true,
            },
        ];
        let (scores, floor) = model.score_and_floor("Fix router budget", &texts, &meta);
        assert_eq!(scores.len(), 3);
        assert_eq!(floor.len(), 3);
        assert!(floor[2]); // error block
        assert!(scores.iter().all(|s| s.is_finite()));
    }
}
