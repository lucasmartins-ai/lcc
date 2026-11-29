//! `lcc_rs`: high-performance Rust engine for Local Context Compiler (LCC) deterministic paths
//! plus zero-overhead C-ABI (`cdylib`) FFI exports for Python `ctypes`.

pub mod cleaning;
pub mod py_compat;
pub mod seq_matcher;
pub mod specialist;

use std::ffi::{c_char, CString};
use std::mem::{align_of, size_of};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::slice;
use std::sync::OnceLock;

use crate::cleaning::deduplicate::deduplicate_paragraphs;
use crate::specialist::featurize::{featurize, BlockMeta, N_FEATURES};
use crate::specialist::model::{embedded_model_sha256_hex, SpecialistModel};

const VERSION_CSTR: &[u8] = concat!(env!("CARGO_PKG_VERSION"), "\0").as_bytes();
/// Minimum serialized wire size per block header in `decode_specialist_payload`:
/// i64 message_index (8) + u8 starts_part (1) + 4 * u32 lengths (16) = 25 bytes.
const MIN_BLOCK_WIRE_BYTES: usize = 8 + 1 + 4 * 4;

#[inline]
fn validate_byte_slice_const(ptr: *const u8, len: usize) -> Result<(), i32> {
    if len > isize::MAX as usize {
        return Err(4);
    }
    if len > 0 && ptr.is_null() {
        return Err(2);
    }
    Ok(())
}

#[inline]
fn validate_byte_slice_mut(ptr: *mut u8, len: usize) -> Result<(), i32> {
    validate_byte_slice_const(ptr as *const u8, len)
}

#[inline]
fn validate_f64_slice_const(ptr: *const f64, count: usize) -> Result<(), i32> {
    let byte_len = count.checked_mul(size_of::<f64>()).ok_or(4)?;
    if byte_len > isize::MAX as usize {
        return Err(4);
    }
    if count > 0 {
        if ptr.is_null() {
            return Err(2);
        }
        if (ptr as usize) % align_of::<f64>() != 0 {
            return Err(5);
        }
    }
    Ok(())
}

#[inline]
fn validate_f64_slice_mut(ptr: *mut f64, count: usize) -> Result<(), i32> {
    validate_f64_slice_const(ptr as *const f64, count)
}

/// Return the crate version as a static null-terminated UTF-8 C string.
#[no_mangle]
pub extern "C" fn lcc_rs_version() -> *const c_char {
    VERSION_CSTR.as_ptr() as *const c_char
}

/// Return the SHA-256 hex digest of the compile-time embedded `specialist_v3.json` bytes
/// as a static null-terminated UTF-8 C string.
#[no_mangle]
pub extern "C" fn lcc_rs_model_sha256() -> *const c_char {
    static SHA_CSTR: OnceLock<CString> = OnceLock::new();
    SHA_CSTR
        .get_or_init(|| {
            CString::new(embedded_model_sha256_hex()).expect("hex digest contains no NUL bytes")
        })
        .as_ptr()
}

/// Free a byte buffer allocated by `lcc_rs_*` FFI functions.
///
/// # Safety
/// `ptr` and `len` must come from an `lcc_rs_*` output buffer and be freed at most once.
#[no_mangle]
pub unsafe extern "C" fn lcc_rs_free_bytes(ptr: *mut u8, len: usize) {
    if !ptr.is_null() {
        let slice_ptr = std::ptr::slice_from_raw_parts_mut(ptr, len);
        drop(Box::from_raw(slice_ptr));
    }
}

/// Deduplicate paragraphs over a UTF-8 byte buffer.
/// Returns `0` on success, non-zero on error.
///
/// # Safety
/// Caller must pass valid pointers matching the declared lengths/output locations.
#[no_mangle]
pub unsafe extern "C" fn lcc_rs_deduplicate_paragraphs(
    text_ptr: *const u8,
    text_len: usize,
    remove_near_duplicates: u8,
    similarity_threshold: f64,
    min_near_dup_chars: usize,
    budget: i64,
    out_text_ptr: *mut *mut u8,
    out_text_len: *mut usize,
    out_before: *mut usize,
    out_after: *mut usize,
    out_exact: *mut usize,
    out_near: *mut usize,
    out_exhausted: *mut u8,
) -> i32 {
    let res = catch_unwind(AssertUnwindSafe(|| -> Result<(), i32> {
        if out_text_ptr.is_null()
            || out_text_len.is_null()
            || out_before.is_null()
            || out_after.is_null()
            || out_exact.is_null()
            || out_near.is_null()
            || out_exhausted.is_null()
        {
            return Err(1);
        }
        validate_byte_slice_const(text_ptr, text_len)?;
        let input_bytes = if text_len == 0 {
            &[]
        } else {
            slice::from_raw_parts(text_ptr, text_len)
        };
        let text = std::str::from_utf8(input_bytes).map_err(|_| 3)?;

        let dedup = deduplicate_paragraphs(
            text,
            remove_near_duplicates != 0,
            similarity_threshold,
            min_near_dup_chars,
            budget,
        );

        let boxed: Box<[u8]> = dedup.text.into_bytes().into_boxed_slice();
        let len = boxed.len();
        let raw_ptr = Box::into_raw(boxed) as *mut u8;

        *out_text_ptr = raw_ptr;
        *out_text_len = len;
        *out_before = dedup.metrics.paragraphs_before;
        *out_after = dedup.metrics.paragraphs_after;
        *out_exact = dedup.metrics.duplicates_removed;
        *out_near = dedup.metrics.near_duplicates_removed;
        *out_exhausted = u8::from(dedup.near_duplicate_budget_exhausted);
        Ok(())
    }));

    match res {
        Ok(Ok(())) => 0,
        Ok(Err(code)) => code,
        Err(_) => -1,
    }
}

/// Evaluate `SpecialistModel::builtin().raw(rows)` over a flat `n_rows * 50` `f64` array.
///
/// # Safety
/// `rows_ptr` must hold `n_rows * 50` aligned `f64` values and `out_scores` must hold `n_rows` aligned `f64`s.
#[no_mangle]
pub unsafe extern "C" fn lcc_rs_specialist_raw(
    rows_ptr: *const f64,
    n_rows: usize,
    out_scores: *mut f64,
) -> i32 {
    let res = catch_unwind(AssertUnwindSafe(|| -> Result<(), i32> {
        if n_rows == 0 {
            return Ok(());
        }
        let total = n_rows.checked_mul(N_FEATURES).ok_or(4)?;
        validate_f64_slice_const(rows_ptr, total)?;
        validate_f64_slice_mut(out_scores, n_rows)?;

        let flat = slice::from_raw_parts(rows_ptr, total);
        let mut rows: Vec<[f64; N_FEATURES]> = Vec::with_capacity(n_rows);
        for chunk in flat.chunks_exact(N_FEATURES) {
            let mut arr = [0.0f64; N_FEATURES];
            arr.copy_from_slice(chunk);
            rows.push(arr);
        }
        let scores = SpecialistModel::builtin().raw(&rows);
        let out = slice::from_raw_parts_mut(out_scores, n_rows);
        out.copy_from_slice(&scores);
        Ok(())
    }));

    match res {
        Ok(Ok(())) => 0,
        Ok(Err(code)) => code,
        Err(_) => -1,
    }
}

struct BinaryCursor<'a> {
    buf: &'a [u8],
    pos: usize,
}

impl<'a> BinaryCursor<'a> {
    fn new(buf: &'a [u8]) -> Self {
        Self { buf, pos: 0 }
    }

    #[inline]
    fn remaining(&self) -> usize {
        self.buf.len() - self.pos
    }

    #[inline]
    fn take_bytes(&mut self, len: usize) -> Result<&'a [u8], i32> {
        let end = self.pos.checked_add(len).ok_or(10)?;
        if end > self.buf.len() {
            return Err(10);
        }
        let slice = &self.buf[self.pos..end];
        self.pos = end;
        Ok(slice)
    }

    fn read_u8(&mut self) -> Result<u8, i32> {
        Ok(self.take_bytes(1)?[0])
    }

    fn read_u32(&mut self) -> Result<u32, i32> {
        let bytes = self.take_bytes(4)?;
        Ok(u32::from_le_bytes(bytes.try_into().unwrap()))
    }

    fn read_i64(&mut self) -> Result<i64, i32> {
        let bytes = self.take_bytes(8)?;
        Ok(i64::from_le_bytes(bytes.try_into().unwrap()))
    }

    fn read_str(&mut self, len: usize) -> Result<&'a str, i32> {
        let bytes = self.take_bytes(len).map_err(|_| 11)?;
        std::str::from_utf8(bytes).map_err(|_| 12)
    }

    fn read_opt_str(&mut self, len: u32) -> Result<Option<String>, i32> {
        if len == u32::MAX {
            Ok(None)
        } else {
            Ok(Some(self.read_str(len as usize)?.to_string()))
        }
    }
}

/// Binary wire format for `(goal, texts, meta)`:
/// - `u32 LE` goal_len + goal UTF-8 bytes
/// - `u32 LE` n_blocks (must equal `expected_n_blocks` and fit in remaining buffer)
/// - For each block:
///   - `i64 LE` message_index
///   - `u8` starts_part (0 or 1)
///   - `u32 LE` role_len (`u32::MAX` => None)
///   - `u32 LE` kind_len (`u32::MAX` => None)
///   - `u32 LE` tool_len (`u32::MAX` => None)
///   - `u32 LE` text_len
///   - role bytes (if present), kind bytes (if present), tool bytes (if present), text bytes
pub(crate) fn decode_specialist_payload<'a>(
    buf: &'a [u8],
    expected_n_blocks: usize,
) -> Result<(&'a str, Vec<&'a str>, Vec<BlockMeta>), i32> {
    let mut cur = BinaryCursor::new(buf);
    let goal_len = cur.read_u32()? as usize;
    let goal = cur.read_str(goal_len)?;
    let n_blocks = cur.read_u32()? as usize;

    if n_blocks != expected_n_blocks {
        return Err(14);
    }
    let min_needed = n_blocks.checked_mul(MIN_BLOCK_WIRE_BYTES).ok_or(15)?;
    if cur.remaining() < min_needed {
        return Err(15);
    }

    let mut texts = Vec::with_capacity(n_blocks);
    let mut meta = Vec::with_capacity(n_blocks);

    for _ in 0..n_blocks {
        let message_index = cur.read_i64()?;
        let starts_part = cur.read_u8()? != 0;
        let role_len = cur.read_u32()?;
        let kind_len = cur.read_u32()?;
        let tool_len = cur.read_u32()?;
        let text_len = cur.read_u32()? as usize;

        let role = cur.read_opt_str(role_len)?;
        let kind = cur.read_opt_str(kind_len)?;
        let tool = cur.read_opt_str(tool_len)?;
        let text = cur.read_str(text_len)?;

        texts.push(text);
        meta.push(BlockMeta {
            message_index,
            role,
            kind,
            tool,
            starts_part,
        });
    }

    if cur.pos != buf.len() {
        return Err(13);
    }
    Ok((goal, texts, meta))
}

/// Run `featurize(goal, texts, meta)` from the binary wire payload and write `n_blocks * 50` `f64`s.
///
/// # Safety
/// `payload_ptr` must hold `payload_len` bytes; `out_rows` must hold `n_blocks * 50` aligned `f64`s.
#[no_mangle]
pub unsafe extern "C" fn lcc_rs_specialist_featurize(
    payload_ptr: *const u8,
    payload_len: usize,
    out_rows: *mut f64,
    n_blocks: usize,
) -> i32 {
    let res = catch_unwind(AssertUnwindSafe(|| -> Result<(), i32> {
        if n_blocks == 0 {
            return Ok(());
        }
        let total = n_blocks.checked_mul(N_FEATURES).ok_or(4)?;
        validate_byte_slice_const(payload_ptr, payload_len)?;
        validate_f64_slice_mut(out_rows, total)?;
        if payload_len == 0 {
            return Err(10);
        }

        let buf = slice::from_raw_parts(payload_ptr, payload_len);
        let (goal, texts, meta) = decode_specialist_payload(buf, n_blocks)?;
        let rows = featurize(goal, &texts, &meta);
        let out = slice::from_raw_parts_mut(out_rows, total);
        for (i, row) in rows.iter().enumerate() {
            out[i * N_FEATURES..(i + 1) * N_FEATURES].copy_from_slice(row);
        }
        Ok(())
    }));

    match res {
        Ok(Ok(())) => 0,
        Ok(Err(code)) => code,
        Err(_) => -1,
    }
}

/// Run full `SpecialistModel::builtin().score_and_floor(goal, texts, meta)` from the binary
/// wire payload, writing `n_blocks` scores (`f64`) and `n_blocks` floor booleans (`u8`).
///
/// # Safety
/// `payload_ptr` must hold `payload_len` bytes; `out_scores` must hold `n_blocks` aligned `f64`s;
/// `out_floor` must hold `n_blocks` `u8`s.
#[no_mangle]
pub unsafe extern "C" fn lcc_rs_specialist_score_and_floor(
    payload_ptr: *const u8,
    payload_len: usize,
    out_scores: *mut f64,
    out_floor: *mut u8,
    n_blocks: usize,
) -> i32 {
    let res = catch_unwind(AssertUnwindSafe(|| -> Result<(), i32> {
        if n_blocks == 0 {
            return Ok(());
        }
        validate_byte_slice_const(payload_ptr, payload_len)?;
        validate_f64_slice_mut(out_scores, n_blocks)?;
        validate_byte_slice_mut(out_floor, n_blocks)?;
        if payload_len == 0 {
            return Err(10);
        }

        let buf = slice::from_raw_parts(payload_ptr, payload_len);
        let (goal, texts, meta) = decode_specialist_payload(buf, n_blocks)?;
        let (scores, floor) = SpecialistModel::builtin().score_and_floor(goal, &texts, &meta);
        let out_s = slice::from_raw_parts_mut(out_scores, n_blocks);
        let out_f = slice::from_raw_parts_mut(out_floor, n_blocks);
        out_s.copy_from_slice(&scores);
        for (dst, src) in out_f.iter_mut().zip(floor.into_iter()) {
            *dst = u8::from(src);
        }
        Ok(())
    }));

    match res {
        Ok(Ok(())) => 0,
        Ok(Err(code)) => code,
        Err(_) => -1,
    }
}

#[cfg(test)]
mod ffi_tests {
    use super::*;
    use std::ffi::CStr;

    #[test]
    fn test_model_sha256_matches_pinned_specialist_v3_digest() {
        let ptr = lcc_rs_model_sha256();
        assert!(!ptr.is_null());
        let hex = unsafe { CStr::from_ptr(ptr) }.to_str().unwrap();
        assert_eq!(
            hex,
            "219cd798d47f39d18249597892c92f0772d7946ed59610d5b86b8500fa1b51f7"
        );
    }

    #[test]
    fn test_malformed_wire_n_blocks_rejected_without_oom() {
        // 8-byte buffer: goal_len = 0, n_blocks = u32::MAX (would attempt ~400 GiB alloc if unchecked)
        let mut buf = Vec::new();
        buf.extend_from_slice(&0u32.to_le_bytes());
        buf.extend_from_slice(&u32::MAX.to_le_bytes());

        // Mismatch against caller expected_n_blocks
        assert_eq!(decode_specialist_payload(&buf, 1).unwrap_err(), 14);
        // Even if caller also passes u32::MAX, remaining byte check rejects before allocation
        assert_eq!(
            decode_specialist_payload(&buf, u32::MAX as usize).unwrap_err(),
            15
        );

        // Overflowing goal_len (u32::MAX in a 4-byte buffer) must not panic or wrap
        let huge_goal = u32::MAX.to_le_bytes();
        assert_eq!(decode_specialist_payload(&huge_goal, 0).unwrap_err(), 11);
    }

    #[test]
    fn test_ffi_overflow_and_alignment_checks() {
        let mut out = [0.0f64; 1];
        // n_rows * N_FEATURES overflows usize
        let rc = unsafe { lcc_rs_specialist_raw(out.as_ptr(), usize::MAX, out.as_mut_ptr()) };
        assert_eq!(rc, 4);

        // Misaligned f64 pointer (offset by 1 byte from an 8-byte-aligned buffer) rejected cleanly
        #[repr(align(8))]
        struct AlignedBuf([u8; 416]);
        let raw_bytes = AlignedBuf([0u8; 416]);
        let misaligned = unsafe { raw_bytes.0.as_ptr().add(1) as *const f64 };
        let rc_align = unsafe { lcc_rs_specialist_raw(misaligned, 1, out.as_mut_ptr()) };
        assert_eq!(rc_align, 5);

        // Oversized byte length > isize::MAX rejected
        let mut out_ptr: *mut u8 = std::ptr::null_mut();
        let mut out_len = 0usize;
        let mut b = 0usize;
        let mut a = 0usize;
        let mut e = 0usize;
        let mut n = 0usize;
        let mut ex = 0u8;
        let rc_len = unsafe {
            lcc_rs_deduplicate_paragraphs(
                raw_bytes.0.as_ptr(),
                (isize::MAX as usize) + 1,
                1,
                0.95,
                40,
                12_000_000,
                &mut out_ptr,
                &mut out_len,
                &mut b,
                &mut a,
                &mut e,
                &mut n,
                &mut ex,
            )
        };
        assert_eq!(rc_len, 4);
    }

    #[test]
    fn test_dedup_negative_min_i64_budget_does_not_underflow() {
        let text = "The quick brown fox jumps over the lazy dog near the river bank.\n\n\
                    The quick brown fox jumps over the lazy dog near the river banks.";
        let res = deduplicate_paragraphs(text, true, 0.95, 40, i64::MIN);
        assert!(res.near_duplicate_budget_exhausted);
        assert_eq!(res.metrics.paragraphs_after, 2);
        assert_eq!(res.metrics.near_duplicates_removed, 0);
    }
}
