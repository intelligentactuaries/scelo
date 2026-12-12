"""Fairness: group metrics and the IDE's protected-direction audit.

``fairness(df, y, pred, group)`` compares how a score or a decision treats
each group, with the standard group metrics (demographic parity, disparate
impact and the four-fifths rule, equal opportunity, equalised odds,
calibration by group). ``disparate_impact`` is the one ratio on its own.
``fairness_audit`` is the Hard Data layer's readout of indirect
discrimination (workspace/fairness.ts): it removes from a prediction what
the legitimate rating factors explain, measures how much of the rest lines
up with a protected attribute, and shows the same numbers after that link
is removed.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from ._audit import tool
from ._plain import plain_frame
from ._table import Table

__all__ = ["fairness", "disparate_impact", "fairness_audit", "parity"]


def _binary(s: pd.Series) -> np.ndarray:
    if pd.api.types.is_bool_dtype(s):
        return s.to_numpy(dtype=float, na_value=np.nan)
    v = pd.to_numeric(s, errors="coerce")
    if v.notna().all():
        return v.to_numpy(dtype=float)
    return s.map(lambda x: 1.0 if str(x).strip().lower() in ("1", "true", "yes", "y", "t") else 0.0).to_numpy()


@tool
def fairness(df: pd.DataFrame, y: str, pred: str, group: str, *, threshold: float = 0.5) -> Table:
    """Compare how a score or a decision treats each group: how often each group is selected, and how often the decision is right or wrong for it.

    Use it to check a pricing, underwriting, claims or fraud model for
    unequal treatment of, say, the sexes or the provinces. The rows are
    split by ``group``; in each group the decision (``pred``) is set against
    what actually happened (``y``), and the table gives one row per group
    with the measures below. The notes then state the gaps between the
    groups, which are the standard fairness tests:

    * demographic parity: every group is selected at the same rate (the gap
      is the highest selection rate minus the lowest);
    * disparate impact: each group's selection rate divided by the highest
      group's. The four-fifths rule flags a ratio below 0.8;
    * equal opportunity: among the cases whose outcome was 1, every group is
      selected at the same rate (the gap in the true positive rate);
    * equalised odds: that, and the same among the cases whose outcome was 0
      (the gap in the false positive rate).

    "Selected" means a positive decision, whatever that is in your data. If
    a positive decision is the bad one (flagged for investigation,
    declined), the group with the highest rate is the worst treated, not
    the best.

    Parameters
    ----------
    df : DataFrame
        One row per case (policy, applicant, claim).
    y : str
        Column holding what actually happened: 1 / 0, True / False, or text,
        where ``1``, ``true``, ``yes``, ``y`` and ``t`` (any case) count as
        1 and anything else as 0.
    pred : str
        Column holding the model's output: either a decision already (only
        0 and 1), or a score or probability. It is read as a score when any
        value lies strictly between 0 and 1 or above 1, and is then turned
        into a decision: 1 where the score is at or above ``threshold``.
    group : str
        Column holding the group of each case (sex, province, age band). Its
        values are read as text labels.
    threshold : float, default 0.5
        The score at or above which the decision is positive. Not used when
        ``pred`` is already a 0 / 1 decision.

    Returns
    -------
    Table
        One row per group, in order of first appearance:

        * the ``group`` column, under its own name: the group's label;
        * ``n``: number of cases;
        * ``base_rate``: share of the group whose outcome ``y`` is 1;
        * ``selection_rate``: share of the group with a positive decision;
        * ``tpr``: true positive rate (TPR), the share of the group's
          outcome-1 cases that got a positive decision;
        * ``fpr``: false positive rate (FPR), the share of the group's
          outcome-0 cases that got a positive decision;
        * ``precision``: of the group's positive decisions, the share whose
          outcome was 1 (calibration of the positive decision);
        * ``mean_score``: mean of ``pred``;
        * ``disparate_impact``: the group's selection rate divided by the
          highest selection rate of any group (1 for that group).

        The notes give the demographic parity gap, the lowest disparate
        impact and whether it passes the four-fifths rule, the
        equal-opportunity (TPR) gap and the equalised-odds FPR gap. The
        basis records the threshold.

    Examples
    --------
    >>> import scelo as sc
    >>> df = sc.sample("claims")
    >>> df["large"] = (df["paid"] > 20000).astype(int)   # a stand-in decision
    >>> sc.fairness(df, "settled", "large", "sex")
    """
    yy = _binary(df[y])
    pp = pd.to_numeric(df[pred], errors="coerce").to_numpy(dtype=float)
    dec = (pp >= threshold).astype(float) if np.nanmax(pp) > 1 or ((pp > 0) & (pp < 1)).any() else pp
    g = df[group].astype(str).to_numpy()
    rows = []
    for lv in pd.unique(g):
        m = g == lv
        sel = dec[m].mean()
        pos = yy[m] == 1
        neg = yy[m] == 0
        tpr = dec[m][pos].mean() if pos.any() else np.nan
        fpr = dec[m][neg].mean() if neg.any() else np.nan
        cal = yy[m][dec[m] == 1].mean() if (dec[m] == 1).any() else np.nan
        rows.append({group: lv, "n": int(m.sum()), "base_rate": yy[m].mean(), "selection_rate": sel, "tpr": tpr, "fpr": fpr, "precision": cal,
                     "mean_score": float(np.nanmean(pp[m]))})
    out = pd.DataFrame(rows)
    out["disparate_impact"] = out["selection_rate"] / out["selection_rate"].max()
    notes = [
        f"Demographic parity gap {out['selection_rate'].max() - out['selection_rate'].min():.3f}; disparate impact min {out['disparate_impact'].min():.3f}"
        + (" (below the four-fifths rule)" if out["disparate_impact"].min() < 0.8 else " (passes the four-fifths rule)") + ".",
        f"Equal-opportunity gap (TPR) {np.nanmax(out['tpr']) - np.nanmin(out['tpr']):.3f}; equalised-odds FPR gap {np.nanmax(out['fpr']) - np.nanmin(out['fpr']):.3f}.",
    ]
    return Table(out, title=f"Fairness · {pred} vs {y} by {group}", basis=f"threshold {threshold}", stage="hard", notes=notes)


def disparate_impact(df: pd.DataFrame, pred: str, group: str, threshold: float = 0.5) -> pd.Series:
    """Divide each group's selection rate by the highest group's: the ratio the four-fifths rule tests.

    The selection rate of a group is the share of its cases with a positive
    decision. Disparate impact is that rate divided by the rate of the group
    selected most often, so the most-selected group scores 1 and the others
    score between 0 and 1. Under the four-fifths rule a ratio below 0.8
    calls for an explanation. ``sc.parity`` is another name for this
    function; ``sc.fairness`` gives the same ratio beside the other group
    measures.

    Parameters
    ----------
    df : DataFrame
        One row per case.
    pred : str
        Column holding a 0 / 1 decision, or a score. When any value lies
        strictly between 0 and 1, or above 1, the column is read as a score
        and cut at ``threshold`` (the same reading as ``sc.fairness``);
        otherwise its 0 / 1 values are averaged as they are.
    group : str
        Column holding the group of each case. Its values are read as text
        labels.
    threshold : float, default 0.5
        The score at or above which the decision is positive. Not used
        when ``pred`` is already a 0 / 1 decision.

    Returns
    -------
    Series
        One value per group, indexed by the group's label in sorted order:
        its selection rate divided by the highest selection rate. The
        highest is 1.

    Examples
    --------
    >>> import scelo as sc
    >>> df = sc.sample("claims")
    >>> df["large"] = (df["paid"] > 20000).astype(int)
    >>> sc.disparate_impact(df, "large", "sex")
    """
    df = plain_frame(df)
    pp = pd.to_numeric(df[pred], errors="coerce").to_numpy(dtype=float)
    # the same reading of ``pred`` as ``fairness``: anything that is not plain 0 / 1 is a score to cut at the threshold
    dec = (pp >= threshold).astype(float) if np.nanmax(pp) > 1 or ((pp > 0) & (pp < 1)).any() else pp
    s = pd.Series(dec).groupby(df[group].astype(str).to_numpy()).mean()
    return s / s.max()


parity = disparate_impact


def _ols(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    Xi = np.column_stack([np.ones(len(y)), X])
    beta, *_ = np.linalg.lstsq(Xi, y, rcond=None)
    return Xi @ beta


@tool
def fairness_audit(df: pd.DataFrame, pred: str, protected: str, legitimate: Sequence[str]) -> Table:
    """Test a prediction for indirect discrimination: how much of what the legitimate rating factors do not explain lines up with a protected attribute.

    A model can discriminate indirectly: it never sees the protected
    attribute (sex, race, disability) but leans on other inputs that stand
    in for it. This audit looks for that in the predictions themselves:

    1. ``pred`` is regressed on the ``legitimate`` factors by ordinary least
       squares (OLS). The fitted part is what those factors explain; the
       residual is everything else in the prediction.
    2. ``alignment`` = corr(residual, protected)² × var(residual) /
       var(pred): the share of the prediction's variance that is both
       unexplained by the legitimate factors and in line with the protected
       attribute. 0 means the unexplained part has nothing to do with it.
    3. ``disparity`` = the absolute gap in mean prediction between the rows
       at or above the median of ``protected`` and the rows below it,
       divided by the standard deviation of the prediction. For a 0 / 1
       indicator that is the gap between the two groups in standard
       deviations.
    4. ``fit_to_legitimate`` says how closely the prediction follows its
       legitimate fit: 1 − Σ(prediction − fit)² / Σ(fit − mean fit)², so 1
       means identical.

    The ``after`` row repeats the three figures for a mitigated prediction:
    the legitimate fit plus the residual with its straight-line dependence
    on the protected attribute taken out. Alignment falls to zero by
    construction; the row shows what disparity is left and how closely the
    mitigated prediction follows the legitimate fit.

    Parameters
    ----------
    df : DataFrame
        One row per case.
    pred : str
        Numeric column holding the prediction to audit (a premium, a rate,
        a score).
    protected : str
        Numeric column holding the protected attribute: a 0 / 1 indicator
        of group membership, or a numeric stand-in. A text column raises an
        error that shows how to make the indicator.
    legitimate : sequence of str
        Numeric columns that may properly drive the prediction (age, sum
        assured, claims history).

    Returns
    -------
    Table
        Two rows, ``before`` and ``after`` mitigation, with columns
        ``stage``, ``alignment``, ``disparity`` and ``fit_to_legitimate``
        as defined above. The basis names the legitimate factors and the
        number of rows used. ``attrs["mitigated"]`` holds the mitigated
        prediction as a Series named ``<pred>_mitigated``, indexed like the
        rows used.

    Raises
    ------
    ValueError
        A column is not numeric, or fewer than 10 rows are complete (rows
        with a missing value in any of the columns are left out).

    Examples
    --------
    >>> import numpy as np, pandas as pd, scelo as sc
    >>> rng = np.random.default_rng(1)
    >>> df = pd.DataFrame({"age": rng.integers(18, 70, 400), "prot": rng.integers(0, 2, 400)})
    >>> df["score"] = 0.02 * df["age"] + 0.5 * df["prot"] + rng.normal(0, 0.1, 400)
    >>> sc.fairness_audit(df, "score", "prot", ["age"])
    """
    cols = [pred, protected, *legitimate]
    num = df[cols].apply(pd.to_numeric, errors="coerce")
    for c in cols:
        if num[c].notna().sum() == 0 and df[c].notna().any():
            raise ValueError(f'column "{c}" is not numeric: fairness_audit needs numbers, so pass a protected group as a 0/1 indicator '
                             f'(df["{c}_flag"] = df["{c}"].eq("…").astype(int)) or a numeric proxy')
    d = num.dropna()
    if len(d) < 10:
        raise ValueError("need at least 10 complete rows")
    p = d[pred].to_numpy(dtype=float)
    A = d[protected].to_numpy(dtype=float)
    L = d[list(legitimate)].to_numpy(dtype=float)
    fit = _ols(L, p)
    resid = p - fit

    def alignment(r: np.ndarray) -> float:
        if r.std() == 0 or A.std() == 0:
            return 0.0
        return float(np.corrcoef(r, A)[0, 1] ** 2 * r.var() / p.var())

    def disparity(x: np.ndarray) -> float:
        hi = A >= np.median(A)
        if hi.all() or not hi.any():
            hi = A > np.median(A)
        if hi.all() or not hi.any():
            return 0.0
        return float(abs(x[hi].mean() - x[~hi].mean()) / (x.std() if x.std() else 1))

    def r2(x: np.ndarray) -> float:
        target = _ols(L, p)
        return float(1 - np.sum((x - target) ** 2) / np.sum((target - target.mean()) ** 2)) if target.var() else 0.0

    resid_clean = resid - _ols(A[:, None], resid) + resid.mean()
    p_after = fit + resid_clean
    out = pd.DataFrame([
        {"stage": "before", "alignment": alignment(resid), "disparity": disparity(p), "fit_to_legitimate": r2(p)},
        {"stage": "after", "alignment": alignment(p_after - fit), "disparity": disparity(p_after), "fit_to_legitimate": r2(p_after)},
    ])
    t = Table(out, title=f"Protected-direction audit · {pred} vs {protected}", basis=f"legitimate: {', '.join(legitimate)} · n = {len(d):,}", stage="hard", notes=[
        "alignment = share of the prediction's non-legitimate variation aligned with the protected attribute; disparity = |mean gap| / sd across the protected median split. Mitigation orthogonalises the residual to the protected attribute and keeps the legitimate fit.",
    ])
    t.attrs["mitigated"] = pd.Series(p_after, index=d.index, name=f"{pred}_mitigated")
    return t
