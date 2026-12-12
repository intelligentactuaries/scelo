"""Combine: joining and appending datasets with the IDE's rules.

``combine(a, b, c, ...)`` decides for you, one dataset at a time: when the
columns line up it appends (with exact-duplicate removal), when a shared
high-cardinality key with value overlap exists it left-joins on it.
``suggest_combine`` shows the evidence behind each decision; ``join`` /
``append`` are the explicit forms. All four take any number of datasets, as
separate arguments or as one list. ``diff`` and ``tieout`` compare two
frames cell by cell.

Join semantics follow apps/web/src/components/Scelo/combineData.ts: the
key is matched case-insensitively, the first right-hand match wins (a join
never multiplies rows), clashing column names get ``_2``, ``_3`` …
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from ._audit import tool
from ._plain import plain_frame
from ._table import Table

__all__ = ["combine", "suggest_combine", "join", "append", "diff", "tieout", "stack"]

Frames = Union[pd.DataFrame, Sequence[pd.DataFrame]]
_LEFT = ("left", "join", "join-left")
_INNER = ("inner", "join-inner")

_ID_LIKE = re.compile(r"(^|_)(id|key|number|no|policy|claim|member|customer|client)s?($|_)", re.I)
_SAMPLE_LIMIT = 5000


def _norm(c: Any) -> str:
    return str(c).strip().lower()


def _aliases(base: pd.DataFrame, other: pd.DataFrame) -> Dict[str, str]:
    """other column → base column with the same normalised name."""
    base_map = {_norm(c): c for c in base.columns}
    return {c: base_map[_norm(c)] for c in other.columns if _norm(c) in base_map}


def _uniqueness(s: pd.Series) -> float:
    head = s.head(_SAMPLE_LIMIT)
    nn = head[~head.isna() & (head.astype(str) != "")]
    return nn.astype(str).nunique() / len(nn) if len(nn) else 0.0


def _overlap(a: pd.Series, b: pd.Series) -> float:
    ha = a.head(_SAMPLE_LIMIT)
    ha = ha[~ha.isna() & (ha.astype(str) != "")].astype(str)
    hb = set(b.head(_SAMPLE_LIMIT).dropna().astype(str))
    return float(ha.isin(hb).mean()) if len(ha) else 0.0


def _keys(base: pd.DataFrame, other: pd.DataFrame) -> List[Dict[str, Any]]:
    out = []
    for oc, bc in _aliases(base, other).items():
        u = max(_uniqueness(base[bc]), _uniqueness(other[oc]))
        if u < 0.9:
            continue
        ov = _overlap(base[bc], other[oc])
        if ov < 0.3:
            continue
        score = ov * u + (0.15 if _ID_LIKE.search(str(bc)) else 0.0)
        out.append({"key": bc, "right_key": oc, "uniqueness": u, "overlap": ov, "score": score})
    return sorted(out, key=lambda k: -k["score"])


def _frames(fn: str, base: Any, others: Sequence[Any]) -> List[pd.DataFrame]:
    """``fn(a, b, c)``, ``fn([a, b, c])`` and ``fn(a, [b, c])`` as one flat list of frames (at least two)."""
    out: List[pd.DataFrame] = []
    for x in (base, *others):
        items = list(x.values()) if isinstance(x, dict) else list(x) if isinstance(x, (list, tuple)) else [x]
        for f in items:
            if not isinstance(f, pd.DataFrame):
                raise TypeError(f"{fn} combines data frames; got {type(f).__name__}. Pass them one after another or as one list: {fn}(a, b, c) or {fn}([a, b, c]).")
            out.append(plain_frame(f))
    if len(out) < 2:
        raise ValueError(f"{fn} needs at least two datasets; got {len(out)}.")
    return out


def _split_legacy(others: Sequence[Any]) -> Tuple[List[Any], List[Any]]:
    """Frames first, then whatever was passed positionally after them (the pre-0.1.3 ``key`` / ``dedupe`` positions)."""
    n = len(others)
    while n and not isinstance(others[n - 1], (pd.DataFrame, list, tuple, dict)):
        n -= 1
    return list(others[:n]), list(others[n:])


def _per_step(name: str, value: Any, steps: int) -> List[Any]:
    """One value for every step, or a list with one value per added dataset."""
    if isinstance(value, (list, tuple)):
        if len(value) != steps:
            raise ValueError(f"{name} has {len(value)} value(s) but {steps} dataset(s) are being added: give one value, or one per added dataset.")
        return list(value)
    return [value] * steps


def _how(how: Optional[str]) -> str:
    h = str(how).strip().lower() if how is not None else "left"
    if h in _LEFT:
        return "left"
    if h in _INNER:
        return "inner"
    raise ValueError(f"how={how!r} is not a join this function does: use \"left\" (keep every base row) or \"inner\" (keep only base rows with a match).")


def _suggest2(base: pd.DataFrame, other: pd.DataFrame) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    al = _aliases(base, other)
    union = base.shape[1] + other.shape[1] - len(al)
    schema_overlap = len(al) / union if union else 0.0
    keys = _keys(base, other)
    best = keys[0] if keys else None
    if schema_overlap >= 0.8 and best and best["overlap"] >= 0.7 and other.shape[1] > len(al):
        strategy, key, conf, dedupe = "join-left", best["key"], 0.75, False
    elif schema_overlap >= 0.8:
        strategy, key, dedupe = "append", None, True
        conf = 0.6 if (best and best["overlap"] >= 0.7) else 0.9
    elif best and best["overlap"] >= 0.5:
        strategy, key, conf, dedupe = "join-left", best["key"], min(0.95, best["score"]), False
    else:
        strategy, key, dedupe = "append", None, False
        conf = 0.5 if schema_overlap >= 0.5 else 0.25
    row = {"strategy": strategy, "key": key, "right_key": best["right_key"] if (best and key) else None, "confidence": conf,
           "dedupe_exact": dedupe, "schema_overlap": schema_overlap, "shared_columns": len(al), "candidate_keys": ", ".join(k["key"] for k in keys)}
    return row, keys


@tool
def suggest_combine(base: Frames, *others: Frames) -> Table:
    """Say how two or more datasets should be combined, append or join, and show the evidence for it.

    Each added dataset is compared with what has been combined so far. It is
    appended (rows added below) when at least 80 % of the columns line up,
    and joined (columns added alongside) when the two share a column that is
    at least 90 % unique and whose values overlap by at least 50 %. This is
    the decision ``combine`` takes; nothing is combined here.

    Parameters
    ----------
    base : DataFrame or list of DataFrames
        The first dataset, or all of them as one list.
    *others : DataFrame
        The datasets to add, in order. Any number.

    Returns
    -------
    Table
        One row per added dataset: ``strategy`` ("append" or "join-left"),
        ``key`` and ``right_key`` (the join columns in the base and in the
        added dataset, empty for an append), ``confidence`` (0 to 1: 0.7 and
        over is high, 0.4 and over medium), ``dedupe_exact`` (whether exact
        duplicate rows would be dropped), ``schema_overlap`` (share of
        columns the two have in common), ``shared_columns`` and
        ``candidate_keys``. With more than one added dataset a ``dataset``
        column numbers them from 2. ``attrs["keys"]`` holds the scored
        candidate keys of the first step, ``attrs["steps"]`` of every step.

    Examples
    --------
    >>> sc.suggest_combine(policies, claims)
    >>> sc.suggest_combine([jan, feb, mar])
    """
    frames = _frames("suggest_combine", base, others)
    rows: List[Dict[str, Any]] = []
    steps: List[List[Dict[str, Any]]] = []
    out = frames[0]
    for i, other in enumerate(frames[1:], start=2):
        row, keys = _suggest2(out, other)
        rows.append({"dataset": i, **row} if len(frames) > 2 else row)
        steps.append(keys)
        if i <= len(frames) - 1:  # what the next dataset will be compared with
            out = _join2(out, other, row["key"], row["right_key"], "left")[0] if row["strategy"] == "join-left" else _append2(out, other, bool(row["dedupe_exact"]))[0]
    t = Table(pd.DataFrame(rows), title="Combine suggestion", stage="soft", notes=[
        "Append when ≥ 80 % of the columns line up (with exact-duplicate removal); join-left when a ≥ 90 %-unique shared column has ≥ 50 % value overlap. Confidence ≥ 0.7 high, ≥ 0.4 medium.",
    ])
    if len(frames) > 2:
        t.notes.append("Each dataset is compared with the combination of the ones before it.")
    t.attrs["keys"] = steps[0]
    t.attrs["steps"] = steps
    return t


def _join2(base: pd.DataFrame, other: pd.DataFrame, key: Optional[str], right_key: Optional[str], how: str) -> Tuple[pd.DataFrame, str, str]:
    """One join step: (frame, the key used, the note)."""
    if key is None:
        ks = _keys(base, other)
        if not ks:
            raise KeyError("no shared key column: pass key=<column>")
        key, right_key = ks[0]["key"], ks[0]["right_key"]
    if key not in base.columns:
        raise KeyError(f"key {key} not in base dataset")
    rk = right_key or next((c for c in other.columns if _norm(c) == _norm(key)), key)
    if rk not in other.columns:
        raise KeyError(f"key {rk} not in second dataset")
    base_set = {_norm(c) for c in base.columns}
    rename: Dict[str, str] = {}
    for c in other.columns:
        if c == rk:
            continue
        name = str(c)
        if _norm(name) in base_set:
            n = 2
            while _norm(f"{c}_{n}") in base_set:
                n += 1
            name = f"{c}_{n}"
        base_set.add(_norm(name))
        rename[c] = name
    right = other.rename(columns=rename)
    rk_vals = right[rk].astype(str)
    valid = ~right[rk].isna() & (rk_vals != "")
    dup_right = int(rk_vals[valid].duplicated().sum())
    right = right[valid].drop_duplicates(subset=[rk], keep="first")
    right = right.rename(columns={rk: "__key__"})
    right["__key__"] = right["__key__"].astype(str)
    left = pd.DataFrame(base).copy()
    left["__key__"] = base[key].astype(str).where(~base[key].isna() & (base[key].astype(str) != ""), None)
    merged = left.merge(right, on="__key__", how="left" if how == "left" else "inner", sort=False)
    matched = int(merged[list(rename.values())[0]].notna().sum()) if rename else len(merged)
    merged = merged.drop(columns=["__key__"])
    note = (f"{matched:,} of {len(base):,} base rows matched; {len(base) - matched:,} unmatched{' kept with nulls' if how == 'left' else ' dropped'}; {dup_right} duplicate right keys ignored (first wins)."
            + (f" Renamed: {', '.join(f'{k}→{v}' for k, v in rename.items() if k != v)}." if any(k != v for k, v in rename.items()) else ""))
    return merged, str(key), note


@tool
def join(base: Frames, *others: Frames, key: Union[None, str, Sequence[Optional[str]]] = None,
         right_key: Union[None, str, Sequence[Optional[str]]] = None, how: str = "left") -> Table:
    """Add the columns of one or more datasets to a base dataset by matching rows on a key column.

    The join never multiplies rows: keys are compared as text, and when an
    added dataset holds a key more than once its first row wins. A column
    whose name is already in use is renamed with ``_2``, ``_3`` and so on.
    With several datasets each is joined in turn onto the result so far.

    Parameters
    ----------
    base : DataFrame or list of DataFrames
        The dataset whose rows are kept, or all the datasets as one list
        (the first is the base).
    *others : DataFrame
        The datasets to join on, in order. Any number.
    key : str or list of str, optional
        The key column in ``base``. Left out, the best shared column is
        chosen: nearly unique, values overlapping, a name that looks like an
        identifier preferred. Give a list to use a different key for each
        added dataset.
    right_key : str or list of str, optional
        The key column in the added dataset when it is named differently.
        Left out, the column with the same name as ``key`` is used, whatever
        its case.
    how : {"left", "inner"}, default "left"
        ``"left"`` keeps every base row and leaves the new columns empty
        where nothing matched. ``"inner"`` keeps only the base rows that
        found a match in every added dataset. ("join" and "join-left" mean
        "left"; "join-inner" means "inner".)

    Returns
    -------
    Table
        The base rows with the added columns. The notes say, for each
        dataset, how many rows matched, how many did not, how many duplicate
        keys were ignored and which columns were renamed.

    Examples
    --------
    >>> sc.join(policies, claims, key="policy_id")
    >>> sc.join(policies, claims, payments, key="policy_id")
    """
    others_, legacy = _split_legacy(others)
    if legacy:  # join(a, b, "policy_id", "Policy_ID", "inner"): the positions before 0.1.3
        key, right_key, how = (legacy + [key, right_key, how][len(legacy):])[:3] if len(legacy) <= 3 else (None, None, None)
        if len(legacy) > 3:
            raise TypeError("join takes data frames, then key=, right_key= and how= by name.")
    frames = _frames("join", base, others_)
    steps = len(frames) - 1
    keys, rkeys, h = _per_step("key", key, steps), _per_step("right_key", right_key, steps), _how(how)
    out = frames[0]
    notes: List[str] = []
    used: List[str] = []
    for i, other in enumerate(frames[1:]):
        out, k, note = _join2(out, other, keys[i], rkeys[i], h)
        used.append(k)
        notes.append(note if steps == 1 else f"dataset {i + 2} on {k}: {note}")
    title = f"{h} join on {used[0]}" if steps == 1 else f"{h} join · {steps + 1} datasets on {', '.join(dict.fromkeys(used))}"
    return Table(out, title=title, stage="soft", notes=notes)


def _append2(base: pd.DataFrame, other: pd.DataFrame, dedupe: bool) -> Tuple[pd.DataFrame, str]:
    """One append step: (frame, the note)."""
    al = _aliases(base, other)
    mapped = other.rename(columns=al)
    new_cols = [c for c in mapped.columns if c not in base.columns]
    out = pd.concat([pd.DataFrame(base), pd.DataFrame(mapped)], ignore_index=True, sort=False)[list(base.columns) + new_cols]
    n_before = len(out)
    if dedupe:
        out = out.drop_duplicates().reset_index(drop=True)
    note = (f"{len(other):,} rows appended; {len(new_cols)} new column(s); {n_before - len(out):,} exact duplicates dropped." if dedupe
            else f"{len(other):,} rows appended; {len(new_cols)} new column(s).")
    return out, note


@tool
def append(base: Frames, *others: Frames, dedupe: bool = True) -> Table:
    """Stack one or more datasets below a base dataset, lining the columns up by name.

    Column names are matched whatever their case or surrounding spaces. Every
    column of every dataset is kept: the base's columns first, in its order,
    then any new ones, empty where a dataset did not have them. ``stack`` is
    another name for this function.

    Parameters
    ----------
    base : DataFrame or list of DataFrames
        The first dataset, or all of them as one list.
    *others : DataFrame
        The datasets to add below it, in order. Any number.
    dedupe : bool, default True
        Drop rows that are exact duplicates of an earlier row, in every
        column. ``False`` keeps every row.

    Returns
    -------
    Table
        All the rows. The notes say, for each added dataset, how many rows
        and new columns it brought and how many duplicates were dropped.

    Examples
    --------
    >>> sc.append(jan, feb)
    >>> sc.append([jan, feb, mar], dedupe=False)
    """
    others_, legacy = _split_legacy(others)
    if legacy:  # append(a, b, False): the position before 0.1.3
        if len(legacy) != 1 or not isinstance(legacy[0], (bool, np.bool_)):
            raise TypeError("append takes data frames, then dedupe=True or False by name.")
        dedupe = bool(legacy[0])
    frames = _frames("append", base, others_)
    out = frames[0]
    notes: List[str] = []
    for i, other in enumerate(frames[1:]):
        out, note = _append2(out, other, dedupe)
        notes.append(note if len(frames) == 2 else f"dataset {i + 2}: {note}")
    return Table(out, title="append" if len(frames) == 2 else f"append · {len(frames)} datasets", stage="soft", notes=notes)


stack = append


@tool
def combine(base: Frames, *others: Frames, key: Union[None, str, Sequence[Optional[str]]] = None,
            how: Union[None, str, Sequence[Optional[str]]] = None) -> Table:
    """Combine two or more datasets into one, choosing for each whether to append its rows or join its columns.

    Datasets are added one at a time to the result so far. Unless ``how``
    says otherwise, each step does what ``suggest_combine`` proposes: append
    when the columns line up, join on a shared key when one exists. The
    notes record every step and how confident the choice was.

    Parameters
    ----------
    base : DataFrame or list of DataFrames
        The first dataset, or all of them as one list.
    *others : DataFrame
        The datasets to add, in order. Any number.
    key : str or list of str, optional
        The key column for the joins. Left out, each join picks its own (see
        ``join``). A list gives one key per added dataset; use ``None`` in
        the list for a step that should choose for itself.
    how : str or list of str, optional
        What to do at each step. Left out (or ``None``), each step is
        chosen from the data. One value applies to every step; a list gives
        one per added dataset.

        - ``"append"``: stack the rows below, dropping exact duplicates.
        - ``"join"``, ``"join-left"`` or ``"left"``: join on the key and
          keep every row of the result so far.
        - ``"inner"`` or ``"join-inner"``: join and keep only the rows that
          found a match.

    Returns
    -------
    Table
        The combined dataset, with one or two notes per step.

    Examples
    --------
    >>> sc.combine(policies, claims)                       # decided from the data
    >>> sc.combine([jan, feb, mar], how="append")
    >>> sc.combine(policies, claims, payments, how=["join", "join"], key="policy_id")
    """
    frames = _frames("combine", base, others)
    steps = len(frames) - 1
    hows, keys = _per_step("how", how, steps), _per_step("key", key, steps)
    out: pd.DataFrame = frames[0]
    notes: List[str] = []
    for i, other in enumerate(frames[1:]):
        h = None if hows[i] is None else str(hows[i]).strip().lower()
        if h == "append":
            step = append(out, other)
        elif h in _LEFT:
            step = join(out, other, key=keys[i])
        elif h in _INNER:
            step = join(out, other, key=keys[i], how="inner")
        elif h is None or h in ("auto", "suggest"):
            s = suggest_combine(out, other).iloc[0]
            step = join(out, other, key=keys[i] or s["key"], right_key=None if keys[i] else s["right_key"]) if s["strategy"] == "join-left" else append(out, other, dedupe=bool(s["dedupe_exact"]))
            notes.append(f"{s['strategy']} (confidence {s['confidence']:.2f})")
        else:
            raise ValueError(f"how={hows[i]!r} is not a way to combine: use \"append\", \"join\" (left join), \"inner\", or leave it out to let each step be chosen from the data.")
        notes.extend(step.notes)
        out = step
    t = Table(out, title=f"combine · {steps + 1} datasets", stage="soft", notes=notes)
    return t


def diff(a: pd.DataFrame, b: pd.DataFrame, key: Optional[str] = None, tol: float = 0.0) -> Table:
    """List the cells in which two versions of a dataset differ, for example before and after a change.

    The rows of the two frames are paired, by a key column or by
    position, and every column the two share is compared cell by cell.
    Number columns differ when the gap is larger than ``tol``; all other
    columns are compared as text. A cell missing in both is not a
    difference; a cell missing in one only is. Rows and columns that only
    one frame has are not compared, only counted in the note.

    Parameters
    ----------
    a : DataFrame
        The first version.
    b : DataFrame
        The second version.
    key : str, optional
        The column that identifies a row in both frames (a policy or claim
        number). Rows are paired on equal values of it, so the row order
        may differ. It must hold each value once in each frame: a repeated
        value is refused, because its rows could not be paired. Left out: rows are
        paired by position, the first with the first.
    tol : float, default 0.0
        The largest gap between two numbers that still counts as equal.
        The default reports every difference, however small; use, say,
        0.005 to ignore rounding in cents.

    Returns
    -------
    Table
        One row per differing cell, with the columns

        - ``key``: the row's value of ``key``, or its position counted
          from 0 when no key was given;
        - ``column``: the column the cell is in;
        - ``a`` and ``b``: the two values;
        - ``delta``: ``a`` minus ``b`` for number columns, empty for the
          others.

        The title gives the number of differing cells. The note gives the
        number of rows paired, the rows only in ``a`` and only in ``b``,
        and the columns only one of them has.

    Examples
    --------
    >>> a = pd.DataFrame({"id": [1, 2, 3], "paid": [100.0, 200.0, 300.0]})
    >>> b = pd.DataFrame({"id": [1, 2, 4], "paid": [100.0, 250.0, 300.0]})
    >>> d = sc.diff(a, b, key="id")
    >>> d[["key", "column", "delta"]].values.tolist()
    [[2, 'paid', -50.0]]
    >>> len(sc.diff(a, b, key="id", tol=60))
    0
    """
    a, b = plain_frame(a), plain_frame(b)
    if key:
        for name, frame in (("a", a), ("b", b)):
            dup = frame[key][frame[key].duplicated()]
            if len(dup):
                raise ValueError(f"diff pairs rows by `{key}`, so each value may occur once: {dup.iloc[0]!r} occurs more than once in {name}")
        a2 = a.set_index(key)
        b2 = b.set_index(key)
    else:
        a2, b2 = a.reset_index(drop=True), b.reset_index(drop=True)
    cols = [c for c in a2.columns if c in b2.columns]
    idx = a2.index.intersection(b2.index)
    rows = []
    for c in cols:
        va, vb = a2.loc[idx, c], b2.loc[idx, c]
        num = all(pd.api.types.is_numeric_dtype(x) and not pd.api.types.is_bool_dtype(x) for x in (va, vb))
        if num:
            d = (pd.to_numeric(va, errors="coerce") - pd.to_numeric(vb, errors="coerce")).abs()
            m = (d > tol) | (va.isna() != vb.isna())
        else:
            m = ((va.astype(str) != vb.astype(str)) & ~(va.isna() & vb.isna())).astype(bool)
        for k in idx[m.to_numpy()]:
            rows.append({"key": k, "column": c, "a": va[k], "b": vb[k], "delta": (va[k] - vb[k]) if num else None})
    out = pd.DataFrame(rows, columns=["key", "column", "a", "b", "delta"])
    only_a = [c for c in a2.columns if c not in b2.columns]
    only_b = [c for c in b2.columns if c not in a2.columns]
    return Table(out, title=f"diff · {len(out)} differing cells", stage="hard", notes=[
        f"{len(idx):,} aligned rows; rows only in a: {len(a2.index.difference(b2.index))}, only in b: {len(b2.index.difference(a2.index))}; columns only in a: {only_a or 'none'}, only in b: {only_b or 'none'}.",
    ])


def tieout(a: Union[pd.DataFrame, pd.Series, float], b: Union[pd.DataFrame, pd.Series, float], tol: float = 1e-6, rel: bool = False) -> bool:
    """Check that two results agree: two numbers, two columns or two whole tables, to within a tolerance.

    Use it to confirm that a figure computed two ways, or in two tools,
    is the same. Tables and columns are compared cell by cell in the order
    given: the first row with the first row, the first column with the
    first column. Row labels and column names are not looked at. Cells
    that are numbers on both sides must be within the tolerance; all other
    cells (text, or missing on either side) must read the same as text.

    Parameters
    ----------
    a : number, Series or DataFrame
        The first result.
    b : number, Series or DataFrame
        The second result. When the two do not have the same number of
        rows and columns the answer is ``False``.
    tol : float, default 1e-6
        The largest gap that still counts as agreement.
    rel : bool, default False
        How ``tol`` is read. ``False``: as an absolute gap, |a - b| at
        most ``tol``. ``True``: as a share of the larger of the two
        figures, |a - b| at most ``tol`` times max(|a|, |b|), so 0.01
        means within 1 %.

    Returns
    -------
    bool
        ``True`` when every cell agrees, ``False`` otherwise.

    Examples
    --------
    >>> sc.tieout(100.0, 100.0000001)
    True
    >>> sc.tieout(100, 101, tol=0.02, rel=True)
    True
    >>> sc.tieout(pd.Series([1.0, 2.0]), pd.Series([1.0, 2.5]))
    False
    """
    if np.isscalar(a) and np.isscalar(b):
        d = abs(float(a) - float(b))
        return d <= (tol * max(abs(float(a)), abs(float(b)), 1e-300) if rel else tol)
    A = plain_frame(pd.DataFrame(a) if not isinstance(a, pd.DataFrame) else a)
    B = plain_frame(pd.DataFrame(b) if not isinstance(b, pd.DataFrame) else b)
    if A.shape != B.shape:
        return False
    An = A.apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    Bn = B.apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    num = ~np.isnan(An) & ~np.isnan(Bn)
    if rel:
        ok = np.abs(An[num] - Bn[num]) <= tol * np.maximum(np.abs(An[num]), np.abs(Bn[num]))
    else:
        ok = np.abs(An[num] - Bn[num]) <= tol
    if not ok.all():
        return False
    rest = ~num
    return bool((A.astype(str).to_numpy()[rest] == B.astype(str).to_numpy()[rest]).all()) if rest.any() else True
