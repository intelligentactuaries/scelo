"""The audit trail: what the tools layer did, in order.

Scelo's pipeline rule is that hard data never travels without the trail that
produced it. Every tools function records one entry here (function, the
arguments that matter, input/output shapes and content hashes, wall time).
``scelo.audit()`` returns the trail as a DataFrame; ``scelo.hard()`` copies
the relevant entries onto the table it stamps.
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, TypeVar, cast

import numpy as np
import pandas as pd

from ._plain import plain, plain_frame
from ._version import __version__

_F = TypeVar("_F", bound=Callable[..., Any])

_TRAIL: List[Dict[str, Any]] = []
_ENABLED = True


def content_hash(obj: Any) -> str:
    """Compute a fingerprint of a value's content: its SHA-256 content hash, a 64-character code that changes if any value changes.

    Two objects with the same content give the same hash wherever and
    whenever they are computed, which is how Scelo shows that a table is
    the one a calculation produced (the audit trail and ``scelo.hard``
    both use it). The row index is not part of a frame's content.

    Parameters
    ----------
    obj : DataFrame, Series, numpy array, scalar or None
        The value to hash. A frame is hashed over its column names and
        cells; a Series or an array over its values; anything else over
        its printed form.

    Returns
    -------
    str
        The hash as 64 hexadecimal characters.

    Examples
    --------
    >>> sc.content_hash(pd.DataFrame({"x": [1, 2]})) == sc.content_hash(pd.DataFrame({"x": [1, 2]}))
    True
    """
    h = hashlib.sha256()
    if isinstance(obj, pd.DataFrame):
        h.update(",".join(map(str, obj.columns)).encode())
        try:
            h.update(pd.util.hash_pandas_object(obj, index=False).values.tobytes())
        except TypeError:  # unhashable cells (lists, dicts)
            h.update(obj.to_csv(index=False).encode())
    elif isinstance(obj, pd.Series):
        try:
            h.update(pd.util.hash_pandas_object(obj, index=False).values.tobytes())
        except TypeError:
            h.update(obj.to_csv(index=False).encode())
    elif isinstance(obj, np.ndarray):
        h.update(np.ascontiguousarray(obj).tobytes())
    elif obj is None:
        h.update(b"None")
    else:
        h.update(repr(obj).encode())
    return h.hexdigest()


def _shape(obj: Any) -> Optional[str]:
    if isinstance(obj, pd.DataFrame):
        return f"{len(obj)}×{obj.shape[1]}"
    if isinstance(obj, (pd.Series, np.ndarray, list, tuple)):
        return f"{len(obj)}"
    return None


def _summarise_arg(v: Any) -> Any:
    if isinstance(v, (pd.DataFrame, pd.Series, np.ndarray)):
        return f"<{type(v).__name__} {_shape(v)} {content_hash(v)[:8]}>"
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)) and len(v) <= 12:
        return [_summarise_arg(x) for x in v]
    if isinstance(v, dict) and len(v) <= 12:
        return {k: _summarise_arg(x) for k, x in v.items()}
    return f"<{type(v).__name__}>"


def record(fn: str, args: Dict[str, Any], inputs: Any, output: Any, ms: float, note: str = "") -> Dict[str, Any]:
    """Add one entry to the audit trail by hand (the tools do this themselves; use it to log a step of your own).

    Parameters
    ----------
    fn : str
        The name of the step, as it should appear in the trail.
    args : dict
        The arguments that matter, by name. Frames and arrays are stored
        as a short summary (type, shape, start of the hash), not in full.
    inputs : DataFrame, Series, array or None
        The step's main input, hashed for the ``in`` column; ``None`` when
        there is none.
    output : DataFrame, Series, array or None
        The step's result, hashed for the ``out`` column; ``None`` when
        there is none.
    ms : float
        How long the step took, in milliseconds.
    note : str, default ""
        A free-text remark stored with the entry.

    Returns
    -------
    dict
        The entry, with the keys :func:`audit` lists as columns. It is
        returned even when recording is switched off (and then not kept).
    """
    entry = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fn": fn,
        "args": {k: _summarise_arg(v) for k, v in args.items()},
        "in": content_hash(inputs)[:16] if inputs is not None else None,
        "in_shape": _shape(inputs),
        "out": content_hash(output)[:16] if output is not None else None,
        "out_shape": _shape(output),
        "ms": round(ms, 2),
        "scelo": __version__,
        "note": note,
    }
    if _ENABLED:
        _TRAIL.append(entry)
    return entry


def _plain_arg(v: Any) -> Any:
    """Frames and series as plain columns (see _plain); lists / tuples of frames too; anything else untouched."""
    if isinstance(v, pd.DataFrame):
        return plain_frame(v)
    if isinstance(v, pd.Series):
        return plain(v)
    if type(v) in (list, tuple) and v and any(isinstance(x, (pd.DataFrame, pd.Series)) for x in v):
        return type(v)(_plain_arg(x) for x in v)
    return v


def tool(fn: _F) -> _F:
    """Decorator: read frame inputs as plain columns, time the call, hash its first DataFrame-like input and its output, log it.

    Typed to return the function it was given, so editors (VS Code, PyCharm,
    Jupyter) show the tool's own arguments and docstring, not ``Callable``.

    Nullable, Arrow-backed and categorical columns reach the tool as the
    numpy columns ``load`` would have made, so no tool meets pd.NA.
    """
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        t0 = time.perf_counter()
        out = fn(*(_plain_arg(a) for a in args), **{k: _plain_arg(v) for k, v in kwargs.items()})
        ms = (time.perf_counter() - t0) * 1000
        if _ENABLED:
            try:
                bound = sig.bind_partial(*args, **kwargs)
                argmap = dict(bound.arguments)
            except TypeError:
                argmap = {"args": args, "kwargs": kwargs}
            first = next((v for v in argmap.values() if isinstance(v, (pd.DataFrame, pd.Series, np.ndarray))), None)
            out_for_hash = out
            if isinstance(out, tuple) and out and isinstance(out[0], (pd.DataFrame, pd.Series)):
                out_for_hash = out[0]
            elif not isinstance(out, (pd.DataFrame, pd.Series, np.ndarray)):
                out_for_hash = getattr(out, "table", None)
            record(fn.__name__, argmap, first, out_for_hash, ms)
        return out

    wrapper.__scelo_tool__ = True  # type: ignore[attr-defined]
    return cast(_F, wrapper)


def audit(last: Optional[int] = None) -> pd.DataFrame:
    """Show the audit trail: every Scelo tool called in this session, in order, with what went in and what came out.

    Each tool call adds one row, so the trail is the record of how a
    result was produced. ``scelo.hard`` copies the latest rows onto the
    table it stamps and ``scelo.report`` prints them.

    Parameters
    ----------
    last : int, optional
        Return only the most recent ``last`` entries. Default: all.

    Returns
    -------
    DataFrame
        One row per call, oldest first:

        * ``at``: when it ran (UTC, ISO 8601).
        * ``fn``: the function called.
        * ``args``: its arguments (frames shown as type, shape and the
          start of their hash).
        * ``in``, ``in_shape``: the first 16 characters of the SHA-256
          content hash of its first frame input, and that input's shape
          (rows×columns).
        * ``out``, ``out_shape``: the same for its result.
        * ``ms``: how long it took, in milliseconds.
        * ``scelo``: the library version.
        * ``note``: a remark, when one was recorded.

    Examples
    --------
    >>> _ = sc.profile(sc.sample("claims"))
    >>> sc.audit(last=1)["fn"].tolist()
    ['profile']
    """
    rows = _TRAIL[-last:] if last else list(_TRAIL)
    if not rows:
        return pd.DataFrame(columns=["at", "fn", "args", "in", "in_shape", "out", "out_shape", "ms", "scelo", "note"])
    return pd.DataFrame(rows)


def clear_audit() -> None:
    """Empty the audit trail, so that the next result's trail starts from here (use it at the start of a new piece of work).

    Returns
    -------
    None
    """
    _TRAIL.clear()


def enable_audit(on: bool = True) -> None:
    """Switch the recording of the audit trail on or off.

    Parameters
    ----------
    on : bool, default True
        True records every tool call (the state at import). False stops
        recording, which saves the time spent hashing inputs and outputs
        when a tool is called many times in a loop; entries already
        recorded are kept.

    Returns
    -------
    None
    """
    global _ENABLED
    _ENABLED = bool(on)


def entries() -> List[Dict[str, Any]]:
    return list(_TRAIL)
