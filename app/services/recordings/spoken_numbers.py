"""Read the numbers people say ("hai mươi lăm", "một triệu rưỡi") as digits.

The recogniser writes numbers in words while a report uses digits. The check that removes
figures missing from the source needs both forms, or it would delete correct sentences.
"""

from __future__ import annotations

import re

from app.core.text import unaccent_vietnamese

_UNITS = {
    "khong": 0, "mot": 1, "hai": 2, "ba": 3, "bon": 4, "tu": 4, "nam": 5, "lam": 5, "nham": 5,
    "sau": 6, "bay": 7, "tam": 8, "chin": 9,
}  # fmt: skip
_SCALES = {"nghin": 10**3, "ngan": 10**3, "trieu": 10**6, "ty": 10**9, "ti": 10**9}
_TENS = {"muoi"}
_LINKS = {"linh", "le", "ruoi"}
_NUMBER_WORDS = _UNITS.keys() | _SCALES.keys() | _TENS | _LINKS | {"tram"}
LONGEST = 14


def _below_thousand(words: list[str]) -> int | None:
    """Value of words like "ba trăm hai mươi mốt"; None when they are not one number."""
    value, digit, last_unit = 0, None, 1000
    for word in words:
        if word == "tram":
            if digit is None or last_unit <= 100:
                return None
            value, digit, last_unit = value + digit * 100, None, 100
        elif word in _TENS:
            if last_unit <= 10:
                return None
            value, digit, last_unit = value + (digit or 1) * 10, None, 10
        elif word in ("linh", "le"):
            if last_unit != 100 or digit is not None:
                return None
            last_unit = 10
        elif word in _UNITS:
            if digit is not None:
                # "hai lăm" is 25 and "trăm hai" style shortcuts are read as tens.
                if last_unit <= 10:
                    return None
                value, last_unit = value + digit * 10, 10
            digit = _UNITS[word]
        else:
            return None
    if digit is not None and last_unit == 100:
        return value + digit * 10  # "một trăm hai" is 120
    return value + (digit or 0)


def _value(words: list[str]) -> int | None:
    """Value of one spoken number, with thousands, millions and billions."""
    total, group, last_scale = 0, [], 10**12
    for i, word in enumerate(words):
        if word in _SCALES:
            scale = _SCALES[word]
            amount = _below_thousand(group) if group else None
            if amount is None or scale >= last_scale:
                return None
            total, group, last_scale = total + amount * scale, [], scale
        elif word == "ruoi":
            if i + 1 != len(words) or group or last_scale == 10**12:
                return None
            return total + last_scale // 2
        else:
            group.append(word)
    if not group:
        return total
    rest = _below_thousand(group)
    if rest is None:
        return None
    if len(group) == 1 and last_scale < 10**12 and 0 < rest < 10:
        return total + rest * last_scale // 10  # "một triệu hai" is 1,200,000
    return total + rest


def spoken_values(text: str) -> set[int]:
    """Every number that some stretch of consecutive number words can mean.

    All readings are kept ("hai không hai sáu" is 2026 digit by digit): the result only
    decides whether a figure may stay, so an extra reading does no harm.
    """
    words = re.findall(r"\w+", unaccent_vietnamese(text))
    values: set[int] = set()
    run: list[str] = []
    for word in [*words, ""]:
        if word in _NUMBER_WORDS:
            run.append(word)
            continue
        for start in range(len(run)):
            for end in range(start + 1, min(len(run), start + LONGEST) + 1):
                part = run[start:end]
                value = _value(part)
                if value is not None:
                    values.add(value)
                if len(part) > 1 and all(w in _UNITS for w in part):
                    values.add(int("".join(str(_UNITS[w]) for w in part)))
        run = []
    return values
