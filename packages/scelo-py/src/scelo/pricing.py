"""Pricing: GLMs, relativities, frequency / severity, loss ratios, lift.

``glm(df, "claims ~ C(region) + age", family="poisson", offset="exposure")``
fits a generalised linear model (GLM) with statsmodels when it is installed
(the IDE's canonical engine) and otherwise with a numpy fit by iteratively
reweighted least squares (IRLS) that supports the same families and links,
so a pricing model runs on numpy and pandas alone. The formula is the small
subset actuaries use: ``y ~ a + C(b) + c``; ``C()`` marks a categorical
(its most frequent level is the base unless ``base`` says otherwise),
numeric terms enter linearly.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from ._alias import infer
from ._audit import tool
from ._plain import floats
from ._table import Table

__all__ = ["glm", "relativities", "freq_sev", "loss_ratio", "burning_cost", "lift", "gini", "GLMResult", "design_matrix", "rate_table"]


# ── formula → design matrix ───────────────────────────────────────────────

_TERM_RE = re.compile(r"^C\((.+)\)$")


def design_matrix(df: pd.DataFrame, formula: str, *, drop_first: bool = True, base: Union[str, Dict[str, str]] = "frequent",
                  levels: Optional[Dict[str, List[str]]] = None) -> Tuple[pd.Series, pd.DataFrame, List[str], Dict[str, List[str]], Dict[str, str]]:
    """Turn a formula such as ``y ~ a + C(b) + c`` into the response and the design matrix a generalised linear model (GLM) is fitted on.

    The left of ``~`` names the response column; the right lists the terms,
    joined by ``+``. A numeric column enters as it is, one column of the
    matrix. A categorical, which is any term written ``C(name)`` and any
    text or True / False column, is one-hot encoded: one 0 / 1 column per
    level, named ``name[level]``, with one level left out as the base that
    the others are measured against. An ``Intercept`` column of ones is
    always added. Interactions and transformations are not part of this
    formula subset: build such columns in the frame first.

    Parameters
    ----------
    df : DataFrame
        The data; it must hold every column the formula names.
    formula : str
        ``"response ~ term + term + ..."``, for example
        ``"claims ~ C(region) + age"``. A ``1`` among the terms is ignored
        (the intercept is always there).
    drop_first : bool, default True
        Leave the base level of each categorical out of the matrix (needed
        for a model with an intercept). ``False`` keeps a column for every
        level.
    base : str or dict, default "frequent"
        Which level of each categorical is the base:

        * ``"frequent"``: its most frequent level (ties broken
          alphabetically), Scelo's default, so every relativity reads
          "relative to the bulk of the book";
        * ``"first"``: its alphabetically first level, which is what R and
          statsmodels do;
        * a dict ``{factor: level}`` naming the base of some factors; the
          factors not named take their most frequent level.
    levels : dict, optional
        ``{factor: [levels]}``: the exact dummy levels to build per
        categorical, in place of working them out from the data. ``predict``
        uses it so new data is encoded like the training data.

    Returns
    -------
    tuple
        ``(y, X, terms, levels, base_levels)``:

        * ``y``: the response as a numeric Series;
        * ``X``: the design matrix as a DataFrame, ``Intercept`` first;
        * ``terms``: the term names in formula order, without ``C()``;
        * ``levels``: ``{factor: [levels that got a column]}``;
        * ``base_levels``: ``{factor: base level}``.

    Raises
    ------
    ValueError
        The formula has no ``~``.
    KeyError
        A term or a named base level is not in the data.

    Examples
    --------
    >>> import scelo as sc
    >>> y, X, terms, levels, base = sc.design_matrix(sc.sample("claims"), "paid ~ C(line) + age")
    >>> list(X.columns)
    """
    if "~" not in formula:
        raise ValueError('formula must look like "y ~ x1 + C(x2)"')
    lhs, rhs = (s.strip() for s in formula.split("~", 1))
    terms = [t.strip() for t in rhs.split("+") if t.strip() and t.strip() != "1"]
    y = pd.to_numeric(df[lhs], errors="coerce")
    cols: Dict[str, np.ndarray] = {"Intercept": np.ones(len(df))}
    names: List[str] = []
    used_levels: Dict[str, List[str]] = {}
    base_levels: Dict[str, str] = {}
    for t in terms:
        m = _TERM_RE.match(t)
        is_cat = bool(m)
        name = m.group(1).strip() if m else t
        if name not in df.columns:
            raise KeyError(f"column {name!r} is not in the data")
        col = df[name]
        if is_cat or not pd.api.types.is_numeric_dtype(col) or pd.api.types.is_bool_dtype(col):
            s_ = col.astype(str)
            if levels is not None and name in levels:
                use = list(levels[name])
                rest = [v for v in s_.unique() if v not in use]
                base_levels[name] = rest[0] if rest else ""
            else:
                counts = s_.value_counts()
                if isinstance(base, dict) and name in base:
                    ref = str(base[name])
                    if ref not in counts.index:
                        raise KeyError(f"base level {ref!r} is not a level of {name!r}")
                    ordered = [ref] + sorted(v for v in counts.index if v != ref)
                elif base == "first":
                    ordered = sorted(counts.index)
                else:
                    ordered = sorted(counts.index, key=lambda v: (-int(counts[v]), v))  # most common level first = base
                use = ordered[1:] if drop_first else ordered
                base_levels[name] = ordered[0]
            for lv in use:
                cols[f"{name}[{lv}]"] = (s_ == lv).to_numpy(dtype=float)
            used_levels[name] = use
            names.append(name)
        else:
            cols[name] = pd.to_numeric(col, errors="coerce").to_numpy(dtype=float)
            names.append(name)
    X = pd.DataFrame(cols, index=df.index)
    return y, X, names, used_levels, base_levels


# ── families ─────────────────────────────────────────────────────────────

_FAMILIES = {
    "poisson": {"link": "log", "var": lambda mu: mu, "dev": lambda y, mu: 2 * (np.where(y > 0, y * np.log(np.where(y > 0, y, 1) / mu), 0) - (y - mu))},
    "gamma": {"link": "log", "var": lambda mu: mu ** 2, "dev": lambda y, mu: 2 * (-np.log(y / mu) + (y - mu) / mu)},
    "gaussian": {"link": "identity", "var": lambda mu: np.ones_like(mu), "dev": lambda y, mu: (y - mu) ** 2},
    "binomial": {"link": "logit", "var": lambda mu: mu * (1 - mu), "dev": lambda y, mu: 2 * (np.where(y > 0, y * np.log(np.where(y > 0, y, 1) / mu), 0) + np.where(y < 1, (1 - y) * np.log(np.where(y < 1, 1 - y, 1) / (1 - mu)), 0))},
    "tweedie": {"link": "log", "var": None, "dev": None},
    "inverse_gaussian": {"link": "log", "var": lambda mu: mu ** 3, "dev": lambda y, mu: (y - mu) ** 2 / (mu ** 2 * y)},
}


def _link_funcs(link: str):
    if link == "log":
        return np.log, np.exp, lambda mu: 1 / mu
    if link == "identity":
        return (lambda x: x), (lambda x: x), (lambda mu: np.ones_like(mu))
    if link == "logit":
        return (lambda mu: np.log(mu / (1 - mu))), (lambda e: 1 / (1 + np.exp(-e))), (lambda mu: 1 / (mu * (1 - mu)))
    raise ValueError(f"unsupported link {link}")


@dataclass
class GLMResult:
    """Hold a fitted generalised linear model (GLM): its coefficients, fit statistics and fitted values, with ``predict(df)`` and ``relativities()``.

    ``sc.glm`` returns one; printing it shows a one-line summary and the
    coefficient table.

    Attributes
    ----------
    family : str
        The error distribution fitted (``"poisson"``, ``"gamma"``, ...).
    link : str
        The link function (``"log"``, ``"identity"`` or ``"logit"``).
    formula : str
        The formula as given.
    coef : Table
        One row per coefficient: ``term``, ``estimate``, ``std_err``
        (standard error), ``z`` (estimate / standard error), ``p_value``
        (two-sided, normal) and, with a log link, ``exp`` (the
        multiplicative effect, exp(estimate)).
    params : Series
        The coefficients, indexed by term.
    cov : ndarray
        Covariance matrix of the coefficients.
    deviance, null_deviance : float
        Deviance of the model and of the intercept-only model.
    aic : float or None
        Akaike information criterion (AIC); ``None`` where the engine does
        not give one (tweedie and inverse_gaussian on the numpy engine).
    n : int
        Rows used in the fit.
    df_resid : int
        Residual degrees of freedom: rows minus coefficients.
    dispersion : float
        Dispersion (scale) estimate; fixed at 1 for poisson and binomial.
    fitted : ndarray
        Fitted mean of each row used.
    engine : str
        What fitted it: statsmodels and its version, or numpy IRLS
        (iteratively reweighted least squares) and its iteration count.
    offset_col, weights_col : str or None
        The offset and weights columns the model was fitted with.
    terms : list of str
        Term names in formula order.
    power : float or None
        Tweedie variance power (``None`` for the other families).
    levels : dict
        ``{factor: [levels that have a coefficient]}``.
    base : str or dict
        The ``base`` rule the model was fitted with.
    base_levels : dict
        ``{factor: base level}``.
    """

    family: str
    link: str
    formula: str
    coef: Table
    params: pd.Series
    cov: np.ndarray
    deviance: float
    null_deviance: float
    aic: Optional[float]
    n: int
    df_resid: int
    dispersion: float
    fitted: np.ndarray
    engine: str
    offset_col: Optional[str] = None
    weights_col: Optional[str] = None
    terms: List[str] = field(default_factory=list)
    power: Optional[float] = None
    levels: Dict[str, List[str]] = field(default_factory=dict)
    base: Union[str, Dict[str, str]] = "frequent"
    base_levels: Dict[str, str] = field(default_factory=dict)

    def __repr__(self) -> str:  # pragma: no cover
        head = (f"GLM {self.family} ({self.link}) · {self.formula} · n = {self.n:,} · deviance {self.deviance:,.2f}"
                f" (null {self.null_deviance:,.2f}) · dispersion {self.dispersion:.4g}" + (f" · AIC {self.aic:,.1f}" if self.aic is not None else "") + f" · {self.engine}")
        return head + "\n" + repr(self.coef)

    def predict(self, df: pd.DataFrame, offset: Optional[Union[str, Sequence[float]]] = None) -> np.ndarray:
        """Predict the mean response for new rows from the fitted coefficients.

        The new rows are encoded like the training data (a categorical level
        the model never saw gets the base level's effect), multiplied by the
        coefficients, the offset is added and the link is inverted.

        Parameters
        ----------
        df : DataFrame
            The new rows. It needs the columns on the right of the formula
            (and the offset column, when the model has one); the response
            column need not be there.
        offset : str or sequence of float, optional
            The exposure of each new row: a column name, or the values
            themselves. It enters as log(offset). Left out, the column the
            model was fitted with is used.

        Returns
        -------
        ndarray
            The predicted mean of each row, on the scale of the response
            (expected claims for the row's exposure, expected amount, ...).
        """
        _, X, _, _, _ = design_matrix(df.assign(**{self.formula.split("~")[0].strip(): 0}), self.formula, levels=self.levels)
        X = X.reindex(columns=self.params.index, fill_value=0.0)
        eta = X.to_numpy() @ self.params.to_numpy()
        off = offset if offset is not None else self.offset_col
        if off is not None:
            vals = pd.to_numeric(df[off], errors="coerce").to_numpy(dtype=float) if isinstance(off, str) else np.asarray(off, dtype=float)
            eta = eta + np.log(np.clip(vals, 1e-12, None))
        _, inv, _ = _link_funcs(self.link)
        return inv(eta)

    def relativities(self) -> Table:
        """Turn this model's coefficients into rating relativities, exp(coefficient), with each base level at 1.

        The same as ``sc.relativities(model)``: see it for the columns.

        Returns
        -------
        Table
            One row per level of each categorical and one per numeric term.
        """
        return relativities(self)

    def summary(self) -> Table:
        """Return the coefficient table (the ``coef`` attribute).

        Returns
        -------
        Table
            ``term``, ``estimate``, ``std_err``, ``z``, ``p_value`` and, with
            a log link, ``exp``.
        """
        return self.coef


def _irls(y: np.ndarray, X: np.ndarray, family: str, link: str, offset: np.ndarray, weights: np.ndarray, power: float = 1.5,
          max_iter: int = 100, tol: float = 1e-9) -> Tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    fam = _FAMILIES[family]
    var = fam["var"] if family != "tweedie" else (lambda mu: mu ** power)
    _, inv, dlink = _link_funcs(link)
    # starting values
    mu = np.clip(y + 0.1 * (y.mean() if y.mean() > 0 else 1), 1e-8, None) if link != "logit" else np.clip((y + 0.5) / 2, 1e-6, 1 - 1e-6)
    if link == "identity":
        mu = y.astype(float) + 0.0
    eta = (np.log(mu) if link == "log" else (np.log(mu / (1 - mu)) if link == "logit" else mu)) - offset
    beta = np.zeros(X.shape[1])
    for it in range(max_iter):
        d = dlink(mu)
        z = eta + (y - mu) * d
        w = weights / (var(mu) * d * d)
        WX = X * w[:, None]
        beta_new = np.linalg.solve(X.T @ WX + 1e-12 * np.eye(X.shape[1]), WX.T @ z)
        eta = X @ beta_new
        mu = inv(eta + offset)
        if link == "logit":
            mu = np.clip(mu, 1e-10, 1 - 1e-10)
        else:
            mu = np.clip(mu, 1e-12, None)
        if np.max(np.abs(beta_new - beta)) < tol * (1 + np.max(np.abs(beta_new))):
            beta = beta_new
            break
        beta = beta_new
    d = dlink(mu)
    w = weights / (var(mu) * d * d)
    cov_unscaled = np.linalg.inv(X.T @ (X * w[:, None]))
    return beta, mu, cov_unscaled, it + 1


@tool
def glm(df: pd.DataFrame, formula: str, family: str = "poisson", *, offset: Optional[str] = None, weights: Optional[str] = None,
        link: Optional[str] = None, power: float = 1.5, engine: str = "auto", base: Union[str, Dict[str, str]] = "frequent") -> GLMResult:
    """Fit a generalised linear model (GLM), the standard pricing model: ``glm(df, "claims ~ C(region) + age", "poisson", offset="exposure")``.

    A GLM explains a response (claim counts, claim amounts, a yes / no
    outcome) by rating factors. With the default log link the effects
    multiply, so each coefficient turns into a relativity
    (``model.relativities()``). The result prints as a summary line and a
    coefficient table.

    Rows are left out of the fit when the response or any term is missing,
    when the offset is missing or not positive, when the weight is missing,
    and, for the gamma and inverse_gaussian families, when the response is
    not positive.

    Parameters
    ----------
    df : DataFrame
        One row per policy, per claim, or per cell of grouped data.
    formula : str
        ``"response ~ term + term + ..."``. Write ``C(name)`` for a
        categorical factor; text and True / False columns are treated as
        categorical anyway; numeric columns enter linearly. No interactions
        or transformations: build those columns first.
    family : str, default "poisson"
        The distribution of the response, any case:

        * ``"poisson"``: counts, such as the number of claims (log link);
        * ``"gamma"``: positive amounts, such as claim severity (log link);
        * ``"gaussian"``: an ordinary linear regression (identity link);
        * ``"binomial"``: a 0 / 1 outcome or a proportion, such as lapse
          (logit link);
        * ``"tweedie"``: amounts with many exact zeros, such as pure premium
          (log link; set ``power``);
        * ``"inverse_gaussian"``: positive amounts with a heavier tail than
          gamma (log link).
    offset : str, optional
        Column holding the exposure of each row (policy years, sum insured).
        It enters as log(offset) with its coefficient fixed at 1, so a
        count model becomes a model of the claim rate per unit of exposure.
    weights : str, optional
        Column of prior weights, for example the number of claims behind an
        average severity.
    link : str, optional
        The link function, to override the family's own: ``"log"`` (effects
        multiply), ``"identity"`` (effects add) or ``"logit"`` (effects
        multiply the odds).
    power : float, default 1.5
        Variance power of the tweedie family: the variance is the mean to
        this power. Between 1 and 2 is the compound Poisson-gamma used for
        pure premium. Not used by the other families.
    engine : str, default "auto"
        What does the fitting:

        * ``"auto"``: statsmodels when it is installed, otherwise numpy;
        * ``"statsmodels"``: statsmodels, with an error if it is missing
          (``pip install scelo[stats]``);
        * ``"numpy"``: the built-in fit by iteratively reweighted least
          squares (IRLS), which needs nothing but numpy.
    base : str or dict, default "frequent"
        The base level of each categorical, the one with relativity 1:
        ``"frequent"`` (its most frequent level), ``"first"`` (its
        alphabetically first level, as R and statsmodels choose) or a dict
        ``{factor: level}`` (factors it does not name take their most
        frequent level).

    Returns
    -------
    GLMResult
        The fitted model. ``.coef`` is the coefficient table (``term``,
        ``estimate``, ``std_err``, ``z``, ``p_value`` and, with a log link,
        ``exp``); its notes give the number of rows, the deviance, the
        dispersion and the Akaike information criterion (AIC).
        ``.relativities()`` gives the rating relativities, ``.predict(df)``
        predictions for new rows, ``.fitted`` the fitted means.

    Raises
    ------
    ValueError
        Unknown ``family``, or too few usable rows for the number of
        coefficients.
    ImportError
        ``engine="statsmodels"`` and statsmodels is not installed.

    Examples
    --------
    >>> import scelo as sc
    >>> m = sc.glm(sc.sample("claims"), "paid ~ C(line) + age", "gamma")
    >>> m.relativities()
    """
    family = family.lower()
    if family not in _FAMILIES:
        raise ValueError(f"family must be one of {', '.join(_FAMILIES)}")
    link = link or _FAMILIES[family]["link"]
    y, X, terms, used_levels, base_levels = design_matrix(df, formula, base=base)
    keep = y.notna() & X.notna().all(axis=1)
    if offset:
        off_vals = pd.to_numeric(df[offset], errors="coerce")
        keep &= off_vals.notna() & (off_vals > 0)
    if weights:
        keep &= pd.to_numeric(df[weights], errors="coerce").notna()
    if family == "gamma" or family == "inverse_gaussian":
        keep &= y > 0
    y_ = y[keep].to_numpy(dtype=float)
    X_ = X[keep]
    n = int(keep.sum())
    if n < X_.shape[1] + 1:
        raise ValueError(f"only {n} usable rows for {X_.shape[1]} parameters")
    off = np.log(pd.to_numeric(df.loc[keep, offset], errors="coerce").to_numpy(dtype=float)) if offset else np.zeros(n)
    wts = pd.to_numeric(df.loc[keep, weights], errors="coerce").to_numpy(dtype=float) if weights else np.ones(n)
    if engine not in ("auto", "statsmodels", "numpy"):
        raise ValueError(f"engine must be 'auto', 'statsmodels' or 'numpy', not {engine!r}")
    use_sm = engine in ("auto", "statsmodels")
    if use_sm:
        try:
            import statsmodels.api as sm  # type: ignore
        except ImportError:
            if engine == "statsmodels":
                raise ImportError("statsmodels is not installed: pip install scelo[stats], or pass engine='numpy'")
            use_sm = False
    if use_sm:
        links = {"log": sm.families.links.Log(), "identity": sm.families.links.Identity(), "logit": sm.families.links.Logit()}
        fam_obj = {
            "poisson": lambda: sm.families.Poisson(links[link]), "gamma": lambda: sm.families.Gamma(links[link]),
            "gaussian": lambda: sm.families.Gaussian(links[link]), "binomial": lambda: sm.families.Binomial(links[link]),
            "tweedie": lambda: sm.families.Tweedie(links[link], var_power=power), "inverse_gaussian": lambda: sm.families.InverseGaussian(links[link]),
        }[family]()
        model = sm.GLM(y_, X_.to_numpy(), family=fam_obj, offset=off, freq_weights=wts)
        res = model.fit()
        params = pd.Series(res.params, index=X_.columns)
        se = np.asarray(res.bse)
        cov = np.asarray(res.cov_params())
        dev, null_dev = float(res.deviance), float(res.null_deviance)
        aic = float(res.aic) if np.isfinite(res.aic) else None
        disp = float(res.scale)
        fitted = np.asarray(res.fittedvalues)
        eng = f"statsmodels {getattr(__import__('statsmodels'), '__version__', '')}".strip()
        df_resid = int(res.df_resid)
    else:
        beta, mu, cov_u, iters = _irls(y_, X_.to_numpy(dtype=float), family, link, off, wts, power)
        fam = _FAMILIES[family]
        df_resid = n - X_.shape[1]
        if family == "tweedie":
            pearson = np.sum(wts * (y_ - mu) ** 2 / mu ** power)
            dev = float(np.sum(wts * 2 * (y_ ** (2 - power) / ((1 - power) * (2 - power)) - y_ * mu ** (1 - power) / (1 - power) + mu ** (2 - power) / (2 - power)))) if power not in (1, 2) else float("nan")
            mu0 = np.average(y_, weights=wts)
            null_dev = float(np.sum(wts * 2 * (y_ ** (2 - power) / ((1 - power) * (2 - power)) - y_ * mu0 ** (1 - power) / (1 - power) + mu0 ** (2 - power) / (2 - power)))) if power not in (1, 2) else float("nan")
        else:
            pearson = np.sum(wts * (y_ - mu) ** 2 / fam["var"](mu))
            dev = float(np.sum(wts * fam["dev"](y_, mu)))
            mu0 = np.full_like(mu, np.average(y_, weights=wts))
            if offset:
                mu0 = np.exp(off + math.log(np.sum(wts * y_) / np.sum(wts * np.exp(off)))) if link == "log" else mu0
            null_dev = float(np.sum(wts * fam["dev"](y_, mu0)))
        disp = 1.0 if family in ("poisson", "binomial") else float(pearson / df_resid)
        cov = cov_u * disp
        se = np.sqrt(np.diag(cov))
        params = pd.Series(beta, index=X_.columns)
        fitted = mu
        aic = None
        if family == "poisson":
            ll = float(np.sum(wts * (y_ * np.log(mu) - mu - np.array([math.lgamma(v + 1) for v in y_]))))
            aic = 2 * X_.shape[1] - 2 * ll
        elif family == "gaussian":
            s2 = dev / n
            ll = -n / 2 * (math.log(2 * math.pi * s2) + 1)
            aic = 2 * (X_.shape[1] + 1) - 2 * ll
        elif family == "binomial":
            ll = float(np.sum(wts * (y_ * np.log(mu) + (1 - y_) * np.log(1 - mu))))
            aic = 2 * X_.shape[1] - 2 * ll
        elif family == "gamma":
            a = 1 / disp
            ll = float(np.sum(wts * (a * np.log(a * y_ / mu) - a * y_ / mu - np.log(y_) - math.lgamma(a))))
            aic = 2 * (X_.shape[1] + 1) - 2 * ll
        eng = f"numpy IRLS ({iters} iterations)"
    z = params.to_numpy() / np.where(se > 0, se, np.nan)
    pval = 2 * (1 - _norm_cdf(np.abs(z)))
    coef = pd.DataFrame({"term": params.index, "estimate": params.to_numpy(), "std_err": se, "z": z, "p_value": pval})
    if link == "log":
        coef["exp"] = np.exp(coef["estimate"])
    t = Table(coef, title=f"GLM · {family} · {formula}", basis=f"{family} / {link} · {eng}" + (f" · offset log({offset})" if offset else ""), stage="hard", notes=[
        f"n = {n:,}, deviance {dev:,.2f} on {df_resid} df (null {null_dev:,.2f}), dispersion {disp:.4g}" + (f", AIC {aic:,.1f}" if aic is not None else "") + ".",
        ("Categorical base levels are the most frequent level" if base == "frequent" else "Categorical base levels are the alphabetically first level" if base == "first" else "Categorical base levels as given")
        + "; with a log link, exp(estimate) is the multiplicative relativity.",
    ])
    return GLMResult(family, link, formula, t, params, cov, dev, null_dev, aic, n, df_resid, disp, fitted, eng, offset, weights, terms,
                     power if family == "tweedie" else None, used_levels, base, base_levels)


def _norm_cdf(z: np.ndarray) -> np.ndarray:
    try:
        from scipy.special import ndtr  # type: ignore
        return ndtr(z)
    except ImportError:
        return 0.5 * (1 + np.vectorize(math.erf)(z / math.sqrt(2)))


def relativities(model: GLMResult) -> Table:
    """Turn a fitted model's coefficients into rating relativities: the factor by which each level multiplies the base rate.

    For a generalised linear model (GLM) with a log link the rate is
    base rate × one relativity per factor. The base rate is exp(intercept);
    the relativity of a categorical level is exp(its coefficient), with the
    base level at 1; the relativity of a numeric term is exp(its
    coefficient) per unit, so ``age`` at 1.02 means 2 % more for each year
    of age.

    Parameters
    ----------
    model : GLMResult
        A model from ``sc.glm`` fitted with a log link (the default for
        every family but gaussian and binomial).

    Returns
    -------
    Table
        One row per level of each categorical (the base level first, marked
        ``(base)``) and one row per numeric term (``level`` is
        ``per unit``): ``factor``, ``level``, ``relativity``
        (exp(estimate)) and ``estimate`` (the coefficient). The basis and
        ``attrs["base_rate"]`` give the base rate.

    Raises
    ------
    ValueError
        The model's link is not log.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.relativities(sc.glm(sc.sample("claims"), "paid ~ C(line) + age", "gamma"))
    """
    if model.link != "log":
        raise ValueError("relativities need a log link")
    rows = []
    for term in model.terms:
        levels = [(k, v) for k, v in model.params.items() if str(k).startswith(f"{term}[")]
        if levels:
            rows.append({"factor": term, "level": f"{model.base_levels.get(term, '')} (base)".strip(), "relativity": 1.0, "estimate": 0.0})
            for k, v in levels:
                rows.append({"factor": term, "level": str(k)[len(term) + 1:-1], "relativity": math.exp(v), "estimate": v})
        elif term in model.params.index:
            rows.append({"factor": term, "level": "per unit", "relativity": math.exp(model.params[term]), "estimate": model.params[term]})
    base = math.exp(model.params["Intercept"])
    t = Table(pd.DataFrame(rows), title=f"Relativities · {model.formula}", basis=f"base rate exp(intercept) = {base:.6g}", stage="hard",
              notes=["Multiply the base rate by one relativity per factor; the base level of each factor is " + (
                  "its most frequent level." if model.base == "frequent" else "its alphabetically first level." if model.base == "first" else "as given.")])
    t.attrs["base_rate"] = base
    return t


@tool
def freq_sev(df: pd.DataFrame, by: Optional[Union[str, Sequence[str]]] = None, *, count: Optional[str] = None, amount: Optional[str] = None,
             exposure: Optional[str] = None) -> Table:
    """Summarise claims experience by group: exposure, number of claims, claim frequency, average claim (severity) and pure premium.

    The three ratios are frequency = claims / exposure, severity = amount /
    claims and pure premium = amount / exposure, which is frequency ×
    severity: the claims cost per unit of exposure.

    Parameters
    ----------
    df : DataFrame
        One row per policy or per claim.
    by : str or sequence of str, optional
        Column or columns to group by. Left out, the whole frame is one row.
    count : str, optional
        Column holding the number of claims on each row. Left out, it is
        looked up by name (``count``, ``policy_count``, ``n``, ``number``,
        ``claim_count``, ``frequency``, ``num_claims``, ...); when there is
        none, each row with a positive amount counts as one claim.
    amount : str, optional
        Column holding the claim amount. Left out, it is looked up by name
        (``paid``, ``incurred``, ``paid_amount``, ``claims``,
        ``claim_amount``, ``amount``, ``loss``, ...).
    exposure : str, optional
        Column holding the exposure of each row (policy years, vehicle
        years). Left out, it is looked up by name (``exposure``,
        ``exposed``, ``etr``, ``policy_years``, ...); when there is none,
        each row counts as one unit of exposure.

    Returns
    -------
    Table
        One row per group and, when grouped, a last row ``total``: the
        ``by`` columns, ``exposure``, ``claims``, ``amount`` (each summed),
        ``frequency``, ``severity`` (blank for a group with no claims) and
        ``pure_premium``.

    Raises
    ------
    KeyError
        Neither a count nor an amount column was given or found.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.freq_sev(sc.sample("claims"), "line", amount="paid")
    """
    c = infer(df, "count", count, required=False)
    a = infer(df, "value", amount, required=False)
    e = infer(df, "exposure", exposure, required=False)
    if a is None and c is None:
        raise KeyError("need a claim count and/or amount column")
    keys = [by] if isinstance(by, str) else (list(by) if by else [])
    work = pd.DataFrame(index=df.index)
    for k in keys:
        work[k] = df[k]
    work["exposure"] = pd.to_numeric(df[e], errors="coerce") if e else 1.0
    work["claims"] = pd.to_numeric(df[c], errors="coerce") if c else (pd.to_numeric(df[a], errors="coerce") > 0).astype(float)
    work["amount"] = pd.to_numeric(df[a], errors="coerce") if a else np.nan
    g = work.groupby(keys) if keys else work.assign(_all="all").groupby("_all")
    out = g.agg(exposure=("exposure", "sum"), claims=("claims", "sum"), amount=("amount", "sum")).reset_index()
    out["frequency"] = out["claims"] / out["exposure"]
    out["severity"] = np.where(out["claims"] > 0, out["amount"] / out["claims"], np.nan)
    out["pure_premium"] = out["amount"] / out["exposure"]
    if keys:
        tot = {k: "total" for k in keys}
        tot.update(exposure=out["exposure"].sum(), claims=out["claims"].sum(), amount=out["amount"].sum())
        tot["frequency"] = tot["claims"] / tot["exposure"]
        tot["severity"] = tot["amount"] / tot["claims"] if tot["claims"] else np.nan
        tot["pure_premium"] = tot["amount"] / tot["exposure"]
        out = pd.concat([out, pd.DataFrame([tot])], ignore_index=True)
    return Table(out.drop(columns=["_all"], errors="ignore"), title="Frequency × severity" + (f" by {', '.join(keys)}" if keys else ""), stage="hard",
                 notes=["frequency = claims / exposure; severity = amount / claims; pure premium = amount / exposure = frequency × severity."])


@tool
def loss_ratio(df: pd.DataFrame, by: Optional[Union[str, Sequence[str]]] = None, *, loss: Optional[str] = None, premium: Optional[str] = None) -> Table:
    """Work out the loss ratio, total losses divided by total premium, for each group and overall.

    Parameters
    ----------
    df : DataFrame
        One row per policy, claim or period, with a loss and a premium
        column.
    by : str or sequence of str, optional
        Column or columns to group by (line of business, year). Left out,
        the whole frame is one row.
    loss : str, optional
        Column holding the losses. Left out, it is looked up by name
        (``paid``, ``incurred``, ``paid_amount``, ``claims``,
        ``claim_amount``, ``amount``, ``loss``, ...).
    premium : str, optional
        Column holding the premium. Left out, it is looked up by name
        (``premium_pp``, ``premium``, ``annual_premium``, ``earned_premium``,
        ``written_premium``, ``gwp``, ``gep``, ...).

    Returns
    -------
    Table
        One row per group and, when grouped, a last row ``total``: the
        ``by`` columns, ``loss`` and ``premium`` (each summed) and
        ``loss_ratio`` = loss / premium.

    Examples
    --------
    >>> import pandas as pd, scelo as sc
    >>> df = pd.DataFrame({"line": ["a", "a", "b"], "paid": [100, 50, 30], "premium": [200, 100, 100]})
    >>> sc.loss_ratio(df, "line")
    """
    lcol = infer(df, "value", loss)
    pcol = infer(df, "premium", premium, exclude=[lcol])
    keys = [by] if isinstance(by, str) else (list(by) if by else [])
    work = pd.DataFrame({k: df[k] for k in keys}, index=df.index)
    work["loss"] = pd.to_numeric(df[lcol], errors="coerce")
    work["premium"] = pd.to_numeric(df[pcol], errors="coerce")
    g = (work.groupby(keys) if keys else work.assign(_all="all").groupby("_all"))
    out = g[["loss", "premium"]].sum().reset_index()
    out["loss_ratio"] = out["loss"] / out["premium"]
    if keys:
        tot = {k: "total" for k in keys}
        tot.update(loss=out["loss"].sum(), premium=out["premium"].sum())
        tot["loss_ratio"] = tot["loss"] / tot["premium"]
        out = pd.concat([out, pd.DataFrame([tot])], ignore_index=True)
    return Table(out.drop(columns=["_all"], errors="ignore"), title="Loss ratio" + (f" by {', '.join(keys)}" if keys else ""), stage="hard")


def burning_cost(df: pd.DataFrame, *, loss: Optional[str] = None, exposure: Optional[str] = None, trend: float = 0.0, years: Optional[str] = None,
                 to_year: Optional[int] = None) -> float:
    """Work out the burning cost: past losses, brought to today's level, per unit of exposure.

    The burning cost is the simplest experience rate: the sum of the losses
    divided by the sum of the exposure. When a year column and a trend are
    given, each loss is first trended to the target year: loss ×
    (1 + trend) ^ (target year − loss year), so old losses are restated at
    the cost level of the year being priced.

    Parameters
    ----------
    df : DataFrame
        One row per loss, per policy or per year. Missing losses count as 0.
    loss : str, optional
        Column holding the losses. Left out, it is looked up by name
        (``paid``, ``incurred``, ``claims``, ``amount``, ``loss``, ...).
    exposure : str, optional
        Column holding the exposure. Left out, it is looked up by name
        (``exposure``, ``exposed``, ``etr``, ``policy_years``, ...).
    trend : float, default 0.0
        Annual trend rate applied to the losses, for example 0.05 for 5 % a
        year of claims inflation. No trending when it is 0 or ``years`` is
        left out.
    years : str, optional
        Column holding the year of each loss, needed for trending.
    to_year : int, optional
        The year the losses are trended to. Left out, the latest year in
        the ``years`` column.

    Returns
    -------
    float
        Trended losses per unit of exposure.

    Examples
    --------
    >>> import pandas as pd, scelo as sc
    >>> df = pd.DataFrame({"loss": [100, 200], "exposure": [10, 10], "year": [2020, 2021]})
    >>> sc.burning_cost(df, trend=0.1, years="year", to_year=2021)   # (100 × 1.1 + 200) / 20
    15.5
    """
    lcol = infer(df, "value", loss)
    ecol = infer(df, "exposure", exposure, exclude=[lcol])
    L = pd.to_numeric(df[lcol], errors="coerce").fillna(0)
    if years and trend:
        yrs = pd.to_numeric(df[years], errors="coerce")
        target = to_year or int(yrs.max())
        L = L * (1 + trend) ** (target - yrs)
    return float(L.sum() / pd.to_numeric(df[ecol], errors="coerce").sum())


@tool
def lift(actual: Sequence[float], predicted: Sequence[float], bins: int = 10, exposure: Optional[Sequence[float]] = None) -> Table:
    """Check a model's predictions against what happened: sort the rows by prediction into bands and compare the mean actual with the mean predicted in each.

    The rows are ordered from the lowest prediction to the highest and cut
    into ``bins`` bands of equal exposure. A model that tells risks apart
    shows the mean actual rising from the first band to the last (lift); a
    model that is calibrated shows actual close to predicted in every band
    (a/e, actual over expected, near 1).

    Parameters
    ----------
    actual : sequence of float
        What was observed on each row (claims, amount, 0 / 1 outcome).
    predicted : sequence of float
        The model's prediction for the same rows, in the same order.
    bins : int, default 10
        Number of bands: 10 gives deciles.
    exposure : sequence of float, optional
        The exposure or weight of each row. Left out, every row weighs 1.

    Returns
    -------
    Table
        One row per band, band 1 holding the lowest predictions: ``band``,
        ``exposure`` (total in the band), ``actual`` and ``predicted``
        (exposure-weighted means), ``lift`` (the band's mean actual divided
        by the overall mean actual) and ``a/e`` (actual / predicted). The
        basis gives the Gini coefficient (see ``sc.gini``).

    Examples
    --------
    >>> import scelo as sc
    >>> claims = sc.sample("claims")
    >>> m = sc.glm(claims, "paid ~ C(line) + age", "gamma")
    >>> sc.lift(claims["paid"], m.fitted, bins=4)
    """
    a = floats(actual)
    p = floats(predicted)
    w = np.ones_like(a) if exposure is None else floats(exposure)
    order = np.argsort(p)
    cw = np.cumsum(w[order]) / w.sum()
    band = np.minimum((cw * bins).astype(int), bins - 1)
    rows = []
    for b in range(bins):
        m = band == b
        if not m.any():
            continue
        idx = order[m]
        rows.append({"band": b + 1, "exposure": w[idx].sum(), "actual": np.average(a[idx], weights=w[idx]), "predicted": np.average(p[idx], weights=w[idx])})
    out = pd.DataFrame(rows)
    out["lift"] = out["actual"] / (np.average(a, weights=w))
    out["a/e"] = out["actual"] / out["predicted"]
    g = gini(a, p, w)
    return Table(out, title=f"Lift · {bins} bands", basis=f"Gini {g:.3f}", stage="hard", notes=[
        "Bands are equal-exposure deciles of the prediction; a/e near 1 across bands means the model is calibrated, a rising `actual` means it discriminates.",
    ])


def gini(actual: Sequence[float], predicted: Sequence[float], exposure: Optional[Sequence[float]] = None) -> float:
    """Score how well a prediction ranks the risks, as a Gini coefficient: 0 for no better than chance, higher for a sharper ranking.

    The rows are ordered from the lowest prediction to the highest, and the
    cumulative share of the actuals is plotted against the cumulative share
    of the exposure (a Lorenz curve). The Gini coefficient is 1 − 2 × the
    area under that curve. When the prediction says nothing about the
    actuals the curve is the diagonal and the coefficient is about 0; the
    more of the actual claims sit with the rows predicted highest, the
    larger it is. Only the order of the predictions matters, not their
    level.

    Parameters
    ----------
    actual : sequence of float
        What was observed on each row.
    predicted : sequence of float
        The model's prediction for the same rows, in the same order.
    exposure : sequence of float, optional
        The exposure or weight of each row. Left out, every row weighs 1.

    Returns
    -------
    float
        The exposure-weighted Gini coefficient.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.gini([0, 1, 0, 2, 3], [0.1, 0.5, 0.2, 0.9, 1.2])
    """
    a = floats(actual)
    p = floats(predicted)
    w = np.ones_like(a) if exposure is None else floats(exposure)
    order = np.argsort(p)
    a, w = a[order], w[order]
    cum_w = np.cumsum(w) / w.sum()
    cum_a = np.cumsum(a * w) / np.sum(a * w)
    area = np.trapezoid(cum_a, cum_w) if hasattr(np, "trapezoid") else np.trapz(cum_a, cum_w)
    return float(1 - 2 * area)


def rate_table(model: GLMResult, base: Optional[float] = None) -> pd.DataFrame:
    """Lay a model's relativities out as a rating table: one row per level, one column per rating factor.

    A wide view of ``sc.relativities(model)``, for reading across factors.

    Parameters
    ----------
    model : GLMResult
        A model from ``sc.glm`` fitted with a log link.
    base : float, optional
        Not used; kept so existing calls keep working.

    Returns
    -------
    DataFrame
        Indexed by ``level``, one column per factor, holding the relativity
        (blank where the level does not belong to the factor). Base levels
        are marked ``(base)`` and numeric terms sit on the row ``per unit``.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.rate_table(sc.glm(sc.sample("claims"), "paid ~ C(line) + age", "gamma"))
    """
    r = relativities(model)
    return r.pivot_table(index="level", columns="factor", values="relativity", aggfunc="first")
