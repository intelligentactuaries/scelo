"""WMTR: the W(M, T, R) survival forecast, ported from the Scelo swarm engine.

W is the wealth, in the widest sense, of a community or an entity (a
village, a pension scheme, a book of business). It is built from three
capitals: M, material capital (money and assets); T, time (the share of
time put into production, plus part of leisure); and R, relational capital
(family ties, religious life and living space). W = M^αM · T^αT · R^αR
evolves year by year under random shocks (Poisson arrivals); a Cox-style
hazard h = h₀·(W/W₀)^−β accumulates into a survival probability; each
simulated (Monte Carlo) path is classified grew / stabilized / declined /
collapsed. This is a line-for-line port of apps/swarm/src/shared/wmtr.ts
(itself ported from intelligentactuaries/nanoeconomics-simulation), down to
the Mulberry32 random stream, so ``wmtr(..., seed=42)`` here gives the
numbers the IDE's forecast card and the swarm's evidence block give.

``wmtr("rural village under a severe drought")`` derives the configuration
from the scenario text the way the IDE's forecast family does (word-bounded
cue matching, FNV-1a seed), then runs it. ``wmtr(df)`` reads a scenario row
(the ``wmtr-scenarios`` sample). Pass any parameter by name to override.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from ._audit import tool
from ._table import Table

__all__ = [
    "WmtrParams", "DEFAULT_WMTR_PARAMS", "wmtr", "run_wmtr", "derive_config", "apply_intervention", "driver_contributions",
    "dominant_driver", "classify", "sensitivity", "mulberry32", "WmtrResult", "SHOCK_PARAMS", "INTERVENTION_PARAMS",
]

# ── RNG (Mulberry32, bit-exact with the TypeScript) ───────────────────────

_M32 = 0xFFFFFFFF


def _imul(a: int, b: int) -> int:
    return (a * b) & _M32


def mulberry32(seed: int) -> Callable[[], float]:
    """Make the random number generator the forecast uses (Mulberry32), so a seed gives the same numbers here as in Scelo IDE and the swarm.

    Mulberry32 is a small, fast generator with a 32-bit state. It is
    exported so a simulation of your own can share the forecast's stream.

    Parameters
    ----------
    seed : int
        Any integer; only its lowest 32 bits are used.

    Returns
    -------
    callable
        A function with no arguments. Each call returns the next number of
        the stream, uniform on [0, 1).

    Examples
    --------
    >>> import scelo as sc
    >>> rand = sc.mulberry32(42)
    >>> rand()
    0.6011037519201636
    """
    s = int(seed) & _M32

    def rand() -> float:
        nonlocal s
        s = (s + 0x6D2B79F5) & _M32
        t = s
        t = _imul(t ^ (t >> 15), t | 1)
        t ^= (t + _imul(t ^ (t >> 7), t | 61)) & _M32
        t &= _M32
        return ((t ^ (t >> 14)) & _M32) / 4294967296

    return rand


def _gauss(rand: Callable[[], float], mu: float = 0.0, sigma: float = 1.0) -> float:
    u1 = max(rand(), 1e-12)
    u2 = rand()
    return mu + sigma * math.sqrt(-2 * math.log(u1)) * math.cos(2 * math.pi * u2)


def _poisson(rand: Callable[[], float], lam: float) -> int:
    L = math.exp(-lam)
    k = 0
    p = 1.0
    while True:
        k += 1
        p *= rand()
        if p <= L:
            break
    return k - 1


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


# ── wealth, spatial, relational ─────────────────────────────────────────

def _compute_w(M: float, T: float, R: float, aM: float, aT: float, aR: float) -> float:
    return max(M, 1e-9) ** aM * max(T, 1e-9) ** aT * max(R, 1e-9) ** aR


_SPATIAL_PEAK, _SPATIAL_K, _SPATIAL_LOW, _SPATIAL_HIGH = 250.0, 0.015 * 3, 100.0, 400.0


def _spatial_r(sqft: float) -> float:
    if sqft < 0:
        return 0.0
    left = 1 / (1 + math.exp(-_SPATIAL_K * (sqft - _SPATIAL_LOW)))
    right = 1 - 1 / (1 + math.exp(-_SPATIAL_K * (sqft - _SPATIAL_HIGH)))
    raw = left * right
    pk_left = 1 / (1 + math.exp(-_SPATIAL_K * (_SPATIAL_PEAK - _SPATIAL_LOW)))
    pk_right = 1 - 1 / (1 + math.exp(-_SPATIAL_K * (_SPATIAL_PEAK - _SPATIAL_HIGH)))
    peak = pk_left * pk_right
    return 0.0 if peak <= 0 else _clamp(raw / peak, 0, 1)


def _compute_r(family: float, religion: float, sqft: float, wF: float, wRel: float, wS: float) -> float:
    total = wF + wRel + wS
    t = total if total > 0 else 1.0
    return (wF / t) * family + (wRel / t) * religion + (wS / t) * _spatial_r(sqft)


# ── shocks ────────────────────────────────────────────────────────────────

#: The three shock environments, keyed ``"mild"``, ``"moderate"`` and ``"severe"``. In each: ``lam`` is the expected number
#: of shocks a year (the Poisson rate); ``mu`` and ``sd`` are the mean and standard deviation of a shock's severity, the
#: fraction of the hit capital that is lost (Normal, clipped to 0.01 to 0.9); ``pLocal``, ``pRegional``, ``pGlobal`` and
#: ``pIdio`` are the engine's probabilities of a local, regional, global or idiosyncratic shock, carried for the swarm's
#: multi-community runs and not used by the single-community forecast here.
SHOCK_PARAMS: Dict[str, Dict[str, float]] = {
    "mild": {"lam": 0.10, "mu": 0.08, "sd": 0.04, "pLocal": 0.35, "pRegional": 0.10, "pGlobal": 0.02, "pIdio": 0.53},
    "moderate": {"lam": 0.25, "mu": 0.15, "sd": 0.08, "pLocal": 0.35, "pRegional": 0.20, "pGlobal": 0.05, "pIdio": 0.40},
    "severe": {"lam": 0.45, "mu": 0.25, "sd": 0.12, "pLocal": 0.30, "pRegional": 0.30, "pGlobal": 0.15, "pIdio": 0.25},
}
_TARGET_WEIGHTS = [("material", 0.35), ("time", 0.2), ("family", 0.15), ("religion", 0.1), ("meaning_crisis", 0.1), ("combined", 0.1)]


def _pick_target(rand: Callable[[], float]) -> str:
    r = rand()
    for target, w in _TARGET_WEIGHTS:
        r -= w
        if r <= 0:
            return target
    return "material"


def _single_shocks(rand: Callable[[], float], env: str) -> List[Tuple[str, float]]:
    p = SHOCK_PARAMS[env]
    n = _poisson(rand, p["lam"])
    out = []
    for _ in range(n):
        sev = _clamp(_gauss(rand, p["mu"], p["sd"]), 0.01, 0.9)
        out.append((_pick_target(rand), sev))
    return out


# ── parameters ────────────────────────────────────────────────────────────

@dataclass
class WmtrParams:
    """Hold every setting of one W(M, T, R) forecast: the weights of the three capitals, how time is spent, the shock environment, the outcome thresholds and the size of the simulation.

    W is wealth in the widest sense; M is material capital, T is time and R
    is relational capital. The defaults are the engine's
    (DEFAULT_WMTR_SINGLE_PARAMS); ``WmtrParams()`` gives them all, and
    ``dataclasses.replace(p, shock="severe")`` a changed copy.

    Attributes
    ----------
    population : float, default 500
        Number of residents. Informational: the forecast does not use it.
    sqftPerResident : float, default 300
        Living space per resident, in square feet. It feeds the spatial
        part of R, which is highest around 250 and falls away below 100 and
        above 400.
    alphaM, alphaT, alphaR : float, default 0.4, 0.3, 0.3
        The weights (Cobb-Douglas exponents) of material capital, time and
        relational capital in W = M^alphaM · T^alphaT · R^alphaR. They are
        rescaled to sum to 1 when the forecast runs.
    wF, wRel, wS : float, default 0.4, 0.3, 0.3
        The weights of family, religion and living space inside R. They are
        rescaled to sum to 1.
    pProduction, pFamily, pReligion, pSpatial, pLeisure : float, default 0.4, 0.25, 0.15, 0.1, 0.1
        How time is shared out between production, family, religion, the
        home and leisure. They are rescaled to sum to 1. T is the
        production share plus 0.3 of the leisure share; time given to
        family and religion builds those two parts of R.
    initFamily, initReligion : float, default 0.7, 0.6
        The starting levels of family capital and religious capital, each
        between 0 and 1.
    shock : str, default "moderate"
        The shock environment: ``"mild"``, ``"moderate"`` or ``"severe"``
        (how often shocks arrive and how hard they hit; see
        ``SHOCK_PARAMS``).
    collapse : float, default 0.3
        A path has collapsed when W stays below this fraction of its
        starting value for ``recovery`` years in a row.
    recovery : int, default 5
        The number of consecutive years below the collapse level that makes
        a collapse.
    growth : float, default 0.2
        A path grew when it ends more than this fraction above its starting
        W (0.2 is 20 % up).
    stability : float, default 0.1
        A path declined when it ends more than this fraction below its
        starting W; between the two it stabilized.
    horizon : int, default 30
        Years simulated.
    nPaths : int, default 200
        Number of simulated (Monte Carlo) paths.
    seed : int, default 42
        Seed of the random number generator (Mulberry32); the same seed
        gives the same forecast.
    """

    population: float = 500
    sqftPerResident: float = 300
    alphaM: float = 0.4
    alphaT: float = 0.3
    alphaR: float = 0.3
    wF: float = 0.4
    wRel: float = 0.3
    wS: float = 0.3
    pProduction: float = 0.4
    pFamily: float = 0.25
    pReligion: float = 0.15
    pSpatial: float = 0.1
    pLeisure: float = 0.1
    initFamily: float = 0.7
    initReligion: float = 0.6
    shock: str = "moderate"
    collapse: float = 0.3
    recovery: int = 5
    growth: float = 0.2
    stability: float = 0.1
    horizon: int = 30
    nPaths: int = 200
    seed: int = 42


#: The engine's default parameters: ``WmtrParams()`` with nothing changed.
DEFAULT_WMTR_PARAMS = WmtrParams()
#: The parameters a council intervention may shift (the ``param`` choices of ``apply_intervention``).
INTERVENTION_PARAMS = ["alphaM", "alphaT", "alphaR", "wF", "wRel", "wS", "pProduction", "pFamily", "pReligion", "pSpatial", "pLeisure", "initFamily", "initReligion", "shock"]

_H0, _BETA_W = 0.02, 2.0


def classify(w_hist: Sequence[float], w0: float, collapse: float = 0.3, recovery: int = 5, growth: float = 0.2, stability: float = 0.1) -> str:
    """Label one wealth path with its outcome: collapsed, grew, declined or stabilized.

    The tests are applied in this order:

    * ``"collapsed"``: wealth stayed below ``collapse`` × ``w0`` for
      ``recovery`` years in a row at any point of the path;
    * ``"grew"``: the last value is above ``w0`` × (1 + ``growth``);
    * ``"declined"``: the last value is below ``w0`` × (1 − ``stability``);
    * ``"stabilized"``: anything else.

    Parameters
    ----------
    w_hist : sequence of float
        Wealth W by year, year 0 first.
    w0 : float
        The starting wealth the path is compared with.
    collapse : float, default 0.3
        The collapse level as a fraction of ``w0``.
    recovery : int, default 5
        Consecutive years below the collapse level that make a collapse.
    growth : float, default 0.2
        The rise over ``w0``, as a fraction, beyond which the path grew.
    stability : float, default 0.1
        The fall below ``w0``, as a fraction, beyond which the path
        declined.

    Returns
    -------
    str
        ``"collapsed"``, ``"grew"``, ``"declined"`` or ``"stabilized"``.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.classify([1, 1.1, 1.3], 1)
    'grew'
    """
    run = 0
    for w in w_hist:
        if w < collapse * w0:
            run += 1
            if run >= recovery:
                return "collapsed"
        else:
            run = 0
    wT = w_hist[-1]
    if wT > w0 * (1 + growth):
        return "grew"
    if wT < w0 * (1 - stability):
        return "declined"
    return "stabilized"


def _normalize_five(p: Sequence[float]) -> List[float]:
    total = sum(p)
    return [x / total for x in p] if total > 0 else [0.2] * 5


def _run_one_path(p: WmtrParams, rand: Callable[[], float]) -> Dict[str, Any]:
    dt = 1.0
    pProd, pFam, pRel, pSp, pLeis = _normalize_five([p.pProduction, p.pFamily, p.pReligion, p.pSpatial, p.pLeisure])
    a_sum = (p.alphaM + p.alphaT + p.alphaR) or 1
    aM, aT, aR = p.alphaM / a_sum, p.alphaT / a_sum, p.alphaR / a_sum
    M = 1.0
    family = _clamp(p.initFamily, 0, 1)
    religion = _clamp(p.initReligion, 0, 1)
    sqft = p.sqftPerResident
    Teff0 = pProd + 0.3 * pLeis
    R0 = _compute_r(family, religion, sqft, p.wF, p.wRel, p.wS)
    W0 = _compute_w(M, Teff0, R0, aM, aT, aR)
    w_hist, m_hist, t_hist, r_hist, surv = [W0], [M], [Teff0], [R0], [1.0]
    cum_haz = 0.0
    cooldown = 0.0
    for _ in range(1, p.horizon + 1):
        m_growth = 0.04 * pProd * M * dt
        m_drain = 0.01 * M * dt
        M = max(M + m_growth - m_drain, 1e-6)
        mc_severity = 0.0
        if cooldown <= 0:
            shocks = _single_shocks(rand, p.shock)
            for target, sev in shocks:
                if target in ("material", "combined"):
                    M = max(M * (1 - sev), 1e-6)
                if target in ("time", "combined"):
                    red = pProd * sev * 0.5
                    pProd = max(pProd - red, 0.01)
                    pSp = pSp + red * 0.5
                if target == "family":
                    family = max(family * (1 - sev), 0)
                if target == "religion":
                    religion = max(religion * (1 - sev), 0)
                if target == "meaning_crisis":
                    mc_severity = max(mc_severity, sev)
            if shocks:
                cooldown = 0.5
        else:
            cooldown -= dt
        if pFam >= 0.1:
            family = _clamp(family + 0.1 * pFam * dt, 0, 1)
        else:
            family = _clamp(family - 0.05 * dt, 0, 1)
        eff_rel = pRel * (1.0 + religion * 0.2)
        if pRel >= 0.05:
            religion = _clamp(religion + 0.08 * eff_rel * dt, 0, 1)
        else:
            religion = _clamp(religion - 0.03 * dt, 0, 1)
        if mc_severity > 0:
            religion = _clamp(religion - mc_severity * religion * 0.1 * dt, 0, 1)
        Teff = pProd + 0.3 * pLeis
        R = _compute_r(family, religion, sqft, p.wF, p.wRel, p.wS)
        W = _compute_w(M, Teff, R, aM, aT, aR)
        h = _H0 * math.exp(-_BETA_W * math.log(max(W / W0, 1e-6)))
        cum_haz += h * dt
        surv.append(math.exp(-cum_haz))
        w_hist.append(W)
        m_hist.append(M)
        t_hist.append(Teff)
        r_hist.append(R)
    return {"w": w_hist, "m": m_hist, "t": t_hist, "r": r_hist, "surv": surv,
            "outcome": classify(w_hist, W0, p.collapse, p.recovery, p.growth, p.stability)}


def _percentile(sorted_col: np.ndarray, pct: float) -> float:
    idx = int(_clamp(math.floor((pct / 100) * (sorted_col.size - 1)), 0, sorted_col.size - 1))
    return float(sorted_col[idx])


@dataclass
class WmtrResult:
    """Hold a finished W(M, T, R) forecast: the year-by-year table, the share of paths with each outcome and what drove the change in wealth.

    ``sc.wmtr`` and ``sc.run_wmtr`` return one; printing it shows a one-line
    summary and the table.

    Attributes
    ----------
    params : WmtrParams
        The parameters the forecast ran with.
    paths : list of dict
        One entry per simulated path: ``w``, ``m``, ``t``, ``r`` (wealth and
        the three capitals by year), ``surv`` (survival probability by
        year) and ``outcome``.
    table : Table
        One row per year, year 0 first: ``year``; ``mean_W`` and ``p10_W``,
        ``p25_W``, ``p75_W``, ``p90_W`` (the mean and the 10th, 25th, 75th
        and 90th percentiles of wealth across paths); ``survival`` (mean
        probability of having survived to that year); ``mean_M``,
        ``mean_T``, ``mean_R`` (the mean of each capital).
    outcome_fractions : dict
        The share of paths that ``grew``, ``stabilized``, ``declined`` and
        ``collapsed``.
    dominant : str
        The most common outcome.
    w0 : float
        Wealth at year 0.
    drivers : dict
        How much of the mean change in ln W came from each capital: ``M``,
        ``T``, ``R`` and their sum ``net`` (see ``driver_contributions``).
    survival : float
        Mean survival probability at the horizon (a property).
    """

    params: WmtrParams
    paths: List[Dict[str, Any]]
    table: Table
    outcome_fractions: Dict[str, float]
    dominant: str
    w0: float
    drivers: Dict[str, float] = field(default_factory=dict)

    @property
    def survival(self) -> float:
        return float(self.table["survival"].iloc[-1])

    def __repr__(self) -> str:  # pragma: no cover
        return (f"WMTR · {self.params.shock} · {self.params.horizon}y · {self.params.nPaths} paths · survival@horizon {self.survival:.3f} · "
                f"W/W₀ {self.table['mean_W'].iloc[-1] / self.w0:.2f} · dominant {self.dominant} · driver {dominant_driver(self)}\n" + repr(self.table))


def run_wmtr(params: WmtrParams) -> WmtrResult:
    """Run the W(M, T, R) survival forecast for a full set of parameters and summarise the simulated paths.

    ``sc.wmtr`` is the convenient form (scenario text, a data row, or
    parameters by name); this is the engine it calls. Each of ``nPaths``
    paths starts from the same position and is carried forward one year at
    a time for ``horizon`` years: material capital grows with the time put
    into production and drains a little, shocks arrive at random and cut
    material capital, productive time, family or religious capital, and
    wealth W = M^αM · T^αT · R^αR is recomputed. A yearly hazard of
    0.02 × (W / W₀)^−2 accumulates into the survival probability, so
    survival falls faster the further wealth drops below where it started.

    Parameters
    ----------
    params : WmtrParams
        Every setting of the forecast (see ``WmtrParams``).

    Returns
    -------
    WmtrResult
        ``.table`` is the year-by-year table (mean and percentiles of
        wealth, survival, the mean of each capital); ``.outcome_fractions``
        the share of paths that grew, stabilized, declined and collapsed;
        ``.dominant`` the most common outcome; ``.drivers`` the split of
        the change in wealth between M, T and R; ``.survival`` the survival
        probability at the horizon. The table's notes say the same in
        words.

    Examples
    --------
    >>> import scelo as sc
    >>> r = sc.run_wmtr(sc.WmtrParams(shock="severe", horizon=10, nPaths=50))
    >>> r.outcome_fractions
    """
    rand = mulberry32(params.seed)
    paths = [_run_one_path(params, rand) for _ in range(params.nPaths)]
    T = params.horizon + 1

    def agg(key: str, how: Union[str, float]) -> np.ndarray:
        out = np.empty(T)
        for i in range(T):
            col = np.sort(np.array([pth[key][i] for pth in paths]))
            out[i] = col.mean() if how == "mean" else _percentile(col, float(how))
        return out

    counts = {"grew": 0, "stabilized": 0, "declined": 0, "collapsed": 0}
    for pth in paths:
        counts[pth["outcome"]] += 1
    total = len(paths) or 1
    fracs = {k: v / total for k, v in counts.items()}
    dominant, best = "stabilized", -1.0
    for k in ("grew", "stabilized", "declined", "collapsed"):
        if fracs[k] > best:
            best, dominant = fracs[k], k
    w0 = paths[0]["w"][0] if paths else 1.0
    table = pd.DataFrame({"year": np.arange(T), "mean_W": agg("w", "mean"), "p10_W": agg("w", 10), "p25_W": agg("w", 25), "p75_W": agg("w", 75),
                          "p90_W": agg("w", 90), "survival": agg("surv", "mean"), "mean_M": agg("m", "mean"), "mean_T": agg("t", "mean"), "mean_R": agg("r", "mean")})
    res = WmtrResult(params, paths, Table(table, stage="hard"), fracs, dominant, w0)
    res.drivers = driver_contributions(res)
    t = res.table
    object.__setattr__(t, "title", f"WMTR forecast · {params.shock} shocks · {params.horizon}y · {params.nPaths} paths · seed {params.seed}")
    object.__setattr__(t, "basis", f"α = ({params.alphaM:g}, {params.alphaT:g}, {params.alphaR:g}) · w = ({params.wF:g}, {params.wRel:g}, {params.wS:g}) · shock {params.shock}")
    d = res.drivers
    t.notes.extend([
        f"Outcomes: grew {fracs['grew']:.0%} · stabilized {fracs['stabilized']:.0%} · declined {fracs['declined']:.0%} · collapsed {fracs['collapsed']:.0%} (dominant: {dominant}). Mean survival at horizon {res.survival:.3f}; W/W₀ {table['mean_W'].iloc[-1] / w0:.2f}.",
        f"Drivers (Σ = mean Δln W = {d['net']:+.4f}): M {d['M']:+.4f} · T {d['T']:+.4f} · R {d['R']:+.4f}; dominant {dominant_driver(res)}. Exact Cobb-Douglas decomposition, accumulated per path then averaged.",
        "W = M^αM·T^αT·R^αR; hazard h = 0.02·(W/W₀)^−2; shocks ~ Poisson(λ) with Normal severities clipped to (0.01, 0.9). Same Mulberry32 stream as Scelo IDE / the swarm for this seed.",
    ])
    t.attrs.update(outcome_fractions=fracs, dominant=dominant, drivers=d, w0=w0)
    return res


def driver_contributions(r: WmtrResult, up_to: Optional[int] = None) -> Dict[str, float]:
    """Split the change in wealth over a forecast into the parts due to material capital, time and relational capital.

    Because W = M^αM · T^αT · R^αR, the change in its logarithm splits
    exactly: ln W_T − ln W_0 = αM·Δln M + αT·Δln T + αR·Δln R. Each term is
    worked out per path and averaged over the paths. A negative figure
    means that capital pulled wealth down.

    Parameters
    ----------
    r : WmtrResult
        A forecast from ``sc.wmtr`` or ``sc.run_wmtr``.
    up_to : int, optional
        The year to measure the change up to. Left out, the horizon.

    Returns
    -------
    dict
        ``M``, ``T`` and ``R`` (each capital's contribution to the mean
        change in ln W) and ``net`` (the mean change in ln W itself, which
        the three add up to).

    Examples
    --------
    >>> import scelo as sc
    >>> sc.driver_contributions(sc.wmtr(nPaths=50))
    """
    p = r.params
    a_sum = (p.alphaM + p.alphaT + p.alphaR) or 1
    aM, aT, aR = p.alphaM / a_sum, p.alphaT / a_sum, p.alphaR / a_sum
    last = int(_clamp(math.floor(up_to if up_to is not None else p.horizon), 0, p.horizon))
    ln = lambda x: math.log(max(x, 1e-9))  # noqa: E731
    M = T = R = net = 0.0
    for pth in r.paths:
        M += aM * (ln(pth["m"][last]) - ln(pth["m"][0]))
        T += aT * (ln(pth["t"][last]) - ln(pth["t"][0]))
        R += aR * (ln(pth["r"][last]) - ln(pth["r"][0]))
        net += ln(pth["w"][last]) - ln(pth["w"][0])
    n = len(r.paths) or 1
    return {"M": M / n, "T": T / n, "R": R / n, "net": net / n}


def dominant_driver(r: WmtrResult) -> str:
    """Name the capital that moved wealth the most over a forecast: material (M), time (T) or relational (R).

    Parameters
    ----------
    r : WmtrResult
        A forecast from ``sc.wmtr`` or ``sc.run_wmtr``.

    Returns
    -------
    str
        ``"M"``, ``"T"`` or ``"R"``: the capital whose contribution in
        ``driver_contributions(r)`` is largest in absolute size, whether it
        pushed wealth up or down.
    """
    c = driver_contributions(r)
    return max(("M", "T", "R"), key=lambda k: abs(c[k]))


# ── scenario → config (apps/web forecast/derive.ts) ──────────────────────

_CUE_CACHE: Dict[str, re.Pattern] = {}


def _cue(cue: str) -> re.Pattern:
    pat = _CUE_CACHE.get(cue)
    if pat is None:
        stem = cue.endswith("*")
        body = re.escape(cue[:-1] if stem else cue)
        pat = re.compile(rf"\b{body}" if stem else rf"\b{body}s?\b", re.I)
        _CUE_CACHE[cue] = pat
    return pat


def _kw(text: str, cues: Sequence[str]) -> bool:
    t = text.replace("_", " ")
    return any(_cue(c).search(t) for c in cues)


def _fnv1a(s: str) -> int:
    """The IDE's scenario hash: FNV-1a as JavaScript evaluates it, i.e. with the multiply in double precision."""
    h = 2166136261
    for ch in s:
        x = h ^ ord(ch)
        if x >= 2**31:  # `^` yields a signed int32 in JS
            x -= 2**32
        prod = float(x * 16777619)  # rounds to the nearest double, as V8 does
        h = int(prod) & _M32  # ToUint32
    return h


def derive_config(scenario: str, **overrides: Any) -> WmtrParams:
    """Read a scenario written in plain words and set the forecast parameters from the cue words it contains.

    This is the fixed rule the IDE's forecast uses; no language model is
    involved, so the same sentence always gives the same parameters. Cues
    are matched as whole words, any case (a trailing ``*`` below means
    "words starting with"):

    * shock environment: ``"severe"`` on ``catastroph*``, war, warfare,
      pandemic, famine, ``collapse*``, severe, crisis, crises, depression,
      shock, downgrade, cliff; ``"mild"`` on mild, calm, stable, benign,
      orderly, normal; otherwise ``"moderate"``;
    * capital weights (αM, αT, αR), first match wins: pension, scheme,
      sponsor, covenant, db plan, annuity book give (0.35, 0.25, 0.40);
      life book, life insurance, term life, ifrs 17, csm, solvency ii give
      (0.50, 0.20, 0.30); ``reserv*``, ibnr, triangle, chain ladder,
      bornhuetter give (0.55, 0.30, 0.15); rural, village, subsistence,
      agrarian, farming give (0.30, 0.30, 0.40) with relational weights
      (0.5, 0.3, 0.2) and 800 square feet per resident; urban, city,
      cities, ``metropol*``, downtown give (0.50, 0.30, 0.20) and 220 square
      feet per resident;
    * horizon: 60 years on century, long-term, multi-generational; 10 on
      next year, short term, immediate; otherwise 30;
    * seed: a hash of the text (FNV-1a, modulo 9999), so each scenario has
      its own repeatable random stream; 200 paths.

    Parameters
    ----------
    scenario : str
        The scenario in words, for example
        ``"rural village under a severe drought"``.
    **overrides
        Any parameter set by hand, which wins over the text: a
        ``WmtrParams`` field (``alphaM``, ``shock``, ``horizon``,
        ``nPaths``, ``seed``, ...) under its own name, any case, or under
        its column name (``alpha_m``, ``n_paths``, ``init_family``, ...).

    Returns
    -------
    WmtrParams
        The parameters, ready for ``sc.run_wmtr``.

    Raises
    ------
    KeyError
        An override is not a forecast parameter.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.derive_config("rural village under a severe drought").shock
    'severe'
    """
    base = WmtrParams()
    if _kw(scenario, ["catastroph*", "war", "warfare", "pandemic", "famine", "collapse*", "severe", "crisis", "crises", "depression", "shock", "downgrade", "cliff"]):
        base.shock = "severe"
    elif _kw(scenario, ["mild", "calm", "stable", "benign", "orderly", "normal"]):
        base.shock = "mild"
    else:
        base.shock = "moderate"
    if _kw(scenario, ["pension", "scheme", "sponsor", "covenant", "db plan", "annuity book"]):
        base.alphaM, base.alphaT, base.alphaR = 0.35, 0.25, 0.40
    elif _kw(scenario, ["life book", "life insurance", "term life", "ifrs 17", "csm", "solvency ii"]):
        base.alphaM, base.alphaT, base.alphaR = 0.50, 0.20, 0.30
    elif _kw(scenario, ["reserv*", "ibnr", "triangle", "chain ladder", "bornhuetter"]):
        base.alphaM, base.alphaT, base.alphaR = 0.55, 0.30, 0.15
    elif _kw(scenario, ["rural", "village", "subsistence", "agrarian", "farming"]):
        base.alphaM, base.alphaT, base.alphaR = 0.30, 0.30, 0.40
        base.wF, base.wRel, base.wS = 0.50, 0.30, 0.20
        base.sqftPerResident = 800
    elif _kw(scenario, ["urban", "city", "cities", "metropol*", "downtown"]):
        base.alphaM, base.alphaT, base.alphaR = 0.50, 0.30, 0.20
        base.sqftPerResident = 220
    if _kw(scenario, ["century", "long-term", "multi-generational"]):
        base.horizon = 60
    elif _kw(scenario, ["next year", "short term", "immediate"]):
        base.horizon = 10
    base.seed = _fnv1a(scenario) % 9999
    base.nPaths = 200
    return replace(base, **_norm_overrides(overrides))


_ROW_ALIASES = {
    "alphaM": ["alpha_m", "alpham"], "alphaT": ["alpha_t", "alphat"], "alphaR": ["alpha_r", "alphar"],
    "wF": ["w_f", "wf"], "wRel": ["w_rel", "wrel"], "wS": ["w_s", "ws"],
    "pProduction": ["p_production", "pproduction"], "pFamily": ["p_family", "pfamily"], "pReligion": ["p_religion", "preligion"],
    "pSpatial": ["p_spatial", "pspatial"], "pLeisure": ["p_leisure", "pleisure"],
    "initFamily": ["init_family", "initfamily", "family_0"], "initReligion": ["init_religion", "initreligion", "religion_0"],
    "population": ["population", "pop", "n"], "sqftPerResident": ["sqft_per_resident", "sqft_resident"],
    "horizon": ["horizon", "horizon_years", "years"], "nPaths": ["n_paths", "paths", "monte_carlo_paths"],
    "shock": ["shock", "shock_severity", "severity"], "seed": ["seed"],
}


def _norm_overrides(kw: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    fields = {f.lower(): f for f in WmtrParams.__dataclass_fields__}
    alias = {a: k for k, al in _ROW_ALIASES.items() for a in al}
    for k, v in kw.items():
        key = fields.get(k.lower()) or alias.get(k.lower()) or fields.get(k.lower().replace("_", ""))
        if key is None:
            raise KeyError(f"unknown WMTR parameter {k!r}")
        out[key] = v if key != "shock" else str(v).lower()
    return out


def _config_from_row(row: pd.Series) -> Dict[str, Any]:
    cols = {str(c).lower(): c for c in row.index}
    out: Dict[str, Any] = {}
    for key, aliases in _ROW_ALIASES.items():
        for a in aliases:
            if a in cols and pd.notna(row[cols[a]]):
                v = row[cols[a]]
                out[key] = str(v).lower() if key == "shock" else (int(v) if key in ("horizon", "nPaths", "seed") else float(v))
                break
    if "shock" in out and out["shock"] not in SHOCK_PARAMS:
        out.pop("shock")
    return out


@tool
def wmtr(scenario: Union[str, pd.DataFrame, pd.Series, WmtrParams, None] = None, **overrides: Any) -> WmtrResult:
    """Forecast whether a community or an entity survives, by simulating its wealth W(M, T, R) year by year under random shocks.

    W is wealth in the widest sense, built from material capital M, time T
    and relational capital R (family, religion, living space):
    W = M^αM · T^αT · R^αR. Many paths are simulated (Monte Carlo); on each,
    shocks arrive at random and cut one of the capitals, and the further W
    falls below where it started the higher the yearly chance of failure.
    The result says how wealth and the survival probability develop, what
    share of paths grew, stabilized, declined or collapsed, and which
    capital drove the change. It runs on this machine and needs no server.

    Three ways to say what to forecast::

        sc.wmtr("pension scheme, sponsor covenant weakening")   # in words
        sc.wmtr(sc.sample("wmtr-scenarios"))                    # a row of parameters
        sc.wmtr(shock="severe", horizon=50)                     # parameters by name

    Parameters
    ----------
    scenario : str, DataFrame, Series, WmtrParams or None, optional
        What to forecast:

        * text: the parameters are set from its cue words (see
          ``derive_config`` for the list) and the seed from a hash of the
          text;
        * a DataFrame (its first row is used) or a Series (one row): the
          parameters are read from the columns ``alpha_m``, ``alpha_t``,
          ``alpha_r``, ``w_f``, ``w_rel``, ``w_s``, ``p_production``,
          ``p_family``, ``p_religion``, ``p_spatial``, ``p_leisure``,
          ``init_family``, ``init_religion``, ``population``,
          ``sqft_per_resident``, ``horizon``, ``n_paths``, ``shock`` and
          ``seed``, as many as are there; the rest keep their defaults;
        * a ``WmtrParams``: used as it is;
        * ``None``: the defaults.
    **overrides
        Any parameter set by hand, on top of the above: a ``WmtrParams``
        field under its own name (``alphaM``, ``nPaths``) or its column
        name (``alpha_m``, ``n_paths``). ``shock`` takes ``"mild"``,
        ``"moderate"`` or ``"severe"``. See ``WmtrParams`` for every
        parameter and what it means.

    Returns
    -------
    WmtrResult
        ``.table`` has one row per year: ``year``, ``mean_W``, ``p10_W``,
        ``p25_W``, ``p75_W``, ``p90_W`` (mean and percentiles of wealth
        across paths), ``survival`` (mean survival probability) and
        ``mean_M``, ``mean_T``, ``mean_R``. ``.outcome_fractions`` is the
        share of paths that grew, stabilized, declined and collapsed,
        ``.dominant`` the most common of them, ``.drivers`` the split of
        the change in wealth between the three capitals and ``.survival``
        the survival probability at the horizon. The same figures are in
        the table's notes and ``attrs``.

    Raises
    ------
    KeyError
        An override is not a forecast parameter.

    Examples
    --------
    >>> import scelo as sc
    >>> r = sc.wmtr("rural village under a severe drought")
    >>> r.dominant, round(r.survival, 3)
    """
    if isinstance(scenario, WmtrParams):
        params = replace(scenario, **_norm_overrides(overrides))
    elif isinstance(scenario, str):
        params = derive_config(scenario, **overrides)
    elif isinstance(scenario, (pd.DataFrame, pd.Series)):
        row = scenario.iloc[0] if isinstance(scenario, pd.DataFrame) else scenario
        cfg = _config_from_row(row)
        cfg.update(_norm_overrides(overrides))
        params = replace(WmtrParams(), **cfg)
    else:
        params = replace(WmtrParams(), **_norm_overrides(overrides))
    return run_wmtr(params)


def apply_intervention(params: WmtrParams, param: str, direction: str = "increase", magnitude: str = "small") -> WmtrParams:
    """Change one forecast parameter by a fixed step, the way a council intervention does, and return the new parameters for a what-if run.

    A numeric parameter moves up or down by 0.07 (small) or 0.20 (large)
    and is kept between 0 and 1. The shock environment moves one level
    along mild, moderate, severe.

    Parameters
    ----------
    params : WmtrParams
        The parameters to start from. They are not changed; a copy is
        returned.
    param : str
        The parameter to shift, one of ``alphaM``, ``alphaT``, ``alphaR``
        (weights of the three capitals), ``wF``, ``wRel``, ``wS`` (weights
        of family, religion and space inside R), ``pProduction``,
        ``pFamily``, ``pReligion``, ``pSpatial``, ``pLeisure`` (shares of
        time), ``initFamily``, ``initReligion`` (starting levels) or
        ``shock`` (the shock environment).
    direction : str, default "increase"
        ``"increase"`` raises the parameter (or moves ``shock`` towards
        severe); any other value, written ``"decrease"``, lowers it (or
        moves ``shock`` towards mild).
    magnitude : str, default "small"
        ``"small"`` is a step of 0.07; any other value, written
        ``"large"``, a step of 0.20. Not used for ``shock``.

    Returns
    -------
    WmtrParams
        A copy of ``params`` with the one parameter changed.

    Raises
    ------
    KeyError
        ``param`` is not one of the names above.

    Examples
    --------
    >>> import scelo as sc
    >>> p = sc.apply_intervention(sc.WmtrParams(), "pFamily", "increase", "large")
    >>> round(p.pFamily, 2)
    0.45
    """
    if param not in INTERVENTION_PARAMS:
        raise KeyError(f"param must be one of {', '.join(INTERVENTION_PARAMS)}")
    nxt = replace(params)
    if param == "shock":
        order = ["mild", "moderate", "severe"]
        idx = order.index(params.shock)
        nxt.shock = order[max(0, min(2, idx + (1 if direction == "increase" else -1)))]
        return nxt
    step = 0.07 if magnitude == "small" else 0.20
    sign = 1 if direction == "increase" else -1
    setattr(nxt, param, max(0.0, min(1.0, getattr(params, param) + sign * step)))
    return nxt


@tool
def sensitivity(scenario: Union[str, WmtrParams, None] = None, **overrides: Any) -> Table:
    """Run the same forecast under mild, moderate and severe shocks and set the three results side by side.

    It answers "how much does the outcome depend on how rough the
    environment is": everything is held fixed (including the seed) except
    the shock environment.

    Parameters
    ----------
    scenario : str, WmtrParams or None, optional
        The forecast to stress: scenario text (parameters from its cue
        words, as in ``sc.wmtr``), a ``WmtrParams``, or ``None`` for the
        defaults. Its own shock setting is replaced by each of the three in
        turn.
    **overrides
        Parameters set by hand, as in ``sc.wmtr`` (``horizon=50``,
        ``nPaths=500``). They are not applied when ``scenario`` is a
        ``WmtrParams``: change that object instead.

    Returns
    -------
    Table
        Three rows, ``shock`` = mild, moderate, severe: ``grew``,
        ``stabilized``, ``declined``, ``collapsed`` (share of paths with
        each outcome), ``survival`` (survival probability at the horizon)
        and ``W/W0`` (mean wealth at the horizon over starting wealth). The
        note gives the collapse share under severe shocks minus that under
        mild shocks.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.sensitivity("pension scheme, sponsor covenant weakening")
    """
    base = scenario if isinstance(scenario, WmtrParams) else (derive_config(scenario, **overrides) if isinstance(scenario, str) else replace(WmtrParams(), **_norm_overrides(overrides)))
    rows = []
    for env in ("mild", "moderate", "severe"):
        r = run_wmtr(replace(base, shock=env))
        rows.append({"shock": env, "grew": r.outcome_fractions["grew"], "stabilized": r.outcome_fractions["stabilized"], "declined": r.outcome_fractions["declined"],
                     "collapsed": r.outcome_fractions["collapsed"], "survival": r.survival, "W/W0": r.table["mean_W"].iloc[-1] / r.w0})
    out = pd.DataFrame(rows)
    delta = out.loc[2, "collapsed"] - out.loc[0, "collapsed"]
    return Table(out, title="WMTR shock sensitivity", basis=f"horizon {base.horizon}y · {base.nPaths} paths · seed {base.seed}", stage="hard",
                 notes=[f"Collapse-Δ (severe − mild) = {delta:+.1%}: the share of paths that collapse depends on the shock environment by this much."])
