"""Reserving: triangles and the classical reserving methods, in numpy.

``triangle(df)`` builds an origin × development triangle from a claims file
(columns inferred: origin / development or payment period / amount), exactly
as Scelo IDE's run-off table does. ``chain_ladder``, ``mack``, ``bf``,
``cape_cod`` and ``bootstrap`` then work on the triangle, and ``reserve(df)``
runs the lot in one line.

The engine indexes purely by development *period*, like the IDE's numpy
bridge (apps/web/src/components/Scelo/bridges/chainladderPython.ts): it does
not infer development from calendar dates, so a development-truncated
parallelogram does not grow phantom origins. Mack's standard error is the
full 1993 formula including the inter-origin covariance term; the bootstrap
is the over-dispersed Poisson (England & Verrall) with gamma process error.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from ._alias import COLUMN_ALIASES, find_column, infer
from ._audit import tool
from ._table import Table

__all__ = [
    "triangle", "to_incremental", "to_cumulative", "is_cumulative", "latest_diagonal", "ata", "ldf", "cdf",
    "chain_ladder", "mack", "bf", "cape_cod", "bootstrap", "tail", "reserve", "ReservingResult", "from_wide",
]


# ── triangle construction ───────────────────────────────────────────────────

def _period(v: Any) -> Optional[int]:
    if v is None:
        return None
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if np.isnan(v) else int(round(v))
    if isinstance(v, (pd.Timestamp, np.datetime64)):
        return int(pd.Timestamp(v).year)
    s = str(v).strip()
    try:
        return int(round(float(s)))
    except ValueError:
        pass
    return int(s[:4]) if len(s) >= 4 and s[:4].isdigit() else None


@tool
def triangle(
    df: pd.DataFrame,
    origin: Optional[str] = None,
    dev: Optional[str] = None,
    value: Optional[str] = None,
    *,
    payment: Optional[str] = None,
    cumulative: bool = True,
    incremental_input: bool = True,
) -> Table:
    """Build an origin × development triangle (a run-off triangle) from a long claims file, one row per payment or movement.

    Each row's amount is added into the cell for its origin period and its
    development lag (the number of periods from the origin to the payment).
    Rows are read as INCREMENTAL amounts by default and are accumulated along
    development. Cells after the latest observed diagonal are NaN; cells
    inside it with no claims are 0. The engine works on development periods
    only: it never works development out from calendar dates.

    Parameters
    ----------
    df : DataFrame
        The claims file, one row per amount. A triangle made by ``triangle``
        or ``from_wide`` is returned unchanged.
    origin : str, optional
        Column holding the origin period (accident, underwriting or policy
        year): a whole-number year, a date, or text that starts with a
        four-digit year. Left out, the first column named like ``origin``,
        ``origin_year``, ``accident_year``, ``ay``, ``uw_year`` or
        ``underwriting_year`` is used.
    dev : str, optional
        Column holding the development lag as a whole number of periods
        (0 = the origin period itself). Left out, the first column named like
        ``development``, ``dev``, ``dev_period``, ``development_year``,
        ``lag`` or ``delay`` is used; if the file has none, ``payment`` is
        used instead.
    value : str, optional
        Column holding the amount to sum. Left out, the first column named
        like ``paid``, ``incurred``, ``paid_amount``, ``claims``, ``amount``
        or ``loss`` is used, in that order: a file with both ``paid`` and
        ``incurred`` gives a paid triangle unless you pass
        ``value="incurred"``.
    payment : str, optional
        Column holding the calendar period of the payment, for a file with
        no lag column: lag = payment period − origin period. Left out,
        columns named like ``payment_year``, ``calendar_year`` or
        ``paid_year`` are tried.
    cumulative : bool, default True
        ``True`` returns a cumulative triangle (each cell is the total up to
        that lag); ``False`` returns an incremental one (the amount in that
        lag alone).
    incremental_input : bool, default True
        ``True`` when each row of the file is the amount for its own period
        (the usual transaction extract); ``False`` when the file already
        holds cumulative figures per origin and lag.

    Returns
    -------
    Table
        The triangle: index ``origin`` (one row per origin period), columns
        ``dev`` 0, 1, 2, ... (one per development lag). The notes say how
        many rows were summed, how many were skipped (unreadable origin, lag
        or amount, or a negative lag) and where the lag came from.
        ``attrs["cumulative"]`` records which form the triangle is in.

    Examples
    --------
    >>> tri = sc.triangle(sc.sample("claims"))            # paid by origin_year × dev_period
    >>> inc = sc.triangle(sc.sample("claims"), value="incurred", cumulative=False)
    """
    if isinstance(df, pd.DataFrame) and getattr(df, "attrs", {}).get("scelo_triangle"):
        return df  # already a triangle
    o = infer(df, "origin", origin)
    v = infer(df, "value", value, exclude=[o])
    d = None
    if dev is not None or payment is None:
        d = infer(df, "development", dev, required=False, exclude=[o, v])
    p = None
    if d is None:
        p = infer(df, "payment", payment, required=False, exclude=[o, v])
        if p is None:
            raise KeyError("need a development-lag column (dev=) or a payment-period column (payment=)")
    origins = df[o].map(_period)
    vals = pd.to_numeric(df[v], errors="coerce")
    if d is not None:
        lags = pd.to_numeric(df[d], errors="coerce").round()
    else:
        lags = df[p].map(_period) - origins
    keep = origins.notna() & vals.notna() & lags.notna() & (lags >= 0)
    skipped = int((~keep).sum())
    g = pd.DataFrame({"origin": origins[keep].astype(int), "dev": lags[keep].astype(int), "v": vals[keep]})
    if g.empty:
        raise ValueError("no (origin, development, value) triples could be read")
    wide = g.pivot_table(index="origin", columns="dev", values="v", aggfunc="sum")
    wide = wide.reindex(columns=range(int(wide.columns.min()), int(wide.columns.max()) + 1))
    # Fill inside the observed region with 0 (no claims that period), leave the future NaN.
    latest = int((g["origin"] + g["dev"]).max())
    arr = wide.to_numpy(dtype=float)
    for i, orig in enumerate(wide.index):
        for j, lag in enumerate(wide.columns):
            if orig + int(lag) <= latest and np.isnan(arr[i, j]):
                arr[i, j] = 0.0
    if incremental_input and cumulative:
        arr = _cumulate(arr)
    elif not incremental_input and not cumulative:
        arr = _decumulate(arr)
    out = pd.DataFrame(arr, index=wide.index.rename("origin"), columns=[int(c) for c in wide.columns])
    out.columns.name = "dev"
    t = Table(out, title=f"{'Cumulative' if cumulative else 'Incremental'} triangle · {v} by {o} × development", stage="hard",
              basis=f"{v} · {o} × dev")
    t.attrs["scelo_triangle"] = True
    t.attrs["cumulative"] = cumulative
    t.notes.append(
        f"{len(out)} origin periods × {out.shape[1]} development lags, summed from {len(df):,} rows"
        + (f" ({skipped} rows skipped: unreadable origin / lag / value)" if skipped else "")
        + f". Input rows treated as {'incremental' if incremental_input else 'cumulative'} amounts."
    )
    t.notes.append(f"Development lag = {p} − {o}." if p else f"Development lag read from `{d}`.")
    return t


def from_wide(data: Union[pd.DataFrame, np.ndarray, Sequence[Sequence[float]]], origins: Optional[Sequence[Any]] = None,
              cumulative: bool = True) -> Table:
    """Mark a triangle you already hold in wide form (one row per origin, one column per development lag) as a Scelo triangle.

    Use it when the triangle comes from a spreadsheet or a matrix rather
    than from a long claims file (for that, use ``triangle``). The figures
    are not changed; the result is what ``chain_ladder``, ``mack``, ``bf``,
    ``cape_cod`` and ``bootstrap`` take.

    Parameters
    ----------
    data : DataFrame, ndarray or list of rows
        The figures, NaN (or None) in the cells that are not yet observed.
        A DataFrame keeps its column labels when every one is a whole
        number (``0``, ``"0"`` or ``"dev 0"``); otherwise the columns are
        relabelled 0, 1, 2, ... in order. A column named like an origin
        (``origin``, ``accident_year``, ...) supplies the origin labels and
        is taken out of the figures; without one the index is used.
    origins : sequence, optional
        Origin labels, one per row. Left out, they come from the
        DataFrame's origin column or index, or are 0, 1, 2, ...
    cumulative : bool, default True
        States what the figures are: ``True`` for cumulative amounts,
        ``False`` for incremental ones. Nothing is converted.

    Returns
    -------
    Table
        The triangle, index ``origin``, columns ``dev`` 0, 1, 2, ...

    Examples
    --------
    >>> tri = sc.from_wide([[100, 150, 175], [110, 160, None], [120, None, None]], origins=[2019, 2020, 2021])
    """
    if isinstance(data, pd.DataFrame):
        df = data.copy()
        if origins is None:
            oc = find_column(df.columns, COLUMN_ALIASES["origin"])
            if oc is not None:  # an origin column is the row labels, not a development period
                df = df.set_index(oc)
        else:
            df.index = list(origins)
        labels = [str(c).lstrip("dev ").strip() for c in df.columns]
        df.columns = [int(c) for c in labels] if all(c.isdigit() for c in labels) else list(range(df.shape[1]))
        df = df.apply(pd.to_numeric, errors="coerce")
    else:
        arr = np.asarray(data, dtype=float)
        df = pd.DataFrame(arr, index=list(origins) if origins is not None else list(range(arr.shape[0])), columns=list(range(arr.shape[1])))
    df.index.name = "origin"
    df.columns.name = "dev"
    t = Table(df, title=f"{'Cumulative' if cumulative else 'Incremental'} triangle", stage="hard")
    t.attrs["scelo_triangle"] = True
    t.attrs["cumulative"] = cumulative
    return t


def _cumulate(arr: np.ndarray) -> np.ndarray:
    out = arr.copy()
    for i in range(out.shape[0]):
        acc = 0.0
        for j in range(out.shape[1]):
            if np.isnan(out[i, j]):
                continue
            acc += out[i, j]
            out[i, j] = acc
    return out


def _decumulate(arr: np.ndarray) -> np.ndarray:
    out = arr.copy()
    for i in range(out.shape[0]):
        prev = 0.0
        for j in range(out.shape[1]):
            if np.isnan(out[i, j]):
                continue
            cur = out[i, j]
            out[i, j] = cur - prev
            prev = cur
    return out


def _as_array(tri: Union[pd.DataFrame, np.ndarray]) -> Tuple[np.ndarray, List[Any], List[Any]]:
    if isinstance(tri, pd.DataFrame):
        return tri.to_numpy(dtype=float), list(tri.index), list(tri.columns)
    arr = np.asarray(tri, dtype=float)
    return arr, list(range(arr.shape[0])), list(range(arr.shape[1]))


def is_cumulative(tri: pd.DataFrame) -> bool:
    """Tell whether a triangle holds cumulative amounts (True) or incremental ones (False).

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle. One made by ``triangle`` or ``from_wide`` answers from
        the form it was built in; a plain table or matrix is judged
        cumulative when no row ever decreases from one lag to the next.

    Returns
    -------
    bool
        ``True`` for cumulative, ``False`` for incremental.
    """
    if getattr(tri, "attrs", {}).get("scelo_triangle"):
        return bool(tri.attrs.get("cumulative", True))
    arr, _, _ = _as_array(tri)
    d = np.diff(arr, axis=1)
    return bool(np.nanmin(d) >= 0) if d.size else True


def to_incremental(tri: pd.DataFrame) -> Table:
    """Convert a cumulative triangle to an incremental one: each cell becomes the amount in that development lag alone.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle: rows are origin periods, columns are development lags,
        NaN where a cell is not yet observed. Make one with ``triangle`` (from
        a long claims file) or ``from_wide`` (from a wide table or matrix).

    Returns
    -------
    Table
        The incremental triangle (index ``origin``, columns ``dev``). A
        triangle that is already incremental is returned unchanged.
    """
    if not is_cumulative(tri):
        return tri
    arr, idx, cols = _as_array(tri)
    t = Table(pd.DataFrame(_decumulate(arr), index=idx, columns=cols), title="Incremental triangle", stage="hard")
    t.index.name, t.columns.name = "origin", "dev"
    t.attrs.update(scelo_triangle=True, cumulative=False)
    return t


def to_cumulative(tri: pd.DataFrame) -> Table:
    """Convert an incremental triangle to a cumulative one: each cell becomes the running total along development.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle: rows are origin periods, columns are development lags,
        NaN where a cell is not yet observed. Make one with ``triangle`` (from
        a long claims file) or ``from_wide`` (from a wide table or matrix).

    Returns
    -------
    Table
        The cumulative triangle (index ``origin``, columns ``dev``). A
        triangle that is already cumulative is returned unchanged.
    """
    if is_cumulative(tri):
        return tri
    arr, idx, cols = _as_array(tri)
    t = Table(pd.DataFrame(_cumulate(arr), index=idx, columns=cols), title="Cumulative triangle", stage="hard")
    t.index.name, t.columns.name = "origin", "dev"
    t.attrs.update(scelo_triangle=True, cumulative=True)
    return t


def _cum(tri: pd.DataFrame) -> np.ndarray:
    arr, _, _ = _as_array(tri)
    return arr if is_cumulative(tri) else _cumulate(arr)


def latest_diagonal(tri: pd.DataFrame) -> pd.Series:
    """Read the latest diagonal of a triangle: the most recent cumulative amount of each origin (the paid- or incurred-to-date).

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle: rows are origin periods, columns are development lags,
        NaN where a cell is not yet observed. Make one with ``triangle`` (from
        a long claims file) or ``from_wide`` (from a wide table or matrix).
        An incremental triangle is accumulated first.

    Returns
    -------
    Series
        Named ``latest``, one value per origin (NaN for an origin with no
        observed cell).

    Examples
    --------
    >>> sc.latest_diagonal(sc.triangle(sc.sample("claims")))
    """
    C = _cum(tri)
    idx = list(tri.index) if isinstance(tri, pd.DataFrame) else list(range(C.shape[0]))
    latest = []
    for i in range(C.shape[0]):
        row = np.where(np.isfinite(C[i]))[0]
        latest.append(C[i, row[-1]] if row.size else np.nan)
    return pd.Series(latest, index=idx, name="latest")


# ── development factors ─────────────────────────────────────────────────────

_AVERAGES = ("volume", "simple", "regression")


def _factors(C: np.ndarray, average: str = "volume", n_periods: Optional[int] = None) -> Dict[str, np.ndarray]:
    average = str(average).lower()
    if average not in _AVERAGES:
        raise ValueError(f"average must be one of 'volume', 'simple', 'regression', not {average!r}")
    """Age-to-age factors with Mack's σ² and the column volumes S_k."""
    n_o, n_d = C.shape
    f = np.ones(n_d - 1)
    sig2 = np.zeros(n_d - 1)
    S = np.zeros(n_d - 1)
    nk = np.zeros(n_d - 1, dtype=int)
    for k in range(n_d - 1):
        obs = []
        for i in range(n_o):
            ck, ck1 = C[i, k], C[i, k + 1]
            if not (np.isfinite(ck) and np.isfinite(ck1)) or ck == 0:
                continue
            obs.append((ck, ck1))
        if n_periods is not None and len(obs) > n_periods:
            obs = obs[-n_periods:]
        if not obs:
            continue
        a = np.array([o[0] for o in obs])
        b = np.array([o[1] for o in obs])
        if average == "simple":
            f[k] = float(np.mean(b / a))
        elif average == "regression":
            f[k] = float(np.sum(a * b) / np.sum(a * a))
        else:  # volume-weighted
            f[k] = float(b.sum() / a.sum())
        S[k] = a.sum()
        nk[k] = len(obs)
        if len(obs) >= 2:
            sig2[k] = float(np.sum(a * (b / a - f[k]) ** 2) / (len(obs) - 1))
    # Mack's tail σ² convention for the last factor when it has < 2 observations
    for k in range(n_d - 1):
        if nk[k] < 2:
            if k >= 2 and sig2[k - 2] > 0:
                sig2[k] = min(sig2[k - 1] ** 2 / sig2[k - 2], sig2[k - 2], sig2[k - 1])
            elif k >= 1:
                sig2[k] = sig2[k - 1]
    return {"f": f, "sigma2": sig2, "S": S, "n": nk}


def ata(tri: pd.DataFrame) -> Table:
    """Tabulate the age-to-age (ATA) factors of a triangle: for each origin, the ratio of each cumulative amount to the one a lag earlier.

    The individual ratios C(o,k+1) / C(o,k) show how each origin developed;
    the two average rows under them are the link ratios a chain ladder
    would select.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle: rows are origin periods, columns are development lags,
        NaN where a cell is not yet observed. Make one with ``triangle`` (from
        a long claims file) or ``from_wide`` (from a wide table or matrix).
        An incremental triangle is accumulated first.

    Returns
    -------
    Table
        One row per origin and one column per development step (``0→1``,
        ``1→2``, ...), NaN where either cell is missing or the earlier one
        is 0, followed by the rows ``volume-weighted`` (Σ C(o,k+1) /
        Σ C(o,k)) and ``simple average`` (the mean of the ratios).

    Examples
    --------
    >>> sc.ata(sc.triangle(sc.sample("claims")))
    """
    C = _cum(tri)
    idx = list(tri.index) if isinstance(tri, pd.DataFrame) else list(range(C.shape[0]))
    cols = list(tri.columns) if isinstance(tri, pd.DataFrame) else list(range(C.shape[1]))
    n_o, n_d = C.shape
    rows = {}
    for i in range(n_o):
        rows[idx[i]] = [C[i, k + 1] / C[i, k] if np.isfinite(C[i, k]) and np.isfinite(C[i, k + 1]) and C[i, k] != 0 else np.nan for k in range(n_d - 1)]
    names = [f"{cols[k]}→{cols[k + 1]}" for k in range(n_d - 1)]
    out = pd.DataFrame.from_dict(rows, orient="index", columns=names)
    out.loc["volume-weighted"] = _factors(C, "volume")["f"]
    out.loc["simple average"] = _factors(C, "simple")["f"]
    return Table(out, title="Age-to-age factors", stage="hard")


def ldf(tri: pd.DataFrame, average: str = "volume", n_periods: Optional[int] = None, tail_factor: float = 1.0) -> pd.Series:
    """Select the loss development factors (LDFs, also called link ratios) of a triangle: one factor per development step, then the tail.

    Factor f_k takes a cumulative amount from lag k to lag k+1. Their
    product from a lag onward is the cumulative development factor ``cdf``
    gives.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle: rows are origin periods, columns are development lags,
        NaN where a cell is not yet observed. Make one with ``triangle`` (from
        a long claims file) or ``from_wide`` (from a wide table or matrix).
        An incremental triangle is accumulated first.
    average : str, default "volume"
        How each link ratio (the factor from one development lag to the next)
        is averaged over the origins:

        - ``"volume"``: volume-weighted, f_k = Σ C(o,k+1) / Σ C(o,k), the
          classical chain-ladder factor;
        - ``"simple"``: the plain mean of the individual ratios
          C(o,k+1) / C(o,k);
        - ``"regression"``: least squares through the origin,
          Σ C(o,k)·C(o,k+1) / Σ C(o,k)².

        Any other value is refused.
    n_periods : int, optional
        Use only the latest ``n_periods`` origins that have both cells for
        each factor (for example 3 for a three-year average). Left out, all
        origins are used.
    tail_factor : float, default 1.0
        Factor for development beyond the last lag of the triangle (1.0 = the
        oldest origin is fully developed). ``tail`` estimates one from the
        pattern of the link ratios.

    Returns
    -------
    Series
        Named ``ldf``: one factor per development step (``0→1``, ``1→2``,
        ...) and a last entry ``tail`` holding ``tail_factor``.

    Examples
    --------
    >>> sc.ldf(sc.triangle(sc.sample("claims")), average="simple", n_periods=3)
    """
    C = _cum(tri)
    cols = list(tri.columns) if isinstance(tri, pd.DataFrame) else list(range(C.shape[1]))
    f = _factors(C, average, n_periods)["f"]
    names = [f"{cols[k]}→{cols[k + 1]}" for k in range(len(f))] + ["tail"]
    return pd.Series(np.append(f, tail_factor), index=names, name="ldf")


def cdf(tri: pd.DataFrame, average: str = "volume", n_periods: Optional[int] = None, tail_factor: float = 1.0) -> pd.Series:
    """Compute the cumulative development factors (CDFs) of a triangle: the factor that takes the amount at each lag to ultimate.

    CDF_k is the product of the loss development factors from lag k onward,
    tail included, so ultimate = latest amount × CDF at the origin's latest
    lag, and 1 / CDF is the share already developed.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle: rows are origin periods, columns are development lags,
        NaN where a cell is not yet observed. Make one with ``triangle`` (from
        a long claims file) or ``from_wide`` (from a wide table or matrix).
        An incremental triangle is accumulated first.
    average : str, default "volume"
        How each link ratio (the factor from one development lag to the next)
        is averaged over the origins:

        - ``"volume"``: volume-weighted, f_k = Σ C(o,k+1) / Σ C(o,k), the
          classical chain-ladder factor;
        - ``"simple"``: the plain mean of the individual ratios
          C(o,k+1) / C(o,k);
        - ``"regression"``: least squares through the origin,
          Σ C(o,k)·C(o,k+1) / Σ C(o,k)².

        Any other value is refused.
    n_periods : int, optional
        Use only the latest ``n_periods`` origins that have both cells for
        each factor. Left out, all origins are used.
    tail_factor : float, default 1.0
        Factor for development beyond the last lag of the triangle (1.0 = the
        oldest origin is fully developed). ``tail`` estimates one from the
        pattern of the link ratios.

    Returns
    -------
    Series
        Named ``cdf``, indexed by development lag: the factor to ultimate
        from that lag (the last lag carries ``tail_factor``).

    Examples
    --------
    >>> sc.cdf(sc.triangle(sc.sample("claims")))
    """
    f = ldf(tri, average, n_periods, tail_factor).to_numpy()
    c = np.cumprod(f[::-1])[::-1]
    cols = list(tri.columns) if isinstance(tri, pd.DataFrame) else list(range(len(f)))
    return pd.Series(c, index=cols[: len(c)], name="cdf")


# ── result type ─────────────────────────────────────────────────────────────

@dataclass
class ReservingResult:
    """Hold what a reserving method returns: the per-origin table and the book totals. Printing it shows a headline, then the table.

    ``chain_ladder``, ``mack``, ``bf``, ``cape_cod`` and ``bootstrap`` all
    return one. IBNR (incurred but not reported) here means ultimate minus
    the latest diagonal: on a paid triangle that is the whole outstanding
    reserve, on an incurred triangle it is the pure IBNR.

    Attributes
    ----------
    method : str
        ``"chain-ladder"``, ``"mack"``, ``"bornhuetter-ferguson"``,
        ``"cape-cod"`` or ``"bootstrap"``.
    table : Table
        One row per origin and a ``total`` row: ``latest``, ``cdf``
        (cumulative development factor), ``pct_developed``, ``ultimate``,
        ``ibnr``, plus the method's own columns.
    ibnr : float
        Total reserve: ultimate − latest, summed over the origins.
    ultimate : float
        Total ultimate.
    latest : float
        Total of the latest diagonal.
    factors : ndarray
        The selected link ratios, one per development step.
    cdf : ndarray
        The cumulative development factors to ultimate, one per lag.
    se : float or None
        Standard error of the total reserve, for the methods that give one
        (``mack``, ``bootstrap``).
    cv : float or None
        Coefficient of variation: ``se`` / ``ibnr``.
    detail : dict
        The method's working figures (see each method).

    Other members: ``reserve`` is another name for ``ibnr``; ``summary()``
    returns the headline figures (method, latest, ultimate, ibnr and, where
    there is one, se and cv) as a Series.
    """

    method: str
    table: Table
    ibnr: float
    ultimate: float
    latest: float
    factors: np.ndarray = field(default_factory=lambda: np.array([]))
    cdf: np.ndarray = field(default_factory=lambda: np.array([]))
    se: Optional[float] = None
    cv: Optional[float] = None
    detail: Dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:  # pragma: no cover - presentation
        head = f"{self.method}: IBNR {self.ibnr:,.0f} · ultimate {self.ultimate:,.0f} · latest {self.latest:,.0f}"
        if self.se is not None:
            head += f" · SE {self.se:,.0f} (CV {self.cv:.1%})"
        return head + "\n" + repr(self.table)

    def _repr_html_(self) -> Optional[str]:  # pragma: no cover
        return self.table._repr_html_()

    @property
    def reserve(self) -> float:
        return self.ibnr

    def summary(self) -> pd.Series:
        s = {"method": self.method, "latest": self.latest, "ultimate": self.ultimate, "ibnr": self.ibnr}
        if self.se is not None:
            s.update(se=self.se, cv=self.cv)
        return pd.Series(s)


def _project(C: np.ndarray, f: np.ndarray, tail_factor: float = 1.0) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Latest, last-k, cdf and ultimate per origin under factors f (with tail)."""
    n_o, n_d = C.shape
    cdf_ = np.cumprod(np.append(f, tail_factor)[::-1])[::-1]  # length n_d
    latest = np.full(n_o, np.nan)
    last_k = np.zeros(n_o, dtype=int)
    for i in range(n_o):
        fin = np.where(np.isfinite(C[i]))[0]
        if fin.size:
            last_k[i] = fin[-1]
            latest[i] = C[i, fin[-1]]
    ult = latest * cdf_[last_k]
    return latest, last_k, cdf_, ult


def _table(idx: List[Any], latest: np.ndarray, ult: np.ndarray, extra: Optional[Dict[str, np.ndarray]] = None,
           last_k: Optional[np.ndarray] = None, cdf_: Optional[np.ndarray] = None) -> pd.DataFrame:
    out = pd.DataFrame({"latest": latest, "ultimate": ult, "ibnr": ult - latest}, index=pd.Index(idx, name="origin"))
    if last_k is not None and cdf_ is not None:
        out.insert(1, "cdf", cdf_[last_k])
        out.insert(2, "pct_developed", 1 / cdf_[last_k])
    if extra:
        for k, v in extra.items():
            out[k] = v
    total = out.sum(numeric_only=True)
    for c in ("cdf", "pct_developed"):
        if c in out.columns:
            total[c] = np.nan
    out.loc["total"] = total
    return out


# ── methods ─────────────────────────────────────────────────────────────────

@tool
def chain_ladder(tri: pd.DataFrame, average: str = "volume", n_periods: Optional[int] = None, tail_factor: float = 1.0) -> ReservingResult:
    """Project a triangle to ultimate with the chain-ladder method and give the reserve per origin.

    The link ratio of each development step is averaged over the origins,
    the ratios are multiplied into a cumulative development factor (CDF)
    per lag, and each origin's ultimate is its latest cumulative amount
    times the CDF at its latest lag. The reserve, shown as IBNR (incurred
    but not reported), is ultimate − latest.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle (see ``triangle`` and ``from_wide``), cumulative or
        incremental. A long claims file is also accepted: it is turned into a
        triangle first with ``triangle(tri)`` and its inferred columns.
    average : str, default "volume"
        How each link ratio (the factor from one development lag to the next)
        is averaged over the origins:

        - ``"volume"``: volume-weighted, f_k = Σ C(o,k+1) / Σ C(o,k), the
          classical chain-ladder factor;
        - ``"simple"``: the plain mean of the individual ratios
          C(o,k+1) / C(o,k);
        - ``"regression"``: least squares through the origin,
          Σ C(o,k)·C(o,k+1) / Σ C(o,k)².

        Any other value is refused.
    n_periods : int, optional
        Use only the latest ``n_periods`` origins that have both cells for
        each link ratio. Left out, all origins are used.
    tail_factor : float, default 1.0
        Factor for development beyond the last lag of the triangle (1.0 = the
        oldest origin is fully developed). ``tail`` estimates one from the
        pattern of the link ratios.

    Returns
    -------
    ReservingResult
        Prints as a headline plus the per-origin table. ``.table`` has one row
        per origin and a ``total`` row, with columns ``latest`` (cumulative
        amount to date), ``cdf`` (cumulative development factor to ultimate
        at the origin's latest lag), ``pct_developed`` (1 / cdf),
        ``ultimate`` and ``ibnr`` (ultimate − latest).
        ``.factors`` holds the link ratios, ``.cdf`` the factors to ultimate,
        and ``.detail`` Mack's ``sigma2`` and the column volumes ``S``.

    Examples
    --------
    >>> cl = sc.chain_ladder(sc.sample("claims"))
    >>> cl.ibnr, cl.table
    """
    tri = triangle(tri) if not getattr(tri, "attrs", {}).get("scelo_triangle") and _looks_long(tri) else tri
    C = _cum(tri)
    idx = list(tri.index) if isinstance(tri, pd.DataFrame) else list(range(C.shape[0]))
    fx = _factors(C, average, n_periods)
    latest, last_k, cdf_, ult = _project(C, fx["f"], tail_factor)
    table = Table(_table(idx, latest, ult, last_k=last_k, cdf_=cdf_), title="Chain ladder", stage="hard",
                  basis=f"{average}-weighted link ratios" + (f" · last {n_periods}" if n_periods else "") + (f" · tail {tail_factor}" if tail_factor != 1 else ""))
    table.notes.append("f_k = Σ C(o,k+1) / Σ C(o,k) over origins with both cells; CDF_k = Π f_j (j ≥ k); ultimate = latest × CDF.")
    return ReservingResult("chain-ladder", table, float(np.nansum(ult - latest)), float(np.nansum(ult)), float(np.nansum(latest)),
                           fx["f"], cdf_, detail={"sigma2": fx["sigma2"], "S": fx["S"]})


@tool
def mack(tri: pd.DataFrame, average: str = "volume", tail_factor: float = 1.0) -> ReservingResult:
    """Run the chain ladder with Mack's (1993) standard error: the same reserve, plus how uncertain it is.

    The point estimate is the chain ladder's. The mean squared error (MSE)
    of each origin's reserve adds process error and parameter (estimation)
    error; the total also carries the covariance between origins that share
    the same estimated factors. SE (standard error) = √MSE and CV
    (coefficient of variation) = SE / IBNR (incurred but not reported, the
    reserve).

    σ̂²_k = Σ C(o,k)(C(o,k+1)/C(o,k) − f̂_k)² / (n_k − 1); where a step has
    fewer than two observations σ² uses Mack's extrapolation
    min(σ⁴_{k−1}/σ²_{k−2}, σ²_{k−2}, σ²_{k−1}).

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle (see ``triangle`` and ``from_wide``), cumulative or
        incremental. A long claims file is also accepted: it is turned into a
        triangle first with ``triangle(tri)`` and its inferred columns.
    average : str, default "volume"
        How each link ratio (the factor from one development lag to the next)
        is averaged over the origins:

        - ``"volume"``: volume-weighted, f_k = Σ C(o,k+1) / Σ C(o,k), the
          classical chain-ladder factor;
        - ``"simple"``: the plain mean of the individual ratios
          C(o,k+1) / C(o,k);
        - ``"regression"``: least squares through the origin,
          Σ C(o,k)·C(o,k+1) / Σ C(o,k)².

        Any other value is refused.
        Mack's formula is derived for ``"volume"``.
    tail_factor : float, default 1.0
        Factor for development beyond the last lag of the triangle (1.0 = the
        oldest origin is fully developed). ``tail`` estimates one from the
        pattern of the link ratios.
        The tail adds no variance of its own.

    Returns
    -------
    ReservingResult
        Prints as a headline plus the per-origin table. ``.table`` has one row
        per origin and a ``total`` row, with columns ``latest`` (cumulative
        amount to date), ``cdf`` (cumulative development factor to ultimate
        at the origin's latest lag), ``pct_developed`` (1 / cdf),
        ``ultimate`` and ``ibnr`` (ultimate − latest),
        plus ``se`` (standard error of the reserve) and ``cv`` (se / ibnr).
        ``.se`` and ``.cv`` are the total's; ``.detail`` holds ``sigma2``,
        the column volumes ``S`` and ``mse_by_origin``. ±1.96 × SE is a
        normal-approximation interval, not a tail quantile.

    Examples
    --------
    >>> mk = sc.mack(sc.sample("claims"))
    >>> mk.ibnr, mk.se, mk.cv
    """
    tri = triangle(tri) if not getattr(tri, "attrs", {}).get("scelo_triangle") and _looks_long(tri) else tri
    C = _cum(tri)
    idx = list(tri.index) if isinstance(tri, pd.DataFrame) else list(range(C.shape[0]))
    n_o, n_d = C.shape
    fx = _factors(C, average)
    f, sig2, S = fx["f"], fx["sigma2"], fx["S"]
    latest, last_k, cdf_, ult = _project(C, f, tail_factor)
    # completed triangle Ĉ
    Chat = C.copy()
    for i in range(n_o):
        for k in range(last_k[i] + 1, n_d):
            Chat[i, k] = Chat[i, k - 1] * f[k - 1]
    mse_i = np.zeros(n_o)
    for i in range(n_o):
        acc = 0.0
        for k in range(last_k[i], n_d - 1):
            if f[k] == 0 or S[k] <= 0 or not np.isfinite(Chat[i, k]) or Chat[i, k] == 0:
                continue
            acc += (sig2[k] / f[k] ** 2) * (1 / Chat[i, k] + 1 / S[k])
        mse_i[i] = ult[i] ** 2 * acc if np.isfinite(ult[i]) else 0.0
    total = float(mse_i.sum())
    for i in range(n_o):
        for j in range(i + 1, n_o):
            kk = max(last_k[i], last_k[j])
            acc = 0.0
            for k in range(kk, n_d - 1):
                if f[k] == 0 or S[k] <= 0:
                    continue
                acc += (sig2[k] / f[k] ** 2) / S[k]
            if np.isfinite(ult[i]) and np.isfinite(ult[j]):
                total += 2 * ult[i] * ult[j] * acc
    ibnr = float(np.nansum(ult - latest))
    se = math.sqrt(max(total, 0.0))
    se_i = np.sqrt(np.maximum(mse_i, 0))
    res_i = ult - latest
    with np.errstate(divide="ignore", invalid="ignore"):
        cv_i = np.where(res_i > 0, se_i / np.where(res_i > 0, res_i, 1), np.nan)
    table = Table(_table(idx, latest, ult, {"se": se_i, "cv": cv_i}, last_k, cdf_),
                  title="Mack chain ladder", stage="hard", basis=f"{average}-weighted link ratios · Mack (1993) MSE")
    table.loc["total", "se"] = se
    table.loc["total", "cv"] = se / ibnr if ibnr else np.nan
    table.notes.append("SE is the square root of Mack's MSE: process + estimation error per origin, plus the inter-origin covariance in the total. ±1.96·SE is a normal-approximation interval, not a tail quantile.")
    return ReservingResult("mack", table, ibnr, float(np.nansum(ult)), float(np.nansum(latest)), f, cdf_, se=se,
                           cv=(se / ibnr if ibnr else None), detail={"sigma2": sig2, "S": S, "mse_by_origin": mse_i})


@tool
def bf(tri: pd.DataFrame, apriori: Union[None, float, Sequence[float], pd.Series, ReservingResult] = None,
       premium: Union[None, Sequence[float], pd.Series] = None, elr: Optional[float] = None,
       average: str = "volume", tail_factor: float = 1.0) -> ReservingResult:
    """Reserve a triangle with the Bornhuetter-Ferguson (BF) method: an a-priori ultimate times the share still to develop.

    Reserve = a-priori ultimate × (1 − 1/CDF), where CDF is the chain-ladder
    cumulative development factor at the origin's latest lag, so 1 − 1/CDF
    is the share of the ultimate not yet reported. Unlike the chain ladder,
    the reserve does not move with the latest diagonal, which steadies the
    young origins. The a-priori ultimate per origin is taken from the first
    of these that is given: ``apriori``; ``premium`` × ``elr``; otherwise
    the average chain-ladder ultimate of the book, the same for every
    origin.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle (see ``triangle`` and ``from_wide``), cumulative or
        incremental. A long claims file is also accepted: it is turned into a
        triangle first with ``triangle(tri)`` and its inferred columns.
    apriori : float, sequence, Series or ReservingResult, optional
        The a-priori (expected) ultimate: one number used for every origin;
        one value per origin, oldest first; or the result of another method
        (for example ``chain_ladder(tri)``), whose per-origin ultimates are
        used.
    premium : sequence or Series, optional
        Premium per origin, oldest first. Used only together with ``elr``.
    elr : float, optional
        Expected loss ratio (ELR) as a fraction (0.7 = 70 %): the a-priori
        ultimate is ``premium`` × ``elr``.
    average : str, default "volume"
        How each link ratio (the factor from one development lag to the next)
        is averaged over the origins:

        - ``"volume"``: volume-weighted, f_k = Σ C(o,k+1) / Σ C(o,k), the
          classical chain-ladder factor;
        - ``"simple"``: the plain mean of the individual ratios
          C(o,k+1) / C(o,k);
        - ``"regression"``: least squares through the origin,
          Σ C(o,k)·C(o,k+1) / Σ C(o,k)².

        Any other value is refused.
    tail_factor : float, default 1.0
        Factor for development beyond the last lag of the triangle (1.0 = the
        oldest origin is fully developed). ``tail`` estimates one from the
        pattern of the link ratios.

    Returns
    -------
    ReservingResult
        Prints as a headline plus the per-origin table. ``.table`` has one row
        per origin and a ``total`` row, with columns ``latest`` (cumulative
        amount to date), ``cdf`` (cumulative development factor to ultimate
        at the origin's latest lag), ``pct_developed`` (1 / cdf),
        ``ultimate`` and ``ibnr`` (ultimate − latest),
        plus ``apriori`` (the a-priori ultimate used) and ``pct_unreported``
        (1 − 1/cdf). Here ``ultimate`` = latest + reserve. The basis line
        names where the a-priori came from; so does
        ``.detail["apriori_source"]``.

    Examples
    --------
    >>> tri = sc.triangle(sc.sample("claims"))
    >>> sc.bf(tri, premium=[800_000] * 7, elr=0.7)
    """
    tri = triangle(tri) if not getattr(tri, "attrs", {}).get("scelo_triangle") and _looks_long(tri) else tri
    C = _cum(tri)
    idx = list(tri.index) if isinstance(tri, pd.DataFrame) else list(range(C.shape[0]))
    n_o = C.shape[0]
    fx = _factors(C, average)
    latest, last_k, cdf_, ult_cl = _project(C, fx["f"], tail_factor)
    if isinstance(apriori, ReservingResult):
        prior = apriori.table["ultimate"].drop("total").to_numpy(dtype=float)
        source = f"{apriori.method} ultimates"
    elif apriori is not None and np.isscalar(apriori):
        prior = np.full(n_o, float(apriori))
        source = "given a-priori"
    elif apriori is not None:
        prior = np.asarray(list(apriori), dtype=float)
        source = "given a-priori per origin"
    elif premium is not None and elr is not None:
        prior = np.asarray(list(premium), dtype=float) * float(elr)
        source = f"premium × ELR {elr:.2%}"
    else:
        prior = np.full(n_o, float(np.nanmean(ult_cl)))
        source = "book-average chain-ladder ultimate"
    pct_unrep = 1 - 1 / cdf_[last_k]
    res = prior * pct_unrep
    ult = latest + res
    table = Table(_table(idx, latest, ult, {"apriori": prior, "pct_unreported": pct_unrep}, last_k, cdf_),
                  title="Bornhuetter–Ferguson", stage="hard", basis=f"a-priori: {source}")
    table.loc["total", "pct_unreported"] = np.nan
    table.notes.append("Reserve = a-priori ultimate × (1 − 1/CDF): the expected unreported share of the prior, unmoved by the latest diagonal.")
    return ReservingResult("bornhuetter-ferguson", table, float(np.nansum(res)), float(np.nansum(ult)), float(np.nansum(latest)),
                           fx["f"], cdf_, detail={"apriori_source": source})


@tool
def cape_cod(tri: pd.DataFrame, premium: Union[Sequence[float], pd.Series], average: str = "volume", tail_factor: float = 1.0) -> ReservingResult:
    """Reserve a triangle with the Cape Cod (Stanard-Bühlmann) method: one loss ratio for the whole book, estimated from the triangle itself.

    The expected loss ratio (ELR) is the claims to date over the premium
    "used up" so far: ELR = Σ latest / Σ (premium / CDF), where CDF is the
    chain-ladder cumulative development factor at each origin's latest lag.
    The reserve is then Bornhuetter-Ferguson's with that ratio:
    premium × ELR × (1 − 1/CDF).

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle (see ``triangle`` and ``from_wide``), cumulative or
        incremental. A long claims file is also accepted: it is turned into a
        triangle first with ``triangle(tri)`` and its inferred columns.
    premium : sequence or Series
        Premium per origin, oldest first, one value per row of the triangle.
    average : str, default "volume"
        How each link ratio (the factor from one development lag to the next)
        is averaged over the origins:

        - ``"volume"``: volume-weighted, f_k = Σ C(o,k+1) / Σ C(o,k), the
          classical chain-ladder factor;
        - ``"simple"``: the plain mean of the individual ratios
          C(o,k+1) / C(o,k);
        - ``"regression"``: least squares through the origin,
          Σ C(o,k)·C(o,k+1) / Σ C(o,k)².

        Any other value is refused.
    tail_factor : float, default 1.0
        Factor for development beyond the last lag of the triangle (1.0 = the
        oldest origin is fully developed). ``tail`` estimates one from the
        pattern of the link ratios.

    Returns
    -------
    ReservingResult
        Prints as a headline plus the per-origin table. ``.table`` has one row
        per origin and a ``total`` row, with columns ``latest`` (cumulative
        amount to date), ``cdf`` (cumulative development factor to ultimate
        at the origin's latest lag), ``pct_developed`` (1 / cdf),
        ``ultimate`` and ``ibnr`` (ultimate − latest),
        plus ``premium`` and ``used_premium`` (premium / cdf). The basis line
        and ``.detail["elr"]`` give the loss ratio found.

    Examples
    --------
    >>> sc.cape_cod(sc.triangle(sc.sample("claims")), premium=[800_000] * 7)
    """
    tri = triangle(tri) if not getattr(tri, "attrs", {}).get("scelo_triangle") and _looks_long(tri) else tri
    C = _cum(tri)
    idx = list(tri.index) if isinstance(tri, pd.DataFrame) else list(range(C.shape[0]))
    fx = _factors(C, average)
    latest, last_k, cdf_, _ = _project(C, fx["f"], tail_factor)
    prem = np.asarray(list(premium), dtype=float)
    used = prem / cdf_[last_k]
    elr = float(np.nansum(latest) / np.nansum(used))
    res = prem * elr * (1 - 1 / cdf_[last_k])
    ult = latest + res
    table = Table(_table(idx, latest, ult, {"premium": prem, "used_premium": used}, last_k, cdf_), title="Cape Cod", stage="hard",
                  basis=f"ELR {elr:.2%} from used-up premium")
    table.notes.append("ELR = Σ latest / Σ (premium / CDF), one loss ratio for the book; reserve = premium × ELR × (1 − 1/CDF).")
    return ReservingResult("cape-cod", table, float(np.nansum(res)), float(np.nansum(ult)), float(np.nansum(latest)), fx["f"], cdf_,
                           detail={"elr": elr})


@tool
def bootstrap(tri: pd.DataFrame, n: int = 1000, seed: Optional[int] = 42, process: bool = True, average: str = "volume") -> ReservingResult:
    """Simulate the distribution of the reserve by bootstrapping the triangle (over-dispersed Poisson model, England & Verrall).

    The chain ladder is fitted, the scaled Pearson residuals of the
    incremental amounts are resampled with replacement to make ``n``
    pseudo-triangles, each is refitted by chain ladder and projected, and
    (with ``process=True``) every future increment is drawn from a gamma
    distribution so that process error is included as well as estimation
    error. The result is a full distribution of the reserve, not only a
    standard error. ODP stands for over-dispersed Poisson.

    Parameters
    ----------
    tri : Table, DataFrame or ndarray
        The triangle (see ``triangle`` and ``from_wide``), cumulative or
        incremental. A long claims file is also accepted: it is turned into a
        triangle first with ``triangle(tri)`` and its inferred columns.
    n : int, default 1000
        Number of simulated pseudo-triangles.
    seed : int, optional, default 42
        Seed of the random generator, so the same call gives the same
        figures. ``None`` gives a different draw each time.
    process : bool, default True
        ``True`` adds process error (gamma draws with mean equal to the
        projected increment and variance φ × mean); ``False`` leaves
        estimation error only.
    average : str, default "volume"
        How each link ratio (the factor from one development lag to the next)
        is averaged over the origins:

        - ``"volume"``: volume-weighted, f_k = Σ C(o,k+1) / Σ C(o,k), the
          classical chain-ladder factor;
        - ``"simple"``: the plain mean of the individual ratios
          C(o,k+1) / C(o,k);
        - ``"regression"``: least squares through the origin,
          Σ C(o,k)·C(o,k+1) / Σ C(o,k)².

        Any other value is refused.

    Returns
    -------
    ReservingResult
        Prints as a headline plus the per-origin table. ``.table`` has one row
        per origin and a ``total`` row, with columns ``latest`` (cumulative
        amount to date), ``cdf`` (cumulative development factor to ultimate
        at the origin's latest lag), ``pct_developed`` (1 / cdf),
        ``ultimate`` and ``ibnr`` (ultimate − latest),
        plus ``se`` (standard deviation of the simulated reserve). Here
        ``ibnr`` is the MEAN simulated reserve, so it is close to but not
        equal to the chain-ladder figure. ``.se`` and ``.cv`` are the
        total's. ``.detail`` holds ``p5``, ``p50``, ``p75``, ``p95`` and
        ``p99`` (quantiles of the total reserve), ``totals`` (every
        simulated total), ``by_origin`` (simulations × origins) and ``phi``
        (the dispersion φ). No tail factor is applied.

    Examples
    --------
    >>> bs = sc.bootstrap(sc.sample("claims"), n=500, seed=1)
    >>> bs.ibnr, bs.detail["p95"]
    """
    tri = triangle(tri) if not getattr(tri, "attrs", {}).get("scelo_triangle") and _looks_long(tri) else tri
    C = _cum(tri)
    idx = list(tri.index) if isinstance(tri, pd.DataFrame) else list(range(C.shape[0]))
    n_o, n_d = C.shape
    rng = np.random.default_rng(seed)
    fx = _factors(C, average)
    f = fx["f"]
    latest, last_k, cdf_, ult_cl = _project(C, f)
    # fitted cumulative (backwards from ultimate) and incremental
    Chat = np.full_like(C, np.nan)
    for i in range(n_o):
        for k in range(0, last_k[i] + 1):
            Chat[i, k] = ult_cl[i] / cdf_[k]
    m_hat = np.diff(Chat, axis=1, prepend=0.0)
    m_obs = np.diff(C, axis=1, prepend=0.0)
    mask = np.isfinite(m_obs) & np.isfinite(m_hat) & (m_hat > 0)
    res = (m_obs[mask] - m_hat[mask]) / np.sqrt(m_hat[mask])
    n_obs = int(mask.sum())
    dof = max(n_obs - (n_o + n_d - 1), 1)
    phi = float(np.sum(res ** 2) / dof)
    res_adj = res * math.sqrt(n_obs / dof)
    totals = np.zeros(n)
    by_origin = np.zeros((n, n_o))
    for s in range(n):
        samp = rng.choice(res_adj, size=n_obs, replace=True)
        m_star = m_hat.copy()
        m_star[mask] = m_hat[mask] + samp * np.sqrt(m_hat[mask])
        C_star = np.cumsum(np.where(np.isfinite(m_star), m_star, 0.0), axis=1)
        C_star[~np.isfinite(C)] = np.nan
        f_star = _factors(C_star, average)["f"]
        for i in range(n_o):
            c = C_star[i, last_k[i]]
            reserve = 0.0
            for k in range(last_k[i], n_d - 1):
                nxt = c * f_star[k]
                inc = nxt - c
                if process and inc > 0 and phi > 0:
                    inc = rng.gamma(inc / phi, phi)
                reserve += inc
                c = nxt
            by_origin[s, i] = reserve
        totals[s] = by_origin[s].sum()
    ibnr = float(totals.mean())
    se = float(totals.std(ddof=1)) if n > 1 else 0.0
    q = np.quantile(totals, [0.05, 0.5, 0.75, 0.95, 0.99])
    res_mean = by_origin.mean(axis=0)
    table = Table(_table(idx, latest, latest + res_mean, {"se": by_origin.std(axis=0, ddof=1) if n > 1 else np.zeros(n_o)}, last_k, cdf_),
                  title=f"ODP bootstrap · {n:,} simulations", stage="hard", basis=f"φ = {phi:,.1f}" + (" · gamma process error" if process else " · estimation error only"))
    table.loc["total", "se"] = se
    table.notes.append(f"Total reserve p5 {q[0]:,.0f} · p50 {q[1]:,.0f} · p75 {q[2]:,.0f} · p95 {q[3]:,.0f} · p99 {q[4]:,.0f}.")
    table.notes.append("Residuals are bias-adjusted Pearson residuals of the incremental ODP fit, resampled with replacement; each pseudo-triangle is refitted by chain ladder and projected with gamma process error.")
    return ReservingResult("bootstrap", table, ibnr, float(np.nansum(latest) + ibnr), float(np.nansum(latest)), f, cdf_, se=se,
                           cv=(se / ibnr if ibnr else None),
                           detail={"totals": totals, "phi": phi, "p5": q[0], "p50": q[1], "p75": q[2], "p95": q[3], "p99": q[4], "by_origin": by_origin})


def tail(factors: Union[pd.Series, Sequence[float]], method: str = "exponential", n_fit: Optional[int] = None, horizon: int = 50) -> float:
    """Estimate a tail factor: the development still to come after the last lag of the triangle, extrapolated from the link ratios.

    A curve is fitted to the link ratios that are above 1 and continued for
    ``horizon`` further periods; the tail factor is the product of the
    extrapolated ratios. Pass it as ``tail_factor`` to ``chain_ladder``,
    ``mack``, ``bf`` or ``cape_cod``.

    Parameters
    ----------
    factors : Series or sequence of float
        The link ratios in development order, for example ``ldf(tri)`` or a
        result's ``.factors``. Ratios at or below 1 (and the ``tail`` entry
        of ``ldf``) are left out of the fit.
    method : str, default "exponential"
        The curve fitted to f_k − 1, where k = 1, 2, ... counts the ratios
        kept:

        - ``"exponential"``: exponential decay, ln(f_k − 1) = a + b·k;
        - ``"power"``: inverse power, ln(f_k − 1) = a + b·ln k, a slower
          decay that gives a heavier tail.

        Any other value is refused.
    n_fit : int, optional
        Fit only the last ``n_fit`` ratios. Left out, all ratios above 1
        are used.
    horizon : int, default 50
        Number of further development periods to extrapolate over.

    Returns
    -------
    float
        The tail factor (1.0 when no ratio is above 1).

    Examples
    --------
    >>> tri = sc.triangle(sc.sample("claims"))
    >>> sc.chain_ladder(tri, tail_factor=sc.tail(sc.ldf(tri)))
    """
    method = str(method).lower()
    if method not in ("exponential", "power"):
        raise ValueError(f"method must be 'exponential' or 'power', not {method!r}")
    f = np.asarray(list(factors), dtype=float)
    f = f[np.isfinite(f) & (f > 1)]
    if f.size == 0:
        return 1.0
    if n_fit:
        f = f[-n_fit:]
    k = np.arange(1, f.size + 1, dtype=float)
    y = np.log(f - 1)
    if method == "power":
        X = np.column_stack([np.ones_like(k), np.log(k)])
    else:
        X = np.column_stack([np.ones_like(k), k])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    kk = np.arange(f.size + 1, f.size + 1 + horizon, dtype=float)
    Xk = np.column_stack([np.ones_like(kk), np.log(kk) if method == "power" else kk])
    fk = 1 + np.exp(Xk @ beta)
    return float(np.prod(fk))


@tool
def reserve(df: pd.DataFrame, n_boot: int = 1000, seed: Optional[int] = 42, **triangle_kwargs: Any) -> Table:
    """Run the four reserving methods on a claims file (or a triangle) and set their answers side by side.

    Builds the triangle with ``triangle``, then runs ``chain_ladder``,
    ``mack``, ``bf`` (Bornhuetter-Ferguson, seeded with the chain-ladder
    ultimates) and ``bootstrap`` (over-dispersed Poisson) with their
    defaults. IBNR (incurred but not reported) is ultimate − latest.

    Parameters
    ----------
    df : DataFrame or Table
        A long claims file, one row per amount (columns inferred as in
        ``triangle``), or a triangle.
    n_boot : int, default 1000
        Number of bootstrap simulations.
    seed : int, optional, default 42
        Seed of the bootstrap; ``None`` for a different draw each time.
    **triangle_kwargs : str or bool
        Passed to ``triangle`` when ``df`` is a claims file: ``origin``,
        ``dev``, ``value``, ``payment``, ``cumulative``,
        ``incremental_input``.

    Returns
    -------
    Table
        One row per method (``chain-ladder``, ``mack``,
        ``bornhuetter-ferguson``, ``bootstrap``) with columns ``latest``,
        ``ultimate``, ``ibnr``, ``se`` and ``cv`` (standard error and
        coefficient of variation of the reserve; Mack and bootstrap only)
        and ``p95`` / ``p99`` (quantiles of the bootstrap reserve). The
        notes give the Mack ±1.96 × SE interval. The full results and the
        triangle are in ``attrs["results"]`` under ``chain_ladder``,
        ``mack``, ``bf``, ``bootstrap`` and ``triangle``.

    Examples
    --------
    >>> sc.reserve(sc.sample("claims"))
    >>> sc.reserve(sc.sample("claims"), value="incurred", n_boot=500)
    """
    tri = df if getattr(df, "attrs", {}).get("scelo_triangle") else triangle(df, **triangle_kwargs)
    cl = chain_ladder(tri)
    mk = mack(tri)
    b = bf(tri, apriori=cl)
    bs = bootstrap(tri, n=n_boot, seed=seed)
    rows = [cl.summary(), mk.summary(), b.summary(), bs.summary()]
    out = pd.DataFrame(rows).set_index("method")
    out.loc["bootstrap", "p95"] = bs.detail["p95"]
    out.loc["bootstrap", "p99"] = bs.detail["p99"]
    t = Table(out, title="Reserve summary", stage="hard", basis=tri.basis if isinstance(tri, Table) else None)
    t.notes.append(f"Triangle: {tri.shape[0]} origins × {tri.shape[1]} lags. Mack SE ±1.96 → [{mk.ibnr - 1.96 * mk.se:,.0f}, {mk.ibnr + 1.96 * mk.se:,.0f}]; bootstrap p95 {bs.detail['p95']:,.0f}.")
    t.notes.append("Chain ladder and Mack share the point estimate; BF is seeded with the chain-ladder ultimates; the bootstrap is ODP with gamma process error.")
    t.attrs["results"] = {"chain_ladder": cl, "mack": mk, "bf": b, "bootstrap": bs, "triangle": tri}
    return t


def _looks_long(df: Any) -> bool:
    """A long claims file (has an origin-ish column) rather than a wide triangle."""
    if not isinstance(df, pd.DataFrame):
        return False
    try:
        infer(df, "origin")
        return True
    except KeyError:
        return False
