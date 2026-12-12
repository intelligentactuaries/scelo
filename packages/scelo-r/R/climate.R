# Climate: reanalysis ensembles, return periods, parametric triggers.
#
# The IDE's climate family works on multi-reanalysis daily series (ERA5 /
# MERRA-2 / JRA-3Q, the bundled "climate" sample) and on loss files. These
# are the deterministic pieces, kept separate from any fitted model so the
# numbers an underwriter quotes (a 1-in-100 loss, a trigger level, an AAL)
# come with their method in the basis: ensemble agreement across members,
# empirical and Gumbel return periods, a parametric trigger at a loss
# quantile, the AAL of an event set and seasonal anomalies. Follows
# packages/scelo-py/src/scelo/climate.py.

.SC_REANALYSIS_RE <- "(era5|merra[-_]?2|jra[-_]?3?q?|ncep|cfsr|nora)"

#' Reanalysis ensemble summary
#'
#' Summarises, date by date, how several reanalysis datasets agree on one
#' weather variable: their mean, spread and range.
#'
#' A reanalysis is a reconstruction of past weather on a grid, made by
#' running a weather model over the historical observations. Different
#' centres produce different ones and they never agree exactly, so they are
#' read together as an ensemble: each dataset is one member, the mean across
#' members is the best estimate for the date, and the spread says how far to
#' trust it. This function finds the member columns, and for every row gives
#' the mean, the standard deviation, the lowest and the highest member.
#'
#' Member columns are found by name: a numeric column is a member when its
#' name mentions a reanalysis, any case: `era5` (ERA5, the fifth reanalysis
#' of the European Centre for Medium-Range Weather Forecasts), `merra2` /
#' `merra-2` (MERRA-2, NASA's Modern-Era Retrospective analysis for Research
#' and Applications, version 2), `jra` / `jra3q` (JRA-3Q, the Japanese
#' Reanalysis for Three Quarters of a Century), `ncep` (the reanalysis of the
#' US National Centers for Environmental Prediction), `cfsr` (Climate
#' Forecast System Reanalysis) or `nora` (the Norwegian Reanalysis).
#'
#' @param df A data frame with one row per date and one numeric column per
#'   reanalysis member, for example `t2m_era5`, `t2m_merra2`, `t2m_jra3q`.
#' @param variable Start of the column names of the variable wanted, any
#'   case. In the bundled sample `"t2m"` is the air temperature 2 metres
#'   above the ground and `"pr"` is precipitation. `NULL` uses every column
#'   that names a reanalysis, which mixes variables when the frame holds more
#'   than one. Ignored when `members` is given.
#' @param members The member columns by name, for columns whose names do not
#'   mention a reanalysis. `NULL`: they are found as described above.
#' @param date Column holding the date of each row. `NULL`: it is looked up
#'   by name (`date`, `as_at`, `valuation_date`, `effective_date`,
#'   `start_date`, `issue_date`); when there is none the result simply has no
#'   date column.
#' @return A `scelo_table` with one row per input row: the date column (when
#'   there is one), `mean` (mean across members), `spread` (sample standard
#'   deviation across members), `min` and `max` (lowest and highest member).
#'   The basis lists the member columns used. The note gives the median
#'   coefficient of variation (CV, spread divided by the absolute mean) and
#'   reads it: the reanalyses agree closely (below 0.05), broadly agree, or
#'   disagree materially (above 0.2).
#' @examples
#' sc_ensemble(sc_sample("climate"), "t2m")
#' @export
sc_ensemble <- function(df, variable = NULL, members = NULL, date = NULL) {
  .sc_tool("sc_ensemble", list(df = df, variable = variable, members = members, date = date), df, {
    d <- sc_infer(df, "date", date, required = FALSE)
    if (is.null(members)) {
      cands <- .sc_numeric_columns(df)
      cands <- cands[grepl(.SC_REANALYSIS_RE, cands, ignore.case = TRUE)]
      if (!is.null(variable)) cands <- cands[startsWith(tolower(cands), tolower(variable))]
      if (!length(cands)) stop("no reanalysis member columns found (era5 / merra2 / jra3q …); pass members = c(…)", call. = FALSE)
      members <- cands
    }
    members <- as.character(members)
    M <- do.call(cbind, lapply(df[members], .sc_num_or_na))
    if (is.null(dim(M))) M <- matrix(M, ncol = length(members))
    k <- rowSums(!is.na(M))
    mean <- rowMeans(M, na.rm = TRUE)
    mean[k == 0] <- NA_real_
    spread <- sqrt(rowSums((M - mean)^2, na.rm = TRUE) / (k - 1))
    spread[k < 2] <- NA_real_
    mn <- do.call(pmin, c(lapply(seq_len(ncol(M)), function(j) M[, j]), list(na.rm = TRUE)))
    mx <- do.call(pmax, c(lapply(seq_len(ncol(M)), function(j) M[, j]), list(na.rm = TRUE)))
    mn[k == 0] <- NA_real_
    mx[k == 0] <- NA_real_
    out <- data.frame(mean = mean, spread = spread, min = mn, max = mx)
    if (!is.null(d)) out <- cbind(stats::setNames(data.frame(df[[d]], stringsAsFactors = FALSE), d), out)
    cv <- spread / abs(mean)
    cv[!is.na(mean) & mean == 0] <- NA_real_
    agree <- stats::median(cv, na.rm = TRUE)
    sc_table(out, title = sprintf("Ensemble · %d members", length(members)), basis = paste(members, collapse = ", "), stage = "hard", notes = c(
      sprintf("Median member CV %.3f: the reanalyses %s on this variable.", agree, if (is.na(agree)) "cannot be compared" else if (agree < 0.05) "agree closely" else if (agree > 0.2) "disagree materially" else "broadly agree")
    ))
  })
}

# np.interp: linear interpolation on increasing xp, clamped outside the range.
.sc_interp <- function(xout, xp, yp) {
  if (length(xp) < 2) return(rep(yp[1], length(xout)))
  stats::approx(xp, yp, xout = xout, rule = 2, ties = "ordered")$y
}

#' Return-period losses
#'
#' Estimates the loss that is exceeded on average once every T years, for a
#' list of return periods T, from a history of losses.
#'
#' A return period of 100 years (a "1-in-100" loss) is the loss level that
#' has a 1 in 100 chance of being exceeded in any one year. Two estimates
#' are given for each period:
#'
#' * `empirical`: read off the data. The losses are sorted largest first and
#'   the k-th largest is given the return period (T + 1) / k, where T is the
#'   number of years of record (the Weibull plotting position). Periods in
#'   between are interpolated on the logarithm of the return period. Periods
#'   longer than the record supports, T + 1 years, are left blank rather
#'   than extrapolated.
#' * `gumbel`: read off a fitted curve, so it can go beyond the record. A
#'   Gumbel distribution (the standard distribution for the largest value in
#'   a year) is fitted to the losses by the method of moments and read at
#'   the probability 1 - 1/T. It is filled in only when the losses are one
#'   per year, because the fit assumes annual maxima.
#'
#' @param losses Either one loss per year (each year's largest loss, or its
#'   total), or, together with `years`, an event set: every event loss in a
#'   record of `years` years, with any number of events in a year. Missing
#'   values are dropped.
#' @param years Length of the record in years when `losses` is an event set.
#'   `NULL`: the losses are taken as one per year and the record length is
#'   the number of losses.
#' @param periods The return periods, in years, to tabulate.
#' @return A `scelo_table` with one row per return period: `return_period`
#'   (years), `empirical` (blank beyond the record) and `gumbel` (blank when
#'   `years` is given). The basis says how many values over how many years
#'   were used; the note restates the two methods.
#' @examples
#' set.seed(1)
#' sc_return_period(100 - 30 * log(-log(runif(40))))
#' @export
sc_return_period <- function(losses, years = NULL, periods = c(2, 5, 10, 25, 50, 100, 200, 250, 500)) {
  .sc_tool("sc_return_period", list(losses = losses, years = years, periods = periods), NULL, {
    x <- as.numeric(losses)
    x <- sort(x[!is.na(x)], decreasing = TRUE)
    n <- length(x)
    T <- if (!is.null(years) && years != 0) as.numeric(years) else n
    rp_emp <- (T + 1) / seq_len(n)
    # Gumbel by moments
    m <- mean(x)
    s <- stats::sd(x)
    beta <- s * sqrt(6) / pi
    mu <- m - 0.5772156649 * beta
    emp <- vapply(periods, function(p) if (p <= max(rp_emp)) .sc_interp(log(p), log(rev(rp_emp)), rev(x)) else NA_real_, numeric(1))
    gum <- if (is.null(years)) mu - beta * log(-log(1 - 1 / periods)) else rep(NA_real_, length(periods))
    out <- data.frame(return_period = periods, empirical = emp, gumbel = gum)
    sc_table(out, title = "Return periods", basis = sprintf("%d values over %s years", n, sprintf("%g", T)), stage = "hard", notes = c(
      "Empirical: Weibull plotting position (T+1)/rank with log-linear interpolation, blank beyond the record; Gumbel: method-of-moments fit to annual maxima (only when losses are one-per-year)."
    ))
  })
}

#' Parametric trigger
#'
#' Sets the trigger and the payout cap of a parametric cover from a loss
#' history, and says how often it would have paid.
#'
#' A parametric cover pays when a measured quantity passes an agreed level
#' (the trigger), not on a loss adjuster's assessment, and it stops paying
#' at a cap. This is the design Scelo IDE's climate tools use:
#'
#' * the trigger is the `p`-quantile of `losses`: with the default
#'   `p = 0.9`, the level that only the worst 10\% of the losses reach;
#' * the cap, the most the cover pays, is `cap_multiple` times the trigger;
#' * the attachment probability is the share of the losses at or above the
#'   trigger, that is, how often the cover would have paid on this history.
#'
#' The quantile is taken from the data without interpolation: the losses are
#' sorted in increasing order and the one at position floor(p * n), counting
#' from 0, is the trigger (the largest loss when `p` is 1).
#'
#' @param losses The loss history, or the index values the cover is written
#'   on: one value per event or per year. Missing values are dropped.
#' @param p Quantile, between 0 and 1, at which the cover starts to pay.
#'   Higher means a rarer, more remote trigger.
#' @param cap_multiple The payout cap as a multiple of the trigger.
#' @return A list: `trigger` (the loss level at which the cover starts to
#'   pay), `cap` (`cap_multiple` times the trigger) and
#'   `attachment_probability` (share of the losses at or above the trigger).
#' @examples
#' sc_parametric_trigger(1:100)
#' @export
sc_parametric_trigger <- function(losses, p = 0.9, cap_multiple = 4) {
  x <- as.numeric(losses)
  x <- sort(x[!is.na(x)])
  n <- length(x)
  if (!n) stop("no losses", call. = FALSE)
  trig <- x[min(floor(p * n), n - 1) + 1]
  list(trigger = trig, cap = cap_multiple * trig, attachment_probability = mean(x >= trig))
}

#' Average annual loss
#'
#' Works out the average annual loss (AAL): the loss to expect in an average
#' year.
#'
#' There are two ways to get it, depending on what you hold:
#'
#' * an event set with frequencies (a catastrophe model's event loss table):
#'   multiply each event's loss by its annual frequency, the number of times
#'   a year the event is expected to happen, and add the products up over
#'   all the events. An event expected once in 10 years (frequency 0.1) that
#'   would cost 1,000,000 contributes 100,000 a year.
#' * a loss history: add up the losses and divide by the number of years the
#'   record covers.
#'
#' @param event_losses One loss per event. Missing values are dropped; with
#'   `frequencies`, an event whose loss or frequency is missing is left out
#'   as a pair.
#' @param frequencies The annual frequency of each event, in the same order
#'   and of the same length as `event_losses`: 0.01 for a 1-in-100-year
#'   event, 2 for one expected twice a year. Give this for an event set;
#'   `NULL` for a history.
#' @param years The number of years the losses were observed over. Give this
#'   for a history; it is not used when `frequencies` is given.
#' @return A number: the average annual loss, in the units of the losses.
#' @examples
#' sc_aal(c(10, 20, 30), years = 3)
#' sc_aal(c(1e6, 5e6), frequencies = c(0.1, 0.01))
#' @export
sc_aal <- function(event_losses, frequencies = NULL, years = NULL) {
  L <- as.numeric(event_losses)
  if (!is.null(frequencies)) {
    f <- as.numeric(frequencies)
    if (length(f) != length(L)) stop(sprintf("frequencies must have one value per event loss (%d), got %d", length(L), length(f)), call. = FALSE)
    ok <- !(is.na(L) | is.na(f))   # an event with no loss or no frequency is left out, as a pair
    return(sum(f[ok] * L[ok]))
  }
  L <- L[!is.na(L)]
  if (is.null(years)) stop("give frequencies per event or the number of years of record", call. = FALSE)
  sum(L) / years
}

.sc_season_key <- function(dates, by) {
  d <- if (inherits(dates, "Date")) dates else if (inherits(dates, "POSIXt")) as.Date(dates) else as.Date(as.character(dates))
  if (anyNA(d)) stop("dates must be Date / POSIXt values or ISO date strings", call. = FALSE)
  if (by == "month") as.integer(format(d, "%m")) else as.POSIXlt(d)$yday + 1L
}

#' Anomaly versus a seasonal baseline
#'
#' Subtracts the seasonal normal from a dated series, leaving how unusual
#' each value is for its time of year.
#'
#' The seasonal normal (the climatology) is the mean of the baseline for
#' each calendar month, or for each day of the year. The anomaly of a value
#' is the value minus the normal of its own month or day: positive means
#' above normal for the season, negative below.
#'
#' @param series The values, in one of three forms: a numeric vector with
#'   the dates as its names; a numeric vector with the dates passed in
#'   `dates`; or a data frame with a date column (found by name: `date`,
#'   `as_at`, `valuation_date`, ...) and a numeric column (the first numeric
#'   column is used). Dates are `Date` / `POSIXt` values or ISO strings such
#'   as `"2024-01-31"`.
#' @param dates Dates of `series` when it is a vector without names.
#' @param baseline The reference period the normal is computed from, in the
#'   same forms as `series` (for example 1991 to 2020). `NULL`: the normal
#'   comes from `series` itself.
#' @param baseline_dates Dates of `baseline` when it is a vector without
#'   names.
#' @param by The season used for the normal: `"month"` takes one mean per
#'   calendar month; any other value (write `"day"`) takes one mean per day
#'   of the year, 1 to 366.
#' @return A numeric vector named by date: each value minus the normal for
#'   its month or day. A value whose month or day does not occur in the
#'   baseline is `NA`.
#' @examples
#' cl <- sc_sample("climate")
#' head(sc_anomaly(stats::setNames(cl$t2m_era5, cl$date)))
#' @export
sc_anomaly <- function(series, dates = NULL, baseline = NULL, baseline_dates = NULL, by = "month") {
  unpack <- function(v, dts) {
    if (is.data.frame(v)) {
      dc <- sc_infer(v, "date", NULL)
      vc <- setdiff(.sc_numeric_columns(v), dc)
      if (!length(vc)) stop("the data frame needs one numeric column next to its date column", call. = FALSE)
      return(list(x = as.numeric(v[[vc[1]]]), d = v[[dc]]))
    }
    d <- dts %||% names(v)
    if (is.null(d)) stop("series needs dates: pass a named vector, a data frame with a date column, or dates = <dates>", call. = FALSE)
    list(x = as.numeric(v), d = d)
  }
  s <- unpack(series, dates)
  b <- if (is.null(baseline)) s else unpack(baseline, baseline_dates)
  key <- .sc_season_key(s$d, by)
  bkey <- .sc_season_key(b$d, by)
  clim <- tapply(b$x, bkey, mean, na.rm = TRUE)
  out <- s$x - as.numeric(clim[as.character(key)])
  names(out) <- as.character(s$d)
  out
}
