# Swarm: the client for Scelo's decision-support cockpit (apps/swarm).
#
# The swarm is a separate program, a local server that comes with Scelo IDE.
# It is not part of this package and is not started by it: open Scelo IDE
# and leave it open (it starts the swarm on loopback port 3010, or the next
# free port), or run `bun run dev:swarm` from a Scelo source checkout.
# Everything else in scelo works without it. This file talks to its
# HTTP API through the curl and jsonlite packages, asked for at call time
# (.sc_need) so the rest of the package stays base R:
#
#   sc_council(scenario)     convene the stratified professional council
#                            (8 professions x 16 MBTI x 2) over a scenario,
#                            with the WMTR evidence injected, and read back
#                            trust / distrust / uncertainty, risk clusters
#                            and recommended interventions;
#   sc_society(scenario)     simulate an SA-anchored population's behaviour,
#                            health and economic outcomes, with the macro
#                            roll-up and its provenance;
#   sc_augment(df, scenario) attach simulated outcome columns to your rows;
#   sc_swarm_wmtr(scenario)  run the WMTR forecast on the server (sc_wmtr()
#                            is the same engine, locally).
#
# The society endpoints stream server-sent events; the client reads the
# stream as it arrives (heartbeats keep long runs alive) and keeps the
# "result" event. There is no authentication: the server trusts its
# loopback. Point sc_connect() (or $SCELO_SWARM_URL) elsewhere for a remote
# swarm. Every failure is a condition of class "scelo_swarm_error".

#' The council's professions and size
#'
#' @format `SC_PROFESSIONS` a character vector of 8; `SC_COUNCIL_SIZE` 256.
#' @export
SC_PROFESSIONS <- c("Finance", "Investor", "Accountant", "Actuary", "Psychologist", "ConspiracyTheorist", "Lawyer", "SocialMediaInfluencer")

#' @rdname SC_PROFESSIONS
#' @export
SC_COUNCIL_SIZE <- 256L

.SC_SWARM_DEFAULT_URL <- "http://127.0.0.1:3010"
.sc_swarm_env <- new.env(parent = emptyenv())
.sc_swarm_env$base <- NULL

.sc_swarm_error <- function(msg) stop(structure(class = c("scelo_swarm_error", "error", "condition"), list(message = msg, call = NULL)))

.sc_swarm_env$explicit <- FALSE   # the address was given (sc_connect(url) or $SCELO_SWARM_URL): never look elsewhere

# What to tell someone whose swarm call found nothing listening.
.sc_swarm_not_running <- function(url, detail = NULL) {
  paste0(
    "cannot reach the swarm at ", url, if (!is.null(detail)) sprintf(" (%s)", detail) else "", ". ",
    "The swarm is a separate program that must be running before sc_council(), sc_society(), sc_augment(), sc_intervene(), sc_justify() and sc_swarm_wmtr() can work; ",
    "nothing else in scelo needs it. Open Scelo IDE and leave it open (it starts the swarm on http://127.0.0.1:3010, or the next free port), ",
    "then run this again. If your swarm is at another address, give it with sc_connect(\"http://host:port\") or the SCELO_SWARM_URL ",
    "environment variable. From a Scelo source checkout, `bun run dev:swarm` starts it too."
  )
}

# Is a swarm answering at `url`? Never fails; FALSE when curl / jsonlite are missing.
.sc_swarm_alive <- function(url, timeout = 1.5) {
  if (!requireNamespace("curl", quietly = TRUE) || !requireNamespace("jsonlite", quietly = TRUE)) return(FALSE)
  tryCatch({
    h <- curl::new_handle()
    curl::handle_setopt(h, timeout_ms = as.integer(timeout * 1000), connecttimeout_ms = as.integer(timeout * 1000))
    resp <- curl::curl_fetch_memory(paste0(url, "/api/health"), handle = h)
    resp$status_code < 400 && isTRUE(.sc_from_json(.sc_response_text(resp$content))$ok)
  }, error = function(e) FALSE)
}

# Scelo IDE takes the next free port when 3010 is busy: look a few ports up
# for a swarm that answers.
.sc_swarm_discover <- function() {
  for (port in 3011:3015) {
    url <- sprintf("http://127.0.0.1:%d", port)
    if (.sc_swarm_alive(url, timeout = 0.4)) return(url)
  }
  NULL
}

#' Connect to a swarm
#'
#' Chooses which swarm the swarm functions talk to, and checks that it
#' answers. This does not start a swarm. The swarm is a separate program
#' that comes with Scelo IDE: open Scelo IDE and leave it open, and it is
#' running. You only need `sc_connect()` when the swarm is not at the usual
#' address. `sc_swarm_url()` returns the address in use.
#' @param url The swarm's address, for example `"http://127.0.0.1:3011"`.
#'   `NULL` (the default) uses the address in the `SCELO_SWARM_URL`
#'   environment variable, and failing that `http://127.0.0.1:3010`, where
#'   Scelo IDE starts it. With neither given, the next five ports are also
#'   tried, because Scelo IDE moves up one when 3010 is taken.
#' @param check `TRUE` (the default) asks the address whether a swarm is
#'   there and warns when nothing answers. `FALSE` only records the address.
#' @return The address now in use, without a trailing slash (invisibly for
#'   `sc_connect()`).
#' @examples
#' sc_connect("http://127.0.0.1:3010", check = FALSE)
#' sc_swarm_url()
#' @export
sc_connect <- function(url = NULL, check = TRUE) {
  base <- url
  if (is.null(base) || !nzchar(base)) base <- Sys.getenv("SCELO_SWARM_URL", unset = "")
  .sc_swarm_env$explicit <- nzchar(base)
  if (!nzchar(base)) base <- .SC_SWARM_DEFAULT_URL
  .sc_swarm_env$base <- sub("/+$", "", base)
  if (isTRUE(check) && requireNamespace("curl", quietly = TRUE) && requireNamespace("jsonlite", quietly = TRUE) && !.sc_swarm_alive(.sc_swarm_env$base)) {
    found <- if (.sc_swarm_env$explicit) NULL else .sc_swarm_discover()
    if (!is.null(found)) .sc_swarm_env$base <- found else warning(.sc_swarm_not_running(.sc_swarm_env$base), call. = FALSE)
  }
  invisible(.sc_swarm_env$base)
}

#' @rdname sc_connect
#' @export
sc_swarm_url <- function() if (is.null(.sc_swarm_env$base)) sc_connect(check = FALSE) else .sc_swarm_env$base

# Nothing answered: look for the IDE's swarm on the next ports once (TRUE:
# the caller retries on the address found), else stop with what is needed.
.sc_swarm_unreachable <- function(e) {
  url <- sc_swarm_url()
  if (!isTRUE(.sc_swarm_env$explicit)) {
    found <- .sc_swarm_discover()
    if (!is.null(found)) {
      .sc_swarm_env$base <- found
      return(TRUE)
    }
  }
  .sc_swarm_error(.sc_swarm_not_running(url, conditionMessage(e)))
}

# An empty JSON object (jsonlite writes an unnamed empty list as []).
.sc_json_obj <- function(...) {
  x <- list(...)
  if (!length(x)) names(x) <- character()
  x
}

.sc_to_json <- function(body) jsonlite::toJSON(body, auto_unbox = TRUE, null = "null", na = "null", digits = NA)

.sc_from_json <- function(txt) jsonlite::fromJSON(txt, simplifyVector = TRUE, simplifyDataFrame = FALSE, simplifyMatrix = FALSE)

.sc_swarm_handle <- function(method, body, timeout, accept) {
  h <- curl::new_handle()
  curl::handle_setopt(h, customrequest = method, timeout = as.integer(ceiling(timeout)), connecttimeout = as.integer(min(10, ceiling(timeout))))
  curl::handle_setheaders(h, "content-type" = "application/json", accept = accept)
  if (!is.null(body)) curl::handle_setopt(h, postfields = .sc_to_json(body))
  h
}

.sc_response_text <- function(content) {
  if (!length(content)) return("")
  s <- rawToChar(content)
  Encoding(s) <- "UTF-8"
  s
}

.sc_swarm_request <- function(method, path, body = NULL, timeout = 30) {
  .sc_need("curl", "for the swarm client")
  .sc_need("jsonlite", "for the swarm client")
  fetch <- function() curl::curl_fetch_memory(paste0(sc_swarm_url(), path), handle = .sc_swarm_handle(method, body, timeout, "application/json"))
  resp <- tryCatch(fetch(), error = function(e) {
    .sc_swarm_unreachable(e)   # stops, or has moved to the address where a swarm answers
    tryCatch(fetch(), error = function(e2) .sc_swarm_error(.sc_swarm_not_running(sc_swarm_url(), conditionMessage(e2))))
  })
  txt <- .sc_response_text(resp$content)
  if (resp$status_code >= 400) {
    msg <- tryCatch(.sc_from_json(txt)$error, error = function(e) NULL)
    if (is.null(msg)) msg <- sprintf("HTTP %d", resp$status_code)
    .sc_swarm_error(sprintf("%s %s → %d: %s", method, path, resp$status_code, msg))
  }
  if (!nzchar(txt)) return(NULL)
  .sc_from_json(txt)
}

# Parse server-sent-event lines: keep the JSON of every "data:" line.
.sc_parse_sse_lines <- function(lines) {
  out <- list()
  for (s in trimws(lines)) {
    if (!nzchar(s) || startsWith(s, ":")) next
    if (startsWith(s, "data:")) {
      ev <- tryCatch(.sc_from_json(trimws(substring(s, 6))), error = function(e) NULL)
      if (!is.null(ev)) out[[length(out) + 1L]] <- ev
    }
  }
  out
}

# POST and read the event stream as it arrives; `on_event` sees every event.
.sc_sse <- function(method, path, body, timeout, on_event = NULL) {
  .sc_need("curl", "for the swarm client")
  .sc_need("jsonlite", "for the swarm client")
  events <- list()
  pending <- ""
  take <- function(text, final = FALSE) {
    text <- paste0(pending, text)
    parts <- strsplit(text, "\n", fixed = TRUE)[[1]]
    if (!final && !endsWith(text, "\n")) {
      pending <<- parts[length(parts)]
      parts <- parts[-length(parts)]
    } else {
      pending <<- ""
    }
    for (ev in .sc_parse_sse_lines(parts)) {
      events[[length(events) + 1L]] <<- ev
      if (!is.null(on_event)) on_event(ev)
    }
  }
  fetch <- function() curl::curl_fetch_stream(paste0(sc_swarm_url(), path), function(chunk) take(.sc_response_text(chunk)),
                                              handle = .sc_swarm_handle(method, body, timeout, "text/event-stream"))
  resp <- tryCatch(fetch(), error = function(e) {
    if (length(events)) .sc_swarm_error(sprintf("the swarm at %s stopped answering part-way (%s)", sc_swarm_url(), conditionMessage(e)))
    .sc_swarm_unreachable(e)   # stops, or has moved to the address where a swarm answers
    tryCatch(fetch(), error = function(e2) .sc_swarm_error(.sc_swarm_not_running(sc_swarm_url(), conditionMessage(e2))))
  })
  take("", final = TRUE)
  if (resp$status_code >= 400) .sc_swarm_error(sprintf("%s %s → %d: %s", method, path, resp$status_code, substr(pending, 1, 300)))
  events
}

#' Swarm status
#'
#' Checks that the swarm is running and lists the AI model providers it can
#' use. Run this first when a swarm function fails: it either answers or
#' stops with a message that says what to start.
#' @return A list: `url` (the address asked), `ok` (`TRUE` when the swarm
#'   answered its health check) and `providers` (the model providers the
#'   swarm has configured, as it reports them). Stops with a
#'   `scelo_swarm_error` when nothing answers at the address.
#' @examples
#' \dontrun{
#' sc_swarm_status()$ok
#' }
#' @export
sc_swarm_status <- function() {
  health <- .sc_swarm_request("GET", "/api/health", timeout = 5)
  providers <- .sc_swarm_request("GET", "/api/providers", timeout = 5)
  list(url = sc_swarm_url(), ok = isTRUE(health$ok), providers = providers)
}

# ── council ───────────────────────────────────────────────────────────────

.sc_or_na <- function(v) if (is.null(v) || !length(v)) NA else v

# A list of JSON records → data.frame (union of the keys, NULL → NA; values
# that are not scalars stay in a list column).
.sc_records_df <- function(records, fields = NULL) {
  if (!length(records)) {
    out <- as.data.frame(stats::setNames(replicate(length(fields), logical(), simplify = FALSE), fields), stringsAsFactors = FALSE)
    return(out)
  }
  if (is.null(fields)) fields <- unique(unlist(lapply(records, names)))
  cols <- lapply(fields, function(f) {
    vals <- lapply(records, function(r) .sc_or_na(r[[f]]))
    if (all(vapply(vals, function(v) is.atomic(v) && length(v) == 1, logical(1)))) unlist(vals) else vals
  })
  out <- stats::setNames(cols, fields)
  out <- as.data.frame(lapply(out, function(v) if (is.list(v)) I(v) else v), stringsAsFactors = FALSE, check.names = FALSE)
  names(out) <- fields
  out
}

.sc_council_synth <- function(run) {
  s <- run$summary
  if (is.null(s)) s <- list()
  results <- run$councilResults
  if (is.null(results)) results <- list()
  fmt <- function(v) if (is.null(v)) NA_character_ else as.character(v)
  measure <- c("trust (support)", "distrust (oppose)", "uncertain (abstain)", "consensus score", "agents")
  value <- c(fmt(s$supportPct), fmt(s$opposePct), fmt(s$abstainPct), fmt(s$consensusScore), as.character(length(results)))
  risks <- utils::head(s$topRisks, 8)
  for (i in seq_along(risks)) {
    measure <- c(measure, sprintf("risk %d (%s)", i, fmt(risks[[i]]$count)))
    value <- c(value, fmt(risks[[i]]$risk))
  }
  caps <- utils::head(s$topCaptures, 5)
  for (i in seq_along(caps)) {
    measure <- c(measure, sprintf("captures %d (%s)", i, fmt(caps[[i]]$count)))
    value <- c(value, fmt(caps[[i]]$risk))
  }
  votes <- .sc_records_df(lapply(results, function(c) list(
    agent = c$agent$id, profession = c$agent$profession, mbti = c$agent$mbti, gender = c$agent$gender,
    stance = c$finalStance, confidence = c$finalConfidence, key_risk = c$keyRisk, intervention = c$intervention$param
  )), c("agent", "profession", "mbti", "gender", "stance", "confidence", "key_risk", "intervention"))
  inter <- .sc_records_df(lapply(s$interventionClusters, function(c) list(param = c$param, direction = c$direction, magnitude = c$magnitude, count = c$count, rationale = c$exemplarRationale)),
                          c("param", "direction", "magnitude", "count", "rationale"))
  wm <- run$wmtr
  scen <- run$scenarioSummary
  if (is.null(scen) || !nzchar(scen)) scen <- substr(if (is.null(run$scenario)) "" else run$scenario, 1, 80)
  notes <- sprintf("Run %s · status %s · %s", fmt(run$id), fmt(run$status), scen)
  if (length(wm)) notes <- c(notes, sprintf("WMTR evidence: dominant outcome %s, driver %s.", fmt(wm$dominantOutcome), fmt(wm$driver)))
  dis <- s$dissentingAgentIds
  if (length(dis)) notes <- c(notes, sprintf("%d dissenting agents (highest confidence first): %s…", length(dis), paste(utils::head(dis, 5), collapse = ", ")))
  t <- sc_table(data.frame(measure = measure, value = value, stringsAsFactors = FALSE), title = sprintf("Council synthesis · %d agents", nrow(votes)),
                basis = sprintf("swarm %s · run %s", sc_swarm_url(), fmt(run$id)), stage = "hard", notes = notes)
  trust <- if (is.null(s$supportPct)) NA_real_ else as.numeric(s$supportPct)
  structure(list(run_id = fmt(run$id), summary = t, votes = votes, interventions = inter, run = run, trust = trust), class = c("scelo_council", "list"))
}

#' @param x A `scelo_council` to print.
#' @param ... Passed to the summary table's print method.
#' @rdname sc_council
#' @export
print.scelo_council <- function(x, ...) {
  print(x$summary, ...)
  invisible(x)
}

.sc_poll_run <- function(run_id, limit = Inf, poll = 2, what = "council run") {
  t0 <- proc.time()[["elapsed"]]
  repeat {
    run <- .sc_swarm_request("GET", paste0("/api/run/", run_id), timeout = 30)
    if (identical(run$status, "complete") && length(run$summary)) return(.sc_council_synth(run))
    if (identical(run$status, "failed")) .sc_swarm_error(sprintf("%s %s failed: %s", what, run_id, if (is.null(run$error)) "" else run$error))
    if (proc.time()[["elapsed"]] - t0 > limit) {
      .sc_swarm_error(sprintf("council run %s still %s after %.0fs; fetch later with sc_council_run('%s')", run_id, if (is.null(run$status)) "?" else run$status, limit, run_id))
    }
    Sys.sleep(poll)
  }
}

#' Convene the council
#'
#' Asks a panel of AI agents, each with a profession and a personality, to
#' judge a scenario, and summarises their votes. The full council is 256
#' agents: 8 professions (finance, investor, accountant, actuary,
#' psychologist, conspiracy theorist, lawyer, social media influencer) by 16
#' Myers-Briggs personality types (MBTI) by 2 genders. Each reads the
#' scenario, with the W(M, T, R) survival forecast for it as evidence, and
#' returns a stance, a confidence, the main risk it sees and a change it
#' would make. Needs a running swarm (see [sc_connect()]). A run takes
#' minutes with a cloud model and longer with a local one.
#' @param scenario The decision or situation to judge, in plain words, for
#'   example `"raise the guarantee fee to 80bps"`.
#' @param subset How many agents to convene, from 1 to 256, drawn evenly
#'   across the professions.
#' @param society Also poll a simulated public of this many people for
#'   sentiment. 0 skips it.
#' @param wait `TRUE` waits for the run to finish and returns the result.
#'   `FALSE` returns the run id at once; collect it later with
#'   [sc_council_run()].
#' @param timeout Seconds to wait before giving up. `NULL`: between 5 and 45
#'   minutes depending on `subset` and `society`.
#' @param poll Seconds between checks on the run while waiting.
#' @param jurisdiction The legal jurisdiction the agents reason under, as a
#'   country code.
#' @param canon Extra reference text for the agents to treat as given.
#' @param fresh `TRUE` ignores the swarm's cached answers and asks the
#'   models again.
#' @param wmtr Give the agents the W(M, T, R) forecast as evidence.
#' @param justify_all Have every agent write a cited justification during
#'   the run (slow). Otherwise ask for one afterwards with [sc_justify()].
#' @param provider The model provider to use for the whole run, one of
#'   those listed by `sc_swarm_status()$providers`. `NULL`: the swarm's own
#'   setting.
#' @return A `scelo_council`, a list with `run_id`; `summary` (a
#'   `scelo_table` of `measure` and `value`: trust, the share of agents in
#'   support, distrust, uncertain, the consensus score, the number of
#'   agents, then the risks and captures most often named); `votes` (one row
#'   per agent: `agent`, `profession`, `mbti`, `gender`, `stance`,
#'   `confidence`, `key_risk`, `intervention`); `interventions` (the changes
#'   the council proposes: `param`, `direction`, `magnitude`, `count`,
#'   `rationale`); `run` (everything the swarm returned) and `trust`. With
#'   `wait = FALSE`, the run id.
#' @examples
#' \dontrun{
#' cr <- sc_council("pension scheme with a weakening sponsor covenant", subset = 16)
#' cr$summary
#' }
#' @export
sc_council <- function(scenario, subset = 32, society = 0, wait = TRUE, timeout = NULL, poll = 2, jurisdiction = "ZA", canon = NULL, fresh = FALSE,
                       wmtr = TRUE, justify_all = FALSE, provider = NULL) {
  subset <- max(1L, min(as.integer(subset), SC_COUNCIL_SIZE))
  body <- list(scenario = scenario, subset = subset, societySize = as.integer(society), fresh = isTRUE(fresh), legalJurisdiction = jurisdiction,
               wmtrEnabled = isTRUE(wmtr), justifyAll = isTRUE(justify_all))
  if (!is.null(canon) && nzchar(canon)) body$canon <- canon
  if (!is.null(provider) && nzchar(provider)) body$providerPrefs <- list(councilProvider = provider, societyProvider = provider, chatProvider = provider)
  resp <- .sc_swarm_request("POST", "/api/run", body)
  run_id <- as.character(resp$runId)
  .sc_record("sc_council", list(scenario = substr(scenario, 1, 80), subset = subset, society = society), NULL, NULL, 0, note = run_id)
  if (!wait) return(run_id)
  limit <- if (!is.null(timeout)) timeout else min(45 * 60, max(5 * 60, subset * 10 + (if (society > 0) 12 * 60 else 0)))
  .sc_poll_run(run_id, limit, poll)
}

#' Fetch a council run
#'
#' Fetches the result of a council run by its id, for example one started
#' with `sc_council(..., wait = FALSE)`.
#' @param run_id The id [sc_council()] returned, or `cr$run_id`.
#' @return A `scelo_council` (see [sc_council()]): the run as the swarm
#'   holds it now. A run that has not finished has an empty summary.
#' @examples
#' \dontrun{
#' sc_council_run("run_123")
#' }
#' @export
sc_council_run <- function(run_id) {
  run <- .sc_swarm_request("GET", paste0("/api/run/", run_id), timeout = 30)
  .sc_council_synth(run)
}

#' Apply an intervention to a council run
#'
#' Changes one assumption of a council run's forecast, re-runs the forecast
#' and asks the council again. This is how to test a change the council
#' proposed (`cr$interventions`) or one of your own: the W(M, T, R) forecast
#' behind the run is recomputed with the parameter moved, and the council
#' reconvenes on it.
#' @param run_id The run to change (`cr$run_id`).
#' @param param The forecast parameter to move, one of
#'   [SC_INTERVENTION_PARAMS]: `alphaM`, `alphaT`, `alphaR` (how much
#'   material, temporal and relational capital count), `wF`, `wRel`, `wS`
#'   (the weights inside relational capital), `pProduction`, `pFamily`,
#'   `pReligion`, `pSpatial`, `pLeisure` (shares of time), `initFamily`,
#'   `initReligion` (starting levels), or `shock` (the shock environment).
#' @param direction `"increase"` (the default) or `"decrease"`: which way to
#'   move it.
#' @param magnitude `"small"` (the default, a move of 0.07) or `"large"`
#'   (0.20). For `shock` the environment moves one step (mild, moderate,
#'   severe).
#' @param rationale Why, in your words. Kept with the run.
#' @param recouncil `TRUE` reconvenes the council on the changed forecast.
#'   `FALSE` only re-runs the forecast.
#' @param subset How many agents to reconvene. `NULL`: as many as the
#'   original run.
#' @param wait `TRUE` waits for the new run. `FALSE` returns its id at once.
#' @return A `scelo_council` for the new run; the new forecast as a list
#'   when `recouncil = FALSE`; the new run id when `wait = FALSE`.
#' @examples
#' \dontrun{
#' sc_intervene("run_123", "pFamily", "increase", "large", recouncil = FALSE)
#' }
#' @export
sc_intervene <- function(run_id, param, direction = "increase", magnitude = "small", rationale = "", recouncil = TRUE, subset = NULL, wait = TRUE) {
  body <- list(intervention = list(param = param, direction = direction, magnitude = magnitude, rationale = rationale), recouncil = isTRUE(recouncil))
  if (!is.null(subset)) body$subset <- as.integer(subset)
  resp <- .sc_swarm_request("POST", sprintf("/api/run/%s/intervene", run_id), body, timeout = 120)
  if (!recouncil) return(if (is.null(resp$wmtr)) resp else resp$wmtr)
  new_id <- as.character(resp$runId)
  if (!wait) return(new_id)
  .sc_poll_run(new_id, Inf, 2, what = "run")
}

#' An agent's justification
#'
#' Asks one council agent, or one profession as a group, to explain its
#' vote with citations.
#' @param run_id The council run (`cr$run_id`).
#' @param agent An agent id from `cr$votes$agent`, for example
#'   `"agent_017"`, or `"group:<Profession>"` for a whole profession, for
#'   example `"group:Actuary"` (the professions are in [SC_PROFESSIONS]).
#' @param fresh `TRUE` ignores a cached justification and asks the model
#'   again.
#' @param jurisdiction The legal jurisdiction to cite under, as a country
#'   code.
#' @return The justification as the swarm returns it (a list): the
#'   reasoning and the sources cited.
#' @examples
#' \dontrun{
#' sc_justify("run_123", "group:Actuary")
#' }
#' @export
sc_justify <- function(run_id, agent, fresh = FALSE, jurisdiction = "ZA") {
  body <- list(fresh = isTRUE(fresh), legalJurisdiction = jurisdiction)
  if (startsWith(agent, "group:")) {
    return(.sc_swarm_request("POST", sprintf("/api/run/%s/group/%s/justify", run_id, substring(agent, 7)), body, timeout = 300))
  }
  .sc_swarm_request("POST", sprintf("/api/run/%s/agents/%s/justify", run_id, agent), body, timeout = 300)
}

#' The swarm's chat log
#'
#' Lists every exchange the swarm has had with a language model, oldest
#' first: its audit transcript.
#' @param since Only entries after this time, as a timestamp in
#'   milliseconds.
#' @param limit The most entries to return.
#' @return A data frame, one row per exchange, with the fields the swarm
#'   records for it.
#' @examples
#' \dontrun{
#' sc_chat_log(limit = 20)
#' }
#' @export
sc_chat_log <- function(since = NULL, limit = 500) {
  q <- sprintf("?limit=%d", as.integer(limit))
  if (!is.null(since)) q <- paste0(q, sprintf("&since=%.0f", as.numeric(since)))
  resp <- .sc_swarm_request("GET", paste0("/api/chat-log", q), timeout = 30)
  .sc_records_df(resp$entries)
}

# ── WMTR on the server ────────────────────────────────────────────────────

#' WMTR on the swarm server
#'
#' Runs the W(M, T, R) survival forecast for a scenario on the swarm server,
#' not in this package. The local [sc_wmtr()] is the same engine and needs
#' no swarm; use this one to see exactly what the swarm's agents are shown
#' as evidence. [sc_run_wmtr()] on the returned `config` reproduces `result`
#' locally.
#' @param scenario The situation to forecast, in plain words. The server
#'   reads its settings from the wording, as [sc_wmtr()] does.
#' @param ... Forecast parameters to force in place of what the wording
#'   implies, by the engine's own parameter names. Passed to the server as
#'   given.
#' @return A list: `config` (the parameters used), `result` (the forecast:
#'   `meanW`, `p10W`, ..., `outcomeFractions`, `dominant`, `w0`), `evidence`
#'   (the text given to the council), `dominantOutcome` and `driver`.
#' @examples
#' \dontrun{
#' remote <- sc_swarm_wmtr("rural village facing a severe drought")
#' local <- sc_run_wmtr(do.call(sc_wmtr_params, remote$config))
#' }
#' @export
sc_swarm_wmtr <- function(scenario, ...) {
  overrides <- list(...)
  .sc_swarm_request("POST", "/api/wmtr", list(scenario = scenario, overrides = if (length(overrides)) overrides else .sc_json_obj()), timeout = 120)
}

# ── society simulation ────────────────────────────────────────────────────

.sc_big <- function(x, digits = 0) {
  x <- suppressWarnings(as.numeric(x))
  if (!length(x) || is.na(x)) x <- 0
  formatC(x, format = "f", digits = digits, big.mark = ",")
}

#' Simulate a society
#'
#' Simulates how a population of AI-played people responds to a scenario,
#' one row per person, with the totals scaled up. Each simulated person has
#' an age, sex, health and work situation anchored to South African
#' statistics, and reports what the scenario does to their behaviour,
#' health and money. The answers are added up and scaled to the whole
#' population. Needs a running swarm (see [sc_connect()]).
#' @param scenario The event to simulate, in plain words, for example
#'   `"a 3-month fuel shortage"`.
#' @param size How many people to simulate, from 20 to 2000.
#' @param seed The random seed. `NULL`: the swarm picks one and reports it;
#'   send it back to reproduce the run exactly.
#' @param drugs Drug names to pass to the simulation.
#' @param population The real population the totals are scaled to. `NULL`:
#'   the swarm's default (South Africa's).
#' @param concurrency How many people to simulate at once. `NULL`: the
#'   swarm decides.
#' @param fresh `TRUE` ignores cached answers and asks the models again.
#' @param timeout Seconds to wait for the whole simulation.
#' @param progress `TRUE` prints a running count of people done.
#' @return A `scelo_table` with one row per simulated person (about 25
#'   columns, with `sim_status` marking anyone whose simulation failed). The
#'   notes give the scaled-up totals: workdays lost, the drag on gross
#'   domestic product (GDP), hospital admissions, excess deaths and insurer
#'   claims. `attr(, "macro")` holds those totals, `attr(,
#'   "macro_provenance")` how each was derived, `attr(, "seed")` the seed.
#'   People whose simulation failed are left out of every total.
#' @examples
#' \dontrun{
#' soc <- sc_society("fuel price shock in Gauteng", size = 50)
#' attr(soc, "macro")
#' }
#' @export
sc_society <- function(scenario, size = 200, seed = NULL, drugs = NULL, population = NULL, concurrency = NULL, fresh = FALSE, timeout = 3600, progress = FALSE) {
  body <- list(scenario = scenario, sampleSize = as.integer(size), fresh = isTRUE(fresh), stream = TRUE)
  if (!is.null(seed)) body$seed <- as.integer(seed)
  if (length(drugs)) body$drugs <- as.list(as.character(drugs))
  if (!is.null(population)) body$population <- as.integer(population)
  if (!is.null(concurrency)) body$concurrency <- as.integer(concurrency)
  result <- NULL
  on_event <- function(ev) {
    kind <- ev$type
    if (identical(kind, "sim_progress") && progress) cat(sprintf("\r  society · %s/%s", ev$done, ev$total))
    else if (identical(kind, "result")) result <<- ev
    else if (identical(kind, "error")) .sc_swarm_error(if (is.null(ev$message)) "simulation failed" else ev$message)
  }
  .sc_sse("POST", "/api/simulate", body, timeout, on_event)
  if (progress) cat("\n")
  if (is.null(result)) .sc_swarm_error("the simulation stream ended without a result")
  rows <- .sc_records_df(result$rows)
  macro <- result$macro
  if (is.null(macro)) macro <- list()
  failed <- if (is.null(macro$failedCount)) 0L else as.integer(macro$failedCount)
  t <- sc_table(rows, title = sprintf("Society simulation · %d agents · seed %s", nrow(rows), .sc_or_na(result$seed)),
                basis = sprintf("swarm %s · population %s", sc_swarm_url(), .sc_big(result$population)), stage = "hard", notes = c(
    sprintf("Macro (scaled × %s): workdays lost %s, GDP drag ZAR %s, admissions %s, excess mortality %s, insurer claims ZAR %s.",
            .sc_big(macro$scaleFactor), .sc_big(macro$workdaysLostTotal), .sc_big(macro$gdpDragZar), .sc_big(macro$hospitalAdmissions), .sc_big(macro$excessMortality, 1), .sc_big(macro$insurerClaimsZar)),
    if (failed) sprintf("%d agent(s) failed and are excluded from every macro figure (see sim_status).", failed) else "All agents answered.",
    sprintf("Reproduce with seed=%s.", .sc_or_na(result$seed))
  ))
  attr(t, "macro") <- macro
  attr(t, "macro_provenance") <- result$macroProvenance
  attr(t, "seed") <- result$seed
  attr(t, "refs") <- result$refs
  .sc_record("sc_society", list(scenario = substr(scenario, 1, 80), size = size, seed = .sc_or_na(result$seed)), NULL, rows, 0)
  t
}

#' Augment rows with simulated outcomes
#'
#' Adds simulated outcome columns to your own rows, matching each row to
#' simulated people of the same age, sex and health. A reference group of
#' people is simulated under the scenario (as [sc_society()] does). Each of
#' your rows then receives the typical outcomes of the simulated people in
#' its bucket: ten-year age band, sex and comorbidity (existing illness). A
#' row that states none of these gets the whole group's figures. Needs a
#' running swarm (see [sc_connect()]).
#' @param df Your rows, at most 100,000. Columns for age, sex and
#'   comorbidity are used when present.
#' @param scenario The event to simulate, in plain words.
#' @param sample_size How many people to simulate as the reference group.
#' @param seed The random seed; send back the one reported to reproduce the
#'   run.
#' @param drugs Drug names to pass to the simulation.
#' @param fresh `TRUE` ignores cached answers and asks the models again.
#' @param timeout Seconds to wait.
#' @return A `scelo_table` of your rows with `sim_*` columns added.
#'   `sim_bucket_match` says how closely each row was matched (the exact
#'   bucket, or a coarser one when the exact bucket was empty). Attributes
#'   `seed` and `failed`.
#' @examples
#' \dontrun{
#' sc_augment(sc_sample("claims"), "fuel price shock", sample_size = 100)
#' }
#' @export
sc_augment <- function(df, scenario, sample_size = 400, seed = NULL, drugs = NULL, fresh = FALSE, timeout = 3600) {
  if (nrow(df) > 100000) stop("augment is capped at 100,000 rows (the IDE's limit)", call. = FALSE)
  body <- list(scenario = scenario, rows = as.data.frame(df), sampleSize = as.integer(sample_size), fresh = isTRUE(fresh), stream = TRUE)
  if (!is.null(seed)) body$seed <- as.integer(seed)
  if (length(drugs)) body$drugs <- as.list(as.character(drugs))
  result <- NULL
  on_event <- function(ev) {
    if (identical(ev$type, "result")) result <<- ev
    else if (identical(ev$type, "error")) .sc_swarm_error(if (is.null(ev$message)) "augment failed" else ev$message)
  }
  .sc_sse("POST", "/api/simulate/augment", body, timeout, on_event)
  if (is.null(result)) .sc_swarm_error("the augment stream ended without a result")
  out <- .sc_records_df(result$rows)
  t <- sc_table(out, title = sprintf("Augmented · %d rows · %d new columns", nrow(out), length(result$augmentedColumns)),
                basis = sprintf("reference cohort %s agents (%s) · seed %s", .sc_or_na(result$sampleSize), .sc_or_na(result$referenceWeighting), .sc_or_na(result$seed)), stage = "hard", notes =
    "Outcomes are per-bucket medians / modes from an age-balanced reference cohort, matched on age10 + sex + comorbidity and degrading to coarser buckets (sim_bucket_match says which).")
  attr(t, "seed") <- result$seed
  attr(t, "failed") <- result$failedCount
  t
}
