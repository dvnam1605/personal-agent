"""Recognise a chat turn that asks about a file in Google Drive.

A first question must name the file and Drive ("tóm tắt file X trên Google Drive",
"trong file X trên drive, …"): without "Drive" the internal knowledge base answers. Turns
that change, share, list or search Drive are left to their own routes, since those need
an approval or a file listing rather than reading one file.

A later turn is about the same file when it points back at it ("trong file đó", "tài liệu
này") or names it again. Matching runs on accent-folded text; the query is put in NFC with
single spaces first, so folding keeps offsets and the file name keeps its diacritics.
"""

from __future__ import annotations

import re
import unicodedata

from app.core.text import unaccent_vietnamese

_ON_DRIVE = re.compile(r"\s+(?:tren|trong|o|tu|tai)\s+(?:(?:google|gg)\s+)?drive\b")
_FILE_WORD = re.compile(r"\b(?:file|tep|tai lieu|van ban)\s+")
_LEADING_VERB = re.compile(
    r"^(?:(?:hay|giup|cho)\s+(?:toi|minh|em)\s+)?"
    r"(?:tom tat|tom luoc|doc|xem|hoi ve|noi dung|cho biet noi dung|trong)\s+"
)
_OWNER_SUFFIX = re.compile(r"\s+(?:cua\s+)?(?:toi|minh|em)$")
# Changing, sharing, listing or looking for files goes through its own route (and an
# approval for writes); "tìm trong file X" still reads X.
_NOT_A_READ = re.compile(
    r"\b(?:xoa|chia se|share|doi ten|di chuyen|tai len|upload|tao|sao chep|copy|gui|"
    r"tim (?:kiem )?(?:cac |nhung )?(?:file|tep|tai lieu|van ban)|"
    r"liet ke|danh sach|cap quyen|phan quyen|nhung file|cac file)\b"
)
# Names that describe a listing ("file nào", "file mới nhất") rather than one file.
_VAGUE_NAMES = frozenset(
    "nao gi moi moi nhat gan day gan nhat hom nay hom qua do nay kia vua roi".split()
)
_POINTS_BACK = re.compile(
    r"\b(?:file|tep|tai lieu|van ban|cv|ban do)\s+(?:do|nay|kia|vua roi|vua doc|vua nay|tren)\b"
    r"|\bfile vua\b"
)
_QUOTES = "\"'“”‘’«»`"
MAX_NAME_CHARS = 120


def _normalized(query: str) -> str:
    return unicodedata.normalize("NFC", " ".join(query.split()))


def drive_file_name(query: str) -> str | None:
    """The file name a turn asks about in Drive, or ``None`` when it is not such a turn."""
    text = _normalized(query)
    folded = unaccent_vietnamese(text)
    if len(folded) != len(text) or _NOT_A_READ.search(folded):
        return None
    on_drive = _ON_DRIVE.search(folded)
    if on_drive is None:
        return None
    prefix = folded[: on_drive.start()]
    # The first "file"/"tài liệu" introduces the name; later ones belong to it.
    word = _FILE_WORD.search(prefix)
    if word is not None:
        start = word.end()
    else:
        verb = _LEADING_VERB.match(prefix)
        if verb is None:
            return None
        start = verb.end()
    owner = _OWNER_SUFFIX.search(folded[start : on_drive.start()])
    end = start + owner.start() if owner else on_drive.start()
    name = text[start:end].strip().strip(_QUOTES).strip(" ,:")
    folded_name = unaccent_vietnamese(name)
    if not name or len(name) > MAX_NAME_CHARS or folded_name in _VAGUE_NAMES:
        return None
    if all(word in _VAGUE_NAMES for word in folded_name.split()):
        return None
    return name


def points_back(query: str, file_name: str) -> bool:
    """Whether a turn refers to the file read earlier, by pointing at it or by its name."""
    folded = unaccent_vietnamese(_normalized(query))
    if _POINTS_BACK.search(folded):
        return True
    stem = unaccent_vietnamese(file_name.rsplit(".", 1)[0]) if "." in file_name else ""
    stem = stem or unaccent_vietnamese(file_name)
    return len(stem) >= 4 and stem in folded


def same_name(left: str, right: str) -> bool:
    """Whether two file names are the same, ignoring case, accents and the extension."""

    def key(name: str) -> str:
        folded = unaccent_vietnamese(name).strip(_QUOTES)
        base, dot, extension = folded.rpartition(".")
        return base if dot and 1 <= len(extension) <= 5 and base else folded

    return key(left) == key(right)


__all__ = ["MAX_NAME_CHARS", "drive_file_name", "points_back", "same_name"]
