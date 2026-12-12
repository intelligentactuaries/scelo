# Small one-liners that round out the toolkit: rate conversions, mx <-> qx,
# life-contingent expected present values, an A/E significance test and the
# cost-of-capital risk margin. Each mirrors the Python function of the same
# name (scelo.finance / scelo.life / scelo.risk).

#' Interest-rate conversions
#'
#' @description
#' Convert an annual interest rate from one way of quoting it to another.
#' Throughout, `i` is the effective annual rate (the growth of 1 over one
#' year).
#'
#' * `sc_nominal(i, m)` gives the nominal rate convertible `m` times a year,
#'   i^(m) = m * ((1 + i)^(1/m) - 1).
#' * `sc_effective(i_m, m)` goes the other way: i = (1 + i^(m) / m)^m - 1.
#' * `sc_force(i)` gives the force of interest (the continuously compounded
#'   rate), delta = log(1 + i).
#' * `sc_from_force(delta)` goes the other way: i = exp(delta) - 1.
#' * `sc_discount_rate(i)` gives the effective rate of discount,
#'   d = i / (1 + i) (interest paid at the start of the year).
#'
#' All rates are decimals (0.05 for 5 %) and vectors are converted element
#' by element.
#' @param i Effective annual interest rate, as a decimal.
#' @param m Number of times a year interest is converted (12 = monthly, the
#'   default; 4 = quarterly; 2 = half-yearly).
#' @param i_m Nominal annual rate convertible `m` times a year, as a
#'   decimal.
#' @param delta Force of interest, as a decimal.
#' @return The converted rate (a number, or a vector the length of the
#'   input).
#' @examples
#' sc_effective(sc_nominal(0.05, 12), 12)
#' @export
sc_nominal <- function(i, m = 12) m * ((1 + i)^(1 / m) - 1)

#' @rdname sc_nominal
#' @export
sc_effective <- function(i_m, m = 12) (1 + i_m / m)^m - 1

#' @rdname sc_nominal
#' @export
sc_force <- function(i) log(1 + i)

#' @rdname sc_nominal
#' @export
sc_from_force <- function(delta) exp(delta) - 1

#' @rdname sc_nominal
#' @export
sc_discount_rate <- function(i) i / (1 + i)

#' Central and initial mortality rates
#'
#' Convert between the two usual mortality rates at an age. The central
#' death rate m_x is deaths divided by the average number alive over the
#' year (what crude deaths / central exposure estimates); the initial rate
#' q_x is the probability that a life alive at the start of the year dies
#' within it (what a life table holds). `sc_mx_to_qx()` turns m_x into q_x
#' and `sc_qx_to_mx()` goes the other way.
#' @param mx,qx The rates to convert, as decimals (a number or a vector).
#' @param assumption How deaths are assumed to fall within the year of age:
#'   * `"uniform"` (the default): deaths spread evenly over the year
#'     (uniform distribution of deaths), q = m / (1 + m / 2) and
#'     m = q / (1 - q / 2).
#'   * `"constant"` (any other value is treated the same way): a constant
#'     force of mortality over the year, q = 1 - exp(-m) and
#'     m = -log(1 - q).
#' @return A numeric vector of the converted rates. `sc_mx_to_qx()` keeps
#'   its result between 0 and 1.
#' @examples
#' sc_mx_to_qx(0.02)
#' sc_qx_to_mx(sc_mx_to_qx(0.02))
#' @export
sc_mx_to_qx <- function(mx, assumption = "uniform") {
  q <- if (assumption == "uniform") mx / (1 + mx / 2) else 1 - exp(-mx)
  pmin(pmax(q, 0), 1)
}

#' @rdname sc_mx_to_qx
#' @export
sc_qx_to_mx <- function(qx, assumption = "uniform") if (assumption == "uniform") qx / (1 - qx / 2) else -log(1 - qx)

#' Expected present value of a life-contingent cash-flow vector
#'
#' @description
#' Computes the expected present value (EPV) of a series of yearly payments
#' that depend on whether a life now aged `x` is alive or dies: each payment
#' is discounted for interest and weighted by the probability that it is
#' made. With v = 1 / (1 + i), tpx the probability of surviving t years from
#' age x and q the mortality rate at age x + t, the EPV is the sum over t =
#' 0, 1, 2, ... of
#'
#' * cf_t * v^t * tpx when payments are made at the start of each year
#'   while the life is alive (`due = TRUE`: an annuity-due);
#' * cf_t * v^(t+1) * (t+1)px when they are made at the end of each year
#'   survived (`due = FALSE`: an annuity in arrears);
#' * cf_t * v^(t+1) * tpx * q when the payment is made at the end of the
#'   year of death (`on_death = TRUE`: an assurance).
#'
#' Any mortality basis [sc_qx()] accepts can be used; the table is closed at
#' its last age (everyone alive then is taken to die in that year).
#' @param cashflows The payments, one per year starting at time 0 (`cf_0`,
#'   `cf_1`, ...). Payments beyond the end of the mortality table are
#'   ignored.
#' @param x The age of the life now; it must be an age in the basis.
#' @param basis,df,... The mortality basis, as for [sc_qx()]: `NULL` for
#'   Scelo's illustrative Makeham table, `"gompertz"`, a list of Makeham
#'   parameters, a named vector of mortality rates by age, or a data frame
#'   (in `basis` or `df`) with an age column and a mortality column; `...`
#'   carries the other [sc_qx()] arguments.
#' @param i The annual effective interest rate, as a decimal (0.04 = 4 %).
#' @param due When `on_death` is `FALSE`: `TRUE` (the default) pays at the
#'   start of each year, `FALSE` at the end.
#' @param on_death `FALSE` (the default) pays while the life survives;
#'   `TRUE` pays at the end of the year of death instead (`due` is then not
#'   used).
#' @return One number, the expected present value.
#' @examples
#' sc_epv(rep(1, 200), 65, i = 0.04)   # an annuity-due of 1 = ä65
#' @export
sc_epv <- function(cashflows, x, basis = NULL, df = NULL, i = 0.04, due = TRUE, on_death = FALSE, ...) {
  q <- sc_qx(basis, df, ...)
  k0 <- match(x, q$ages)
  if (is.na(k0)) stop(sprintf("age %s is not in the basis", x), call. = FALSE)
  qs <- q$qx[k0:length(q$qx)]
  qs[length(qs)] <- 1
  n <- min(length(cashflows), length(qs))
  cf <- as.numeric(cashflows)[seq_len(n)]
  qs <- qs[seq_len(n)]
  tpx <- c(1, cumprod(1 - qs))[seq_len(n)]
  v <- 1 / (1 + i)
  t <- seq_len(n) - 1
  if (on_death) return(sum(cf * v^(t + 1) * tpx * qs))
  if (due) sum(cf * v^t * tpx) else sum(cf * v^(t + 1) * tpx * (1 - qs))
}

#' Is A/E significantly different from 1?
#'
#' Tests whether an actual-to-expected ratio (A/E: the number of deaths or
#' claims observed, divided by the number the basis expected) differs from 1
#' by more than chance would explain. The actual count is treated as
#' Poisson with mean `expected`, giving the statistic
#' z = (A - E) / sqrt(E) and a two-sided p-value from the normal
#' distribution; a small p-value (below 0.05, say) says the experience
#' really differs from the basis. Also gives an approximate 95 % interval
#' for A/E, (A -/+ 1.96 * sqrt(A)) / E.
#' @param actual The observed count (A).
#' @param expected The expected count on the basis (E); must be positive.
#' @return A named list: `ae` (the ratio A/E), `z` (the test statistic),
#'   `p_value` (two-sided), `lower95` and `upper95` (the 95 % interval for
#'   A/E).
#' @examples
#' sc_ae_test(actual = 120, expected = 100)
#' @export
sc_ae_test <- function(actual, expected) {
  if (expected <= 0) stop("expected must be positive", call. = FALSE)
  z <- (actual - expected) / sqrt(expected)
  list(ae = actual / expected, z = z, p_value = 2 * (1 - stats::pnorm(abs(z))),
       lower95 = (actual - 1.96 * sqrt(actual)) / expected, upper95 = (actual + 1.96 * sqrt(actual)) / expected)
}

#' Cost-of-capital risk margin
#'
#' Computes a risk margin by the cost-of-capital method used in Solvency II
#' and similar regimes: the cost of holding the Solvency Capital Requirement
#' (SCR) for every future year of the run-off, discounted to today,
#' RM = CoC * sum over t of SCR_t * v^(t+1), with the SCR projected for
#' years t = 0, 1, 2, ...
#' @param scr The projected SCRs, one per future year starting with the
#'   current year (t = 0).
#' @param rate The discount rate, as a decimal: one flat annual rate (0.04
#'   by default), or a vector of annual zero-coupon rates, the first for a
#'   cash flow one year from now, the second for two years, and so on (one
#'   per element of `scr`).
#' @param coc The cost-of-capital rate, as a decimal (0.06 = 6 % by
#'   default, the rate Solvency II was introduced with).
#' @return One number, the risk margin.
#' @examples
#' sc_risk_margin(c(100, 80, 60, 40, 20))
#' @export
sc_risk_margin <- function(scr, rate = 0.04, coc = 0.06) {
  s <- as.numeric(scr)
  t <- seq_along(s)
  z <- if (length(rate) == 1) rep(rate, length(s)) else as.numeric(rate)[seq_along(s)]
  coc * sum(s * (1 + z)^(-t))
}
