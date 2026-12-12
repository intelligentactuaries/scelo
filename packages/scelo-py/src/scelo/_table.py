"""Table: a pandas DataFrame that carries its own caveats.

Every Scelo output that is table-shaped is a :class:`Table`: a real
``pandas.DataFrame`` (slice it, merge it, plot it, ``.to_csv`` it) with four
extra attributes that survive most pandas operations:

``title``       one line naming the table,
``notes``       the things an actuary should know before trusting it,
``basis``       a one-line provenance label ("Gompertz–Makeham (illustrative) · i = 4 %"),
``provenance``  a dict stamped by :func:`scelo.hard`: content hash, time,
                scelo version, the audit entries that produced it.

Printing a Table prints the frame and then its notes, so the caveat is on
screen at the moment the number is, the one-way pipeline rule in practice:
a number never travels without its basis.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd

_NOTE_PREFIX = "  · "


class Table(pd.DataFrame):
    """Hold a table of results together with what a reader needs to trust it: a pandas DataFrame with a title, a basis, notes and a provenance stamp.

    Every table-shaped Scelo result is a ``Table``. It is a real
    ``pandas.DataFrame``, so you slice, merge, plot and save it as usual;
    the extra attributes travel with it through most pandas operations.
    Printing it (or showing it in a notebook) prints the figures and then
    the title, the basis, each note and, once stamped, the provenance
    line, so the caveat is on screen whenever the number is.

    Parameters
    ----------
    data : DataFrame, dict, array or similar
        The table's content: anything ``pandas.DataFrame`` accepts. When
        it is itself a ``Table`` its title, notes, basis, provenance and
        stage are carried over unless given again here.
    *args, **kwargs
        Passed to ``pandas.DataFrame`` (``columns=``, ``index=`` …).
    title : str, optional
        One line naming the table.
    notes : list of str, optional
        The caveats and explanations a reader should see with the
        figures, one string each.
    basis : str, optional
        One line stating the basis the figures rest on, for example
        ``"Gompertz-Makeham (illustrative) · i = 4 %"``.
    provenance : dict, optional
        The stamp ``scelo.hard`` writes (content hash, time, versions,
        audit steps). Leave it to ``hard``.
    stage : str, optional
        A label for where the table stands in the pipeline:

        * ``"soft"``: data still being prepared (loaded, profiled,
          cleaned). The default.
        * ``"hard"``: a result, the output of a tool or a table stamped
          by ``scelo.hard``.

        It is a label only; no function behaves differently because of
        it.

    Attributes
    ----------
    title, notes, basis, provenance, stage
        As above. ``notes`` is a list you can append to (or use
        :meth:`note`).
    df : DataFrame
        A plain ``pandas.DataFrame`` copy without the Scelo attributes.

    Examples
    --------
    >>> t = sc.Table({"x": [1, 2]}, title="two rows", notes=["toy data"])
    >>> t.notes
    ['toy data']
    """

    _metadata = ["title", "notes", "basis", "provenance", "stage"]

    def __init__(
        self,
        data=None,
        *args: Any,
        title: Optional[str] = None,
        notes: Optional[List[str]] = None,
        basis: Optional[str] = None,
        provenance: Optional[Dict[str, Any]] = None,
        stage: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(data, *args, **kwargs)
        # Preserve metadata when constructed from another Table.
        src = data if isinstance(data, Table) else None
        has = src is not None
        object.__setattr__(self, "title", title if title is not None else (src.title if has else None))
        object.__setattr__(self, "notes", list(notes) if notes is not None else (list(src.notes) if has else []))
        object.__setattr__(self, "basis", basis if basis is not None else (src.basis if has else None))
        object.__setattr__(
            self, "provenance", dict(provenance) if provenance is not None else (dict(src.provenance) if has else {})
        )
        object.__setattr__(self, "stage", stage if stage is not None else (src.stage if has else "soft"))

    # pandas subclassing contract ------------------------------------------------
    @property
    def _constructor(self):
        return Table

    @property
    def _constructor_sliced(self):
        return pd.Series

    # presentation ----------------------------------------------------------------
    def _footer(self) -> str:
        lines: List[str] = []
        if self.title:
            lines.append(f"— {self.title}")
        if self.basis:
            lines.append(f"  basis: {self.basis}")
        for n in self.notes or []:
            lines.append(_NOTE_PREFIX + n)
        if self.provenance:
            h = self.provenance.get("sha256", "")
            if h:
                lines.append(f"  hard · {h[:12]} · scelo {self.provenance.get('scelo', '?')} · {self.provenance.get('at', '')}")
        return "\n".join(lines)

    def _display_frame(self) -> pd.DataFrame:
        """The frame to render: a shallow plain copy without pandas ``attrs``.

        pandas 2.x compares the ``attrs`` of the pieces it concatenates when it
        truncates a wide or long frame for display, and the arrays and frames
        Scelo keeps there (``t.attrs["pv"]``, the mitigated score …) make that
        comparison raise "The truth value … is ambiguous".
        """
        plain = pd.DataFrame(self, copy=False)
        plain.attrs = {}
        return plain

    def __repr__(self) -> str:  # pragma: no cover - presentation
        body = repr(self._display_frame())
        foot = self._footer()
        return body + ("\n" + foot if foot else "")

    def _repr_html_(self) -> Optional[str]:  # pragma: no cover - presentation
        body = self._display_frame()._repr_html_()
        foot = self._footer()
        if not foot or body is None:
            return body
        esc = foot.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return body + f"<pre style='font-size:0.85em;opacity:0.8'>{esc}</pre>"

    # convenience -------------------------------------------------------------------
    def note(self, text: str) -> "Table":
        """Add one note to the table.

        Parameters
        ----------
        text : str
            The caveat or explanation to add; it prints under the table.

        Returns
        -------
        Table
            The same table, so calls can be chained.
        """
        self.notes.append(text)
        return self

    @property
    def df(self) -> pd.DataFrame:
        """Give the table as a plain ``pandas.DataFrame``, without the title, basis, notes and provenance.

        Returns
        -------
        DataFrame
            The same figures as an ordinary frame.
        """
        return pd.DataFrame(self)

    def to_markdown_report(self) -> str:
        """Format the table as a block of Markdown text: title, basis, the figures as a Markdown table, the notes and the provenance line.

        This is the block ``scelo.report`` writes for each table and what
        ``scelo.save(table, "x.md")`` puts in the file. The figures are a
        Markdown pipe table when the ``tabulate`` package is installed,
        otherwise a fixed-width text block.

        Returns
        -------
        str
            The Markdown text.
        """
        out: List[str] = []
        if self.title:
            out.append(f"### {self.title}")
        if self.basis:
            out.append(f"*Basis:* {self.basis}")
        out.append("")
        try:
            out.append(pd.DataFrame(self).to_markdown(index=False))
        except ImportError:  # tabulate not installed
            out.append("```\n" + pd.DataFrame(self).to_string(index=False) + "\n```")
        if self.notes:
            out.append("")
            out.extend(f"- {n}" for n in self.notes)
        if self.provenance:
            out.append("")
            out.append(
                f"<sub>hard · sha256 {self.provenance.get('sha256', '')[:16]} · "
                f"scelo {self.provenance.get('scelo', '')} · {self.provenance.get('at', '')}</sub>"
            )
        return "\n".join(out)


def as_table(
    df: pd.DataFrame,
    title: Optional[str] = None,
    notes: Optional[List[str]] = None,
    basis: Optional[str] = None,
    stage: str = "hard",
) -> Table:
    """Turn a DataFrame into a Scelo :class:`Table`, giving it a title, notes and a basis.

    Use it to bring a frame of your own into a report beside Scelo's
    tables. When ``df`` is already a ``Table`` its title, notes and basis
    are kept unless given again here.

    Parameters
    ----------
    df : DataFrame
        The figures.
    title : str, optional
        One line naming the table.
    notes : list of str, optional
        Caveats and explanations to print under the table.
    basis : str, optional
        One line stating the basis the figures rest on.
    stage : str, default "hard"
        The pipeline label: ``"hard"`` for a result, ``"soft"`` for data
        still being prepared. A label only.

    Returns
    -------
    Table
        A new table holding ``df``'s data and the attributes given.

    Examples
    --------
    >>> sc.as_table(pd.DataFrame({"x": [1, 2]}), title="two rows", basis="toy").basis
    'toy'
    """
    t = Table(df)
    if title is not None:
        object.__setattr__(t, "title", title)
    if notes is not None:
        object.__setattr__(t, "notes", list(notes))
    if basis is not None:
        object.__setattr__(t, "basis", basis)
    object.__setattr__(t, "stage", stage)
    return t


def notes(x: Any) -> List[str]:
    """Return the notes attached to a Scelo result: the caveats and explanations that print under a table.

    Parameters
    ----------
    x : any
        A :class:`Table` or another Scelo result. Any other object is
        accepted and simply has no notes.

    Returns
    -------
    list of str
        A copy of the notes, in the order they were added; an empty list
        when there are none.

    Examples
    --------
    >>> sc.notes(sc.as_table(pd.DataFrame({"x": [1]}), notes=["toy data"]))
    ['toy data']
    """
    return list(getattr(x, "notes", []) or [])
