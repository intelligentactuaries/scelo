"""One-liners: whole workflows as single calls, Stata-style.

``reserve("claims.csv")`` (in reserving), ``experience("deaths.csv")``,
``price("policies.csv", "claims ~ C(region)")`` and ``quick("file")`` each
run a complete, audited chain and hand back hard tables. They add no
mathematics of their own: every step is one of the tools functions, so the
audit trail shows the chain and the caveats of each step travel with the
result.
"""

from __future__ import annotations

import os
from typing import Any, Optional, Sequence, Union

import pandas as pd

from ._alias import infer
from ._audit import tool
from ._table import Table
from .clean import clean
from .io import load
from .life import ae, graduate, life_table, qx
from .pricing import freq_sev, glm, relativities
from .profile import describe, profile
from .reserving import reserve

__all__ = ["experience", "price", "quick", "cheatsheet", "CHEATSHEET"]


def _frame(x: Union[str, os.PathLike, pd.DataFrame]) -> pd.DataFrame:
    return x if isinstance(x, pd.DataFrame) else load(x)


@tool
def experience(data: Union[str, os.PathLike, pd.DataFrame], expected: Any = None, *, h: float = 100.0, band: int = 5, **cols: Any) -> Table:
    """Run a whole mortality experience study in one call: compare actual deaths with expected, smooth the observed rates and build a life table from them.

    Three steps, each one of the life functions:

    1. ``sc.ae``: actual deaths against the deaths a mortality basis
       predicts, by age band. A/E (actual over expected) above 1 means more
       deaths than the basis predicts.
    2. ``sc.graduate``: the crude rates (deaths / exposure at each age) are
       smoothed into a graduated curve by the Whittaker-Henderson (WH)
       method.
    3. ``sc.life_table``: a life table (survivors, deaths, expectation of
       life) is built on the graduated rates.

    Parameters
    ----------
    data : DataFrame, str or path
        The experience, as a frame or as a file to load (anything
        ``sc.load`` reads): one row per age, or per finer cell, with an
        age, the deaths observed and the exposure (lives or life-years at
        risk).
    expected : str, dict, DataFrame, Series or QxTable, optional
        The mortality basis to compare against: a DataFrame with age and qx
        columns (qx is the probability of dying within the year), a Series
        of qx indexed by age, a dict of Gompertz-Makeham parameters,
        ``"makeham"`` / ``"gompertz"``, or a ``QxTable`` (see ``sc.qx``).
        Left out, Scelo's ILLUSTRATIVE Gompertz-Makeham basis, which is not
        a published table.
    h : float, default 100.0
        Smoothing strength of the graduation: larger gives a smoother
        curve, smaller keeps it closer to the crude rates.
    band : int, default 5
        Width of the age bands of the A/E table, in years; 1 gives single
        ages.
    **cols
        The column names, when they cannot be found by name: ``age=``
        (looked up as ``age``, ``age_at_entry``, ``attained_age``, ``x``,
        ...), ``deaths=`` (``deaths``, ``d``, ``dx``, ``actual_deaths``,
        ``died``, ...) and ``exposure=`` (``exposure``, ``exposed_to_risk``,
        ``etr``, ``person_years``, ...). Other names are ignored.

    Returns
    -------
    Table
        The A/E table from ``sc.ae``: one row per age band and a total row,
        with ``age band``, ``exposure``, ``actual deaths``,
        ``expected deaths``, ``A/E`` and ``crude qx``.
        ``attrs["graduated"]`` holds the graduation (crude and graduated
        rate by age) and ``attrs["life_table"]`` the life table on the
        graduated rates; a note gives the expectation of life at the first
        age.

    Examples
    --------
    >>> import pandas as pd, scelo as sc
    >>> x = pd.DataFrame({"age": list(range(40, 80)), "deaths": [2, 3] * 20, "exposure": 1000})
    >>> e = sc.experience(x)
    >>> e.attrs["life_table"].head()
    """
    df = _frame(data)
    a = infer(df, "age", cols.get("age"))
    d = infer(df, "deaths", cols.get("deaths"), exclude=[a])
    e = infer(df, "exposure", cols.get("exposure"), exclude=[a, d])
    aet = ae(df, expected, age=a, deaths=d, exposure=e, band=band)
    g = graduate(df[[a, d, e]].rename(columns={a: "age", d: "deaths", e: "exposure"}), h=h)
    gq = pd.Series(g["graduated"].to_numpy(), index=g["age"].to_numpy(), name="qx")
    lt = life_table(gq)
    aet.notes.append(f"Graduated crude rates (WH h={h:g}) and the life table on them sit in attrs['graduated'] / attrs['life_table']; e({int(lt['age'].iloc[0])}) = {lt['ex'].iloc[0]:.2f} on the graduated basis.")
    aet.attrs["graduated"] = g
    aet.attrs["life_table"] = lt
    return aet


@tool
def price(data: Union[str, os.PathLike, pd.DataFrame], formula: str, *, family: str = "poisson", offset: Optional[str] = None, severity: Optional[str] = None,
          by: Optional[Union[str, Sequence[str]]] = None) -> Table:
    """Price a book in one call: fit a claim-frequency model, optionally a claim-severity model, and return the rating relativities.

    The frequency model is a generalised linear model (GLM) fitted with
    ``sc.glm`` on the formula given. When ``severity`` names a claim-amount
    column, a gamma GLM is fitted for the amount on the same rating
    factors, using the rows with a positive amount, and the two sets of
    relativities are multiplied into a pure-premium relativity per level.
    Rates multiply: rate = base rate × one relativity per factor. ::

        sc.price(df, "claims ~ C(region) + age", offset="exposure", severity="paid")

    Parameters
    ----------
    data : DataFrame, str or path
        The policies or claims, as a frame or as a file to load.
    formula : str
        The frequency model, ``"count ~ term + term"``: the claim-count
        column on the left, the rating factors on the right, ``C(name)``
        for a categorical (see ``sc.glm``).
    family : str, default "poisson"
        Distribution of the frequency model. Relativities need a log
        link, so it must be a family whose own link is log: ``"poisson"``
        (claim counts, the usual choice), ``"gamma"``, ``"tweedie"`` or
        ``"inverse_gaussian"``. ``"gaussian"`` and ``"binomial"`` raise an
        error here; fit those with ``sc.glm`` directly.
    offset : str, optional
        Column holding the exposure of each row; it enters the frequency
        model as log(offset).
    severity : str, optional
        Column holding the claim amount. Given, a gamma severity model is
        fitted and the result gains ``severity`` and ``pure_premium``
        columns. Left out, frequency only.
    by : str or sequence of str, optional
        Column or columns for the frequency × severity summary kept in
        ``attrs["summary"]`` (see ``sc.freq_sev``). The summary is made
        when ``by`` or ``severity`` is given.

    Returns
    -------
    Table
        One row per level of each rating factor (base levels marked
        ``(base)``, numeric terms as ``per unit``): ``factor``, ``level``,
        ``frequency`` (the frequency relativity) and, with ``severity``,
        ``severity`` (its relativity) and ``pure_premium`` (their product).
        The basis gives the base rates. ``attrs["frequency"]`` and
        ``attrs["severity"]`` hold the fitted models (``GLMResult``; the
        second is ``None`` without ``severity``) and ``attrs["summary"]``
        the frequency × severity table or ``None``.

    Examples
    --------
    >>> import scelo as sc
    >>> claims = sc.sample("claims")
    >>> claims["n"] = (claims["paid"] > 20000).astype(int)
    >>> sc.price(claims, "n ~ C(line)")
    """
    df = _frame(data)
    freq = glm(df, formula, family, offset=offset)
    rel = relativities(freq)
    out = rel.rename(columns={"relativity": "frequency"})
    sev_model = None
    if severity:
        rhs = formula.split("~", 1)[1]
        sev_model = glm(df[pd.to_numeric(df[severity], errors="coerce") > 0], f"{severity} ~{rhs}", "gamma")
        srel = relativities(sev_model).rename(columns={"relativity": "severity"})
        out = out.merge(srel[["factor", "level", "severity"]], on=["factor", "level"], how="left")
        out["pure_premium"] = out["frequency"] * out["severity"]
    t = Table(out.drop(columns=["estimate"], errors="ignore"), title=f"Pricing relativities · {formula}", basis=f"frequency {family} base {rel.attrs['base_rate']:.4g}" + (f" · severity gamma base {relativities(sev_model).attrs['base_rate']:.4g}" if sev_model else ""), stage="hard", notes=[
        "Relativities multiply: rate = base × Π relativity(level). Base levels are the most frequent level of each factor.",
    ])
    t.attrs.update(frequency=freq, severity=sev_model, summary=freq_sev(df, by, count=formula.split("~")[0].strip(), amount=severity, exposure=offset) if (by or severity) else None)
    return t


def quick(data: Union[str, os.PathLike, pd.DataFrame]) -> Table:
    """Take a first look at a file or a frame in one call: what each column holds, and what cleaning it needs.

    It runs ``sc.profile`` (one row per column: type, missing values,
    distinct values, summary figures), ``sc.describe`` (the descriptive
    statistics of the numeric columns) and ``sc.suggest`` (the cleaning
    steps the data asks for) and returns the profile with the other two
    attached. Nothing is changed in the data.

    Parameters
    ----------
    data : DataFrame, str or path
        A frame, or a file to load (anything ``sc.load`` reads: CSV, TSV,
        Excel, Parquet, JSON).

    Returns
    -------
    Table
        The profile, one row per column. Its notes say how many cleaning
        steps are proposed and how many of them are safe, and name the
        numeric column with the widest relative spread (coefficient of
        variation, CV). ``attrs["plan"]`` holds the cleaning plan from
        ``sc.suggest`` and ``attrs["describe"]`` the descriptive statistics
        (``None`` when the frame has no numeric column to describe).

    Examples
    --------
    >>> import scelo as sc
    >>> q = sc.quick(sc.sample("dirty"))
    >>> q.attrs["plan"]
    """
    from .clean import suggest

    df = _frame(data)
    p = profile(df)
    try:
        d = describe(df)
    except ValueError:
        d = None
    plan = suggest(df)
    p.notes.extend([f"Cleaning plan: {len(plan)} op(s) ({int(plan['safe'].sum()) if len(plan) else 0} safe); see attrs['plan'].",
                    *([f"Widest relative spread: `{d['column'].iloc[0]}` (CV {d['cv'].iloc[0]:.2f})."] if d is not None and d["cv"].notna().any() else [])])
    p.attrs.update(plan=plan, describe=d)
    return p


#: The one-screen map of the library as a single string: the main functions of each stage (soft data, tools, hard data,
#: charts) with a typical call. ``cheatsheet()`` prints it.
CHEATSHEET = """\
scelo · soft data → tools → hard data                 import scelo as sc
──────────────────────────────────────────────────────────────────────────
SOFT    df = sc.load("x.csv")        sc.profile(df)   sc.describe(df)   sc.tab(df,"line")
        sc.suggest(df)               sc.clean(df)     sc.clean(df,"all")  sc.combine(a,b)
TOOLS   life      sc.life_table()  sc.commutation(i=.04)  sc.factors(i=.04,n=10)  sc.premium()
                  sc.ae(df)  sc.ae_test(a,e)  sc.graduate(qx)  sc.lee_carter(df)  sc.kaplan_meier(df)  sc.basicterm(mp)
                  sc.epv(cf, x, i=.04)  sc.mx_to_qx(m)  sc.exposure(df, "start", "end")
                  sc.scr_life(mp)  sc.csm(mp, ra=.05)  sc.lifelib_run("basiclife", "BasicTerm_ME", mp)
        reserving sc.triangle(df)  sc.chain_ladder(tri)  sc.mack(tri)  sc.bf(tri)  sc.bootstrap(tri)
                  sc.reserve("claims.csv")
        finance   sc.discount_curve(.04)  sc.smith_wilson(t,r)  sc.pv(cf,.05)  sc.irr(cf)  sc.annuity_certain(10,.05)
                  sc.nominal(i,12)  sc.force(i)  sc.duration(cf,i)  sc.bond_price(100,.05,10,.06)
        risk      sc.var(x)  sc.tvar(x)  sc.aggregate_loss("poisson","lognormal",lam=5,mu=8,sigma=1)
                  sc.fit(x)  sc.credibility(df,"group","lr")  sc.aggregate_scr({...})  sc.risk_margin(scr,.04)
        pricing   sc.glm(df,"claims ~ C(region)+age","poisson",offset="exposure",base="first")  .relativities()
                  sc.freq_sev(df,"region")  sc.loss_ratio(df,"line")  sc.lift(y,pred)
        fairness  sc.fairness(df,"y","score","group")  sc.fairness_audit(df,"score","prot",["age"])
        climate   sc.ensemble(df,"t2m")  sc.return_period(x)  sc.parametric_trigger(x)
        forecast  sc.wmtr("pension scheme, weakening covenant")  sc.sensitivity(...)
        swarm     sc.council("…")  sc.society("…")  sc.augment(df,"…")   (Scelo IDE must be open: it runs the swarm)
HARD    sc.hard(t)  sc.report(t1,t2,to="pack.html")  sc.export(t,"out.xlsx")  sc.audit()  sc.verify(t)
CHARTS  sc.plot_rates(df,"country","lapsed")  sc.plot_relativities(glm)  sc.plot_projection(bt)  sc.plot_scr(s)  sc.plot_csm(c)
        sc.plot_bars(series)  sc.plot_lines(df,"x",["a","b"])  sc.plot_triangle(tri)  sc.save_figure(fig,"x.png")   (matplotlib)
        df.sc.clean()  df.sc.triangle().sc.mack()     ← the same functions as methods
"""


def cheatsheet() -> None:
    """Print the one-screen map of the library: the main functions of each stage with a typical call.

    The text is also available as the string ``sc.CHEATSHEET``.

    Returns
    -------
    None
        The cheat-sheet is printed, not returned.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.cheatsheet()
    """
    print(CHEATSHEET)
