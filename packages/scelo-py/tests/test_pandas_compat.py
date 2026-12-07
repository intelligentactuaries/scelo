"""What differs across pandas versions and string storages.

The library promises pandas >= 1.5, with or without pyarrow. pandas 3 with
pyarrow installed stores text in Arrow, and pandas 2.x compares ``attrs``
while it truncates a frame for display; both broke real sessions.
"""

import numpy as np
import pandas as pd
import pytest

import scelo as sc
from scelo.clean import date_parts_vec, recode

try:
    import pyarrow  # noqa: F401

    HAS_ARROW = True
except ImportError:
    HAS_ARROW = False

arrow = pytest.mark.skipif(not HAS_ARROW, reason="pyarrow not installed")


@arrow
def test_date_parts_on_arrow_strings():
    s = pd.Series(["Jan 5, 2024", "not a date at all", "5 Sept 2024", "hello there"], dtype="string[pyarrow]")
    parts = date_parts_vec(s)
    assert parts["year"].iloc[0] == 2024 and parts["month"].iloc[0] == 1 and parts["day"].iloc[0] == 5
    assert parts["year"].iloc[2] == 2024 and parts["month"].iloc[2] == 9
    assert parts["year"].iloc[[1, 3]].isna().all()


@arrow
def test_suggest_and_clean_with_arrow_string_storage():
    with pd.option_context("mode.string_storage", "pyarrow"):
        dirty = sc.sample("dirty")
        plan = sc.suggest(dirty)
        assert len(plan) == 12 and "parse-dates" in set(plan["op"])
        assert "Nothing to clean." in sc.clean(sc.clean(dirty, "all"), "all").notes


@arrow
def test_profile_suggest_clean_on_arrow_columns():
    dirty = sc.sample("dirty")
    # columns holding text alone (``active`` mixes 1 / 0 numbers with "yes" / "no": as strings they change the evidence)
    text = [c for c in dirty.columns if dirty[c].dtype == object and dirty[c].dropna().map(lambda v: isinstance(v, str)).all()]
    arrowed = dirty.astype({c: "string[pyarrow]" for c in text})
    assert len(sc.profile(arrowed)) == dirty.shape[1]
    assert set(sc.suggest(arrowed)["op"]) == set(sc.suggest(dirty)["op"])
    assert sc.clean(arrowed, "all").shape == sc.clean(dirty, "all").shape
    assert sc.tab(arrowed, "Region")["count"].sum() == len(dirty)


def test_tables_print_when_attrs_hold_arrays():
    res = sc.reserve(sc.sample("claims"))
    sub = sc.active_subspace(sc.sample("workspace-demo"), "annuity_60")
    with pd.option_context("display.width", 60, "display.max_columns", 4, "display.max_rows", 4):
        text, html = repr(res), res._repr_html_()
        assert "Reserve summary" in text and "Reserve summary" in html
        assert "direction" in repr(sub[["direction", "sensitivity_share", "variance_share", "name"]])
    assert isinstance(res.attrs, dict) and res.attrs  # printing leaves the attrs alone


def test_recode_skips_missing_cells():
    df = pd.DataFrame({"x": pd.array(["a", None, "b"], dtype="string")})
    out = recode(df, "x", "a", "A")
    assert out["x"].iloc[0] == "A" and pd.isna(out["x"].iloc[1]) and out["x"].iloc[2] == "b"


def test_fairness_audit_names_a_text_column():
    df = pd.DataFrame({"age": np.arange(40), "race": ["a", "b"] * 20, "score": np.linspace(0, 1, 40)})
    with pytest.raises(ValueError, match='column "race" is not numeric'):
        sc.fairness_audit(df, "score", "race", ["age"])


# ── any column pandas can hand a user ──────────────────────────────────────
#
# Nullable (Int64 / Float64 / string / boolean), categorical, Arrow-backed and
# object-of-numbers columns all reach the tools as the plain columns ``load``
# makes (scelo._plain), so the answers match the plain frame's and no tool
# meets pd.NA. The user never converts anything.

from scelo._plain import floats, plain, plain_frame  # noqa: E402


def _variants(df):
    out = {
        "convert_dtypes": df.convert_dtypes(),
        "category": df.astype({c: "category" for c in df.columns if df[c].dtype == object}),
        "object": df.convert_dtypes().astype(object),  # numbers and pd.NA held in object columns
    }
    if HAS_ARROW and int(pd.__version__.split(".")[0]) >= 2:
        out["arrow"] = df.convert_dtypes(dtype_backend="pyarrow")
    return out


@pytest.mark.parametrize("key", ["dirty", "claims", "lifelib-mp", "climate"])
def test_every_dtype_gives_the_plain_answer(key):
    base = sc.sample(key)
    plan = sc.suggest(base)[["op", "cells", "columns"]].to_dict("records")
    prof = sc.profile(base)[["column", "type", "missing", "unique"]].to_dict("records")
    cleaned = sc.clean(base, "all")
    for name, df in _variants(base).items():
        assert sc.suggest(df)[["op", "cells", "columns"]].to_dict("records") == plan, name
        assert sc.profile(df)[["column", "type", "missing", "unique"]].to_dict("records") == prof, name
        got = sc.clean(df, "all")
        assert list(got.columns) == list(cleaned.columns), name
        for c in got.columns:
            a, b = got[c], cleaned[c]
            if pd.api.types.is_numeric_dtype(b) and not pd.api.types.is_bool_dtype(b):
                assert np.allclose(floats(a), floats(b), equal_nan=True), (name, c)
            else:
                assert a.astype(str).tolist() == b.astype(str).tolist(), (name, c)


def test_categorical_frame_runs_every_soft_tool():
    dirty = sc.sample("dirty").astype("category")
    assert len(sc.suggest(dirty)) == 12
    assert "Nothing to clean." in sc.clean(sc.clean(dirty, "all"), "all").notes
    assert len(sc.profile(dirty)) == dirty.shape[1]
    assert set(sc.types(dirty)) <= {"number", "date", "string", "bool"}
    assert sc.missing(dirty)["missing"].sum() > 0 and sc.unique(dirty).sum() > 0
    assert sc.tab(dirty, "Region")["count"].sum() == len(dirty)


def test_nullable_gaps_in_the_cleaning_ops():
    df = pd.DataFrame({
        "premium": pd.array([100, 120, None, 110, 90, 105, 5000, 98], dtype="Int64"),
        "region": pd.array(["west", "west", None, "east", "west", "east", "west", "east"], dtype="string"),
        "smoker": pd.array([True, None, False, True, False, True, False, False], dtype="boolean"),
        "join_year": pd.array([2019, 2020, None, 2099, 2021, 2022, 2018, 2020], dtype="Int64"),
    })
    out = sc.impute(df)  # a median of 102.5 into an Int64 column, a mode into a string column
    assert out["premium"].notna().all() and out["region"].notna().all() and out["was_missing_premium"].sum() == 1
    assert sc.cap_outliers(df)["premium"].max() < 5000
    assert pd.isna(sc.future_years(df)["join_year"].iloc[3])
    d = sc.diff(df, df.assign(smoker=~df["smoker"]))
    assert set(d["column"]) == {"smoker"} and len(d) == 7


def test_object_column_of_numbers_is_numeric():
    s = pd.Series([3, 5, 2, None, 4, 1, 7, 8], dtype=object)  # ints in an object column, as astype(object) or JSON leave them
    assert sc.column_type(s) == "number"
    assert sc.profile(pd.DataFrame({"n": s}))["min"].iloc[0] == 1.0
    assert plain(pd.Series([True, False, None], dtype=object)).dtype == "boolean"


def test_reserve_and_pricing_on_nullable_columns():
    claims = sc.sample("claims").convert_dtypes()
    ref = sc.reserve(sc.sample("claims"))
    assert np.allclose(sc.reserve(claims)["ibnr"].to_numpy(dtype=float), ref["ibnr"].to_numpy(dtype=float), equal_nan=True)
    a = pd.Series(pd.array([1, 0, 2, None, 3, 0], dtype="Int64"))
    p = pd.Series(pd.array([0.5, 0.1, 0.9, 0.2, None, 0.05], dtype="Float64"))
    assert np.isfinite(sc.gini(a.fillna(0), p.fillna(0)))
    df = pd.DataFrame({"pred": p, "grp": pd.Categorical(list("ababab")), "y": pd.array([True, False, None, True, True, False], dtype="boolean")})
    assert len(sc.disparate_impact(df, "pred", "grp")) == 2
    assert len(sc.fairness(df, "y", "pred", "grp")) == 2


def test_plain_reads_each_kind():
    cases = [
        (pd.array([1, None], dtype="Int64"), "float64"),
        (pd.array([1, 2], dtype="Int64"), "int64"),
        (pd.array([1.5, None], dtype="Float64"), "float64"),
        (pd.array(["a", None], dtype="string"), "object"),
        (pd.Categorical(["a", None]), "object"),
        (pd.Categorical([1, None]), "float64"),
        (pd.arrays.SparseArray([0.0, 1.5, np.nan]), "float64"),
        (pd.array([True, None], dtype="boolean"), "boolean"),  # what the booleans op writes: kept
    ]
    for arr, dtype in cases:
        out = plain(pd.Series(arr, name="c"))
        assert str(out.dtype) == dtype, (arr, out.dtype)
        assert out.name == "c" and not any(v is pd.NA for v in out.tolist() if dtype != "boolean")
    df = pd.DataFrame({"a": [1, 2], "b": [1.5, 2.5]})
    assert plain_frame(df) is df  # nothing to convert: the same object, no copy
    t = sc.profile(df)
    t2 = t.copy()
    t2["column"] = t2["column"].astype("category")
    assert isinstance(plain_frame(t2), sc.Table) and plain_frame(t2).title == t.title


@arrow
def test_plain_reads_arrow_columns():
    if int(pd.__version__.split(".")[0]) < 2:
        pytest.skip("ArrowDtype needs pandas 2")
    import pyarrow as pa

    s = {
        "int": (pd.Series([1, None], dtype="int64[pyarrow]"), "float64"),
        "str": (pd.Series(["a", None], dtype=pd.ArrowDtype(pa.large_string())), "object"),
        "bool": (pd.Series([True, None], dtype="bool[pyarrow]"), "boolean"),
        "ts": (pd.Series(pd.to_datetime(["2024-01-01", None])).astype("timestamp[us][pyarrow]"), "datetime64[ns]"),
        "date": (pd.Series([pd.Timestamp("2024-01-01").date(), None], dtype=pd.ArrowDtype(pa.date32())), "datetime64[ns]"),
    }
    for name, (col, dtype) in s.items():
        assert str(plain(col).dtype) == dtype, name
