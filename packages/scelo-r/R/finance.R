# Finance: discount curves, present values, yield-curve models.
#
# sc_discount_curve() is the IDE's discount-curve table (linear interpolation
# between quoted tenors, flat extrapolation); sc_smith_wilson() is the EIOPA
# extrapolation to the UFR it points at; sc_nelson_siegel() / sc_nss() fit
# the parametric curves; sc_hull_white() simulates short-rate paths. The
# scalar helpers (sc_pv, sc_npv, sc_irr, sc_annuity_certain, sc_duration ...)
# are the Exam-FM toolkit in vectorised form. The one-line rate conversions
# of scelo.finance (sc_nominal, sc_effective, sc_force, sc_from_force,
# sc_discount_rate) live in extras.R with the other cross-module one-liners.
#
# A curve is given in one of four shapes: a flat rate (0.04), a named numeric
# vector of zero rates by tenor (c(`1` = 0.03, `5` = 0.04)), a list of
# c(tenor, rate) pairs (or a two-column matrix), or a data frame with tenor
# and rate columns (inferred by alias); percent quotes (max > 1) in the last
# two shapes are divided by 100, exactly as the Python package does.

# ── scalar time-value helpers ──────────────────────────────────────────────

#' Discount factor
#'
#' Computes the discount factor v^t = (1+i)^(−t): the value today of 1 paid
#' in `t` years at effective annual rate `i`.
#' @param i Effective annual interest rate as a decimal (0.05 = 5 %).
#' @param t Time in years; a vector gives one factor per time.
#' @return The discount factor(s), one per `t`.
#' @examples
#' sc_v(0.05, 1:3)
#' @export
sc_v <- function(i, t = 1) (1 + i)^-as.numeric(t)

#' Present value and net present value
#'
#' `sc_pv()` discounts a stream of cash flows to today and adds them up: the
#' present value (PV), at a flat rate or on a curve,
#' PV = Σ CF_t · (1 + z_t)^(−t), where z_t is the zero rate for time t.
#' `sc_npv()` computes the net present value (NPV) of yearly cash flows at a
#' flat rate with the first one falling today (time 0, typically the
#' outlay); note that Excel's `NPV` puts the first one at time 1, which is
#' `t0 = FALSE` here.
#' @param cashflows The cash flows, in time order (outlays negative).
#' @param rate For `sc_pv()`: a flat annual rate (`0.04`), or a curve of zero rates (spot rates,
#'   annual-compound) by tenor in years, in any of these shapes: a named
#'   numeric vector of rates by tenor (``c(`1` = 0.03, `5` = 0.04)``); a list
#'   of `c(tenor, rate)` pairs or a two-column matrix; or a data frame with a
#'   tenor column (named like `tenor`, `maturity`, `term`, `years`) and a
#'   rate column (named like `rate`, `zero_rate`, `spot`, `yield`). Rates are
#'   decimals (0.04 = 4 %). In a list of pairs, a matrix or a data frame,
#'   rates are read as percentages and divided by 100 when any of them is
#'   above 1; a flat rate or a named vector is taken as given. Between quoted
#'   tenors the rate is interpolated linearly; before the first and after the
#'   last it is held flat.
#'   For `sc_npv()`: the effective rate per period as a decimal.
#' @param times For `sc_pv()`: the payment time of each cash flow, in years.
#'   Left `NULL`, the cash flows fall at times 1, 2, 3, ... (the first one a
#'   year from now).
#' @param t0 For `sc_npv()`: `TRUE` (the default) when the first cash flow is
#'   at time 0; `FALSE` when it is at time 1, one period from now.
#' @return A number: the present value.
#' @examples
#' sc_pv(rep(100, 5), 0.05)
#' sc_npv(0.1, c(-100, 60, 60))
#' @export
sc_pv <- function(cashflows, rate, times = NULL) {
  cf <- as.numeric(cashflows)
  t <- if (is.null(times)) seq_along(cf) else as.numeric(times)
  sum(cf * sc_zero_to_df(.sc_zero_at(rate, t), t))
}

#' @rdname sc_pv
#' @export
sc_npv <- function(rate, cashflows, t0 = TRUE) {
  cf <- as.numeric(cashflows)
  t <- seq_along(cf) - if (t0) 1 else 0
  sum(cf * (1 + rate)^-t)
}

#' Internal rate of return
#'
#' Finds the internal rate of return (IRR): the rate at which the net present
#' value (NPV) of the cash flows is zero. Solved by bisection between `lo`
#' and `hi`, with the first cash flow at time 0 as in [sc_npv()]; it stops
#' with an error when the NPV has the same sign at `lo` and at `hi`, so no
#' root is bracketed.
#' @param cashflows The cash flows, one per period starting at time 0
#'   (outlays negative). They must change sign at least once.
#' @param lo,hi Lower and upper ends of the search bracket (−99 % and
#'   1000 % by default).
#' @param tol Stop when the NPV, or the width of the bracket, is below this.
#' @return The rate per period as a decimal.
#' @examples
#' sc_irr(c(-100, 60, 60))
#' @export
sc_irr <- function(cashflows, lo = -0.99, hi = 10, tol = 1e-10) {
  f_lo <- sc_npv(lo, cashflows)
  f_hi <- sc_npv(hi, cashflows)
  if (f_lo * f_hi > 0) stop("IRR not bracketed: NPV has the same sign at both ends", call. = FALSE)
  for (k in seq_len(200)) {
    mid <- (lo + hi) / 2
    f_mid <- sc_npv(mid, cashflows)
    if (abs(f_mid) < tol || (hi - lo) < tol) return(mid)
    if (f_lo * f_mid < 0) {
      hi <- mid
      f_hi <- f_mid
    } else {
      lo <- mid
      f_lo <- f_mid
    }
  }
  (lo + hi) / 2
}

#' Annuities-certain and accumulations
#'
#' `sc_annuity_certain()` computes the present value of an annuity-certain:
#' 1 a year for `n` years, paid whether or not anyone survives. Level
#' annuity: a^(m)_n = (1 − v^n) / i^(m) when paid in arrears (an immediate
#' annuity) and ä^(m)_n = (1 − v^n) / d^(m) when paid in advance (an
#' annuity-due), where v = 1 / (1 + i). With `increasing = TRUE` the payments
#' are 1, 2, ..., n, one a year: (Ia)_n or (Iä)_n. `sc_accumulation()`
#' computes the accumulated value at time `n` of 1 paid every year for `n`
#' years, s_n (in arrears) or s̈_n (in advance): the annuity-certain carried
#' forward with interest, s_n = a_n · (1 + i)^n.
#' @param n Term in years (may be a vector).
#' @param i Effective annual interest rate as a decimal. At `i = 0` the
#'   result is the plain sum of the payments.
#' @param due `FALSE` (the default): payments at the end of each period
#'   (immediate annuity). `TRUE`: payments at the start of each period
#'   (annuity-due).
#' @param m Payments per year, each of 1/m (12 = monthly). Not used when
#'   `increasing = TRUE`, which is always yearly.
#' @param increasing `TRUE` for the increasing annuity paying 1, 2, ..., n.
#' @return The annuity (or accumulation) factor, one per `n`: multiply by the
#'   yearly amount for a value.
#' @examples
#' sc_annuity_certain(10, 0.05)
#' sc_annuity_certain(10, 0.05, due = TRUE)
#' sc_annuity_certain(10, 0.05, increasing = TRUE)
#' sc_accumulation(10, 0.05)
#' @export
sc_annuity_certain <- function(n, i, due = FALSE, m = 1, increasing = FALSE) {
  if (i == 0) return(if (increasing) n * (n + 1) / 2 else as.numeric(n))
  vv <- 1 / (1 + i)
  if (increasing) {
    a_due <- (1 - vv^n) / (i / (1 + i))
    ia <- (a_due - n * vv^n) / i  # (Ia)_n immediate
    return(if (due) ia * (1 + i) else ia)
  }
  i_m <- m * ((1 + i)^(1 / m) - 1)
  d_m <- m * (1 - vv^(1 / m))
  (1 - vv^n) / (if (due) d_m else i_m)
}

#' @rdname sc_annuity_certain
#' @export
sc_accumulation <- function(n, i, due = FALSE) sc_annuity_certain(n, i, due) * (1 + i)^n

#' Duration and convexity
#'
#' `sc_duration()` computes the duration of a stream of cash flows at a flat
#' rate: the average time to payment, weighted by present value. Macaulay
#' duration = Σ t·CF_t·v^t / Σ CF_t·v^t, in years; modified duration =
#' Macaulay / (1 + rate), the proportionate fall in present value for a small
#' rise in the rate. `sc_convexity()` computes the convexity,
#' Σ t(t+1)·CF_t·v^(t+2) / P where P is the present value: how fast the
#' duration changes as the rate moves. With modified duration D, a rate
#' change Δ moves P by about −D·Δ + ½·convexity·Δ².
#' @param cashflows The cash flows, in time order.
#' @param rate Effective annual rate as a decimal.
#' @param times Payment time of each cash flow in years (default 1, 2, 3, ...).
#' @param modified `FALSE` (the default) returns the Macaulay duration;
#'   `TRUE` the modified duration.
#' @return A number: the duration in years, or the convexity in years
#'   squared.
#' @examples
#' sc_duration(c(rep(5, 9), 105), 0.05)
#' sc_convexity(c(rep(5, 9), 105), 0.05)
#' @export
sc_duration <- function(cashflows, rate, times = NULL, modified = FALSE) {
  cf <- as.numeric(cashflows)
  t <- if (is.null(times)) seq_along(cf) else as.numeric(times)
  disc <- (1 + rate)^-t
  p <- sum(cf * disc)
  mac <- sum(t * cf * disc) / p
  if (modified) mac / (1 + rate) else mac
}

#' @rdname sc_duration
#' @export
sc_convexity <- function(cashflows, rate, times = NULL) {
  cf <- as.numeric(cashflows)
  t <- if (is.null(times)) seq_along(cf) else as.numeric(times)
  p <- sum(cf * (1 + rate)^-t)
  sum(t * (t + 1) * cf * (1 + rate)^-(t + 2)) / p
}

#' Bond price and yield
#'
#' `sc_bond_price()` prices a fixed-coupon bond at a given yield: the present
#' value of its coupons and its redemption amount, C·a_N + R·v^N at the rate
#' j = `yield` / m per coupon period, where C = face × coupon / m is one
#' coupon, N = n × m the number of coupons and R the redemption amount. The
#' price is for a coupon date (no accrued interest). `sc_bond_yield()` finds
#' the yield to maturity from a price: the yield at which `sc_bond_price()`
#' returns that price, by bisection between −50 % and 500 % (a yield outside
#' that range comes back as the nearer end of it).
#' @param face Face (nominal) value.
#' @param coupon Annual coupon rate as a decimal of face (0.05 = 5 % a year).
#' @param n Term to maturity in years.
#' @param yield Nominal annual yield to maturity, compounded `m` times a
#'   year, as a decimal.
#' @param m Coupons per year (2 = half-yearly).
#' @param redemption Amount repaid at maturity. Left `NULL`, the face value.
#' @param price The bond's price at a coupon date (no accrued interest), in
#'   the units of `face`.
#' @return A number: the price in the units of `face`, or the nominal annual
#'   yield (compounded `m` times a year) as a decimal.
#' @examples
#' sc_bond_price(100, 0.05, 10, 0.05)
#' sc_bond_yield(95, 100, 0.05, 10)
#' @export
sc_bond_price <- function(face, coupon, n, yield, m = 1, redemption = NULL) {
  C <- face * coupon / m
  j <- yield / m
  N <- n * m
  R <- if (is.null(redemption)) face else redemption
  if (j != 0) C * (1 - (1 + j)^-N) / j + R * (1 + j)^-N else C * N + R
}

#' @rdname sc_bond_price
#' @export
sc_bond_yield <- function(price, face, coupon, n, m = 1, redemption = NULL) {
  lo <- -0.5
  hi <- 5
  for (k in seq_len(200)) {
    mid <- (lo + hi) / 2
    if (sc_bond_price(face, coupon, n, mid, m, redemption) > price) lo <- mid else hi <- mid
  }
  (lo + hi) / 2
}

# ── curves ──────────────────────────────────────────────────────────────────

.SC_CURVE_SHAPES <- "curve must be a flat rate, a named vector of rates by tenor, a list of c(tenor, rate) pairs or a data frame with tenor and rate columns"

.sc_is_flat_rate <- function(curve) is.numeric(curve) && length(curve) == 1 && is.null(names(curve))

# Quoted points of a curve: list(t = tenors (sorted), r = rates, label).
.sc_curve_points <- function(curve = NULL, df = NULL) {
  if (is.null(curve) && is.null(df)) return(list(t = 1, r = 0.04, label = "flat 4 %"))
  if (.sc_is_flat_rate(curve)) return(list(t = 1, r = as.numeric(curve), label = sprintf("flat %s %%", .sc_gnum(curve * 100))))
  if (is.numeric(curve) && !is.null(names(curve))) {
    t <- suppressWarnings(as.numeric(names(curve)))
    if (anyNA(t)) stop("the names of a curve vector must be numeric tenors", call. = FALSE)
    o <- order(t)
    return(list(t = t[o], r = as.numeric(curve)[o], label = sprintf("%d quoted tenors", length(t))))
  }
  if (is.data.frame(curve) || !is.null(df)) {
    d <- if (is.data.frame(curve)) curve else df
    tc <- sc_infer(d, "tenor")
    rc <- sc_infer(d, "rate", exclude = tc)
    t <- .sc_as_num(d[[tc]])
    r <- .sc_as_num(d[[rc]])
    ok <- !is.na(t) & !is.na(r)
    if (!any(ok)) stop(sprintf("no numeric (tenor, rate) pairs in `%s` / `%s`", tc, rc), call. = FALSE)
    g <- tapply(r[ok], t[ok], mean)
    rr <- as.numeric(g)
    if (max(rr) > 1) rr <- rr / 100
    return(list(t = as.numeric(names(g)), r = rr, label = sprintf("`%s` by `%s`", rc, tc)))
  }
  if (is.numeric(curve)) stop(.SC_CURVE_SHAPES, call. = FALSE)
  pts <- if (is.matrix(curve)) curve else if (is.list(curve)) do.call(rbind, lapply(curve, function(p) as.numeric(p)[1:2])) else NULL
  if (is.null(pts) || !is.numeric(pts) || ncol(pts) != 2 || anyNA(pts)) stop(.SC_CURVE_SHAPES, call. = FALSE)
  o <- order(pts[, 1])
  t <- pts[o, 1]
  r <- pts[o, 2]
  if (max(r) > 1) r <- r / 100
  list(t = t, r = r, label = sprintf("%d quoted tenors", length(t)))
}

# Zero rate at times t: linear between quoted tenors, flat beyond.
.sc_zero_at <- function(curve, t) {
  pts <- .sc_curve_points(curve)
  if (length(pts$t) == 1) return(rep(pts$r[1], length(t)))
  stats::approx(pts$t, pts$r, xout = as.numeric(t), rule = 2, ties = mean)$y
}

#' Zero rates and discount factors
#'
#' `sc_zero_to_df()` converts a zero rate (spot rate, annual-compound) to a
#' discount factor, (1+z)^(−t); `sc_df_to_zero()` converts a discount factor
#' to the zero rate it implies, p^(−1/t) − 1.
#' @param z Zero rate(s) as decimals.
#' @param p Discount factor(s): the value today of 1 paid at time `t`.
#' @param t Tenor(s) in years, one per rate or factor (or one for all).
#' @return A numeric vector: the discount factor(s), or the zero rate(s) as
#'   decimals.
#' @examples
#' sc_zero_to_df(0.05, 1:3)
#' sc_df_to_zero(0.9, 2)
#' @export
sc_zero_to_df <- function(z, t) (1 + as.numeric(z))^-as.numeric(t)

#' @rdname sc_zero_to_df
#' @export
sc_df_to_zero <- function(p, t) as.numeric(p)^(-1 / as.numeric(t)) - 1

#' Discount-curve table
#'
#' Builds a discount-curve table from a flat rate or a few quoted zero rates:
#' one row per whole year with the zero rate, discount factor, forward rate
#' and annuity value. The quoted rates are interpolated linearly to every
#' whole tenor and held flat beyond the last quote ([sc_smith_wilson()]
#' extrapolates to an ultimate forward rate instead). Then
#' v_t = (1 + z_t)^(−t), the one-year forward rate is
#' f(t−1, t) = v_(t−1) / v_t − 1, and a_n = Σ v_t is the value of 1 a year in
#' arrears for n years.
#' @param curve The curve: a flat annual rate (`0.04`), or a curve of zero rates (spot rates,
#'   annual-compound) by tenor in years, in any of these shapes: a named
#'   numeric vector of rates by tenor (``c(`1` = 0.03, `5` = 0.04)``); a list
#'   of `c(tenor, rate)` pairs or a two-column matrix; or a data frame with a
#'   tenor column (named like `tenor`, `maturity`, `term`, `years`) and a
#'   rate column (named like `rate`, `zero_rate`, `spot`, `yield`). Rates are
#'   decimals (0.04 = 4 %). In a list of pairs, a matrix or a data frame,
#'   rates are read as percentages and divided by 100 when any of them is
#'   above 1; a flat rate or a named vector is taken as given. Between quoted
#'   tenors the rate is interpolated linearly; before the first and after the
#'   last it is held flat.
#'   `NULL` (with no `df`) means a flat 4 %.
#' @param df The quotes as a data frame with tenor and rate columns, as an
#'   alternative to passing it as `curve`.
#' @param max_tenor Last tenor of the table, in years. Left `NULL`: 30, or
#'   the last quoted tenor when that is later.
#' @return A `scelo_table` with one row per tenor 1, 2, ..., `max_tenor` and
#'   columns `tenor`, `zero rate` (annual-compound), `discount factor`,
#'   `1y forward` (the rate for the year ending at that tenor) and
#'   `annuity-certain a_n`. The basis line says which quotes were used.
#' @examples
#' sc_discount_curve(0.05, max_tenor = 10)
#' sc_discount_curve(c(`1` = 0.03, `5` = 0.04, `10` = 0.05), max_tenor = 12)
#' sc_discount_curve(data.frame(tenor = c(1, 2), rate = c(3, 4)), max_tenor = 2)
#' @export
sc_discount_curve <- function(curve = NULL, df = NULL, max_tenor = NULL) {
  .sc_tool("sc_discount_curve", Filter(Negate(is.null), list(curve = curve, max_tenor = max_tenor)), if (is.data.frame(curve)) curve else df, {
    pts <- .sc_curve_points(curve, df)
    t <- pts$t
    r <- pts$r
    notes <- character()
    if (length(t) == 1 && (is.null(curve) || .sc_is_flat_rate(curve))) notes <- sprintf("Flat %s %% curve: every tenor discounts at the same rate.", .sc_gnum(r[1] * 100))
    mt <- if (isTRUE(max_tenor > 0)) as.integer(max_tenor) else as.integer(max(30, max(round(t))))
    tenors <- seq_len(mt)
    z <- if (length(t) == 1) rep(r[1], mt) else stats::approx(t, r, xout = as.numeric(tenors), rule = 2, ties = mean)$y
    dfs <- (1 + z)^-tenors
    prev <- c(1, dfs[-mt])
    fwd <- prev / dfs - 1
    ann <- cumsum(dfs)
    out <- data.frame(tenor = tenors, `zero rate` = z, `discount factor` = dfs, `1y forward` = fwd, `annuity-certain a_n` = ann, check.names = FALSE)
    notes <- c(notes, "Zero rates are annual-compound; linear interpolation between quoted tenors and flat extrapolation beyond the last one (use sc_smith_wilson for a UFR extrapolation). v_t = (1+z_t)^−t; f(t−1,t) = v_{t−1}/v_t − 1; a_n = Σ v_t.")
    sc_table(out, title = sprintf("Discount curve · %s · to %dy", pts$label, mt), basis = pts$label, notes = notes, stage = "hard")
  })
}

#' Forward rates from zero rates
#'
#' Derives the forward rates implied by a set of zero rates: the rate for
#' each period between two consecutive tenors. With discount factors
#' P_t = (1 + z_t)^(−t), the forward rate from the previous tenor s to t is
#' (P_s / P_t)^(1/(t−s)) − 1, annual-compound. The first one runs from time
#' 0, so it equals the first zero rate.
#' @param zeros Zero rates (spot rates, annual-compound) as decimals, in
#'   tenor order.
#' @param tenors The tenor of each rate, in years. Left `NULL`: 1, 2, 3, ...
#' @return A named numeric vector (names: tenors): the forward rate for the
#'   period ending at that tenor.
#' @examples
#' sc_forward_rates(c(0.03, 0.035, 0.04))
#' @export
sc_forward_rates <- function(zeros, tenors = NULL) {
  z <- as.numeric(zeros)
  t <- if (is.null(tenors)) as.numeric(seq_along(z)) else as.numeric(tenors)
  p <- (1 + z)^-t
  prev <- c(1, p[-length(p)])
  tprev <- c(0, t[-length(t)])
  stats::setNames((prev / p)^(1 / (t - tprev)) - 1, t)
}

#' Zero rates bootstrapped from par rates
#'
#' Bootstraps zero rates from par rates: turns the coupon rates of bonds
#' priced at par (or swap rates) into spot rates, one maturity at a time. A
#' par rate c_k is the annual coupon at which a k-year bond is worth its face
#' value, so 1 = c_k · (P_1 + ... + P_k) + P_k; solving year by year gives
#' the discount factors P_k, and the zero rate is P_k^(−1/k) − 1.
#' @param par Par rates as decimals for maturities 1, 2, ..., n years, annual
#'   coupons, in that order. Every yearly maturity must be present:
#'   interpolate missing ones first.
#' @param tenors The maturities, which must be 1, 2, ..., n (the default).
#' @return A named numeric vector of annual-compound zero rates (names:
#'   tenors).
#' @examples
#' sc_bootstrap_par(c(0.03, 0.035, 0.04))
#' @export
sc_bootstrap_par <- function(par, tenors = NULL) {
  c_ <- as.numeric(par)
  t <- if (is.null(tenors)) seq_along(c_) else as.integer(tenors)
  dfs <- numeric(length(c_))
  for (k in seq_along(c_)) dfs[k] <- (1 - c_[k] * sum(dfs[seq_len(k - 1)])) / (1 + c_[k])
  stats::setNames(dfs^(-1 / t) - 1, t)
}

# ── Smith–Wilson (EIOPA) ──────────────────────────────────────────────────

.sc_wilson <- function(t, u, alpha, omega) {
  mn <- outer(t, u, pmin)
  mx <- outer(t, u, pmax)
  exp(-omega * outer(t, u, "+")) * (alpha * mn - 0.5 * exp(-alpha * mx) * (exp(alpha * mn) - exp(-alpha * mn)))
}

#' Smith–Wilson extrapolation (EIOPA)
#'
#' Extends a yield curve beyond its last quoted tenor with the Smith-Wilson
#' method, converging to an ultimate forward rate (UFR). This is the method
#' EIOPA (the European Insurance and Occupational Pensions Authority)
#' prescribes for Solvency II risk-free curves. The curve reproduces every
#' observed rate exactly; past the last one its forward rate moves toward the
#' UFR at a speed set by `alpha`. P(t) = e^(−ωt) + Σ ζ_j W(t, u_j), with
#' ω = ln(1 + UFR) and W the Wilson kernel.
#' @param tenors Maturities of the observed rates, in years (whole years when
#'   `zero_input = FALSE`).
#' @param rates The observed rates, annual-compound, as decimals, one per
#'   tenor. They are read as percentages and divided by 100 when any is
#'   above 1.
#' @param ufr Ultimate forward rate, annual-compound, as a decimal (0.042 =
#'   4.2 % by default).
#' @param alpha Convergence speed: the larger it is, the sooner the forward
#'   rate reaches the UFR. EIOPA uses a floor of 0.05.
#' @param max_tenor Last tenor of the table, in years.
#' @param zero_input What `rates` are. `TRUE` (the default): zero-coupon
#'   (spot) rates. `FALSE`: par rates, the coupons of annual-coupon bonds
#'   priced at par (swap rates).
#' @param compounding Reserved. Rates are always annual-compound; the value
#'   has no effect.
#' @return A `scelo_table` with one row per tenor 1, 2, ..., `max_tenor` and
#'   columns `tenor`, `zero rate`, `discount factor` and `1y forward` (the
#'   rate for the year ending at that tenor). The notes give the formula and
#'   the last observed tenor; the attribute `zeta` holds the Smith-Wilson
#'   weights ζ.
#' @examples
#' sc_smith_wilson(c(1, 2, 5, 10, 30), c(0.032, 0.0325, 0.034, 0.035, 0.0344))
#' @export
sc_smith_wilson <- function(tenors, rates, ufr = 0.042, alpha = 0.1, max_tenor = 60, zero_input = TRUE, compounding = "annual") {
  .sc_tool("sc_smith_wilson", list(tenors = tenors, rates = rates, ufr = ufr, alpha = alpha, max_tenor = max_tenor, zero_input = zero_input), NULL, {
    u <- as.numeric(tenors)
    r <- as.numeric(rates)
    if (length(u) != length(r)) stop(sprintf("tenors (%d) and rates (%d) must have the same length", length(u), length(r)), call. = FALSE)
    if (max(r) > 1) r <- r / 100
    omega <- log(1 + ufr)
    if (zero_input) {
      p_obs <- (1 + r)^-u
      C <- diag(length(u))
      cf_times <- u
    } else {  # par (coupon) bonds paying annually
      n <- as.integer(round(max(u)))
      cf_times <- as.numeric(seq_len(n))
      C <- matrix(0, length(u), n)
      for (k in seq_along(u)) {
        m <- as.integer(round(u[k]))
        C[k, seq_len(m)] <- r[k]
        C[k, m] <- C[k, m] + 1
      }
      p_obs <- rep(1, length(u))
    }
    mu <- exp(-omega * cf_times)
    W <- .sc_wilson(cf_times, cf_times, alpha, omega)
    A <- C %*% W %*% t(C)
    zeta <- solve(A, p_obs - as.vector(C %*% mu))
    t <- as.numeric(seq_len(max_tenor))
    p <- exp(-omega * t) + as.vector(.sc_wilson(t, cf_times, alpha, omega) %*% (t(C) %*% zeta))
    z <- p^(-1 / t) - 1
    prev <- c(1, p[-length(p)])
    fwd <- prev / p - 1
    out <- data.frame(tenor = as.integer(t), `zero rate` = z, `discount factor` = p, `1y forward` = fwd, check.names = FALSE)
    tbl <- sc_table(out, title = sprintf("Smith–Wilson · UFR %.2f%% · α %s · to %dy", 100 * ufr, .sc_gnum(alpha), as.integer(max_tenor)),
                    basis = sprintf("%d %s rates · UFR %.2f%% · α %s", length(u), if (zero_input) "zero" else "par", 100 * ufr, .sc_gnum(alpha)), stage = "hard",
                    notes = c("P(t) = e^{−ωt} + Σ ζ_j W(t, u_j) with the Wilson kernel W(t,u) = e^{−ω(t+u)}(α·min(t,u) − ½e^{−α·max(t,u)}(e^{α·min} − e^{−α·min})); fits the observed prices exactly and converges to the UFR forward.",
                              sprintf("Last observed tenor %sy; convergence speed α = %s (EIOPA floor 0.05).", .sc_gnum(max(u)), .sc_gnum(alpha))))
    attr(tbl, "zeta") <- as.vector(zeta)
    tbl
  })
}

# ── Nelson–Siegel / Svensson ─────────────────────────────────────────────

.sc_ns_design <- function(t, lam) {
  x <- t * lam
  f1 <- (1 - exp(-x)) / x
  cbind(1, f1, f1 - exp(-x))
}

.sc_nss_design <- function(t, l1, l2) {
  x1 <- t * l1
  x2 <- t * l2
  f1 <- (1 - exp(-x1)) / x1
  cbind(1, f1, f1 - exp(-x1), (1 - exp(-x2)) / x2 - exp(-x2))
}

.sc_curve_inputs <- function(tenors, rates) {
  t <- as.numeric(tenors)
  r <- as.numeric(rates)
  if (length(t) != length(r)) stop(sprintf("tenors (%d) and rates (%d) must have the same length", length(t), length(r)), call. = FALSE)
  if (max(r) > 1) r <- r / 100
  list(t = t, r = r)
}

#' Nelson–Siegel fit
#'
#' Fits a Nelson-Siegel curve to quoted zero rates: a smooth yield curve
#' described by a level, a slope and a curvature.
#' z(t) = β₀ + β₁(1−e^(−λt))/(λt) + β₂((1−e^(−λt))/(λt) − e^(−λt)).
#' β₀ is the long-term level, β₁ the slope (short rate minus long rate), β₂
#' the hump, and λ sets where the hump sits. For each λ the β are found by
#' least squares; λ itself is searched over 60 values from 0.05 to 2 unless
#' you fix it. Unlike [sc_smith_wilson()], the curve smooths the quotes
#' rather than passing through each one.
#' @param tenors Maturities of the quoted rates, in years.
#' @param rates Quoted zero rates, annual-compound, as decimals, one per
#'   tenor. They are read as percentages and divided by 100 when any is
#'   above 1.
#' @param lam The decay λ. Left `NULL` (or 0), it is found by the grid
#'   search.
#' @param max_tenor Last tenor of the table, in years.
#' @return A `scelo_table` with one row per tenor 1, 2, ..., `max_tenor` and
#'   columns `tenor`, `zero rate` (fitted) and `discount factor`. The notes
#'   give the level, slope, curvature and the root mean squared error (RMSE)
#'   of the fit; the attribute `beta` holds (β₀, β₁, β₂) and `lam` the λ
#'   used.
#' @examples
#' sc_nelson_siegel(c(1, 2, 3, 5, 7, 10, 20, 30), c(2, 2.3, 2.5, 2.8, 3, 3.2, 3.5, 3.6))
#' @export
sc_nelson_siegel <- function(tenors, rates, lam = NULL, max_tenor = 60) {
  .sc_tool("sc_nelson_siegel", Filter(Negate(is.null), list(tenors = tenors, rates = rates, lam = lam, max_tenor = max_tenor)), NULL, {
    inp <- .sc_curve_inputs(tenors, rates)
    t <- inp$t
    r <- inp$r
    grid <- if (!is.null(lam) && lam != 0) lam else seq(0.05, 2.0, length.out = 60)
    best <- NULL
    for (L in grid) {
      X <- .sc_ns_design(t, L)
      beta <- .sc_lstsq(X, r)
      sse <- sum((as.vector(X %*% beta) - r)^2)
      if (is.null(best) || sse < best$sse) best <- list(sse = sse, L = L, beta = beta)
    }
    tt <- as.numeric(seq_len(max_tenor))
    z <- as.vector(.sc_ns_design(tt, best$L) %*% best$beta)
    out <- data.frame(tenor = as.integer(tt), `zero rate` = z, `discount factor` = (1 + z)^-tt, check.names = FALSE)
    b <- best$beta
    tbl <- sc_table(out, title = sprintf("Nelson–Siegel · λ %.3f", best$L), basis = sprintf("β = (%.4f, %.4f, %.4f) · λ %.3f", b[1], b[2], b[3], best$L), stage = "hard",
                    notes = sprintf("Level β₀ %.4f%%, slope β₁ %.4f%%, curvature β₂ %.4f%%; RMSE %.2e over %d quotes.", 100 * b[1], 100 * b[2], 100 * b[3], sqrt(best$sse / length(t)), length(t)))
    attr(tbl, "beta") <- b
    attr(tbl, "lam") <- best$L
    tbl
  })
}

#' Nelson–Siegel–Svensson fit
#'
#' Fits a Nelson-Siegel-Svensson (NSS) curve to quoted zero rates:
#' Nelson-Siegel with a second hump, for curves one hump cannot follow.
#' z(t) = β₀ + β₁·g(λ₁t) + β₂·(g(λ₁t) − e^(−λ₁t)) + β₃·(g(λ₂t) − e^(−λ₂t)),
#' with g(x) = (1 − e^(−x)) / x. For each pair (λ₁, λ₂) the four β are found
#' by least squares; the pair is searched on a 25 × 25 grid (λ₁ from 0.05 to
#' 1.5, λ₂ from 0.05 to 3) unless you fix either.
#' @inheritParams sc_nelson_siegel
#' @param lam1,lam2 The two decays λ₁ and λ₂. Left `NULL` (or 0), each is
#'   searched. They must differ.
#' @return A `scelo_table` with one row per tenor 1, 2, ..., `max_tenor` and
#'   columns `tenor`, `zero rate` (fitted) and `discount factor`. The note
#'   gives the root mean squared error (RMSE) of the fit; the attribute
#'   `beta` holds (β₀, β₁, β₂, β₃) and `lam` the pair `c(lam1, lam2)`.
#' @examples
#' sc_nss(c(1, 2, 3, 5, 7, 10, 20, 30), c(2, 2.3, 2.5, 2.8, 3, 3.2, 3.5, 3.6))
#' @export
sc_nss <- function(tenors, rates, lam1 = NULL, lam2 = NULL, max_tenor = 60) {
  .sc_tool("sc_nss", Filter(Negate(is.null), list(tenors = tenors, rates = rates, lam1 = lam1, lam2 = lam2, max_tenor = max_tenor)), NULL, {
    inp <- .sc_curve_inputs(tenors, rates)
    t <- inp$t
    r <- inp$r
    g1 <- if (!is.null(lam1) && lam1 != 0) lam1 else seq(0.05, 1.5, length.out = 25)
    g2 <- if (!is.null(lam2) && lam2 != 0) lam2 else seq(0.05, 3.0, length.out = 25)
    best <- NULL
    for (L1 in g1) {
      for (L2 in g2) {
        if (abs(L1 - L2) < 1e-6) next
        X <- .sc_nss_design(t, L1, L2)
        beta <- .sc_lstsq(X, r)
        sse <- sum((as.vector(X %*% beta) - r)^2)
        if (is.null(best) || sse < best$sse) best <- list(sse = sse, L1 = L1, L2 = L2, beta = beta)
      }
    }
    if (is.null(best)) stop("lam1 and lam2 must differ", call. = FALSE)
    tt <- as.numeric(seq_len(max_tenor))
    z <- as.vector(.sc_nss_design(tt, best$L1, best$L2) %*% best$beta)
    out <- data.frame(tenor = as.integer(tt), `zero rate` = z, `discount factor` = (1 + z)^-tt, check.names = FALSE)
    tbl <- sc_table(out, title = sprintf("Nelson–Siegel–Svensson · λ₁ %.3f · λ₂ %.3f", best$L1, best$L2), basis = sprintf("β = (%s)", paste(sprintf("%.4f", best$beta), collapse = ", ")),
                    stage = "hard", notes = sprintf("RMSE %.2e over %d quotes.", sqrt(best$sse / length(t)), length(t)))
    attr(tbl, "beta") <- best$beta
    attr(tbl, "lam") <- c(best$L1, best$L2)
    tbl
  })
}

# ── Hull–White short rate ─────────────────────────────────────────────────

#' Hull–White short-rate paths
#'
#' Simulates paths of the short interest rate under the one-factor Hull-White
#' model (Vasicek when θ is constant). The short rate follows
#' dr = (θ(t) − a·r)dt + σ dW: it is pulled toward the level θ / a at speed
#' `a` and shaken by normal shocks of volatility σ. Paths are stepped by the
#' Euler scheme, `steps_per_year` steps a year (monthly by default).
#' Averaging exp(−∫r dt) over the paths gives the model's price of a
#' zero-coupon bond at each date. Uses R's random number generator: `seed`
#' makes a run reproducible (the session's random state is restored
#' afterwards).
#' @param r0 The short rate today, as a decimal.
#' @param a Mean-reversion speed per year.
#' @param sigma Volatility of the short rate per year (0.01 = 1 percentage
#'   point).
#' @param theta The drift level θ. Left `NULL`: a × r0, so the rate reverts
#'   to `r0`. A number: that θ throughout (the rate reverts to θ / a). A
#'   vector: one θ per year; when there are fewer than `horizon` values the
#'   last one is kept for the remaining years.
#' @param horizon Years to simulate.
#' @param steps_per_year Time steps per year (12 = monthly).
#' @param n_paths Number of simulated paths.
#' @param seed Seed for R's random number generator, so the same call gives
#'   the same paths; `NULL` continues the session's stream.
#' @return A `scelo_table` with one row per time step and columns `t` (time
#'   in years), `mean`, `p5` and `p95` (the mean and the 5th and 95th
#'   percentiles of the short rate across paths) and `mean df` (the mean
#'   discount factor to that time: the Monte Carlo zero-coupon price). The
#'   attribute `paths` holds every simulated rate as a matrix of steps ×
#'   paths.
#' @examples
#' sc_hull_white(0.04, n_paths = 200, horizon = 3, seed = 1)
#' @export
sc_hull_white <- function(r0 = 0.04, a = 0.1, sigma = 0.01, theta = NULL, horizon = 30, steps_per_year = 12, n_paths = 1000, seed = 42) {
  .sc_tool("sc_hull_white", Filter(Negate(is.null), list(r0 = r0, a = a, sigma = sigma, theta = theta, horizon = horizon, steps_per_year = steps_per_year, n_paths = n_paths, seed = seed)), NULL, {
    n <- as.integer(horizon * steps_per_year)
    dt <- 1 / steps_per_year
    th <- if (is.null(theta)) rep(a * r0, n) else if (length(theta) == 1) rep(as.numeric(theta), n) else { th <- rep(as.numeric(theta), each = steps_per_year); if (length(th) >= n) th[seq_len(n)] else c(th, rep(th[length(th)], n - length(th))) }
    rates <- .sc_with_seed(seed, {
      paths <- matrix(0, n, n_paths)
      r <- rep(r0, n_paths)
      for (k in seq_len(n)) {
        r <- r + (th[k] - a * r) * dt + sigma * sqrt(dt) * stats::rnorm(n_paths)
        paths[k, ] <- r
      }
      paths
    })
    integ <- matrix(apply(rates, 2, cumsum), n, n_paths) * dt
    dfs <- exp(-integ)
    out <- data.frame(t = seq_len(n) / steps_per_year, mean = rowMeans(rates),
                      p5 = apply(rates, 1, stats::quantile, probs = 0.05, names = FALSE, type = 7),
                      p95 = apply(rates, 1, stats::quantile, probs = 0.95, names = FALSE, type = 7),
                      `mean df` = rowMeans(dfs), check.names = FALSE)
    tbl <- sc_table(out, title = sprintf("Hull–White short rate · %s paths · %sy", formatC(n_paths, format = "d", big.mark = ","), format(horizon)),
                    basis = sprintf("r0 %.2f%% · a %s · σ %s", 100 * r0, .sc_gnum(a), .sc_gnum(sigma)), stage = "hard",
                    notes = "Euler discretisation of dr = (θ − a·r)dt + σ dW; mean df = E[exp(−∫r)] is the model's zero-coupon price (Monte Carlo).")
    attr(tbl, "paths") <- rates
    tbl
  })
}
