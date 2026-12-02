//! `lcc-rs`: standalone ultra-fast CLI binary for LCC deterministic paths.

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::process;

use serde::{Deserialize, Serialize};

use lcc_rs::cleaning::boilerplate::remove_common_boilerplate;
use lcc_rs::cleaning::deduplicate::{deduplicate_paragraphs, DedupMetrics, NEAR_DUP_CHAR_BUDGET};
use lcc_rs::cleaning::normalize::{normalize_text, CleaningStep};
use lcc_rs::cleaning::speech::{clean_speech_transcript, is_speech_transcript};
use lcc_rs::specialist::featurize::{featurize, BlockMeta, N_FEATURES};
use lcc_rs::specialist::model::SpecialistModel;

const VERSION: &str = env!("CARGO_PKG_VERSION");

fn print_usage() {
    let usage = "\
lcc-rs: fast deterministic engine for Local Context Compiler (LCC)

Usage:
  lcc-rs --version
  lcc-rs dedupe < input.json
  lcc-rs score-specialist < input.json
  lcc-rs optimize [FILE|-] [--no-boilerplate] [--no-near-dedup] [--no-speech]
                  [--similarity-threshold FLOAT] [--text-only]
";
    let _ = io::stdout().write_all(usage.as_bytes());
}

fn read_stdin_to_string() -> Result<String, String> {
    let mut buf = String::new();
    io::stdin()
        .read_to_string(&mut buf)
        .map_err(|e| format!("failed to read stdin: {e}"))?;
    Ok(buf)
}

// --- dedupe subcommand -----------------------------------------------------------------

fn default_true() -> bool {
    true
}
fn default_threshold() -> f64 {
    0.95
}
fn default_min_near_dup_chars() -> usize {
    40
}
fn default_budget() -> i64 {
    NEAR_DUP_CHAR_BUDGET
}

#[derive(Deserialize)]
struct DedupeRequest {
    text: String,
    #[serde(default = "default_true")]
    remove_near_duplicates: bool,
    #[serde(default = "default_threshold")]
    similarity_threshold: f64,
    #[serde(default = "default_min_near_dup_chars")]
    min_near_dup_chars: usize,
    #[serde(default = "default_budget")]
    budget: i64,
}

fn cmd_dedupe() -> Result<(), String> {
    let raw = read_stdin_to_string()?;
    let req: DedupeRequest =
        serde_json::from_str(&raw).map_err(|e| format!("invalid JSON for dedupe: {e}"))?;
    let res = deduplicate_paragraphs(
        &req.text,
        req.remove_near_duplicates,
        req.similarity_threshold,
        req.min_near_dup_chars,
        req.budget,
    );
    let out = serde_json::to_string(&res).map_err(|e| format!("serialize error: {e}"))?;
    println!("{out}");
    Ok(())
}

// --- score-specialist subcommand -------------------------------------------------------

#[derive(Deserialize)]
#[serde(untagged)]
enum SpecialistRequest {
    Full {
        goal: String,
        texts: Vec<String>,
        meta: Vec<BlockMeta>,
        #[serde(default)]
        include_features: bool,
    },
    RawRows {
        rows: Vec<Vec<f64>>,
    },
}

#[derive(Serialize)]
struct SpecialistFullResponse {
    scores: Vec<f64>,
    floor: Vec<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    features: Option<Vec<Vec<f64>>>,
}

#[derive(Serialize)]
struct SpecialistRawResponse {
    raw: Vec<f64>,
    scores: Vec<f64>,
    floor: Vec<bool>,
}

fn cmd_score_specialist() -> Result<(), String> {
    let raw = read_stdin_to_string()?;
    let req: SpecialistRequest = serde_json::from_str(&raw)
        .map_err(|e| format!("invalid JSON for score-specialist: {e}"))?;
    let model = SpecialistModel::builtin();

    match req {
        SpecialistRequest::Full {
            goal,
            texts,
            meta,
            include_features,
        } => {
            if texts.len() != meta.len() {
                return Err("texts and meta must have the same length".to_string());
            }
            let text_refs: Vec<&str> = texts.iter().map(String::as_str).collect();
            let (scores, floor, features) = if texts.is_empty() {
                (Vec::new(), Vec::new(), if include_features { Some(Vec::new()) } else { None })
            } else {
                let rows = featurize(&goal, &text_refs, &meta);
                let (s, f) = model.score_rows(&rows);
                let feat_out = if include_features {
                    Some(rows.into_iter().map(|r| r.to_vec()).collect())
                } else {
                    None
                };
                (s, f, feat_out)
            };
            let resp = SpecialistFullResponse {
                scores,
                floor,
                features,
            };
            let out = serde_json::to_string(&resp).map_err(|e| format!("serialize error: {e}"))?;
            println!("{out}");
        }
        SpecialistRequest::RawRows { rows } => {
            let mut fixed: Vec<[f64; N_FEATURES]> = Vec::with_capacity(rows.len());
            for (idx, row) in rows.into_iter().enumerate() {
                if row.len() != N_FEATURES {
                    return Err(format!(
                        "row {idx} has {} features, expected {N_FEATURES}",
                        row.len()
                    ));
                }
                let mut arr = [0.0f64; N_FEATURES];
                arr.copy_from_slice(&row);
                fixed.push(arr);
            }
            let raw_scores = model.raw(&fixed);
            let (scores, floor) = model.score_rows(&fixed);
            let resp = SpecialistRawResponse {
                raw: raw_scores,
                scores,
                floor,
            };
            let out = serde_json::to_string(&resp).map_err(|e| format!("serialize error: {e}"))?;
            println!("{out}");
        }
    }
    Ok(())
}

// --- optimize subcommand ---------------------------------------------------------------

#[derive(Serialize)]
struct OptimizeResponse {
    tool_version: &'static str,
    cleaned_context: String,
    original_char_count: usize,
    optimized_char_count: usize,
    cleaning_steps: Vec<CleaningStep>,
    dedup_metrics: DedupMetrics,
    near_duplicate_budget_exhausted: bool,
}

fn cmd_optimize(args: &[String]) -> Result<(), String> {
    let mut input_path: Option<String> = None;
    let mut remove_boilerplate = true;
    let mut remove_near_duplicates = true;
    let mut clean_speech = true;
    let mut similarity_threshold = 0.95f64;
    let mut text_only = false;

    let mut i = 0usize;
    while i < args.len() {
        match args[i].as_str() {
            "--no-boilerplate" => remove_boilerplate = false,
            "--no-near-dedup" => remove_near_duplicates = false,
            "--no-speech" => clean_speech = false,
            "--text-only" => text_only = true,
            "--json" => text_only = false,
            "--similarity-threshold" => {
                i += 1;
                let val = args
                    .get(i)
                    .ok_or("--similarity-threshold requires a value")?;
                similarity_threshold = val
                    .parse::<f64>()
                    .map_err(|_| format!("invalid --similarity-threshold: {val}"))?;
            }
            "-h" | "--help" => {
                print_usage();
                return Ok(());
            }
            other if other.starts_with('-') && other != "-" => {
                return Err(format!("unknown option for optimize: {other}"));
            }
            path => {
                if input_path.is_some() {
                    return Err(format!("unexpected extra argument: {path}"));
                }
                input_path = Some(path.to_string());
            }
        }
        i += 1;
    }

    let raw = match input_path.as_deref() {
        None | Some("-") => read_stdin_to_string()?,
        Some(p) => fs::read_to_string(p).map_err(|e| format!("could not read {p}: {e}"))?,
    };

    let original_char_count = raw.chars().count();
    let mut cleaning_steps: Vec<CleaningStep> = Vec::new();

    let text_to_clean = if clean_speech && is_speech_transcript(&raw) {
        let cleaned = clean_speech_transcript(&raw);
        let removed_chars = original_char_count.saturating_sub(cleaned.chars().count());
        let mut metrics = BTreeMap::new();
        metrics.insert("removed_chars".to_string(), removed_chars);
        cleaning_steps.push(CleaningStep {
            name: "speech_transcript_cleaning".to_string(),
            detail: "Removed transcript timing, audio tags, STT credits and fillers.".to_string(),
            metrics,
        });
        cleaned
    } else {
        raw.clone()
    };

    let normalized = normalize_text(&text_to_clean);
    cleaning_steps.extend(normalized.steps);

    let after_bp = if remove_boilerplate {
        let bp = remove_common_boilerplate(&normalized.text);
        cleaning_steps.extend(bp.actions);
        bp.text
    } else {
        normalized.text
    };

    let dedup = deduplicate_paragraphs(
        &after_bp,
        remove_near_duplicates,
        similarity_threshold,
        40,
        NEAR_DUP_CHAR_BUDGET,
    );

    if text_only {
        io::stdout()
            .write_all(dedup.text.as_bytes())
            .map_err(|e| format!("write error: {e}"))?;
    } else {
        let optimized_char_count = dedup.text.chars().count();
        let resp = OptimizeResponse {
            tool_version: VERSION,
            cleaned_context: dedup.text,
            original_char_count,
            optimized_char_count,
            cleaning_steps,
            dedup_metrics: dedup.metrics,
            near_duplicate_budget_exhausted: dedup.near_duplicate_budget_exhausted,
        };
        let out = serde_json::to_string(&resp).map_err(|e| format!("serialize error: {e}"))?;
        println!("{out}");
    }
    Ok(())
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.is_empty() {
        print_usage();
        process::exit(0);
    }

    let result = match args[0].as_str() {
        "--version" | "-V" => {
            println!("lcc-rs {VERSION}");
            Ok(())
        }
        "--help" | "-h" => {
            print_usage();
            Ok(())
        }
        "dedupe" => cmd_dedupe(),
        "score-specialist" => cmd_score_specialist(),
        "optimize" => cmd_optimize(&args[1..]),
        other => Err(format!("unknown subcommand: {other}")),
    };

    if let Err(err) = result {
        eprintln!("Error: {err}");
        process::exit(1);
    }
}
