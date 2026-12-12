"""What the 0.1.3 round of user feedback asked for, pinned.

Per-column cleaning, combining any number of datasets, a swarm that says it
is a separate program, charts that survive a damaged matplotlib install and
say when there is no CSM to draw, argument help an editor can show, and the
code faults found while the descriptions were rewritten.
"""

from __future__ import annotations

import http.server
import inspect
import json
import threading
import warnings

import numpy as np
import pandas as pd
import pytest

import scelo as sc
from scelo import swarm as swarm_mod


# ── clean: one column, one method ───────────────────────────────────────────────

def test_clean_per_column_methods():
    d = sc.sample("dirty")
    out = sc.clean(d, {"premium_zar": "parse-numbers", "Joined Date": "parse-dates", "age": ["sentinels", "median"]})
    assert pd.api.types.is_numeric_dtype(out["premium_zar"])
    assert "was_missing_age" in out.columns
    notes = "\n".join(out.notes)
    assert "premium_zar: parse numbers" in notes and "Joined Date: parse dates" in notes and "as asked" in notes
    # columns that were not named are left exactly as they were
    for c in d.columns:
        if c not in ("premium_zar", "Joined Date", "age"):
            assert out[c].astype(str).tolist() == d[c].astype(str).tolist(), c
    assert len(out) == len(d)  # a per-column plan never drops rows


def test_clean_per_column_settings_and_errors():
    d = sc.sample("dirty")
    out = sc.clean(d, {"age": {"impute": 40}})
    assert out["age"].isna().sum() == 0
    with pytest.raises(KeyError, match="Did you mean"):
        sc.clean(d, {"premium_zr": "parse-numbers"})
    with pytest.raises((KeyError, ValueError), match="no-such-step"):
        sc.clean(d, {"age": "no-such-step"})
    with pytest.raises(ValueError):
        sc.clean(d, {"age": "drop-duplicates"})  # a whole-table step cannot be given to one column
    with pytest.raises(ValueError):
        sc.clean(d, {"age": "impute"}, columns=["age"])


def test_clean_limited_to_columns():
    d = sc.sample("dirty")
    out = sc.clean(d, columns=["premium_zar", "Joined Date"])
    assert list(out.columns) == list(d.columns) and len(out) == len(d)
    assert pd.api.types.is_numeric_dtype(out["premium_zar"])
    for c in d.columns:
        if c not in ("premium_zar", "Joined Date"):
            assert out[c].astype(str).tolist() == d[c].astype(str).tolist(), c
    with pytest.raises(ValueError):
        sc.clean(d, "drop-duplicates", columns=["age"])
    # naming every column is the same as naming none, for the column steps
    whole = sc.clean(d, ["parse-numbers", "trim"])
    limited = sc.clean(d, ["parse-numbers", "trim"], columns=list(d.columns))
    assert whole.astype(str).equals(limited.astype(str))


def test_clean_default_is_unchanged():
    d = sc.sample("dirty")
    assert sc.clean(d).astype(str).equals(sc.clean(d, "safe").astype(str))
    assert sc.clean(d, None).shape == sc.clean(d).shape


# ── combine: any number of datasets ─────────────────────────────────────────────

def _three():
    a = pd.DataFrame({"policy_id": [1, 2, 3], "premium": [100.0, 200.0, 300.0]})
    b = pd.DataFrame({"policy_id": [1, 2, 4], "claims": [10.0, 0.0, 5.0]})
    c = pd.DataFrame({"policy_id": [1, 3], "region": ["north", "south"]})
    return a, b, c


def test_join_three_datasets():
    a, b, c = _three()
    out = sc.join(a, b, c, key="policy_id")
    assert list(out.columns) == ["policy_id", "premium", "claims", "region"] and len(out) == 3
    assert out["region"].tolist()[0] == "north" and pd.isna(out["region"].tolist()[1])
    assert out.equals(sc.join(sc.join(a, b, key="policy_id"), c, key="policy_id")[out.columns])
    assert sc.join([a, b, c], key="policy_id").equals(out) and sc.join(a, [b, c], key="policy_id").equals(out)
    inner = sc.join(a, b, c, key="policy_id", how="inner")
    assert inner["policy_id"].tolist() == [1]
    with pytest.raises(ValueError):
        sc.join(a, b, how="outer")
    with pytest.raises((TypeError, ValueError)):
        sc.join(a)


def test_two_dataset_calls_still_read_the_old_positions():
    a, b, _ = _three()
    assert sc.join(a, b, "policy_id").equals(sc.join(a, b, key="policy_id"))
    assert len(sc.append(a, a, False)) == 6 and len(sc.append(a, a)) == 3


def test_append_and_combine_many():
    a, b, c = _three()
    y1, y2, y3 = a, a.assign(policy_id=a["policy_id"] + 10), a.assign(policy_id=a["policy_id"] + 20)
    assert len(sc.append(y1, y2, y3)) == 9 and len(sc.stack([y1, y2, y3])) == 9
    s = sc.suggest_combine(a, b, c)
    assert len(s) == 2 and "dataset" in s.columns
    assert "dataset" not in sc.suggest_combine(a, b).columns
    out = sc.combine(a, b, c)
    assert {"premium", "claims", "region"} <= set(out.columns)
    assert len(sc.combine(y1, y2, y3, how="append")) == 9


# ── the swarm is a separate program, and says so ────────────────────────────────

class _Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_connect_checks_and_explains():
    try:
        with pytest.warns(UserWarning, match="cannot reach the swarm at http://127.0.0.1:1"):
            sc.connect("http://127.0.0.1:1")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            sc.connect("http://127.0.0.1:1", check=False)
        with pytest.raises(sc.SwarmError) as e:
            sc.swarm_status()
        msg = str(e.value)
        assert "http://127.0.0.1:1" in msg and "separate program" in msg and "Scelo IDE" in msg
    finally:
        sc.connect(None, check=False)


def test_connect_uses_the_address_it_is_given(monkeypatch):
    monkeypatch.delenv("SCELO_SWARM_URL", raising=False)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert sc.connect(url) == url
        assert sc.swarm_url() == url
        monkeypatch.setenv("SCELO_SWARM_URL", url)
        assert sc.connect(None, check=False) == url
    finally:
        srv.shutdown()
        monkeypatch.delenv("SCELO_SWARM_URL", raising=False)
        sc.connect(None, check=False)


# ── charts ──────────────────────────────────────────────────────────────────────

def test_charts_survive_a_missing_last_resort_font(monkeypatch):
    matplotlib = pytest.importorskip("matplotlib")
    from scelo import viz
    if "font.enable_last_resort" not in matplotlib.rcParams:
        pytest.skip("this matplotlib has no last-resort font")
    monkeypatch.setattr(viz, "_LAST_RESORT_MISSING", None)
    monkeypatch.setattr(viz, "_last_resort_font", lambda: "/nonexistent/mpl-data/fonts/ttf/LastResortHE-Regular.ttf")
    with matplotlib.rc_context():
        matplotlib.rcParams["font.enable_last_resort"] = True
        fig = sc.plot_projection(sc.basicterm(sc.sample("lifelib-mp")))
        assert matplotlib.rcParams["font.enable_last_resort"] is False
        assert fig is not None


def test_plot_csm_says_when_the_contracts_are_onerous():
    pytest.importorskip("matplotlib")
    mp = sc.sample("lifelib-mp")
    onerous = sc.csm(mp, ra=0.05)
    assert float(onerous["csm_close"].abs().max()) == 0 and onerous.attrs["loss_component"] > 0
    fig = sc.plot_csm(onerous)
    text = " ".join(t.get_text() for t in fig.texts)
    assert "onerous" in text and "Loss component" in text and "PV premiums" in text
    assert [t.get_text() for t in fig.axes[0].get_yticklabels()] == ["0"]
    profitable = sc.csm(mp, sc.BasicTermAssumptions(premium_mult=3), ra=0.05)
    fig = sc.plot_csm(profitable)
    assert "onerous" not in " ".join(t.get_text() for t in fig.texts)
    assert any("CSM at issue" in t.get_text() for t in fig.axes[0].texts)


# ── argument help an editor can show ────────────────────────────────────────────

def test_every_public_function_documents_its_arguments():
    missing = []
    for name in sc.__all__:
        obj = getattr(sc, name)
        if not inspect.isfunction(obj):
            continue
        doc = inspect.getdoc(obj) or ""
        params = [p for p in inspect.signature(obj).parameters.values()]
        if not doc.strip():
            missing.append(f"{name}: no description")
            continue
        if params and "Parameters" not in doc:
            missing.append(f"{name}: no Parameters section")
            continue
        for p in params:
            if p.name not in doc:
                missing.append(f"{name}: {p.name} not described")
    assert not missing, "\n".join(missing)


def test_tools_keep_their_own_signature():
    sig = inspect.signature(sc.clean)
    assert list(sig.parameters)[:2] == ["df", "ops"] and "columns" in sig.parameters
    assert "others" in inspect.signature(sc.join).parameters


# ── code faults found while the descriptions were rewritten ─────────────────────

def test_event_columns_may_be_floats():
    km = pd.DataFrame({"duration": [1, 2, 3, 4, 5, 6], "status": [1.0, 0.0, 1.0, 1.0, 0.0, 1.0]})
    a = sc.kaplan_meier(km)
    b = sc.kaplan_meier(km.astype({"status": int}))
    assert len(a) == len(b) == 4 and a["S"].tolist() == b["S"].tolist()
    d = pd.DataFrame({"start": ["2020-01-01"], "end": ["2022-01-01"], "age": [40.5], "died": [1.0]})
    assert sc.exposure(d, "start", "end", event="died")["deaths"].sum() == 1


def test_unknown_names_are_refused_clearly():
    with pytest.raises(ValueError, match="unknown mortality basis"):
        sc.qx("am92")
    tri = sc.triangle(sc.sample("claims"))
    with pytest.raises(ValueError, match="average"):
        sc.ldf(tri, average="median")
    with pytest.raises(ValueError, match="method"):
        sc.tail([1.5, 1.2, 1.1], method="weibull")
    with pytest.raises(ValueError, match="method"):
        sc.aggregate_loss("poisson", "lognormal", method="exact", lam=5, mu=8, sigma=1)
    with pytest.raises(ValueError, match="engine"):
        sc.glm(sc.sample("claims").assign(n=1), "n ~ C(line)", "poisson", engine="scipy")


def test_distribution_names_ignore_capitals():
    a = sc.aggregate_loss("Poisson", "Lognormal", method="fft", lam=5, mu=8, sigma=1, n=256)
    b = sc.aggregate_loss("poisson", "lognormal", method="fft", lam=5, mu=8, sigma=1, n=256)
    assert pd.DataFrame(a).equals(pd.DataFrame(b))
    x = np.random.default_rng(1).lognormal(8, 1, 200)
    f = sc.fit(x, dists=["Lognormal"])
    assert not str(f["params"].iloc[0]).startswith("failed")


def test_wide_triangle_with_dev_labels_and_an_origin_column():
    tri = sc.from_wide(pd.DataFrame({"dev 0": [1.0, 2.0], "dev 1": [3.0, None]}, index=[2019, 2020]))
    assert list(tri.columns) == [0, 1] and list(tri.index) == [2019, 2020]
    tri = sc.from_wide(pd.DataFrame({"origin": [2019, 2020], "0": [1.0, 2.0], "1": [3.0, None]}))
    assert list(tri.index) == [2019, 2020] and tri.shape == (2, 2)


def test_hull_white_holds_the_last_theta():
    short = sc.hull_white(0.04, theta=[0.004, 0.005], horizon=3, n_paths=20)
    full = sc.hull_white(0.04, theta=[0.004, 0.005, 0.005], horizon=3, n_paths=20)
    assert pd.DataFrame(short).equals(pd.DataFrame(full))


def test_fairness_and_disparate_impact_read_a_score_the_same_way():
    df = pd.DataFrame({"g": list("aabb"), "s": [10, 60, 70, 80], "y": 1})
    di = sc.disparate_impact(df, "s", "g", 50)
    assert abs(di["a"] - 0.5) < 1e-12 and abs(di["b"] - 1) < 1e-12


def test_aal_pairs_losses_with_frequencies():
    assert abs(sc.aal([1e6, None, 5e6], frequencies=[0.1, 0.5, 0.01]) - 150_000) < 1e-6
    with pytest.raises(ValueError, match="one value per event"):
        sc.aal([1e6, 5e6], frequencies=[0.1])


def test_html_export_writes_every_row(tmp_path):
    t = sc.as_table(pd.DataFrame({"x": range(200)}))
    p = sc.save(t, tmp_path / "x.html")
    assert p.read_text(encoding="utf-8").count("<tr") >= 200
    sc.report(t, to=tmp_path / "new" / "folder" / "r.md")
    assert (tmp_path / "new" / "folder" / "r.md").exists()


def test_the_safe_boolean_step_keeps_ones_and_zeros():
    d = sc.sample("dirty")
    assert int(d["active"].isna().sum()) == 0
    out = sc.clean(d)
    assert int(out["active"].isna().sum()) == 0 and int(out["active"].sum()) == 29
    got = sc.booleans(pd.DataFrame({"a": ["Y", "no", 1, 0, 2, None, True, "1", "0", 1.0]}), ["a"])["a"].tolist()
    assert got[:4] == [True, False, True, False] and pd.isna(got[4]) and pd.isna(got[5]) and got[6:] == [True, True, False, True]


def test_helpers_take_an_index_of_columns():
    d = sc.sample("dirty")
    for fn in (sc.trim, sc.fix_encoding, sc.collapse_ws, sc.missing_tokens, sc.dedupe):
        assert len(fn(d, d.columns[:2])) <= len(d)


def test_more_misspellings_and_ambiguities_are_refused():
    with pytest.raises(ValueError, match="strategy"):
        sc.impute(pd.DataFrame({"v": [1.0, 2.0, 2.0, None, 50.0]}), strategy="meen")
    a = pd.DataFrame({"id": [1, 1], "v": [1.0, 2.0]})
    with pytest.raises(ValueError, match="occurs more than once"):
        sc.diff(a, a, key="id")
    # a column that only sounds like a year is left alone
    pay = pd.DataFrame({"payroll": [1000.0, 5000.0, 2000.0, 3000.0]})
    assert sc.future_years(pay)["payroll"].tolist() == [1000.0, 5000.0, 2000.0, 3000.0]
    assert sc.future_years(pd.DataFrame({"uw_year": [2019, 2024, 2091]}), max_year=2025)["uw_year"].isna().tolist() == [False, False, True]
