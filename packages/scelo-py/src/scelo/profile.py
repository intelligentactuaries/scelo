"""Profiling: the column summary and the descriptive report, one definition.

``profile(df)`` is the IDE's column-summary header (type, missing, unique,
five-number summary, Tukey fences, outlier count, quintiles, top values,
date range). ``describe(df)`` is the descriptive report every Scelo surface
prints: Bessel sd, type-7 quantiles, adjusted Fisher–Pearson G1 / G2 shape,
Jarque–Bera normality, ranked by coefficient of variation so a premium
column in cents cannot outrank a loss ratio just by scale.

Both follow packages/scelo-core exactly, so a median printed here is the
median the IDE would print for the same file.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from ._alias import numeric_columns
from ._audit import tool
from ._table import Table
from .io import coerce_cell, is_text, plain, plain_frame


def _numeric_vec(col: pd.Series) -> pd.Series:
    """Float view of a column: numbers as they are; strictly numeric strings (Scelo's import rule) as numbers; else NaN. Vectorised via uniques."""
    if pd.api.types.is_bool_dtype(col):
        return pd.Series(np.nan, index=col.index, dtype=float)
    if pd.api.types.is_numeric_dtype(col):
        return pd.to_numeric(col, errors="coerce").astype(float)
    obj = col.astype(object)
    out = pd.Series(np.nan, index=col.index, dtype=float)
    kinds = obj.map(type)
    # a column of strings alone skips the per-cell check; one of numbers alone (an object column of ints) must not
    only_str = len(kinds) > 0 and kinds.nunique() == 1 and kinds.iloc[0] is str
    isnum = pd.Series(False, index=col.index) if only_str or len(kinds) == 0 else \
        obj.map(lambda v: isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool))
    if isnum.any():
        out[isnum] = pd.to_numeric(obj[isnum], errors="coerce").astype(float)
    try:
        strmask = obj.str.len().notna()
    except AttributeError:
        return out
    if strmask.any():
        u = pd.Series(pd.unique(obj[strmask]).astype(object), dtype=pd.StringDtype("python")).str.strip()
        ok = u.str.match(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$").fillna(False) & ~u.str.match(r"^[+-]?0\d").fillna(False)
        vals = pd.to_numeric(u.where(ok).astype(object), errors="coerce").astype(float)
        vals[~np.isfinite(vals)] = np.nan
        lookup = pd.Series(vals.to_numpy(), index=pd.unique(obj[strmask]).astype(object))
        out[strmask] = obj[strmask].map(lookup).astype(float).to_numpy()
    return out


def _num_or_nan(v: Any) -> Any:
    """A cell as a number when it is one (or a strictly numeric string, as the IDE would have typed it at import), else NaN."""
    if isinstance(v, bool):
        return np.nan
    if isinstance(v, (int, float, np.integer, np.floating)):
        return v
    if isinstance(v, str):
        c = coerce_cell(v)
        return c if isinstance(c, (int, float)) and not isinstance(c, bool) else np.nan
    return np.nan

__all__ = [
    "profile", "describe", "types", "missing", "unique", "tab", "corr", "quantile", "box", "fences",
    "histogram", "outliers", "inliers", "iqr", "column_type", "skew", "kurt", "jarque_bera", "summary",
]

_DATE_SHAPE_RE = re.compile(r"^(\d{4})[-/](\d{2})[-/](\d{2})([T ]\S.*)?$")
_DATE_PROBE_MIN = 8
_DATE_PROBE_TARGET = 200
_QUINTILE_MIN_N = 5
_TOP_VALUES = 8
_HIST_BINS = 12


# ── scalar helpers ──────────────────────────────────────────────────────────

def quantile(values: Sequence[float], q: Union[float, Sequence[float]]) -> Union[float, np.ndarray]:
    """Compute one or more quantiles of a set of numbers (the median is the 0.5 quantile), ignoring missing and non-numeric values.

    Uses the "type 7" definition, the default in R, numpy and Excel's
    ``PERCENTILE.INC``: the values are sorted and the quantile is read at
    position (n − 1)·q, interpolating linearly between neighbours. Every
    Scelo quartile, fence and median is this quantile.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing values, infinities and cells that are not
        numbers are left out.
    q : float or sequence of float
        The probability or probabilities wanted, each between 0 and 1
        (0.25 = lower quartile, 0.5 = median, 0.75 = upper quartile).

    Returns
    -------
    float or numpy.ndarray
        One number for a single ``q``, an array for several. 0 (or an
        array of zeros) when ``values`` has no usable number.

    Examples
    --------
    >>> sc.quantile([1, 2, 3, 4], 0.5)
    2.5
    """
    arr = _finite(values)
    if arr.size == 0:
        return 0.0 if np.isscalar(q) else np.zeros(len(q))  # type: ignore[arg-type]
    return float(np.quantile(arr, q)) if np.isscalar(q) else np.quantile(arr, q)


def box(values: Sequence[float]) -> Optional[Dict[str, Any]]:
    """Compute the numbers a box plot is drawn from: quartiles, whiskers, fences and the outliers beyond them.

    This is Tukey's rule. The interquartile range (IQR) is q3 − q1; the
    fences sit 1.5 IQR below q1 and above q3; values outside the fences
    are outliers and the whiskers end at the most extreme values inside
    them.

    When the IQR is 0 (at least half the values are identical) the fences
    would fall on the quartiles and flag everything else, so no outliers
    are reported and the whiskers span the whole range: a column of
    mostly-equal values must not light up a quarter of its rows.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing and non-numeric values are left out.

    Returns
    -------
    dict or None
        ``None`` when there is no usable number. Otherwise a dict with
        ``lo`` and ``hi`` (the whisker ends), ``q1``, ``median``, ``q3``,
        ``lo_fence``, ``hi_fence``, ``iqr`` and ``outliers`` (a sorted
        array of the values outside the fences).

    Examples
    --------
    >>> sc.box([1, 2, 3, 4, 100])["outliers"]
    array([100.])
    """
    arr = np.sort(_finite(values))
    if arr.size == 0:
        return None
    q1, med, q3 = (float(x) for x in np.quantile(arr, [0.25, 0.5, 0.75]))
    iqr_ = q3 - q1
    if iqr_ == 0:
        return {"lo": float(arr[0]), "q1": q1, "median": med, "q3": q3, "hi": float(arr[-1]),
                "lo_fence": q1, "hi_fence": q3, "iqr": 0.0, "outliers": np.array([], dtype=float)}
    lo_f, hi_f = q1 - 1.5 * iqr_, q3 + 1.5 * iqr_
    inside = arr[(arr >= lo_f) & (arr <= hi_f)]
    out = arr[(arr < lo_f) | (arr > hi_f)]
    return {
        "lo": float(inside[0]) if inside.size else float(arr[0]),
        "q1": q1, "median": med, "q3": q3,
        "hi": float(inside[-1]) if inside.size else float(arr[-1]),
        "lo_fence": lo_f, "hi_fence": hi_f, "iqr": iqr_, "outliers": out,
    }


def fences(values: Sequence[float], k: float = 1.5) -> Tuple[float, float]:
    """Compute the two cut-offs beyond which a value counts as an outlier (Tukey's fences).

    The lower fence is q1 − k·IQR and the upper fence q3 + k·IQR, where q1
    and q3 are the quartiles and IQR (the interquartile range) is q3 − q1.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing and non-numeric values are left out.
    k : float, default 1.5
        How many interquartile ranges beyond the quartiles the fences
        sit. 1.5 is the usual box-plot rule; 3 marks only "far out"
        values.

    Returns
    -------
    tuple of float
        ``(lower fence, upper fence)``.

    Examples
    --------
    >>> sc.fences([1, 2, 3, 4, 100])
    (-1.0, 7.0)
    """
    q1, q3 = quantile(values, [0.25, 0.75])
    return float(q1 - k * (q3 - q1)), float(q3 + k * (q3 - q1))


def iqr(values: Sequence[float]) -> float:
    """Compute the interquartile range (IQR): the upper quartile minus the lower quartile, the spread of the middle half of the data.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing and non-numeric values are left out.

    Returns
    -------
    float
        q3 − q1, with the quartiles as :func:`quantile` computes them
        (type 7).

    Examples
    --------
    >>> sc.iqr([1, 2, 3, 4, 100])
    2.0
    """
    q1, q3 = quantile(values, [0.25, 0.75])
    return float(q3 - q1)


def histogram(values: Sequence[float], bins: int = _HIST_BINS) -> pd.DataFrame:
    """Count how many values fall in each of a number of equal-width intervals between the smallest and the largest value.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing and non-numeric values are left out.
    bins : int, default 12
        The number of intervals (12 is what Scelo IDE draws above each
        numeric column).

    Returns
    -------
    DataFrame
        One row per interval with columns ``lo`` and ``hi`` (its lower and
        upper edge) and ``count`` (the number of values in it; the last
        interval includes its upper edge). An empty frame when there is
        no usable number or every value is the same.

    Examples
    --------
    >>> sc.histogram([1, 2, 3, 4, 100], bins=4)["count"].tolist()
    [4, 0, 0, 1]
    """
    arr = _finite(values)
    if arr.size == 0 or arr.max() == arr.min():
        return pd.DataFrame(columns=["lo", "hi", "count"])
    counts, edges = np.histogram(arr, bins=bins, range=(arr.min(), arr.max()))
    return pd.DataFrame({"lo": edges[:-1], "hi": edges[1:], "count": counts})


def _moments(arr: np.ndarray) -> Dict[str, Optional[float]]:
    n = arr.size
    mean = float(arr.mean())
    dev = arr - mean
    d2 = dev * dev
    m2 = float(d2.mean())
    m3 = float((d2 * dev).mean())
    m4 = float((d2 * d2).mean())
    sd = math.sqrt(m2 * n / (n - 1)) if n > 1 else 0.0
    g1 = m3 / m2**1.5 if m2 > 0 else None
    g2 = m4 / (m2 * m2) - 3 if m2 > 0 else None
    skewness = (math.sqrt(n * (n - 1)) / (n - 2)) * g1 if (g1 is not None and n > 2) else None
    kurtosis = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2 + 6) if (g2 is not None and n > 3) else None
    jb = None
    if g1 is not None and g2 is not None and n >= 8:
        stat = (n / 6) * (g1 * g1 + (g2 * g2) / 4)
        jb = (stat, math.exp(-stat / 2))
    return {"mean": mean, "sd": sd, "g1": g1, "g2": g2, "skewness": skewness, "kurtosis": kurtosis, "jb": jb}


def skew(values: Sequence[float]) -> Optional[float]:
    """Measure how lopsided a distribution is: 0 for a symmetric one, positive for a long right tail, negative for a long left tail.

    This is the adjusted Fisher-Pearson sample skewness G1, the
    small-sample-corrected figure that Excel's ``SKEW``, SAS and R's
    ``e1071::skewness(type = 2)`` report.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing and non-numeric values are left out.

    Returns
    -------
    float or None
        The skewness; ``None`` with fewer than 3 values or when every
        value is the same.

    Examples
    --------
    >>> round(sc.skew([1, 2, 3, 4, 100]), 3)
    2.232
    """
    arr = _finite(values)
    return _moments(arr)["skewness"] if arr.size else None


def kurt(values: Sequence[float]) -> Optional[float]:
    """Measure how heavy the tails of a distribution are compared with a normal distribution (excess kurtosis: about 0 for a normal, positive for heavier tails).

    This is the adjusted sample excess kurtosis G2, the
    small-sample-corrected figure that Excel's ``KURT``, SAS and R's
    ``e1071::kurtosis(type = 2)`` report.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing and non-numeric values are left out.

    Returns
    -------
    float or None
        The excess kurtosis; ``None`` with fewer than 4 values or when
        every value is the same.

    Examples
    --------
    >>> round(sc.kurt([1, 2, 3, 4, 100]), 3)
    4.987
    """
    arr = _finite(values)
    return _moments(arr)["kurtosis"] if arr.size else None


def jarque_bera(values: Sequence[float]) -> Optional[Tuple[float, float]]:
    """Test whether a set of numbers could have come from a normal distribution (the Jarque-Bera test).

    The statistic is n/6 · (g1² + g2²/4), where g1 and g2 are the plain
    (unadjusted) sample skewness and excess kurtosis. Under normality it
    follows a chi-square distribution with 2 degrees of freedom, which
    gives the p-value. A small p-value (below 0.05, say) is evidence
    against normality.

    Parameters
    ----------
    values : sequence of numbers or Series
        The data. Missing and non-numeric values are left out.

    Returns
    -------
    tuple of float, or None
        ``(statistic, p_value)``; ``None`` with fewer than 8 values or
        when every value is the same.

    Examples
    --------
    >>> stat, p = sc.jarque_bera(range(10))
    >>> round(stat, 3), round(p, 3)
    (0.624, 0.732)
    """
    arr = _finite(values)
    return _moments(arr)["jb"] if arr.size else None


def _finite(values: Any) -> np.ndarray:
    """The finite numbers in ``values`` (a list, an array or any Series, nullable / categorical included)."""
    s = values if isinstance(values, pd.Series) else pd.Series(values)
    s = pd.to_numeric(plain(s), errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    return s[np.isfinite(s)]


# ── typing a column ─────────────────────────────────────────────────────────

def _is_missing(v: Any) -> bool:
    """Scelo's "missing" cell: None, NaN / NA / NaT, or the empty string."""
    if v is None:
        return True
    if isinstance(v, str):
        return v == ""
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def column_type(col: pd.Series) -> str:
    """Decide what kind of data a column holds, by Scelo's rules: number, date, string or bool.

    Scelo types a column by what most of its cells are, not by the pandas
    dtype alone, so a text column that is nearly all numbers is still
    treated as numeric. Missing cells (null or empty string) are ignored.

    Parameters
    ----------
    col : Series
        The column. Any pandas dtype is accepted (nullable, categorical
        and Arrow-backed columns are read as plain columns first).

    Returns
    -------
    str
        One of:

        * ``"bool"``: a boolean column.
        * ``"number"``: a numeric column, or a text column in which at
          least 80 % of the non-missing cells are numbers or number text
          (``"12"``, ``"3.5"``; not ``"007"``, ``"R 12"`` or ``"12%"``).
        * ``"date"``: a datetime column, or a text column in which at
          least 80 % of a probe of up to 200 text cells (and at least 8)
          are ISO dates, year first: ``2024-01-31`` or ``2024/01/31``,
          with or without a time. Other date layouts (``31/01/2024``)
          count as strings until ``scelo.clean`` parses them.
        * ``"string"``: anything else, including a column with no values.

    Examples
    --------
    >>> sc.column_type(pd.Series(["1", "2", "3", "4", "n/a?"]))
    'number'
    """
    col = plain(col)
    if pd.api.types.is_bool_dtype(col):
        return "bool"
    if pd.api.types.is_numeric_dtype(col):
        return "number"
    if pd.api.types.is_datetime64_any_dtype(col):
        return "date"
    miss = col.isna() | (col.astype(object) == "") if is_text(col) else col.isna()
    vals = col[~miss]
    if len(vals) == 0:
        return "string"
    nums = _numeric_vec(vals)
    if nums.notna().sum() / len(vals) >= 0.8:
        return "number"
    strs = vals[vals.map(lambda v: isinstance(v, str))]
    stride = max(1, len(strs) // _DATE_PROBE_TARGET)
    probe = strs.iloc[::stride][:_DATE_PROBE_TARGET]
    if len(probe) >= _DATE_PROBE_MIN:
        shaped = probe.map(lambda s: _date_year(s) is not None).sum()
        if shaped / len(probe) >= 0.8:
            return "date"
    return "string"


def _date_year(s: str) -> Optional[int]:
    m = _DATE_SHAPE_RE.match(s)
    if not m:
        return None
    month, day = int(m.group(2)), int(m.group(3))
    if month < 1 or month > 12 or day < 1 or day > 31:
        return None
    return int(m.group(1))


# ── profile ─────────────────────────────────────────────────────────────────

def _profile_column(col: pd.Series) -> Dict[str, Any]:
    col = plain(col)
    total = len(col)
    miss_mask = col.isna() | (col.astype(object) == "") if is_text(col) else col.isna()
    missing_n = int(miss_mask.sum())
    present = col[~miss_mask]
    meta: Dict[str, Any] = {
        "column": col.name, "type": column_type(col), "count": total, "missing": missing_n,
        "missing_pct": (missing_n / total) if total else 0.0,
        "unique": int(present.map(lambda v: str(v) if not isinstance(v, (int, float)) else v).nunique()) if len(present) else 0,
    }
    if meta["type"] == "number":
        nums = _numeric_vec(present)
        mixed = int(nums.isna().sum())
        arr = nums.dropna().to_numpy(dtype=float)
        arr = arr[np.isfinite(arr)]
        if mixed:
            meta["mixed"] = mixed
        if arr.size:
            meta.update(min=float(arr.min()), max=float(arr.max()), mean=float(arr.mean()))
            b = box(arr)
            if b:
                meta.update(q1=b["q1"], median=b["median"], q3=b["q3"], box_lo=b["lo"], box_hi=b["hi"],
                            lo_fence=b["lo_fence"], hi_fence=b["hi_fence"], outliers=int(b["outliers"].size))
            if arr.size >= _QUINTILE_MIN_N:
                meta["quintiles"] = [float(x) for x in np.quantile(arr, [0.2, 0.4, 0.6, 0.8])]
            if arr.max() > arr.min():
                meta["histogram"] = [int(x) for x in np.histogram(arr, bins=_HIST_BINS, range=(arr.min(), arr.max()))[0]]
    elif meta["type"] == "date":
        if pd.api.types.is_datetime64_any_dtype(col):
            d = present.dropna()
            meta["date_min"] = str(d.min().date()) if len(d) else None
            meta["date_max"] = str(d.max().date()) if len(d) else None
            years = d.dt.year.value_counts().sort_index()
        else:
            strs = present[present.map(lambda v: isinstance(v, str) and _date_year(v) is not None)]
            meta["date_min"] = str(strs.min()) if len(strs) else None
            meta["date_max"] = str(strs.max()) if len(strs) else None
            years = strs.map(_date_year).value_counts().sort_index()
        meta["year_histogram"] = {int(k): int(v) for k, v in years.items()}
    elif meta["type"] == "bool":
        vc = present.value_counts()
        meta["top_values"] = [(str(k), int(v)) for k, v in vc.items()]
    else:
        vc = present.map(str).value_counts()
        meta["top_values"] = [(str(k), int(v)) for k, v in vc.head(_TOP_VALUES).items()]
    return meta


@tool
def profile(df: pd.DataFrame, columns: Optional[Sequence[str]] = None) -> Table:
    """Summarise every column of a frame in one row: its type, how much is missing, how many distinct values, and its distribution.

    The first thing to run on a new extract. It gives the same figures
    Scelo IDE shows above each column: for numbers the five-number summary
    (min, lower quartile, median, upper quartile, max), the mean, the
    Tukey outlier fences and how many values lie outside them; for text
    the most common values; for dates the range and the count per year.

    Parameters
    ----------
    df : DataFrame
        The data, one column per variable. Any pandas dtypes.
    columns : sequence of str, optional
        The columns to summarise. Default: every column.

    Returns
    -------
    Table
        One row per column. Only the columns that apply to at least one
        variable are present:

        * ``column``: the column name.
        * ``type``: ``number``, ``date``, ``string`` or ``bool`` (see
          :func:`column_type`).
        * ``count``: number of rows.
        * ``missing``, ``missing_pct``: missing cells (null or empty
          string) as a count and as a share between 0 and 1.
        * ``unique``: distinct non-missing values.
        * ``mixed``: cells that are not numbers in a number-typed column
          (``"6+"``); every numeric figure leaves them out.
        * ``min``, ``q1``, ``median``, ``mean``, ``q3``, ``max``: the
          distribution of a numeric column.
        * ``lo_fence``, ``hi_fence``, ``outliers``: the Tukey fences
          (q1 − 1.5·IQR and q3 + 1.5·IQR, IQR being the interquartile
          range q3 − q1) and the number of values outside them.
        * ``box_lo``, ``box_hi``: the box-plot whisker ends (the extreme
          values inside the fences).
        * ``quintiles``: the 20th, 40th, 60th and 80th percentiles (5 or
          more values).
        * ``histogram``: counts in 12 equal-width intervals from min to
          max.
        * ``top_values``: the most common values with their counts, up
          to 8 (text and boolean columns).
        * ``date_min``, ``date_max``, ``year_histogram``: first date, last
          date and rows per year (date columns).

        The notes give the total of missing cells and name any column
        with ``mixed`` cells.

    Examples
    --------
    >>> sc.profile(sc.sample("claims"))[["column", "type", "missing"]].head(2).values.tolist()
    [['policy_id', 'string', 0], ['origin_year', 'number', 0]]
    """
    cols = list(columns) if columns is not None else list(df.columns)
    metas = [_profile_column(df[c]) for c in cols]
    order = ["column", "type", "count", "missing", "missing_pct", "unique", "mixed", "min", "q1", "median", "mean", "q3",
             "max", "lo_fence", "hi_fence", "outliers", "quintiles", "top_values", "date_min", "date_max",
             "year_histogram", "histogram", "box_lo", "box_hi"]
    out = pd.DataFrame(metas)
    out = out[[c for c in order if c in out.columns]]
    t = Table(out, title=f"profile · {len(df):,} rows × {len(cols)} columns", stage="soft")
    n_missing = sum(m["missing"] for m in metas)
    if n_missing:
        t.notes.append(f"{n_missing:,} missing cells across {sum(1 for m in metas if m['missing'])} columns (null or empty string).")
    mixed = [m["column"] for m in metas if m.get("mixed")]
    if mixed:
        t.notes.append(f"Non-numeric residue in number-typed columns ({', '.join(map(str, mixed))}): excluded from every numeric stat; see scelo.clean.")
    return t


# ── describe ────────────────────────────────────────────────────────────────

@tool
def describe(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, top: Optional[int] = None) -> Table:
    """Compute descriptive statistics (mean, spread, quartiles, shape, normality) for every numeric column, most variable column first.

    Rows are ranked by the coefficient of variation (CV: standard
    deviation divided by the absolute mean), so the columns that vary most
    relative to their own size come first and a premium held in cents
    cannot outrank a loss ratio merely because its numbers are bigger.
    Columns whose mean is about 0 (CV undefined) come last, ordered by
    standard deviation. Boolean, date and text columns are skipped; number
    text in a text column is read as numbers.

    ``sc.summary`` is another name for this function.

    Parameters
    ----------
    df : DataFrame
        The data. Any pandas dtypes.
    columns : sequence of str, optional
        The columns to consider. Default: every column (the non-numeric
        ones are skipped).
    top : int, optional
        Keep only the first ``top`` rows of the ranking. Default: all.

    Returns
    -------
    Table
        One row per numeric column:

        * ``column``: the column name.
        * ``n``: number of usable (finite numeric) values.
        * ``missing``, ``missing_pct``: rows without a usable value, as a
          count and as a share between 0 and 1.
        * ``mean``; ``sd``: sample standard deviation (divisor n − 1);
          ``se``: standard error of the mean, sd/√n; ``cv``: coefficient
          of variation, sd/|mean|.
        * ``min``, ``q1``, ``median``, ``q3``, ``max``; ``iqr``:
          interquartile range, q3 − q1 (type-7 quantiles).
        * ``skewness``: adjusted Fisher-Pearson G1 (see :func:`skew`);
          ``kurtosis``: adjusted excess kurtosis G2 (see :func:`kurt`).
        * ``jarque_bera``, ``jb_p``: the Jarque-Bera normality statistic
          and its p-value (see :func:`jarque_bera`; empty below 8 values).

        The notes name the column with the widest relative spread and
        count the columns that are more than 10 % missing.

    Raises
    ------
    ValueError
        No numeric column was found.

    Examples
    --------
    >>> sc.describe(sc.sample("claims"))["column"].tolist()
    ['paid', 'incurred', 'dev_period', 'age', 'origin_year']
    """
    cols = list(columns) if columns is not None else list(df.columns)
    total = len(df)
    rows: List[Dict[str, Any]] = []
    for c in cols:
        s = df[c]
        if pd.api.types.is_bool_dtype(s) or pd.api.types.is_datetime64_any_dtype(s):
            continue
        vals = _numeric_vec(s)
        arr = vals.to_numpy(dtype=float)
        arr = np.sort(arr[np.isfinite(arr)])
        n = arr.size
        if n == 0:
            continue
        mo = _moments(arr)
        q1, med, q3 = (float(x) for x in np.quantile(arr, [0.25, 0.5, 0.75]))
        mean, sd = mo["mean"], mo["sd"]
        cv = sd / abs(mean) if abs(mean) > 1e-12 else None
        rows.append({
            "column": c, "n": n, "missing": total - n, "missing_pct": (total - n) / total if total else 0.0,
            "mean": mean, "sd": sd, "se": sd / math.sqrt(n), "cv": cv,
            "min": float(arr[0]), "q1": q1, "median": med, "q3": q3, "max": float(arr[-1]), "iqr": q3 - q1,
            "skewness": mo["skewness"], "kurtosis": mo["kurtosis"],
            "jarque_bera": mo["jb"][0] if mo["jb"] else None, "jb_p": mo["jb"][1] if mo["jb"] else None,
        })
    if not rows:
        raise ValueError("No numeric columns found: nothing to summarise.")
    rows.sort(key=lambda r: (r["cv"] is None, -(r["cv"] if r["cv"] is not None else 0.0), -r["sd"]))
    out = pd.DataFrame(rows)
    if top is not None:
        out = out.head(top)
    lead = rows[0]
    notes = [
        f"{len(rows)} numeric columns profiled: sample moments (Bessel), type-7 quantiles, G1/G2 shape, Jarque–Bera normality.",
        f"Widest relative spread is `{lead['column']}`" + (f" (CV {lead['cv']:.2f})" if lead["cv"] is not None else "")
        + f": mean {lead['mean']:.4g}, sd {lead['sd']:.4g}, range [{lead['min']:.4g}, {lead['max']:.4g}].",
    ]
    gappy = sum(1 for r in rows if r["missing_pct"] > 0.1)
    if gappy:
        notes.append(f"{gappy} column(s) are >10% missing/non-numeric: worth resolving before any fit.")
    return Table(out, title=f"describe · {total:,} rows", notes=notes, stage="soft")


summary = describe


# ── small Stata-flavoured helpers ─────────────────────────────────────────

def types(df: pd.DataFrame) -> pd.Series:
    """Report what kind of data each column of a frame holds: number, date, string or bool.

    Parameters
    ----------
    df : DataFrame
        The data. Any pandas dtypes.

    Returns
    -------
    Series
        Named ``type`` and indexed by column name, each value one of
        ``"number"``, ``"date"``, ``"string"``, ``"bool"`` as
        :func:`column_type` decides it.

    Examples
    --------
    >>> sc.types(sc.sample("claims"))["paid"]
    'number'
    """
    df = plain_frame(df)
    return pd.Series({c: column_type(df[c]) for c in df.columns}, name="type")


def missing(df: pd.DataFrame) -> pd.DataFrame:
    """Count the missing cells in each column, worst column first.

    A cell is missing when it is null (``None``, NaN, ``pd.NA``, NaT) or
    an empty string.

    Parameters
    ----------
    df : DataFrame
        The data. Any pandas dtypes.

    Returns
    -------
    DataFrame
        Indexed by column name, with ``missing`` (the count) and ``pct``
        (the share of rows, between 0 and 1), sorted by ``missing`` from
        most to least.

    Examples
    --------
    >>> sc.missing(sc.sample("claims")).index[0]
    'incurred'
    """
    df = plain_frame(df)
    m = df.apply(lambda s: int(s.map(_is_missing).sum()))
    out = pd.DataFrame({"missing": m, "pct": m / len(df) if len(df) else 0.0})
    return out.sort_values("missing", ascending=False)


def unique(df: pd.DataFrame) -> pd.Series:
    """Count the distinct values in each column, leaving missing cells out.

    Parameters
    ----------
    df : DataFrame
        The data. Any pandas dtypes.

    Returns
    -------
    Series
        Indexed by column name: the number of different non-missing values
        (null and empty-string cells are not counted).

    Examples
    --------
    >>> int(sc.unique(sc.sample("claims"))["origin_year"])
    7
    """
    df = plain_frame(df)
    return df.apply(lambda s: s[~s.map(_is_missing)].map(lambda v: str(v) if not isinstance(v, (int, float)) else v).nunique())


def tab(df: pd.DataFrame, col: str, by: Optional[str] = None, *, pct: bool = False, margins: bool = True) -> pd.DataFrame:
    """Count the rows for each value of a column, or for each combination of two columns (a frequency table, like Stata's ``tab``).

    Parameters
    ----------
    df : DataFrame
        The data.
    col : str
        The column to tabulate (the rows of the table).
    by : str, optional
        A second column to cross it with (the columns of the table).
        Default: a one-way table of ``col`` alone.
    pct : bool, default False
        For a two-way table: False gives counts; True gives row
        percentages (each row of the table adds to 100). A one-way table
        always shows both the count and the percentage.
    margins : bool, default True
        For a two-way table: True adds the totals, labelled ``All`` (a
        row and a column of totals for counts; with ``pct=True`` a row
        giving the overall split). False leaves them out.

    Returns
    -------
    DataFrame
        One-way: indexed by the values of ``col``, most frequent first
        (missing cells counted as a value of their own), with ``count``
        and ``pct`` (percentage of all rows, 0 to 100). Two-way: one row
        per value of ``col`` and one column per value of ``by``.

    Examples
    --------
    >>> sc.tab(sc.sample("claims"), "line")["count"].tolist()
    [18, 16, 16, 15, 14]
    >>> int(sc.tab(sc.sample("claims"), "line", "sex").loc["All", "All"])
    79
    """
    df = plain_frame(df[[col] if by is None or by == col else [col, by]])
    if by is None:
        vc = df[col].value_counts(dropna=False)
        out = pd.DataFrame({"count": vc, "pct": 100 * vc / vc.sum()})
        out.index.name = col
        return out
    ct = pd.crosstab(df[col], df[by], margins=margins, normalize="index" if pct else False)
    return ct * 100 if pct else ct


def corr(df: pd.DataFrame, method: str = "pearson", min_abs: float = 0.0) -> pd.DataFrame:
    """Compute the correlation between every pair of numeric columns.

    Only columns with a numeric dtype are used (booleans and text are left
    out). Each pair is correlated over the rows where both values are
    present.

    Parameters
    ----------
    df : DataFrame
        The data.
    method : str, default "pearson"
        Which correlation coefficient:

        * ``"pearson"``: the usual linear correlation.
        * ``"spearman"``: rank correlation; picks up any monotone
          relationship and is not thrown by outliers.
        * ``"kendall"``: Kendall's tau, a rank correlation based on
          concordant and discordant pairs.
    min_abs : float, default 0.0
        Hide weak correlations: cells whose absolute value is below this
        become NaN, so the strong ones stand out. 0 keeps everything.

    Returns
    -------
    DataFrame
        A square matrix with the numeric column names on both axes and
        values between −1 and 1.

    Examples
    --------
    >>> sc.corr(sc.sample("claims"), min_abs=0.5).shape
    (5, 5)
    """
    df = plain_frame(df)
    c = df[numeric_columns(df)].corr(method=method)
    return c.where(c.abs() >= min_abs) if min_abs > 0 else c


def outliers(df: pd.DataFrame, col: str, k: float = 1.5) -> pd.DataFrame:
    """Return the rows whose value in one column is an outlier: outside the Tukey fences of that column.

    The fences are q1 − k·IQR and q3 + k·IQR (q1 and q3 the quartiles, IQR
    the interquartile range q3 − q1; see :func:`fences`). Rows where the
    value is missing or not a number are not outliers.

    Parameters
    ----------
    df : DataFrame
        The data.
    col : str
        The numeric column to test.
    k : float, default 1.5
        How many interquartile ranges beyond the quartiles a value must
        lie to count. 1.5 is the usual box-plot rule; 3 keeps only the
        extreme ones.

    Returns
    -------
    DataFrame
        The rows of ``df`` (all columns, original index) whose ``col`` is
        below the lower fence or above the upper fence.

    Examples
    --------
    >>> len(sc.outliers(sc.sample("claims"), "paid"))
    2
    """
    lo, hi = fences(df[col], k)
    v = pd.to_numeric(plain(df[col]), errors="coerce")
    return df[(v < lo) | (v > hi)]


def inliers(df: pd.DataFrame, col: str, k: float = 1.5) -> pd.DataFrame:
    """Return the rows whose value in one column is not an outlier: the rows :func:`outliers` leaves behind.

    Rows where the value is missing or not a number are kept, so
    ``inliers`` and ``outliers`` together always give back every row.

    Parameters
    ----------
    df : DataFrame
        The data.
    col : str
        The numeric column to test.
    k : float, default 1.5
        The fence multiplier, as in :func:`outliers` (1.5 is the usual
        box-plot rule).

    Returns
    -------
    DataFrame
        The rows of ``df`` (all columns, original index) whose ``col`` is
        within the fences or missing.

    Examples
    --------
    >>> len(sc.inliers(sc.sample("claims"), "paid"))
    77
    """
    lo, hi = fences(df[col], k)
    v = pd.to_numeric(plain(df[col]), errors="coerce")
    return df[~((v < lo) | (v > hi))]
