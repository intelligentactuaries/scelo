"""Finance: discount curves, present values, yield-curve models.

``discount_curve`` is the IDE's discount-curve table (linear interpolation
between quoted tenors, flat extrapolation); ``smith_wilson`` is the EIOPA
extrapolation to the UFR it points at; ``nelson_siegel`` / ``nss`` fit the
parametric curves; ``hull_white`` simulates short-rate paths. The scalar
helpers (``pv``, ``npv``, ``irr``, ``annuity_certain``, ``duration`` …) are
the Exam-FM toolkit in vectorised form.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from ._alias import infer
from ._audit import tool
from ._table import Table

__all__ = [
    "discount_curve", "v", "pv", "npv", "irr", "annuity_certain", "accumulation", "duration", "convexity", "forward_rates",
    "zero_to_df", "df_to_zero", "bond_price", "bond_yield", "smith_wilson", "nelson_siegel", "nss", "hull_white", "bootstrap_par",
    "nominal", "effective", "force", "from_force", "discount_rate",
]

Curve = Union[float, pd.DataFrame, pd.Series, Sequence[Tuple[float, float]], Dict[float, float], None]


# ── scalar time-value helpers ──────────────────────────────────────────────

def v(i: float, t: Union[float, Sequence[float]] = 1.0) -> Union[float, np.ndarray]:
    """Compute the discount factor vᵗ = (1+i)⁻ᵗ: the value today of 1 paid in ``t`` years at effective annual rate ``i``.

    Parameters
    ----------
    i : float
        Effective annual interest rate as a decimal (0.05 = 5 %).
    t : float or sequence of float, default 1.0
        Time in years; a sequence gives one factor per time.

    Returns
    -------
    float or ndarray
        The discount factor, or an array of them when ``t`` is a sequence.

    Examples
    --------
    >>> sc.v(0.05, [1, 2, 3])
    """
    return (1 + i) ** -np.asarray(t, dtype=float) if not np.isscalar(t) else (1 + i) ** -float(t)


def nominal(i: float, m: int = 12) -> float:
    """Convert an effective annual rate to the nominal annual rate convertible ``m`` times a year: i⁽ᵐ⁾ = m·((1+i)^(1/m) − 1).

    Parameters
    ----------
    i : float
        Effective annual rate as a decimal.
    m : int, default 12
        Compounding periods per year (12 = monthly, 4 = quarterly,
        2 = half-yearly).

    Returns
    -------
    float
        The nominal rate i⁽ᵐ⁾; i⁽ᵐ⁾ / m is the rate per period.

    Examples
    --------
    >>> sc.nominal(0.05, 12)
    """
    return m * ((1 + i) ** (1 / m) - 1)


def effective(i_m: float, m: int = 12) -> float:
    """Convert a nominal annual rate convertible ``m`` times a year to the effective annual rate: (1 + i⁽ᵐ⁾/m)^m − 1.

    Parameters
    ----------
    i_m : float
        Nominal annual rate i⁽ᵐ⁾ as a decimal (0.06 with ``m=12`` means
        0.5 % a month).
    m : int, default 12
        Compounding periods per year.

    Returns
    -------
    float
        The effective annual rate.

    Examples
    --------
    >>> sc.effective(0.06, 12)
    """
    return (1 + i_m / m) ** m - 1


def force(i: float) -> float:
    """Convert an effective annual rate to the force of interest (the continuously compounded rate): δ = ln(1 + i).

    Parameters
    ----------
    i : float
        Effective annual rate as a decimal.

    Returns
    -------
    float
        The force of interest δ.
    """
    return math.log(1 + i)


def from_force(delta: float) -> float:
    """Convert a force of interest (a continuously compounded rate) to the effective annual rate: i = e^δ − 1.

    Parameters
    ----------
    delta : float
        Force of interest δ as a decimal.

    Returns
    -------
    float
        The effective annual rate.
    """
    return math.exp(delta) - 1


def discount_rate(i: float) -> float:
    """Convert an effective annual interest rate to the annual rate of discount: d = i / (1 + i), the interest paid in advance.

    Parameters
    ----------
    i : float
        Effective annual interest rate as a decimal.

    Returns
    -------
    float
        The discount rate d (so that 1 − d = v = 1 / (1 + i)).
    """
    return i / (1 + i)


def pv(cashflows: Sequence[float], rate: Curve, times: Optional[Sequence[float]] = None) -> float:
    """Discount a stream of cash flows to today and add them up: the present value (PV), at a flat rate or on a curve.

    PV = Σ CF_t · (1 + z_t)^(−t), where z_t is the zero rate for time t.

    Parameters
    ----------
    cashflows : sequence of float
        The cash flows, in time order.
    rate : float, dict, Series, list of pairs, DataFrame or None
        A flat annual rate (``0.04``), or a curve of zero rates (spot rates,
        annual-compound) by tenor in years, in any of these shapes:

        - ``{tenor: rate}``, for example ``{1: 0.03, 5: 0.04, 10: 0.045}``;
        - a Series of rates indexed by tenor;
        - a list of ``(tenor, rate)`` pairs;
        - a DataFrame with a tenor column (named like ``tenor``,
          ``maturity``, ``term``, ``years``) and a rate column (named like
          ``rate``, ``zero_rate``, ``spot``, ``yield``).

        Rates are decimals (0.04 = 4 %). In a list of pairs or a DataFrame,
        rates are read as percentages and divided by 100 when any of them is
        above 1; a flat rate, a dict or a Series is taken as given. Between
        quoted tenors the rate is interpolated linearly; before the first and
        after the last it is held flat.
        ``None`` means a flat 4 %.
    times : sequence of float, optional
        Payment time of each cash flow, in years. Left out, the cash flows
        fall at times 1, 2, 3, ... (the first one a year from now).

    Returns
    -------
    float
        The present value.

    Examples
    --------
    >>> sc.pv([100] * 5, 0.05)
    >>> sc.pv([100, 100, 1100], {1: 0.03, 3: 0.04}, times=[1, 2, 3])
    """
    cf = np.asarray(cashflows, dtype=float)
    t = np.arange(1, cf.size + 1, dtype=float) if times is None else np.asarray(times, dtype=float)
    return float(np.sum(cf * zero_to_df(_zero_at(rate, t), t)))


def npv(rate: float, cashflows: Sequence[float], t0: bool = True) -> float:
    """Compute the net present value (NPV) of yearly cash flows at a flat rate, the first one falling today.

    NPV = Σ CF_t · (1 + rate)^(−t). With the default the first cash flow is
    at time 0 (typically the outlay); note that Excel's ``NPV`` puts the
    first one at time 1, which is ``t0=False`` here.

    Parameters
    ----------
    rate : float
        Effective rate per period as a decimal.
    cashflows : sequence of float
        The cash flows, one per period, in time order (outlays negative).
    t0 : bool, default True
        ``True``: the first cash flow is at time 0. ``False``: it is at
        time 1, one period from now.

    Returns
    -------
    float
        The net present value.

    Examples
    --------
    >>> sc.npv(0.10, [-100, 60, 60])
    """
    cf = np.asarray(cashflows, dtype=float)
    t = np.arange(0 if t0 else 1, cf.size + (0 if t0 else 1), dtype=float)
    return float(np.sum(cf * (1 + rate) ** -t))


def irr(cashflows: Sequence[float], lo: float = -0.99, hi: float = 10.0, tol: float = 1e-10) -> float:
    """Find the internal rate of return (IRR): the rate at which the net present value (NPV) of the cash flows is zero.

    Solved by bisection between ``lo`` and ``hi``, with the first cash flow
    at time 0 as in ``npv``.

    Parameters
    ----------
    cashflows : sequence of float
        The cash flows, one per period starting at time 0 (outlays
        negative). They must change sign at least once.
    lo : float, default -0.99
        Lower end of the search bracket (−99 %).
    hi : float, default 10.0
        Upper end of the search bracket (1000 %).
    tol : float, default 1e-10
        Stop when the NPV, or the width of the bracket, is below this.

    Returns
    -------
    float
        The rate per period as a decimal.

    Raises
    ------
    ValueError
        When the NPV has the same sign at ``lo`` and at ``hi``, so no root
        is bracketed.

    Examples
    --------
    >>> sc.irr([-100, 60, 60])
    """
    f_lo, f_hi = npv(lo, cashflows), npv(hi, cashflows)
    if f_lo * f_hi > 0:
        raise ValueError("IRR not bracketed: NPV has the same sign at both ends")
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid, cashflows)
        if abs(f_mid) < tol or (hi - lo) < tol:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def annuity_certain(n: float, i: float, due: bool = False, m: int = 1, increasing: bool = False) -> float:
    """Compute the present value of an annuity-certain: 1 a year for ``n`` years, paid whether or not anyone survives.

    Level annuity: a⁽ᵐ⁾_n = (1 − vⁿ) / i⁽ᵐ⁾ when paid in arrears (an
    immediate annuity) and ä⁽ᵐ⁾_n = (1 − vⁿ) / d⁽ᵐ⁾ when paid in advance (an
    annuity-due), where v = 1 / (1 + i). With ``increasing=True`` the
    payments are 1, 2, ..., n, one a year: (Ia)_n or (Iä)_n.

    Parameters
    ----------
    n : float
        Term in years.
    i : float
        Effective annual interest rate as a decimal. At ``i = 0`` the result
        is the plain sum of the payments.
    due : bool, default False
        ``False``: payments at the end of each period (immediate annuity).
        ``True``: payments at the start of each period (annuity-due).
    m : int, default 1
        Payments per year, each of 1/m (12 = monthly). Not used when
        ``increasing=True``, which is always yearly.
    increasing : bool, default False
        ``True`` for the increasing annuity paying 1, 2, ..., n.

    Returns
    -------
    float
        The annuity factor: multiply by the yearly amount for a present
        value.

    Examples
    --------
    >>> sc.annuity_certain(10, 0.05)                  # a_10 at 5 %
    >>> sc.annuity_certain(10, 0.05, due=True, m=12)  # monthly in advance
    """
    if i == 0:
        return n * (n + 1) / 2 if increasing else float(n)
    vv = 1 / (1 + i)
    if increasing:
        a_due = (1 - vv ** n) / (i / (1 + i))
        ia = (a_due - n * vv ** n) / i  # (Ia)_n immediate
        return ia * (1 + i) if due else ia
    i_m = m * ((1 + i) ** (1 / m) - 1)
    d_m = m * (1 - vv ** (1 / m))
    return (1 - vv ** n) / (d_m if due else i_m)


def accumulation(n: float, i: float, due: bool = False) -> float:
    """Compute the accumulated value at time ``n`` of 1 paid every year for ``n`` years: s_n (in arrears) or s̈_n (in advance).

    It is the annuity-certain carried forward with interest:
    s_n = a_n · (1 + i)ⁿ.

    Parameters
    ----------
    n : float
        Term in years.
    i : float
        Effective annual interest rate as a decimal.
    due : bool, default False
        ``False``: payments at the end of each year (s_n). ``True``:
        payments at the start of each year (s̈_n).

    Returns
    -------
    float
        The accumulation factor.

    Examples
    --------
    >>> sc.accumulation(10, 0.05)
    """
    return annuity_certain(n, i, due) * (1 + i) ** n


def duration(cashflows: Sequence[float], rate: float, times: Optional[Sequence[float]] = None, modified: bool = False) -> float:
    """Compute the duration of a stream of cash flows at a flat rate: the average time to payment, weighted by present value.

    Macaulay duration = Σ t·CF_t·vᵗ / Σ CF_t·vᵗ, in years. Modified duration
    = Macaulay / (1 + rate): the proportionate fall in present value for a
    small rise in the rate.

    Parameters
    ----------
    cashflows : sequence of float
        The cash flows, in time order.
    rate : float
        Effective annual rate as a decimal.
    times : sequence of float, optional
        Payment time of each cash flow in years (default 1, 2, 3, ...).
    modified : bool, default False
        ``False`` returns the Macaulay duration; ``True`` the modified
        duration.

    Returns
    -------
    float
        The duration in years.

    Examples
    --------
    >>> sc.duration([5] * 9 + [105], 0.05)
    """
    cf = np.asarray(cashflows, dtype=float)
    t = np.arange(1, cf.size + 1, dtype=float) if times is None else np.asarray(times, dtype=float)
    disc = (1 + rate) ** -t
    p = np.sum(cf * disc)
    mac = float(np.sum(t * cf * disc) / p)
    return mac / (1 + rate) if modified else mac


def convexity(cashflows: Sequence[float], rate: float, times: Optional[Sequence[float]] = None) -> float:
    """Compute the convexity of a stream of cash flows at a flat rate: how fast its duration changes as the rate moves.

    Convexity = Σ t(t+1)·CF_t·vᵗ⁺² / P, where P is the present value: the
    second derivative of P with respect to the rate, divided by P. With
    modified duration D, a rate change Δ moves P by about
    −D·Δ + ½·convexity·Δ².

    Parameters
    ----------
    cashflows : sequence of float
        The cash flows, in time order.
    rate : float
        Effective annual rate as a decimal.
    times : sequence of float, optional
        Payment time of each cash flow in years (default 1, 2, 3, ...).

    Returns
    -------
    float
        The convexity, in years squared.

    Examples
    --------
    >>> sc.convexity([5] * 9 + [105], 0.05)
    """
    cf = np.asarray(cashflows, dtype=float)
    t = np.arange(1, cf.size + 1, dtype=float) if times is None else np.asarray(times, dtype=float)
    p = np.sum(cf * (1 + rate) ** -t)
    return float(np.sum(t * (t + 1) * cf * (1 + rate) ** -(t + 2)) / p)


def bond_price(face: float, coupon: float, n: int, yield_: float, m: int = 1, redemption: Optional[float] = None) -> float:
    """Price a fixed-coupon bond at a given yield: the present value of its coupons and its redemption amount.

    Price = C·a_N + R·v^N at the rate j = ``yield_`` / m per coupon period,
    where C = face × coupon / m is one coupon, N = n × m the number of
    coupons and R the redemption amount. The price is for a coupon date
    (no accrued interest).

    Parameters
    ----------
    face : float
        Face (nominal) value.
    coupon : float
        Annual coupon rate as a decimal of face (0.05 = 5 % a year).
    n : int
        Term to maturity in years.
    yield_ : float
        Nominal annual yield to maturity, compounded ``m`` times a year, as
        a decimal.
    m : int, default 1
        Coupons per year (2 = half-yearly).
    redemption : float, optional
        Amount repaid at maturity. Left out, the face value.

    Returns
    -------
    float
        The price, in the units of ``face``.

    Examples
    --------
    >>> sc.bond_price(100, 0.05, 10, 0.06, m=2)
    """
    C = face * coupon / m
    j = yield_ / m
    N = n * m
    R = face if redemption is None else redemption
    return C * (1 - (1 + j) ** -N) / j + R * (1 + j) ** -N if j else C * N + R


def bond_yield(price: float, face: float, coupon: float, n: int, m: int = 1, redemption: Optional[float] = None) -> float:
    """Find the yield to maturity of a fixed-coupon bond from its price: the yield at which ``bond_price`` returns that price.

    Solved by bisection between −50 % and 500 %; a yield outside that range
    comes back as the nearer end of it.

    Parameters
    ----------
    price : float
        The bond's price at a coupon date (no accrued interest), in the
        units of ``face``.
    face : float
        Face (nominal) value.
    coupon : float
        Annual coupon rate as a decimal of face.
    n : int
        Term to maturity in years.
    m : int, default 1
        Coupons per year (2 = half-yearly).
    redemption : float, optional
        Amount repaid at maturity. Left out, the face value.

    Returns
    -------
    float
        The nominal annual yield, compounded ``m`` times a year, as a
        decimal.

    Examples
    --------
    >>> sc.bond_yield(95, 100, 0.05, 10)
    """
    lo, hi = -0.5, 5.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if bond_price(face, coupon, n, mid, m, redemption) > price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ── curves ──────────────────────────────────────────────────────────────────

def _points(curve: Curve, df: Optional[pd.DataFrame] = None) -> Tuple[np.ndarray, np.ndarray, str]:
    if curve is None and df is None:
        return np.array([1.0]), np.array([0.04]), "flat 4 %"
    if isinstance(curve, (int, float)):
        return np.array([1.0]), np.array([float(curve)]), f"flat {curve * 100:g} %"
    if isinstance(curve, dict):
        t = np.array(sorted(curve), dtype=float)
        return t, np.array([curve[k] for k in sorted(curve)], dtype=float), f"{t.size} quoted tenors"
    if isinstance(curve, pd.Series):
        s = curve.sort_index()
        return s.index.to_numpy(dtype=float), s.to_numpy(dtype=float), f"{len(s)} quoted tenors"
    if isinstance(curve, pd.DataFrame) or df is not None:
        d = curve if isinstance(curve, pd.DataFrame) else df
        tc = infer(d, "tenor")
        rc = infer(d, "rate", exclude=[tc])
        g = pd.DataFrame({"t": pd.to_numeric(d[tc], errors="coerce"), "r": pd.to_numeric(d[rc], errors="coerce")}).dropna().groupby("t")["r"].mean()
        r = g.to_numpy(dtype=float)
        if r.max() > 1:
            r = r / 100
        return g.index.to_numpy(dtype=float), r, f"`{rc}` by `{tc}`"
    pts = sorted((float(a), float(b)) for a, b in curve)  # type: ignore[union-attr]
    t = np.array([p[0] for p in pts])
    r = np.array([p[1] for p in pts])
    if r.max() > 1:
        r = r / 100
    return t, r, f"{t.size} quoted tenors"


def _zero_at(curve: Curve, t: np.ndarray) -> np.ndarray:
    tt, rr, _ = _points(curve)
    if tt.size == 1:
        return np.full_like(t, rr[0], dtype=float)
    return np.interp(t, tt, rr)  # linear between, flat beyond (numpy clamps)


def zero_to_df(z: Union[float, np.ndarray], t: Union[float, np.ndarray]) -> np.ndarray:
    """Convert a zero rate (spot rate, annual-compound) to a discount factor: (1+z)⁻ᵗ.

    Parameters
    ----------
    z : float or array
        Zero rate(s) as decimals.
    t : float or array
        Tenor(s) in years, one per rate (or one for all).

    Returns
    -------
    ndarray
        The discount factor(s): the value today of 1 paid at time ``t``.

    Examples
    --------
    >>> sc.zero_to_df(0.05, [1, 2, 3])
    """
    return (1 + np.asarray(z, dtype=float)) ** -np.asarray(t, dtype=float)


def df_to_zero(p: Union[float, np.ndarray], t: Union[float, np.ndarray]) -> np.ndarray:
    """Convert a discount factor to the zero rate (spot rate, annual-compound) it implies: p^(−1/t) − 1.

    Parameters
    ----------
    p : float or array
        Discount factor(s): the value today of 1 paid at time ``t``.
    t : float or array
        Tenor(s) in years, one per factor (or one for all).

    Returns
    -------
    ndarray
        The zero rate(s) as decimals.

    Examples
    --------
    >>> sc.df_to_zero(0.9, 2)
    """
    return np.asarray(p, dtype=float) ** (-1 / np.asarray(t, dtype=float)) - 1


@tool
def discount_curve(curve: Curve = None, df: Optional[pd.DataFrame] = None, *, max_tenor: Optional[int] = None) -> Table:
    """Build a discount-curve table from a flat rate or a few quoted zero rates: one row per whole year with the zero rate, discount factor, forward rate and annuity value.

    The quoted rates are interpolated linearly to every whole tenor and held
    flat beyond the last quote (``smith_wilson`` extrapolates to an ultimate
    forward rate instead). Then v_t = (1 + z_t)^(−t), the one-year forward
    rate is f(t−1, t) = v_{t−1} / v_t − 1, and a_n = Σ v_t is the value of 1
    a year in arrears for n years.

    Parameters
    ----------
    curve : float, dict, Series, list of pairs, DataFrame or None
        A flat annual rate (``0.04``), or a curve of zero rates (spot rates,
        annual-compound) by tenor in years, in any of these shapes:

        - ``{tenor: rate}``, for example ``{1: 0.03, 5: 0.04, 10: 0.045}``;
        - a Series of rates indexed by tenor;
        - a list of ``(tenor, rate)`` pairs;
        - a DataFrame with a tenor column (named like ``tenor``,
          ``maturity``, ``term``, ``years``) and a rate column (named like
          ``rate``, ``zero_rate``, ``spot``, ``yield``).

        Rates are decimals (0.04 = 4 %). In a list of pairs or a DataFrame,
        rates are read as percentages and divided by 100 when any of them is
        above 1; a flat rate, a dict or a Series is taken as given. Between
        quoted tenors the rate is interpolated linearly; before the first and
        after the last it is held flat.
        ``None`` (with no ``df``) means a flat 4 %.
    df : DataFrame, optional
        The quotes as a DataFrame with tenor and rate columns, as an
        alternative to passing it as ``curve``.
    max_tenor : int, optional
        Last tenor of the table, in years. Left out: 30, or the last quoted
        tenor when that is later.

    Returns
    -------
    Table
        One row per tenor 1, 2, ..., ``max_tenor`` with columns ``tenor``,
        ``zero rate`` (annual-compound), ``discount factor``, ``1y forward``
        (the rate for the year ending at that tenor) and
        ``annuity-certain a_n``. The basis line says which quotes were used.

    Examples
    --------
    >>> sc.discount_curve(0.05, max_tenor=10)
    >>> sc.discount_curve({1: 0.03, 5: 0.04, 10: 0.045}, max_tenor=12)
    """
    t, r, label = _points(curve, df)
    notes = []
    if t.size == 1 and (curve is None or isinstance(curve, (int, float))):
        notes.append(f"Flat {r[0] * 100:g} % curve: every tenor discounts at the same rate.")
    mt = max_tenor or int(max(30, np.round(t).max()))
    tenors = np.arange(1, mt + 1, dtype=float)
    z = _zero_at(curve if curve is not None else (df if df is not None else r[0]), tenors) if df is None else np.interp(tenors, t, r)
    if t.size == 1:
        z = np.full(mt, r[0])
    dfs = (1 + z) ** -tenors
    prev = np.concatenate([[1.0], dfs[:-1]])
    fwd = prev / dfs - 1
    ann = np.cumsum(dfs)
    out = pd.DataFrame({"tenor": tenors.astype(int), "zero rate": z, "discount factor": dfs, "1y forward": fwd, "annuity-certain a_n": ann})
    notes.append("Zero rates are annual-compound; linear interpolation between quoted tenors and flat extrapolation beyond the last one (use scelo.smith_wilson for a UFR extrapolation). v_t = (1+z_t)^−t; f(t−1,t) = v_{t−1}/v_t − 1; a_n = Σ v_t.")
    return Table(out, title=f"Discount curve · {label} · to {mt}y", basis=label, stage="hard", notes=notes)


def forward_rates(zeros: Union[pd.Series, Sequence[float]], tenors: Optional[Sequence[float]] = None) -> pd.Series:
    """Derive the forward rates implied by a set of zero rates: the rate for each period between two consecutive tenors.

    With discount factors P_t = (1 + z_t)^(−t), the forward rate from the
    previous tenor s to t is (P_s / P_t)^(1/(t−s)) − 1, annual-compound. The
    first one runs from time 0, so it equals the first zero rate.

    Parameters
    ----------
    zeros : Series or sequence of float
        Zero rates (spot rates, annual-compound) as decimals, in tenor
        order.
    tenors : sequence of float, optional
        The tenor of each rate, in years. Left out: 1, 2, 3, ...

    Returns
    -------
    Series
        Named ``forward``, indexed by tenor: the forward rate for the period
        ending at that tenor.

    Examples
    --------
    >>> sc.forward_rates([0.03, 0.035, 0.04])
    """
    z = np.asarray(pd.Series(zeros, dtype=float))
    t = np.asarray(tenors, dtype=float) if tenors is not None else np.arange(1, z.size + 1, dtype=float)
    p = (1 + z) ** -t
    prev = np.concatenate([[1.0], p[:-1]])
    tprev = np.concatenate([[0.0], t[:-1]])
    f = (prev / p) ** (1 / (t - tprev)) - 1
    return pd.Series(f, index=t, name="forward")


def bootstrap_par(par: Union[pd.Series, Sequence[float]], tenors: Optional[Sequence[int]] = None) -> pd.Series:
    """Bootstrap zero rates from par rates: turn the coupon rates of bonds priced at par (or swap rates) into spot rates, one maturity at a time.

    A par rate c_k is the annual coupon at which a k-year bond is worth its
    face value, so 1 = c_k · Σ_{j≤k} P_j + P_k; solving year by year gives
    the discount factors P_k, and the zero rate is P_k^(−1/k) − 1.

    Parameters
    ----------
    par : Series or sequence of float
        Par rates as decimals for maturities 1, 2, ..., n years, annual
        coupons, in that order. Every yearly maturity must be present:
        interpolate missing ones first.
    tenors : sequence of int, optional
        The maturities, which must be 1, 2, ..., n (the default).

    Returns
    -------
    Series
        Named ``zero``, indexed by tenor: the annual-compound zero rates.

    Examples
    --------
    >>> sc.bootstrap_par([0.03, 0.035, 0.04])
    """
    c = np.asarray(pd.Series(par, dtype=float))
    t = np.arange(1, c.size + 1) if tenors is None else np.asarray(tenors, dtype=int)
    dfs = []
    for k in range(c.size):
        ann = sum(dfs)
        d = (1 - c[k] * ann) / (1 + c[k])
        dfs.append(d)
    dfs = np.asarray(dfs)
    return pd.Series(dfs ** (-1 / t) - 1, index=t, name="zero")


# ── Smith–Wilson (EIOPA) ──────────────────────────────────────────────────

def _wilson(t: np.ndarray, u: np.ndarray, alpha: float, omega: float) -> np.ndarray:
    t = t[:, None]
    u = u[None, :]
    mn = np.minimum(t, u)
    mx = np.maximum(t, u)
    return np.exp(-omega * (t + u)) * (alpha * mn - 0.5 * np.exp(-alpha * mx) * (np.exp(alpha * mn) - np.exp(-alpha * mn)))


@tool
def smith_wilson(tenors: Sequence[float], rates: Sequence[float], *, ufr: float = 0.042, alpha: float = 0.1, max_tenor: int = 60,
                 zero_input: bool = True, compounding: str = "annual") -> Table:
    """Extend a yield curve beyond its last quoted tenor with the Smith-Wilson method, converging to an ultimate forward rate (UFR).

    This is the method EIOPA (the European Insurance and Occupational
    Pensions Authority) prescribes for Solvency II risk-free curves. The
    curve reproduces every observed rate exactly; past the last one its
    forward rate moves toward the UFR at a speed set by ``alpha``.
    P(t) = e^(−ωt) + Σ ζ_j W(t, u_j), with ω = ln(1 + UFR) and W the Wilson
    kernel.

    Parameters
    ----------
    tenors : sequence of float
        Maturities of the observed rates, in years (whole years when
        ``zero_input=False``).
    rates : sequence of float
        The observed rates, annual-compound, as decimals, one per tenor.
        They are read as percentages and divided by 100 when any is above 1.
    ufr : float, default 0.042
        Ultimate forward rate, annual-compound, as a decimal (4.2 %).
    alpha : float, default 0.1
        Convergence speed: the larger it is, the sooner the forward rate
        reaches the UFR. EIOPA uses a floor of 0.05.
    max_tenor : int, default 60
        Last tenor of the table, in years.
    zero_input : bool, default True
        What ``rates`` are. ``True``: zero-coupon (spot) rates. ``False``:
        par rates, the coupons of annual-coupon bonds priced at par (swap
        rates).
    compounding : str, default "annual"
        Reserved. Rates are always annual-compound; the value has no effect.

    Returns
    -------
    Table
        One row per tenor 1, 2, ..., ``max_tenor`` with columns ``tenor``,
        ``zero rate``, ``discount factor`` and ``1y forward`` (the rate for
        the year ending at that tenor). The notes give the formula and the
        last observed tenor.

    Examples
    --------
    >>> sc.smith_wilson([1, 2, 5, 10, 30], [0.032, 0.0325, 0.034, 0.035, 0.0344])
    """
    u = np.asarray(tenors, dtype=float)
    r = np.asarray(rates, dtype=float)
    if r.max() > 1:
        r = r / 100
    omega = math.log(1 + ufr)
    if zero_input:
        p_obs = (1 + r) ** -u
        C = np.eye(u.size)
        cf_times = u
    else:  # par (coupon) bonds paying annually
        n = int(np.round(u.max()))
        cf_times = np.arange(1, n + 1, dtype=float)
        C = np.zeros((u.size, n))
        for k, (mat, cpn) in enumerate(zip(u, r)):
            m = int(round(mat))
            C[k, :m] = cpn
            C[k, m - 1] += 1
        p_obs = np.ones(u.size)
    mu = np.exp(-omega * cf_times)
    W = _wilson(cf_times, cf_times, alpha, omega)
    A = C @ W @ C.T
    zeta = np.linalg.solve(A, p_obs - C @ mu)
    t = np.arange(1, max_tenor + 1, dtype=float)
    p = np.exp(-omega * t) + _wilson(t, cf_times, alpha, omega) @ (C.T @ zeta)
    z = p ** (-1 / t) - 1
    prev = np.concatenate([[1.0], p[:-1]])
    fwd = prev / p - 1
    out = pd.DataFrame({"tenor": t.astype(int), "zero rate": z, "discount factor": p, "1y forward": fwd})
    return Table(out, title=f"Smith–Wilson · UFR {ufr:.2%} · α {alpha:g} · to {max_tenor}y", basis=f"{u.size} {'zero' if zero_input else 'par'} rates · UFR {ufr:.2%} · α {alpha:g}", stage="hard", notes=[
        "P(t) = e^{−ωt} + Σ ζ_j W(t, u_j) with the Wilson kernel W(t,u) = e^{−ω(t+u)}(α·min(t,u) − ½e^{−α·max(t,u)}(e^{α·min} − e^{−α·min})); fits the observed prices exactly and converges to the UFR forward.",
        f"Last observed tenor {u.max():g}y; convergence speed α = {alpha:g} (EIOPA floor 0.05).",
    ])


# ── Nelson–Siegel / Svensson ─────────────────────────────────────────────

def _ns_design(t: np.ndarray, lam: float) -> np.ndarray:
    x = t * lam
    f1 = (1 - np.exp(-x)) / x
    f2 = f1 - np.exp(-x)
    return np.column_stack([np.ones_like(t), f1, f2])


def _nss_design(t: np.ndarray, l1: float, l2: float) -> np.ndarray:
    x1, x2 = t * l1, t * l2
    f1 = (1 - np.exp(-x1)) / x1
    f2 = f1 - np.exp(-x1)
    f3 = (1 - np.exp(-x2)) / x2 - np.exp(-x2)
    return np.column_stack([np.ones_like(t), f1, f2, f3])


@tool
def nelson_siegel(tenors: Sequence[float], rates: Sequence[float], *, lam: Optional[float] = None, max_tenor: int = 60) -> Table:
    """Fit a Nelson-Siegel curve to quoted zero rates: a smooth yield curve described by a level, a slope and a curvature.

    z(t) = β₀ + β₁·(1−e^{−λt})/(λt) + β₂·((1−e^{−λt})/(λt) − e^{−λt}).
    β₀ is the long-term level, β₁ the slope (short rate minus long rate),
    β₂ the hump, and λ sets where the hump sits. For each λ the β are found
    by least squares; λ itself is searched over 60 values from 0.05 to 2
    unless you fix it. Unlike ``smith_wilson``, the curve smooths the quotes
    rather than passing through each one.

    Parameters
    ----------
    tenors : sequence of float
        Maturities of the quoted rates, in years.
    rates : sequence of float
        Quoted zero rates, annual-compound, as decimals, one per tenor. They
        are read as percentages and divided by 100 when any is above 1.
    lam : float, optional
        The decay λ. Left out (or 0), it is found by the grid search.
    max_tenor : int, default 60
        Last tenor of the table, in years.

    Returns
    -------
    Table
        One row per tenor 1, 2, ..., ``max_tenor`` with columns ``tenor``,
        ``zero rate`` (fitted) and ``discount factor``. The notes give the
        level, slope, curvature and the root mean squared error (RMSE) of
        the fit; ``attrs["beta"]`` holds (β₀, β₁, β₂) and ``attrs["lam"]``
        the λ used.

    Examples
    --------
    >>> sc.nelson_siegel([1, 2, 3, 5, 7, 10, 20, 30], [2, 2.3, 2.5, 2.8, 3, 3.2, 3.5, 3.6])
    """
    t = np.asarray(tenors, dtype=float)
    r = np.asarray(rates, dtype=float)
    if r.max() > 1:
        r = r / 100
    best = None
    grid = [lam] if lam else np.linspace(0.05, 2.0, 60)
    for L in grid:
        X = _ns_design(t, L)
        beta, res, *_ = np.linalg.lstsq(X, r, rcond=None)
        sse = float(np.sum((X @ beta - r) ** 2))
        if best is None or sse < best[0]:
            best = (sse, L, beta)
    sse, L, beta = best
    tt = np.arange(1, max_tenor + 1, dtype=float)
    z = _ns_design(tt, L) @ beta
    out = pd.DataFrame({"tenor": tt.astype(int), "zero rate": z, "discount factor": (1 + z) ** -tt})
    tbl = Table(out, title=f"Nelson–Siegel · λ {L:.3f}", basis=f"β = ({beta[0]:.4f}, {beta[1]:.4f}, {beta[2]:.4f}) · λ {L:.3f}", stage="hard", notes=[
        f"Level β₀ {beta[0]:.4%}, slope β₁ {beta[1]:.4%}, curvature β₂ {beta[2]:.4%}; RMSE {math.sqrt(sse / t.size):.2e} over {t.size} quotes.",
    ])
    tbl.attrs["beta"] = beta
    tbl.attrs["lam"] = L
    return tbl


@tool
def nss(tenors: Sequence[float], rates: Sequence[float], *, lam1: Optional[float] = None, lam2: Optional[float] = None, max_tenor: int = 60) -> Table:
    """Fit a Nelson-Siegel-Svensson (NSS) curve to quoted zero rates: Nelson-Siegel with a second hump, for curves one hump cannot follow.

    z(t) = β₀ + β₁·g(λ₁t) + β₂·(g(λ₁t) − e^{−λ₁t}) + β₃·(g(λ₂t) − e^{−λ₂t}),
    with g(x) = (1 − e^{−x}) / x. For each pair (λ₁, λ₂) the four β are found
    by least squares; the pair is searched on a 25 × 25 grid (λ₁ from 0.05
    to 1.5, λ₂ from 0.05 to 3) unless you fix either.

    Parameters
    ----------
    tenors : sequence of float
        Maturities of the quoted rates, in years (at least four are needed
        to pin down four β).
    rates : sequence of float
        Quoted zero rates, annual-compound, as decimals, one per tenor. They
        are read as percentages and divided by 100 when any is above 1.
    lam1 : float, optional
        The first decay λ₁. Left out (or 0), it is searched.
    lam2 : float, optional
        The second decay λ₂. Left out (or 0), it is searched. It must
        differ from ``lam1``.
    max_tenor : int, default 60
        Last tenor of the table, in years.

    Returns
    -------
    Table
        One row per tenor 1, 2, ..., ``max_tenor`` with columns ``tenor``,
        ``zero rate`` (fitted) and ``discount factor``. The note gives the
        root mean squared error (RMSE) of the fit; ``attrs["beta"]`` holds
        (β₀, β₁, β₂, β₃) and ``attrs["lam"]`` the pair (λ₁, λ₂).

    Examples
    --------
    >>> sc.nss([1, 2, 3, 5, 7, 10, 20, 30], [2, 2.3, 2.5, 2.8, 3, 3.2, 3.5, 3.6])
    """
    t = np.asarray(tenors, dtype=float)
    r = np.asarray(rates, dtype=float)
    if r.max() > 1:
        r = r / 100
    g1 = [lam1] if lam1 else np.linspace(0.05, 1.5, 25)
    g2 = [lam2] if lam2 else np.linspace(0.05, 3.0, 25)
    best = None
    for L1 in g1:
        for L2 in g2:
            if abs(L1 - L2) < 1e-6:
                continue
            X = _nss_design(t, L1, L2)
            beta, *_ = np.linalg.lstsq(X, r, rcond=None)
            sse = float(np.sum((X @ beta - r) ** 2))
            if best is None or sse < best[0]:
                best = (sse, L1, L2, beta)
    sse, L1, L2, beta = best
    tt = np.arange(1, max_tenor + 1, dtype=float)
    z = _nss_design(tt, L1, L2) @ beta
    out = pd.DataFrame({"tenor": tt.astype(int), "zero rate": z, "discount factor": (1 + z) ** -tt})
    tbl = Table(out, title=f"Nelson–Siegel–Svensson · λ₁ {L1:.3f} · λ₂ {L2:.3f}", basis=f"β = ({', '.join(f'{b:.4f}' for b in beta)})", stage="hard",
                notes=[f"RMSE {math.sqrt(sse / t.size):.2e} over {t.size} quotes."])
    tbl.attrs["beta"] = beta
    tbl.attrs["lam"] = (L1, L2)
    return tbl


# ── Hull–White short rate ─────────────────────────────────────────────────

def _hold_last(x: np.ndarray, n: int) -> np.ndarray:
    """The first ``n`` values of ``x``; a shorter ``x`` is carried on at its last value."""
    if x.size == 0:
        raise ValueError("theta must hold at least one value")
    return x[:n] if x.size >= n else np.concatenate([x, np.full(n - x.size, x[-1])])


@tool
def hull_white(r0: float = 0.04, *, a: float = 0.1, sigma: float = 0.01, theta: Union[float, Sequence[float], None] = None,
               horizon: int = 30, steps_per_year: int = 12, n_paths: int = 1000, seed: Optional[int] = 42) -> Table:
    """Simulate paths of the short interest rate under the one-factor Hull-White model (Vasicek when θ is constant).

    The short rate follows dr = (θ(t) − a·r)dt + σ dW: it is pulled toward
    the level θ / a at speed ``a`` and shaken by normal shocks of volatility
    σ. Paths are stepped by the Euler scheme, ``steps_per_year`` steps a
    year (monthly by default). Averaging exp(−∫r dt) over the paths gives the
    model's price of a zero-coupon bond at each date.

    Parameters
    ----------
    r0 : float, default 0.04
        The short rate today, as a decimal.
    a : float, default 0.1
        Mean-reversion speed per year.
    sigma : float, default 0.01
        Volatility of the short rate per year (0.01 = 1 percentage point).
    theta : float or sequence of float, optional
        The drift level θ. Left out: a × r0, so the rate reverts to ``r0``.
        A number: that θ throughout (the rate reverts to θ / a). A sequence:
        one θ per year; when there are fewer than ``horizon`` values the
        last one is kept for the remaining years.
    horizon : int, default 30
        Years to simulate.
    steps_per_year : int, default 12
        Time steps per year (12 = monthly).
    n_paths : int, default 1000
        Number of simulated paths.
    seed : int or None, default 42
        Seed of the random generator, so the same call gives the same
        paths; ``None`` gives a different draw each time.

    Returns
    -------
    Table
        One row per time step with columns ``t`` (time in years), ``mean``,
        ``p5`` and ``p95`` (the mean and the 5th and 95th percentiles of the
        short rate across paths) and ``mean df`` (the mean discount factor
        to that time: the Monte Carlo zero-coupon price). ``attrs["paths"]``
        holds every simulated rate as an array of steps × paths.

    Examples
    --------
    >>> hw = sc.hull_white(0.04, a=0.1, sigma=0.01, horizon=10, n_paths=500)
    """
    rng = np.random.default_rng(seed)
    n = horizon * steps_per_year
    dt = 1 / steps_per_year
    th = np.full(n, a * r0) if theta is None else (np.full(n, float(theta)) if np.isscalar(theta) else _hold_last(np.repeat(np.asarray(theta, dtype=float), steps_per_year), n))
    r = np.full(n_paths, r0, dtype=float)
    rates = np.empty((n, n_paths))
    for k in range(n):
        r = r + (th[k] - a * r) * dt + sigma * math.sqrt(dt) * rng.standard_normal(n_paths)
        rates[k] = r
    integ = np.cumsum(rates, axis=0) * dt
    dfs = np.exp(-integ)
    t = (np.arange(1, n + 1) / steps_per_year)
    out = pd.DataFrame({"t": t, "mean": rates.mean(axis=1), "p5": np.quantile(rates, 0.05, axis=1), "p95": np.quantile(rates, 0.95, axis=1),
                        "mean df": dfs.mean(axis=1)})
    tbl = Table(out, title=f"Hull–White short rate · {n_paths:,} paths · {horizon}y", basis=f"r0 {r0:.2%} · a {a:g} · σ {sigma:g}", stage="hard", notes=[
        "Euler discretisation of dr = (θ − a·r)dt + σ dW; mean df = E[exp(−∫r)] is the model's zero-coupon price (Monte Carlo).",
    ])
    tbl.attrs["paths"] = rates
    return tbl
