"""Workspace: the Hard Data layer's "global workspace" diagnostics.

A model with many inputs often turns on only a few combinations of them.
These diagnostics find those combinations. The vocabulary: a *driver* is an
input column; a *head* is a column being explained (a reported figure); a
*code* is one underlying direction, a weighted mix of the drivers; the
*broadcast* is the table of weights that says how strongly each code feeds
each head; the *workspace* is the small set of codes everything passes
through.

A port of the IDE's numpy bottleneck bridge (apps/web/.../bridges/
bottleneckPython.ts) and the active-subspace pieces around it: which few
directions in the drivers the report heads actually turn on, how sparse and
non-negative the broadcast from codes to heads is, and whether the codes are
causally aligned with the marginal slopes. The linear special case with one
code is exactly the Lee–Carter mortality model; see Denewade (2026), "A
Global Workspace for Actuarial Models".
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from ._alias import numeric_columns
from ._audit import tool
from ._table import Table

__all__ = ["bottleneck", "active_subspace", "participation_ratio"]


def participation_ratio(eigenvalues: Sequence[float]) -> float:
    """Count how many directions really matter in a set of eigenvalues: the participation ratio (Σλ)² / Σλ².

    The eigenvalues of a covariance matrix say how much of the variation
    each direction carries. When one eigenvalue holds everything the ratio
    is 1; when k eigenvalues are equal and the rest are zero it is k. In
    between it is a fractional "effective number" of directions.

    Parameters
    ----------
    eigenvalues : sequence of float
        The eigenvalues (λ). Zero and negative entries are ignored.

    Returns
    -------
    float
        (sum of the eigenvalues)² / (sum of their squares); 0 when none is
        positive.

    Examples
    --------
    >>> import scelo as sc
    >>> sc.participation_ratio([1, 1, 1, 0])
    3.0
    """
    w = np.asarray(eigenvalues, dtype=float)
    w = w[w > 0]
    return float(w.sum() ** 2 / np.sum(w ** 2)) if w.size else 0.0


def _name_code(loadings: np.ndarray, cols: Sequence[str]) -> str:
    order = np.argsort(-np.abs(loadings))
    top = abs(loadings[order[0]])
    parts = []
    for j in order[:3]:
        if abs(loadings[j]) >= 0.35 * top and top > 0:
            parts.append(f"{str(cols[j]).replace('_', ' ').replace('-', ' ')} {'up' if loadings[j] > 0 else 'down'}")
    return ", ".join(parts) if parts else "mixed"


@tool
def bottleneck(df: pd.DataFrame, columns: Optional[Sequence[str]] = None, r: int = 3, l1: float = 1e-3, max_rows: int = 20_000) -> Table:
    """Find the few underlying directions (codes) behind a set of numeric columns and show how strongly each code feeds each column.

    The columns are standardised (mean 0, standard deviation 1) and their
    ``r`` leading principal directions are taken: the eigenvectors of their
    covariance matrix with the largest eigenvalues, as in principal
    component analysis (PCA). These are the codes, each named after the
    columns that weigh most in it ("mortality trend up, cohort effect
    down"). Every column, called a head here, is then rebuilt from the
    codes with weights that may not be negative; small weights are pushed
    to exactly zero by a penalty. The table of weights, heads × codes, is
    the broadcast. Four figures say how good the picture is:

    * participation ratio (PR): the effective number of codes in use;
    * reconstruction R²: the share of the columns' variance the codes
      reproduce, averaged over the columns;
    * causal alignment: how well each code's weights match the slopes of
      the columns on that code (squared correlation, averaged over codes);
    * sparsity: the share of weights that are practically zero (below 2 %
      of the largest).

    Parameters
    ----------
    df : DataFrame
        One row per observation (policy, scenario, model run).
    columns : sequence of str, optional
        The columns to analyse. Left out, every numeric column. Rows with a
        missing value in any of them are left out.
    r : int, default 3
        Number of codes to keep. It is held between 1 and the number of
        columns minus 1.
    l1 : float, default 0.001
        Strength of the penalty that pushes small broadcast weights to zero
        (an L1, or lasso, penalty). Larger gives a sparser broadcast.
    max_rows : int, default 20000
        A larger frame is thinned to about this many rows by taking every
        k-th row, to keep the fit fast.

    Returns
    -------
    Table
        The broadcast: one row per column (index ``head``) and one column
        per code, named ``code k: <name>``, holding the weight, 0 or
        positive, with which the code feeds that column. The basis line
        gives the four figures. ``attrs`` holds ``participation_ratio``,
        ``reconstruction_r2``, ``causal_alignment``, ``sparsity``,
        ``code_loadings`` (a DataFrame, columns × codes, of each code's
        make-up) and ``eigenvalues`` (all of them, largest first).

    Raises
    ------
    ValueError
        Fewer than 10 complete rows or fewer than 3 columns.

    Examples
    --------
    >>> import scelo as sc
    >>> b = sc.bottleneck(sc.sample("workspace-demo").iloc[:, :6], r=2)
    >>> b.attrs["causal_alignment"]
    """
    cols = list(columns) if columns is not None else numeric_columns(df)
    X = df[cols].apply(pd.to_numeric, errors="coerce").dropna()
    if len(X) > max_rows:
        X = X.iloc[:: max(1, len(X) // max_rows)]
    X = X.to_numpy(dtype=float)
    if X.shape[0] < 10 or X.shape[1] < 3:
        raise ValueError("need at least 10 complete rows and 3 numeric columns")
    r = max(1, min(r, X.shape[1] - 1))
    mu = X.mean(0)
    sd = X.std(0, ddof=1)
    sd[sd < 1e-9] = 1
    Z = (X - mu) / sd
    C = np.cov(Z, rowvar=False)
    w, V = np.linalg.eigh(C)
    order = np.argsort(w)[::-1]
    w, V = w[order], V[:, order]
    Vr = V[:, :r].copy()
    codes = Z @ Vr
    rowsum = Z.sum(1)
    for k in range(r):
        if rowsum.std() > 0 and codes[:, k].std() > 0 and np.corrcoef(codes[:, k], rowsum)[0, 1] < 0:
            Vr[:, k] *= -1
            codes[:, k] *= -1
    G = codes.T @ codes
    lr = 1 / (np.trace(G) + 1e-9)
    B = np.zeros((X.shape[1], r))
    for c in range(X.shape[1]):
        b = np.zeros(r)
        g = codes.T @ Z[:, c]
        for _ in range(300):
            b = np.maximum(0, b - lr * (G @ b - g + l1))
        B[c] = b
    recon = codes @ B.T
    ss_res = ((Z - recon) ** 2).sum(0)
    ss_tot = (Z ** 2).sum(0)
    r2 = float(np.mean(np.clip(1 - ss_res / np.where(ss_tot > 0, ss_tot, 1), 0, 1)))
    aligns = []
    for k in range(r):
        zk = codes[:, k]
        slopes = np.array([np.cov(Z[:, c], zk)[0, 1] / zk.var() if zk.var() > 0 else 0 for c in range(X.shape[1])])
        if B[:, k].std() > 0 and slopes.std() > 0:
            aligns.append(np.corrcoef(B[:, k], slopes)[0, 1] ** 2)
    align = float(np.mean(aligns)) if aligns else 0.0
    pr = participation_ratio(w[:r])
    sparsity = float(np.mean(np.abs(B) < 0.02 * np.abs(B).max())) if B.size and np.abs(B).max() > 0 else 1.0
    names = [_name_code(Vr[:, k], cols) for k in range(r)]
    out = pd.DataFrame(B, index=pd.Index(cols, name="head"), columns=[f"code {k + 1}: {n}" for k, n in enumerate(names)])
    t = Table(out, title=f"Workspace bottleneck · {r} codes · {X.shape[0]:,} rows", basis=f"PR {pr:.2f} · reconstruction R² {r2:.2f} · causal alignment {align:.2f} · sparsity {sparsity:.2f}", stage="hard", notes=[
        "Codes are the leading eigenvectors of the standardised driver covariance, oriented positively; the broadcast B ≥ 0 is fitted by projected gradient with an L1 penalty (300 steps).",
        "Participation ratio = effective number of codes; causal alignment = how well each code's broadcast matches the marginal slopes of the heads on that code.",
    ])
    t.attrs.update(participation_ratio=pr, reconstruction_r2=r2, causal_alignment=align, sparsity=sparsity, code_loadings=pd.DataFrame(Vr, index=cols, columns=names), eigenvalues=w)
    return t


@tool
def active_subspace(df: pd.DataFrame, readout: str, drivers: Optional[Sequence[str]] = None, *, max_rows: int = 20_000) -> Table:
    """Find the few combinations of inputs that an output actually responds to (its active subspace), and how much each one matters.

    An output (the readout: a premium, a reserve, an annuity value) may
    depend on many drivers yet change along only a few directions in them.
    To find those directions the readout is first approximated by a
    quadratic surface in the standardised drivers (a regression on the
    drivers, their squares and their pairwise products). The gradient of
    that surface, the direction of steepest change, is taken at every row,
    and the matrix C = E[∇f ∇fᵀ], the average of the gradients' outer
    products, is split into its eigenvectors. An eigenvector with a large
    eigenvalue is a direction along which the readout changes a lot; one
    with a near-zero eigenvalue can be ignored.

    Each direction is reported with its sensitivity share (how much of the
    readout's responsiveness it carries) beside its variance share (how
    much of the drivers' own variation lies along it). A direction can
    carry most of the decision and almost none of the variance: that is the
    workspace signature, and it is why a method that looks only at
    variance, such as principal component analysis (PCA), can miss what
    matters.

    Parameters
    ----------
    df : DataFrame
        One row per observation.
    readout : str
        The output column to explain.
    drivers : sequence of str, optional
        The input columns. Left out, every numeric column except
        ``readout``. Rows with a missing value are left out.
    max_rows : int, default 20000
        A larger frame is thinned to about this many rows by taking every
        k-th row.

    Returns
    -------
    Table
        One row per direction, the most important first, six at most:

        * ``direction``: its rank, 1 for the most sensitive;
        * ``eigenvalue``: mean squared slope of the readout along it;
        * ``sensitivity_share``: its eigenvalue as a share of the total;
        * ``variance_share``: the share of the drivers' variance along it;
        * ``name``: the drivers that weigh most in it, with their sign;
        * ``loadings``: every driver with a weight of at least 0.2 in it.

        The basis gives the number of drivers, the R² of the quadratic
        approximation (how far to trust it), the rank (the number of
        directions with an eigenvalue above 0.1 % of the largest) and the
        participation ratio (PR). ``attrs`` holds ``rank``,
        ``participation_ratio``, ``surrogate_r2``, ``sensitivity_spectrum``
        (all eigenvalues of C), ``variance_spectrum`` (eigenvalues of the
        drivers' covariance) and ``directions`` (the eigenvectors, one per
        column).

    Examples
    --------
    >>> import scelo as sc
    >>> ws = sc.sample("workspace-demo")
    >>> sc.active_subspace(ws, "annuity_60", ["mortality_trend", "cohort_effect", "smoking_index", "crude_rate"])
    """
    cols = list(drivers) if drivers is not None else [c for c in numeric_columns(df) if c != readout]
    d = df[cols + [readout]].apply(pd.to_numeric, errors="coerce").dropna()
    if len(d) > max_rows:
        d = d.iloc[:: max(1, len(d) // max_rows)]
    X = d[cols].to_numpy(dtype=float)
    y = d[readout].to_numpy(dtype=float)
    mu, sd = X.mean(0), X.std(0, ddof=1)
    sd[sd < 1e-9] = 1
    Z = (X - mu) / sd
    n, p = Z.shape
    # quadratic surrogate: y ~ b0 + Σ b_i z_i + Σ_{i<=j} c_ij z_i z_j
    feats = [np.ones(n)] + [Z[:, i] for i in range(p)] + [Z[:, i] * Z[:, j] for i in range(p) for j in range(i, p)]
    F = np.column_stack(feats)
    beta, *_ = np.linalg.lstsq(F, y, rcond=None)
    yhat = F @ beta
    r2 = float(1 - np.sum((y - yhat) ** 2) / np.sum((y - y.mean()) ** 2)) if y.var() > 0 else 0.0
    # gradient at every row
    lin = beta[1:1 + p]
    quad = np.zeros((p, p))
    idx = 1 + p
    for i in range(p):
        for j in range(i, p):
            quad[i, j] = beta[idx]
            idx += 1
    grads = np.tile(lin, (n, 1))
    for i in range(p):
        for j in range(i, p):
            if i == j:
                grads[:, i] += 2 * quad[i, j] * Z[:, i]
            else:
                grads[:, i] += quad[i, j] * Z[:, j]
                grads[:, j] += quad[i, j] * Z[:, i]
    Cf = grads.T @ grads / n
    w, V = np.linalg.eigh(Cf)
    order = np.argsort(w)[::-1]
    w, V = w[order], V[:, order]
    var_eig = np.sort(np.linalg.eigvalsh(np.cov(Z, rowvar=False)))[::-1]
    tau = 1e-3 * w[0] if w[0] > 0 else 0
    rank = int((w > tau).sum())
    rows = []
    for k in range(min(6, p)):
        vshare = float(V[:, k] @ np.cov(Z, rowvar=False) @ V[:, k] / var_eig.sum()) if var_eig.sum() > 0 else 0.0
        rows.append({"direction": k + 1, "eigenvalue": w[k], "sensitivity_share": w[k] / w.sum() if w.sum() > 0 else 0, "variance_share": vshare, "name": _name_code(V[:, k], cols),
                     "loadings": ", ".join(f"{c}:{V[j, k]:+.2f}" for j, c in enumerate(cols) if abs(V[j, k]) >= 0.2)})
    out = pd.DataFrame(rows)
    pr = participation_ratio(w)
    t = Table(out, title=f"Active subspace · {readout}", basis=f"{p} drivers · surrogate R² {r2:.2f} · rank {rank} · PR {pr:.2f}", stage="hard", notes=[
        "Directions are eigenvectors of C = E[∇f∇fᵀ] for a quadratic surrogate of the readout; sensitivity share is the share of C's trace, variance share the share of input variance the direction occupies.",
        f"Workspace variance fraction {sum(r_['variance_share'] for r_ in rows[:rank]):.3f} over the {rank} active directions.",
    ])
    t.attrs.update(rank=rank, participation_ratio=pr, surrogate_r2=r2, sensitivity_spectrum=w, variance_spectrum=var_eig, directions=V)
    return t
