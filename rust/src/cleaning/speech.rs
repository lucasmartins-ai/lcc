//! Exact port of `lcc.cleaning.speech` (`is_speech_transcript`, `clean_speech_transcript`).

use std::sync::OnceLock;

use regex::Regex;
use rustc_hash::{FxHashMap, FxHashSet};

use crate::cleaning::protected::{extract_protected_regions, placeholder_prefix};
use crate::py_compat::{is_py_space, py_splitlines, py_strip};

struct SpeechPatterns {
    audio_tags: Regex,
    hallucinations: [Regex; 3],
    timing_line: Regex,
    srt_seq_num: Regex,
    inline_ts_start: Regex,
    inline_ts_bracket: Regex,
    speaker_prefix: Regex,
    right_comma: Regex,
    fillers: Vec<(Regex, &'static str)>,
    double_comma: Regex,
    comma_period: Regex,
    multiple_spaces: Regex,
    empty_parens: Regex,
    blank_runs: Regex,
}

fn patterns() -> &'static SpeechPatterns {
    static PATS: OnceLock<SpeechPatterns> = OnceLock::new();
    PATS.get_or_init(|| {
        let fillers_spec: &[(&str, &str)] = &[
            (r"(?i)\b(?:okay|ok)\s+so\s*,\s*", ""),
            (r"(?i)\b(?:okay|ok)\s+so\b\s*", ""),
            (r"(?i),\s*you\s+know\s*,\s*", " "),
            (r"(?i)\bYou\s+know\s*,\s*", ""),
            (r"(?i),\s*you\s+know\b", ""),
            (r"(?i),\s*I\s+mean\s*,\s*", " "),
            (r"(?i)\bI\s+mean\s*,\s*", ""),
            (r"(?i),\s*basically\s*,\s*", " "),
            (r"(?i)\bBasically\s*,\s*", ""),
            (r"(?i),\s*literally\s*,\s*", " "),
            (r"(?i)\bLiterally\s*,\s*", ""),
            (r"(?i),\s*(?:sort|kind)\s+of\s*,\s*", " "),
            (r"(?i),\s*like\s*,\s*", " "),
            (r"(?i)\bLike\s*,\s*", ""),
            (r"(?i),\s*right\s*,\s*", " "),
            (r"(?i)(?:,\s*)?\b(?:uh+|er+|ah+|ahh+|eh+)\b\s*[,.\u{2026}]*\s*", " "),
            (r"\bUm\b\s*[,.\u{2026}-]+\s*", ""),
            (r",\s*um\s*[,.\u{2026}-]+\s*", " "),
            (r"(?i)\btipo\s+assim\s*,\s*", ""),
            (r"(?i),\s*tipo\s+assim\s*,\s*", " "),
            (r"(?i)\btipo\s+assim\b\s*", ""),
            (r"(?i),\s*tipo\s*,\s*", " "),
            (r"(?i)\bTipo\s*,\s*", ""),
            (r"(?i)\bent[aã]o\s+assim\s*,\s*", ""),
            (r"(?i),\s*ent[aã]o\s+assim\s*,\s*", " "),
            (r"(?i)\bent[aã]o\s+assim\b\s*", ""),
            (r"(?i)\bquer\s+dizer\s*,\s*", ""),
            (r"(?i),\s*quer\s+dizer\s*,\s*", " "),
            (r"(?i)\bpera[ií]\s*,\s*", ""),
            (r"(?i)\bpera\s+a[ií]\s*,\s*", ""),
            (r"(?i),\s*pera[ií]\s*,\s*", " "),
            (r"(?i),\s*pera\s+a[ií]\s*,\s*", " "),
            (r"(?i)\bou\s+seja\s*,\s*", ""),
            (r"(?i),\s*ou\s+seja\s*,\s*", " "),
            (r"(?i),\s*n[eé]\s*,\s*", " "),
            (r"(?i)\b[eé]\.\.\.\s*", ""),
            (r"(?i)\beh\.\.\.\s*", ""),
            (r"(?i)\b[eé]ee+\b\s*", ""),
        ];

        SpeechPatterns {
            audio_tags: Regex::new(
                r"(?i)\[(?:music|applause|silence|laughter|cheering|cough|coughing|sigh|sighing|gasp|background\s+noise|inaudible|unintelligible|snort|screaming|bell|audio|screams|groan|chuckle|applause\s+and\s+cheering|music\s+playing|upbeat\s+music|ambient\s+noise|end\s+of\s+recording|m[uú]sica|aplausos|risos|sil[eê]ncio)\]|\((?:music|applause|cheering|laughter|silence|ambient\s+music|upbeat\s+music|background\s+noise|inaudible|cough|sigh|chuckle)\)|[♪♫🎵♩♬]+",
            )
            .expect("audio_tags"),
            hallucinations: [
                Regex::new(
                    r"(?i)^(?:subtitles?\s+by|subt[ií]tulos\s+por|legendas?\s+por|transcribed\s+by|transcri[cç][aã]o\s+por|captions?\s+by|closed\s+captions?\s+by|encoded\s+by)\b.*$",
                )
                .expect("hallucination 0"),
                Regex::new(
                    r"(?i)^(?:thank\s+you\s+for\s+watching|thanks\s+for\s+watching|obrigado\s+por\s+assistir|valeu\s+por\s+assistir|please\s+subscribe(?:\s+to\s+(?:the\s+)?channel)?|don't\s+forget\s+to\s+subscribe|like\s+and\s+subscribe|subscribe\s+to\s+(?:the\s+)?channel|subscribe(?:\s+now)?|inscreva-se(?:\s+no\s+canal)?|curta\s+e\s+se\s+inscreva|deixe\s+seu\s+like|see\s+you\s+in\s+the\s+next\s+(?:video|one)|at[eé]\s+o\s+pr[oó]ximo\s+v[ií]deo)[\s.!]*$",
                )
                .expect("hallucination 1"),
                Regex::new(
                    r"(?i)^(?:(?:https?://)?(?:www\.)?(?:amara|mooji|opensubtitles)\.(?:org|com|net))\b.*$",
                )
                .expect("hallucination 2"),
            ],
            timing_line: Regex::new(
                r"^\d{1,2}:\d{2}(?::\d{2})?[,\.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}(?::\d{2})?[,\.]\d{1,3}.*$",
            )
            .expect("timing_line"),
            srt_seq_num: Regex::new(r"^\d+$").expect("srt_seq_num"),
            inline_ts_start: Regex::new(r"^\[?\d{1,2}:\d{2}(?::\d{2})?(?:[,\.]\d{1,3})?\]?\s*")
                .expect("inline_ts_start"),
            inline_ts_bracket: Regex::new(r"\[\d{1,2}:\d{2}(?::\d{2})?(?:[,\.]\d{1,3})?\]")
                .expect("inline_ts_bracket"),
            speaker_prefix: Regex::new(
                r"^((?i:speaker\s*\d+)|[A-Z][\w'’.-]*(?:\s+[A-Z][\w'’.-]*){0,3})\s*:\s*(\S.*)$",
            )
            .expect("speaker_prefix"),
            right_comma: Regex::new(r"Right\s*,\s*").expect("right_comma"),
            fillers: fillers_spec
                .iter()
                .map(|&(p, r)| (Regex::new(p).expect("filler regex"), r))
                .collect(),
            double_comma: Regex::new(r",\s*,+").expect("double_comma"),
            comma_period: Regex::new(r",\s*\.").expect("comma_period"),
            multiple_spaces: Regex::new(r"[ \t]{2,}").expect("multiple_spaces"),
            empty_parens: Regex::new(r"\(\s*\)|\[\s*\]").expect("empty_parens"),
            blank_runs: Regex::new(r"\n{3,}").expect("blank_runs"),
        }
    })
}

fn has_inline_timestamp(s: &str, pats: &SpeechPatterns) -> bool {
    if pats.inline_ts_start.is_match(s) {
        return true;
    }
    for m in pats.inline_ts_bracket.find_iter(s) {
        if m.start() > 0 && s[..m.start()].chars().next_back().is_some_and(is_py_space) {
            return true;
        }
    }
    false
}

fn strip_inline_timestamps(s: &str, pats: &SpeechPatterns) -> String {
    let mut removals: Vec<(usize, usize)> = Vec::new();
    let start_end = if let Some(m) = pats.inline_ts_start.find(s) {
        removals.push((m.start(), m.end()));
        m.end()
    } else {
        0
    };
    for m in pats.inline_ts_bracket.find_iter(s) {
        if m.start() < start_end {
            continue;
        }
        if m.start() > 0 && s[..m.start()].chars().next_back().is_some_and(is_py_space) {
            removals.push((m.start(), m.end()));
        }
    }
    if removals.is_empty() {
        return s.to_string();
    }
    let mut out = String::with_capacity(s.len());
    let mut cursor = 0usize;
    for (a, b) in removals {
        out.push_str(&s[cursor..a]);
        cursor = b;
    }
    out.push_str(&s[cursor..]);
    out
}

/// Exact equivalent of `re.compile(r"(?:^|(?<=[.!?] ))Right\s*,\s*").sub("", s)`.
fn strip_right_comma(s: &str, pats: &SpeechPatterns) -> String {
    let mut out = String::with_capacity(s.len());
    let mut cursor = 0usize;
    let bytes = s.as_bytes();
    for m in pats.right_comma.find_iter(s) {
        let ok = m.start() == 0
            || (m.start() >= 2
                && bytes[m.start() - 1] == b' '
                && matches!(bytes[m.start() - 2], b'.' | b'!' | b'?'));
        if ok {
            out.push_str(&s[cursor..m.start()]);
            cursor = m.end();
        }
    }
    if cursor == 0 {
        return s.to_string();
    }
    out.push_str(&s[cursor..]);
    out
}

/// Exact equivalent of `re.compile(r"^[\s,;.-]+(?=[A-Za-z0-9])").sub("", s)`.
fn strip_leading_punct(s: &str) -> &str {
    let mut cut = 0usize;
    for (idx, ch) in s.char_indices() {
        if is_py_space(ch) || matches!(ch, ',' | ';' | '.' | '-') {
            cut = idx + ch.len_utf8();
        } else {
            break;
        }
    }
    if cut > 0 && s.as_bytes().get(cut).is_some_and(u8::is_ascii_alphanumeric) {
        &s[cut..]
    } else {
        s
    }
}

pub fn is_speech_transcript(text: &str) -> bool {
    if text.is_empty() || py_strip(text).is_empty() {
        return false;
    }
    let pats = patterns();

    if text.contains("-->")
        && py_splitlines(text)
            .into_iter()
            .any(|line| pats.timing_line.is_match(py_strip(line)))
    {
        return true;
    }

    if pats.audio_tags.is_match(text) {
        return true;
    }

    if has_inline_timestamp(text, pats) {
        return true;
    }

    let mut speaker_labels: FxHashSet<String> = FxHashSet::default();
    for line in text.split('\n') {
        let stripped = py_strip(line);
        if let Some(m) = pats.speaker_prefix.find(stripped) {
            if let Some((label, _)) = m.as_str().split_once(':') {
                speaker_labels.insert(py_strip(label).to_lowercase());
                if speaker_labels.len() >= 2 {
                    return true;
                }
            }
        }
    }

    let lowered = text.to_lowercase();
    let mut filler_signals = 0usize;
    for marker in [
        "tipo assim",
        "então assim",
        "quer dizer,",
        ", né?",
        " né?",
        "you know,",
        "basically,",
        "literally,",
        "subtitles by",
        "thank you for watching",
        "thanks for watching",
        "obrigado por assistir",
    ] {
        if lowered.contains(marker) {
            filler_signals += 1;
            if filler_signals >= 2 {
                return true;
            }
        }
    }

    false
}

fn clean_line_text(line: &str, pats: &SpeechPatterns) -> String {
    let cleaned = pats.audio_tags.replace_all(line, "");
    let mut cleaned = strip_inline_timestamps(&cleaned, pats);
    cleaned = strip_right_comma(&cleaned, pats);
    for (pat, repl) in &pats.fillers {
        if pat.is_match(&cleaned) {
            cleaned = pat.replace_all(&cleaned, *repl).into_owned();
        }
    }
    let cleaned = pats.double_comma.replace_all(&cleaned, ",");
    let cleaned = pats.comma_period.replace_all(&cleaned, ".");
    let cleaned = pats.empty_parens.replace_all(&cleaned, "");
    let cleaned = pats.multiple_spaces.replace_all(&cleaned, " ");
    let cleaned = py_strip(&cleaned);
    let cleaned = strip_leading_punct(cleaned);
    py_strip(cleaned).to_string()
}

pub fn clean_speech_transcript(text: &str) -> String {
    if text.is_empty() || py_strip(text).is_empty() {
        return text.to_string();
    }
    let pats = patterns();

    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let raw_lines: Vec<&str> = normalized.split('\n').collect();
    let (all_ranges, blocks) = extract_protected_regions(&raw_lines);
    let prefix = placeholder_prefix(&normalized);

    let mut range_map: FxHashMap<usize, (usize, usize)> = FxHashMap::default();
    for (block_idx, &(start, end)) in all_ranges.iter().enumerate() {
        range_map.insert(start, (end, block_idx));
    }

    let mut processed_lines: Vec<String> = Vec::new();
    let mut line_idx = 0usize;
    let n = raw_lines.len();
    let mut last_speaker: Option<String> = None;

    while line_idx < n {
        if let Some(&(end, block_idx)) = range_map.get(&line_idx) {
            processed_lines.push(format!("{prefix}{block_idx}__\x00"));
            last_speaker = None;
            line_idx = end + 1;
            continue;
        }

        let stripped = py_strip(raw_lines[line_idx]);

        if pats.srt_seq_num.is_match(stripped)
            && line_idx + 1 < n
            && pats.timing_line.is_match(py_strip(raw_lines[line_idx + 1]))
        {
            line_idx += 1;
            continue;
        }

        if pats.timing_line.is_match(stripped) || stripped == "WEBVTT" {
            line_idx += 1;
            continue;
        }

        if pats.hallucinations.iter().any(|p| p.is_match(stripped)) {
            line_idx += 1;
            continue;
        }

        let stripped_owned = pats.audio_tags.replace_all(stripped, "");
        let stripped = py_strip(&stripped_owned);
        if stripped.is_empty() {
            line_idx += 1;
            continue;
        }

        if let Some(caps) = pats.speaker_prefix.captures(stripped) {
            let speaker_label = py_strip(caps.get(1).map_or("", |m| m.as_str()));
            let content = py_strip(caps.get(2).map_or("", |m| m.as_str()));
            let cleaned_content = clean_line_text(content, pats);
            if cleaned_content.is_empty() {
                line_idx += 1;
                continue;
            }
            let same = last_speaker
                .as_deref()
                .is_some_and(|prev| speaker_label.to_lowercase() == prev.to_lowercase());
            if same && !processed_lines.is_empty() {
                if let Some(last) = processed_lines.last_mut() {
                    last.push(' ');
                    last.push_str(&cleaned_content);
                }
            } else {
                last_speaker = Some(speaker_label.to_string());
                processed_lines.push(format!("{speaker_label}: {cleaned_content}"));
            }
        } else {
            let cleaned_content = clean_line_text(stripped, pats);
            if !cleaned_content.is_empty() {
                if last_speaker.is_some() && !processed_lines.is_empty() {
                    if let Some(last) = processed_lines.last_mut() {
                        last.push(' ');
                        last.push_str(&cleaned_content);
                    }
                } else {
                    processed_lines.push(cleaned_content);
                }
            }
        }

        line_idx += 1;
    }

    let joined = processed_lines.join("\n");
    let joined = pats.blank_runs.replace_all(&joined, "\n\n");
    let mut joined = joined.trim_matches('\n').to_string();
    for (block_idx, block) in blocks.iter().enumerate() {
        let ph = format!("{prefix}{block_idx}__\x00");
        joined = joined.replace(&ph, block);
    }
    joined
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_speech_detect_and_clean() {
        let raw = "1\n00:00:01,000 --> 00:00:02,000\n[Music]\nSpeaker 1: Um, the cache, uh, is cold.\nSpeaker 2: Right, I mean, we should fix it.\nThank you for watching!";
        assert!(is_speech_transcript(raw));
        let cleaned = clean_speech_transcript(raw);
        assert!(cleaned.contains("Speaker 1: the cache is cold."));
        assert!(cleaned.contains("Speaker 2: we should fix it."));
        assert!(!cleaned.contains("[Music]"));
        assert!(!cleaned.contains("Thank you for watching"));
    }

    #[test]
    fn test_prose_with_clock_times_not_transcript() {
        let log = "The deployment completed at 09:00 UTC.\n\nSent from my iPhone\n";
        assert!(!is_speech_transcript(log));
    }
}
