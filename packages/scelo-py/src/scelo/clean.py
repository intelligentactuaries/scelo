"""Cleaning: the IDE's cleaning banner as functions.

``suggest(df)`` reads the data and proposes operations with the evidence for
each (cells affected, columns, why). ``clean(df)`` applies the *safe* ones:
the nine that cannot lose information (trim, collapse whitespace, fix
mojibake, null the missing markers, parse numbers / dates / booleans, null
numeric sentinels, coerce numeric residue). ``clean(df, "all")`` also runs
the learned and destructive ones (impute, cap outliers, drop duplicates /
empty / constant columns, lower-case categoricals, recode near-duplicate
labels, null future years, snake-case headers) and iterates until the data
is clean, stalls, or eight passes are spent, the way the IDE's autonomous
clean does.

Every threshold here is the IDE's (apps/web/src/components/Scelo/cleaning.ts),
so the library and the banner propose the same ops on the same file. The
result is a :class:`scelo.Table` whose notes list what was done.
"""

from __future__ import annotations

import difflib
import json
import re
from datetime import date, datetime
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

import numpy as np
import pandas as pd

from ._audit import tool
from ._table import Table
from .io import is_text, plain_frame
from .profile import _is_missing, column_type, profile

__all__ = [
    "suggest", "clean", "trim", "collapse_ws", "fix_encoding", "missing_tokens", "parse_numbers", "parse_dates",
    "booleans", "sentinels", "coerce_numeric", "recode", "future_years", "impute", "cap_outliers", "dedupe",
    "drop_empty", "drop_constant", "lowercase", "snake_names", "snake_case", "parse_number", "parse_date",
    "infer_day_first", "SAFE_OPS", "ALL_OPS", "MISSING_TOKENS", "TRUE_TOKENS", "FALSE_TOKENS", "NUMERIC_SENTINELS",
]

# ── constants (verbatim from cleaning.ts) ───────────────────────────────────

#: The text markers read as "no value": ``na``, ``n/a``, ``null``, ``none``, ``unknown``, ``-``, ``?``, ``tbd``,
#: spreadsheet errors such as ``#n/a`` and so on. A cell is compared in lower case with the spaces around it
#: removed. Used by ``missing_tokens`` and the ``"missing-tokens"`` step of ``clean``.
MISSING_TOKENS = frozenset([
    "na", "n/a", "n.a.", "n/a.", "nan", "null", "nil", "none", "missing", "unknown", "undefined", "void",
    "no data", "no value", "not available", "not applicable",
    "<na>", "#na", "#n/a",
    "#null!", "#div/0!", "#value!", "#ref!", "#name?", "#num!",
    "-", "--", "---", "—", "–", "?", "??", "*", "**", ".", "x",
    "tbd", "tbc", "pending", "blank", "empty",
])
#: The spellings read as True by ``booleans`` and the ``"standardise-booleans"`` step (compared in lower case).
TRUE_TOKENS = frozenset(["true", "yes", "y", "t", "on", "ok", "✓", "✔"])
#: The spellings read as False by ``booleans``. ``"x"`` is also a missing marker, and as such is read as missing.
FALSE_TOKENS = frozenset(["false", "no", "n", "f", "off", "✗", "✘", "x"])
#: The placeholder numbers that old systems store for "unknown". ``sentinels`` empties one only when it also
#: recurs and lies far outside the column's real values.
NUMERIC_SENTINELS = frozenset([
    -1, -9, -99, -999, -9999, -99999, -999999, -888, -8888, 9, 99,999, 9999, 99999, 999999,
    -999.99, 9999.99, 999.99,
])
_MOJIBAKE_PAIRS = [
    ("â€™", "’"), ("â€˜", "‘"), ("â€œ", "“"), ("â€", "”"), ("â€¦", "…"), ("â€¢", "•"),
    ("Ã©", "é"), ("Ã¨", "è"), ("Ãª", "ê"), ("Ã«", "ë"), ("Ã ", "à"), ("Ã¢", "â"), ("Ã®", "î"), ("Ã¯", "ï"),
    ("Ã´", "ô"), ("Ã¶", "ö"), ("Ã»", "û"), ("Ã¼", "ü"), ("Ã§", "ç"), ("Ã±", "ñ"), ("Ã¡", "á"), ("Ã­", "í"),
    ("Ã³", "ó"), ("Ãº", "ú"), ("Ã„", "Ä"), ("Ã–", "Ö"), ("Ãœ", "Ü"), ("ÃŸ", "ß"),
    ("Â£", "£"), ("Â©", "©"), ("Â®", "®"), ("Â°", "°"), ("Â ", " "),
]
_ENCODING_NOISE_RE = re.compile("﻿| |​|‌|‍|⁠|­")
_ZERO_WIDTH_RE = re.compile("﻿|​|‌|‍|⁠|­")
_INTERNAL_WS_RE = re.compile(r"\s{2,}")
_ISO_TIMESTAMP_RE = re.compile(
    r"^(\d{4})-(\d{1,2})-(\d{1,2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$"
)
_MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_MONTHS.update({m: i + 1 for i, m in enumerate([
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])})
_MONTHS["sept"] = 9
_YEAR_COL_RE = re.compile(r"year|yr", re.I)
_ID_NAME_RE = re.compile(r"(^|[_\s])(id|no|num|number|ref|code)$", re.I)
_CURRENCY_RE = re.compile(r"[$£€¥₹]")
_CCY_CODE_RE = re.compile(r"\s*[A-Za-z]{3,4}\s*$")
_CCY_PREFIX_RE = re.compile(r"^[A-Za-z]{1,3}\s+(?=[\d(+\-.])")
_SEP_RE = re.compile(r"[,_\s ]")
_DASH_RE = re.compile("[‐-―−]")
_NUM_PREFIX_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?")
_SNAKE_QUOTES = re.compile(r"['\"`]")
_SNAKE_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_SNAKE_SEP = re.compile(r"[\s\-.\\/()\[\]{}]+")
_SNAKE_MULTI = re.compile(r"__+")
_SNAKE_EDGE = re.compile(r"^_+|_+$")

#: The most passes ``clean(df, "all")`` makes before it stops.
AUTO_CLEAN_MAX_PASSES = 8

#: The nine steps ``clean(df)`` runs by default: they repair and type values without losing information.
SAFE_OPS: Tuple[str, ...] = (
    "fix-encoding", "trim", "collapse-whitespace", "missing-tokens", "standardise-booleans", "parse-dates",
    "parse-numeric", "coerce-numeric", "replace-numeric-sentinels",
)
#: The nine steps that change or remove data: run by ``clean(df, "all")`` or when named.
UNSAFE_OPS: Tuple[str, ...] = (
    "recode-value", "null-future-years", "lowercase-categoricals", "drop-duplicates", "drop-empty-cols",
    "drop-constant-cols", "rename-snake-case", "cap-outliers", "impute-missing",
)
#: Every step name ``clean`` accepts: the safe ones, then the others.
ALL_OPS: Tuple[str, ...] = SAFE_OPS + UNSAFE_OPS
# Ops that act on whole rows or on the table's shape: they cannot be limited to a column.
_FRAME_OPS: Tuple[str, ...] = ("drop-duplicates", "drop-empty-cols", "drop-constant-cols", "rename-snake-case")
# The order column ops run in, whatever order they were asked for (the IDE's): text repairs, then typing, then the learned ones.
_COLUMN_OP_ORDER: Tuple[str, ...] = (
    "fix-encoding", "trim", "collapse-whitespace", "missing-tokens", "recode-value", "standardise-booleans", "parse-dates",
    "parse-numeric", "coerce-numeric", "replace-numeric-sentinels", "null-future-years", "lowercase-categoricals",
    "cap-outliers", "impute-missing",
)
_IMPUTE_STRATEGIES: Tuple[str, ...] = ("auto", "median", "mean", "mode")

_OP_ALIASES = {
    "whitespace": "trim", "strip": "trim", "trim-whitespace": "trim",
    "collapse": "collapse-whitespace", "collapse-ws": "collapse-whitespace",
    "encoding": "fix-encoding", "mojibake": "fix-encoding",
    "missing": "missing-tokens", "missing-markers": "missing-tokens", "nulls": "missing-tokens",
    "numbers": "parse-numeric", "numeric": "parse-numeric", "parse-numbers": "parse-numeric", "money": "parse-numeric",
    "dates": "parse-dates", "date": "parse-dates",
    "booleans": "standardise-booleans", "bool": "standardise-booleans", "bools": "standardise-booleans",
    "sentinels": "replace-numeric-sentinels", "sentinel": "replace-numeric-sentinels",
    "coerce": "coerce-numeric",
    "recode": "recode-value", "typos": "recode-value",
    "future-years": "null-future-years",
    "impute": "impute-missing", "fillna": "impute-missing", "fill": "impute-missing", "median": "impute-missing", "mode": "impute-missing",
    "cap": "cap-outliers", "winsorize": "cap-outliers", "winsorise": "cap-outliers", "clip": "cap-outliers", "tukey": "cap-outliers", "iqr": "cap-outliers", "outliers": "cap-outliers",
    "dedupe": "drop-duplicates", "duplicates": "drop-duplicates", "dedup": "drop-duplicates",
    "empty": "drop-empty-cols", "drop-empty": "drop-empty-cols",
    "constant": "drop-constant-cols", "drop-constant": "drop-constant-cols",
    "lowercase": "lowercase-categoricals", "lower": "lowercase-categoricals", "case": "lowercase-categoricals",
    "snake": "rename-snake-case", "snakecase": "rename-snake-case", "snake-case": "rename-snake-case", "headers": "rename-snake-case", "rename": "rename-snake-case", "names": "rename-snake-case",
}


def _norm_op(key: str) -> str:
    k = key.strip().lower().replace("_", "-")
    k = _OP_ALIASES.get(k, k)
    if k not in ALL_OPS:
        raise KeyError(f"unknown cleaning op {key!r}: choose from {', '.join(ALL_OPS)}")
    return k


# ── scalar helpers ──────────────────────────────────────────────────────────

def _fix_encoding_str(s: str) -> str:
    for bad, good in _MOJIBAKE_PAIRS:
        if bad in s:
            s = s.replace(bad, good)
    s = s.replace(" ", " ")
    return _ZERO_WIDTH_RE.sub("", s)


def snake_case(name: str) -> Optional[str]:
    """Turn one name into snake_case: lower-case words joined by underscores (``"Customer Name"`` becomes ``customer_name``).

    Quote marks are removed; a capital that follows a lower-case letter or
    a digit starts a new word (``premiumZAR`` becomes ``premium_zar``);
    spaces, hyphens, dots, slashes and brackets become one underscore;
    underscores at either end are dropped; the result is lower-cased. Other
    punctuation (``%``, ``#``, ``&``) is kept. This is the rule behind
    ``sc.snake_names`` and the ``"rename-snake-case"`` step of ``sc.clean``.

    Parameters
    ----------
    name : str
        The name to convert, typically a column header.

    Returns
    -------
    str or None
        The snake_case name, or ``None`` when the name is already in that
        form or nothing is left of it.

    Examples
    --------
    >>> sc.snake_case("Customer Name")
    'customer_name'
    >>> sc.snake_case("premiumZAR")
    'premium_zar'
    >>> sc.snake_case("already_snake") is None
    True
    """
    s = _SNAKE_QUOTES.sub("", str(name))
    s = _SNAKE_CAMEL.sub(r"\1_\2", s)
    s = _SNAKE_SEP.sub("_", s)
    s = _SNAKE_MULTI.sub("_", s)
    s = _SNAKE_EDGE.sub("", s).lower()
    return None if (s == "" or s == name) else s


def parse_number(raw: Any) -> Optional[float]:
    """Read one cell as a number, however it was typed: ``"R 1,234.50"``, ``"(1,200)"``, ``"85%"``, ``"1 200 ZAR"``.

    The text is read in this order: a typographic minus or dash becomes a
    plain minus; brackets around the whole value make it negative (the
    accounting style); a percent sign at the end is dropped and the figure
    kept as shown (``"85%"`` gives 85, not 0.85); currency symbols
    (``$ £ € ¥ ₹``), a currency code of 3 or 4 letters at the end and a
    code of 1 to 3 letters at the start (``R``, ``ZAR``) are removed;
    commas, underscores and spaces (ordinary or non-breaking) are removed
    as thousands separators; what is left must be a plain number. A comma
    is always a thousands separator, never a decimal point: ``"1,5"``
    gives 15. This is the rule behind ``sc.parse_numbers`` and the
    ``"parse-numeric"`` step of ``sc.clean``.

    Parameters
    ----------
    raw : any
        The cell. Text is parsed as above. A number is returned as a float.
        ``None``, NaN, ``True`` / ``False`` and empty text give ``None``.

    Returns
    -------
    float or None
        The number, or ``None`` when the cell is not a number.

    Examples
    --------
    >>> [sc.parse_number(x) for x in ["R 1,234.50", "(1,200)", "85%", "1 200 ZAR", "abc"]]
    [1234.5, -1200.0, 85.0, 1200.0, None]
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float, np.integer, np.floating)):
        return None if (isinstance(raw, float) and np.isnan(raw)) else float(raw)
    s = str(raw).strip()
    if not s:
        return None
    s = _DASH_RE.sub("-", s)
    negate = False
    if len(s) >= 2 and s.startswith("(") and s.endswith(")"):
        negate = True
        s = s[1:-1].strip()
    if s.endswith("%"):
        s = s[:-1]
    s = _CURRENCY_RE.sub("", s)
    s = _CCY_CODE_RE.sub("", s)
    s = _CCY_PREFIX_RE.sub("", s)  # "R 1,234.50", "ZAR 500": a leading currency code before a number (Scelo extension)
    s = _SEP_RE.sub("", s)
    if s in ("", "-", "+"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if not np.isfinite(v):
        return None
    return -v if negate else v


def _coerce_numeric_value(raw: Any) -> Optional[float]:
    v = parse_number(raw)
    if v is not None:
        return v
    m = _NUM_PREFIX_RE.match(str(raw).strip())
    return float(m.group(0)) if m else None


def _expand_year(y: int, digits: int) -> int:
    if digits > 2:
        return y
    return 2000 + y if y < 70 else 1900 + y


def _valid(y: int, m: int, d: int) -> bool:
    if not (1 <= m <= 12 and 1 <= d <= 31 and 1700 <= y <= 2200):
        return False
    try:
        date(y, m, d)
    except ValueError:
        return False
    return True


_P_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ]\d.*)?$")
_P_YSL = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")
_P_NUM = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$")
_P_MON1 = re.compile(r"^([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{2,4})$")
_P_MON2 = re.compile(r"^(\d{1,2})\s+([A-Za-z]{3,9}),?\s+(\d{2,4})$")


def _date_parts(raw: str, day_first: bool = False) -> Optional[Tuple[int, int, int]]:
    s = raw.strip()
    if len(s) < 6 or len(s) > 35:
        return None
    m = _P_ISO.match(s) or _P_YSL.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return (y, mo, d) if _valid(y, mo, d) else None
    m = _P_NUM.match(s)
    if m:
        a, b, ys = int(m.group(1)), int(m.group(2)), m.group(3)
        y = _expand_year(int(ys), len(ys))
        if a > 12 and b <= 12:
            d, mo = a, b
        elif b > 12 and a <= 12:
            mo, d = a, b
        elif a > 12 and b > 12:
            return None
        else:
            d, mo = (a, b) if day_first else (b, a)
        return (y, mo, d) if _valid(y, mo, d) else None
    m = _P_MON1.match(s)
    if m:
        mo = _MONTHS.get(m.group(1).lower())
        if mo is None:
            return None
        d, ys = int(m.group(2)), m.group(3)
        y = _expand_year(int(ys), len(ys))
        return (y, mo, d) if _valid(y, mo, d) else None
    m = _P_MON2.match(s)
    if m:
        mo = _MONTHS.get(m.group(2).lower())
        if mo is None:
            return None
        d, ys = int(m.group(1)), m.group(3)
        y = _expand_year(int(ys), len(ys))
        return (y, mo, d) if _valid(y, mo, d) else None
    return None


def parse_date(raw: Any, day_first: bool = False) -> Optional[datetime]:
    """Read one cell as a date, in any of the layouts people commonly type.

    The layouts understood are:

    - year first: ``2024-01-05`` or ``2024/01/05``, and the ISO 8601
      timestamp ``2024-01-05T10:30:00`` (a space may replace the ``T``;
      seconds, fractions of a second and a time zone are optional);
    - numbers with ``/``, ``-`` or ``.`` between them: ``05/01/2024``,
      ``5-1-24``. When one of the first two numbers is above 12 it must
      be the day. When both are 12 or less the text is ambiguous and
      ``day_first`` decides;
    - a month name in English, short or in full: ``Jan 5, 2024`` or
      ``5 January 2024``.

    A two-digit year is read as 2000 to 2069 for 00 to 69 and as 1970 to
    1999 for 70 to 99. Years outside 1700 to 2200 and dates that do not
    exist (30 February) are refused. A timestamp keeps its time of day; one
    with a time zone is converted to Coordinated Universal Time (UTC) and
    returned without the zone. This is the rule behind ``sc.parse_dates``
    and the ``"parse-dates"`` step of ``sc.clean``.

    Parameters
    ----------
    raw : any
        The cell. Text of 6 to 35 characters is parsed as above. A
        ``datetime`` or pandas ``Timestamp`` is returned as it is. Anything
        else (a number, ``None``) gives ``None``.
    day_first : bool, default False
        How to read a date whose first two numbers are both 12 or less:
        ``True`` reads ``03/04/2024`` as 3 April, ``False`` as 4 March.

    Returns
    -------
    datetime or None
        The date, at midnight unless the text carried a time; ``None`` when
        the cell is not a date.

    Examples
    --------
    >>> sc.parse_date("31/01/2024")
    datetime.datetime(2024, 1, 31, 0, 0)
    >>> sc.parse_date("03/04/2024", day_first=True)
    datetime.datetime(2024, 4, 3, 0, 0)
    >>> sc.parse_date("Jan 5, 2024")
    datetime.datetime(2024, 1, 5, 0, 0)
    >>> sc.parse_date("not a date") is None
    True
    """
    if raw is None or not isinstance(raw, str):
        if isinstance(raw, (datetime, pd.Timestamp)):
            return raw
        return None
    s = raw.strip()
    if len(s) < 6 or len(s) > 35:
        return None
    m = _ISO_TIMESTAMP_RE.match(s)
    if m:
        y, mo, d, hh, mi = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
        ss = int(m.group(6) or 0)
        if not _valid(y, mo, d) or hh > 23 or mi > 59 or ss > 59:
            return None
        if m.group(8):
            try:
                return pd.Timestamp(s.replace(" ", "T")).tz_convert("UTC").tz_localize(None).to_pydatetime()
            except Exception:
                return None
        frac = m.group(7)
        micro = int((frac + "000000")[:6]) if frac else 0
        return datetime(y, mo, d, hh, mi, ss, micro)
    p = _date_parts(s, day_first)
    return datetime(*p) if p else None


def _is_date_shaped(s: str) -> bool:
    m = _ISO_TIMESTAMP_RE.match(s)
    if m:
        return _valid(int(m.group(1)), int(m.group(2)), int(m.group(3))) and int(m.group(4)) <= 23 and int(m.group(5)) <= 59 and int(m.group(6) or 0) <= 59
    return _date_parts(s, False) is not None


def infer_day_first(values: Iterable[str]) -> bool:
    """Decide whether a set of dates written as numbers puts the day before the month (``31/01/2024``) or after it (``01/31/2024``).

    Only dates written as three numbers are looked at, and only those that
    can be read one way: a first number above 12 is a vote for day first, a
    second number above 12 a vote for month first. ``sc.parse_dates`` calls
    this once per column when ``day_first`` is left out.

    Parameters
    ----------
    values : iterable of str
        The date cells of one column. Anything that is not text is read
        through ``str``; cells in other layouts are ignored.

    Returns
    -------
    bool
        ``True`` when more cells vote for day first than for month first.
        ``False`` on a tie or when no cell can decide (month first is the
        default, as in ``sc.parse_date``).

    Examples
    --------
    >>> sc.infer_day_first(["13/01/2024", "05/06/2024"])
    True
    >>> sc.infer_day_first(["05/06/2024"])
    False
    """
    day_first = month_first = 0
    for v in values:
        m = _P_NUM.match(str(v).strip())
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        if a > 12 and b <= 12:
            day_first += 1
        elif b > 12 and a <= 12:
            month_first += 1
    return day_first > month_first


def _levenshtein_at_most(a: str, b: str, mx: int) -> Optional[int]:
    if abs(len(a) - len(b)) > mx:
        return None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > mx:
            return None
        prev = cur
    return prev[-1] if prev[-1] <= mx else None


def _differs_only_in_code_token(a: str, b: str) -> bool:
    ta, tb = a.split(), b.split()
    if len(ta) != len(tb):
        return False
    diff = [(x, y) for x, y in zip(ta, tb) if x != y]
    return len(diff) == 1 and len(diff[0][0]) <= 2 and len(diff[0][1]) <= 2


def _near_duplicate(top: List[Tuple[str, int]], non_missing: int) -> Optional[Tuple[str, str, int]]:
    top = top[:12]
    min_count = max(4, round(non_missing * 0.002))
    best: Optional[Tuple[str, str, int]] = None
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            (va, ca), (vb, cb) = top[i], top[j]
            if ca < min_count or cb < min_count or ca == cb:
                continue
            al, bl = va.lower(), vb.lower()
            if al == bl:
                continue
            min_len = min(len(al), len(bl))
            if min_len < 4:
                continue
            max_dist = 2 if min_len >= 8 else 1
            if _levenshtein_at_most(al, bl, max_dist) is None:
                continue
            if _differs_only_in_code_token(al, bl):
                continue
            frm, to, cnt = (va, vb, ca) if ca < cb else (vb, va, cb)
            if best is None or cnt > best[2]:
                best = (frm, to, cnt)
    return best



# ── vectorised twins of the scalar rules (same semantics, pandas .str speed) ──

def parse_number_vec(s: pd.Series) -> pd.Series:
    """Vectorised :func:`parse_number` over a Series of strings: float where parseable, NaN otherwise."""
    t = s.astype(TEXT).str.strip()
    t = t.str.replace(_DASH_RE.pattern, "-", regex=True)
    paren = (t.str.len() >= 2) & t.str.startswith("(") & t.str.endswith(")")
    t = t.where(~paren.fillna(False), t.str.slice(1, -1).str.strip())
    t = t.str.replace(r"%$", "", regex=True)
    t = t.str.replace(_CURRENCY_RE.pattern, "", regex=True)
    t = t.str.replace(_CCY_CODE_RE.pattern, "", regex=True)
    t = t.str.replace(_CCY_PREFIX_RE.pattern, "", regex=True)
    t = t.str.replace(_SEP_RE.pattern, "", regex=True)
    bad = t.isin(["", "-", "+"]).fillna(True) | t.str.contains(r"^[+-]?(?:inf|infinity|nan)$", case=False, regex=True).fillna(False)
    v = pd.to_numeric(t.where(~bad).astype(object), errors="coerce").astype(float)
    v[~np.isfinite(v)] = np.nan
    return v.where(~paren.fillna(False), -v).astype(float)


# The text dtype the vectorised parsers work in: pandas' Python-backed
# string, whatever ``mode.string_storage`` says. With Arrow storage (the
# default in pandas 3 when pyarrow is installed) ``map`` returns pd.NA for a
# None and pandas 2.x hands regexes to RE2, which has no lookahead.
TEXT = pd.StringDtype("python")


_P_ISO_V = r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ]\d.*)?$"
_P_YSL_V = r"^(\d{4})/(\d{1,2})/(\d{1,2})$"
_P_NUM_V = r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$"


def _numf(x: Any) -> pd.Series:
    """to_numeric → plain float64 (NaN, never pd.NA)."""
    return pd.to_numeric(pd.Series(x), errors="coerce").astype("float64")


def _bool(x: pd.Series) -> pd.Series:
    return pd.Series(x).fillna(False).astype(bool)


def _valid_vec(y: pd.Series, m: pd.Series, d: pd.Series) -> pd.Series:
    y, m, d = _numf(y), _numf(m), _numf(d)
    ok = _bool(y.between(1700, 2200) & m.between(1, 12) & d.between(1, 31))
    dt = pd.to_datetime(pd.DataFrame({"year": y.where(ok, 2000).astype(int), "month": m.where(ok, 1).astype(int), "day": d.where(ok, 1).astype(int)}), errors="coerce")
    return _bool(ok & dt.notna())


def date_parts_vec(s: pd.Series, day_first: bool = False) -> pd.DataFrame:
    """Vectorised :func:`parse_date` for date-only cells: columns year / month / day (NaN where not a date)."""
    t = s.astype(TEXT).str.strip()
    n = len(t)
    y = pd.Series(np.nan, index=t.index, dtype=float)
    m = y.copy()
    d = y.copy()
    lenok = _bool(t.str.len().between(6, 35))
    for pat in (_P_ISO_V, _P_YSL_V):
        g = t.str.extract(pat)
        hit = _bool(g[0].notna()) & lenok & y.isna()
        yy, mm, dd = _numf(g[0]), _numf(g[1]), _numf(g[2])
        ok = hit & _valid_vec(yy, mm, dd)
        y[ok], m[ok], d[ok] = yy[ok], mm[ok], dd[ok]
    g = t.str.extract(_P_NUM_V)
    hit = _bool(g[0].notna()) & lenok & y.isna()
    if hit.any():
        a, b = _numf(g[0]), _numf(g[1])
        yy = _numf(g[2])
        two = _bool(g[2].str.len() <= 2)
        yy = yy.where(~two, np.where(yy < 70, 2000 + yy, 1900 + yy))
        dayfirst = _bool((a > 12) & (b <= 12))
        monthfirst = _bool((b > 12) & (a <= 12))
        both = _bool((a > 12) & (b > 12))
        dd = pd.Series(np.where(dayfirst, a, np.where(monthfirst, b, a if day_first else b)), index=t.index, dtype=float)
        mm = pd.Series(np.where(dayfirst, b, np.where(monthfirst, a, b if day_first else a)), index=t.index, dtype=float)
        ok = hit & ~both & _valid_vec(yy, mm, dd)
        y[ok], m[ok], d[ok] = yy[ok], mm[ok], dd[ok]
    rest = t[y.isna() & lenok & _bool(t.str.contains(r"[A-Za-z]{3,9}", regex=True))]
    if len(rest):
        # Loop over plain objects, not ``rest.map``: on an Arrow-backed string
        # Series (pandas 3 with pyarrow) map turns the ``None`` of a non-date
        # into pd.NA, whose truth value raises.
        for idx, v in rest.astype(object).items():
            p = _date_parts(str(v), day_first)
            if p is not None:
                y[idx], m[idx], d[idx] = p
    return pd.DataFrame({"year": y, "month": m, "day": d})


def date_shaped_vec(s: pd.Series) -> pd.Series:
    """Vectorised ``is date-shaped``: an ISO timestamp with a valid time, or any of the date-only forms (timestamps with an invalid time are not dates, as in the IDE)."""
    t = s.astype(TEXT).str.strip()
    lenok = _bool(t.str.len().between(6, 35))
    ts = t.str.extract(_ISO_TIMESTAMP_RE.pattern)
    is_ts = _bool(ts[0].notna()) & lenok
    shaped = pd.Series(False, index=t.index)
    if is_ts.any():
        yy, mm, dd, hh, mi = (_numf(ts[k]) for k in range(5))
        ss = _numf(ts[5]).fillna(0)
        shaped = is_ts & _valid_vec(yy, mm, dd) & _bool((hh <= 23) & (mi <= 59) & (ss <= 59))
    rest = ~is_ts & lenok
    if rest.any():
        parts = date_parts_vec(t[rest], False)
        shaped.loc[parts.index[parts["year"].notna()]] = True
    return _bool(shaped)


# ``format="ISO8601"`` arrived in pandas 2.0; 1.5 infers ISO strings itself.
_ISO_FORMAT = {"format": "ISO8601"} if int(pd.__version__.split(".")[0]) >= 2 else {}


def parse_date_vec(s: pd.Series, day_first: bool = False) -> pd.Series:
    """Vectorised :func:`parse_date`: datetime64 Series (NaT where not a date). ISO timestamps keep their time; offsets are converted to UTC."""
    t = s.astype(TEXT).str.strip()
    out = pd.Series(pd.NaT, index=t.index, dtype="datetime64[ns]")
    ts = t.str.extract(_ISO_TIMESTAMP_RE.pattern)
    is_ts = _bool(ts[0].notna()) & _bool(t.str.len().between(6, 35))
    if is_ts.any():
        vals = t[is_ts].astype(object).str.replace(" ", "T", n=1, regex=False)
        parsed = pd.to_datetime(vals, errors="coerce", utc=True, **_ISO_FORMAT).dt.tz_localize(None)
        yy, mm, dd, hh, mi = (_numf(ts[k][is_ts]) for k in range(5))
        ss = _numf(ts[5][is_ts]).fillna(0)
        ok = _valid_vec(yy, mm, dd) & _bool((hh <= 23) & (mi <= 59) & (ss <= 59))
        out[is_ts] = parsed.where(ok.to_numpy(), pd.NaT).to_numpy()
    rest = ~is_ts
    if rest.any():
        parts = date_parts_vec(t[rest], day_first)
        okp = parts["year"].notna()
        if okp.any():
            got = pd.to_datetime(parts[okp].astype(int), errors="coerce")
            out.loc[got.index] = got.to_numpy()
    return out


class _TextInfo:
    """Everything the analyser needs about one text column, computed once from its unique strings."""

    __slots__ = ("uniq", "counts", "stripped", "lower", "cand", "n_cand", "trim", "ws", "enc", "missing", "_numeric", "_date", "bool_true", "bool_false", "n_str")
    SCREEN = 2000  # uniques (most frequent first) used to decide whether a full numeric / date scan can qualify

    def __init__(self, col: pd.Series) -> None:
        col = col.astype(object)
        mask = _str_mask(col)
        vc = col[mask].value_counts() if mask.any() else pd.Series(dtype=int)
        self.uniq = pd.Series(vc.index.astype(object), dtype=TEXT)
        self.counts = pd.Series(vc.to_numpy(), dtype=int)
        self.n_str = int(self.counts.sum())
        self.stripped = self.uniq.str.strip()
        self.lower = self.stripped.str.lower()
        self.missing = self.lower.isin(list(MISSING_TOKENS)).fillna(False) & (self.stripped != "").fillna(False)
        self.cand = (self.stripped != "").fillna(False) & ~self.missing
        self.n_cand = int(self.counts[self.cand.to_numpy()].sum()) if len(self.counts) else 0
        self.trim = (self.uniq != self.stripped).fillna(False)
        self.ws = self.stripped.str.contains(_INTERNAL_WS_RE.pattern, regex=True).fillna(False)
        bad = "|".join(re.escape(b) for b, _ in _MOJIBAKE_PAIRS)
        self.enc = (self.stripped.str.contains(_ENCODING_NOISE_RE.pattern, regex=True) | self.uniq.str.contains(bad, regex=True)).fillna(False)
        self._numeric = None
        self._date = None
        self.bool_true = self.lower.isin(list(TRUE_TOKENS)).fillna(False) & self.cand
        self.bool_false = self.lower.isin(list(FALSE_TOKENS)).fillna(False) & self.cand

    def count(self, mask: pd.Series) -> int:
        return int(self.counts[np.asarray(mask, dtype=bool)].sum()) if len(self.counts) else 0

    def _screen(self, fn: Callable[[pd.Series], pd.Series]) -> pd.Series:
        """Full mask when a head sample (most frequent uniques) shows the op could reach 80 %; else all-False without the full scan."""
        n = len(self.uniq)
        if n > self.SCREEN:
            head = self.SCREEN
            hmask = fn(self.stripped.head(head)) & self.cand.head(head)
            covered = int(self.counts.head(head).sum())
            if covered and int(self.counts.head(head)[hmask.to_numpy()].sum()) / covered < 0.3:
                return pd.Series(False, index=self.uniq.index)
        return fn(self.stripped) & self.cand

    @property
    def numeric(self) -> pd.Series:
        if self._numeric is None:
            self._numeric = self._screen(lambda u: parse_number_vec(u).notna())
        return self._numeric

    @property
    def date(self) -> pd.Series:
        if self._date is None:
            self._date = self._screen(date_shaped_vec)
        return self._date

    def share(self, mask: pd.Series) -> float:
        return self.count(mask) / self.n_cand if self.n_cand >= 4 else 0.0

# ── column-wise application helpers ─────────────────────────────────────────

def _str_mask(col: pd.Series) -> pd.Series:
    """True where a cell is a Python string (vectorised: .str.len() is NaN for non-strings)."""
    if pd.api.types.is_string_dtype(col) and col.dtype != object:
        return col.notna()
    if col.dtype != object:
        return pd.Series(False, index=col.index)
    try:
        return col.str.len().notna()
    except AttributeError:  # no strings at all
        return pd.Series(False, index=col.index)


def _apply_strings(col: pd.Series, fn: Callable[[str], Any]) -> pd.Series:
    """Map ``fn`` over the string cells of a text column, via uniques (fast on categoricals). Returns object dtype."""
    if not is_text(col):
        return col
    col = col.astype(object)
    mask = _str_mask(col)
    if not mask.any():
        return col
    uniq = pd.unique(col[mask])
    lookup = {u: fn(u) for u in uniq}
    out = col.copy()
    out[mask] = col[mask].map(lookup)
    return out


def _vec_apply(col: pd.Series, fn: Callable[[pd.Series], pd.Series], fill: Any = np.nan, keep: Optional[Callable[[Any], bool]] = None) -> pd.Series:
    """Apply a vectorised string→value function over the unique strings of a column.

    Non-string cells are kept as they are when ``keep(cell)`` is true (a number
    in a numeric parse, a datetime in a date parse …), otherwise they become
    ``fill``. The IDE's ops only ever touch string cells; this is that rule.
    """
    col = col.astype(object)
    mask = _str_mask(col)
    out = pd.Series(fill, index=col.index, dtype=object)
    if keep is not None:
        other = ~mask & col.notna()
        if other.any():
            kept = col[other].map(lambda v: v if keep(v) else fill)
            out[other] = kept.to_numpy()
    if not mask.any():
        return out
    uniq = pd.Series(pd.unique(col[mask]).astype(object))
    vals = fn(uniq)
    lookup = pd.Series(vals.to_numpy(), index=uniq.to_numpy())
    out[mask] = col[mask].map(lookup).to_numpy()
    return out


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool)


def _count_strings(col: pd.Series, pred: Callable[[str], bool]) -> int:
    if not is_text(col):
        return 0
    mask = _str_mask(col)
    if not mask.any():
        return 0
    vc = col[mask].value_counts()
    return int(sum(c for v, c in vc.items() if pred(v)))


# ── individual ops (each returns a new frame) ─────────────────────────────

def _work(df: pd.DataFrame) -> pd.DataFrame:
    """A new frame of plain columns to work on: nullable, Arrow and categorical columns read as ``load`` types them."""
    out = plain_frame(df)
    return out.copy() if out is df else out


def fix_encoding(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Repair text that was saved in one character encoding and read in another, and remove invisible characters.

    Three repairs are made to the text cells: garbled accents and
    punctuation are restored (``"CafÃ©"`` becomes ``"Café"``,
    ``"â€™"`` becomes a typographic apostrophe; these come from UTF-8 text
    read as Latin-1); a non-breaking space becomes an ordinary space; and
    characters that take no room on screen (the byte-order mark, zero-width
    spaces and joiners, the soft hyphen) are deleted. In ``sc.clean`` this
    is the ``"fix-encoding"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to work on. Left out: every column. Only text cells are
        touched, so number, date and true / false columns pass through
        unchanged whether they are named or not.

    Returns
    -------
    DataFrame
        A new frame with the text repaired. Rows, columns and their order
        are as in ``df``.

    Examples
    --------
    >>> sc.fix_encoding(pd.DataFrame({"city": ["CafÃ©", "Paarl"]}))["city"].tolist()
    ['Café', 'Paarl']
    """
    out = _work(df)
    for c in (list(columns) if columns is not None else list(out.columns)):
        out[c] = _apply_strings(out[c], _fix_encoding_str)
    return out


def trim(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Remove the spaces (and tabs and line breaks) at the start and end of every text cell.

    Spaces inside the text are left alone: see ``sc.collapse_ws`` for
    those. In ``sc.clean`` this is the ``"trim"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to work on. Left out: every column. Only text cells are
        touched, so number, date and true / false columns pass through
        unchanged whether they are named or not.

    Returns
    -------
    DataFrame
        A new frame with the text trimmed. Rows, columns and their order
        are as in ``df``.

    Examples
    --------
    >>> sc.trim(pd.DataFrame({"name": ["  Ann ", "Bob"]}))["name"].tolist()
    ['Ann', 'Bob']
    """
    out = _work(df)
    for c in (list(columns) if columns is not None else list(out.columns)):
        out[c] = _apply_strings(out[c], str.strip)
    return out


def collapse_ws(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Turn every run of two or more spaces (or tabs or line breaks) in a text cell into one space.

    A run at the start or end of a cell is also reduced to one space, not
    removed: use ``sc.trim`` for the ends. In ``sc.clean`` this is the
    ``"collapse-whitespace"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to work on. Left out: every column. Only text cells are
        touched, so number, date and true / false columns pass through
        unchanged whether they are named or not.

    Returns
    -------
    DataFrame
        A new frame with the runs of spaces collapsed. Rows, columns and
        their order are as in ``df``.

    Examples
    --------
    >>> sc.collapse_ws(pd.DataFrame({"name": ["Ann   Lee", "Bob"]}))["name"].tolist()
    ['Ann Lee', 'Bob']
    """
    out = _work(df)
    for c in (list(columns) if columns is not None else list(out.columns)):
        out[c] = _apply_strings(out[c], lambda s: _INTERNAL_WS_RE.sub(" ", s))
    return out


def missing_tokens(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, tokens: Optional[Iterable[str]] = None) -> pd.DataFrame:
    """Empty the text cells that only say the value is missing, such as ``"N/A"``, ``"?"``, ``"-"``, ``"TBD"`` or ``"null"``.

    A cell is compared after removing the spaces around it and ignoring
    capitals, so ``" n/a "`` and ``"N/A"`` are the same marker. A cell that
    matches becomes a missing value; every other cell is left as it is. In
    ``sc.clean`` this is the ``"missing-tokens"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to work on. Left out: every column. Only text cells are
        touched, so number, date and true / false columns pass through
        unchanged whether they are named or not.
    tokens : iterable of str, optional
        The markers to empty, in any case. Left out: the built-in list
        ``sc.MISSING_TOKENS`` (about 40 markers: ``na``, ``n/a``, ``null``,
        ``none``, ``unknown``, ``-``, ``?``, ``tbd``, the spreadsheet errors
        ``#n/a`` and ``#div/0!``, and so on). A list given here replaces
        the built-in one; it is not added to it.

    Returns
    -------
    DataFrame
        A new frame with the markers replaced by missing values. Rows,
        columns and their order are as in ``df``.

    Examples
    --------
    >>> df = pd.DataFrame({"email": ["a@x.za", "N/A", "?", "tbd"]})
    >>> sc.missing_tokens(df)["email"].isna().tolist()
    [False, True, True, True]
    >>> sc.missing_tokens(df, tokens=["?"])["email"].isna().tolist()
    [False, False, True, False]
    """
    toks = frozenset(t.lower() for t in tokens) if tokens is not None else MISSING_TOKENS
    out = _work(df)
    for c in (list(columns) if columns is not None else list(out.columns)):
        out[c] = _apply_strings(out[c], lambda s: None if s.strip().lower() in toks else s)
    return out


def parse_numbers(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Turn columns of numbers typed as text (``"R 1,200.50"``, ``"12%"``, ``"(300)"``) into number columns.

    Each text cell is read by ``sc.parse_number``: currency symbols and
    codes, thousands separators and a percent sign are removed, and
    brackets mean a negative amount. A percentage keeps the figure shown
    (``"12%"`` gives 12). A cell that is not a number becomes missing. In
    ``sc.clean`` this is the ``"parse-numeric"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to convert. Left out: the text columns in which at
        least 80 % of the filled text cells read as numbers (cells that
        are empty or hold a missing marker such as ``"N/A"`` are not
        counted, and a column needs at least 4 such cells). A column named
        here is converted whatever it holds, so text that is not a number
        is lost.

    Returns
    -------
    DataFrame
        A new frame in which the chosen columns are decimal number columns
        (``float64``). All other columns, and the rows, are as in ``df``.

    Examples
    --------
    >>> df = sc.sample("dirty")
    >>> df["premium_zar"].tolist()[2], df["premium_zar"].tolist()[7]
    ('7,578', '$4,924.60')
    >>> out = sc.parse_numbers(df)
    >>> out["premium_zar"].tolist()[2], out["premium_zar"].tolist()[7]
    (7578.0, 4924.6)
    """
    out = _work(df)
    cols = list(columns) if columns is not None else [c for c in out.columns if is_text(out[c]) and _TextInfo(out[c]).share(_TextInfo(out[c]).numeric) >= 0.8]
    for c in cols:
        out[c] = pd.to_numeric(_vec_apply(out[c], parse_number_vec, keep=_is_num), errors="coerce").astype(float)
    return out


def parse_dates(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, day_first: Optional[bool] = None) -> pd.DataFrame:
    """Turn columns of dates typed as text, in mixed layouts, into date columns.

    Each text cell is read by ``sc.parse_date``, which understands
    ``2024-01-25``, ``17/03/2025``, ``29-01-2025``, ``Feb 25, 2024``,
    ``25 Feb 2024`` and timestamps. A cell that is not a date becomes
    missing. A timestamp with a time zone is converted to Coordinated
    Universal Time (UTC). In ``sc.clean`` this is the ``"parse-dates"``
    step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to convert. Left out: the text columns in which at
        least 80 % of the filled text cells look like dates (cells that
        are empty or hold a missing marker are not counted, and a column
        needs at least 4 such cells), leaving out columns that are mostly
        numbers. A column that already holds dates is skipped. A column
        named here is converted whatever it holds.
    day_first : bool, optional
        How to read a date such as ``03/04/2024``, where both numbers could
        be the month. ``True``: 3 April. ``False``: 4 March. Left out
        (``None``): decided for each column from its unambiguous cells by
        ``sc.infer_day_first``, and month first when there are none.

    Returns
    -------
    DataFrame
        A new frame in which the chosen columns are date columns
        (``datetime64[ns]``, missing cells as ``NaT``). All other columns,
        and the rows, are as in ``df``.

    Examples
    --------
    >>> df = sc.sample("dirty")
    >>> df["Joined Date"].tolist()[1:3]
    ['29-01-2025', '17/03/2025']
    >>> sc.parse_dates(df)["Joined Date"].dt.strftime("%Y-%m-%d").tolist()[1:3]
    ['2025-01-29', '2025-03-17']
    """
    out = _work(df)
    cols = list(columns) if columns is not None else [c for c in out.columns if is_text(out[c]) and column_type(out[c]) != "number" and _TextInfo(out[c]).share(_TextInfo(out[c]).date) >= 0.8]
    for c in cols:
        if pd.api.types.is_datetime64_any_dtype(out[c]):
            continue
        mask = _str_mask(out[c])
        df_first = infer_day_first(out.loc[mask, c]) if day_first is None else day_first  # votes on cells, like the IDE
        out[c] = _vec_apply(out[c], lambda u, dfst=df_first: parse_date_vec(u, dfst), fill=pd.NaT,
                            keep=lambda v: isinstance(v, (datetime, pd.Timestamp, np.datetime64))).astype("datetime64[ns]")
    return out


def booleans(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Turn columns that say yes or no in several spellings (``Y``, ``no``, ``TRUE``, ``off``) into true / false columns.

    The spellings read as true are ``true``, ``yes``, ``y``, ``t``, ``on``,
    ``ok`` and a tick mark; those read as false are ``false``, ``no``,
    ``n``, ``f``, ``off`` and a cross mark (``sc.TRUE_TOKENS`` and
    ``sc.FALSE_TOKENS``; capitals and surrounding spaces are ignored). A
    missing marker such as ``"?"``, ``"N/A"`` or ``"x"`` becomes missing,
    and so does every other value. The numbers 1 and 0 (and the texts
    ``"1"`` and ``"0"``) in such a column are read as true and false, and
    cells that are already ``True`` or ``False`` are kept. In ``sc.clean`` this
    is the ``"standardise-booleans"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to convert. Left out: the text columns that have at
        least 4 filled text cells, hold both a true spelling and a false
        spelling, have no more than 5 % of other values, and are not
        already written only as ``true`` / ``false``. A column named here
        is converted whatever it holds, so any value that is not one of
        the spellings is lost.

    Returns
    -------
    DataFrame
        A new frame in which the chosen columns have the pandas
        ``boolean`` type (``True``, ``False`` or missing). All other
        columns, and the rows, are as in ``df``.

    Examples
    --------
    >>> df = pd.DataFrame({"active": ["Y", "no", "TRUE", "n", "?"]})
    >>> sc.booleans(df)["active"].tolist()
    [True, False, True, False, <NA>]
    """
    out = _work(df)
    cols = list(columns) if columns is not None else [c for c in out.columns if is_text(out[c]) and _bool_candidate_info(_TextInfo(out[c]))]
    for c in cols:
        def conv(u: pd.Series) -> pd.Series:
            low = u.astype(TEXT).str.strip().str.lower()
            v = pd.Series(pd.NA, index=u.index, dtype="boolean")
            v[low.isin(list(TRUE_TOKENS)).fillna(False).to_numpy()] = True
            v[low.isin(list(FALSE_TOKENS)).fillna(False).to_numpy()] = False
            v[low.isin(list(MISSING_TOKENS)).fillna(False).to_numpy()] = pd.NA
            v[(low == "1").fillna(False).to_numpy()] = True  # 1 / 0 among the yes / no spellings are the same answer,
            v[(low == "0").fillna(False).to_numpy()] = False  # not something to lose
            return v
        out[c] = _vec_apply(out[c], conv, fill=pd.NA, keep=_bool_cell).map(lambda v: _bool_cell_value(v), na_action="ignore").astype("boolean")
    return out


def sentinels(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, values: Optional[Iterable[float]] = None) -> pd.DataFrame:
    """Empty the placeholder numbers, such as -999 or 9999, that old systems store where a value is unknown.

    Left to itself the function is cautious. In each number column it
    empties a value only when all three hold: it is one of the usual
    placeholders (``sc.NUMERIC_SENTINELS``: -1, -9, -99, -999, 9, 99, 999,
    9999 and their longer forms); it occurs at least 3 times; and it lies
    far outside the column's real values, at least 5 interquartile ranges
    (the distance from the lower to the upper quartile) below the lower
    quartile or above the upper one. In ``sc.clean`` this is the
    ``"replace-numeric-sentinels"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to work on. Left out: every column. Only number
        columns are touched; text columns pass through unchanged (run
        ``sc.parse_numbers`` first when the numbers are typed as text).
    values : iterable of float, optional
        The values to empty. Given, exactly these values are emptied in
        every chosen number column, with none of the three tests above.
        Left out: the cautious rule above decides, column by column.

    Returns
    -------
    DataFrame
        A new frame with the placeholders replaced by missing values. A
        whole-number column in which cells were emptied becomes a decimal
        column, since whole-number columns cannot hold missing values.

    Examples
    --------
    >>> df = sc.sample("dirty")
    >>> int((df["age"] == -999).sum())
    6
    >>> int(sc.sentinels(df)["age"].isna().sum())
    6
    >>> sc.sentinels(pd.DataFrame({"age": [34, 41, 0, 29]}), values=[0])["age"].isna().tolist()
    [False, False, True, False]
    """
    out = _work(df)
    cols = list(columns) if columns is not None else list(out.columns)
    for c in cols:
        if not pd.api.types.is_numeric_dtype(out[c]) or pd.api.types.is_bool_dtype(out[c]):
            continue
        vals = _sentinel_values(out[c]) if values is None else set(values)
        if vals:
            out[c] = out[c].mask(out[c].isin(list(vals)))
    return out


def coerce_numeric(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Make a number column out of a column that is nearly all numbers but has a few text leftovers such as ``"6+"`` or ``"n/k"``.

    Each text cell is first read by ``sc.parse_number``. Where that fails,
    a number at the start of the cell is kept (``"6+"`` gives 6,
    ``"12 approx"`` gives 12) and a cell with no leading number becomes
    missing. In ``sc.clean`` this is the ``"coerce-numeric"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to convert. Left out: the text columns that
        ``sc.column_type`` calls ``"number"``, that is, those in which at
        least 80 % of the filled cells are already plain numbers. A column
        named here is converted whatever it holds, so text with no leading
        number is lost.

    Returns
    -------
    DataFrame
        A new frame in which the chosen columns are decimal number columns
        (``float64``). All other columns, and the rows, are as in ``df``.

    Examples
    --------
    >>> df = pd.DataFrame({"claims": ["1", "2", "0", "6+", "3", "1", "2", "0", "1", "n/k"]})
    >>> sc.coerce_numeric(df)["claims"].tolist()[:4]
    [1.0, 2.0, 0.0, 6.0]
    >>> int(sc.coerce_numeric(df)["claims"].isna().sum())
    1
    """
    out = _work(df)
    cols = list(columns) if columns is not None else [c for c in out.columns if is_text(out[c]) and column_type(out[c]) == "number"]
    for c in cols:
        def conv(u: pd.Series) -> pd.Series:
            v = parse_number_vec(u)
            prefix = _numf(u.astype(TEXT).str.strip().str.extract(r"^([+-]?\d+(?:\.\d+)?)")[0])
            return v.where(v.notna(), prefix)
        out[c] = pd.to_numeric(_vec_apply(out[c], conv, keep=_is_num), errors="coerce").astype(float)
    return out


def recode(df: pd.DataFrame, column: str, frm: Any, to: Any) -> pd.DataFrame:
    """Replace one value with another in one column, for example a misspelt label with the correct one.

    Only cells equal to ``frm`` are changed. The whole cell must match
    exactly: capitals and spaces count, so ``"West"`` does not match
    ``"west"`` or ``"West "``. In ``sc.clean`` this is the
    ``"recode-value"`` step, which finds a misspelling by itself or takes
    ``{column: {"recode": {old: new}}}``.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    column : str
        The column to change. A name that is not in ``df`` raises
        ``KeyError``.
    frm : any
        The value to replace.
    to : any
        The value to put in its place.

    Returns
    -------
    DataFrame
        A new frame with the value replaced in that column. All other
        columns, and the rows, are as in ``df``.

    Examples
    --------
    >>> df = pd.DataFrame({"region": ["West", "Wset", "East"]})
    >>> sc.recode(df, "region", "Wset", "West")["region"].tolist()
    ['West', 'West', 'East']
    """
    out = _work(df)
    def same(v: Any) -> bool:
        try:
            return bool(v == frm)
        except (TypeError, ValueError):  # pd.NA == x is NA, and NA has no truth value
            return False

    out[column] = out[column].map(lambda v: to if same(v) else v)
    return out


def _holds_years(col: pd.Series) -> bool:
    """True when every value of a number column reads as a calendar year (1900 to 2100): the test the plan applies."""
    v = pd.to_numeric(col, errors="coerce").dropna()
    return bool(len(v)) and v.min() >= 1900 and v.max() <= 2100


def future_years(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, max_year: Optional[int] = None) -> pd.DataFrame:
    """Empty the years that lie in the future, such as an underwriting year of 2091, in year columns.

    A cell is emptied when it is a whole number greater than ``max_year``.
    In ``sc.clean`` this is the ``"null-future-years"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to check. Left out: the number columns whose name
        contains ``year`` or ``yr``, in any case, and whose every value
        reads as a calendar year (1900 to 2100). A column you name is
        checked whatever it holds.
    max_year : int, optional
        The last year allowed. Left out: the current calendar year.

    Returns
    -------
    DataFrame
        A new frame with the future years replaced by missing values. A
        whole-number column in which cells were emptied becomes a decimal
        column.

    Examples
    --------
    >>> df = pd.DataFrame({"uw_year": [2019, 2024, 2091]})
    >>> sc.future_years(df, max_year=2025)["uw_year"].isna().tolist()
    [False, False, True]
    """
    cut = max_year or date.today().year
    out = _work(df)
    cols = list(columns) if columns is not None else [c for c in out.columns if _YEAR_COL_RE.search(str(c)) and pd.api.types.is_numeric_dtype(out[c]) and _holds_years(out[c])]
    for c in cols:
        v = out[c]
        out[c] = v.mask((v > cut) & (v % 1 == 0))
    return out


def impute(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, strategy: str = "auto", indicator: bool = True,
           value: Any = None) -> pd.DataFrame:
    """Fill the missing cells of a column with one typical value, and add a column that marks which cells were filled.

    A cell is missing when it is empty (None, NaN, NaT) or, in a text
    column, an empty string. In ``sc.clean`` this is the
    ``"impute-missing"`` step.

    With ``strategy="auto"`` a column is filled only when a fill can be
    defended. It is skipped when it has fewer than 4 known values, when
    more than 95 % of it is missing, when it holds dates, or when it is
    text that reads as an identifier or free text (more distinct values
    than the larger of 20 and 2 % of the known cells) or has no value
    common enough to stand for the rest (the commonest covers under 2 %).
    The other strategies fill whatever column they are given.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to fill. Left out: every column that has missing cells.
    strategy : str, default "auto"
        What to fill with:

        - ``"auto"``: the median for a number column, the commonest value
          for any other, subject to the rules above;
        - ``"median"``: the median of the column's numbers;
        - ``"mean"``: their average;
        - ``"mode"``: the commonest value;
        - ``"value"``: the value given in ``value``.

        ``"median"`` and ``"mean"`` skip a column with no numbers. Any
        other text is refused.
    indicator : bool, default True
        Add, right after each filled column, a true / false column named
        ``was_missing_<column>`` (the column's name in snake_case) that is
        ``True`` where a cell was filled. It is not added when a column of
        that name already exists.
    value : any, optional
        The fill for ``strategy="value"``. Not used otherwise.

    Returns
    -------
    DataFrame
        A new frame with the missing cells filled and, with ``indicator``,
        the marker columns added. The rows are as in ``df``.

    Examples
    --------
    >>> df = pd.DataFrame({"age": [30.0, None, 40.0, 50.0, 44.0]})
    >>> out = sc.impute(df)
    >>> out["age"].tolist()
    [30.0, 42.0, 40.0, 50.0, 44.0]
    >>> out["was_missing_age"].tolist()
    [False, True, False, False, False]
    >>> sc.impute(df, strategy="value", value=0, indicator=False)["age"].tolist()
    [30.0, 0.0, 40.0, 50.0, 44.0]
    """
    if strategy not in ("auto", "median", "mean", "mode", "value"):
        raise ValueError(f"strategy must be one of 'auto', 'median', 'mean', 'mode', 'value', not {strategy!r}")
    out = _work(df)
    cols = list(columns) if columns is not None else list(out.columns)
    existing = set(out.columns)
    for c in cols:
        miss = _missing_mask(out[c])
        n_missing = int(miss.sum())
        if n_missing == 0:
            continue
        present = out.loc[~miss, c]
        if strategy == "auto" and _impute_skip(out[c], present, n_missing):
            continue
        fill: Any
        if strategy == "value":
            fill = value
        elif strategy in ("median", "mean") or (strategy == "auto" and column_type(out[c]) == "number"):
            nums = pd.to_numeric(present, errors="coerce").dropna()
            if nums.empty:
                continue
            fill = float(nums.mean()) if strategy == "mean" else float(nums.median())
        else:
            vc = present.value_counts()
            if vc.empty:
                continue
            fill = vc.index[0]
        if indicator:
            name = "was_missing_" + (snake_case(str(c)) or str(c))
            if name not in existing:
                loc = list(out.columns).index(c) + 1
                out.insert(loc, name, miss.astype(bool))
                existing.add(name)
        out[c] = out[c].where(~miss, fill)
    return out


def cap_outliers(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, k: float = 1.5) -> pd.DataFrame:
    """Pull the extreme values of number columns in to a limit, without dropping any row (winsorising).

    The limits are the Tukey fences: the lower quartile minus ``k`` times
    the interquartile range (the distance between the lower and upper
    quartiles), and the upper quartile plus ``k`` times that range. A value
    beyond a fence is replaced by the fence; values inside are unchanged
    and missing cells stay missing. In ``sc.clean`` this is the
    ``"cap-outliers"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to cap. Left out: every number column, except those
        where capping makes no sense: a column whose name contains ``year``
        or ``yr`` (a year is a fact, not a spread of values), one whose
        quartiles are equal, one with nothing beyond the fences at
        ``k = 1.5``, and one whose values are all different and whose name
        ends in ``id``, ``no``, ``num``, ``number``, ``ref`` or ``code``
        (an identifier). A number column named here is capped without
        those exceptions; a named column that is not numeric is ignored.
    k : float, default 1.5
        How many interquartile ranges beyond the quartiles the fences sit.
        1.5 is the usual choice; 3 caps only the far outliers.

    Returns
    -------
    DataFrame
        A new frame in which the capped columns are decimal number columns
        (``float64``). All other columns, and the rows, are as in ``df``.

    Examples
    --------
    >>> df = pd.DataFrame({"paid": [10.0, 12, 11, 13, 12, 500]})
    >>> sc.cap_outliers(df)["paid"].tolist()
    [10.0, 12.0, 11.0, 13.0, 12.0, 15.0]
    >>> sc.cap_outliers(df, k=3)["paid"].tolist()[-1]
    17.25
    """
    out = _work(df)
    cols = list(columns) if columns is not None else list(out.columns)
    for c in cols:
        if not pd.api.types.is_numeric_dtype(out[c]) or pd.api.types.is_bool_dtype(out[c]):
            continue
        if columns is None and _cap_skip(out[c], str(c)):
            continue
        v = out[c].astype(float)
        q1, q3 = v.quantile([0.25, 0.75])
        lo, hi = q1 - k * (q3 - q1), q3 + k * (q3 - q1)
        if hi <= lo:
            continue
        out[c] = v.clip(lower=lo, upper=hi)
    return out


def dedupe(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Drop the rows that repeat an earlier row, keeping the first of each.

    In ``sc.clean`` this is the ``"drop-duplicates"`` step, which always
    compares whole rows.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns that decide whether two rows are the same. Left out:
        all of them, so only exact copies are dropped. Given: a row is
        dropped when an earlier row has the same values in these columns,
        whatever the other columns hold.

    Returns
    -------
    DataFrame
        A new frame without the repeated rows, in the original order and
        with the rows numbered again from 0.

    Examples
    --------
    >>> df = sc.sample("dirty")
    >>> len(df), len(sc.dedupe(df))
    (53, 50)
    >>> len(sc.dedupe(df, ["Email"]))
    9
    """
    df = plain_frame(df)
    return df.drop_duplicates(subset=list(columns) if columns is not None and len(columns) else None).reset_index(drop=True)


def drop_empty(df: pd.DataFrame, threshold: float = 0.95) -> pd.DataFrame:
    """Drop the columns that are almost entirely empty.

    A cell is empty when it is missing (None, NaN, NaT) or, in a text
    column, an empty string. In ``sc.clean`` this is the
    ``"drop-empty-cols"`` step, with the threshold fixed at 0.95.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    threshold : float, default 0.95
        A column is dropped when more than this share of its cells is
        empty: 0.95 drops columns over 95 % empty, 0.5 those over half
        empty.

    Returns
    -------
    DataFrame
        A new frame without those columns. When every column would be
        dropped, none is: the frame comes back whole.

    Examples
    --------
    >>> df = sc.sample("dirty")
    >>> [c for c in df.columns if c not in sc.drop_empty(df).columns]
    ['notes', 'internal_ref_v2']
    """
    df = plain_frame(df)
    miss = {c: float(_missing_mask(df[c]).mean()) for c in df.columns}
    cols = [c for c in df.columns if miss[c] > threshold]
    if not cols or len(cols) == len(df.columns):
        return df.copy()
    return df.drop(columns=cols)


def drop_constant(df: pd.DataFrame) -> pd.DataFrame:
    """Drop the columns that hold the same value in every filled cell, since they tell the rows apart in nothing.

    Empty cells are not counted, so a column that is ``"ZA"`` wherever it
    is filled is dropped. A column with no filled cell at all is left to
    ``sc.drop_empty``. In ``sc.clean`` this is the ``"drop-constant-cols"``
    step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.

    Returns
    -------
    DataFrame
        A new frame without those columns. When every column would be
        dropped (a frame with one row, say), none is: the frame comes back
        whole.

    Examples
    --------
    >>> df = sc.sample("dirty")
    >>> [c for c in df.columns if c not in sc.drop_constant(df).columns]
    ['country']
    """
    df = plain_frame(df)
    cols = []
    for c in df.columns:
        present = df[c][~_missing_mask(df[c])]
        if len(present) and present.astype(str).nunique() == 1:
            cols.append(c)
    if not cols or len(cols) == len(df.columns):
        return df.copy()
    return df.drop(columns=cols)


def lowercase(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """Lower-case the text columns in which the same label is written in different cases (``WEST``, ``West``, ``west``).

    Every text cell of a chosen column is put in lower case, so the
    spellings become one label. In ``sc.clean`` this is the
    ``"lowercase-categoricals"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.
    columns : sequence of str, optional
        The columns to lower-case. Left out: the text columns in which at
        least two of the 8 commonest values differ only by case. Other
        text columns, such as names and free text, are left alone. A text
        column named here is lower-cased whatever it holds; a column that
        is not text is ignored.

    Returns
    -------
    DataFrame
        A new frame with the chosen columns in lower case. All other
        columns, and the rows, are as in ``df``.

    Examples
    --------
    >>> df = pd.DataFrame({"region": ["WEST", "West", "west", "East"], "name": ["Ann", "Bob", "Cy", "Di"]})
    >>> out = sc.lowercase(df)
    >>> out["region"].tolist(), out["name"].tolist()
    (['west', 'west', 'west', 'east'], ['Ann', 'Bob', 'Cy', 'Di'])
    """
    out = _work(df)
    cols = list(columns) if columns is not None else [c for c in out.columns if _case_merges(out[c]) > 0]
    for c in cols:
        out[c] = _apply_strings(out[c], str.lower)
    return out


def snake_names(df: pd.DataFrame) -> pd.DataFrame:
    """Rename the columns to snake_case: lower-case words joined by underscores (``"Customer Name"`` becomes ``customer_name``).

    Each name is converted by ``sc.snake_case``. Names already in that
    form are kept. The data is not touched. In ``sc.clean`` this is the
    ``"rename-snake-case"`` step.

    Parameters
    ----------
    df : DataFrame
        The dataset. It is not changed.

    Returns
    -------
    DataFrame
        A new frame with the columns renamed. When two columns would end
        up with the same name (``"A b"`` beside ``"a_b"``), no column is
        renamed at all and the frame comes back with its names as they
        were.

    Examples
    --------
    >>> sc.snake_names(sc.sample("dirty")).columns.tolist()[:4]
    ['customer_name', 'email', 'joined_date', 'region']
    """
    mapping: Dict[str, str] = {}
    taken = set(map(str, df.columns))
    for c in df.columns:
        s = snake_case(str(c))
        if s is None:
            continue
        if s in taken or s in mapping.values():
            return df.copy()
        mapping[c] = s
    return df.rename(columns=mapping)


# ── analyser internals ──────────────────────────────────────────────────────

def _share(col: pd.Series, pred: Callable[[str], bool]) -> float:
    """Share of candidate string cells (non-missing-token) satisfying ``pred``; 0 when fewer than 4 candidates."""
    if not is_text(col):
        return 0.0
    mask = _str_mask(col)
    if not mask.any():
        return 0.0
    vc = col[mask].value_counts()
    cand = [(v, c) for v, c in vc.items() if v.strip() and v.strip().lower() not in MISSING_TOKENS]
    n = sum(c for _, c in cand)
    if n < 4:
        return 0.0
    return sum(c for v, c in cand if pred(v.strip())) / n


def _bool_cell(v: Any) -> bool:
    """A cell the booleans step keeps as it stands: a real boolean, or the number 1 or 0."""
    if isinstance(v, (bool, np.bool_)):
        return True
    return isinstance(v, (int, float, np.integer, np.floating)) and v in (0, 1)


def _bool_cell_value(v: Any) -> Any:
    return bool(v) if isinstance(v, (bool, np.bool_, int, float, np.integer, np.floating)) else v


def _bool_candidate(col: pd.Series) -> bool:
    if not is_text(col):
        return False
    mask = _str_mask(col)
    if not mask.any():
        return False
    vc = col[mask].value_counts()
    cand = [(v.strip().lower(), c, v) for v, c in vc.items() if v.strip() and v.strip().lower() not in MISSING_TOKENS]
    n = sum(c for _, c, _ in cand)
    if n < 4:
        return False
    t = sum(c for v, c, _ in cand if v in TRUE_TOKENS)
    f = sum(c for v, c, _ in cand if v in FALSE_TOKENS)
    other = n - t - f
    noncanon = sum(c for v, c, raw in cand if (v in TRUE_TOKENS or v in FALSE_TOKENS) and raw not in ("true", "false"))
    return t > 0 and f > 0 and other / n <= 0.05 and noncanon > 0


def _sentinel_values(col: pd.Series) -> Set[float]:
    v = pd.to_numeric(col, errors="coerce").dropna()
    if v.empty:
        return set()
    q1, q3 = v.quantile([0.25, 0.75])
    iqr_ = q3 - q1
    if not np.isfinite(iqr_) or iqr_ <= 0:
        return set()
    lo_cut, hi_cut = q1 - 5 * iqr_, q3 + 5 * iqr_
    vc = v[v.isin(list(NUMERIC_SENTINELS))].value_counts()
    return {float(val) for val, cnt in vc.items() if cnt >= 3 and not (lo_cut < val < hi_cut)}


def _case_merges(col: pd.Series) -> int:
    if not is_text(col):
        return 0
    mask = _str_mask(col)
    if not mask.any():
        return 0
    top = col[mask].value_counts().head(8)
    if len(top) < 2:
        return 0
    groups: Dict[str, int] = {}
    for v in top.index:
        groups[v.lower()] = groups.get(v.lower(), 0) + 1
    return sum(n - 1 for n in groups.values() if n > 1)


def _impute_skip(col: pd.Series, present: pd.Series, n_missing: int, ctype: Optional[str] = None) -> Optional[str]:
    count = len(col)
    n_present = len(present)
    if n_present < 4:
        return "too few known values to learn a fill from"
    if n_missing / count > 0.95:
        return "over 95% missing: a fill would be inventing the column"
    t = ctype or column_type(col)
    if t == "date":
        return "a date has no defensible constant fill"
    if t == "number":
        return None
    uniq = present.nunique()
    if uniq > max(20, n_present * 0.02):
        return "reads as an identifier or free text"
    vc = present.value_counts()
    if vc.empty or vc.iloc[0] / n_present < 0.02:
        return "no value is common enough to stand as the mode"
    return None


def _cap_skip(col: pd.Series, name: str) -> Optional[str]:
    if _YEAR_COL_RE.search(name):
        return "a year is a calendar fact, not a distribution to winsorise"
    v = pd.to_numeric(col, errors="coerce").dropna()
    if v.empty:
        return "no numeric values"
    q1, q3 = v.quantile([0.25, 0.75])
    iqr_ = q3 - q1
    if iqr_ <= 0:
        return "Q1 equals Q3, so both fences land on one value"
    lo, hi = q1 - 1.5 * iqr_, q3 + 1.5 * iqr_
    if not ((v < lo) | (v > hi)).any():
        return "nothing sits outside the fences"
    if v.nunique() == len(v) and _ID_NAME_RE.search(name):
        return "every value is distinct and the name reads as an identifier"
    return None


def _analyse(df: pd.DataFrame) -> List[Dict[str, Any]]:
    """One pass of the IDE's analyser: the ops the data asks for, with evidence. One scan per column, vectorised."""
    ops: List[Dict[str, Any]] = []
    cols = list(df.columns)
    year_now = date.today().year
    types = {c: column_type(df[c]) for c in cols}
    info = {c: _TextInfo(df[c]) for c in cols if is_text(df[c])}
    str_cols = list(info)
    nmiss = {c: int(_missing_mask(df[c]).sum()) for c in cols}

    def add(key: str, **kw: Any) -> None:
        ops.append({"op": key, "safe": key in SAFE_OPS, **kw})

    # table-wide string hygiene
    n_enc = sum(info[c].count(info[c].enc) for c in str_cols)
    if n_enc:
        add("fix-encoding", cells=n_enc, columns=[], why="mojibake, NBSP or zero-width characters")
    n_trim = sum(info[c].count(info[c].trim) for c in str_cols)
    if n_trim:
        add("trim", cells=n_trim, columns=[], why="leading / trailing whitespace")
    n_ws = sum(info[c].count(info[c].ws) for c in str_cols)
    if n_ws:
        add("collapse-whitespace", cells=n_ws, columns=[], why="runs of internal whitespace")
    found: Dict[str, int] = {}
    for c in str_cols:
        ti = info[c]
        if ti.missing.any():
            for tok, cnt in zip(ti.stripped[ti.missing.to_numpy()], ti.counts[ti.missing.to_numpy()]):
                found[str(tok)] = found.get(str(tok), 0) + int(cnt)
    if found:
        add("missing-tokens", cells=sum(found.values()), columns=[], why="missing markers: " + ", ".join(sorted(found)[:12]))

    # typed parses
    claimed: Set[str] = set()
    num_cols = [c for c in str_cols if types[c] == "string" and info[c].share(info[c].numeric) >= 0.8]
    if num_cols:
        claimed.update(num_cols)
        add("parse-numeric", cells=sum(info[c].count(info[c].numeric) for c in num_cols), columns=num_cols, why="≥ 80 % of cells parse as numbers")
    date_cols = [c for c in str_cols if c not in claimed and types[c] != "number" and info[c].share(info[c].date) >= 0.8]
    if date_cols:
        claimed.update(date_cols)
        add("parse-dates", cells=sum(info[c].count(info[c].date) for c in date_cols), columns=date_cols, why="≥ 80 % of cells are date-shaped")
    bool_cols = [c for c in str_cols if c not in claimed and _bool_candidate_info(info[c])]
    if bool_cols:
        claimed.update(bool_cols)
        add("standardise-booleans", cells=sum(info[c].count(info[c].bool_true | info[c].bool_false) for c in bool_cols), columns=bool_cols, why="two boolean spellings, ≤ 5 % other values")
    sent_cols = []
    sent_cells = 0
    for c in cols:
        if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c]):
            vals = _sentinel_values(df[c])
            if vals:
                sent_cols.append(c)
                sent_cells += int(df[c].isin(list(vals)).sum())
    if sent_cols:
        add("replace-numeric-sentinels", cells=sent_cells, columns=sent_cols, why="recurring sentinel values ≥ 5 IQR outside the body")
    coerce_cols = [c for c in str_cols if types[c] == "number"]
    if coerce_cols:
        add("coerce-numeric", cells=sum(info[c].n_str for c in coerce_cols), columns=coerce_cols, why="number-typed columns holding string residue")
        claimed.update(coerce_cols)

    # recode near-duplicate labels (at most one per plan)
    best: Optional[Tuple[str, str, str, int]] = None
    for c in str_cols:
        ti = info[c]
        if ti.n_str == 0:
            continue
        top = [(str(v), int(n)) for v, n in zip(ti.uniq.head(8), ti.counts.head(8))]
        hit = _near_duplicate(top, len(df) - nmiss[c])
        if hit and (best is None or hit[2] > best[3]):
            best = (c, hit[0], hit[1], hit[2])
    if best:
        add("recode-value", cells=best[3], columns=[best[0]], why=f'"{best[1]}" looks like a misspelling of "{best[2]}"', recode={"column": best[0], "from": best[1], "to": best[2]})

    # future years
    fy_cols = []
    fy_cells = 0
    for c in cols:
        if pd.api.types.is_numeric_dtype(df[c]) and _YEAR_COL_RE.search(str(c)):
            v = pd.to_numeric(df[c], errors="coerce").dropna()
            if len(v) and v.min() >= 1900 and v.max() <= 2100 and v.max() > year_now:
                n = int(((v > year_now) & (v % 1 == 0)).sum())
                if n:
                    fy_cols.append(c)
                    fy_cells += n
    if fy_cols:
        add("null-future-years", cells=fy_cells, columns=fy_cols, why=f"years after {year_now}")

    # duplicates
    n_dupes = int(df.duplicated().sum())
    if n_dupes:
        add("drop-duplicates", cells=n_dupes, columns=[], why="exact duplicate rows")

    # empty / constant columns
    empty_cols = [c for c in cols if len(df) and nmiss[c] / len(df) > 0.95]
    if empty_cols and len(empty_cols) < len(cols):
        add("drop-empty-cols", cells=len(empty_cols), columns=empty_cols, why="> 95 % missing")
    const_cols = []
    for c in cols:
        present = len(df) - nmiss[c]
        if present and df[c][~_missing_mask(df[c])].astype(str).nunique() == 1:
            const_cols.append(c)
    if const_cols and len(const_cols) < len(cols):
        add("drop-constant-cols", cells=len(const_cols), columns=const_cols, why="single-valued")

    # lower-case categoricals
    lc = {c: _case_merges_info(info[c]) for c in str_cols}
    lc_cols = [c for c in str_cols if lc[c] > 0]
    if lc_cols:
        add("lowercase-categoricals", cells=sum(lc[c] for c in lc_cols), columns=lc_cols, why="labels differing only by case")

    # learned ops, held back on columns unsettled by this pass
    unsettled: Set[str] = set()
    for o in ops:
        if o["op"] == "missing-tokens":
            unsettled.update(str_cols)
        unsettled.update(o.get("columns", []))
    cap_cols = [c for c in cols if c not in unsettled and pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c]) and _cap_skip(df[c], str(c)) is None]
    if cap_cols:
        n = 0
        for c in cap_cols:
            v = pd.to_numeric(df[c], errors="coerce").dropna()
            q1, q3 = v.quantile([0.25, 0.75])
            lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
            n += int(((v < lo) | (v > hi)).sum())
        add("cap-outliers", cells=n, columns=cap_cols, why="values outside the Tukey fences")
    imp_cols = []
    imp_cells = 0
    for c in cols:
        if c in unsettled or nmiss[c] == 0:
            continue
        miss = _missing_mask(df[c])
        if _impute_skip(df[c], df.loc[~miss, c], nmiss[c], types[c]):
            continue
        imp_cols.append(c)
        imp_cells += nmiss[c]
    if imp_cols:
        add("impute-missing", cells=imp_cells, columns=imp_cols, why="median (numeric) / mode (categorical) fills with was_missing_* indicators")

    # snake-case headers
    mapping = {}
    collision = False
    taken = set(map(str, cols))
    for c in cols:
        sn = snake_case(str(c))
        if sn is None:
            continue
        if sn in taken or sn in mapping.values():
            collision = True
            break
        mapping[c] = sn
    if mapping and not collision:
        add("rename-snake-case", cells=len(mapping), columns=list(mapping), why="headers with spaces, punctuation or CamelCase")
    return ops


def _missing_mask(col: pd.Series) -> pd.Series:
    """Vectorised Scelo "missing": null / NA / NaT or the empty string."""
    m = col.isna()
    if is_text(col):
        m = m | (col.astype(object) == "")
    return m


def _bool_candidate_info(ti: "_TextInfo") -> bool:
    if ti.n_cand < 4:
        return False
    t = ti.count(ti.bool_true)
    f = ti.count(ti.bool_false)
    other = ti.n_cand - t - f
    canon = ti.uniq.isin(["true", "false"]).fillna(False)
    noncanon = ti.count((ti.bool_true | ti.bool_false) & ~canon)
    return t > 0 and f > 0 and other / ti.n_cand <= 0.05 and noncanon > 0


def _case_merges_info(ti: "_TextInfo") -> int:
    top = ti.uniq.head(8)
    if len(top) < 2:
        return 0
    groups = top.str.lower().value_counts()
    return int((groups[groups > 1] - 1).sum())


_OP_TITLES = {
    "fix-encoding": "fix encoding", "trim": "trim whitespace", "collapse-whitespace": "collapse internal whitespace",
    "missing-tokens": "null missing markers", "parse-numeric": "parse numbers", "parse-dates": "parse dates",
    "standardise-booleans": "standardise booleans", "replace-numeric-sentinels": "null numeric sentinels",
    "coerce-numeric": "coerce numeric residue", "recode-value": "recode near-duplicate label",
    "null-future-years": "null future years", "drop-duplicates": "drop duplicate rows",
    "drop-empty-cols": "drop empty columns", "drop-constant-cols": "drop constant columns",
    "lowercase-categoricals": "lower-case categoricals", "rename-snake-case": "snake_case headers",
    "cap-outliers": "cap outliers to the Tukey fences", "impute-missing": "impute missing values",
}


@tool
def suggest(df: pd.DataFrame) -> Table:
    """List the cleaning steps a dataset needs, with the evidence for each, without changing anything.

    This is the plan ``sc.clean`` works from. Every column is examined
    once and each step that finds something to do gets a row. Steps marked
    safe repair or type values without losing information; they are the
    ones ``sc.clean(df)`` runs. The others change or remove data and run
    only with ``sc.clean(df, "all")`` or when you name them.

    Parameters
    ----------
    df : DataFrame
        The dataset to examine. It is not changed.

    Returns
    -------
    Table
        One row per proposed step, with the columns

        - ``op``: the step's name, as ``sc.clean`` takes it
          (``"parse-dates"``);
        - ``title``: the step in words;
        - ``safe``: ``True`` when ``sc.clean(df)`` runs it by default;
        - ``cells``: how much it would touch: cells for most steps, rows
          for ``drop-duplicates``, columns for the steps that drop or
          rename columns, label spellings for ``lowercase-categoricals``;
        - ``columns``: the columns it would touch, separated by commas.
          Empty for the steps that look at every text column or at whole
          rows;
        - ``why``: the evidence.

        A step with nothing to do has no row, and at most one misspelt
        label (``recode-value``) is proposed at a time. The note says how
        many of the steps are safe; on clean data the table is empty and
        the note says so.

    Examples
    --------
    >>> plan = sc.suggest(sc.sample("dirty"))
    >>> plan["op"].tolist()[:4]
    ['fix-encoding', 'collapse-whitespace', 'missing-tokens', 'parse-numeric']
    >>> plan.loc[plan["op"] == "parse-dates", "columns"].item()
    'Joined Date'
    """
    ops = _analyse(df)
    rows = [{"op": o["op"], "title": _OP_TITLES[o["op"]], "safe": o["safe"], "cells": o["cells"],
             "columns": ", ".join(map(str, o.get("columns", []))), "why": o["why"]} for o in ops]
    t = Table(pd.DataFrame(rows, columns=["op", "title", "safe", "cells", "columns", "why"]),
              title=f"cleaning plan · {len(ops)} op(s) · {len(df):,} rows × {df.shape[1]} cols", stage="soft")
    if not ops:
        t.notes.append("Nothing to clean: no op found anything to do.")
    else:
        t.notes.append(f"{sum(1 for o in ops if o['safe'])} safe op(s) run with clean(df); {sum(1 for o in ops if not o['safe'])} need clean(df, \"all\") or an explicit list.")
    return t


def _apply_plan(df: pd.DataFrame, ops: List[Dict[str, Any]], enabled: Set[str]) -> Tuple[pd.DataFrame, List[str]]:
    """Apply the enabled ops of a plan in the IDE's order; returns (frame, what-was-done lines)."""
    done: List[str] = []
    out = df
    by_key = {o["op"]: o for o in ops}

    def on(key: str) -> Optional[Dict[str, Any]]:
        return by_key.get(key) if key in enabled else None

    for key, fn in (("fix-encoding", fix_encoding), ("trim", trim), ("collapse-whitespace", collapse_ws), ("missing-tokens", missing_tokens)):
        o = on(key)
        if o:
            out = fn(out)
            done.append(f"{_OP_TITLES[key]}: {o['cells']:,} cells")
    o = on("recode-value")
    if o:
        r = o["recode"]
        out = recode(out, r["column"], r["from"], r["to"])
        done.append(f"recode `{r['column']}`: \"{r['from']}\" → \"{r['to']}\" ({o['cells']} cells)")
    o = on("standardise-booleans")
    if o:
        out = booleans(out, o["columns"])
        done.append(f"booleans: {', '.join(map(str, o['columns']))}")
    o = on("parse-dates")
    if o:
        before = {c: int(_missing_mask(out[c]).sum()) for c in o["columns"]}
        out = parse_dates(out, o["columns"])
        unparsed = {c: int(out[c].isna().sum()) - before[c] for c in o["columns"]}
        extra = "; ".join(f"{c}: {n} unparseable → null" for c, n in unparsed.items() if n > 0)
        done.append(f"dates: {', '.join(map(str, o['columns']))}" + (f" ({extra})" if extra else ""))
    o = on("parse-numeric")
    if o:
        before = {c: int(_missing_mask(out[c]).sum()) for c in o["columns"]}
        out = parse_numbers(out, o["columns"])
        unparsed = {c: int(out[c].isna().sum()) - before[c] for c in o["columns"]}
        extra = "; ".join(f"{c}: {n} unparseable → null" for c, n in unparsed.items() if n > 0)
        done.append(f"numbers: {', '.join(map(str, o['columns']))}" + (f" ({extra})" if extra else ""))
    o = on("coerce-numeric")
    if o:
        out = coerce_numeric(out, o["columns"])
        done.append(f"coerce numeric residue: {', '.join(map(str, o['columns']))}")
    o = on("replace-numeric-sentinels")
    if o:
        out = sentinels(out, o["columns"])
        done.append(f"sentinels → null: {', '.join(map(str, o['columns']))} ({o['cells']} cells)")
    o = on("null-future-years")
    if o:
        out = future_years(out, o["columns"])
        done.append(f"future years → null: {', '.join(map(str, o['columns']))} ({o['cells']} cells)")
    o = on("lowercase-categoricals")
    if o:
        out = lowercase(out, o["columns"])
        done.append(f"lower-case: {', '.join(map(str, o['columns']))}")
    o = on("drop-duplicates")
    if o:
        n0 = len(out)
        out = dedupe(out)
        done.append(f"duplicates dropped: {n0 - len(out)} rows")
    dropped: List[str] = []
    for key in ("drop-empty-cols", "drop-constant-cols"):
        o = on(key)
        if o:
            dropped.extend(o["columns"])
    if dropped:
        out = out.drop(columns=[c for c in dropped if c in out.columns])
        done.append(f"columns dropped (empty / constant): {', '.join(map(str, dropped))}")
    o = on("rename-snake-case")
    if o:
        out = snake_names(out)
        done.append(f"headers snake_cased: {len(o['columns'])}")
    rename = {c: (snake_case(str(c)) or c) for c in dropped} if on("rename-snake-case") else {}
    o = on("cap-outliers")
    if o:
        cols = [(_rename(c, on("rename-snake-case"))) for c in o["columns"]]
        cols = [c for c in cols if c in out.columns]
        out = cap_outliers(out, cols)
        done.append(f"outliers capped: {', '.join(map(str, cols))} ({o['cells']} values)")
    o = on("impute-missing")
    if o:
        cols = [(_rename(c, on("rename-snake-case"))) for c in o["columns"]]
        cols = [c for c in cols if c in out.columns]
        out = impute(out, cols)
        done.append(f"imputed: {', '.join(map(str, cols))} ({o['cells']} cells, was_missing_* indicators added)")
    return out, done


def _rename(c: Any, snake_op: Optional[Dict[str, Any]]) -> Any:
    if snake_op and c in snake_op["columns"]:
        return snake_case(str(c)) or c
    return c


def _need_columns(df: pd.DataFrame, cols: Iterable[Any]) -> None:
    have = list(df.columns)
    for c in cols:
        if c not in have:
            near = difflib.get_close_matches(str(c), [str(h) for h in have], n=3, cutoff=0.6)
            hint = f" Did you mean {', '.join(repr(n) for n in near)}?" if near else ""
            raise KeyError(f"column {c!r} is not in the data.{hint} The columns are: {', '.join(map(str, have))}.")


def _column_methods(column: Any, value: Any) -> List[Tuple[str, Any]]:
    """One column's entry in a per-column plan as [(op, argument)]: a name, a list of names, or {name: argument}."""
    if isinstance(value, str):
        items: List[Tuple[Any, Any]] = [(value, None)]
    elif isinstance(value, Mapping):
        items = list(value.items())
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = []
        for v in value:
            if isinstance(v, str):
                items.append((v, None))
            elif isinstance(v, Mapping):
                items.extend(v.items())
            else:
                raise TypeError(f"column {column!r}: a cleaning method is a name (\"dates\") or a name with its setting ({{\"impute\": \"median\"}}); got {type(v).__name__}.")
    else:
        raise TypeError(f"column {column!r}: give a cleaning method name, a list of them, or {{name: setting}}; got {type(value).__name__}.")
    out: List[Tuple[str, Any]] = []
    for name, arg in items:
        raw = str(name).strip().lower().replace("_", "-")
        if raw in ("median", "mean", "mode") and arg is None:
            op, arg = "impute-missing", raw
        else:
            op = _norm_op(str(name))
        if op in _FRAME_OPS:
            raise ValueError(f"{name!r} works on whole rows or on the whole table, so it cannot be given for one column ({column!r}). Run it on its own: clean(df, [{str(name)!r}]).")
        out.append((op, arg))
    return out


def _as_list(arg: Any) -> List[Any]:
    return [arg] if isinstance(arg, (str, bytes)) or not isinstance(arg, Iterable) else list(arg)


def _apply_column_op(df: pd.DataFrame, col: Any, op: str, arg: Any) -> pd.DataFrame:
    """Run one op on one column, with the setting it was given."""
    if op == "fix-encoding":
        return fix_encoding(df, [col])
    if op == "trim":
        return trim(df, [col])
    if op == "collapse-whitespace":
        return collapse_ws(df, [col])
    if op == "missing-tokens":
        return missing_tokens(df, [col], tokens=None if arg is None else [str(t) for t in _as_list(arg)])
    if op == "recode-value":
        if not isinstance(arg, Mapping) or not arg:
            raise ValueError(f"column {col!r}: recode needs the values to replace, as {{old: new}}: {{{col!r}: {{\"recode\": {{\"Pendng\": \"Pending\"}}}}}}.")
        for frm, to in arg.items():
            df = recode(df, col, frm, to)
        return df
    if op == "standardise-booleans":
        return booleans(df, [col])
    if op == "parse-dates":
        key = arg if isinstance(arg, bool) or arg is None else str(arg).strip().lower().replace("_", "-")
        day_first = {None: None, True: True, False: False, "auto": None, "dmy": True, "day-first": True, "dayfirst": True,
                     "mdy": False, "month-first": False, "monthfirst": False}.get(key, "?")
        if day_first == "?":
            raise ValueError(f"column {col!r}: dates take \"dmy\" (day first), \"mdy\" (month first) or \"auto\" (decided from the unambiguous cells); got {arg!r}.")
        return parse_dates(df, [col], day_first=day_first)
    if op == "parse-numeric":
        return parse_numbers(df, [col])
    if op == "coerce-numeric":
        return coerce_numeric(df, [col])
    if op == "replace-numeric-sentinels":
        return sentinels(df, [col], values=None if arg is None else [float(v) for v in _as_list(arg)])
    if op == "null-future-years":
        return future_years(df, [col], max_year=None if arg is None else int(arg))
    if op == "lowercase-categoricals":
        return lowercase(df, [col])
    if op == "cap-outliers":
        return cap_outliers(df, [col], k=1.5 if arg is None else float(arg))
    if op == "impute-missing":
        if arg is None or (isinstance(arg, str) and arg.strip().lower() in _IMPUTE_STRATEGIES):
            return impute(df, [col], strategy="auto" if arg is None else arg.strip().lower())
        return impute(df, [col], strategy="value", value=arg)
    raise KeyError(op)  # pragma: no cover


def _cell_text(v: Any) -> str:
    """A cell as written, so that retyping alone ("5" read as 5) does not count as a change."""
    if isinstance(v, (bool, np.bool_)):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    if isinstance(v, (float, np.floating)):
        return str(int(v)) if float(v).is_integer() and abs(v) < 1e15 else repr(float(v))
    if isinstance(v, (datetime, np.datetime64)):
        t = pd.Timestamp(v)
        return t.strftime("%Y-%m-%d") if t == t.normalize() else t.isoformat(sep=" ")
    return str(v)


def _column_change(before: pd.Series, after: pd.Series) -> Tuple[int, int, int]:
    """(cells whose written value changed, cells emptied, cells filled) between two versions of a column."""
    bm, am = _missing_mask(before).to_numpy(), _missing_mask(after).to_numpy()
    both = ~bm & ~am
    b, a = before.to_numpy(dtype=object)[both], after.to_numpy(dtype=object)[both]
    changed = sum(1 for x, y in zip(b, a) if _cell_text(x) != _cell_text(y)) if len(b) else 0
    return int(changed), int((am & ~bm).sum()), int((bm & ~am).sum())


def _why_unchanged(df: pd.DataFrame, col: Any, op: str, arg: Any) -> str:
    c = df[col]
    if op in ("cap-outliers", "replace-numeric-sentinels", "null-future-years") and (not pd.api.types.is_numeric_dtype(c) or pd.api.types.is_bool_dtype(c)):
        return " The column does not hold numbers yet: give it \"numbers\" as well."
    if op == "impute-missing" and (arg is None or arg == "auto"):
        miss = _missing_mask(c)
        if int(miss.sum()):
            why = _impute_skip(c, c[~miss], int(miss.sum()))
            if why:
                return f" Left alone: {why}. Name a fill to insist, for example {{\"impute\": \"mode\"}} or {{\"impute\": 0}}."
    return ""


def _clean_columns(df: pd.DataFrame, spec: Mapping[Any, Any]) -> Tuple[pd.DataFrame, List[str]]:
    """Apply a per-column plan {column: method(s)}: each column gets exactly what was asked, in the IDE's order."""
    _need_columns(df, spec.keys())
    plan = [(col, op, arg) for col, value in spec.items() for op, arg in _column_methods(col, value)]
    out = df
    notes: List[str] = []
    for op in _COLUMN_OP_ORDER:
        for col, o, arg in plan:
            if o != op:
                continue
            before = out[col]
            n_cols = out.shape[1]
            out = _apply_column_op(out, col, op, arg)
            changed, emptied, filled = _column_change(before, out[col])
            setting = "" if arg is None else f" ({', '.join(f'{k!r} → {v!r}' for k, v in arg.items()) if isinstance(arg, Mapping) else ', '.join(_cell_text(v) for v in _as_list(arg))})"
            parts = [f"{changed:,} cell(s) rewritten"] if changed else []
            if emptied:
                parts.append(f"{emptied:,} emptied")
            if filled:
                parts.append(f"{filled:,} filled" + (", was_missing indicator added" if out.shape[1] > n_cols else ""))
            notes.append(f"{col}: {_OP_TITLES[op]}{setting}: " + (", ".join(parts) + "." if parts else "nothing to change." + _why_unchanged(out, col, op, arg)))
    return out, notes


def _write_back(full: pd.DataFrame, part: pd.DataFrame, cols: Sequence[Any]) -> pd.DataFrame:
    """Put the cleaned columns back where they were; a column cleaning added (was_missing_*) follows the one it describes."""
    chosen = set(cols)
    part_cols = list(part.columns)
    pieces: List[pd.Series] = []
    for c in full.columns:
        if c not in chosen:
            pieces.append(full[c])
            continue
        i = part_cols.index(c)
        pieces.append(part[c])
        j = i + 1
        while j < len(part_cols) and part_cols[j] not in chosen:
            if part_cols[j] not in full.columns:
                pieces.append(part[part_cols[j]])
            j += 1
    return pd.concat(pieces, axis=1)


@tool
def clean(
    df: pd.DataFrame,
    ops: Union[None, str, Sequence[str], Mapping[Any, Any]] = None,
    *,
    columns: Union[None, str, Sequence[str]] = None,
    passes: Optional[int] = None,
) -> Table:
    """Clean a dataset: fix what is safe to fix, or everything, or the steps you name, on the whole table or column by column.

    There are four ways to say what to do, all through ``ops``:

    - ``clean(df)`` runs the nine *safe* steps once. They repair and type
      values without losing information.
    - ``clean(df, "all")`` also runs the steps that change or remove data
      (fill gaps, cap outliers, drop duplicates and so on) and repeats until
      nothing is left to do, at most eight times.
    - ``clean(df, ["dates", "numbers", "dedupe"])`` runs only the steps named.
    - ``clean(df, {"paid": "numbers", "dob": "dates", "age": {"impute": "median"}})``
      gives each column its own method. Every step named is applied to that
      column whether or not ``suggest`` proposed it, and nothing else is
      touched.

    In the first three forms a step runs only where the data shows it is
    needed (see ``suggest(df)`` for the plan and the evidence), and
    ``columns`` limits it to the columns you list. Nothing is printed: the
    notes on the result list exactly what changed.

    Parameters
    ----------
    df : DataFrame
        The dataset to clean. It is not modified; a cleaned copy is returned.
    ops : str, list of str or dict, optional
        What to do.

        - ``None`` or ``"safe"`` (default): the safe steps, marked (safe) below.
        - ``"all"``: every step, repeated until the data is clean.
        - a step name or a list of them: only those steps.
        - a dict ``{column: method}``: a method for each column. A method
          is a step name, a list of step names, or ``{step: setting}`` for a
          step that takes a setting (shown in brackets below).

        The steps, with the short names that are also accepted:

        - ``"fix-encoding"`` (safe; "encoding", "mojibake"): repair garbled
          accents ("Ã©" to "é") and drop invisible characters.
        - ``"trim"`` (safe; "strip", "whitespace"): remove spaces at the
          start and end of text.
        - ``"collapse-whitespace"`` (safe; "collapse"): turn runs of spaces
          inside text into one space.
        - ``"missing-tokens"`` (safe; "missing", "nulls"): empty the cells
          that only say the value is missing ("N/A", "?", "-", "TBD",
          "null"). [setting: your own list of markers]
        - ``"standardise-booleans"`` (safe; "booleans", "bool"): turn yes /
          no, Y / N, true / false, on / off into True / False.
        - ``"parse-dates"`` (safe; "dates"): read dates written as text, in
          mixed formats, as dates. [setting: "dmy" day first, "mdy" month
          first, "auto" decided from the unambiguous cells (default)]
        - ``"parse-numeric"`` (safe; "numbers", "money"): read numbers
          written as text ("R 1,200.50", "12%", "(300)") as numbers.
        - ``"coerce-numeric"`` (safe; "coerce"): in a number column with a
          few text leftovers, keep the leading number ("6+" to 6) and empty
          the rest.
        - ``"replace-numeric-sentinels"`` (safe; "sentinels"): empty
          placeholder numbers such as -999 or 9999 that stand far outside
          the column's real values. [setting: the values to empty]
        - ``"recode-value"`` ("recode", "typos"): replace a misspelt label
          with the common spelling next to it. [setting, per column only:
          ``{old: new}``]
        - ``"null-future-years"`` ("future-years"): empty years later than
          this year in a year column. [setting: the last year allowed]
        - ``"lowercase-categoricals"`` ("lowercase", "lower"): lower-case a
          text column whose values differ only by case (WEST, West, west).
        - ``"cap-outliers"`` ("cap", "winsorize", "clip", "outliers"): pull
          extreme numbers in to the Tukey fences, the quartiles plus or minus
          k times the interquartile range. Nothing is dropped. [setting: k,
          default 1.5]
        - ``"impute-missing"`` ("impute", "fill", "fillna"): fill empty
          cells and add a ``was_missing_<column>`` column marking them.
          [setting: "median", "mean", "mode", "auto" (median for numbers,
          the commonest value for text; default), or the value to fill
          with. "median", "mean" and "mode" may be given as the method
          itself]
        - ``"drop-duplicates"`` ("dedupe", "duplicates"): drop rows that
          repeat an earlier row exactly. Whole table only.
        - ``"drop-empty-cols"`` ("empty"): drop columns more than 95 %
          empty. Whole table only.
        - ``"drop-constant-cols"`` ("constant"): drop columns holding a
          single value. Whole table only.
        - ``"rename-snake-case"`` ("snake", "headers"): rename the columns
          to snake_case ("Customer Name" to customer_name). Whole table
          only.
    columns : str or list of str, optional
        Limit the cleaning to these columns. The four whole-table steps are
        left out. Not used with a dict in ``ops``, which names its own
        columns.
    passes : int, optional
        How many times to analyse and clean again, since one fix can reveal
        the next (a parsed number can show an outlier). Default 1, or 8 for
        ``"all"``. Stops early when nothing is left or the same plan comes
        back twice.

    Returns
    -------
    Table
        The cleaned dataset. ``result.notes`` lists every step taken with
        the cells and columns it touched, then one closing line with the
        shape before and after and what is still available.

    Examples
    --------
    >>> df = sc.sample("dirty")
    >>> sc.clean(df)                                        # the safe steps
    >>> sc.clean(df, "all")                                 # everything, until clean
    >>> sc.clean(df, ["dates", "numbers"], columns=["Joined Date", "premium_zar"])
    >>> sc.clean(df, {"premium_zar": ["numbers", {"cap": 3}], "Region": "lowercase", "age": ["sentinels", "median"]})
    """
    full = plain_frame(pd.DataFrame(df))  # the ops copy as they go
    rows0, cols0 = full.shape
    if isinstance(ops, Mapping):
        if columns is not None:
            raise ValueError("clean(df, {column: method}) already names its columns: leave columns= out.")
        working, notes = _clean_columns(full, ops)
        notes.append(f"{rows0:,}×{cols0} → {len(working):,}×{working.shape[1]} · {len(notes)} step(s) on {len(ops)} column(s), as asked.")
        return Table(working, title=f"clean · {len(df):,} rows", notes=notes, stage="soft")
    cols: Optional[List[Any]] = None
    if columns is not None:
        cols = list(dict.fromkeys(_as_list(columns)))
        _need_columns(full, cols)
    if ops is None or (isinstance(ops, str) and ops.lower() in ("safe", "default", "recommended")):
        enabled: Optional[Set[str]] = set(SAFE_OPS)
        max_passes = passes or 1
    elif isinstance(ops, str) and ops.lower() in ("all", "everything", "*"):
        enabled = None if cols is None else set(ALL_OPS) - set(_FRAME_OPS)
        max_passes = passes or AUTO_CLEAN_MAX_PASSES
    else:
        enabled = {_norm_op(o) for o in ([ops] if isinstance(ops, str) else ops)}
        max_passes = passes or 1
        if cols is not None and enabled & set(_FRAME_OPS):
            raise ValueError(f"{', '.join(sorted(enabled & set(_FRAME_OPS)))} work(s) on whole rows or on the whole table, so cannot be limited with columns=. Run it without columns=.")
    working = full if cols is None else full[cols]
    notes: List[str] = []
    prev_sig = None
    outcome = "clean"
    for p in range(1, max_passes + 1):
        plan = _analyse(working)
        plan = [o for o in plan if enabled is None or o["op"] in enabled]
        if not plan:
            outcome = "clean"
            break
        sig = json.dumps([(o["op"], o["cells"], list(map(str, o.get("columns", [])))) for o in plan], sort_keys=True)
        if sig == prev_sig:
            outcome = "stalled"
            break
        prev_sig = sig
        working, done = _apply_plan(working, plan, {o["op"] for o in plan})
        notes.extend((f"pass {p} · " if max_passes > 1 else "") + d for d in done)
        outcome = "exhausted"
    if outcome == "exhausted" and max_passes > 1:
        rem = [o for o in _analyse(working) if enabled is None or o["op"] in enabled]
        outcome = "clean" if not rem else "exhausted"
    scope = "" if cols is None else f" in {', '.join(map(str, cols))}"
    if not notes:
        notes.append(f"Nothing to clean{scope}.")
        if cols is not None:
            working = full
    else:
        remaining = [o for o in _analyse(working) if cols is None or o["op"] not in _FRAME_OPS]
        rem_enabled = [o for o in remaining if enabled is None or o["op"] in enabled]
        rem_other = [o for o in remaining if enabled is not None and o["op"] not in enabled]
        if cols is not None:
            working = _write_back(full, working, cols)
        shape = f"{rows0:,}×{cols0} → {len(working):,}×{working.shape[1]}"
        if cols is not None:
            shape += f" · limited to {', '.join(map(str, cols))}"
        if outcome == "stalled":
            notes.append(f"{shape} · stalled: the same plan came back twice, so the rest needs a human.")
        elif rem_enabled:
            notes.append(f"{shape} · {max_passes} pass(es) spent; {len(rem_enabled)} op(s) still apply, run again or inspect suggest().")
        else:
            notes.append(f"{shape} · clean: a further pass finds nothing more to do" + (
                f" ({len(rem_other)} unsafe op(s) available via clean(df, \"all\"): {', '.join(o['op'] for o in rem_other)})." if rem_other else "."))
    out = Table(working, title=f"clean · {len(df):,} rows", notes=notes, stage="soft")
    return out
