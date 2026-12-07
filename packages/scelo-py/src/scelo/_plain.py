"""Plain columns: any pandas column read the way Scelo's rules expect.

No scelo imports here, so the audit decorator can use it as well as every
module that reads a frame.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# Scelo's rules read numpy-backed columns: numbers as int64 / float64 (NaN for
# a gap), text as object (None for a gap), dates as datetime64. pandas can
# hand a user much else: nullable Int64 / Float64 / string / boolean columns
# whose gap is pd.NA (and pd.NA has no truth value), Arrow-backed columns
# (pandas 3 with pyarrow, ``dtype_backend="pyarrow"``), categoricals (whose
# ``map`` maps the categories and returns another categorical), sparse
# columns. ``plain`` reads any of them as the column ``load`` would have
# produced, so no tool has to know which pandas or which reader made it.
# Nullable boolean stays: it is what the booleans op writes, and every tool
# reads it as bool.

def _needs_plain(col: pd.Series) -> bool:
    dt = col.dtype
    if dt == object:
        return False
    if isinstance(dt, pd.CategoricalDtype) or isinstance(dt, pd.SparseDtype):
        return True
    if pd.api.types.is_extension_array_dtype(dt):
        if isinstance(dt, pd.BooleanDtype) or isinstance(dt, pd.DatetimeTZDtype):
            return False
        return True
    return False


def _object_with_none(col: pd.Series) -> pd.Series:
    out = col.astype(object)
    miss = col.isna().to_numpy(dtype=bool)
    if miss.any():
        out = out.copy()
        out[miss] = None
    return out


def _plain_numeric(col: pd.Series) -> pd.Series:
    has_na = bool(col.isna().any())
    kind = getattr(getattr(col.dtype, "numpy_dtype", None), "kind", "f")
    if kind in "iu" and not has_na:
        return col.astype("int64" if kind == "i" else "uint64")
    return pd.Series(col.to_numpy(dtype="float64", na_value=np.nan), index=col.index, name=col.name)


_NUMBER_KINDS = frozenset({"integer", "floating", "mixed-integer-float", "decimal"})


def _plain_object(col: pd.Series) -> pd.Series:
    """An object column: numbers alone (``astype(object)``, JSON records) read as numbers, True / False alone
    as boolean, and a pd.NA gap as None. Text is returned as it is."""
    kind = pd.api.types.infer_dtype(col, skipna=True)  # C speed; stops at the first cell that breaks the kind
    if kind in _NUMBER_KINDS:
        vals = col.to_numpy(dtype=object, copy=True)
        vals[pd.isna(vals)] = np.nan
        out = pd.to_numeric(pd.Series(vals, index=col.index, name=col.name), errors="coerce")
        return out.astype("float64") if out.dtype == object or kind == "decimal" else out
    if kind == "boolean":
        return col.astype("boolean")
    miss = col.isna().to_numpy(dtype=bool)
    # the distinct gap markers (None, NaN, NaT, pd.NA: at most a handful), so the check is C speed
    if miss.any() and any(v is pd.NA for v in pd.unique(col.to_numpy()[miss])):
        return _object_with_none(col)  # pd.NA left in an object column by astype(object)
    return col


def plain(col: pd.Series) -> pd.Series:
    """``col`` as Scelo reads it: numpy-backed numbers, object text with None for a gap, datetime64 dates.

    Nullable, Arrow-backed, categorical and sparse columns are converted, and
    an object column holding numbers alone (or True / False alone) is read as
    such; a column already plain is returned as it is (no copy).
    """
    if not _needs_plain(col):
        return _plain_object(col) if col.dtype == object else col
    dt = col.dtype
    if isinstance(dt, pd.SparseDtype):
        return plain(col.sparse.to_dense())
    if isinstance(dt, pd.CategoricalDtype):
        # the values themselves (a gap is NaN / NaT), then read as their own type
        vals = pd.Series(col.to_numpy(), index=col.index, name=col.name)
        text = vals.dtype == object or dt.categories.dtype == object or pd.api.types.is_string_dtype(dt.categories)
        return _object_with_none(vals.astype(object)) if text else plain(vals)
    if pd.api.types.is_bool_dtype(dt):  # Arrow bool
        return col.astype("boolean")
    if pd.api.types.is_datetime64_any_dtype(dt) or getattr(getattr(dt, "numpy_dtype", None), "kind", "") == "M":
        tz = getattr(getattr(dt, "pyarrow_dtype", None), "tz", None)
        out = pd.to_datetime(col.astype(object), errors="coerce", utc=bool(tz))
        out = out.dt.tz_convert(tz) if tz else out
        return out.astype("datetime64[ns, %s]" % tz) if tz else out.astype("datetime64[ns]")
    if pd.api.types.is_numeric_dtype(dt):
        return _plain_numeric(col)
    return _object_with_none(col)


def floats(values) -> np.ndarray:
    """A float array from a list, an array or any Series (nullable, categorical, Arrow); a gap is NaN.

    ``np.asarray(series, dtype=float)`` refuses a nullable column with a gap
    on older pandas; this does not.
    """
    if isinstance(values, pd.Series):
        s = plain(values)
        if pd.api.types.is_bool_dtype(s):
            return s.to_numpy(dtype="float64", na_value=np.nan)
        return pd.to_numeric(s, errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
    if isinstance(values, pd.Index):
        return floats(pd.Series(values))
    return np.asarray(values, dtype=float)


def plain_frame(df: pd.DataFrame) -> pd.DataFrame:
    """``df`` with every column :func:`plain`; the same object when nothing needed converting.

    Columns are replaced by position on a copy, so a :class:`~scelo.Table`
    stays a Table with its notes and basis, and repeated names survive.
    """
    out = None
    for i in range(df.shape[1]):
        col = df.iloc[:, i]
        p = plain(col)
        if p is col:
            continue
        if out is None:
            out = df.copy()
        out.isetitem(i, p)
    return df if out is None else out
