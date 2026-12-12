"""Hard data: stamping, reporting, exporting.

A hard number is one that can be defended: it carries what produced it.
``hard(table)`` stamps a :class:`Table` with a content hash, the time, the
scelo version and the audit entries that led to it; ``report(...)`` writes
a board-pack (Markdown or HTML) from any number of tables with their notes
and provenance; ``export`` writes one table to a file; ``provenance`` reads
the stamp back; ``audit`` is the trail itself.
"""

from __future__ import annotations

import html as _html
import json
import os
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import pandas as pd

from ._audit import audit, clear_audit, content_hash, enable_audit, entries
from ._table import Table, as_table
from ._version import __version__
from .io import save

__all__ = ["hard", "provenance", "report", "export", "audit", "clear_audit", "enable_audit", "verify", "snapshot", "restore", "snapshots"]


def hard(table: Union[pd.DataFrame, Table], title: Optional[str] = None, *, basis: Optional[str] = None, note: Optional[str] = None,
         assumptions: Optional[Dict[str, Any]] = None) -> Table:
    """Stamp a table as a finished result ("hard data") by attaching a record of what it contains and how it was produced.

    The stamp (the table's ``provenance``) holds a fingerprint of the
    table's content, the time, the software versions, the latest steps of
    the audit trail and any assumptions you name. From then on the table
    prints and exports with that line, :func:`provenance` reads the stamp
    back and :func:`verify` tells whether the numbers have been changed
    since.

    Parameters
    ----------
    table : DataFrame or Table
        The result to stamp. A plain DataFrame is wrapped as a new
        :class:`Table`; a Table is stamped in place and returned.
    title : str, optional
        A one-line title to set on the table. Default: keep its own.
    basis : str, optional
        A one-line statement of the basis the numbers rest on (for
        example ``"chain ladder · paid · volume-weighted factors"``).
        Default: keep its own.
    note : str, optional
        One caveat to add to the table's notes.
    assumptions : dict, optional
        The assumptions behind the numbers, by name (for example
        ``{"discount_rate": 0.04, "tail": 1.02}``); stored in the stamp.

    Returns
    -------
    Table
        The table with ``stage`` set to ``"hard"`` and ``provenance``
        holding:

        * ``sha256``: the SHA-256 content hash of the table's cells and
          column names (a 64-character fingerprint that changes if any
          value changes).
        * ``at``: when it was stamped (UTC, ISO 8601).
        * ``scelo``, ``python``, ``pandas``: the versions used.
        * ``rows``, ``columns``: its size and column names.
        * ``trail``: the last 12 audit entries (function, time, input and
          output hashes), that is, the steps that led here.
        * ``assumptions``: the dict you passed, when given.

    Examples
    --------
    >>> t = sc.hard(pd.DataFrame({"x": [1, 2, 3]}), "three rows", assumptions={"i": 0.04})
    >>> sc.verify(t)
    True
    """
    t = as_table(table, title=title, basis=basis, stage="hard") if not isinstance(table, Table) else table
    if title:
        object.__setattr__(t, "title", title)
    if basis:
        object.__setattr__(t, "basis", basis)
    if note:
        t.notes.append(note)
    trail = entries()[-12:]
    prov = {
        "sha256": content_hash(pd.DataFrame(t)),
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scelo": __version__,
        "python": platform.python_version(),
        "pandas": pd.__version__,
        "rows": int(len(t)),
        "columns": list(map(str, t.columns)),
        "trail": [{"fn": e["fn"], "at": e["at"], "in": e["in"], "out": e["out"]} for e in trail],
    }
    if assumptions:
        prov["assumptions"] = dict(assumptions)
    object.__setattr__(t, "provenance", prov)
    object.__setattr__(t, "stage", "hard")
    return t


def provenance(table: Any) -> Dict[str, Any]:
    """Read back the stamp :func:`hard` put on a table: its content hash, time, versions, audit steps and assumptions.

    Parameters
    ----------
    table : any
        Usually a :class:`Table`. Any other object is accepted and simply
        has no stamp.

    Returns
    -------
    dict
        A copy of the stamp, with the keys listed under :func:`hard`
        (``sha256``, ``at``, ``scelo``, ``python``, ``pandas``, ``rows``,
        ``columns``, ``trail``, and ``assumptions`` when given). An empty
        dict when the table was never stamped.

    Examples
    --------
    >>> sc.provenance(sc.hard(pd.DataFrame({"x": [1]})))["rows"]
    1
    """
    return dict(getattr(table, "provenance", {}) or {})


def verify(table: Table) -> bool:
    """Check that a stamped table still holds exactly the numbers it held when it was stamped.

    The table's content is hashed again and compared with the SHA-256
    content hash in its stamp. Any change to a value, a column name or
    the number of rows makes the check fail.

    Parameters
    ----------
    table : Table
        A table stamped by :func:`hard`.

    Returns
    -------
    bool
        True when the content matches the stamp; False when it has
        changed, or when the table was never stamped.

    Examples
    --------
    >>> t = sc.hard(pd.DataFrame({"x": [1, 2, 3]}))
    >>> t.loc[0, "x"] = 9
    >>> sc.verify(t)
    False
    """
    p = provenance(table)
    return bool(p) and content_hash(pd.DataFrame(table)) == p.get("sha256")


def export(table: Union[pd.DataFrame, Table], path: Union[str, os.PathLike], **kwargs: Any) -> Path:
    """Write one table to a file, in the format its extension names (the same as ``scelo.save``).

    Parameters
    ----------
    table : DataFrame or Table
        The table to write.
    path : str or path-like
        Where to write it. The extension decides the format:

        * ``.csv``, ``.txt``: comma-separated text; ``.tsv``:
          tab-separated text.
        * ``.xlsx``, ``.xlsm``: Excel (needs ``openpyxl``).
        * ``.parquet``, ``.feather``: columnar files (need ``pyarrow``).
        * ``.json``: an array of row objects; ``.jsonl``: one row object
          per line.
        * ``.md``: a Markdown table; ``.html``, ``.htm``: an HTML table.
          For a :class:`Table` these two also carry the title, basis,
          notes and provenance line. The data formats above hold the
          values only.
    **kwargs
        Passed to the pandas writer for the format.

    Returns
    -------
    pathlib.Path
        The path written.

    Examples
    --------
    >>> sc.export(sc.hard(sc.sample("claims")), "out/claims.csv").name
    'claims.csv'
    """
    return save(table, path, **kwargs)


def _md_table(t: Union[pd.DataFrame, Table]) -> str:
    if isinstance(t, Table):
        return t.to_markdown_report()
    try:
        return pd.DataFrame(t).to_markdown(index=False)
    except ImportError:
        return "```\n" + pd.DataFrame(t).to_string(index=False) + "\n```"


def report(*tables: Union[pd.DataFrame, Table, str], title: str = "Board pack", to: Optional[Union[str, os.PathLike]] = None,
           summary: Optional[str] = None, author: Optional[str] = None, stamp: bool = True) -> str:
    """Assemble a report (a "board pack") from tables and text sections, as Markdown, and optionally write it to a Markdown or HTML file.

    The report has a title, a "generated" line (time, scelo version,
    author), an optional executive summary, then each item in the order
    given: a table prints its title, basis, the figures, its notes and its
    provenance line; a string is inserted as it is (write Markdown,
    for example ``"## Reserves\\n\\nComment…"``). It ends with the audit
    trail (the last 40 steps) and a footer.

    Parameters
    ----------
    *tables : Table, DataFrame or str
        The sections, in order. A plain DataFrame is titled ``Table 1``,
        ``Table 2`` …. A string is a free-text Markdown section.
    title : str, default "Board pack"
        The report's heading.
    to : str or path-like, optional
        A file to write the report to. A name ending in ``.html`` or
        ``.htm`` is written as a self-contained HTML page; any other name
        (``.md``) is written as Markdown. Default: write nothing.
    summary : str, optional
        Text for an "Executive summary" section placed before the tables.
    author : str, optional
        A name added to the "generated" line.
    stamp : bool, default True
        True stamps every table that has no provenance yet with
        :func:`hard`, so each one prints with its content hash. False
        prints unstamped tables without that line.

    Returns
    -------
    str
        The report as Markdown text (also when an HTML file was written).

    Examples
    --------
    >>> md = sc.report(sc.hard(pd.DataFrame({"x": [1, 2, 3]}), "three rows"), "## Note\\n\\ntext", title="Pack", summary="ok")
    >>> md.splitlines()[0]
    '# Pack'
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    parts: List[str] = [f"# {title}", "", f"*Generated {now} · scelo {__version__}" + (f" · {author}" if author else "") + "*", ""]
    if summary:
        parts += ["## Executive summary", "", summary, ""]
    n = 0
    for item in tables:
        if isinstance(item, str):
            parts += [item, ""]
            continue
        n += 1
        t = item if isinstance(item, Table) else as_table(item, title=f"Table {n}")
        if stamp and not provenance(t):
            t = hard(t)
        parts += [_md_table(t), ""]
    trail = audit()
    if len(trail):
        parts += ["## Audit trail", "", "| at | fn | in | out | ms |", "|---|---|---|---|---|"]
        for _, e in trail.tail(40).iterrows():
            parts.append(f"| {e['at']} | {e['fn']} | {e['in_shape'] or ''} {e['in'] or ''} | {e['out_shape'] or ''} {e['out'] or ''} | {e['ms']} |")
        parts.append("")
    parts += ["---", "<sub>scelo · soft data → tools → hard data. Every number above travels with its basis and its hash.</sub>"]
    md = "\n".join(parts)
    if to is not None:
        p = Path(to)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix.lower() in (".html", ".htm"):
            body = _md_to_html(md)
            tmp = p.with_name(p.name + ".partial")
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, p)
        else:
            tmp = p.with_name(p.name + ".partial")
            tmp.write_text(md + "\n", encoding="utf-8")
            os.replace(tmp, p)
    return md


def _md_to_html(md: str) -> str:
    """A small Markdown → HTML for the report (headings, paragraphs, lists, pipe tables, code fences); no dependency."""
    lines = md.split("\n")
    out: List[str] = ["<!doctype html><meta charset='utf-8'><title>scelo report</title>",
                      "<style>body{font:15px/1.5 Inter,system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#181715;background:#E8E4D8}"
                      "table{border-collapse:collapse;margin:.5rem 0;font-size:13px}td,th{border:1px solid #CDC7B8;padding:3px 8px;text-align:right}th{background:#DAD5C6}"
                      "td:first-child,th:first-child{text-align:left}pre{background:#F2EEE2;padding:.5rem;overflow:auto}sub{color:#605A51}h3{margin-top:2rem}</style>"]
    in_table = False
    in_code = False
    for ln in lines:
        if ln.startswith("```"):
            in_code = not in_code
            out.append("<pre>" if in_code else "</pre>")
            continue
        if in_code:
            out.append(_html.escape(ln))
            continue
        if ln.startswith("|"):
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            if not in_table:
                out.append("<table>")
                in_table = True
                out.append("<tr>" + "".join(f"<th>{_html.escape(c)}</th>" for c in cells) + "</tr>")
            else:
                out.append("<tr>" + "".join(f"<td>{_html.escape(c)}</td>" for c in cells) + "</tr>")
            continue
        if in_table:
            out.append("</table>")
            in_table = False
        if ln.startswith("# "):
            out.append(f"<h1>{_html.escape(ln[2:])}</h1>")
        elif ln.startswith("## "):
            out.append(f"<h2>{_html.escape(ln[3:])}</h2>")
        elif ln.startswith("### "):
            out.append(f"<h3>{_html.escape(ln[4:])}</h3>")
        elif ln.startswith("- "):
            out.append(f"<li>{_html.escape(ln[2:])}</li>")
        elif ln.strip() == "---":
            out.append("<hr>")
        elif ln.strip():
            txt = _html.escape(ln)
            txt = txt.replace("&lt;sub&gt;", "<sub>").replace("&lt;/sub&gt;", "</sub>")
            out.append(f"<p>{txt}</p>")
    if in_table:
        out.append("</table>")
    return "\n".join(out)


# ── snapshots (the soft-data undo stack, on disk) ────────────────────────

def _snap_dir() -> Path:
    d = Path(os.environ.get("SCELO_HOME", Path.home() / ".scelo")) / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def snapshot(df: pd.DataFrame, name: str) -> Path:
    """Save a named copy of a frame on disk so that you can come back to it later (an undo point before a risky step).

    Snapshots live in ``~/.scelo/snapshots``, or in ``$SCELO_HOME/snapshots``
    when the ``SCELO_HOME`` environment variable is set. Saving under a
    name that exists replaces that snapshot.

    Parameters
    ----------
    df : DataFrame
        The frame to keep.
    name : str
        The snapshot's name (used as the file name; :func:`restore` takes
        the same name).

    Returns
    -------
    pathlib.Path
        The data file written: ``<name>.parquet`` when Parquet can be
        written (``pyarrow`` installed), otherwise ``<name>.csv``. A small
        ``<name>.json`` beside it records the name, time, rows, columns
        and SHA-256 content hash.

    Examples
    --------
    >>> sc.snapshot(sc.sample("claims"), "claims-raw").stem
    'claims-raw'
    >>> sc.restore("claims-raw").shape
    (79, 10)
    """
    d = _snap_dir()
    try:
        p = d / f"{name}.parquet"
        pd.DataFrame(df).to_parquet(p, index=False)
    except Exception:
        p = d / f"{name}.csv"
        pd.DataFrame(df).to_csv(p, index=False)
    meta = {"name": name, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "rows": int(len(df)), "cols": int(df.shape[1]), "sha256": content_hash(pd.DataFrame(df))}
    (d / f"{name}.json").write_text(json.dumps(meta, indent=2))
    return p


def restore(name: str) -> pd.DataFrame:
    """Load back a frame saved with :func:`snapshot`.

    Parameters
    ----------
    name : str
        The name the snapshot was saved under (see :func:`snapshots` for
        the list).

    Returns
    -------
    DataFrame
        The saved frame.

    Raises
    ------
    FileNotFoundError
        There is no snapshot of that name.

    Examples
    --------
    >>> _ = sc.snapshot(sc.sample("claims"), "claims-raw")
    >>> sc.restore("claims-raw").shape
    (79, 10)
    """
    d = _snap_dir()
    p = d / f"{name}.parquet"
    if p.exists():
        return pd.read_parquet(p)
    p = d / f"{name}.csv"
    if p.exists():
        return pd.read_csv(p)
    raise FileNotFoundError(f"no snapshot named {name!r} in {d}")


def snapshots() -> pd.DataFrame:
    """List the snapshots saved on this machine with :func:`snapshot`.

    Returns
    -------
    DataFrame
        One row per snapshot with ``name``, ``at`` (when it was saved, UTC),
        ``rows``, ``cols`` and ``sha256`` (the SHA-256 content hash of the
        saved frame). Empty when there are none.

    Examples
    --------
    >>> _ = sc.snapshot(sc.sample("claims"), "claims-raw")
    >>> "claims-raw" in sc.snapshots()["name"].tolist()
    True
    """
    rows = [json.loads(p.read_text()) for p in sorted(_snap_dir().glob("*.json"))]
    return pd.DataFrame(rows, columns=["name", "at", "rows", "cols", "sha256"])
