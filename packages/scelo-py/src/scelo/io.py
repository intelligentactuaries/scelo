"""Loading and saving: the soft-data intake, with Scelo's typing rules.

``load(path)`` reads CSV / TSV / TXT (delimiter sniffed) / Parquet / Excel /
JSON / Feather and applies the same cell coercion Scelo IDE applies at import
(``coerceCsvCell`` in packages/scelo-core): a small set of missing tokens
becomes null, only strictly numeric strings become numbers, id-like integers
("007", > 2^53) stay strings. Nothing else is touched: cleaning is an
explicit, auditable step (``scelo.clean``), not something that happens on
the way in.

Row cap: the IDE keeps a uniform reservoir sample past 250 000 rows so a
2-million-row extract cannot kill the window. ``load`` has no cap by default
(a script has the whole machine) but ``rows=`` gives you the same reservoir.

Constants: ``MISSING_CELL_TOKENS`` is the set of words read as a missing
cell (``null``, ``na``, ``n/a``, ``nan``, ``none``, ``-``);
``DEFAULT_IMPORT_ROW_CAP`` is the IDE's 250 000-row import cap.
"""

from __future__ import annotations

import io as _io
import os
import re
from pathlib import Path
from typing import Any, Iterable, List, Optional, Union

import numpy as np
import pandas as pd

from ._audit import record
from ._plain import plain, plain_frame  # noqa: F401  (re-exported for the modules that read frames)
from ._table import Table

__all__ = [
    "load", "save", "coerce", "coerce_cell", "sniff", "samples", "sample", "reservoir",
    "DEFAULT_IMPORT_ROW_CAP", "MISSING_CELL_TOKENS",
]

PathLike = Union[str, "os.PathLike[str]"]

# The words ``load`` reads as a missing cell (case-insensitive, after trimming), beside the empty
# string. Mirrors scelo-core: deliberately small and unambiguous. The long tail ("?", "TBD",
# "#N/A" …) is left for the cleaning layer's missing-tokens op (``scelo.clean``).
MISSING_CELL_TOKENS = frozenset({"null", "na", "n/a", "nan", "none", "-"})
_NUMERIC_STRING_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_PLAIN_INTEGER_RE = re.compile(r"^[+-]?\d+$")
_LEADING_ZERO_RE = re.compile(r"^[+-]?0\d")
_SAFE_INT = 2**53 - 1

# The number of rows Scelo IDE keeps when it imports a file (a uniform sample past this size).
# ``load`` has no cap of its own; pass ``rows=DEFAULT_IMPORT_ROW_CAP`` to get the IDE's behaviour.
DEFAULT_IMPORT_ROW_CAP = 250_000

_DATA_DIR = Path(__file__).parent / "data"
_SAMPLES = {
    "claims": ("Synthetic claims", "P&C reserving / pricing demo: 79 rows of an incomplete claims triangle (origins 2018–2024) with policy, line, state, age, sex, paid, incurred, settled."),
    "climate": ("Climate reanalysis ensemble", "30 daily records for one grid cell (Pretoria, Jan 2024): 2-m temperature and precipitation under ERA5 / MERRA-2 / JRA-3Q."),
    "dirty": ("Messy intake (dirty demo)", "53-row customer ledger with every real-world mess: currency strings, %-numbers, sentinel ages, mixed booleans and date formats, mojibake, NBSP / zero-width characters, missing markers, duplicate rows."),
    "wmtr-scenarios": ("WMTR forecast scenarios", "12 scenario rows for the W(M, T, R) Monte Carlo forecast: alpha_m / alpha_t / alpha_r, relational weights, shock, horizon."),
    "lifelib-mp": ("Lifelib model points", "100-row in-force term-life model-point file shaped like lifelib's basic_term_sample (age_at_entry, sex, sum_assured, policy_term, duration_mth, premium_pp)."),
    "workspace-demo": ("Workspace demo", "2,000-policy synthetic annuity book: three low-variance real drivers acting through nonlinear channels, a crude-rate level, ten high-variance nuisance columns."),
}


# ── cell coercion ───────────────────────────────────────────────────────────

def coerce_cell(raw: Any) -> Any:
    """Type one raw cell the way Scelo IDE types it at import: missing marker to None, number text to a number, anything else left as text.

    The rule is deliberately strict so that nothing is guessed. A text cell
    is trimmed, then:

    * the empty string and the words in ``MISSING_CELL_TOKENS`` (``null``,
      ``na``, ``n/a``, ``nan``, ``none``, ``-``; any letter case) become
      ``None``;
    * text that is entirely a number (``"42"``, ``"-3.5"``, ``"1e3"``)
      becomes an ``int`` or a ``float``;
    * whole numbers with a leading zero (``"007"``) and whole numbers
      beyond 2^53 stay text, because they are identifiers (policy numbers,
      ID numbers), not quantities;
    * everything else (``"R 1,200"``, ``"12%"``, ``"0x1f"``, dates) is
      returned as the trimmed text. Turning those into numbers and dates
      is a cleaning step (``scelo.clean``), not an import step.

    Parameters
    ----------
    raw : any
        One cell. Text is typed by the rule above; ``None`` and a float
        NaN (not a number) give ``None``; any other value (a number, a
        date, a boolean) is returned unchanged.

    Returns
    -------
    int, float, str or None
        The typed cell.

    Examples
    --------
    >>> sc.coerce_cell(" 42 "), sc.coerce_cell("007"), sc.coerce_cell("NA"), sc.coerce_cell("1e3"), sc.coerce_cell("0x1f")
    (42, '007', None, 1000.0, '0x1f')
    """
    if raw is None:
        return None
    if isinstance(raw, float):
        return None if np.isnan(raw) else raw
    if not isinstance(raw, str):
        return raw
    s = raw.strip()
    if s == "":
        return None
    if len(s) <= 4 and s.lower() in MISSING_CELL_TOKENS:
        return None
    if not _NUMERIC_STRING_RE.match(s):
        return s
    if _PLAIN_INTEGER_RE.match(s):
        if _LEADING_ZERO_RE.match(s):
            return s
        n = int(s)
        return n if abs(n) <= _SAFE_INT else s
    try:
        f = float(s)
    except ValueError:
        return s
    return f if np.isfinite(f) else s


def _coerce_object_column(col: pd.Series) -> pd.Series:
    """Apply :func:`coerce_cell` to an object column and settle its dtype.

    All-numeric → numeric dtype; ≥ 80 % numeric (Scelo's typing rule) → the
    column is left as object so the non-numeric residue ("6+") stays visible
    for the cleaning layer's coerce-numeric op; otherwise strings.
    """
    vals = col.astype(object).map(coerce_cell)
    vals = vals.astype(object).where(vals.notna(), None)
    nonnull = vals[vals.notna()]
    if len(nonnull) == 0:
        return vals
    is_num = nonnull.map(lambda v: isinstance(v, (int, float)) and not isinstance(v, bool))
    if is_num.all():
        out = pd.to_numeric(vals, errors="coerce")
        if (out.dropna() % 1 == 0).all() and not out.isna().any():
            return out.astype("int64")
        return out
    return vals


def coerce(df: pd.DataFrame) -> pd.DataFrame:
    """Type every text column of a frame the way Scelo IDE types a file at import, and return the result as a new frame.

    Each text cell goes through :func:`coerce_cell`. A column whose cells
    are all numbers afterwards becomes a numeric column (``int64`` when
    every value is whole and none is missing, otherwise ``float64``). A
    column that still holds some text keeps its typed cells as they are,
    so the odd ones (``"6+"`` in a column of numbers) stay visible for
    ``scelo.clean`` to deal with. Columns that are already numeric,
    boolean or dates are not touched.

    ``load`` does this for you; call ``coerce`` on a frame you read some
    other way (``pd.read_csv(..., dtype=str)``, a database query).

    Parameters
    ----------
    df : DataFrame
        The frame to type. It is not modified.

    Returns
    -------
    DataFrame
        A copy of ``df`` with its text columns typed.

    Examples
    --------
    >>> sc.coerce(pd.DataFrame({"n": ["1", "2"], "id": ["007", "NA"]})).dtypes.astype(str).tolist()[0]
    'int64'
    """
    out = df.copy()
    for c in out.columns:
        if is_text(out[c]):
            out[c] = _coerce_object_column(out[c].astype(object))
    return out


def is_text(col: pd.Series) -> bool:
    """Tell whether a column holds text, on any pandas version.

    Parameters
    ----------
    col : Series
        The column to test.

    Returns
    -------
    bool
        True for ``object`` and string-dtype columns (pandas 3 reads text
        as ``str`` dtype, older versions as ``object``), False otherwise.
    """
    return col.dtype == object or pd.api.types.is_string_dtype(col)


# ── delimiter sniffing ──────────────────────────────────────────────────────

def sniff(path: PathLike, nbytes: int = 1024) -> Optional[str]:
    """Work out which character separates the columns of a text file: comma, tab or semicolon.

    Reads the start of the file, refuses binary content (a NUL byte, or
    more than 2 % control bytes), drops the last line read (it may be cut
    off), keeps up to 20 non-empty lines and picks the candidate that
    appears on *every* one of them the most times (the highest minimum
    count per line). This is the rule Scelo IDE uses, and the one ``load``
    applies to ``.txt`` and other unrecognised extensions.

    Parameters
    ----------
    path : str or path-like
        The file to inspect.
    nbytes : int, default 1024
        How many bytes to read from the start of the file (1024 = the
        first kilobyte).

    Returns
    -------
    str or None
        ``","``, ``"\\t"`` (tab) or ``";"``; ``None`` when the file is
        binary, empty, or has no candidate on every line (it does not look
        like delimited text).

    Examples
    --------
    >>> path = sc.save(sc.sample("claims"), "claims.csv")
    >>> sc.sniff(path)
    ','
    """
    with open(path, "rb") as fh:
        head = fh.read(nbytes)
    if b"\x00" in head:
        return None
    control = sum(1 for b in head if b < 32 and b not in (9, 10, 13))
    if head and control / len(head) > 0.02:
        return None
    text = head.decode("utf-8", errors="replace")
    lines = re.split(r"\r?\n", text)
    if len(lines) > 1:
        lines = lines[:-1]
    lines = [ln for ln in lines if ln.strip()][:20]
    if not lines:
        return None
    best, best_min = None, 0
    for cand in (",", "\t", ";"):
        m = min(ln.count(cand) for ln in lines)
        if m >= 1 and m > best_min:
            best, best_min = cand, m
    return best


# ── reservoir sampling ──────────────────────────────────────────────────────

def reservoir(df: pd.DataFrame, n: int, seed: Optional[int] = None) -> pd.DataFrame:
    """Cut a large frame down to ``n`` rows chosen uniformly at random, keeping the rows in their original order.

    Every row has the same chance of being kept, so totals and rates
    estimated from the sample are unbiased. This is what Scelo IDE does to
    a file with more than 250 000 rows; ``load(path, rows=n)`` calls it for
    you. A frame with ``n`` rows or fewer is returned as it is.

    Parameters
    ----------
    df : DataFrame
        The frame to sample.
    n : int
        The number of rows to keep.
    seed : int, optional
        Seed for the random choice. Give one to get the same rows every
        time; leave it out for a fresh sample on each call.

    Returns
    -------
    DataFrame
        ``n`` rows of ``df`` (index reset to 0, 1, 2 …) with three entries
        in ``.attrs`` saying that it is a sample: ``sampled`` (True),
        ``sample_kind`` (``"uniform"``) and ``source_total_rows`` (the row
        count before sampling). ``df`` itself when it has ``n`` rows or
        fewer.

    Examples
    --------
    >>> len(sc.reservoir(sc.sample("claims"), 10, seed=1))
    10
    """
    if len(df) <= n:
        return df
    rng = np.random.default_rng(seed)
    idx = np.sort(rng.choice(len(df), size=n, replace=False))
    out = df.iloc[idx].reset_index(drop=True)
    out.attrs["sampled"] = True
    out.attrs["sample_kind"] = "uniform"
    out.attrs["source_total_rows"] = len(df)
    return out


# ── load / save ─────────────────────────────────────────────────────────────

def load(
    path: PathLike,
    *,
    rows: Optional[int] = None,
    sheet: Union[int, str, None] = 0,
    sep: Optional[str] = None,
    coerce_cells: bool = True,
    seed: Optional[int] = None,
    **kwargs: Any,
) -> pd.DataFrame:
    """Read a data file into a DataFrame, typing its columns the way Scelo IDE does at import.

    The file format is taken from the extension. Text files are read with
    every cell as text and then typed by :func:`coerce` (missing markers
    to null, number text to numbers, identifiers such as ``"007"`` kept as
    text), their column names are trimmed, an empty name becomes
    ``column`` and a repeated name gets ``_2``, ``_3`` …. Nothing else is
    changed on the way in: currency strings, percentages and dates stay as
    they are in the file until you call ``scelo.clean``.

    Parameters
    ----------
    path : str or path-like
        The file to read. The extension decides the reader:

        * ``.csv``: comma-separated text.
        * ``.tsv``: tab-separated text.
        * ``.txt`` or any other extension: delimited text whose delimiter
          (comma, tab or semicolon) is worked out by :func:`sniff`.
        * ``.xlsx``, ``.xlsm``, ``.xls``: an Excel workbook (needs
          ``openpyxl``; one sheet, see ``sheet``).
        * ``.parquet``: Parquet (needs ``pyarrow``).
        * ``.feather``: Feather (needs ``pyarrow``).
        * ``.json``: JSON, read by ``pandas.read_json`` (an array of
          records, or an object of columns).
        * ``.jsonl``: JSON Lines, one record per line.
    rows : int, optional
        Keep at most this many rows: a larger file is cut to a uniform
        random sample of ``rows`` rows in file order (see
        :func:`reservoir`). Scelo IDE uses 250 000
        (``DEFAULT_IMPORT_ROW_CAP``). Default: keep every row.
    sheet : int or str, default 0
        For Excel files, the sheet to read: its position (0 is the first
        sheet) or its name. Ignored for other formats.
    sep : str, optional
        For text files, the delimiter to use instead of the one implied by
        the extension, for example ``"|"``. Ignored for other formats.
    coerce_cells : bool, default True
        True types the text columns with :func:`coerce`. False returns
        the columns as the reader gave them (text files: every cell as
        text, missing cells as empty strings).
    seed : int, optional
        Seed for the row sample when ``rows`` cuts the file, so the same
        rows are kept on every run.
    **kwargs
        Passed to the pandas reader for the format (``read_csv``,
        ``read_excel``, ``read_parquet``, ``read_feather``, ``read_json``),
        for example ``encoding="latin-1"`` or ``skiprows=2``.

    Returns
    -------
    DataFrame
        The data. ``.attrs["name"]`` holds the file name and
        ``.attrs["source"]`` its path; a sampled frame also carries
        ``sampled``, ``sample_kind`` and ``source_total_rows``. The read is
        recorded in the audit trail (``scelo.audit()``).

    Raises
    ------
    FileNotFoundError
        The file does not exist.
    ValueError
        A text file is binary or has no consistent delimiter.

    Examples
    --------
    >>> path = sc.save(sc.sample("claims"), "claims.csv")
    >>> sc.load(path).shape
    (79, 10)
    >>> sc.load(path, rows=20, seed=1).attrs["source_total_rows"]
    79
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"{p} does not exist")
    ext = p.suffix.lower()
    if ext == ".parquet":
        df = pd.read_parquet(p, **kwargs)
    elif ext == ".feather":
        df = pd.read_feather(p, **kwargs)
    elif ext in (".xlsx", ".xls", ".xlsm"):
        df = pd.read_excel(p, sheet_name=sheet, **kwargs)
    elif ext == ".json":
        df = pd.read_json(p, **kwargs)
    elif ext == ".jsonl":
        df = pd.read_json(p, lines=True, **kwargs)
    else:
        if sep is None:
            sep = "\t" if ext == ".tsv" else ("," if ext == ".csv" else sniff(p))
            if sep is None:
                raise ValueError(
                    f"{p.name} does not look like delimited text (binary content, or no consistent delimiter in the first KB): try .csv, .tsv or .parquet"
                )
        kwargs.setdefault("dtype", str)
        kwargs.setdefault("keep_default_na", False)
        kwargs.setdefault("na_filter", False)
        kwargs.setdefault("skip_blank_lines", True)
        kwargs.setdefault("encoding", "utf-8-sig")
        df = pd.read_csv(p, sep=sep, **kwargs)
        df.columns = _dedupe_header([str(c).strip() for c in df.columns])
    if coerce_cells:
        df = coerce(df)
    if rows is not None and len(df) > rows:
        df = reservoir(df, rows, seed=seed)
    df.attrs.setdefault("name", p.name)
    df.attrs["source"] = str(p)
    record("load", {"path": str(p), "rows": rows}, None, df, 0.0)
    return df


def _dedupe_header(cols: List[str]) -> List[str]:
    """Empty names become ``column``; duplicates get ``_2``, ``_3`` …"""
    seen: dict = {}
    out: List[str] = []
    for c in cols:
        name = c if c else "column"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        out.append(name)
    return out


def save(df: pd.DataFrame, path: PathLike, **kwargs: Any) -> Path:
    """Write a frame or a Scelo table to a file, in the format its extension names.

    The file is written under a temporary name (``<file>.partial``) and
    renamed when complete, so a failed write never leaves a half-written
    file in place of a good one. Missing folders in the path are created.

    Parameters
    ----------
    df : DataFrame or Table
        The data to write.
    path : str or path-like
        Where to write it. The extension decides the format:

        * ``.csv``: comma-separated text, RFC 4180 (the usual CSV
          standard), line-feed line endings, no index column.
        * ``.tsv``: the same, tab-separated.
        * ``.txt``: the same as ``.csv`` (comma-separated).
        * ``.xlsx``, ``.xlsm``: an Excel workbook (needs ``openpyxl``).
        * ``.parquet``: Parquet (needs ``pyarrow``).
        * ``.feather``: Feather (needs ``pyarrow``).
        * ``.json``: a JSON array with one object per row.
        * ``.jsonl``: JSON Lines, one object per row per line.
        * ``.md``: a Markdown table. For a :class:`Table` the title,
          basis, notes and provenance line are written with it.
        * ``.html``, ``.htm``: an HTML table. For a :class:`Table` the
          title, basis, notes and provenance line follow it.

        Any other extension raises ``ValueError``.
    **kwargs
        Passed to the pandas writer for the format (``to_csv``,
        ``to_excel``, ``to_parquet``, ``to_feather``, ``to_json``), for
        example ``float_format="%.2f"``. Not used for ``.md`` and
        ``.html``.

    Returns
    -------
    pathlib.Path
        The path written.

    Examples
    --------
    >>> sc.save(sc.sample("claims"), "out/claims.csv").name
    'claims.csv'
    """
    p = Path(path)
    ext = p.suffix.lower()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".partial")
    if ext in (".csv", ".tsv", ".txt"):
        kwargs.setdefault("index", False)
        kwargs.setdefault("lineterminator", "\n")
        pd.DataFrame(df).to_csv(tmp, sep="\t" if ext == ".tsv" else ",", **kwargs)
    elif ext == ".parquet":
        pd.DataFrame(df).to_parquet(tmp, index=False, **kwargs)
    elif ext == ".feather":
        pd.DataFrame(df).reset_index(drop=True).to_feather(tmp, **kwargs)
    elif ext in (".xlsx", ".xlsm"):
        pd.DataFrame(df).to_excel(tmp, index=False, **kwargs)
    elif ext == ".json":
        pd.DataFrame(df).to_json(tmp, orient="records", indent=2, **kwargs)
    elif ext == ".jsonl":
        pd.DataFrame(df).to_json(tmp, orient="records", lines=True, **kwargs)
    elif ext == ".md":
        text = df.to_markdown_report() if isinstance(df, Table) else _md(df)
        tmp.write_text(text + "\n", encoding="utf-8")
    elif ext in (".html", ".htm"):
        if isinstance(df, Table):
            with pd.option_context("display.max_rows", None, "display.max_columns", None, "display.max_colwidth", None):
                body = df._repr_html_()  # every row: the notebook preview stops at 60
        else:
            body = pd.DataFrame(df).to_html(index=False)
        tmp.write_text(body or "", encoding="utf-8")
    else:
        raise ValueError(f"unsupported extension {ext!r}")
    os.replace(tmp, p)  # atomic: <file>.partial → <file>, the house rule
    return p


def _md(df: pd.DataFrame) -> str:
    try:
        return pd.DataFrame(df).to_markdown(index=False)
    except ImportError:
        return "```\n" + pd.DataFrame(df).to_string(index=False) + "\n```"


# ── bundled samples ─────────────────────────────────────────────────────────

def samples() -> pd.DataFrame:
    """List the sample datasets that ship with the library (the same six Scelo IDE offers).

    Returns
    -------
    DataFrame
        One row per sample with columns ``key`` (the name to pass to
        :func:`sample`), ``title`` and ``about`` (what the data is and how
        many rows it has).

    Examples
    --------
    >>> sc.samples()["key"].tolist()
    ['claims', 'climate', 'dirty', 'wmtr-scenarios', 'lifelib-mp', 'workspace-demo']
    """
    rows = [{"key": k, "title": t, "about": a} for k, (t, a) in _SAMPLES.items()]
    return pd.DataFrame(rows)


def sample(key: str = "claims", **kwargs: Any) -> pd.DataFrame:
    """Load one of the sample datasets that ship with the library, typed as ``load`` types any file.

    Parameters
    ----------
    key : str, default "claims"
        Which sample (letter case is ignored and ``_`` may be written for
        ``-``):

        * ``"claims"``: 79 rows of a general-insurance claims triangle
          (origin years 2018 to 2024): ``policy_id``, ``origin_year``,
          ``dev_period``, ``line``, ``state``, ``age``, ``sex``, ``paid``,
          ``incurred``, ``settled``. For reserving and pricing.
        * ``"climate"``: 30 daily records for one grid cell (Pretoria,
          January 2024): 2-metre air temperature (``t2m_*``) and
          precipitation (``pr_*``) from three climate reanalyses (ERA5,
          MERRA-2, JRA-3Q).
        * ``"dirty"``: a 53-row customer ledger with every common data
          problem (currency strings, percentages as text, placeholder
          ages, mixed booleans and date formats, broken encoding, stray
          spaces, missing markers, duplicate rows). For ``scelo.clean``.
        * ``"wmtr-scenarios"``: 12 scenario rows for the W(M, T, R)
          survival forecast (``scelo.wmtr``; W is built from material,
          time and relational capital): the weights, shock level and
          horizon of each scenario.
        * ``"lifelib-mp"``: 100 in-force term-life model points shaped
          like lifelib's ``basic_term_sample`` (``age_at_entry``, ``sex``,
          ``sum_assured``, ``policy_term``, ``duration_mth``,
          ``premium_pp``). For ``scelo.basicterm``, ``scr_life`` and
          ``csm``.
        * ``"workspace-demo"``: a 2,000-policy synthetic annuity book with
          three real drivers and ten nuisance columns. For the workspace
          diagnostics.
    **kwargs
        Passed to :func:`load`, for example ``rows=20``.

    Returns
    -------
    DataFrame
        The sample, with its title in ``.attrs["name"]``.

    Raises
    ------
    KeyError
        ``key`` is not one of the six samples.

    Examples
    --------
    >>> sc.sample("claims").shape
    (79, 10)
    """
    k = key.strip().lower().replace("_", "-")
    if k not in _SAMPLES:
        raise KeyError(f"unknown sample {key!r}: choose from {', '.join(_SAMPLES)}")
    df = load(_DATA_DIR / f"{k}.csv", **kwargs)
    df.attrs["name"] = _SAMPLES[k][0]
    return df
