"""Optional zero-overhead ctypes bridge to the Rust `lcc_rs` accelerator.

Gracefully returns ``None`` whenever the compiled shared library is absent, cannot be
loaded, or ``LCC_DISABLE_RUST=1`` is set — leaving the pure-Python implementation 100%
intact as a fail-safe fallback.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_DISABLE_ENV = "LCC_DISABLE_RUST"
_LIB_ENV = "LCC_RUST_LIB"
_N_FEATURES = 50
_NONE_LEN = 0xFFFF_FFFF
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1
_SIZE_T_MAX = (1 << (ctypes.sizeof(ctypes.c_size_t) * 8)) - 1

_HDR_PACK = struct.Struct("<qBIIII").pack
_U32_PACK = struct.Struct("<I").pack

# Cached CDLL handle: None = not tried yet, False = unavailable, CDLL = loaded.
_CACHED_LIB: ctypes.CDLL | bool | None = None
_CACHED_MODEL_SHA256: str | None = None


def is_disabled() -> bool:
    """Return True when Rust acceleration is explicitly disabled via ``LCC_DISABLE_RUST``."""
    return os.environ.get(_DISABLE_ENV, "").strip().lower() in ("1", "true", "yes")


def _default_lib_name() -> str:
    if sys.platform == "darwin":
        return "liblcc_rs.dylib"
    if sys.platform == "win32":
        return "lcc_rs.dll"
    return "liblcc_rs.so"


def _candidate_lib_paths() -> list[Path]:
    paths: list[Path] = []
    override = os.environ.get(_LIB_ENV)
    if override:
        paths.append(Path(override))
    lib_name = _default_lib_name()
    # Repo layout: <repo>/src/lcc/_rust_accel.py -> <repo>/rust/target/release/<lib>
    repo_root = Path(__file__).resolve().parents[2]
    paths.append(repo_root / "rust" / "target" / "release" / lib_name)
    # Package-adjacent fallback if bundled in a wheel/local install
    paths.append(Path(__file__).resolve().parent / lib_name)
    return paths


def binary_path() -> Path | None:
    """Path to the compiled ``lcc-rs`` CLI binary if present."""
    exe = "lcc-rs.exe" if sys.platform == "win32" else "lcc-rs"
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / "rust" / "target" / "release" / exe
    return candidate if candidate.is_file() else None


def _configure_signatures(lib: ctypes.CDLL) -> ctypes.CDLL:
    c_u8_p = ctypes.POINTER(ctypes.c_uint8)
    c_f64_p = ctypes.POINTER(ctypes.c_double)
    c_size_p = ctypes.POINTER(ctypes.c_size_t)

    lib.lcc_rs_version.argtypes = []
    lib.lcc_rs_version.restype = ctypes.c_char_p

    lib.lcc_rs_model_sha256.argtypes = []
    lib.lcc_rs_model_sha256.restype = ctypes.c_char_p

    lib.lcc_rs_free_bytes.argtypes = [c_u8_p, ctypes.c_size_t]
    lib.lcc_rs_free_bytes.restype = None

    lib.lcc_rs_deduplicate_paragraphs.argtypes = [
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.c_uint8,
        ctypes.c_double,
        ctypes.c_size_t,
        ctypes.c_int64,
        ctypes.POINTER(c_u8_p),
        c_size_p,
        c_size_p,
        c_size_p,
        c_size_p,
        c_size_p,
        c_u8_p,
    ]
    lib.lcc_rs_deduplicate_paragraphs.restype = ctypes.c_int32

    lib.lcc_rs_specialist_raw.argtypes = [c_f64_p, ctypes.c_size_t, c_f64_p]
    lib.lcc_rs_specialist_raw.restype = ctypes.c_int32

    lib.lcc_rs_specialist_featurize.argtypes = [
        ctypes.c_char_p,
        ctypes.c_size_t,
        c_f64_p,
        ctypes.c_size_t,
    ]
    lib.lcc_rs_specialist_featurize.restype = ctypes.c_int32

    lib.lcc_rs_specialist_score_and_floor.argtypes = [
        ctypes.c_char_p,
        ctypes.c_size_t,
        c_f64_p,
        c_u8_p,
        ctypes.c_size_t,
    ]
    lib.lcc_rs_specialist_score_and_floor.restype = ctypes.c_int32
    return lib


def _get_lib() -> ctypes.CDLL | None:
    global _CACHED_LIB
    if is_disabled():
        return None
    if _CACHED_LIB is False:
        return None
    if isinstance(_CACHED_LIB, ctypes.CDLL):
        return _CACHED_LIB

    for path in _candidate_lib_paths():
        if not path.is_file():
            continue
        try:
            lib = _configure_signatures(ctypes.CDLL(str(path)))
        except (OSError, AttributeError):
            continue
        _CACHED_LIB = lib
        return lib

    _CACHED_LIB = False
    return None


def _model_sha256(lib: ctypes.CDLL) -> str | None:
    global _CACHED_MODEL_SHA256
    if _CACHED_MODEL_SHA256 is None:
        raw = lib.lcc_rs_model_sha256()
        if not raw:
            return None
        _CACHED_MODEL_SHA256 = raw.decode("ascii", errors="strict")
    return _CACHED_MODEL_SHA256


def embedded_model_sha256() -> str | None:
    """Return the SHA-256 hex digest of the Rust library's embedded model, or ``None``."""
    lib = _get_lib()
    if lib is None:
        return None
    return _model_sha256(lib)


def is_available() -> bool:
    """Return True when the Rust accelerator library is loaded and active."""
    return _get_lib() is not None


def reset_cache() -> None:
    """Clear the cached CDLL lookup (primarily for tests)."""
    global _CACHED_LIB, _CACHED_MODEL_SHA256
    _CACHED_LIB = None
    _CACHED_MODEL_SHA256 = None


def deduplicate_paragraphs(
    text: str,
    remove_near_duplicates: bool,
    similarity_threshold: float,
    min_near_dup_chars: int,
    budget: int,
) -> tuple[str, int, int, int, int, bool] | None:
    """Rust fast path for ``deduplicate_paragraphs``; returns ``None`` to fall back."""
    lib = _get_lib()
    if lib is None:
        return None
    if not (_I64_MIN <= budget <= _I64_MAX):
        return None
    if min_near_dup_chars > _SIZE_T_MAX:
        return None
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        return None

    out_ptr = ctypes.POINTER(ctypes.c_uint8)()
    out_len = ctypes.c_size_t(0)
    out_before = ctypes.c_size_t(0)
    out_after = ctypes.c_size_t(0)
    out_exact = ctypes.c_size_t(0)
    out_near = ctypes.c_size_t(0)
    out_exhausted = ctypes.c_uint8(0)

    rc = lib.lcc_rs_deduplicate_paragraphs(
        raw,
        len(raw),
        1 if remove_near_duplicates else 0,
        float(similarity_threshold),
        max(0, int(min_near_dup_chars)),
        int(budget),
        ctypes.byref(out_ptr),
        ctypes.byref(out_len),
        ctypes.byref(out_before),
        ctypes.byref(out_after),
        ctypes.byref(out_exact),
        ctypes.byref(out_near),
        ctypes.byref(out_exhausted),
    )
    if rc != 0:
        return None

    try:
        result_bytes = ctypes.string_at(out_ptr, out_len.value) if out_len.value else b""
        result_text = result_bytes.decode("utf-8")
    finally:
        lib.lcc_rs_free_bytes(out_ptr, out_len.value)

    return (
        result_text,
        out_before.value,
        out_after.value,
        out_exact.value,
        out_near.value,
        bool(out_exhausted.value),
    )


def _encode_specialist_payload(
    goal: str, texts: Sequence[str], meta: Sequence[Any]
) -> bytes | None:
    try:
        goal_b = goal.encode("utf-8")
        parts: list[bytes] = [_U32_PACK(len(goal_b)), goal_b, _U32_PACK(len(texts))]
        append = parts.append
        pack_hdr = _HDR_PACK
        for t, m in zip(texts, meta, strict=True):
            tb = t.encode("utf-8")
            role = m.role
            kind = m.kind
            tool = m.tool
            if role is None:
                rb = b""
                rl = _NONE_LEN
            else:
                rb = role.encode("utf-8")
                rl = len(rb)
                if rl >= _NONE_LEN:
                    return None
            if kind is None:
                kb = b""
                kl = _NONE_LEN
            else:
                kb = kind.encode("utf-8")
                kl = len(kb)
                if kl >= _NONE_LEN:
                    return None
            if tool is None:
                tlb = b""
                tl = _NONE_LEN
            else:
                tlb = tool.encode("utf-8")
                tl = len(tlb)
                if tl >= _NONE_LEN:
                    return None
            append(pack_hdr(int(m.message_index), 1 if m.starts_part else 0, rl, kl, tl, len(tb)))
            if rb:
                append(rb)
            if kb:
                append(kb)
            if tlb:
                append(tlb)
            if tb:
                append(tb)
        return b"".join(parts)
    except (UnicodeEncodeError, struct.error, AttributeError, TypeError, ValueError):
        return None


def specialist_raw(
    rows: Sequence[Sequence[float]], *, expected_sha256: str
) -> list[float] | None:
    """Rust fast path for ``SpecialistJudge.raw(rows)`` on the built-in v3 model."""
    lib = _get_lib()
    if lib is None or _model_sha256(lib) != expected_sha256:
        return None
    n = len(rows)
    if n == 0:
        return []
    flat = array("d")
    for row in rows:
        if len(row) != _N_FEATURES:
            return None
        flat.extend(row)
    out = array("d", [0.0]) * n
    in_buf = (ctypes.c_double * (n * _N_FEATURES)).from_buffer(flat)
    out_buf = (ctypes.c_double * n).from_buffer(out)
    rc = lib.lcc_rs_specialist_raw(in_buf, n, out_buf)
    if rc != 0:
        return None
    return out.tolist()


def specialist_featurize(
    goal: str, texts: Sequence[str], meta: Sequence[Any]
) -> list[list[float]] | None:
    """Rust fast path for ``specialist.featurize(goal, texts, meta)``."""
    lib = _get_lib()
    if lib is None:
        return None
    n = len(texts)
    if n == 0:
        return []
    payload = _encode_specialist_payload(goal, texts, meta)
    if payload is None:
        return None
    out = array("d", [0.0]) * (n * _N_FEATURES)
    out_buf = (ctypes.c_double * (n * _N_FEATURES)).from_buffer(out)
    rc = lib.lcc_rs_specialist_featurize(payload, len(payload), out_buf, n)
    if rc != 0:
        return None
    return [out[i : i + _N_FEATURES].tolist() for i in range(0, n * _N_FEATURES, _N_FEATURES)]


def specialist_score_and_floor(
    goal: str, texts: Sequence[str], meta: Sequence[Any], *, expected_sha256: str
) -> tuple[list[float], list[bool]] | None:
    """Rust fast path for ``SpecialistJudge.score_and_floor(goal, texts, meta)``."""
    lib = _get_lib()
    if lib is None or _model_sha256(lib) != expected_sha256:
        return None
    n = len(texts)
    if n == 0:
        return [], []
    payload = _encode_specialist_payload(goal, texts, meta)
    if payload is None:
        return None
    scores = array("d", [0.0]) * n
    floor_bytes = bytearray(n)
    scores_buf = (ctypes.c_double * n).from_buffer(scores)
    floor_buf = (ctypes.c_uint8 * n).from_buffer(floor_bytes)
    rc = lib.lcc_rs_specialist_score_and_floor(payload, len(payload), scores_buf, floor_buf, n)
    if rc != 0:
        return None
    return scores.tolist(), [bool(b) for b in floor_bytes]
