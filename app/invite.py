"""Invite-code helpers: generate, normalize and hash codes.

A code is a random 96-bit hex string.  It is shown to the operator once and
only its SHA-256 hash is stored in ``invite_codes``; the plaintext never
reaches the database.
"""

from __future__ import annotations

import hashlib
import re
import secrets

CODE_HEX_LEN = 24
_CODE_RE = re.compile(r"^[0-9a-f]{%d}$" % CODE_HEX_LEN)


def generate_code() -> str:
    """Return a new canonical code: 24 lowercase hex chars (96 bits)."""
    return secrets.token_hex(CODE_HEX_LEN // 2)


def normalize_code(raw: str) -> str:
    """Accept grouped / uppercase / padded input, return canonical lowercase hex."""
    return re.sub(r"[\s-]+", "", str(raw or "")).lower()


def code_is_valid(raw: str) -> bool:
    return bool(_CODE_RE.fullmatch(normalize_code(raw)))


def hash_code(raw: str) -> str:
    return hashlib.sha256(normalize_code(raw).encode("utf-8")).hexdigest()


def format_code(code: str) -> str:
    """Group a canonical code for humans: a1b2-c3d4-..."""
    code = normalize_code(code)
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))
