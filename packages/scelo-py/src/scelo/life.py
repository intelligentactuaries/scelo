"""Life: mortality bases, life tables, commutation functions, factors, premiums.

The table generators follow packages/scelo-core/src/actuarialTables.ts
line for line (the IDE's "build a life table at 4 %" chat command), so a
table built here is the table the IDE builds. Beyond those: Whittaker–
Henderson graduation, Lee–Carter (fitted by singular value decomposition,
SVD, with a random-walk-with-drift forecast), Kaplan–Meier, policy-year
exposure, and a numpy port of lifelib's BasicTerm_ME monthly projection
with Scelo's illustrative assumptions, on which the Solvency II solvency
capital requirement (SCR) and the IFRS 17 contractual service margin (CSM)
are computed.

qx is the probability of dying within the year at age x.

A mortality basis is any of:
  * a DataFrame with age + qx (or age + lx, or age + deaths + exposure),
  * a Series of qx indexed by age,
  * ``dict(A=…, B=…, c=…)`` or the string ``"makeham"`` (Scelo's illustrative
    Gompertz–Makeham, always labelled as illustrative).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from ._alias import infer
from ._audit import tool
from ._table import Table

__all__ = [
    "ILLUSTRATIVE_MAKEHAM", "makeham", "gompertz", "qx", "life_table", "commutation", "factors", "annuity", "assurance",
    "premium", "ae", "model_points", "graduate", "lee_carter", "kaplan_meier", "exposure", "survival", "life_expectancy",
    "close_table", "basicterm", "BasicTermAssumptions", "Basis", "mx_to_qx", "qx_to_mx", "epv", "ae_test", "scr_life", "csm",
    "SII_LIFE_SHOCKS",
]

ILLUSTRATIVE_MAKEHAM = {"A": 0.00022, "B": 2.7e-6, "c": 1.124}
"""The Gompertz-Makeham parameters A, B and c that every life function uses when it is given no mortality basis.

They are ILLUSTRATIVE, not a published standard table, and every table built on them says so in its notes.
The force of mortality at age x is A + B·c^x (see :func:`makeham`).
"""

Basis = Union[str, Dict[str, float], pd.DataFrame, pd.Series, "QxTable", None]
"""What the life functions accept as a mortality basis.

``None`` or ``"makeham"`` (Scelo's illustrative Gompertz-Makeham law), ``"gompertz"``, a dict of
Gompertz-Makeham parameters (``A``, ``B``, ``c``, ``multiplier``), a DataFrame with an age column and a qx
column (or lx, or deaths and exposure), a Series of qx indexed by age, or a ``QxTable`` from :func:`qx`.
qx is the probability of dying within the year at age x.
"""


# ── mortality laws ──────────────────────────────────────────────────────────

def makeham(ages: Sequence[float], A: float = ILLUSTRATIVE_MAKEHAM["A"], B: float = ILLUSTRATIVE_MAKEHAM["B"],
            c: float = ILLUSTRATIVE_MAKEHAM["c"], multiplier: float = 1.0) -> pd.Series:
    """Compute Gompertz-Makeham mortality rates qx (the probability of dying within the year at age x) for the ages given.

    The force of mortality is mu(x) = A + B·c^x. Integrated over the year of age it gives
    qx = 1 − exp(−(A + B·c^x·(c − 1)/ln c)·multiplier), kept within 0 and 1. With the default
    parameters this is Scelo's ILLUSTRATIVE basis (``ILLUSTRATIVE_MAKEHAM``), not a published
    standard table.

    Parameters
    ----------
    ages : sequence of numbers
        The ages x to compute a rate for, for example ``range(20, 111)``. Whole or fractional.
    A : float, default 0.00022
        The part of the force of mortality that does not depend on age (accidents and the like).
    B : float, default 2.7e-06
        The level of the part that grows with age.
    c : float, default 1.124
        The factor by which the age-dependent part grows each year of age (above 1 for mortality
        that rises with age; 1 itself is not allowed).
    multiplier : float, default 1.0
        Scales the integrated force of mortality: 1.0 leaves the law as it is, 1.2 makes mortality
        about 20 % heavier, 0.8 about 20 % lighter.

    Returns
    -------
    pandas.Series
        qx, named ``qx``, indexed by age (the index is named ``age``).

    Examples
    --------
    >>> sc.makeham([60, 61]).round(5).tolist()
    [0.0034, 0.00379]
    """
    x = np.asarray(ages, dtype=float)
    integral = A + (B * c ** x * (c - 1)) / math.log(c)
    q = 1 - np.exp(-integral * multiplier)
    return pd.Series(np.clip(q, 0, 1), index=pd.Index(x.astype(int) if np.all(x == np.round(x)) else x, name="age"), name="qx")


def gompertz(ages: Sequence[float], B: float = ILLUSTRATIVE_MAKEHAM["B"], c: float = ILLUSTRATIVE_MAKEHAM["c"]) -> pd.Series:
    """Compute Gompertz mortality rates qx (the probability of dying within the year at age x) for the ages given.

    Gompertz is the Gompertz-Makeham law with no age-independent part (A = 0): the force of
    mortality is mu(x) = B·c^x and qx = 1 − exp(−B·c^x·(c − 1)/ln c). See :func:`makeham`.

    Parameters
    ----------
    ages : sequence of numbers
        The ages x to compute a rate for.
    B : float, default 2.7e-06
        The level of the force of mortality.
    c : float, default 1.124
        The factor by which the force of mortality grows each year of age.

    Returns
    -------
    pandas.Series
        qx, named ``qx``, indexed by age.
    """
    return makeham(ages, 0.0, B, c)


# ── basis → qx by age ───────────────────────────────────────────────────────

@dataclass
class QxTable:
    """A resolved mortality basis: one annual qx (the probability of dying within the year) per age, with where it came from.

    :func:`qx` returns one, and every life function accepts one wherever it takes a ``basis``.

    Attributes
    ----------
    ages : numpy.ndarray
        Consecutive whole ages.
    qx : numpy.ndarray
        qx at each of those ages.
    label : str
        What the basis is, as used in table titles, for example ``Gompertz–Makeham (illustrative)``.
    notes : list of str
        What was done to read it: the illustrative-basis warning, percentages divided by 100,
        ages interpolated, crude rates flagged.

    ``series()`` gives qx as a pandas Series indexed by age.
    """

    ages: np.ndarray
    qx: np.ndarray
    label: str
    notes: List[str]

    def series(self) -> pd.Series:
        return pd.Series(self.qx, index=pd.Index(self.ages, name="age"), name="qx")


def _fill_gaps(by_age: Dict[int, float]) -> Tuple[np.ndarray, np.ndarray, int]:
    ks = sorted(by_age)
    lo, hi = ks[0], ks[-1]
    ages = np.arange(lo, hi + 1)
    known_x = np.array(ks, dtype=float)
    known_v = np.array([by_age[k] for k in ks], dtype=float)
    vals = np.interp(ages, known_x, known_v)
    filled = int(len(ages) - len(ks))
    return ages, vals, filled


def qx(basis: Basis = None, df: Optional[pd.DataFrame] = None, *, ages: Optional[Tuple[Optional[int], Optional[int]]] = None,
       age: Optional[str] = None, qx_col: Optional[str] = None, lx: Optional[str] = None, deaths: Optional[str] = None,
       exposure_col: Optional[str] = None, **makeham_kw: float) -> QxTable:
    """Read any mortality basis into one table of annual qx (the probability of dying within the year at age x) by age.

    Every life function calls this first, which is why they all accept the same kinds of basis:

    - nothing at all: Scelo's ILLUSTRATIVE Gompertz-Makeham law for ages 20 to 110. It is not a
      published standard table, and the notes of every result built on it say so;
    - a DataFrame: the age column is found, then, in this order, a qx column, an lx column
      (survivors; qx = 1 − l(x+1)/l(x)), or deaths and exposure columns (crude qx = deaths /
      exposure, flagged as ungraduated). Several rows for one age are averaged (qx, lx) or
      summed (deaths, exposure);
    - a Series: qx indexed by age;
    - a dict of Makeham parameters: your own Gompertz-Makeham law.

    Ages missing inside the range are filled by straight-line interpolation, and qx values above
    1 are taken to be percentages and divided by 100; the notes record both.

    Parameters
    ----------
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis. One of:

        - ``None`` or ``"makeham"`` (also ``"illustrative"``, ``"gompertz-makeham"``): the
          illustrative Gompertz-Makeham law;
        - ``"gompertz"``: the same law with A = 0;
        - a dict with any of the keys ``A``, ``B``, ``c``, ``multiplier``: a Gompertz-Makeham law
          with your parameters (a key left out keeps the illustrative value; see :func:`makeham`);
        - a DataFrame with an age column and a qx column, an lx column, or deaths and exposure
          columns;
        - a Series of qx indexed by age;
        - a ``QxTable`` from an earlier call, returned as it is.

        No other string is a basis: there are no built-in standard tables.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself: ``qx(None, df)``
        is the same as ``qx(df)``.
    ages : tuple (from, to), optional
        Keep only the ages in this range, both ends included; ``None`` leaves an end open, as in
        ``(60, None)``. For a Gompertz-Makeham law it is the range generated (20 to 110 when left
        out).
    age : str, optional
        Name of the age column. Left out, it is found by name: ``age``, ``age_at_entry``,
        ``issue_age``, ``attained_age``, ``x`` and similar (capitals and punctuation ignored).
    qx_col : str, optional
        Name of the qx column. Left out, it is found by name: ``qx``, ``q_x``, ``mortality``,
        ``mortality_rate``, ``death_rate``, ``q``, ``rate``.
    lx : str, optional
        Name of the lx column (survivors to each age). Naming it makes the rates come from it;
        left out, it is found by name (``lx``, ``l_x``, ``lives``, ``survivors``) when the frame
        has no qx column.
    deaths : str, optional
        Name of the column of deaths at each age. Naming it makes the rates come from deaths and
        exposure; left out, it is found by name (``deaths``, ``d``, ``dx``, ``actual_deaths``,
        ``died``, ``events``) when the frame has neither qx nor lx.
    exposure_col : str, optional
        Name of the exposure column (lives or life-years at risk at each age), used with
        ``deaths``. Found by name: ``exposure``, ``exposed_to_risk``, ``etr``, ``person_years``,
        ``policy_years`` and similar.
    **makeham_kw : float
        ``A``, ``B``, ``c``, ``multiplier``: Gompertz-Makeham parameters that override the dict
        or the illustrative values when the basis is a law. Other names are ignored.

    Returns
    -------
    QxTable
        ``ages`` (consecutive whole ages), ``qx``, ``label`` and ``notes``; ``.series()`` gives
        qx as a Series indexed by age. The last age is not closed here: :func:`life_table` and
        the factor functions set qx = 1 there.

    Examples
    --------
    >>> sc.qx(ages=(60, 62)).series().round(5).tolist()
    [0.0034, 0.00379, 0.00423]
    """
    notes: List[str] = []
    if isinstance(basis, QxTable):
        return basis
    if isinstance(basis, pd.DataFrame) and df is None:
        df, basis = basis, None
    if basis is None and df is None:
        basis = "makeham"
    if isinstance(basis, str) and basis.lower() in ("makeham", "illustrative", "gompertz-makeham", "gompertz") or isinstance(basis, dict):
        p = dict(ILLUSTRATIVE_MAKEHAM)
        if isinstance(basis, dict):
            p.update({k: float(v) for k, v in basis.items() if k in ("A", "B", "c", "multiplier")})
        p.update({k: float(v) for k, v in makeham_kw.items() if k in ("A", "B", "c", "multiplier")})
        if isinstance(basis, str) and basis.lower() == "gompertz":
            p["A"] = 0.0
        lo = ages[0] if ages and ages[0] is not None else 20
        hi = ages[1] if ages and ages[1] is not None else 110
        ax = np.arange(lo, hi + 1)
        q = makeham(ax, p["A"], p["B"], p["c"], p.get("multiplier", 1.0)).to_numpy()
        illustrative = (p["A"], p["B"], p["c"]) == (ILLUSTRATIVE_MAKEHAM["A"], ILLUSTRATIVE_MAKEHAM["B"], ILLUSTRATIVE_MAKEHAM["c"])
        notes.append(
            "Mortality is Scelo's ILLUSTRATIVE Gompertz–Makeham basis (A = 0.00022, B = 2.7e-6, c = 1.124), not a published standard table: swap in your own qx column or parameters before relying on the figures."
            if illustrative else f"Mortality from Gompertz–Makeham μx = A + B·cˣ with A = {p['A']}, B = {p['B']}, c = {p['c']}" + (f", × {p['multiplier']}" if p.get("multiplier", 1) != 1 else "") + "."
        )
        return QxTable(ax, q, "Gompertz–Makeham (illustrative)" if illustrative else "Gompertz–Makeham (custom)", notes)
    if isinstance(basis, pd.Series):
        s = pd.to_numeric(basis, errors="coerce").dropna()
        by_age = {int(round(float(k))): float(v) for k, v in s.items()}
        label = f"qx from `{basis.name or 'qx'}` by age"
    else:
        if df is None:
            raise ValueError(f"unknown mortality basis {basis!r}: use \"makeham\", \"gompertz\", a dict of A, B, c, a frame with age and qx columns, or a qx Series indexed by age")
        a = infer(df, "age", age)
        have_q = qx_col or (infer(df, "qx", None, required=False, exclude=[a]) if lx is None and deaths is None else None)
        have_l = lx or (infer(df, "lx", None, required=False, exclude=[a]) if have_q is None and deaths is None else None)
        ages_s = pd.to_numeric(df[a], errors="coerce").round()
        if have_q:
            v = pd.to_numeric(df[have_q], errors="coerce")
            g = pd.DataFrame({"a": ages_s, "v": v}).dropna().groupby("a")["v"].mean()
            if g.max() > 1:
                notes.append(f"`{have_q}` looked like percentages (max {g.max():.3f}): divided by 100.")
                g = g / 100
            by_age = {int(k): float(x) for k, x in g.items()}
            label = f"qx from `{have_q}` by `{a}`"
        elif have_l:
            v = pd.to_numeric(df[have_l], errors="coerce")
            g = pd.DataFrame({"a": ages_s, "v": v}).dropna().groupby("a")["v"].mean()
            ks = sorted(int(k) for k in g.index)
            by_age = {}
            for i in range(len(ks) - 1):
                l0, l1 = g[ks[i]], g[ks[i + 1]]
                if l0 > 0 and ks[i + 1] == ks[i] + 1:
                    by_age[ks[i]] = float(min(1, max(0, 1 - l1 / l0)))
            label = f"qx derived from `{have_l}` by `{a}`"
            notes.append("qx = 1 − l(x+1)/l(x) from the survivor column; the last age has no successor and is closed with qx = 1.")
        else:
            d = infer(df, "deaths", deaths, exclude=[a])
            e = infer(df, "exposure", exposure_col, exclude=[a, d])
            g = pd.DataFrame({"a": ages_s, "d": pd.to_numeric(df[d], errors="coerce"), "e": pd.to_numeric(df[e], errors="coerce")}).dropna().groupby("a").sum()
            g = g[g["e"] > 0]
            by_age = {int(k): float(min(1, max(0, r["d"] / r["e"]))) for k, r in g.iterrows()}
            label = f"crude qx = `{d}` / `{e}` by `{a}`"
            notes.append("Crude rates (deaths ÷ exposure), ungraduated. Graduate before using for pricing or reserving (scelo.graduate).")
    if not by_age:
        raise ValueError("no usable (age, rate) pairs: check the columns are numeric")
    ax, q, filled = _fill_gaps(by_age)
    if filled:
        notes.append(f"{filled} missing age{'s' if filled != 1 else ''} interpolated linearly.")
    if ages is not None:
        lo = ages[0] if ages[0] is not None else -np.inf
        hi = ages[1] if ages[1] is not None else np.inf
        keep = (ax >= lo) & (ax <= hi)
        ax, q = ax[keep], q[keep]
        if ax.size == 0:
            raise ValueError("no ages left inside the requested range")
    return QxTable(ax, q, label, notes)


# ── life table core ─────────────────────────────────────────────────────────

def _life_cols(q: QxTable, radix: float) -> Dict[str, np.ndarray]:
    qx_ = q.qx.astype(float).copy()
    n = qx_.size
    qx_[n - 1] = 1.0  # close the table
    px = 1 - qx_
    lx = np.empty(n)
    lx[0] = radix
    surv = np.cumprod(px[:-1])
    lx[1:] = radix * surv
    dx = lx * qx_
    Lx = lx - dx / 2
    Tx = np.cumsum(Lx[::-1])[::-1]
    ex = np.where(lx > 0, Tx / np.where(lx > 0, lx, 1), 0.0)
    return {"age": q.ages, "qx": qx_, "px": px, "lx": lx, "dx": dx, "Lx": Lx, "Tx": Tx, "ex": ex}


def _commutation(L: Dict[str, np.ndarray], i: float) -> Dict[str, np.ndarray]:
    v = 1 / (1 + i)
    ages = L["age"]
    vx = v ** (ages - ages[0])
    Dx = vx * L["lx"]
    Cx = vx * v * L["dx"]
    Nx = np.cumsum(Dx[::-1])[::-1]
    Mx = np.cumsum(Cx[::-1])[::-1]
    Rx = np.cumsum(Mx[::-1])[::-1]
    Sx = np.cumsum(Nx[::-1])[::-1]
    return {"v": v, "vx": vx, "Dx": Dx, "Cx": Cx, "Nx": Nx, "Mx": Mx, "Rx": Rx, "Sx": Sx}


def _pct(i: float) -> str:
    return f"{round(i * 100, 2):g} %"


def _ages_arg(ages: Any) -> Optional[Tuple[Optional[int], Optional[int]]]:
    if ages is None:
        return None
    if isinstance(ages, (tuple, list)) and len(ages) == 2:
        return (None if ages[0] is None else int(ages[0]), None if ages[1] is None else int(ages[1]))
    if isinstance(ages, range):
        return (ages.start, ages.stop - 1)
    raise TypeError("ages must be (from, to)")


@tool
def life_table(basis: Basis = None, df: Optional[pd.DataFrame] = None, *, ages: Any = None, radix: float = 100_000, **kw: Any) -> Table:
    """Build a life table from a mortality basis: one row per age with qx, px, lx, dx, Lx, Tx and ex.

    The table follows ``radix`` lives from the first age: how many are still alive at each age,
    how many die in each year, and how long the survivors can expect to live.
    ``life_table()`` uses Scelo's ILLUSTRATIVE Gompertz-Makeham basis; ``life_table(df)`` uses
    the rates in your own frame. The last age is closed with qx = 1, so that Tx and ex are
    finite.

    Parameters
    ----------
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis: ``None`` or ``"makeham"`` (the illustrative law), ``"gompertz"``, a
        dict of Gompertz-Makeham parameters ``A``, ``B``, ``c``, ``multiplier``, a DataFrame with
        age and qx (or lx, or deaths and exposure) columns, a Series of qx indexed by age, or a
        ``QxTable``. :func:`qx` describes each.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself.
    ages : tuple (from, to), optional
        The age range of the table, both ends included; ``None`` leaves an end open. Left out:
        every age in the basis (20 to 110 for the illustrative law).
    radix : float, default 100000
        The number of lives at the first age, l(first age).
    **kw
        Passed to :func:`qx`: the column names ``age``, ``qx_col``, ``lx``, ``deaths``,
        ``exposure_col`` when the columns are not found by name, and the Gompertz-Makeham
        overrides ``A``, ``B``, ``c``, ``multiplier``.

    Returns
    -------
    Table
        One row per age with the columns

        - ``age``: the age x;
        - ``qx``: the probability that a life aged x dies before age x + 1;
        - ``px``: the probability that it survives the year, 1 − qx;
        - ``lx``: the number of lives surviving to exact age x, out of ``radix`` at the first age;
        - ``dx``: the number dying between x and x + 1, lx·qx;
        - ``Lx``: the years lived between x and x + 1 by those lives, lx − dx/2 (deaths taken to
          fall evenly over the year);
        - ``Tx``: the years lived after age x, the sum of Lx from x upward;
        - ``ex``: the complete expectation of life at age x, Tx/lx.

        The notes give the basis (with the illustrative warning where it applies), the radix and
        the age at which the table was closed.

    Examples
    --------
    >>> sc.life_table(ages=(60, 100), radix=1000).columns.tolist()
    ['age', 'qx', 'px', 'lx', 'dx', 'Lx', 'Tx', 'ex']
    """
    q = qx(basis, df, ages=_ages_arg(ages), **kw)
    L = _life_cols(q, radix)
    out = pd.DataFrame({"age": L["age"], "qx": L["qx"], "px": L["px"], "lx": L["lx"], "dx": L["dx"], "Lx": L["Lx"], "Tx": L["Tx"], "ex": L["ex"]})
    t = Table(out, title=f"Life table · {q.label}", basis=q.label, stage="hard",
              notes=[*q.notes, f"Radix l({int(L['age'][0])}) = {radix:,.0f}; table closed at age {int(L['age'][-1])} (qx set to 1). Lx uses the uniform-deaths approximation lx − ½dx."])
    return t


@tool
def commutation(basis: Basis = None, df: Optional[pd.DataFrame] = None, *, i: float = 0.04, ages: Any = None, radix: float = 100_000, **kw: Any) -> Table:
    """Build the commutation functions of a mortality basis at interest rate ``i``: Dx, Nx, Cx, Mx, Rx and Sx by age.

    Commutation functions combine survival and discounting once, so that annuity and assurance
    values become ratios of two columns: the whole-life annuity-due at age x is Nx/Dx and the
    whole-life assurance is Mx/Dx (see :func:`factors`).

    Parameters
    ----------
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis: ``None`` or ``"makeham"`` (the illustrative law), ``"gompertz"``, a
        dict of Gompertz-Makeham parameters ``A``, ``B``, ``c``, ``multiplier``, a DataFrame with
        age and qx (or lx, or deaths and exposure) columns, a Series of qx indexed by age, or a
        ``QxTable``. :func:`qx` describes each.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself.
    i : float, default 0.04
        The annual effective interest rate, as a fraction (0.04 is 4 %).
    ages : tuple (from, to), optional
        The age range of the table, both ends included; ``None`` leaves an end open.
    radix : float, default 100000
        The number of lives at the first age. It cancels in every ratio.
    **kw
        Passed to :func:`qx`: column names and Gompertz-Makeham overrides.

    Returns
    -------
    Table
        One row per age with the columns

        - ``age``, ``lx`` (lives surviving to age x) and ``dx`` (deaths between x and x + 1);
        - ``v^x``: the discount factor v = 1/(1 + i) raised to the years since the first age in
          the table (so it is 1 at the first age; ratios of columns are not affected);
        - ``Dx`` = v^x·lx;
        - ``Nx``: the sum of Dx from age x upward;
        - ``Cx`` = v^(x+1)·dx;
        - ``Mx``: the sum of Cx from age x upward;
        - ``Rx``: the sum of Mx from age x upward;
        - ``Sx``: the sum of Nx from age x upward.

        The last age is closed with qx = 1, as in :func:`life_table`.
    """
    q = qx(basis, df, ages=_ages_arg(ages), **kw)
    L = _life_cols(q, radix)
    C = _commutation(L, i)
    out = pd.DataFrame({"age": L["age"], "lx": L["lx"], "dx": L["dx"], "v^x": C["vx"], "Dx": C["Dx"], "Nx": C["Nx"], "Cx": C["Cx"], "Mx": C["Mx"], "Rx": C["Rx"], "Sx": C["Sx"]})
    return Table(out, title=f"Commutation functions · {q.label} · i = {_pct(i)}", basis=f"{q.label} · i = {_pct(i)}", stage="hard",
                 notes=[*q.notes, f"Interest {_pct(i)} p.a.; v^x is measured from the first tabulated age ({int(L['age'][0])}), so ratios (Nx/Dx, Mx/Dx …) are unaffected. Radix {radix:,.0f}."])


@tool
def factors(basis: Basis = None, df: Optional[pd.DataFrame] = None, *, i: float = 0.04, n: Optional[int] = None, ages: Any = None, **kw: Any) -> Table:
    """Compute annuity and assurance factors for every age in a mortality basis: the expected present value of 1 a year, or of a benefit of 1.

    Without a term it gives the whole-life factors; with a term ``n`` it adds the temporary
    annuity, the term assurance, the pure endowment and the endowment assurance. Payments are
    yearly and death benefits are paid at the end of the year of death.

    Parameters
    ----------
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis: ``None`` or ``"makeham"`` (the illustrative law), ``"gompertz"``, a
        dict of Gompertz-Makeham parameters ``A``, ``B``, ``c``, ``multiplier``, a DataFrame with
        age and qx (or lx, or deaths and exposure) columns, a Series of qx indexed by age, or a
        ``QxTable``. :func:`qx` describes each.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself.
    i : float, default 0.04
        The annual effective interest rate, as a fraction (0.04 is 4 %).
    n : int, optional
        A term in years. Left out (or 0): the whole-life factors only.
    ages : tuple (from, to), optional
        The age range of the table, both ends included; ``None`` leaves an end open.
    **kw
        Passed to :func:`qx`: column names and Gompertz-Makeham overrides.

    Returns
    -------
    Table
        One row per age with the columns

        - ``age``;
        - ``äx``: the whole-life annuity-due, 1 a year paid in advance while the life survives,
          Nx/Dx;
        - ``ax``: the whole-life immediate annuity, 1 a year paid in arrears, äx − 1;
        - ``Ax``: the whole-life assurance, 1 paid at the end of the year of death, Mx/Dx;

        and, when ``n`` is given (the column names carry the number, as in ``äx:10``):

        - ``äx:n``: the temporary annuity-due, at most n payments in advance, (Nx − Nx+n)/Dx;
        - ``A¹x:n``: the term assurance, 1 at the end of the year of death if the life dies
          within n years, (Mx − Mx+n)/Dx;
        - ``nEx``: the pure endowment, 1 paid if the life survives n years, Dx+n/Dx;
        - ``Ax:n``: the endowment assurance, 1 on death within n years or on survival to the
          end of them, A¹x:n + nEx.

        The term columns are blank (NaN) where x + n runs past the last age of the basis.

    Examples
    --------
    >>> sc.factors(i=0.04, n=10).columns.tolist()
    ['age', 'äx', 'ax', 'Ax', 'äx:10', 'A¹x:10', '10Ex', 'Ax:10']
    """
    q = qx(basis, df, ages=_ages_arg(ages), **kw)
    L = _life_cols(q, 100_000)
    C = _commutation(L, i)
    Dx, Nx, Mx = C["Dx"], C["Nx"], C["Mx"]
    out = pd.DataFrame({"age": L["age"], "äx": Nx / Dx, "ax": Nx / Dx - 1, "Ax": Mx / Dx})
    if n:
        m = len(Dx)
        k = np.arange(m)
        kn = k + n
        ok = kn < m
        idx = np.where(ok, kn, 0)
        out[f"äx:{n}"] = np.where(ok, (Nx - Nx[idx]) / Dx, np.nan)
        out[f"A¹x:{n}"] = np.where(ok, (Mx - Mx[idx]) / Dx, np.nan)
        out[f"{n}Ex"] = np.where(ok, Dx[idx] / Dx, np.nan)
        out[f"Ax:{n}"] = np.where(ok, (Mx - Mx[idx] + Dx[idx]) / Dx, np.nan)
    note = "äx = Nx/Dx (annuity-due), ax = äx − 1, Ax = Mx/Dx (whole-life assurance, end-of-year benefit)"
    if n:
        note += f"; äx:{n} = (Nx − Nx+{n})/Dx, A¹x:{n} = (Mx − Mx+{n})/Dx, {n}Ex = Dx+{n}/Dx, Ax:{n} = A¹x:{n} + {n}Ex. Blank where x + {n} runs past the table."
    return Table(out, title=f"Annuity & assurance factors · {q.label} · i = {_pct(i)}" + (f" · n = {n}" if n else ""),
                 basis=f"{q.label} · i = {_pct(i)}", stage="hard", notes=[*q.notes, note + f" Interest {_pct(i)}."])


def annuity(x: int, basis: Basis = None, df: Optional[pd.DataFrame] = None, *, i: float = 0.04, n: Optional[int] = None, due: bool = True, **kw: Any) -> float:
    """Calculate one life annuity factor at age x: the expected present value of 1 a year paid while the life survives, as an annuity-due or an immediate annuity.

    An annuity-due (``due=True``) pays at the start of each year, the first payment now; an
    immediate annuity (``due=False``) pays at the end of each year. With a term ``n`` the
    payments stop after n years (a temporary annuity); without one they continue for life.

    Parameters
    ----------
    x : int
        The age of the life. It must be an age in the basis.
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis: ``None`` or ``"makeham"`` (the illustrative law), ``"gompertz"``, a
        dict of Gompertz-Makeham parameters ``A``, ``B``, ``c``, ``multiplier``, a DataFrame with
        age and qx (or lx, or deaths and exposure) columns, a Series of qx indexed by age, or a
        ``QxTable``. :func:`qx` describes each.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself.
    i : float, default 0.04
        The annual effective interest rate, as a fraction.
    n : int, optional
        The most yearly payments made. Left out: payments for the whole of life.
    due : bool, default True
        ``True``: an annuity-due, paid in advance (äx, or äx:n with a term).
        ``False``: an immediate annuity, paid in arrears (ax = äx − 1, or with a term
        ax:n = äx:n − 1 + nEx).
    **kw
        Passed to :func:`qx`: column names, ``ages`` and Gompertz-Makeham overrides.

    Returns
    -------
    float
        The annuity factor: multiply it by the yearly payment to get the expected present value.

    Raises
    ------
    ValueError
        If age ``x`` is not in the basis.

    Examples
    --------
    >>> round(sc.annuity(65, i=0.04), 4)                    # annuity-due for life
    14.8746
    >>> round(sc.annuity(65, i=0.04, n=10, due=False), 4)   # immediate annuity for 10 years
    7.7629
    """
    f = factors(basis, df, i=i, n=n, **kw)
    row = f[f["age"] == x]
    if row.empty:
        raise ValueError(f"age {x} is not in the basis")
    if n:
        val = float(row[f"äx:{n}"].iloc[0])
        return val if due else val - (1 - float(row[f"{n}Ex"].iloc[0]))
    return float(row["äx" if due else "ax"].iloc[0])


def assurance(x: int, basis: Basis = None, df: Optional[pd.DataFrame] = None, *, i: float = 0.04, n: Optional[int] = None, endowment: bool = False, **kw: Any) -> float:
    """Calculate one assurance factor at age x: the expected present value of a benefit of 1 paid on death, as a whole-life, term or endowment assurance.

    The benefit is paid at the end of the year of death. Without a term it is a whole-life
    assurance; with a term ``n`` it is a term assurance (death within n years only) or, with
    ``endowment=True``, an endowment assurance (death within n years, or survival to the end of
    them).

    Parameters
    ----------
    x : int
        The age of the life. It must be an age in the basis.
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis: ``None`` or ``"makeham"`` (the illustrative law), ``"gompertz"``, a
        dict of Gompertz-Makeham parameters ``A``, ``B``, ``c``, ``multiplier``, a DataFrame with
        age and qx (or lx, or deaths and exposure) columns, a Series of qx indexed by age, or a
        ``QxTable``. :func:`qx` describes each.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself.
    i : float, default 0.04
        The annual effective interest rate, as a fraction.
    n : int, optional
        The term in years. Left out: a whole-life assurance, Ax = Mx/Dx.
    endowment : bool, default False
        Used only with ``n``. ``False``: the term assurance A¹x:n = (Mx − Mx+n)/Dx.
        ``True``: the endowment assurance Ax:n = A¹x:n + nEx, which also pays on survival.
    **kw
        Passed to :func:`qx`: column names, ``ages`` and Gompertz-Makeham overrides.

    Returns
    -------
    float
        The assurance factor: multiply it by the sum assured to get the expected present value.

    Raises
    ------
    ValueError
        If age ``x`` is not in the basis.

    Examples
    --------
    >>> round(sc.assurance(40, i=0.04, n=20), 5)
    0.01643
    """
    f = factors(basis, df, i=i, n=n, **kw)
    row = f[f["age"] == x]
    if row.empty:
        raise ValueError(f"age {x} is not in the basis")
    if n:
        return float(row[f"Ax:{n}" if endowment else f"A¹x:{n}"].iloc[0])
    return float(row["Ax"].iloc[0])


@tool
def premium(basis: Basis = None, df: Optional[pd.DataFrame] = None, *, i: float = 0.04, product: str = "term", ages: Any = None, step: int = 5,
            terms: Sequence[int] = (10, 15, 20, 25, 30), per: float = 1000.0, **kw: Any) -> Table:
    """Compute a grid of annual net premiums by age and policy term for a term assurance, an endowment or a whole-life policy.

    The net premium is the level yearly amount, paid in advance while the policy is in force,
    whose expected present value equals that of the benefit (the equivalence principle):
    P = per·A/ä, with A the assurance factor and ä the annuity-due factor of :func:`factors`.
    It carries no expense loading and no profit margin: a pure risk premium.

    Parameters
    ----------
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis: ``None`` or ``"makeham"`` (the illustrative law), ``"gompertz"``, a
        dict of Gompertz-Makeham parameters ``A``, ``B``, ``c``, ``multiplier``, a DataFrame with
        age and qx (or lx, or deaths and exposure) columns, a Series of qx indexed by age, or a
        ``QxTable``. :func:`qx` describes each.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself.
    i : float, default 0.04
        The annual effective interest rate, as a fraction.
    product : str, default "term"
        The benefit priced (capitals ignored):

        - ``"term"``: the sum assured on death within the term, P = per·A¹x:n/äx:n;
        - ``"endowment"`` (anything starting with ``endow``): the sum assured on death within the
          term or on survival to its end, P = per·Ax:n/äx:n;
        - ``"whole-life"`` (anything starting with ``whole``, such as ``"whole_life"``): the sum
          assured on death whenever it happens, premiums payable for life, P = per·Mx/Nx.
    ages : tuple (from, to), optional
        The first and last age of the grid. Left out: 20 to 65.
    step : int, default 5
        The spacing of the ages in the grid, in years.
    terms : sequence of int, default (10, 15, 20, 25, 30)
        The policy terms in years, one column each. Ignored for whole-life.
    per : float, default 1000.0
        The sum assured the premium is quoted for: 1000 gives a premium per 1,000 of cover.
    **kw
        Passed to :func:`qx`: column names and Gompertz-Makeham overrides.

    Returns
    -------
    Table
        One row per age: ``age``, then one column per term named ``n=10``, ``n=15`` and so on
        (for whole-life, the single column ``whole life``). A cell is blank (NaN) where age +
        term runs past the last age of your basis; a Gompertz-Makeham law is extended far enough
        to fill every cell.

    Examples
    --------
    >>> sc.premium(i=0.04, product="term", ages=(30, 40)).columns.tolist()
    ['age', 'n=10', 'n=15', 'n=20', 'n=25', 'n=30']
    """
    product = {"endow": "endowment", "whole": "whole-life"}.get(product.lower()[:5], product.lower())
    if product not in ("term", "endowment", "whole-life"):
        raise ValueError("product must be term, endowment or whole-life")
    ar = _ages_arg(ages) or (20, 65)
    lo, hi = (ar[0] if ar[0] is not None else 20), (ar[1] if ar[1] is not None else 65)
    terms = list(terms) if terms else [10, 15, 20, 25, 30]
    max_term = max(terms)
    want = (min(lo, 20), max(hi + max_term, 110)) if (basis is None or isinstance(basis, (str, dict))) and df is None else None
    q = qx(basis, df, ages=want, **kw)
    L = _life_cols(q, 100_000)
    C = _commutation(L, i)
    Dx, Nx, Mx = C["Dx"], C["Nx"], C["Mx"]
    pos = {int(a): k for k, a in enumerate(L["age"])}
    rows = []
    for a in range(lo, hi + 1, step):
        k = pos.get(a)
        if k is None:
            continue
        row: Dict[str, Any] = {"age": a}
        if product == "whole-life":
            row["whole life"] = per * Mx[k] / Nx[k]
        else:
            for n in terms:
                kn = k + n
                if kn >= len(Dx):
                    row[f"n={n}"] = np.nan
                    continue
                adue = (Nx[k] - Nx[kn]) / Dx[k]
                term = (Mx[k] - Mx[kn]) / Dx[k]
                endow = term + Dx[kn] / Dx[k]
                row[f"n={n}"] = per * (endow if product == "endowment" else term) / adue
        rows.append(row)
    if not rows:
        raise ValueError("no ages in the requested range are covered by the mortality basis")
    label = {"term": "term assurance", "endowment": "endowment", "whole-life": "whole-life"}[product]
    return Table(pd.DataFrame(rows), title=f"Net premium per {per:,.0f} SA · {label} · {q.label} · i = {_pct(i)}",
                 basis=f"{label} · {q.label} · i = {_pct(i)}", stage="hard",
                 notes=[*q.notes, f"Annual net (equivalence-principle) premium per {per:,.0f} sum assured, payable in advance throughout the term (whole of life for whole-life): P = {per:,.0f}·A/ä. No expense loading, no profit margin: a pure risk premium.", f"Interest {_pct(i)}."])


@tool
def ae(df: pd.DataFrame, expected: Basis = None, *, age: Optional[str] = None, deaths: Optional[str] = None, exposure: Optional[str] = None,
       band: int = 5, by: Optional[str] = None) -> Table:
    """Compare the deaths that happened with the deaths a mortality basis predicts, by age band (an actual-versus-expected, or A/E, study).

    For each row, expected deaths = exposure × qx of the expected basis at that age (qx is the
    probability of dying within the year). The rows are summed into ``band``-year age bands and
    A/E = actual deaths / expected deaths. A/E above 1 means more deaths than the basis
    predicts (heavier mortality), below 1 fewer. A total row closes the table.

    Parameters
    ----------
    df : DataFrame
        The experience: one row per age (or per finer cell) with an age, the deaths observed and
        the exposure.
    expected : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis to compare against: a DataFrame with age and qx columns, a Series of
        qx indexed by age, a dict of Gompertz-Makeham parameters, ``"makeham"`` / ``"gompertz"``,
        or a ``QxTable`` (:func:`qx` describes each). Left out: Scelo's ILLUSTRATIVE
        Gompertz-Makeham basis. An age the basis does not cover adds no expected deaths.
    age : str, optional
        Name of the age column. Left out, it is found by name: ``age``, ``age_at_entry``,
        ``attained_age``, ``x`` and similar.
    deaths : str, optional
        Name of the column of deaths observed. Found by name: ``deaths``, ``d``, ``dx``,
        ``actual_deaths``, ``died``, ``events``, ``actual``. A blank cell counts as 0.
    exposure : str, optional
        Name of the exposure column: the lives or life-years at risk. Found by name:
        ``exposure``, ``exposed_to_risk``, ``etr``, ``person_years``, ``policy_years`` and
        similar. A row with a missing age or exposure is left out.
    band : int, default 5
        The width of the age bands in years: 5 gives 60–64, 65–69 and so on; 1 gives single ages.
    by : str, optional
        Name of a column to split the study by (sex, smoker status, product): one block of age
        bands per value. The total row is for all values together.

    Returns
    -------
    Table
        One row per age band (per value of ``by`` when given), then a ``total`` row, with the
        columns ``age band``, ``exposure``, ``actual deaths``, ``expected deaths``, ``A/E``
        (actual / expected) and ``crude qx`` (actual deaths / exposure). With ``by``, its
        column comes first and reads ``all`` on the total row.

    Examples
    --------
    >>> x = pd.DataFrame({"age": [60, 61, 62], "deaths": [1, 0, 2], "exposure": [300, 300, 300]})
    >>> round(float(sc.ae(x)["A/E"].iloc[-1]), 3)
    0.875
    """
    a = infer(df, "age", age)
    d = infer(df, "deaths", deaths, exclude=[a])
    e = infer(df, "exposure", exposure, exclude=[a, d])
    work = pd.DataFrame({"age": pd.to_numeric(df[a], errors="coerce").round(), "d": pd.to_numeric(df[d], errors="coerce"),
                         "e": pd.to_numeric(df[e], errors="coerce")})
    if by:
        work["by"] = df[by].values
    work = work.dropna(subset=["age", "e"])
    work["d"] = work["d"].fillna(0)
    lo, hi = int(work["age"].min()), int(work["age"].max())
    q = qx(expected, None if isinstance(expected, (pd.DataFrame, pd.Series, QxTable, dict, str)) else df, ages=(lo, hi)) if expected is not None else qx("makeham", ages=(lo, hi))
    q_at = pd.Series(q.qx, index=q.ages)
    work["x"] = work["e"] * work["age"].map(q_at).fillna(0.0)
    work["band"] = (work["age"] // band * band).astype(int)
    keys = ["by", "band"] if by else ["band"]
    g = work.groupby(keys)[["e", "d", "x"]].sum().reset_index()
    g["age band"] = g["band"].map(lambda b: f"{b}–{b + band - 1}")
    g["A/E"] = np.where(g["x"] > 0, g["d"] / g["x"], np.nan)
    g["crude qx"] = np.where(g["e"] > 0, g["d"] / g["e"], np.nan)
    cols = ([by] if by else []) + ["age band", "exposure", "actual deaths", "expected deaths", "A/E", "crude qx"]
    g = g.rename(columns={"e": "exposure", "d": "actual deaths", "x": "expected deaths", "by": by or "by"})
    out = g[cols]
    tot = {"age band": "total", "exposure": work["e"].sum(), "actual deaths": work["d"].sum(), "expected deaths": work["x"].sum()}
    tot["A/E"] = tot["actual deaths"] / tot["expected deaths"] if tot["expected deaths"] > 0 else np.nan
    tot["crude qx"] = tot["actual deaths"] / tot["exposure"] if tot["exposure"] > 0 else np.nan
    if by:
        tot[by] = "all"
    out = pd.concat([out, pd.DataFrame([tot])], ignore_index=True)
    return Table(out, title=f"Actual vs expected · {d} / {e} vs {q.label}", basis=f"expected: {q.label}", stage="hard",
                 notes=[*q.notes, f"Expected deaths = exposure × qx(expected basis) at each age, summed into {band}-year bands. A/E > 1 means heavier mortality than the basis."])


@tool
def model_points(df: pd.DataFrame, *, age: Optional[str] = None, sex: Optional[str] = None, term: Optional[str] = None,
                 sum_assured: Optional[str] = None, premium_col: Optional[str] = None, band: int = 5) -> Table:
    """Group a policy-by-policy file into model points: one row for each age band, sex and policy term, standing for all the policies in it.

    Model points let a projection run on a few hundred rows instead of on every policy. The
    columns have the names of lifelib's basic_term model-point table.

    Parameters
    ----------
    df : DataFrame
        The policy file, one row per policy.
    age : str, optional
        Name of the column of age at entry. Left out, it is found by name: ``age``,
        ``age_at_entry``, ``issue_age`` and similar. Rows without an age are left out.
    sex : str, optional
        Name of the sex column (found by name: ``sex``, ``gender``). Values are cut to their
        first letter in capitals (``M``, ``F``); a blank becomes ``?``. Without a sex column all
        policies are grouped under ``all``.
    term : str, optional
        Name of the column of policy term in years (found by name: ``policy_term``, ``term``,
        ``term_years``). Without one, the grouping is by age band and sex only.
    sum_assured : str, optional
        Name of the sum assured column (found by name: ``sum_assured``, ``sa``, ``face_amount``,
        ``benefit``, ``sum_insured``). Without one it is 0.
    premium_col : str, optional
        Name of the column of premium per policy (found by name: ``premium_pp``, ``premium``,
        ``annual_premium``, ``monthly_premium``, ``prem``). Without one the mean is 0.
    band : int, default 5
        The width of the age bands in years.

    Returns
    -------
    Table
        One row per group with the columns

        - ``model_point_id``: ``MP0001``, ``MP0002`` and so on;
        - ``age_band``: for example ``30–34``;
        - ``age_at_entry``: the mean age of the group, rounded to a whole year;
        - ``sex`` and ``policy_term``: the values grouped on;
        - ``policy_count``: the number of policies in the group;
        - ``sum_assured``: the mean sum assured per policy (``policy_count`` × ``sum_assured``
          is the group's total);
        - ``premium_pp``: the mean premium per policy.

        The table goes straight into ``sc.basicterm``, ``sc.csm`` and ``sc.scr_life``, which
        multiply each row by its ``policy_count``. (Before 0.1.3 ``sum_assured`` held the
        group's total, so a projection of the grouped table counted it ``policy_count`` times.)

        Grouping loses the differences inside a band: compare a liability figure on the grouped
        and the ungrouped file before relying on it.

    Examples
    --------
    >>> sc.model_points(sc.sample("lifelib-mp"), band=10).columns.tolist()
    ['model_point_id', 'age_band', 'age_at_entry', 'sex', 'policy_term', 'policy_count', 'sum_assured', 'premium_pp']
    """
    a = infer(df, "age", age)
    s = infer(df, "sex", sex, required=False)
    t = infer(df, "policy_term", term, required=False, exclude=[a])
    sa = infer(df, "sum_assured", sum_assured, required=False)
    pr = infer(df, "premium", premium_col, required=False)
    work = pd.DataFrame({"age": pd.to_numeric(df[a], errors="coerce")}).dropna()
    work["band"] = (work["age"] // band * band).astype(int)
    work["sex"] = df.loc[work.index, s].map(lambda v: (str(v).strip().upper()[:1] or "?") if pd.notna(v) else "?") if s else "all"
    work["term"] = pd.to_numeric(df.loc[work.index, t], errors="coerce") if t else np.nan
    work["sa"] = pd.to_numeric(df.loc[work.index, sa], errors="coerce").fillna(0) if sa else 0.0
    work["prem"] = pd.to_numeric(df.loc[work.index, pr], errors="coerce").fillna(0) if pr else 0.0
    g = work.groupby(["band", "sex", "term"], dropna=False).agg(n=("age", "size"), age=("age", "mean"), sa=("sa", "mean"), prem=("prem", "mean")).reset_index()
    g = g.sort_values(["band", "sex", "term"]).reset_index(drop=True)
    out = pd.DataFrame({
        "model_point_id": [f"MP{i + 1:04d}" for i in range(len(g))],
        "age_band": g["band"].map(lambda b: f"{b}–{b + band - 1}"),
        "age_at_entry": g["age"].round().astype(int),
        "sex": g["sex"],
        "policy_term": g["term"],
        "policy_count": g["n"],
        "sum_assured": g["sa"],
        "premium_pp": g["prem"],
    })
    return Table(out, title=f"Model points · {len(df):,} policies → {len(out)} groups", basis=f"{band}y bands", stage="hard", notes=[
        f"Grouped by {band}-year age band{' × sex' if s else ''}{' × policy term' if t else ''}: policy_count = policies in the group, sum_assured and premium_pp = mean per policy, age_at_entry = group mean (rounded). Shape matches lifelib's basic_term model-point table: policy_count × sum_assured is the group's total.",
        "Grouping loses within-band heterogeneity: validate a liability metric on grouped vs seriatim before relying on it.",
    ])


# ── survival helpers ────────────────────────────────────────────────────────

def survival(q: Union[pd.Series, Sequence[float]], t: Optional[int] = None) -> Union[pd.Series, float]:
    """Turn a run of yearly death probabilities qx into survival probabilities tpx: the chance that the life is still alive t years on.

    Parameters
    ----------
    q : Series or sequence of float
        qx (the probability of dying within the year) for consecutive ages, starting at the
        life's present age.
    t : int, optional
        A number of years. Left out, the whole curve is returned.

    Returns
    -------
    pandas.Series or float
        Without ``t``: a Series named ``tpx`` indexed by the years 0, 1, ..., len(q), starting at
        1.0. With ``t``: the single probability of surviving t years.

    Examples
    --------
    >>> sc.survival([0.1, 0.2, 1.0]).round(2).tolist()
    [1.0, 0.9, 0.72, 0.0]
    """
    qs = pd.Series(q, dtype=float)
    p = np.cumprod(1 - qs.to_numpy())
    s = pd.Series(np.concatenate([[1.0], p]), index=range(len(qs) + 1), name="tpx")
    return float(s.iloc[t]) if t is not None else s


def life_expectancy(q: Union[pd.Series, Sequence[float]], curtate: bool = False) -> float:
    """Compute the expected number of further years of life from a run of yearly death probabilities qx starting at the life's present age.

    The curtate expectation counts whole years survived: the sum of tpx (the probability of
    surviving t years) over t = 1, 2, ... The complete expectation adds half a year, taking
    deaths to fall evenly over each year. Give qx up to the end of the table: a vector cut
    short understates the expectation.

    Parameters
    ----------
    q : Series or sequence of float
        qx (the probability of dying within the year) for consecutive ages, starting at the
        life's present age.
    curtate : bool, default False
        ``False``: the complete expectation of life (curtate + 0.5).
        ``True``: the curtate expectation (whole years only).

    Returns
    -------
    float
        The expectation of life in years.

    Examples
    --------
    >>> round(sc.life_expectancy(sc.makeham(range(40, 111))), 2)
    46.28
    """
    qs = np.asarray(pd.Series(q, dtype=float).to_numpy())
    p = np.cumprod(1 - qs)
    curt = float(p.sum())
    return curt if curtate else curt + 0.5


def close_table(q: pd.Series, omega: Optional[int] = None) -> pd.Series:
    """Close a mortality table: set qx (the probability of dying within the year) to 1 at the last age, so that nobody survives beyond it.

    Parameters
    ----------
    q : Series
        qx indexed by age.
    omega : int, optional
        The limiting age: ages above it are dropped and the last age left is closed. Left out,
        the table is closed at the last age it has.

    Returns
    -------
    pandas.Series
        A copy of ``q`` ending in qx = 1.
    """
    s = q.copy()
    if omega is not None:
        s = s[s.index <= omega]
    s.iloc[-1] = 1.0
    return s


def mx_to_qx(mx: Union[pd.Series, Sequence[float]], assumption: str = "uniform") -> pd.Series:
    """Convert central death rates mx (deaths per life-year lived) into initial rates qx (the probability of dying within the year).

    Parameters
    ----------
    mx : Series or sequence of float
        The central rates.
    assumption : str, default "uniform"
        How deaths are taken to fall within the year of age:

        - ``"uniform"``: evenly over the year, q = m/(1 + m/2);
        - ``"constant"`` (any value other than ``"uniform"``): at a constant force of mortality,
          q = 1 − exp(−m).

    Returns
    -------
    pandas.Series
        qx, named ``qx``, kept within 0 and 1.
    """
    m = pd.Series(mx, dtype=float)
    q = m / (1 + m / 2) if assumption == "uniform" else 1 - np.exp(-m)
    return q.clip(0, 1).rename("qx")


def qx_to_mx(q: Union[pd.Series, Sequence[float]], assumption: str = "uniform") -> pd.Series:
    """Convert initial rates qx (the probability of dying within the year) into central death rates mx (deaths per life-year lived).

    Parameters
    ----------
    q : Series or sequence of float
        The initial rates.
    assumption : str, default "uniform"
        How deaths are taken to fall within the year of age:

        - ``"uniform"``: evenly over the year, m = q/(1 − q/2);
        - ``"constant"`` (any value other than ``"uniform"``): at a constant force of mortality,
          m = −ln(1 − q).

    Returns
    -------
    pandas.Series
        mx, named ``mx``.
    """
    qq = pd.Series(q, dtype=float)
    m = qq / (1 - qq / 2) if assumption == "uniform" else -np.log(1 - qq)
    return m.rename("mx")


def epv(cashflows: Sequence[float], x: int, basis: Basis = None, df: Optional[pd.DataFrame] = None, *, i: float = 0.04, due: bool = True,
        on_death: bool = False, **kw: Any) -> float:
    """Compute the expected present value (EPV) of a stream of yearly cash flows that depend on a life aged x surviving, or on its death.

    Each cash flow is multiplied by the probability that it is paid and discounted at ``i``.
    With v = 1/(1 + i), tpx the probability that the life survives t years and q(x+t) the
    probability that it dies in the year after that:

    - paid in advance while alive (``due=True``): the sum of cf[t]·v^t·tpx;
    - paid in arrears while alive (``due=False``): the sum of cf[t]·v^(t+1)·(t+1)px;
    - paid on death (``on_death=True``): the sum of cf[t]·v^(t+1)·tpx·q(x+t), where cf[t] is
      the benefit paid at the end of year t + 1 if the life dies in that year.

    Parameters
    ----------
    cashflows : sequence of float
        The amounts by policy year, the first for the year starting now. Amounts beyond the last
        age of the basis are ignored.
    x : int
        The age of the life now. It must be an age in the basis.
    basis : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis: ``None`` or ``"makeham"`` (the illustrative law), ``"gompertz"``, a
        dict of Gompertz-Makeham parameters ``A``, ``B``, ``c``, ``multiplier``, a DataFrame with
        age and qx (or lx, or deaths and exposure) columns, a Series of qx indexed by age, or a
        ``QxTable``. :func:`qx` describes each. The last age is closed with qx = 1.
    df : DataFrame, optional
        The frame holding the rates when it is not passed as ``basis`` itself.
    i : float, default 0.04
        The annual effective interest rate, as a fraction.
    due : bool, default True
        For payments made while the life survives. ``True``: at the start of each year.
        ``False``: at the end of each year. Not used when ``on_death=True``.
    on_death : bool, default False
        ``False``: the amounts are paid while the life survives. ``True``: the amounts are death
        benefits, paid at the end of the year of death.
    **kw
        Passed to :func:`qx`: column names, ``ages`` and Gompertz-Makeham overrides.

    Returns
    -------
    float
        The expected present value.

    Raises
    ------
    ValueError
        If age ``x`` is not in the basis.

    Examples
    --------
    >>> round(sc.epv([1] * 200, 65, i=0.04), 4)   # 1 a year in advance for life: the annuity-due at 65
    14.8746
    """
    q = qx(basis, df, **kw)
    pos = {int(a): k for k, a in enumerate(q.ages)}
    if x not in pos:
        raise ValueError(f"age {x} is not in the basis")
    k0 = pos[x]
    qs = np.asarray(q.qx[k0:], dtype=float).copy()
    qs[-1] = 1.0  # close the table, as life_table / factors do
    cf = np.asarray(cashflows, dtype=float)
    n = min(len(cf), len(qs))
    tpx = np.concatenate([[1.0], np.cumprod(1 - qs[:n])])[:n]
    vv = 1 / (1 + i)
    t = np.arange(n)
    if on_death:
        return float(np.sum(cf[:n] * vv ** (t + 1) * tpx * qs[:n]))
    return float(np.sum(cf[:n] * vv ** (t if due else t + 1) * (tpx if due else tpx * (1 - qs[:n]))))


def ae_test(actual: float, expected: float, *, exposure: Optional[float] = None) -> Dict[str, float]:
    """Test whether an actual-over-expected (A/E) ratio differs from 1 by more than chance would explain.

    The actual count is taken to be Poisson with mean ``expected``: z = (A − E)/√E, with its
    two-sided p-value from the normal distribution, and an approximate 95 % interval for A/E,
    (A ± 1.96·√A)/E. A p-value below 0.05 says the experience differs from the basis at the 5 %
    level.

    Parameters
    ----------
    actual : float
        The number of deaths (or claims) observed, A.
    expected : float
        The number the basis predicts, E. Must be positive.
    exposure : float, optional
        Not used in the calculation.

    Returns
    -------
    dict
        ``ae`` (A/E), ``z`` (the test statistic), ``p_value`` (two-sided), ``lower95`` and
        ``upper95`` (the 95 % interval for A/E).

    Examples
    --------
    >>> round(sc.ae_test(120, 100)["p_value"], 4)
    0.0455
    """
    a, e = float(actual), float(expected)
    if e <= 0:
        raise ValueError("expected must be positive")
    z = (a - e) / math.sqrt(e)
    p = 2 * (1 - _norm_cdf(abs(z)))
    return {"ae": a / e, "z": z, "p_value": p, "lower95": (a - 1.96 * math.sqrt(a)) / e, "upper95": (a + 1.96 * math.sqrt(a)) / e}


def _norm_cdf(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


# ── graduation ──────────────────────────────────────────────────────────────

@tool
def graduate(crude: Union[pd.Series, pd.DataFrame], weights: Optional[Sequence[float]] = None, *, h: float = 100.0, z: int = 2,
             log: bool = True) -> Table:
    """Smooth crude mortality rates by age into a graduated curve, with the Whittaker-Henderson method.

    The graduated rates g minimise  sum of w·(g − u)²  +  h·sum of (Δ^z g)²,  where u are the
    crude rates, w the weights and Δ^z g the z-th differences of g across ages. The first part
    keeps the curve close to the data, the second keeps it smooth, and ``h`` sets the balance
    between the two. Check the signs of the residuals before adopting a graduation.

    Parameters
    ----------
    crude : Series or DataFrame
        The crude rates: a Series of qx (the probability of dying within the year) indexed by
        age, or a DataFrame with an age column and deaths and exposure columns (or a qx column),
        read as :func:`qx` reads a frame.
    weights : sequence of float, optional
        One weight per age: how much each crude rate is trusted. Left out: the exposure at each
        age when ``crude`` is a frame with an exposure column, otherwise equal weights. Weights
        are rescaled to average 1, so ``h`` means the same whatever their size.
    h : float, default 100.0
        The smoothing parameter: the larger it is, the smoother the curve and the further it may
        move from the crude rates.
    z : int, default 2
        The order of the differences penalised: 2 penalises curvature (pulls towards a straight
        line), 3 penalises change of curvature (pulls towards a parabola).
    log : bool, default True
        ``True``: graduate log qx, so the graduated rates stay positive (an age with a crude
        rate of 0 gets weight 0). ``False``: graduate qx itself.

    Returns
    -------
    Table
        One row per age: ``age``, ``crude``, ``graduated``, ``residual`` (crude − graduated) and
        ``weight`` (after rescaling).

    Examples
    --------
    >>> g = sc.graduate(sc.makeham(range(30, 90)) * 1.1, h=100)
    >>> g.columns.tolist()
    ['age', 'crude', 'graduated', 'residual', 'weight']
    """
    if isinstance(crude, pd.DataFrame):
        q = qx(None, crude)
        u = q.series()
        if weights is None:
            a = infer(crude, "age")
            e = infer(crude, "exposure", required=False)
            if e:
                w = pd.DataFrame({"a": pd.to_numeric(crude[a], errors="coerce").round(), "e": pd.to_numeric(crude[e], errors="coerce")}).dropna().groupby("a")["e"].sum()
                weights = w.reindex(u.index).fillna(0).to_numpy()
    else:
        u = pd.Series(crude, dtype=float)
    ages = np.asarray(u.index, dtype=float)
    y = u.to_numpy(dtype=float)
    n = y.size
    w = np.ones(n) if weights is None else np.asarray(weights, dtype=float)
    w = np.where(np.isfinite(w) & (w > 0), w, 0.0)
    if log:
        ok = y > 0
        yy = np.where(ok, np.log(np.where(ok, y, 1)), 0.0)
        w = np.where(ok, w, 0.0)
    else:
        yy = y
    w = w / w[w > 0].mean() if (w > 0).any() else w
    K = np.eye(n)
    for _ in range(z):
        K = np.diff(K, axis=0)
    A = np.diag(w) + h * (K.T @ K)
    g = np.linalg.solve(A, w * yy)
    grad = np.exp(g) if log else g
    out = pd.DataFrame({"age": ages.astype(int) if np.all(ages == np.round(ages)) else ages, "crude": y, "graduated": grad, "residual": y - grad,
                        "weight": w})
    return Table(out, title=f"Whittaker–Henderson graduation · h = {h:g}, z = {z}", basis=f"WH(h={h:g}, z={z}){' on log qx' if log else ''}", stage="hard", notes=[
        "Minimises Σ w·(graduated − crude)² + h·Σ(Δᶻ graduated)²: larger h smooths harder; z = 2 penalises curvature, z = 3 penalises change of curvature.",
        "Check the residual signs and a chi-square / runs test before adopting; a graduation that drifts from the crude rates at the old ages is the usual failure.",
    ])


# ── Lee–Carter ──────────────────────────────────────────────────────────────

@dataclass
class LeeCarterResult:
    """A fitted Lee-Carter mortality model: the age pattern, the time index, its drift and the forecast.

    :func:`lee_carter` returns one. The model is log m(x, t) = a_x + b_x·k_t.

    Attributes
    ----------
    ax : pandas.Series
        a_x: the average log rate at each age (indexed by age).
    bx : pandas.Series
        b_x: how strongly each age follows the time index (indexed by age; sums to 1).
    kt : pandas.Series
        k_t: the level of mortality in each fitted year (indexed by year; sums to 0).
    drift : float
        The average yearly change in k_t. Negative when mortality is improving.
    drift_se : float
        The standard error of the drift.
    forecast : Table
        The projection at the headline age: ``year``, ``kt``, ``rate@<age>``, ``lower95``,
        ``upper95``.
    explained : float
        The share (0 to 1) of the variation in the log rates that the first component of the
        singular value decomposition explains.
    """

    ax: pd.Series
    bx: pd.Series
    kt: pd.Series
    drift: float
    drift_se: float
    forecast: Table
    explained: float

    def __repr__(self) -> str:  # pragma: no cover
        return (f"Lee–Carter: {len(self.ax)} ages × {len(self.kt)} years · drift {self.drift:.4f} (se {self.drift_se:.4f}) · "
                f"first SVD component explains {self.explained:.1%}\n" + repr(self.forecast))


@tool
def lee_carter(df: pd.DataFrame, *, year: Optional[str] = None, age: Optional[str] = None, rate: Optional[str] = None,
               horizon: int = 10, headline_age: int = 65) -> LeeCarterResult:
    """Fit the Lee-Carter mortality model to rates by year and age, and project mortality forward.

    The model is log m(x, t) = a_x + b_x·k_t: a_x is the average log rate at age x, k_t the
    level of mortality in year t, and b_x how strongly age x follows it. It is fitted by a
    singular value decomposition (SVD) of the log rates, with the sum of b_x set to 1 and the
    sum of k_t set to 0; k_t is then projected as a random walk with drift.

    Parameters
    ----------
    df : DataFrame
        Rates in long form: one row per year and age. Rates must be positive; an age with a gap
        in any year is left out. At least 3 years and 2 ages are needed.
    year : str, optional
        Name of the calendar-year column. Left out, it is found by name: ``year``,
        ``calendar_year``, ``cal_year``, ``period``, ``yr``.
    age : str, optional
        Name of the age column. Left out, it is found by name: ``age``, ``attained_age``, ``x``
        and similar.
    rate : str, optional
        Name of the rate column: qx (the probability of dying within the year) or the central
        rate mx. Left out, a qx column is found by name (``qx``, ``q_x``, ``mortality``,
        ``mortality_rate``, ``death_rate``), failing that an mx column (``mx``, ``m_x``,
        ``central_rate``, ``hazard``, ``mu``).
    horizon : int, default 10
        The number of years to project beyond the last year of the data.
    headline_age : int, default 65
        The age whose projected rate is tabulated. The nearest fitted age is used when this one
        is not in the data.

    Returns
    -------
    LeeCarterResult
        ``ax``, ``bx`` (Series by age), ``kt`` (Series by year), ``drift`` and ``drift_se`` (the
        yearly change in k_t and its standard error), ``explained`` (the share of the variation
        the first SVD component explains) and ``forecast``, a Table with one row per projected
        year: ``year``, ``kt``, ``rate@<age>`` (the projected rate at the headline age),
        ``lower95`` and ``upper95`` (a 95 % interval from the uncertainty of the drift and the
        year-to-year variation). The forecast's notes give the implied yearly improvement.

    Raises
    ------
    ValueError
        If fewer than 3 years or 2 ages have positive rates in every year.
    """
    y = infer(df, "year", year)
    a = infer(df, "age", age, exclude=[y])
    r = rate or infer(df, "qx", None, required=False, exclude=[y, a]) or infer(df, "mx", None, exclude=[y, a])
    work = pd.DataFrame({"year": pd.to_numeric(df[y], errors="coerce"), "age": pd.to_numeric(df[a], errors="coerce"), "m": pd.to_numeric(df[r], errors="coerce")}).dropna()
    work = work[work["m"] > 0]
    piv = work.pivot_table(index="year", columns="age", values="m", aggfunc="mean")
    piv = piv.dropna(axis=1, how="any")
    if piv.shape[0] < 3 or piv.shape[1] < 2:
        raise ValueError("Lee–Carter needs at least 3 years × 2 ages with positive rates")
    M = np.log(piv.to_numpy())
    ax_ = M.mean(axis=0)
    C = M - ax_
    U, S, Vt = np.linalg.svd(C, full_matrices=False)
    b_raw = Vt[0]
    k_raw = U[:, 0] * S[0]
    s = b_raw.sum()
    bx_ = b_raw / s
    kt_ = k_raw * s
    kt_ = kt_ - kt_.mean()
    explained = float(S[0] ** 2 / np.sum(S ** 2))
    dk = np.diff(kt_)
    drift = float(dk.mean())
    sigma = float(dk.std(ddof=1)) if dk.size > 1 else 0.0
    drift_se = sigma / math.sqrt(dk.size) if dk.size else 0.0
    years = piv.index.to_numpy()
    ages = piv.columns.to_numpy()
    h = np.arange(1, horizon + 1)
    k_fc = kt_[-1] + drift * h
    k_sd = np.sqrt(h * sigma ** 2 + (h * drift_se) ** 2)
    ages_i = ages.astype(int)
    ha = headline_age if headline_age in ages_i else int(ages_i[np.argmin(np.abs(ages_i - headline_age))])
    j = int(np.where(ages_i == ha)[0][0])
    m_now = math.exp(ax_[j] + bx_[j] * kt_[-1])
    m_fc = np.exp(ax_[j] + bx_[j] * k_fc)
    lo = np.exp(ax_[j] + bx_[j] * (k_fc - 1.96 * k_sd * np.sign(bx_[j])))
    hi = np.exp(ax_[j] + bx_[j] * (k_fc + 1.96 * k_sd * np.sign(bx_[j])))
    fc = pd.DataFrame({"year": (years[-1] + h).astype(int), "kt": k_fc, f"rate@{ha}": m_fc, "lower95": np.minimum(lo, hi), "upper95": np.maximum(lo, hi)})
    improvement = 1 - (m_fc[-1] / m_now) ** (1 / horizon)
    t = Table(fc, title=f"Lee–Carter forecast · age {ha} · {horizon}y", basis=f"SVD fit on {len(years)} years × {len(ages)} ages · RWD drift {drift:.4f}", stage="hard", notes=[
        f"log m(x,t) = a_x + b_x·k_t with Σb = 1, Σk = 0; k_t projected as a random walk with drift {drift:.4f} (σ {sigma:.4f}); interval = ±1.96·√(h·σ² + (h·se_drift)²).",
        f"Implied annual improvement at age {ha}: {improvement:.2%} (first component explains {explained:.1%} of the log-rate variance).",
    ])
    return LeeCarterResult(pd.Series(ax_, index=ages_i, name="ax"), pd.Series(bx_, index=ages_i, name="bx"), pd.Series(kt_, index=years.astype(int), name="kt"), drift, drift_se, t, explained)


_EVENT_TOKENS = ("1", "true", "yes", "y", "dead", "died", "event", "claim")


def _event_flag(v: Any, tokens: Tuple[str, ...] = _EVENT_TOKENS) -> int:
    """1 when a cell says the event happened: the number 1 (1, 1.0, True) or one of the words."""
    if isinstance(v, (bool, np.bool_)):
        return int(v)
    if isinstance(v, (int, float, np.integer, np.floating)):
        return 1 if v == 1 else 0
    return 1 if str(v).strip().lower() in tokens else 0


# ── Kaplan–Meier ────────────────────────────────────────────────────────────

@tool
def kaplan_meier(df: pd.DataFrame, *, duration: Optional[str] = None, event: Optional[str] = None, by: Optional[str] = None) -> Table:
    """Estimate a survival curve from observed durations, some of them cut short (the Kaplan-Meier estimator).

    Each row is one life or policy: how long it was observed, and whether the observation ended
    with the event (a death, a claim, a lapse) or was censored (still alive or in force when
    observation stopped). The estimate of surviving beyond time t is the product, over the event
    times up to t, of (1 − d/n), with d the events at that time and n the number still at risk
    just before it. Censored rows count in n until they leave.

    Parameters
    ----------
    df : DataFrame
        One row per life or policy.
    duration : str, optional
        Name of the column of time observed, in any one unit (years, months, days). Left out, it
        is found by name: ``duration``, ``time``, ``t``, ``survival_time``, ``policy_duration``,
        ``tenure``.
    event : str, optional
        Name of the column saying whether the event happened. The values ``1``, ``true``,
        ``yes``, ``y``, ``dead``, ``died``, ``event``, ``claim`` and ``lapsed`` (capitals
        ignored) count as the event; anything else counts as censored. Left out, the column is
        found by name: ``event``, ``status``, ``died``, ``death``, ``claimed``, ``lapsed``.
    by : str, optional
        Name of a column to split by: one curve per value.

    Returns
    -------
    Table
        One row per time at which an event happened (per value of ``by`` when given, in a first
        column of that name), with the columns

        - ``time``: the event time;
        - ``at_risk``: the number still under observation just before it;
        - ``events``: the number of events at that time;
        - ``censored``: the number censored at exactly that time;
        - ``S``: the estimated probability of surviving beyond that time;
        - ``se``: the standard error of S (Greenwood's formula);
        - ``lower95``, ``upper95``: 95 % confidence bounds for S, worked on the log(−log S)
          scale so that they stay between 0 and 1.

    Examples
    --------
    >>> d = pd.DataFrame({"time": [1, 2, 2, 3, 5, 8, 8, 9], "status": [1, 1, 0, 1, 0, 1, 1, 0]})
    >>> sc.kaplan_meier(d)["S"].round(3).tolist()
    [0.875, 0.75, 0.6, 0.2]
    """
    d = infer(df, "duration", duration)
    e = infer(df, "event", event, exclude=[d])
    work = pd.DataFrame({"t": pd.to_numeric(df[d], errors="coerce"), "e": df[e].map(lambda v: _event_flag(v, _EVENT_TOKENS + ("lapsed",)))})
    if by:
        work["g"] = df[by].values
    work = work.dropna(subset=["t"])
    frames = []
    for g, sub in (work.groupby("g") if by else [("all", work)]):
        sub = sub.sort_values("t")
        times = np.unique(sub.loc[sub["e"] == 1, "t"])
        n_at = len(sub)
        S, var_acc = 1.0, 0.0
        rows = []
        for tt in times:
            at_risk = int((sub["t"] >= tt).sum())
            d_t = int(((sub["t"] == tt) & (sub["e"] == 1)).sum())
            c_t = int(((sub["t"] == tt) & (sub["e"] == 0)).sum())
            S *= 1 - d_t / at_risk
            if at_risk - d_t > 0:
                var_acc += d_t / (at_risk * (at_risk - d_t))
            se = S * math.sqrt(var_acc)
            if 0 < S < 1:
                z = 1.96 * math.sqrt(var_acc) / abs(math.log(S))
                lo, hi = S ** math.exp(z), S ** math.exp(-z)
            else:
                lo = hi = S
            rows.append({"time": tt, "at_risk": at_risk, "events": d_t, "censored": c_t, "S": S, "se": se, "lower95": lo, "upper95": hi})
        f = pd.DataFrame(rows)
        if by:
            f.insert(0, by, g)
        frames.append(f)
    out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return Table(out, title="Kaplan–Meier survival" + (f" by {by}" if by else ""), basis=f"{d} / {e}", stage="hard", notes=[
        "S(t) = Π (1 − d_j/n_j) over event times ≤ t; SE by Greenwood; 95 % bounds on the log(−log S) scale.",
    ])


# ── exposure ────────────────────────────────────────────────────────────────

@tool
def exposure(df: pd.DataFrame, start: str, end: str, *, birth: Optional[str] = None, age_col: Optional[str] = None, event: Optional[str] = None,
             by_year: bool = False, age_basis: str = "last") -> Table:
    """Compute the central exposure to risk by age from policy start and end dates: the policy-years lived at each age, with the deaths.

    The time between each policy's start and end is cut at its birthdays, and each piece is
    added to the whole age the life had then (age last birthday). With an ``event`` column, a
    death is counted at the age at exit. Deaths over exposure is then a central rate of
    mortality, which :func:`mx_to_qx` turns into qx.

    Parameters
    ----------
    df : DataFrame
        One row per policy or life.
    start : str
        Name of the column with the date observation starts (a date, or text pandas can read as
        one).
    end : str
        Name of the column with the date observation ends: death, exit or the end of the study.
        A row with a missing date, or whose end is not after its start, is left out.
    birth : str, optional
        Name of the date-of-birth column. Age at the start is then (start − birth) in days /
        365.25.
    age_col : str, optional
        Name of the column of age at the start date (it may be fractional), used when ``birth``
        is not given. Left out, it is found by name: ``age``, ``age_at_entry``, ``issue_age`` and
        similar.
    event : str, optional
        Name of the column saying whether observation ended in death: ``1``, ``true``, ``yes``,
        ``y``, ``dead``, ``died``, ``event`` and ``claim`` (capitals ignored) count as a death,
        anything else does not. Left out, no deaths are counted.
    by_year : bool, default False
        ``True``: split the exposure by calendar year as well, adding a ``year`` column. Each
        piece between two birthdays goes to the calendar year in which it starts.
    age_basis : str, default "last"
        The age definition. Only age last birthday is implemented, and the argument has no
        effect.

    Returns
    -------
    Table
        One row per age (per age and year with ``by_year``): ``age``, ``year`` (with
        ``by_year``), ``exposure`` (policy-years), ``deaths`` and ``crude_qx`` (deaths /
        exposure, a central rate).

    Examples
    --------
    >>> d = pd.DataFrame({"start": ["2020-01-01"], "end": ["2022-01-01"], "age": [40.5], "died": [1]})
    >>> sc.exposure(d, "start", "end", event="died")["exposure"].round(2).tolist()
    [0.5, 1.0, 0.5]
    """
    s = pd.to_datetime(df[start], errors="coerce")
    e = pd.to_datetime(df[end], errors="coerce")
    if birth:
        b = pd.to_datetime(df[birth], errors="coerce")
        age0 = (s - b).dt.days / 365.25
    else:
        a = infer(df, "age", age_col)
        age0 = pd.to_numeric(df[a], errors="coerce").astype(float)
    ev = df[event].map(_event_flag) if event else pd.Series(0, index=df.index)
    rows: Dict[Tuple[int, int], List[float]] = {}
    for i in df.index:
        if pd.isna(s[i]) or pd.isna(e[i]) or pd.isna(age0[i]) or e[i] <= s[i]:
            continue
        t0 = 0.0
        total = (e[i] - s[i]).days / 365.25
        age_now = float(age0[i])
        while t0 < total - 1e-9:
            a_int = int(math.floor(age_now + 1e-9))
            to_next_age = (a_int + 1) - age_now
            step = min(to_next_age, total - t0)
            yr = (s[i] + pd.Timedelta(days=t0 * 365.25)).year if by_year else 0
            key = (a_int, yr)
            rec = rows.setdefault(key, [0.0, 0.0])
            rec[0] += step
            t0 += step
            age_now += step
        if ev[i] == 1:
            a_end = int(math.floor(age_now - 1e-9))
            yr = e[i].year if by_year else 0
            rows.setdefault((a_end, yr), [0.0, 0.0])[1] += 1
    out = pd.DataFrame([{"age": k[0], **({"year": k[1]} if by_year else {}), "exposure": v[0], "deaths": v[1]} for k, v in sorted(rows.items())])
    if not out.empty:
        out["crude_qx"] = np.where(out["exposure"] > 0, out["deaths"] / out["exposure"], np.nan)
    return Table(out, title="Central exposure by age" + (" × year" if by_year else ""), basis="policy-years, age last birthday", stage="hard", notes=[
        "Exposure in policy-years split at each birthday; deaths are allocated to the age at exit. Crude qx = deaths / exposure is a central rate (m_x); convert with q = m/(1 + m/2) if an initial rate is needed.",
    ])


# ── BasicTerm projection (lifelib basiclife port) ──────────────────────────

@dataclass
class BasicTermAssumptions:
    """Hold the assumptions of the BasicTerm projection: mortality, lapses, expenses, discounting, and the dials the solvency stresses turn.

    The defaults are Scelo's ILLUSTRATIVE basis, the one Scelo IDE uses. They are not a priced
    or published basis: replace them before relying on a figure. Change any of them by name, as
    in ``BasicTermAssumptions(lapse_rate=0.08)``.

    Parameters
    ----------
    mort_A : float, default 0.00022
        Annual mortality is q(x) = A + B·c^x at age x, kept between 0 and 0.95. This is A.
    mort_B : float, default 2.7e-06
        B of that mortality law.
    mort_c : float, default 1.124
        c of that mortality law.
    lapse_rate : float, default 0.05
        The share of in-force policies that lapse each year (applied month by month).
    expense_acq_pp : float, default 100.0
        The acquisition expense per policy, paid once at issue (only by policies with no
        duration yet).
    expense_maint_pp_mth : float, default 5.0
        The maintenance expense per in-force policy per month.
    disc_rate : float, default 0.03
        The annual effective discount rate for the present values.
    pricing_loading : float, default 1.12
        Used only when the model-point file has no premium column: the monthly premium is then
        sum assured × q(age at entry)/12 × this loading.
    mort_mult : float, default 1.0
        Multiplies every mortality rate (1.15 is the +15 % mortality stress).
    lapse_mult : float, default 1.0
        Multiplies the annual lapse rate.
    mass_lapse : float, default 0.0
        The share of policies that lapse at once at the valuation date (0.4 is 40 %).
    expense_mult : float, default 1.0
        Multiplies both expenses.
    expense_inflation : float, default 0.0
        The yearly growth of the maintenance expense (0.01 is 1 % a year).
    cat_add : float, default 0.0
        Added to the annual mortality rate in the first 12 months (the catastrophe stress).
    premium_mult : float, default 1.0
        Multiplies every premium (2 doubles them).
    """

    mort_A: float = 0.00022
    mort_B: float = 2.7e-6
    mort_c: float = 1.124
    lapse_rate: float = 0.05
    expense_acq_pp: float = 100.0
    expense_maint_pp_mth: float = 5.0
    disc_rate: float = 0.03
    pricing_loading: float = 1.12
    mort_mult: float = 1.0
    lapse_mult: float = 1.0
    mass_lapse: float = 0.0
    expense_mult: float = 1.0
    expense_inflation: float = 0.0
    cat_add: float = 0.0
    premium_mult: float = 1.0


@tool
def basicterm(mp: pd.DataFrame, assumptions: Optional[BasicTermAssumptions] = None, *, max_months: int = 1200) -> Table:
    """Project a book of term-life policies month by month: premiums, claims, expenses and policies in force, with their present values.

    It follows lifelib's BasicTerm_ME model, in plain numpy, on Scelo's ILLUSTRATIVE
    assumptions. Each model point runs from its present duration to the end of its term. Every
    month some policyholders die (their sum assured is paid as a claim), some of the others
    lapse, and those in force pay a premium and cost a maintenance expense; a policy at issue
    also costs an acquisition expense.

    Parameters
    ----------
    mp : DataFrame
        The model-point file: one row per policy, or per group of identical policies. Its
        columns are found by name (capitals and punctuation ignored):

        - age at entry (``age_at_entry``, ``age``, ``issue_age``): needed;
        - sum assured per policy (``sum_assured``, ``sa``, ``face_amount``, ``benefit``,
          ``sum_insured``): needed;
        - policy term in years (``policy_term``, ``term``, ``term_years``): needed;
        - number of policies the row stands for (``policy_count``, ``count``, ``n``,
          ``policies``): 1 when there is no such column;
        - months already in force (``duration_mth``, ``duration_months``, ``duration``,
          ``dur_mth``, ``elapsed_mth``): 0 when there is no such column;
        - monthly premium per policy (``premium_pp``, ``premium``, ``monthly_premium``,
          ``prem``; a column whose name contains ``annual`` or ends in ``_pa`` is divided by
          12). Without a premium column the premium is sum assured × q(age at entry)/12 ×
          ``pricing_loading``.

        A row with a missing or non-positive age, sum assured or term is dropped, and the notes
        say how many were. A sex column is not used: mortality is the same for everyone.
    assumptions : BasicTermAssumptions, optional
        The basis. Left out: the illustrative defaults of :class:`BasicTermAssumptions`.
    max_months : int, default 1200
        The most months projected.

    Returns
    -------
    Table
        One row per month with the columns

        - ``month``: 0 for the first month;
        - ``premiums``, ``claims``, ``expenses``: the cash flows of the month, for the whole book;
        - ``net_cf``: premiums − claims − expenses;
        - ``discount``: the discount factor at ``disc_rate``;
        - ``pv_net_cf``: net_cf × discount;
        - ``inforce_policies``, ``inforce_sum_assured``: the policies and the sum assured in
          force at the start of the month.

        ``attrs`` holds ``pv`` (a dict of the present values of ``premiums``, ``claims``,
        ``expenses`` and ``net``), ``break_even_month`` (the first month by which the running
        total of undiscounted net cash flow is no longer negative, or ``None``), ``assumptions`` and
        ``model_points`` (the rows used). The notes repeat the present values and the basis.

    Examples
    --------
    >>> bt = sc.basicterm(sc.sample("lifelib-mp"))
    >>> round(bt.attrs["pv"]["premiums"])
    830657
    """
    return _basicterm_core(mp, assumptions or BasicTermAssumptions(), max_months)


def _basicterm_core(mp: pd.DataFrame, asm: BasicTermAssumptions, max_months: int = 1200) -> Table:
    """The projection itself (not audited: scr_life / csm call it many times)."""
    a = infer(mp, "age", None)
    sa = infer(mp, "sum_assured", None)
    tm = infer(mp, "policy_term", None, exclude=[a])
    cnt = infer(mp, "count", None, required=False)
    dur = next((c for c in mp.columns if str(c).lower().replace("_", "") in ("durationmth", "durationmonths", "duration", "durmth", "elapsedmth")), None)
    prem = infer(mp, "premium", None, required=False)
    age0 = pd.to_numeric(mp[a], errors="coerce").to_numpy(dtype=float)
    sum_assured = pd.to_numeric(mp[sa], errors="coerce").to_numpy(dtype=float)
    term_y = pd.to_numeric(mp[tm], errors="coerce").to_numpy(dtype=float)
    count = pd.to_numeric(mp[cnt], errors="coerce").fillna(1).to_numpy(dtype=float) if cnt else np.ones(len(mp))
    duration = pd.to_numeric(mp[dur], errors="coerce").fillna(0).to_numpy(dtype=float) if dur else np.zeros(len(mp))
    ok = np.isfinite(age0) & np.isfinite(sum_assured) & np.isfinite(term_y) & (age0 > 0) & (sum_assured > 0) & (term_y > 0)
    dropped = int((~ok).sum())
    age0, sum_assured, term_y, count, duration = age0[ok], sum_assured[ok], term_y[ok], count[ok], duration[ok]
    n = age0.size
    if n == 0:
        raise ValueError("no usable model points: need age_at_entry, sum_assured and policy_term > 0")

    def q_annual(x: np.ndarray) -> np.ndarray:
        return np.clip((asm.mort_A + asm.mort_B * asm.mort_c ** x) * asm.mort_mult, 0, 0.95)

    if prem:
        premium_pp = pd.to_numeric(mp.loc[ok, prem], errors="coerce").fillna(0).to_numpy(dtype=float)
        if "annual" in str(prem).lower() or str(prem).lower().endswith("_pa"):
            premium_pp = premium_pp / 12
        source = "model-point file"
    else:
        premium_pp = np.maximum(sum_assured * (q_annual(age0) / 12) * asm.pricing_loading, 0.01)
        source = "SA × q(x0)/12 × loading"
    premium_pp = premium_pp * asm.premium_mult
    term_m = np.floor(term_y * 12) - duration
    horizon = int(min(max_months, max(1, np.nanmax(term_m))))
    lapse_m = 1 - (1 - min(max(asm.lapse_rate * asm.lapse_mult, 0.0), 0.999)) ** (1 / 12)
    pols = count.astype(float) * (1 - asm.mass_lapse)
    prem_cf = np.zeros(horizon)
    claim_cf = np.zeros(horizon)
    exp_cf = np.zeros(horizon)
    net_cf = np.zeros(horizon)
    inforce_sa = np.zeros(horizon)
    inforce_pols = np.zeros(horizon)
    disc = (1 + asm.disc_rate) ** (-np.arange(horizon) / 12)
    for t in range(horizon):
        active = (t < term_m) & (pols > 1e-8)
        if not active.any():
            prem_cf, claim_cf, exp_cf, net_cf = prem_cf[:t], claim_cf[:t], exp_cf[:t], net_cf[:t]
            inforce_sa, inforce_pols = inforce_sa[:t], inforce_pols[:t]
            disc = disc[:t]
            break
        inforce_sa[t] = float(np.sum(np.where(active, pols * sum_assured, 0.0)))
        inforce_pols[t] = float(np.sum(np.where(active, pols, 0.0)))
        age_now = age0 + (duration + t) / 12
        qa = q_annual(age_now) + (asm.cat_add if t < 12 else 0.0)
        qm = 1 - (1 - np.clip(qa, 0, 0.999)) ** (1 / 12)
        pd_ = np.where(active, pols * qm, 0.0)
        pl = np.where(active, (pols - pd_) * lapse_m, 0.0)
        claims = pd_ * sum_assured
        prems = np.where(active, pols * premium_pp, 0.0)
        acq = np.where(active & (t == 0) & (duration == 0), asm.expense_acq_pp * asm.expense_mult * pols, 0.0)
        infl = (1 + asm.expense_inflation) ** (t // 12)
        exps = acq + np.where(active, pols * asm.expense_maint_pp_mth * asm.expense_mult * infl, 0.0)
        prem_cf[t], claim_cf[t], exp_cf[t] = prems.sum(), claims.sum(), exps.sum()
        net_cf[t] = prem_cf[t] - claim_cf[t] - exp_cf[t]
        pols = np.where(active, pols - pd_ - pl, pols)
    out = pd.DataFrame({"month": np.arange(len(net_cf)), "premiums": prem_cf, "claims": claim_cf, "expenses": exp_cf, "net_cf": net_cf,
                        "discount": disc, "pv_net_cf": net_cf * disc, "inforce_policies": inforce_pols, "inforce_sum_assured": inforce_sa})
    pv = {k: float((v * disc).sum()) for k, v in (("premiums", prem_cf), ("claims", claim_cf), ("expenses", exp_cf), ("net", net_cf))}
    cum = np.cumsum(net_cf)
    be = next((int(t) for t in range(1, len(cum)) if cum[t] >= 0), None)
    t = Table(out, title=f"BasicTerm projection · {n:,} model points · {len(net_cf)} months", basis=f"lifelib basiclife/BasicTerm_ME semantics · premiums: {source}", stage="hard", notes=[
        f"PV net cash flow {pv['net']:,.0f} = premiums {pv['premiums']:,.0f} − claims {pv['claims']:,.0f} − expenses {pv['expenses']:,.0f} at {asm.disc_rate:.1%} p.a.; break-even month {be if be is not None else 'never'}.",
        f"Makeham q = clamp(A + B·cˣ, 0, 0.95) with A = {asm.mort_A}, B = {asm.mort_B}, c = {asm.mort_c}; lapse {asm.lapse_rate:.0%} p.a.; acquisition {asm.expense_acq_pp:g} per policy at issue, maintenance {asm.expense_maint_pp_mth:g} per policy-month. Illustrative assumptions, not a priced basis.",
    ] + ([f"{dropped} model points dropped (missing or non-positive age / sum assured / term)."] if dropped else []))
    t.attrs["pv"] = pv
    t.attrs["break_even_month"] = be
    t.attrs["assumptions"] = asm
    t.attrs["model_points"] = n
    return t


# ── Solvency II life SCR and IFRS 17 CSM on the BasicTerm projection ───────

SII_LIFE_SHOCKS: Dict[str, float] = {
    "mortality": 0.15,        # +15 % on every qx
    "longevity": -0.20,       # −20 % on every qx
    "lapse_up": 0.50,         # +50 % on the lapse rate
    "lapse_down": -0.50,      # −50 % on the lapse rate
    "lapse_mass": 0.40,       # 40 % of policies lapse at once
    "expense": 0.10,          # +10 % expenses
    "expense_inflation": 0.01,  # +1 % p.a. expense inflation
    "cat": 0.0015,            # +0.15 % absolute mortality in year 1
}
"""The Solvency II standard-formula stresses for life underwriting risk that :func:`scr_life` applies (Delegated Regulation (EU) 2015/35, Articles 137 to 143).

Keys: ``mortality`` (+15 % on every mortality rate), ``longevity`` (−20 % on every mortality rate),
``lapse_up`` and ``lapse_down`` (+50 % and −50 % on the lapse rate), ``lapse_mass`` (40 % of policies
lapse at once), ``expense`` (+10 % on expenses), ``expense_inflation`` (1 % a year more expense
inflation) and ``cat`` (0.0015 added to mortality rates in the first year: the catastrophe stress).
"""


def _bel(mp: pd.DataFrame, asm: "BasicTermAssumptions", **kw: Any) -> float:
    """Best-estimate liability of the book: PV(claims + expenses) − PV(premiums) from the BasicTerm projection."""
    from dataclasses import replace as _replace

    pv = _basicterm_core(mp, _replace(asm, **kw)).attrs["pv"]
    return pv["claims"] + pv["expenses"] - pv["premiums"]


@tool
def scr_life(mp: pd.DataFrame, assumptions: Optional[BasicTermAssumptions] = None, *, shocks: Optional[Dict[str, float]] = None,
             corr: Optional[pd.DataFrame] = None) -> Table:
    """Compute the Solvency II standard-formula solvency capital requirement (SCR) for the life underwriting risk of a term-life book.

    The SCR is the capital needed to withstand a loss expected once in 200 years. For each
    sub-risk the BasicTerm projection (:func:`basicterm`) is run again under the prescribed
    stress, and the capital charge is the rise in the best-estimate liability (BEL: the present
    value of claims and expenses less that of premiums), never less than zero. The charges are
    then combined with the standard-formula correlation matrix, SCR = √(vᵀ·ρ·v), which comes to
    less than their sum: the difference is the diversification benefit.

    The stresses (``SII_LIFE_SHOCKS``): mortality rates +15 %; longevity, mortality rates
    −20 %; lapse, the worst of lapse rates +50 %, lapse rates −50 % and 40 % of policies lapsing
    at once; expenses +10 % with 1 % a year more inflation; catastrophe, 0.0015 added to
    mortality rates in the first year. Disability and revision risk do not arise on term
    assurance and are 0. The projection basis is illustrative: replace the assumptions before
    relying on the figure.

    Parameters
    ----------
    mp : DataFrame
        The model-point file, as :func:`basicterm` reads it.
    assumptions : BasicTermAssumptions, optional
        The basis before stress. Left out: the illustrative defaults.
    shocks : dict, optional
        Stresses to use in place of the standard ones, by key: ``mortality``, ``longevity``,
        ``lapse_up``, ``lapse_down``, ``lapse_mass``, ``expense``, ``expense_inflation``,
        ``cat``. A key left out keeps its standard value.
    corr : DataFrame, optional
        The correlation matrix between the sub-risks, with their names on rows and columns.
        Left out: the Solvency II life matrix (``SII_LIFE_CORR``).

    Returns
    -------
    Table
        Indexed by sub-risk (``mortality``, ``longevity``, ``disability``, ``lapse``,
        ``expense``, ``revision``, ``cat``), then the rows ``sum`` (the charges added up),
        ``SCR`` and ``diversification`` (SCR − sum). Columns: ``charge`` (the capital charge),
        ``marginal`` (the sub-risk's contribution to the SCR after diversification) and
        ``share`` (that contribution as a share of the SCR).

        ``attrs`` holds ``scr``, ``bel`` (before stress), ``charges`` (a dict), ``lapse`` (the
        three lapse results, ``up``, ``down`` and ``mass``) and ``shocks`` (the stresses used).

    Examples
    --------
    >>> s = sc.scr_life(sc.sample("lifelib-mp"))
    >>> round(s.attrs["scr"])
    687741
    """
    from ._audit import _ENABLED, enable_audit
    from .risk import SII_LIFE_CORR, aggregate_scr

    asm = assumptions or BasicTermAssumptions()
    sh = dict(SII_LIFE_SHOCKS)
    if shocks:
        sh.update(shocks)
    base = _bel(mp, asm)
    lapse = {
        "up": _bel(mp, asm, lapse_mult=asm.lapse_mult * (1 + sh["lapse_up"])) - base,
        "down": _bel(mp, asm, lapse_mult=asm.lapse_mult * (1 + sh["lapse_down"])) - base,
        "mass": _bel(mp, asm, mass_lapse=sh["lapse_mass"]) - base,
    }
    worst = max(lapse, key=lambda k: lapse[k])
    charges = {
        "mortality": _bel(mp, asm, mort_mult=asm.mort_mult * (1 + sh["mortality"])) - base,
        "longevity": _bel(mp, asm, mort_mult=asm.mort_mult * (1 + sh["longevity"])) - base,
        "disability": 0.0,
        "lapse": lapse[worst],
        "expense": _bel(mp, asm, expense_mult=asm.expense_mult * (1 + sh["expense"]), expense_inflation=asm.expense_inflation + sh["expense_inflation"]) - base,
        "revision": 0.0,
        "cat": _bel(mp, asm, cat_add=asm.cat_add + sh["cat"]) - base,
    }
    charges = {k: max(float(v), 0.0) for k, v in charges.items()}
    was = _ENABLED
    enable_audit(False)
    try:
        agg = aggregate_scr(charges, corr if corr is not None else SII_LIFE_CORR)
    finally:
        enable_audit(was)
    scr = float(agg.loc["SCR", "charge"])
    t = Table(agg, title=f"Solvency II life SCR · {len(mp):,} model points · BasicTerm projection", stage="hard",
              basis=f"standard-formula shocks on Scelo's illustrative BasicTerm basis · BEL {base:,.0f}",
              notes=[
                  f"SCR_life = {scr:,.0f} (undiversified {sum(charges.values()):,.0f}); BEL (PV outflows − PV premiums) {base:,.0f}. "
                  f"Lapse charge is the worst of up / down / mass: {worst} ({lapse[worst]:,.0f}).",
                  "Charges = ΔBEL under each shock, floored at 0, aggregated with the SII life correlation matrix; disability and revision are 0 for term assurance. "
                  "The projection basis is illustrative: replace the assumptions before relying on the figure.",
              ])
    t.attrs.update(scr=scr, bel=base, charges=charges, lapse=lapse, shocks=sh)
    return t


@tool
def csm(mp: pd.DataFrame, assumptions: Optional[BasicTermAssumptions] = None, *, ra: float = 0.0, ra_of: str = "claims") -> Table:
    """Compute the IFRS 17 contractual service margin (CSM) of a term-life book when the contracts are first recognised, and release it over the years of cover.

    The CSM is the profit a group of insurance contracts is expected to earn, not yet
    recognised: it is set up at the start, so that no profit is shown on day one, and released
    to profit or loss as cover is given. Under the general measurement model (GMM), on the
    BasicTerm projection (:func:`basicterm`):

    - the fulfilment cash flows (FCF) are the present value of claims and expenses, less that
      of premiums, plus the risk adjustment (RA) for non-financial risk;
    - when the FCF are negative (the premiums more than cover the outgo), the CSM at the start
      is −FCF. When they are positive the contracts are onerous: the CSM is 0 and the FCF are
      the loss component, a loss recognised at once;
    - each year a share of the CSM is released in proportion to the coverage units of the year
      (the mean sum assured in force) over the discounted coverage units still to come, and
      interest is added to the rest at the discount rate.

    The bundled sample ``lifelib-mp`` is onerous on the illustrative basis (CSM 0, with a loss
    component); the example below triples the premiums to show a CSM.

    Parameters
    ----------
    mp : DataFrame
        The model-point file, as :func:`basicterm` reads it.
    assumptions : BasicTermAssumptions, optional
        The basis. Left out: the illustrative defaults. Its ``disc_rate`` is the rate at which
        the CSM earns interest.
    ra : float, default 0.0
        The risk adjustment, as a fraction of the amount ``ra_of`` names (0.05 is 5 %). 0 means
        no risk adjustment.
    ra_of : str, default "claims"
        What ``ra`` is a fraction of:

        - ``"claims"``: the present value of claims;
        - ``"outflows"`` (any value other than ``"claims"``): the present value of claims and
          expenses.

    Returns
    -------
    Table
        One row per year of cover with the columns ``year``, ``coverage_units`` (the mean sum
        assured in force in the year), ``csm_open`` (the CSM at the start of the year),
        ``release`` (the amount released to profit or loss), ``accretion`` (the interest added)
        and ``csm_close`` (csm_open − release + accretion).

        ``attrs`` holds ``csm0`` (the CSM at the start), ``loss_component``, ``ra`` (the risk
        adjustment as an amount), ``pv`` (the present values of premiums, claims and expenses)
        and ``fcf``. The first note states the CSM and how it was reached.

    Examples
    --------
    >>> c = sc.csm(sc.sample("lifelib-mp"), sc.BasicTermAssumptions(premium_mult=3), ra=0.05)
    >>> round(c.attrs["csm0"])
    200698
    """
    asm = assumptions or BasicTermAssumptions()
    proj = _basicterm_core(mp, asm)
    pv = proj.attrs["pv"]
    ra_base = pv["claims"] if ra_of == "claims" else pv["claims"] + pv["expenses"]
    ra_amt = ra * ra_base
    fcf = pv["claims"] + pv["expenses"] - pv["premiums"] + ra_amt
    csm0 = max(-fcf, 0.0)
    loss = max(fcf, 0.0)
    cu = proj.groupby(proj["month"] // 12)["inforce_sum_assured"].mean()
    years = cu.index.to_numpy()
    v = 1 / (1 + asm.disc_rate)
    rows = []
    bal = csm0
    for k, y in enumerate(years):
        future = cu.iloc[k:].to_numpy()
        w = future * v ** np.arange(future.size)
        release = bal * (future[0] / w.sum()) if w.sum() > 0 else bal
        accretion = (bal - release) * asm.disc_rate
        close = bal - release + accretion
        rows.append({"year": int(y) + 1, "coverage_units": float(future[0]), "csm_open": bal, "release": release, "accretion": accretion, "csm_close": close})
        bal = close
    out = pd.DataFrame(rows)
    t = Table(out, title=f"IFRS 17 CSM · {len(mp):,} model points · BasicTerm projection", stage="hard",
              basis=f"GMM at initial recognition · RA {ra:.1%} of PV {ra_of} · discount {asm.disc_rate:.1%}",
              notes=[
                  f"CSM₀ = {csm0:,.0f}" + (f" (loss component {loss:,.0f})" if loss > 0 else "") + f": PV premiums {pv['premiums']:,.0f} − PV claims {pv['claims']:,.0f} − PV expenses {pv['expenses']:,.0f} − RA {ra_amt:,.0f}.",
                  "Release_t = CSM_t × CU_t / Σ_{s≥t} CU_s v^{s−t} with coverage units = mean in-force sum assured in the year; accretion at the locked-in rate on the post-release balance. "
                  "Illustrative projection basis; no risk adjustment unless ``ra`` is given.",
              ])
    t.attrs.update(csm0=csm0, loss_component=loss, ra=ra_amt, pv=pv, fcf=fcf)
    return t
