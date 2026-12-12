"""Climate: reanalysis ensembles, return periods, parametric triggers.

The IDE's climate family works on daily weather series from several
reanalyses (ERA5, MERRA-2 and JRA-3Q in the bundled ``climate`` sample) and
on loss files. A reanalysis is a reconstruction of past weather on a grid,
made by running a weather model over the historical observations. These are
the deterministic pieces: how well the reanalyses agree (``ensemble``),
empirical and fitted return periods (``return_period``), a parametric
trigger at a loss quantile (``parametric_trigger``), the average annual
loss of an event set (``aal``) and departures from the seasonal normal
(``anomaly``).
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from ._alias import infer, numeric_columns
from ._audit import tool
from ._table import Table

__all__ = ["ensemble", "return_period", "parametric_trigger", "aal", "anomaly"]

_REANALYSIS_RE = re.compile(r"(era5|merra[-_]?2|jra[-_]?3?q?|ncep|cfsr|nora)", re.I)


@tool
def ensemble(df: pd.DataFrame, variable: Optional[str] = None, members: Optional[Sequence[str]] = None, *, date: Optional[str] = None) -> Table:
    """Summarise, date by date, how several reanalysis datasets agree on one weather variable: their mean, spread and range.

    A reanalysis is a reconstruction of past weather on a grid, made by
    running a weather model over the historical observations. Different
    centres produce different ones and they never agree exactly, so they are
    read together as an ensemble: each dataset is one member, the mean
    across members is the best estimate for the date, and the spread says
    how far to trust it. This function finds the member columns, and for
    every row gives the mean, the standard deviation, the lowest and the
    highest member.

    Member columns are found by name: a numeric column is a member when its
    name mentions a reanalysis, any case: ``era5`` (ERA5, the fifth
    reanalysis of the European Centre for Medium-Range Weather Forecasts),
    ``merra2`` / ``merra-2`` (MERRA-2, NASA's Modern-Era Retrospective
    analysis for Research and Applications, version 2), ``jra`` / ``jra3q``
    (JRA-3Q, the Japanese Reanalysis for Three Quarters of a Century),
    ``ncep`` (the reanalysis of the US National Centers for Environmental
    Prediction), ``cfsr`` (Climate Forecast System Reanalysis) or ``nora``
    (the Norwegian Reanalysis).

    Parameters
    ----------
    df : DataFrame
        One row per date, one numeric column per reanalysis member, for
        example ``t2m_era5``, ``t2m_merra2``, ``t2m_jra3q``.
    variable : str, optional
        Start of the column names of the variable wanted, any case. In the
        bundled sample ``"t2m"`` is the air temperature 2 metres above the
        ground and ``"pr"`` is precipitation. Left out, every
        column that names a reanalysis is used, which mixes variables when
        the frame holds more than one. Ignored when ``members`` is given.
    members : sequence of str, optional
        The member columns by name, for columns whose names do not mention a
        reanalysis. Left out, they are found as described above.
    date : str, optional
        Column holding the date of each row. Left out, it is looked up by
        name (``date``, ``as_at``, ``valuation_date``, ``effective_date``,
        ``start_date``, ``issue_date``); when there is none the result simply
        has no date column.

    Returns
    -------
    Table
        One row per input row: the date column (when there is one), ``mean``
        (mean across members), ``spread`` (sample standard deviation across
        members), ``min`` and ``max`` (lowest and highest member). The basis
        lists the member columns used. The note gives the median coefficient
        of variation (CV, spread divided by the absolute mean) and reads it:
        the reanalyses agree closely (below 0.05), broadly agree, or
        disagree materially (above 0.2).

    Raises
    ------
    KeyError
        No column names a reanalysis (after the ``variable`` filter) and
        ``members`` was not given.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.ensemble(sc.sample("climate"), "t2m")
    """
    d = infer(df, "date", date, required=False)
    if members is None:
        cands = [c for c in numeric_columns(df) if _REANALYSIS_RE.search(str(c))]
        if variable:
            cands = [c for c in cands if str(c).lower().startswith(variable.lower())]
        if not cands:
            raise KeyError("no reanalysis member columns found (era5 / merra2 / jra3q …); pass members=[…]")
        members = cands
    M = df[list(members)].apply(pd.to_numeric, errors="coerce")
    out = pd.DataFrame({"mean": M.mean(axis=1), "spread": M.std(axis=1, ddof=1), "min": M.min(axis=1), "max": M.max(axis=1)})
    if d:
        out.insert(0, d, df[d])
    agree = float((M.std(axis=1, ddof=1) / M.mean(axis=1).abs().replace(0, np.nan)).median())
    return Table(out, title=f"Ensemble · {len(members)} members", basis=", ".join(map(str, members)), stage="hard", notes=[
        f"Median member CV {agree:.3f}: the reanalyses {'agree closely' if agree < 0.05 else 'disagree materially' if agree > 0.2 else 'broadly agree'} on this variable.",
    ])


@tool
def return_period(losses: Sequence[float], years: Optional[float] = None, periods: Sequence[float] = (2, 5, 10, 25, 50, 100, 200, 250, 500)) -> Table:
    """Estimate the loss that is exceeded on average once every T years, for a list of return periods T, from a history of losses.

    A return period of 100 years (a "1-in-100" loss) is the loss level that
    has a 1 in 100 chance of being exceeded in any one year. Two estimates
    are given for each period:

    * ``empirical``: read off the data. The losses are sorted largest first
      and the k-th largest is given the return period (T + 1) / k, where T
      is the number of years of record (the Weibull plotting position).
      Periods in between are interpolated on the logarithm of the return
      period. Periods longer than the record supports, T + 1 years, are left
      blank rather than extrapolated.
    * ``gumbel``: read off a fitted curve, so it can go beyond the record. A
      Gumbel distribution (the standard distribution for the largest value
      in a year) is fitted to the losses by the method of moments and read
      at the probability 1 − 1/T. It is filled in only when the losses are
      one per year, because the fit assumes annual maxima.

    Parameters
    ----------
    losses : sequence of float
        Either one loss per year (each year's largest loss, or its total),
        or, together with ``years``, an event set: every event loss in a
        record of ``years`` years, with any number of events in a year.
        Missing values are dropped.
    years : float, optional
        Length of the record in years when ``losses`` is an event set. Left
        out, the losses are taken as one per year and the record length is
        the number of losses.
    periods : sequence of float, default (2, 5, 10, 25, 50, 100, 200, 250, 500)
        The return periods, in years, to tabulate.

    Returns
    -------
    Table
        One row per return period: ``return_period`` (years), ``empirical``
        (blank beyond the record) and ``gumbel`` (blank when ``years`` is
        given). The basis says how many values over how many years were
        used; the note restates the two methods.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.return_period([120, 80, 310, 95, 150, 60, 220, 105, 90, 400])
    """
    x = np.sort(np.asarray(pd.Series(losses, dtype=float).dropna()))[::-1]
    n = x.size
    T = float(years) if years else float(n)
    rank = np.arange(1, n + 1)
    rp_emp = (T + 1) / rank
    # Gumbel by moments
    m, s = x.mean(), x.std(ddof=1)
    beta = s * math.sqrt(6) / math.pi
    mu = m - 0.5772156649 * beta
    rows = []
    for p in periods:
        emp = float(np.interp(math.log(p), np.log(rp_emp[::-1]), x[::-1])) if p <= rp_emp.max() else np.nan
        gum = mu - beta * math.log(-math.log(1 - 1 / p)) if years is None else np.nan
        rows.append({"return_period": p, "empirical": emp, "gumbel": gum})
    out = pd.DataFrame(rows)
    return Table(out, title="Return periods", basis=f"{n} values over {T:g} years", stage="hard", notes=[
        "Empirical: Weibull plotting position (T+1)/rank with log-linear interpolation, blank beyond the record; Gumbel: method-of-moments fit to annual maxima (only when losses are one-per-year).",
    ])


def parametric_trigger(losses: Sequence[float], p: float = 0.9, cap_multiple: float = 4.0) -> Dict[str, float]:
    """Set the trigger and the payout cap of a parametric cover from a loss history, and say how often it would have paid.

    A parametric cover pays when a measured quantity passes an agreed level
    (the trigger), not on a loss adjuster's assessment, and it stops paying
    at a cap. This is the design Scelo IDE's climate tools use:

    * the trigger is the ``p``-quantile of ``losses``: with the default
      ``p = 0.9``, the level that only the worst 10 % of the losses reach;
    * the cap, the most the cover pays, is ``cap_multiple`` times the
      trigger;
    * the attachment probability is the share of the losses at or above the
      trigger, that is, how often the cover would have paid on this history.

    The quantile is taken from the data without interpolation: the losses
    are sorted in increasing order and the one at position floor(p × n),
    counting from 0, is the trigger (the largest loss when ``p`` is 1).

    Parameters
    ----------
    losses : sequence of float
        The loss history, or the index values the cover is written on: one
        value per event or per year. Missing values are dropped.
    p : float, default 0.9
        Quantile, between 0 and 1, at which the cover starts to pay. Higher
        means a rarer, more remote trigger.
    cap_multiple : float, default 4.0
        The payout cap as a multiple of the trigger.

    Returns
    -------
    dict
        ``trigger`` (the loss level at which the cover starts to pay),
        ``cap`` (``cap_multiple`` × trigger) and ``attachment_probability``
        (share of the losses at or above the trigger).

    Raises
    ------
    ValueError
        ``losses`` holds no values.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.parametric_trigger(range(1, 101))
    {'trigger': 91.0, 'cap': 364.0, 'attachment_probability': 0.1}
    """
    x = np.sort(np.asarray(pd.Series(losses, dtype=float).dropna()))
    if x.size == 0:
        raise ValueError("no losses")
    trig = float(x[min(int(math.floor(p * x.size)), x.size - 1)])
    return {"trigger": trig, "cap": cap_multiple * trig, "attachment_probability": float((x >= trig).mean())}


def aal(event_losses: Sequence[float], frequencies: Optional[Sequence[float]] = None, years: Optional[float] = None) -> float:
    """Work out the average annual loss (AAL): the loss to expect in an average year.

    There are two ways to get it, depending on what you hold:

    * an event set with frequencies (a catastrophe model's event loss
      table): multiply each event's loss by its annual frequency, the number
      of times a year the event is expected to happen, and add the products
      up over all the events. An event expected once in 10 years (frequency
      0.1) that would cost 1,000,000 contributes 100,000 a year.
    * a loss history: add up the losses and divide by the number of years
      the record covers.

    Parameters
    ----------
    event_losses : sequence of float
        One loss per event. Missing values are dropped; with
        ``frequencies``, an event whose loss or frequency is missing is
        left out as a pair.
    frequencies : sequence of float, optional
        The annual frequency of each event, in the same order and of the
        same length as ``event_losses``: 0.01 for a 1-in-100-year event, 2
        for one expected twice a year. Give this for an event set.
    years : float, optional
        The number of years the losses were observed over. Give this for a
        history; it is not used when ``frequencies`` is given.

    Returns
    -------
    float
        The average annual loss, in the units of the losses.

    Raises
    ------
    ValueError
        Neither ``frequencies`` nor ``years`` was given.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.aal([1e6, 5e6], frequencies=[0.1, 0.01])   # 0.1 × 1,000,000 + 0.01 × 5,000,000
    150000.0
    >>> sc.aal([10, 20, 30], years=3)
    20.0
    """
    if frequencies is not None:
        L = np.asarray(pd.Series(event_losses, dtype=float))
        f = np.asarray(pd.Series(frequencies, dtype=float))
        if L.shape != f.shape:
            raise ValueError(f"frequencies must have one value per event loss ({L.size}), got {f.size}")
        ok = ~(np.isnan(L) | np.isnan(f))  # an event with no loss or no frequency is left out, as a pair
        return float(np.sum(f[ok] * L[ok]))
    L = np.asarray(pd.Series(event_losses, dtype=float).dropna())
    if years is None:
        raise ValueError("give frequencies per event or the number of years of record")
    return float(L.sum() / years)


def anomaly(series: pd.Series, baseline: Optional[pd.Series] = None, by: str = "month") -> pd.Series:
    """Subtract the seasonal normal from a dated series, leaving how unusual each value is for its time of year.

    The seasonal normal (the climatology) is the mean of the baseline for
    each calendar month, or for each day of the year. The anomaly of a value
    is the value minus the normal of its own month or day: positive means
    above normal for the season, negative below.

    Parameters
    ----------
    series : Series
        The values, indexed by date (a ``DatetimeIndex``, or anything
        ``pandas.to_datetime`` reads). For a frame with a date column:
        ``df.set_index("date")["t2m_era5"]``.
    baseline : Series, optional
        The reference period the normal is computed from, in the same form
        as ``series`` (for example 1991 to 2020). Left out, the normal comes
        from ``series`` itself.
    by : str, default "month"
        The season used for the normal: ``"month"`` takes one mean per
        calendar month; any other value (write ``"day"``) takes one mean per
        day of the year, 1 to 366.

    Returns
    -------
    Series
        Named ``anomaly``, with the index of ``series``: each value minus
        the normal for its month or day. A value whose month or day does not
        occur in the baseline is missing.

    Examples
    --------
    >>> import scelo as sc
    >>> cl = sc.sample("climate")
    >>> sc.anomaly(cl.set_index("date")["t2m_era5"]).head()
    """
    s = pd.Series(series, dtype=float)
    idx = pd.to_datetime(s.index)
    base = pd.Series(baseline, dtype=float) if baseline is not None else s
    bidx = pd.to_datetime(base.index)
    key = idx.month if by == "month" else idx.dayofyear
    bkey = bidx.month if by == "month" else bidx.dayofyear
    clim = base.groupby(bkey).mean()
    return pd.Series(s.to_numpy() - clim.reindex(key).to_numpy(), index=s.index, name="anomaly")
