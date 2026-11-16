"""Pinned OWASP ASVS 5.0.0 requirement list (#148 part 2).

The list is vendored byte-for-byte under ``third_party/owasp-asvs-5.0`` and
pinned by commit and sha256 in its ``VENDORED.md``. This module verifies the
file against that sha256 before use and fails closed on any mismatch.

Using the list states coverage INTENT for a contract's declared scope. It is
not an ASVS assessment and not a certification.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

PINNED_VERSION = "5.0.0"
DISCLAIMER = "coverage intent, not certification"
ASVS_DIR = Path(__file__).resolve().parents[2] / "third_party" / "owasp-asvs-5.0"
DATA_NAME = "OWASP_Application_Security_Verification_Standard_5.0.0_en.json"


class AsvsError(ValueError):
    """The pinned ASVS data is missing, altered or malformed."""


def _pinned_sha256(vendored_md: Path) -> str:
    try:
        text = vendored_md.read_text(encoding="utf-8")
    except OSError as exc:
        raise AsvsError(f"cannot read {vendored_md.name}: {exc}") from exc
    found = re.findall(r"^sha256:\s*([0-9a-f]{64})\s*$", text, re.MULTILINE)
    if len(found) != 1:
        raise AsvsError("VENDORED.md must carry exactly one `sha256: <64 hex>` line")
    return found[0]


@lru_cache(maxsize=4)
def _load(directory: str) -> dict:
    base = Path(directory)
    expected = _pinned_sha256(base / "VENDORED.md")
    try:
        raw = (base / DATA_NAME).read_bytes()
    except OSError as exc:
        raise AsvsError(f"cannot read {DATA_NAME}: {exc}") from exc
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        raise AsvsError(f"ASVS data sha256 mismatch: pinned {expected}, found {actual}")
    try:
        doc = json.loads(raw.decode("utf-8"))
        version = doc["Version"]
        chapters = {}
        sections = {}
        requirements = {}
        for chapter in doc["Requirements"]:
            chapters[chapter["Shortcode"]] = chapter["Name"]
            for section in chapter["Items"]:
                sections[section["Shortcode"]] = section["Name"]
                for item in section["Items"]:
                    requirements[item["Shortcode"]] = item["Description"]
    except (ValueError, KeyError, TypeError) as exc:
        raise AsvsError(f"malformed ASVS data: {exc!r}") from exc
    if version != PINNED_VERSION:
        raise AsvsError(f"ASVS data is version {version!r}, pinned {PINNED_VERSION!r}")
    return {"version": version, "sha256": actual, "chapters": chapters, "sections": sections,
            "requirements": requirements}


def load(directory: Path | None = None) -> dict:
    """Verified pinned data: version, sha256, chapters, sections, requirements (id -> text)."""
    return _load(str(directory or ASVS_DIR))


def categories(directory: Path | None = None) -> set[str]:
    """Chapter ids (``V8``) and section ids (``V8.2``): the units a scope names."""
    data = load(directory)
    return set(data["chapters"]) | set(data["sections"])


def requirement_ids(directory: Path | None = None) -> set[str]:
    return set(load(directory)["requirements"])
