import base64
import binascii
import csv
import difflib
import errno
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import string
import tomllib
from urllib.parse import quote, unquote
import uuid

from .jobs import Job

SUPPORTED_ALGORITHMS = ("sha256", "sha512", "md5")
_CHUNK_SIZE = 65536


def _new_hasher(algorithm: str):
    algo = algorithm.strip().lower()
    if algo not in SUPPORTED_ALGORITHMS:
        choices = ", ".join(SUPPORTED_ALGORITHMS)
        raise ValueError(f"Unsupported algorithm: {algorithm!r}. Choose one of: {choices}.")
    return hashlib.new(algo)


def hash_text(text: str, algorithm: str = "sha256") -> str:
    hasher = _new_hasher(algorithm)
    hasher.update(text.encode("utf-8"))
    return hasher.hexdigest()


def hash_file(path: Path, algorithm: str = "sha256", job: Job | None = None) -> str:
    job = job or Job()
    job.check()
    hasher = _new_hasher(algorithm)
    target = Path(path).expanduser()
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(target, flags)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError(f"Refusing to hash symbolic link: {target}") from None
        raise ValueError(f"Could not open file: {target} ({error.strerror or error})") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Only regular files can be hashed: {target}")
        total = info.st_size
        done = 0
        with os.fdopen(fd, "rb", closefd=False) as handle:
            while chunk := handle.read(_CHUNK_SIZE):
                hasher.update(chunk)
                done += len(chunk)
                job.step(done, total, target)
    finally:
        os.close(fd)
    job.check()
    return hasher.hexdigest()


def verify_digest(actual: str, expected: str) -> bool:
    clean_expected = expected.strip().lower()
    if not clean_expected:
        return False
    return hmac.compare_digest(actual.strip().lower(), clean_expected)


def format_json(text: str, *, minify: bool = False, indent: int = 2) -> str:
    if not text.strip():
        raise ValueError("Enter JSON text first.")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}") from None
    if minify:
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    return json.dumps(data, indent=indent, ensure_ascii=False)


def validate_toml(text: str) -> dict:
    if not text.strip():
        raise ValueError("Enter TOML text first.")
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"Invalid TOML: {error}") from None


def toml_to_json(text: str, *, indent: int = 2) -> str:
    data = validate_toml(text)
    return json.dumps(data, indent=indent, ensure_ascii=False, default=lambda v: v.isoformat())


def b64_encode(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def b64_decode(text: str) -> str:
    stripped = "".join(text.split())
    if not stripped:
        raise ValueError("Enter Base64 text first.")
    if len(stripped) % 4 != 0:
        raise ValueError("Invalid Base64 padding.")
    try:
        raw = base64.b64decode(stripped, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"Invalid Base64 input: {error}") from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"Decoded bytes are not valid UTF-8: {error}") from None


def url_encode(text: str) -> str:
    return quote(text, safe="")


def url_decode(text: str) -> str:
    return unquote(text)


def _decode_jwt_part(part: str, label: str) -> dict:
    if not part:
        raise ValueError(f"Malformed JWT: empty {label}.")
    padded = part + "=" * (-len(part) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (UnicodeEncodeError, binascii.Error, ValueError):
        raise ValueError(f"Malformed JWT: invalid base64url in {label}.") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError(f"Malformed JWT: {label} is not valid JSON.") from None
    if not isinstance(data, dict):
        raise ValueError(f"Malformed JWT: {label} must be a JSON object.")
    return data


def decode_jwt(token: str) -> tuple[dict, dict]:
    clean = token.strip()
    parts = clean.split(".")
    if len(parts) != 3:
        raise ValueError("Malformed JWT: expected 3 dot-separated parts (header.payload.signature).")
    return _decode_jwt_part(parts[0], "header"), _decode_jwt_part(parts[1], "payload")


def text_diff(before: str, after: str, fromfile: str = "before", tofile: str = "after") -> str:
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=fromfile,
        tofile=tofile,
    )
    return "".join(lines)


def text_stats(text: str) -> dict[str, int]:
    return {
        "lines": len(text.splitlines()) if text else 0,
        "words": len(text.split()),
        "chars": len(text),
    }


def generate_password(length: int = 20, *, symbols: bool = True) -> str:
    if isinstance(length, bool) or not isinstance(length, int) or not (4 <= length <= 256):
        raise ValueError("Password length must be between 4 and 256.")
    alphabet = string.ascii_letters + string.digits
    if symbols:
        alphabet += "!@#$%^&*()-_=+[]{}:,.?"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def generate_token(num_bytes: int = 32) -> str:
    if isinstance(num_bytes, bool) or not isinstance(num_bytes, int) or num_bytes < 1 or num_bytes > 512:
        raise ValueError("Token size must be between 1 and 512 bytes.")
    return secrets.token_urlsafe(num_bytes)


def generate_uuid() -> str:
    return str(uuid.uuid4())


def csv_to_json(text: str, *, indent: int = 2) -> str:
    if not text.strip():
        raise ValueError("Enter CSV text first.")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV input is missing a header row.")
    rows = list(reader)
    return json.dumps(rows, indent=indent, ensure_ascii=False)


def json_to_csv(text: str) -> str:
    if not text.strip():
        raise ValueError("Enter JSON text first.")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON: {error.msg} (line {error.lineno}, column {error.colno}).") from None
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ValueError("JSON input must be a list of objects to convert to CSV.")
    if not data:
        return ""
    fieldnames: list[str] = []
    for row in data:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for row in data:
        writer.writerow({k: "" if row.get(k) is None else row.get(k) for k in fieldnames})
    return buf.getvalue()


def test_regex(
    pattern: str,
    text: str,
    *,
    ignore_case: bool = False,
    multiline: bool = False,
    dotall: bool = False,
) -> tuple[dict, ...]:
    if not pattern:
        raise ValueError("Enter a regular expression pattern.")
    flags = 0
    if ignore_case:
        flags |= re.IGNORECASE
    if multiline:
        flags |= re.MULTILINE
    if dotall:
        flags |= re.DOTALL
    try:
        compiled = re.compile(pattern, flags)
    except re.error as error:
        raise ValueError(f"Invalid regular expression: {error}") from None
    matches = []
    for match in compiled.finditer(text):
        matches.append({
            "span": match.span(),
            "match": match.group(0),
            "groups": match.groups(),
            "named": match.groupdict(),
        })
    return tuple(matches)


def clean_text(
    text: str,
    *,
    trim: bool = False,
    drop_empty: bool = False,
    dedupe: bool = False,
    sort_lines: bool = False,
) -> str:
    lines = text.splitlines()
    if trim:
        lines = [line.strip() for line in lines]
    if drop_empty:
        lines = [line for line in lines if line.strip()]
    if dedupe:
        lines = list(dict.fromkeys(lines))
    if sort_lines:
        lines.sort()
    return "\n".join(lines)


CASE_STYLES = ("lower", "upper", "title", "snake", "camel", "kebab")


def _split_words(text: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return [part for part in re.split(r"[^A-Za-z0-9]+", spaced) if part]


def convert_case(text: str, style: str) -> str:
    key = style.strip().lower()
    if key == "lower":
        return text.lower()
    if key == "upper":
        return text.upper()
    if key == "title":
        return text.title()
    words = _split_words(text)
    if key == "snake":
        return "_".join(word.lower() for word in words)
    if key == "kebab":
        return "-".join(word.lower() for word in words)
    if key == "camel":
        if not words:
            return ""
        return words[0].lower() + "".join(word.capitalize() for word in words[1:])
    raise ValueError(f"Unsupported case style '{style}'. Choose one of: {', '.join(CASE_STYLES)}.")
