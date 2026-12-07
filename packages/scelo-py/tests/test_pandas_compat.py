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
