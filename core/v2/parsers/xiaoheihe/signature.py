"""Build the signature parameters used by Xiaoheihe API requests."""

import hashlib
import random
import time

_CHAR_TABLE = "AB45STUVWZEFGJ6CH01D237IXYPQRKLMN89"


def sign_path(path: str) -> dict[str, str | int]:
    """Build the signature query parameters for a Xiaoheihe API path.

    Args:
        path: API path to sign.

    Returns:
        The signature, request timestamp, and nonce.
    """
    now = int(time.time())
    nonce = hashlib.md5((str(now) + str(random.random())).encode()).hexdigest().upper()
    hkey = _ov(path, now + 1, nonce)
    return {"hkey": hkey, "_time": now, "nonce": nonce}


def _ov(path: str, ts: int, nonce: str) -> str:
    path = "/" + "/".join(p for p in path.split("/") if p) + "/"
    interleaved = _interleave(
        [
            _av(str(ts), -2),
            _sv(path),
            _sv(nonce),
        ]
    )[:20]
    md5_hex = hashlib.md5(interleaved.encode()).hexdigest()
    prefix = _av(md5_hex[:5], -4)
    suffix = str(sum(_mix_columns([ord(c) for c in md5_hex[-6:]])) % 100).zfill(2)
    return prefix + suffix


def _av(text: str, cut: int) -> str:
    table = _CHAR_TABLE[:cut]
    return "".join(table[ord(c) % len(table)] for c in text)


def _sv(text: str) -> str:
    return "".join(_CHAR_TABLE[ord(c) % len(_CHAR_TABLE)] for c in text)


def _interleave(parts: list[str]) -> str:
    result: list[str] = []
    max_len = max(len(part) for part in parts)
    for i in range(max_len):
        for part in parts:
            if i < len(part):
                result.append(part[i])
    return "".join(result)


def _xtime(value: int) -> int:
    return ((value << 1) ^ 27) & 0xFF if value & 128 else value << 1


def _mul3(value: int) -> int:
    return _xtime(value) ^ value


def _mul6(value: int) -> int:
    return _mul3(_xtime(value))


def _mul12(value: int) -> int:
    return _mul6(_mul3(_xtime(value)))


def _mul14(value: int) -> int:
    return _mul12(value) ^ _mul6(value) ^ _mul3(value)


def _mix_columns(col: list[int]) -> list[int]:
    values = list(col)
    while len(values) < 4:
        values.append(0)
    mixed = [
        _mul14(values[0]) ^ _mul12(values[1]) ^ _mul6(values[2]) ^ _mul3(values[3]),
        _mul3(values[0]) ^ _mul14(values[1]) ^ _mul12(values[2]) ^ _mul6(values[3]),
        _mul6(values[0]) ^ _mul3(values[1]) ^ _mul14(values[2]) ^ _mul12(values[3]),
        _mul12(values[0]) ^ _mul6(values[1]) ^ _mul3(values[2]) ^ _mul14(values[3]),
    ]
    if len(values) > 4:
        mixed.extend(values[4:])
    return mixed
