"""Swarm: the client for Scelo's decision-support cockpit (apps/swarm).

The swarm is a separate program, a local server that comes with Scelo IDE.
It is not part of this library and is not started by it: open Scelo IDE and
leave it open (it starts the swarm on loopback port 3010, or the next free
port), or run ``bun run dev:swarm`` from a Scelo source checkout. Everything
else in ``scelo`` works without it. This module talks to its HTTP API with
nothing but the standard library:

* ``council(scenario)``      convene the stratified professional council
                             (8 professions × 16 MBTI × 2) over a scenario,
                             with the WMTR evidence injected, and read back
                             trust / distrust / uncertainty, risk clusters and
                             recommended interventions;
* ``society(scenario)``      simulate an SA-anchored population's behaviour,
                             health and economic outcomes, with the macro
                             roll-up and its provenance;
* ``augment(df, scenario)``  attach simulated outcome columns to your own rows;
* ``swarm_wmtr(scenario)``   run the WMTR forecast on the server (the local
                             :func:`scelo.wmtr` is the same engine).

There is no authentication: the server trusts its loopback. Point
``connect()`` (or ``SCELO_SWARM_URL``) elsewhere to use a swarm at another
address. ``swarm_status()`` says whether one is answering.
"""

from __future__ import annotations

import json
import os
import time
import warnings
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Sequence, Union

import pandas as pd

from ._audit import record
from ._table import Table

__all__ = [
    "connect", "swarm_url", "swarm_status", "council", "council_run", "society", "augment", "swarm_wmtr", "intervene", "justify",
    "chat_log", "CouncilResult", "SwarmError", "PROFESSIONS", "COUNCIL_SIZE",
]

PROFESSIONS = ["Finance", "Investor", "Accountant", "Actuary", "Psychologist", "ConspiracyTheorist", "Lawyer", "SocialMediaInfluencer"]
COUNCIL_SIZE = 256
_DEFAULT_URL = "http://127.0.0.1:3010"
_BASE: Optional[str] = None


class SwarmError(RuntimeError):
    """Raised when the swarm cannot be reached, or when it answers with an error."""


_EXPLICIT = False  # the address was given (connect(url) or SCELO_SWARM_URL): never look elsewhere


def _not_running(url: str, detail: Any = None) -> str:
    """What to tell someone whose swarm call found nothing listening."""
    return (
        f"cannot reach the swarm at {url}" + (f" ({detail})" if detail else "") + ". "
        "The swarm is a separate program that must be running before council, society, augment, intervene, justify and swarm_wmtr can work; "
        "nothing else in scelo needs it. Open Scelo IDE and leave it open (it starts the swarm on http://127.0.0.1:3010, or the next free port), "
        "then run this again. If your swarm is at another address, give it with sc.connect(\"http://host:port\") or the SCELO_SWARM_URL "
        "environment variable. From a Scelo source checkout, `bun run dev:swarm` starts it too."
    )


def _alive(url: str, timeout: float = 1.5) -> bool:
    """Is a swarm answering at ``url``? Never raises."""
    try:
        with urllib.request.urlopen(url + "/api/health", timeout=timeout) as resp:
            return bool(json.loads(resp.read().decode() or "{}").get("ok"))
    except Exception:
        return False


def _discover() -> Optional[str]:
    """Scelo IDE takes the next free port when 3010 is busy: look a few ports up for a swarm that answers."""
    for port in range(3011, 3016):
        url = f"http://127.0.0.1:{port}"
        if _alive(url, timeout=0.4):
            return url
    return None


def connect(url: Optional[str] = None, *, check: bool = True) -> str:
    """Choose which swarm the swarm functions talk to, and check that it answers.

    This does not start a swarm. The swarm is a separate program that comes
    with Scelo IDE: open Scelo IDE and leave it open, and it is running.
    You only need ``connect`` when the swarm is not at the usual address.

    Parameters
    ----------
    url : str, optional
        The swarm's address, for example ``"http://127.0.0.1:3011"``. Left
        out, the address in the ``SCELO_SWARM_URL`` environment variable is
        used, and failing that ``http://127.0.0.1:3010``, where Scelo IDE
        starts it. With neither given, the next five ports are also tried,
        because Scelo IDE moves up one when 3010 is taken.
    check : bool, default True
        Ask the address whether a swarm is there, and warn when nothing
        answers. ``False`` only records the address.

    Returns
    -------
    str
        The address now in use, without a trailing slash.

    Examples
    --------
    >>> sc.connect()                           # the swarm Scelo IDE started
    >>> sc.connect("http://127.0.0.1:3011")    # a swarm somewhere else
    """
    global _BASE, _EXPLICIT
    env = os.environ.get("SCELO_SWARM_URL")
    _EXPLICIT = bool(url or env)
    _BASE = (url or env or _DEFAULT_URL).rstrip("/")
    if check and not _alive(_BASE):
        found = None if _EXPLICIT else _discover()
        if found:
            _BASE = found
        else:
            warnings.warn(_not_running(_BASE), stacklevel=2)
    return _BASE


def swarm_url() -> str:
    """Return the address the swarm functions are using (see ``connect``).

    Returns
    -------
    str
        The address set with ``connect``, or in ``SCELO_SWARM_URL``, or the
        default ``http://127.0.0.1:3010``.
    """
    return _BASE or connect(check=False)


def _unreachable(e: Exception) -> SwarmError:
    """Nothing answered: look for the IDE's swarm on the next ports once, else say plainly what is needed."""
    global _BASE
    url = swarm_url()
    if not _EXPLICIT:
        found = _discover()
        if found:
            _BASE = found
            return SwarmError("")  # the caller retries on the address found
    return SwarmError(_not_running(url, e))


def _request(method: str, path: str, body: Any = None, timeout: float = 30.0, _retry: bool = True) -> Any:
    url = swarm_url() + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json", "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error", str(e))
        except Exception:
            msg = str(e)
        raise SwarmError(f"{method} {path} → {e.code}: {msg}") from None
    except (urllib.error.URLError, OSError) as e:
        err = _unreachable(e)
        if _retry and not str(err):
            return _request(method, path, body, timeout, _retry=False)
        raise (err if str(err) else SwarmError(_not_running(swarm_url(), e))) from None
    return json.loads(raw.decode()) if raw else None


def _sse(method: str, path: str, body: Any, timeout: float) -> Iterator[Dict[str, Any]]:
    data = json.dumps(body).encode()
    resp = None
    for attempt in (1, 2):
        req = urllib.request.Request(swarm_url() + path, data=data, method=method, headers={"content-type": "application/json", "accept": "text/event-stream"})
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
            break
        except urllib.error.HTTPError as e:
            raise SwarmError(f"{method} {path} → {e.code}: {e.read().decode(errors='replace')[:300]}") from None
        except (urllib.error.URLError, OSError) as e:
            err = _unreachable(e)
            if attempt == 1 and not str(err):
                continue
            raise (err if str(err) else SwarmError(_not_running(swarm_url(), e))) from None
    assert resp is not None
    with resp:
        for line in resp:
            s = line.decode("utf-8", errors="replace").strip()
            if not s or s.startswith(":"):
                continue
            if s.startswith("data:"):
                payload = s[5:].strip()
                try:
                    yield json.loads(payload)
                except json.JSONDecodeError:
                    continue


def swarm_status() -> Dict[str, Any]:
    """Check that the swarm is running and list the AI model providers it can use.

    Run this first when a swarm function fails: it either answers or tells
    you what to start.

    Returns
    -------
    dict
        ``url`` (the address asked), ``ok`` (``True`` when the swarm
        answered its health check) and ``providers`` (the model providers
        the swarm has configured, as the swarm reports them).

    Raises
    ------
    SwarmError
        When nothing answers at the address. The message says how to start
        the swarm.
    """
    health = _request("GET", "/api/health", timeout=5)
    providers = _request("GET", "/api/providers", timeout=5)
    return {"url": swarm_url(), "ok": bool(health and health.get("ok")), "providers": providers}


# ── council ───────────────────────────────────────────────────────────────

@dataclass
class CouncilResult:
    """The result of a council run: what the council concluded, how each agent voted and what it proposes.

    Attributes
    ----------
    run_id : str
        The run's id on the swarm. Pass it to ``intervene``, ``justify`` or
        ``council_run``.
    summary : Table
        Two columns, ``measure`` and ``value``: trust (share of agents in
        support), distrust (opposed), uncertain (abstained), the consensus
        score, the number of agents, then the risks and the captures
        (benefits) most often named, with how many agents named each.
    votes : DataFrame
        One row per agent: ``agent`` (its id), ``profession``, ``mbti``
        (its Myers-Briggs personality type), ``gender``, ``stance``,
        ``confidence``, ``key_risk`` and ``intervention`` (the model
        parameter it would change).
    interventions : DataFrame
        The changes the council proposes, grouped: ``param``, ``direction``,
        ``magnitude``, ``count`` (agents proposing it) and ``rationale``.
    run : dict
        Everything the swarm returned, unprocessed.
    trust : float
        The share of agents in support, as a percentage (a property).
    """

    run_id: str
    summary: Table
    votes: pd.DataFrame
    interventions: pd.DataFrame
    run: Dict[str, Any] = field(default_factory=dict)

    @property
    def trust(self) -> float:
        return float(self.run.get("summary", {}).get("supportPct", float("nan")))

    def __repr__(self) -> str:  # pragma: no cover
        return repr(self.summary)


def _synth(run: Dict[str, Any]) -> CouncilResult:
    s = run.get("summary") or {}
    rows = [
        {"measure": "trust (support)", "value": s.get("supportPct")},
        {"measure": "distrust (oppose)", "value": s.get("opposePct")},
        {"measure": "uncertain (abstain)", "value": s.get("abstainPct")},
        {"measure": "consensus score", "value": s.get("consensusScore")},
        {"measure": "agents", "value": len(run.get("councilResults", []))},
    ]
    for i, r in enumerate(s.get("topRisks", [])[:8]):
        rows.append({"measure": f"risk {i + 1} ({r.get('count')})", "value": r.get("risk")})
    for i, r in enumerate(s.get("topCaptures", [])[:5]):
        rows.append({"measure": f"captures {i + 1} ({r.get('count')})", "value": r.get("risk")})
    votes = pd.DataFrame([{
        "agent": c["agent"]["id"], "profession": c["agent"]["profession"], "mbti": c["agent"]["mbti"], "gender": c["agent"]["gender"],
        "stance": c.get("finalStance"), "confidence": c.get("finalConfidence"), "key_risk": c.get("keyRisk"),
        "intervention": (c.get("intervention") or {}).get("param"),
    } for c in run.get("councilResults", [])])
    inter = pd.DataFrame([{"param": c["param"], "direction": c["direction"], "magnitude": c["magnitude"], "count": c["count"], "rationale": c.get("exemplarRationale")}
                          for c in s.get("interventionClusters", [])])
    wm = run.get("wmtr") or {}
    notes = [f"Run {run.get('id')} · status {run.get('status')} · {run.get('scenarioSummary') or run.get('scenario', '')[:80]}"]
    if wm:
        notes.append(f"WMTR evidence: dominant outcome {wm.get('dominantOutcome')}, driver {wm.get('driver')}.")
    if s.get("dissentingAgentIds"):
        notes.append(f"{len(s['dissentingAgentIds'])} dissenting agents (highest confidence first): {', '.join(s['dissentingAgentIds'][:5])}…")
    t = Table(pd.DataFrame(rows), title=f"Council synthesis · {len(votes)} agents", basis=f"swarm {swarm_url()} · run {run.get('id')}", stage="hard", notes=notes)
    return CouncilResult(str(run.get("id")), t, votes, inter, run)


def council(scenario: str, *, subset: int = 32, society: int = 0, wait: bool = True, timeout: Optional[float] = None, poll: float = 2.0,
            jurisdiction: str = "ZA", canon: Optional[str] = None, fresh: bool = False, wmtr: bool = True, justify_all: bool = False,
            provider: Optional[str] = None) -> Union[CouncilResult, str]:
    """Ask a panel of AI agents, each with a profession and a personality, to judge a scenario, and summarise their votes.

    The full council is 256 agents: 8 professions (finance, investor,
    accountant, actuary, psychologist, conspiracy theorist, lawyer, social
    media influencer) by 16 Myers-Briggs personality types (MBTI) by 2
    genders. Each reads the scenario, with the W(M, T, R) survival forecast
    for it as evidence, and returns a stance, a confidence, the main risk it
    sees and a change it would make. Needs a running swarm (see
    ``connect``). A run takes minutes with a cloud model and longer with a
    local one.

    Parameters
    ----------
    scenario : str
        The decision or situation to judge, in plain words, for example
        ``"raise the guarantee fee to 80bps"``.
    subset : int, default 32
        How many agents to convene, from 1 to 256, drawn evenly across the
        professions.
    society : int, default 0
        Also poll a simulated public of this many people for sentiment.
        0 skips it.
    wait : bool, default True
        ``True`` waits for the run to finish and returns the result.
        ``False`` returns the run id at once; collect it later with
        ``council_run``.
    timeout : float, optional
        Seconds to wait before giving up. Left out, between 5 and 45
        minutes depending on ``subset`` and ``society``.
    poll : float, default 2.0
        Seconds between checks on the run while waiting.
    jurisdiction : str, default "ZA"
        The legal jurisdiction the agents reason under, as a country code.
    canon : str, optional
        Extra reference text for the agents to treat as given.
    fresh : bool, default False
        ``True`` ignores the swarm's cached answers and asks the models
        again.
    wmtr : bool, default True
        Give the agents the W(M, T, R) forecast as evidence.
    justify_all : bool, default False
        Have every agent write a cited justification during the run (slow).
        Otherwise ask for one afterwards with ``justify``.
    provider : str, optional
        The model provider to use for the whole run, one of those listed by
        ``swarm_status()["providers"]``. Left out, the swarm's own setting.

    Returns
    -------
    CouncilResult or str
        The result (``.summary``, ``.votes``, ``.interventions``,
        ``.run_id``, ``.trust``), or the run id when ``wait=False``.

    Examples
    --------
    >>> c = sc.council("raise the guarantee fee to 80bps", subset=32)
    >>> c.summary
    """
    subset = max(1, min(int(subset), COUNCIL_SIZE))
    body: Dict[str, Any] = {"scenario": scenario, "subset": subset, "societySize": int(society), "fresh": fresh, "legalJurisdiction": jurisdiction,
                            "wmtrEnabled": wmtr, "justifyAll": justify_all}
    if canon:
        body["canon"] = canon
    if provider:
        body["providerPrefs"] = {"councilProvider": provider, "societyProvider": provider, "chatProvider": provider}
    resp = _request("POST", "/api/run", body)
    run_id = resp["runId"]
    record("council", {"scenario": scenario[:80], "subset": subset, "society": society}, None, None, 0.0, note=run_id)
    if not wait:
        return run_id
    limit = timeout or min(45 * 60, max(5 * 60, subset * 10 + (12 * 60 if society else 0)))
    t0 = time.time()
    while True:
        run = _request("GET", f"/api/run/{run_id}", timeout=30)
        if run.get("status") == "complete" and run.get("summary"):
            return _synth(run)
        if run.get("status") == "failed":
            raise SwarmError(f"council run {run_id} failed: {run.get('error')}")
        if time.time() - t0 > limit:
            raise SwarmError(f"council run {run_id} still {run.get('status')} after {limit:.0f}s; fetch later with council_run('{run_id}')")
        time.sleep(poll)


def council_run(run_id: str) -> CouncilResult:
    """Fetch the result of a council run by its id, for example one started with ``council(..., wait=False)``.

    Parameters
    ----------
    run_id : str
        The id ``council`` returned, or ``CouncilResult.run_id``.

    Returns
    -------
    CouncilResult
        The run as the swarm holds it now. A run that has not finished has
        an empty summary.
    """
    run = _request("GET", f"/api/run/{run_id}", timeout=30)
    return _synth(run)


def intervene(run_id: str, param: str, direction: str = "increase", magnitude: str = "small", rationale: str = "", *, recouncil: bool = True,
              subset: Optional[int] = None, wait: bool = True) -> Union[CouncilResult, Dict[str, Any], str]:
    """Change one assumption of a council run's forecast, re-run the forecast and ask the council again.

    This is how to test a change the council proposed (``c.interventions``)
    or one of your own: the W(M, T, R) forecast behind the run is
    recomputed with the parameter moved, and the council reconvenes on it.

    Parameters
    ----------
    run_id : str
        The run to change (``CouncilResult.run_id``).
    param : str
        The forecast parameter to move. One of ``sc.INTERVENTION_PARAMS``:
        ``alphaM``, ``alphaT``, ``alphaR`` (how much material, temporal and
        relational capital count), ``wF``, ``wRel``, ``wS`` (the weights
        inside relational capital), ``pProduction``, ``pFamily``,
        ``pReligion``, ``pSpatial``, ``pLeisure`` (shares of time),
        ``initFamily``, ``initReligion`` (starting levels), or ``shock``
        (the shock environment).
    direction : {"increase", "decrease"}, default "increase"
        Which way to move it.
    magnitude : {"small", "large"}, default "small"
        The size of the move: small is 0.07, large 0.20. For ``shock`` the
        environment moves one step (mild, moderate, severe).
    rationale : str, default ""
        Why, in your words. Kept with the run.
    recouncil : bool, default True
        ``True`` reconvenes the council on the changed forecast. ``False``
        only re-runs the forecast.
    subset : int, optional
        How many agents to reconvene. Left out, as many as the original run.
    wait : bool, default True
        ``True`` waits for the new run. ``False`` returns its id at once.

    Returns
    -------
    CouncilResult, dict or str
        The new run's result; the new forecast as a dict when
        ``recouncil=False``; the new run id when ``wait=False``.
    """
    body: Dict[str, Any] = {"intervention": {"param": param, "direction": direction, "magnitude": magnitude, "rationale": rationale}, "recouncil": recouncil}
    if subset:
        body["subset"] = subset
    resp = _request("POST", f"/api/run/{run_id}/intervene", body, timeout=120)
    if not recouncil:
        return resp.get("wmtr", resp)
    new_id = resp["runId"]
    if not wait:
        return new_id
    while True:
        run = _request("GET", f"/api/run/{new_id}", timeout=30)
        if run.get("status") == "complete" and run.get("summary"):
            return _synth(run)
        if run.get("status") == "failed":
            raise SwarmError(f"run {new_id} failed: {run.get('error')}")
        time.sleep(2.0)


def justify(run_id: str, agent: str, *, fresh: bool = False, jurisdiction: str = "ZA") -> Dict[str, Any]:
    """Ask one council agent, or one profession as a group, to explain its vote with citations.

    Parameters
    ----------
    run_id : str
        The council run (``CouncilResult.run_id``).
    agent : str
        An agent id from ``CouncilResult.votes["agent"]``, for example
        ``"agent_017"``, or ``"group:<Profession>"`` for a whole profession,
        for example ``"group:Actuary"`` (the professions are in
        ``sc.PROFESSIONS``).
    fresh : bool, default False
        ``True`` ignores a cached justification and asks the model again.
    jurisdiction : str, default "ZA"
        The legal jurisdiction to cite under, as a country code.

    Returns
    -------
    dict
        The justification as the swarm returns it: the reasoning and the
        sources cited.
    """
    if agent.startswith("group:"):
        return _request("POST", f"/api/run/{run_id}/group/{agent[6:]}/justify", {"fresh": fresh, "legalJurisdiction": jurisdiction}, timeout=300)
    return _request("POST", f"/api/run/{run_id}/agents/{agent}/justify", {"fresh": fresh, "legalJurisdiction": jurisdiction}, timeout=300)


def chat_log(since: Optional[int] = None, limit: int = 500) -> pd.DataFrame:
    """List every exchange the swarm has had with a language model, oldest first: its audit transcript.

    Parameters
    ----------
    since : int, optional
        Only entries after this time, as a timestamp in milliseconds.
    limit : int, default 500
        The most entries to return.

    Returns
    -------
    DataFrame
        One row per exchange, with the fields the swarm records for it.
    """
    q = f"?limit={int(limit)}" + (f"&since={int(since)}" if since else "")
    resp = _request("GET", f"/api/chat-log{q}", timeout=30)
    return pd.DataFrame(resp.get("entries", []))


# ── WMTR on the server ────────────────────────────────────────────────────

def swarm_wmtr(scenario: str, **overrides: Any) -> Dict[str, Any]:
    """Run the W(M, T, R) survival forecast for a scenario on the swarm server, not in this library.

    The local ``sc.wmtr`` is the same engine and needs no swarm; use this
    one to see exactly what the swarm's agents are shown as evidence.

    Parameters
    ----------
    scenario : str
        The situation to forecast, in plain words. The server reads its
        settings from the wording, as ``sc.wmtr`` does.
    **overrides
        Forecast parameters to force in place of what the wording implies,
        by the engine's own parameter names. Passed to the server as given.

    Returns
    -------
    dict
        The server's reply: ``config`` (the parameters used), ``result``
        (the forecast: mean and percentile paths of W, the share of paths
        ending in each outcome, the dominant outcome), ``evidence`` (the
        text given to the council), ``dominantOutcome`` and ``driver``.
    """
    return _request("POST", "/api/wmtr", {"scenario": scenario, "overrides": overrides}, timeout=120)


# ── society simulation ────────────────────────────────────────────────────

def society(scenario: str, *, size: int = 200, seed: Optional[int] = None, drugs: Optional[Sequence[str]] = None, population: Optional[int] = None,
            concurrency: Optional[int] = None, fresh: bool = False, timeout: float = 3600.0, progress: bool = False) -> Table:
    """Simulate how a population of AI-played people responds to a scenario, one row per person, with the totals scaled up.

    Each simulated person has an age, sex, health and work situation
    anchored to South African statistics, and reports what the scenario
    does to their behaviour, health and money. The answers are added up
    and scaled to the whole population. Needs a running swarm (see
    ``connect``).

    Parameters
    ----------
    scenario : str
        The event to simulate, in plain words, for example
        ``"a 3-month fuel shortage"``.
    size : int, default 200
        How many people to simulate, from 20 to 2000.
    seed : int, optional
        The random seed. Left out, the swarm picks one and reports it; send
        it back to reproduce the run exactly.
    drugs : list of str, optional
        Drug names to pass to the simulation.
    population : int, optional
        The real population the totals are scaled to. Left out, the
        swarm's default (South Africa's).
    concurrency : int, optional
        How many people to simulate at once. Left out, the swarm decides.
    fresh : bool, default False
        ``True`` ignores cached answers and asks the models again.
    timeout : float, default 3600.0
        Seconds to wait for the whole simulation.
    progress : bool, default False
        Print a running count of people done.

    Returns
    -------
    Table
        One row per simulated person (about 25 columns, with ``sim_status``
        marking anyone whose simulation failed). The notes give the
        scaled-up totals: workdays lost, the drag on gross domestic product
        (GDP), hospital admissions, excess deaths and insurer claims.
        ``attrs["macro"]`` holds those totals, ``attrs["provenance"]`` how
        each was derived, ``attrs["seed"]`` the seed. People whose
        simulation failed are left out of every total.

    Examples
    --------
    >>> soc = sc.society("a 3-month fuel shortage", size=200)
    """
    body: Dict[str, Any] = {"scenario": scenario, "sampleSize": int(size), "fresh": fresh, "stream": True}
    if seed is not None:
        body["seed"] = int(seed)
    if drugs:
        body["drugs"] = list(drugs)
    if population:
        body["population"] = int(population)
    if concurrency:
        body["concurrency"] = int(concurrency)
    result = None
    for ev in _sse("POST", "/api/simulate", body, timeout):
        kind = ev.get("type")
        if kind == "sim_progress" and progress:
            print(f"\r  society · {ev.get('done')}/{ev.get('total')}", end="", flush=True)
        elif kind == "result":
            result = ev
        elif kind == "error":
            raise SwarmError(ev.get("message", "simulation failed"))
    if progress:
        print()
    if result is None:
        raise SwarmError("the simulation stream ended without a result")
    rows = pd.DataFrame(result.get("rows", []))
    macro = result.get("macro", {})
    failed = int(macro.get("failedCount", 0))
    t = Table(rows, title=f"Society simulation · {len(rows)} agents · seed {result.get('seed')}", basis=f"swarm {swarm_url()} · population {result.get('population'):,}", stage="hard", notes=[
        f"Macro (scaled × {macro.get('scaleFactor', 0):,.0f}): workdays lost {macro.get('workdaysLostTotal', 0):,.0f}, GDP drag ZAR {macro.get('gdpDragZar', 0):,.0f}, admissions {macro.get('hospitalAdmissions', 0):,.0f}, excess mortality {macro.get('excessMortality', 0):,.1f}, insurer claims ZAR {macro.get('insurerClaimsZar', 0):,.0f}.",
        f"{failed} agent(s) failed and are excluded from every macro figure (see sim_status)." if failed else "All agents answered.",
        f"Reproduce with seed={result.get('seed')}.",
    ])
    t.attrs.update(macro=macro, provenance=result.get("macroProvenance", []), seed=result.get("seed"), refs=result.get("refs"))
    record("society", {"scenario": scenario[:80], "size": size, "seed": result.get("seed")}, None, rows, 0.0)
    return t


def augment(df: pd.DataFrame, scenario: str, *, sample_size: int = 400, seed: Optional[int] = None, drugs: Optional[Sequence[str]] = None,
            fresh: bool = False, timeout: float = 3600.0) -> Table:
    """Add simulated outcome columns to your own rows, matching each row to simulated people of the same age, sex and health.

    A reference group of people is simulated under the scenario (as
    ``society`` does). Each of your rows then receives the typical outcomes
    of the simulated people in its bucket: ten-year age band, sex and
    comorbidity (existing illness). A row that states none of these gets
    the whole group's figures. Needs a running swarm (see ``connect``).

    Parameters
    ----------
    df : DataFrame
        Your rows, at most 100,000. Columns for age, sex and comorbidity
        are used when present.
    scenario : str
        The event to simulate, in plain words.
    sample_size : int, default 400
        How many people to simulate as the reference group.
    seed : int, optional
        The random seed; send back the one reported to reproduce the run.
    drugs : list of str, optional
        Drug names to pass to the simulation.
    fresh : bool, default False
        ``True`` ignores cached answers and asks the models again.
    timeout : float, default 3600.0
        Seconds to wait.

    Returns
    -------
    Table
        Your rows with ``sim_*`` columns added. ``sim_bucket_match`` says
        how closely each row was matched (the exact bucket, or a coarser
        one when the exact bucket was empty).
    """
    if len(df) > 100_000:
        raise ValueError("augment is capped at 100,000 rows (the IDE's limit)")
    body: Dict[str, Any] = {"scenario": scenario, "rows": json.loads(df.to_json(orient="records")), "sampleSize": int(sample_size), "fresh": fresh, "stream": True}
    if seed is not None:
        body["seed"] = int(seed)
    if drugs:
        body["drugs"] = list(drugs)
    result = None
    for ev in _sse("POST", "/api/simulate/augment", body, timeout):
        if ev.get("type") == "result":
            result = ev
        elif ev.get("type") == "error":
            raise SwarmError(ev.get("message", "augment failed"))
    if result is None:
        raise SwarmError("the augment stream ended without a result")
    out = pd.DataFrame(result.get("rows", []))
    t = Table(out, title=f"Augmented · {len(out)} rows · {len(result.get('augmentedColumns', []))} new columns", basis=f"reference cohort {result.get('sampleSize')} agents ({result.get('referenceWeighting')}) · seed {result.get('seed')}", stage="hard", notes=[
        "Outcomes are per-bucket medians / modes from an age-balanced reference cohort, matched on age10 + sex + comorbidity and degrading to coarser buckets (sim_bucket_match says which).",
    ])
    t.attrs.update(seed=result.get("seed"), failed=result.get("failedCount"))
    return t
