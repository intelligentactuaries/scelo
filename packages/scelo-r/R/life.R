# Life: mortality bases, life tables, commutation functions, factors, premiums.
#
# The table generators follow packages/scelo-core/src/actuarialTables.ts
# line for line (the IDE's "build a life table at 4 %" chat command), so a
# table built here is the table the IDE builds, and the same numbers the
# Python package (scelo.life) produces. Beyond those: Whittaker-Henderson
# graduation, Lee-Carter (SVD, random-walk-with-drift forecast),
# Kaplan-Meier, policy-year exposure, and a port of lifelib's BasicTerm_ME
# monthly projection with Scelo's illustrative assumptions.
#
# A mortality basis is any of:
#   * a data frame with age + qx (or age + lx, or age + deaths + exposure),
#   * a named numeric vector of qx by age,
#   * list(A = , B = , c = ) or the string "makeham" (Scelo's illustrative
#     Gompertz-Makeham, always labelled as illustrative),
#   * a scelo_qx object from sc_qx().
#
# Keyword-only arguments in the Python signatures (after `*`) sit after `...`
# here, so `sc_life_table(df, age = "Age")` reaches sc_qx() instead of being
# partially matched to `ages`.

#' Scelo's illustrative Gompertz-Makeham parameters
#'
#' The Gompertz-Makeham parameters `A = 0.00022, B = 2.7e-6, c = 1.124` that
#' every life function uses when it is given no mortality basis. They are
#' ILLUSTRATIVE, not a published standard table, and every table built on
#' them says so in its notes. The force of mortality at age x is
#' `A + B * c^x` (see [sc_makeham()]).
#' @format A named list with `A`, `B`, `c`.
#' @export
SC_ILLUSTRATIVE_MAKEHAM <- list(A = 0.00022, B = 2.7e-6, c = 1.124)

# ── small formatting helpers (Python f-string equivalents) ────────────────

.sc_pct <- function(i) sprintf("%g %%", round(i * 100, 2))
.sc_comma <- function(x) formatC(x, format = "f", digits = 0, big.mark = ",")
.sc_int_comma <- function(n) formatC(as.numeric(n), format = "f", digits = 0, big.mark = ",")
.sc_g <- function(x) sprintf("%g", x)
# Python's repr() of a float: "0.0", "1.124", "0.0003", "2.7e-06" (scientific below 1e-4).
.sc_repr <- function(x) {
  x <- as.numeric(x)
  if (is.na(x)) return("nan")
  if (x == round(x) && abs(x) < 1e16) return(sprintf("%.1f", x))
  if (abs(x) >= 1e-4 && abs(x) < 1e16) return(format(x, scientific = FALSE, digits = 15))
  as.character(x)
}
.sc_args <- function(...) Filter(Negate(is.null), list(...))

# pandas.to_numeric(errors = "coerce"): numbers stay, numeric strings become numbers, the rest NA.
.sc_to_num <- function(v) {
  if (is.numeric(v)) return(as.numeric(v))
  if (is.logical(v)) return(as.numeric(v))
  if (is.factor(v)) v <- as.character(v)
  suppressWarnings(as.numeric(trimws(as.character(v))))
}

# ── mortality laws ──────────────────────────────────────────────────────────

#' Gompertz-Makeham mortality rates
#'
#' `sc_makeham()` computes Gompertz-Makeham mortality rates qx (the
#' probability of dying within the year at age x) for the ages given.
#' `sc_gompertz()` does the same for the Gompertz law, which is
#' Gompertz-Makeham with no age-independent part (A = 0).
#'
#' The force of mortality is `mu(x) = A + B * c^x`. Integrated over the year
#' of age it gives `qx = 1 - exp(-(A + B * c^x * (c - 1) / ln c) * multiplier)`,
#' kept within 0 and 1. With the default parameters this is Scelo's
#' ILLUSTRATIVE basis ([SC_ILLUSTRATIVE_MAKEHAM]), not a published standard
#' table.
#'
#' @param ages The ages x to compute a rate for, for example `20:110`. Whole
#'   or fractional.
#' @param A The part of the force of mortality that does not depend on age
#'   (accidents and the like). Default 0.00022.
#' @param B The level of the part that grows with age. Default 2.7e-6.
#' @param c The factor by which the age-dependent part grows each year of
#'   age (above 1 for mortality that rises with age; 1 itself is not
#'   allowed). Default 1.124.
#' @param multiplier Scales the integrated force of mortality: 1 leaves the
#'   law as it is, 1.2 makes mortality about 20 % heavier, 0.8 about 20 %
#'   lighter.
#' @return A numeric vector of qx, named by age.
#' @examples
#' sc_makeham(60:65)
#' sc_gompertz(60:65)
#' @export
sc_makeham <- function(ages, A = SC_ILLUSTRATIVE_MAKEHAM$A, B = SC_ILLUSTRATIVE_MAKEHAM$B, c = SC_ILLUSTRATIVE_MAKEHAM$c, multiplier = 1) {
  x <- as.numeric(ages)
  integral <- A + (B * c^x * (c - 1)) / base::log(c)
  q <- 1 - exp(-integral * multiplier)
  stats::setNames(pmin(pmax(q, 0), 1), as.character(x))
}

#' @rdname sc_makeham
#' @export
sc_gompertz <- function(ages, B = SC_ILLUSTRATIVE_MAKEHAM$B, c = SC_ILLUSTRATIVE_MAKEHAM$c) sc_makeham(ages, 0, B, c)

# ── basis → qx by age ───────────────────────────────────────────────────────

.sc_qx_table <- function(ages, qx, label, notes) {
  structure(list(ages = as.integer(ages), qx = as.numeric(qx), label = label, notes = as.character(notes)), class = c("scelo_qx", "list"))
}

# Interpolate linearly across the missing ages between the first and last known age.
.sc_fill_gaps <- function(by_age) {
  ks <- as.integer(names(by_age))
  o <- order(ks)
  ks <- ks[o]
  vals_known <- as.numeric(by_age)[o]
  ages <- seq.int(ks[1], ks[length(ks)])
  vals <- if (length(ks) == 1) vals_known else stats::approx(ks, vals_known, xout = ages)$y
  list(ages = ages, vals = vals, filled = length(ages) - length(ks))
}

.sc_ages_arg <- function(ages) {
  if (is.null(ages)) return(NULL)
  if (is.list(ages)) ages <- unlist(lapply(ages, function(v) if (is.null(v)) NA else v))
  if (!is.numeric(ages) && !all(is.na(ages))) stop("ages must be c(from, to)", call. = FALSE)
  if (length(ages) == 2) return(c(if (is.na(ages[1])) NA_integer_ else as.integer(ages[1]), if (is.na(ages[2])) NA_integer_ else as.integer(ages[2])))
  if (length(ages) > 2) return(c(as.integer(ages[1]), as.integer(ages[length(ages)])))
  stop("ages must be c(from, to)", call. = FALSE)
}

#' Read any mortality basis into an annual (age, qx) table
#'
#' Reads any mortality basis into one table of annual qx (the probability of
#' dying within the year at age x) by age. Every life function calls this
#' first, which is why they all accept the same kinds of basis.
#'
#' What it does with each kind of basis:
#'
#' * nothing at all: Scelo's ILLUSTRATIVE Gompertz-Makeham law for ages 20
#'   to 110. It is not a published standard table, and the notes of every
#'   result built on it say so;
#' * a data frame: the age column is found, then, in this order, a qx column,
#'   an lx column (survivors; `qx = 1 - l(x+1) / l(x)`), or deaths and
#'   exposure columns (crude qx = deaths / exposure, flagged as ungraduated).
#'   Several rows for one age are averaged (qx, lx) or summed (deaths,
#'   exposure);
#' * a named numeric vector: qx named by age;
#' * a list of Makeham parameters: your own Gompertz-Makeham law.
#'
#' Ages missing inside the range are filled by straight-line interpolation,
#' and qx values above 1 are taken to be percentages and divided by 100; the
#' notes record both.
#'
#' @param basis The mortality basis. One of:
#'   * `NULL` or `"makeham"` (also `"illustrative"`, `"gompertz-makeham"`):
#'     the illustrative Gompertz-Makeham law;
#'   * `"gompertz"`: the same law with A = 0;
#'   * a list with any of `A`, `B`, `c`, `multiplier`: a Gompertz-Makeham law
#'     with your parameters (one left out keeps the illustrative value; see
#'     [sc_makeham()]);
#'   * a data frame with an age column and a qx column, an lx column, or
#'     deaths and exposure columns;
#'   * a numeric vector of qx named by age (unnamed: ages 0, 1, 2, ...);
#'   * a `scelo_qx` from an earlier call, returned as it is.
#'
#'   No other string is a basis: there are no built-in standard tables.
#' @param df The data frame holding the rates when it is not passed as
#'   `basis` itself: `sc_qx(NULL, df)` is the same as `sc_qx(df)`.
#' @param ... `A`, `B`, `c`, `multiplier`: Gompertz-Makeham parameters that
#'   override the list or the illustrative values when the basis is a law.
#'   Other names are ignored.
#' @param ages `c(from, to)`: keep only the ages in this range, both ends
#'   included; `NA` leaves an end open, as in `c(60, NA)`. For a
#'   Gompertz-Makeham law it is the range generated (20 to 110 when left
#'   out).
#' @param age Name of the age column. Left `NULL`, it is found by name:
#'   `age`, `age_at_entry`, `issue_age`, `attained_age`, `x` and similar
#'   (capitals and punctuation ignored).
#' @param qx_col Name of the qx column. Left `NULL`, it is found by name:
#'   `qx`, `q_x`, `mortality`, `mortality_rate`, `death_rate`, `q`, `rate`.
#' @param lx Name of the lx column (survivors to each age). Naming it makes
#'   the rates come from it; left `NULL`, it is found by name (`lx`, `l_x`,
#'   `lives`, `survivors`) when the frame has no qx column.
#' @param deaths Name of the column of deaths at each age. Naming it makes
#'   the rates come from deaths and exposure; left `NULL`, it is found by
#'   name (`deaths`, `d`, `dx`, `actual_deaths`, `died`, `events`) when the
#'   frame has neither qx nor lx.
#' @param exposure_col Name of the exposure column (lives or life-years at
#'   risk at each age), used with `deaths`. Found by name: `exposure`,
#'   `exposed_to_risk`, `etr`, `person_years`, `policy_years` and similar.
#' @return A `scelo_qx`: a list with `ages` (consecutive whole ages), `qx`,
#'   `label` (what the basis is, as used in table titles) and `notes` (what
#'   was done to read it); `as.data.frame()` gives the (age, qx) frame. The
#'   last age is not closed here: [sc_life_table()] and the factor functions
#'   set qx = 1 there.
#' @examples
#' q <- sc_qx()
#' q$label
#' sc_qx(data.frame(age = c(30, 31, 33), qx = c(1.1, 1.3, 1.5)))  # percent, with a gap
#' @export
sc_qx <- function(basis = NULL, df = NULL, ..., ages = NULL, age = NULL, qx_col = NULL, lx = NULL, deaths = NULL, exposure_col = NULL) {
  notes <- character()
  if (inherits(basis, "scelo_qx")) return(basis)
  if (is.data.frame(basis) && is.null(df)) {
    df <- basis
    basis <- NULL
  }
  if (is.null(basis) && is.null(df)) basis <- "makeham"
  ages <- .sc_ages_arg(ages)
  kw <- list(...)
  is_string <- is.character(basis) && length(basis) == 1
  is_law <- (is_string && tolower(basis) %in% c("makeham", "illustrative", "gompertz-makeham", "gompertz")) || (is.list(basis) && !is.data.frame(basis))
  if (is_law) {
    p <- SC_ILLUSTRATIVE_MAKEHAM
    if (is.list(basis)) for (k in intersect(names(basis), c("A", "B", "c", "multiplier"))) p[[k]] <- as.numeric(basis[[k]])
    for (k in intersect(names(kw), c("A", "B", "c", "multiplier"))) p[[k]] <- as.numeric(kw[[k]])
    if (is_string && tolower(basis) == "gompertz") p$A <- 0
    lo <- if (!is.null(ages) && !is.na(ages[1])) ages[1] else 20L
    hi <- if (!is.null(ages) && !is.na(ages[2])) ages[2] else 110L
    if (hi < lo) stop("no ages left inside the requested range", call. = FALSE)
    ax <- seq.int(lo, hi)
    mult <- if (is.null(p$multiplier)) 1 else p$multiplier
    q <- unname(sc_makeham(ax, p$A, p$B, p$c, mult))
    illustrative <- p$A == SC_ILLUSTRATIVE_MAKEHAM$A && p$B == SC_ILLUSTRATIVE_MAKEHAM$B && p$c == SC_ILLUSTRATIVE_MAKEHAM$c
    notes <- c(notes, if (illustrative) {
      "Mortality is Scelo's ILLUSTRATIVE Gompertz–Makeham basis (A = 0.00022, B = 2.7e-6, c = 1.124), not a published standard table: swap in your own qx column or parameters before relying on the figures."
    } else {
      paste0(sprintf("Mortality from Gompertz–Makeham μx = A + B·cˣ with A = %s, B = %s, c = %s", .sc_repr(p$A), .sc_repr(p$B), .sc_repr(p$c)),
             if (mult != 1) sprintf(", × %s", .sc_repr(mult)) else "", ".")
    })
    return(.sc_qx_table(ax, q, if (illustrative) "Gompertz–Makeham (illustrative)" else "Gompertz–Makeham (custom)", notes))
  }
  if (is.numeric(basis)) {
    v <- as.numeric(basis)
    ks <- if (is.null(names(basis))) seq_along(v) - 1 else suppressWarnings(as.numeric(names(basis)))
    keep <- !is.na(v) & !is.na(ks)
    by_age <- stats::setNames(v[keep], as.integer(round(ks[keep])))
    by_age <- by_age[!duplicated(names(by_age), fromLast = TRUE)]
    label <- "qx from `qx` by age"
  } else if (!is.null(basis)) {
    stop(sprintf("unknown mortality basis '%s': use \"makeham\", \"gompertz\", list(A = , B = , c = ), a data frame with age + qx, or a named qx vector", paste(format(basis), collapse = ", ")), call. = FALSE)
  } else {
    a <- sc_infer(df, "age", age)
    have_q <- if (!is.null(qx_col)) sc_infer(df, "qx", qx_col) else if (is.null(lx) && is.null(deaths)) sc_infer(df, "qx", NULL, required = FALSE, exclude = a) else NULL
    have_l <- if (!is.null(lx)) sc_infer(df, "lx", lx) else if (is.null(have_q) && is.null(deaths)) sc_infer(df, "lx", NULL, required = FALSE, exclude = a) else NULL
    ages_s <- round(.sc_to_num(df[[a]]))
    if (!is.null(have_q)) {
      v <- .sc_to_num(df[[have_q]])
      ok <- !is.na(ages_s) & !is.na(v)
      g <- tapply(v[ok], ages_s[ok], mean)
      if (length(g) && max(g) > 1) {
        notes <- c(notes, sprintf("`%s` looked like percentages (max %.3f): divided by 100.", have_q, max(g)))
        g <- g / 100
      }
      by_age <- stats::setNames(as.numeric(g), as.integer(names(g)))
      label <- sprintf("qx from `%s` by `%s`", have_q, a)
    } else if (!is.null(have_l)) {
      v <- .sc_to_num(df[[have_l]])
      ok <- !is.na(ages_s) & !is.na(v)
      g <- tapply(v[ok], ages_s[ok], mean)
      ks <- as.integer(names(g))
      l <- as.numeric(g)
      m <- length(ks)
      idx <- if (m > 1) which(ks[-1] == ks[-m] + 1L & l[-m] > 0) else integer()
      by_age <- stats::setNames(pmin(1, pmax(0, 1 - l[idx + 1] / l[idx])), ks[idx])
      label <- sprintf("qx derived from `%s` by `%s`", have_l, a)
      notes <- c(notes, "qx = 1 − l(x+1)/l(x) from the survivor column; the last age has no successor and is closed with qx = 1.")
    } else {
      d <- sc_infer(df, "deaths", deaths, exclude = a)
      e <- sc_infer(df, "exposure", exposure_col, exclude = c(a, d))
      dv <- .sc_to_num(df[[d]])
      ev <- .sc_to_num(df[[e]])
      ok <- !is.na(ages_s) & !is.na(dv) & !is.na(ev)
      g <- rowsum(cbind(d = dv[ok], e = ev[ok]), ages_s[ok])
      g <- g[g[, "e"] > 0, , drop = FALSE]
      by_age <- stats::setNames(pmin(1, pmax(0, g[, "d"] / g[, "e"])), as.integer(rownames(g)))
      label <- sprintf("crude qx = `%s` / `%s` by `%s`", d, e, a)
      notes <- c(notes, "Crude rates (deaths ÷ exposure), ungraduated. Graduate before using for pricing or reserving (sc_graduate).")
    }
  }
  if (!length(by_age)) stop("no usable (age, rate) pairs: check the columns are numeric", call. = FALSE)
  f <- .sc_fill_gaps(by_age)
  ax <- f$ages
  q <- f$vals
  if (f$filled) notes <- c(notes, sprintf("%d missing age%s interpolated linearly.", f$filled, if (f$filled != 1) "s" else ""))
  if (!is.null(ages)) {
    lo <- if (is.na(ages[1])) -Inf else ages[1]
    hi <- if (is.na(ages[2])) Inf else ages[2]
    keep <- ax >= lo & ax <= hi
    ax <- ax[keep]
    q <- q[keep]
    if (!length(ax)) stop("no ages left inside the requested range", call. = FALSE)
  }
  .sc_qx_table(ax, q, label, notes)
}

#' @export
as.data.frame.scelo_qx <- function(x, ...) data.frame(age = x$ages, qx = x$qx)

#' @export
print.scelo_qx <- function(x, ...) {
  cat(sprintf("qx · %s · ages %d–%d (%d rates)\n", x$label, x$ages[1], x$ages[length(x$ages)], length(x$ages)))
  for (n in x$notes) cat("  · ", n, "\n", sep = "")
  invisible(x)
}

# ── life table core ─────────────────────────────────────────────────────────

.sc_life_cols <- function(q, radix) {
  qx_ <- as.numeric(q$qx)
  n <- length(qx_)
  qx_[n] <- 1  # close the table
  px <- 1 - qx_
  lx <- radix * c(1, cumprod(px[-n]))
  dx <- lx * qx_
  Lx <- lx - dx / 2
  Tx <- rev(cumsum(rev(Lx)))
  ex <- ifelse(lx > 0, Tx / ifelse(lx > 0, lx, 1), 0)
  list(age = q$ages, qx = qx_, px = px, lx = lx, dx = dx, Lx = Lx, Tx = Tx, ex = ex)
}

.sc_commutation <- function(L, i) {
  v <- 1 / (1 + i)
  ages <- L$age
  vx <- v^(ages - ages[1])
  Dx <- vx * L$lx
  Cx <- vx * v * L$dx
  Nx <- rev(cumsum(rev(Dx)))
  Mx <- rev(cumsum(rev(Cx)))
  Rx <- rev(cumsum(rev(Mx)))
  Sx <- rev(cumsum(rev(Nx)))
  list(v = v, vx = vx, Dx = Dx, Cx = Cx, Nx = Nx, Mx = Mx, Rx = Rx, Sx = Sx)
}

.sc_basis_input <- function(basis, df) if (is.data.frame(df)) df else if (is.data.frame(basis)) basis else NULL

#' Life table
#'
#' Builds a life table from a mortality basis: one row per age with qx, px,
#' lx, dx, Lx, Tx and ex. The table follows `radix` lives from the first age:
#' how many are still alive at each age, how many die in each year, and how
#' long the survivors can expect to live. `sc_life_table()` uses Scelo's
#' ILLUSTRATIVE Gompertz-Makeham basis; `sc_life_table(df)` uses the rates in
#' your own data frame. The last age is closed with qx = 1, so that Tx and ex
#' are finite.
#'
#' @param basis The mortality basis: `NULL` or `"makeham"` (the illustrative
#'   law), `"gompertz"`, a list of Gompertz-Makeham parameters `A`, `B`, `c`,
#'   `multiplier`, a data frame with age and qx (or lx, or deaths and
#'   exposure) columns, a numeric vector of qx named by age, or a `scelo_qx`.
#'   [sc_qx()] describes each.
#' @param df The data frame holding the rates when it is not passed as
#'   `basis` itself.
#' @param ... Passed to [sc_qx()]: the column names `age`, `qx_col`, `lx`,
#'   `deaths`, `exposure_col` when the columns are not found by name, and the
#'   Gompertz-Makeham overrides `A`, `B`, `c`, `multiplier`.
#' @param ages `c(from, to)`: the age range of the table, both ends
#'   included; `NA` leaves an end open. Left `NULL`: every age in the basis
#'   (20 to 110 for the illustrative law).
#' @param radix The number of lives at the first age, l(first age).
#' @return A `scelo_table`, one row per age, with the columns
#'   * `age`: the age x;
#'   * `qx`: the probability that a life aged x dies before age x + 1;
#'   * `px`: the probability that it survives the year, 1 - qx;
#'   * `lx`: the number of lives surviving to exact age x, out of `radix` at
#'     the first age;
#'   * `dx`: the number dying between x and x + 1, lx * qx;
#'   * `Lx`: the years lived between x and x + 1 by those lives, lx - dx / 2
#'     (deaths taken to fall evenly over the year);
#'   * `Tx`: the years lived after age x, the sum of Lx from x upward;
#'   * `ex`: the complete expectation of life at age x, Tx / lx.
#'
#'   The notes give the basis (with the illustrative warning where it
#'   applies), the radix and the age at which the table was closed.
#' @examples
#' lt <- sc_life_table()
#' head(lt)
#' sc_life_table(ages = c(60, 100), radix = 1000)
#' @export
sc_life_table <- function(basis = NULL, df = NULL, ..., ages = NULL, radix = 1e5) {
  .sc_tool("sc_life_table", .sc_args(ages = ages, radix = radix), .sc_basis_input(basis, df), {
    q <- sc_qx(basis, df, ..., ages = .sc_ages_arg(ages))
    L <- .sc_life_cols(q, radix)
    out <- data.frame(age = L$age, qx = L$qx, px = L$px, lx = L$lx, dx = L$dx, Lx = L$Lx, Tx = L$Tx, ex = L$ex)
    sc_table(out, title = paste0("Life table · ", q$label), basis = q$label, stage = "hard",
             notes = c(q$notes, sprintf("Radix l(%d) = %s; table closed at age %d (qx set to 1). Lx uses the uniform-deaths approximation lx − ½dx.",
                                        L$age[1], .sc_comma(radix), L$age[length(L$age)])))
  })
}

#' Commutation functions
#'
#' Builds the commutation functions of a mortality basis at interest rate
#' `i`: Dx, Nx, Cx, Mx, Rx and Sx by age. Commutation functions combine
#' survival and discounting once, so that annuity and assurance values become
#' ratios of two columns: the whole-life annuity-due at age x is Nx / Dx and
#' the whole-life assurance is Mx / Dx (see [sc_factors()]).
#'
#' @inheritParams sc_life_table
#' @param i The annual effective interest rate, as a fraction (0.04 is 4 %).
#' @param ages `c(from, to)`: the age range of the table, both ends
#'   included; `NA` leaves an end open.
#' @param radix The number of lives at the first age. It cancels in every
#'   ratio.
#' @return A `scelo_table`, one row per age, with the columns
#'   * `age`, `lx` (lives surviving to age x) and `dx` (deaths between x and
#'     x + 1);
#'   * `v^x`: the discount factor v = 1 / (1 + i) raised to the years since
#'     the first age in the table (so it is 1 at the first age; ratios of
#'     columns are not affected);
#'   * `Dx` = v^x * lx;
#'   * `Nx`: the sum of Dx from age x upward;
#'   * `Cx` = v^(x+1) * dx;
#'   * `Mx`: the sum of Cx from age x upward;
#'   * `Rx`: the sum of Mx from age x upward;
#'   * `Sx`: the sum of Nx from age x upward.
#'
#'   The last age is closed with qx = 1, as in [sc_life_table()].
#' @examples
#' cm <- sc_commutation(i = 0.04)
#' cm[cm$age == 65, ]
#' @export
sc_commutation <- function(basis = NULL, df = NULL, ..., i = 0.04, ages = NULL, radix = 1e5) {
  .sc_tool("sc_commutation", .sc_args(i = i, ages = ages, radix = radix), .sc_basis_input(basis, df), {
    q <- sc_qx(basis, df, ..., ages = .sc_ages_arg(ages))
    L <- .sc_life_cols(q, radix)
    C <- .sc_commutation(L, i)
    out <- data.frame(age = L$age, lx = L$lx, dx = L$dx, `v^x` = C$vx, Dx = C$Dx, Nx = C$Nx, Cx = C$Cx, Mx = C$Mx, Rx = C$Rx, Sx = C$Sx, check.names = FALSE)
    sc_table(out, title = sprintf("Commutation functions · %s · i = %s", q$label, .sc_pct(i)), basis = sprintf("%s · i = %s", q$label, .sc_pct(i)), stage = "hard",
             notes = c(q$notes, sprintf("Interest %s p.a.; v^x is measured from the first tabulated age (%d), so ratios (Nx/Dx, Mx/Dx …) are unaffected. Radix %s.",
                                        .sc_pct(i), L$age[1], .sc_comma(radix))))
  })
}

.sc_term_n <- function(n) {
  if (is.null(n)) return(NULL)
  if (length(n) != 1 || is.na(n) || n < 0) stop("n must be a positive number of years", call. = FALSE)
  if (n == 0) return(NULL)
  as.integer(n)
}

#' Annuity and assurance factors by age
#'
#' Computes annuity and assurance factors for every age in a mortality basis:
#' the expected present value of 1 a year, or of a benefit of 1. Without a
#' term it gives the whole-life factors; with a term `n` it adds the
#' temporary annuity, the term assurance, the pure endowment and the
#' endowment assurance. Payments are yearly and death benefits are paid at
#' the end of the year of death.
#'
#' @inheritParams sc_commutation
#' @param n A term in years. Left `NULL` (or 0): the whole-life factors
#'   only.
#' @return A `scelo_table`, one row per age, with the columns
#'   * `age`;
#'   * `äx`: the whole-life annuity-due, 1 a year paid in advance while the
#'     life survives, Nx / Dx;
#'   * `ax`: the whole-life immediate annuity, 1 a year paid in arrears,
#'     äx - 1;
#'   * `Ax`: the whole-life assurance, 1 paid at the end of the year of
#'     death, Mx / Dx;
#'
#'   and, when `n` is given (the column names carry the number, as in
#'   `äx:10`):
#'   * `äx:n`: the temporary annuity-due, at most n payments in advance,
#'     (Nx - Nx+n) / Dx;
#'   * `A¹x:n`: the term assurance, 1 at the end of the year of death if the
#'     life dies within n years, (Mx - Mx+n) / Dx;
#'   * `nEx`: the pure endowment, 1 paid if the life survives n years,
#'     Dx+n / Dx;
#'   * `Ax:n`: the endowment assurance, 1 on death within n years or on
#'     survival to the end of them, A¹x:n + nEx.
#'
#'   The term columns are blank (`NA`) where x + n runs past the last age of
#'   the basis.
#' @examples
#' f <- sc_factors(i = 0.04, n = 10)
#' f[f$age == 40, ]
#' @export
sc_factors <- function(basis = NULL, df = NULL, ..., i = 0.04, n = NULL, ages = NULL) {
  n <- .sc_term_n(n)
  .sc_tool("sc_factors", .sc_args(i = i, n = n, ages = ages), .sc_basis_input(basis, df), {
    q <- sc_qx(basis, df, ..., ages = .sc_ages_arg(ages))
    L <- .sc_life_cols(q, 1e5)
    C <- .sc_commutation(L, i)
    Dx <- C$Dx
    Nx <- C$Nx
    Mx <- C$Mx
    out <- data.frame(age = L$age, Nx / Dx, Nx / Dx - 1, Mx / Dx, check.names = FALSE)
    names(out) <- c("age", "äx", "ax", "Ax")
    if (!is.null(n)) {
      m <- length(Dx)
      kn <- seq_len(m) + n
      ok <- kn <= m
      idx <- ifelse(ok, kn, 1L)
      out[[sprintf("äx:%d", n)]] <- ifelse(ok, (Nx - Nx[idx]) / Dx, NA_real_)
      out[[sprintf("A¹x:%d", n)]] <- ifelse(ok, (Mx - Mx[idx]) / Dx, NA_real_)
      out[[sprintf("%dEx", n)]] <- ifelse(ok, Dx[idx] / Dx, NA_real_)
      out[[sprintf("Ax:%d", n)]] <- ifelse(ok, (Mx - Mx[idx] + Dx[idx]) / Dx, NA_real_)
    }
    note <- "äx = Nx/Dx (annuity-due), ax = äx − 1, Ax = Mx/Dx (whole-life assurance, end-of-year benefit)"
    if (!is.null(n)) {
      note <- paste0(note, sprintf("; äx:%d = (Nx − Nx+%d)/Dx, A¹x:%d = (Mx − Mx+%d)/Dx, %dEx = Dx+%d/Dx, Ax:%d = A¹x:%d + %dEx. Blank where x + %d runs past the table.", n, n, n, n, n, n, n, n, n, n))
    }
    sc_table(out, title = paste0(sprintf("Annuity & assurance factors · %s · i = %s", q$label, .sc_pct(i)), if (!is.null(n)) sprintf(" · n = %d", n) else ""),
             basis = sprintf("%s · i = %s", q$label, .sc_pct(i)), stage = "hard", notes = c(q$notes, paste0(note, sprintf(" Interest %s.", .sc_pct(i)))))
  })
}

#' One annuity or assurance factor
#'
#' `sc_annuity()` calculates one life annuity factor at age x: the expected
#' present value of 1 a year paid while the life survives, as an annuity-due
#' or an immediate annuity. `sc_assurance()` calculates one assurance factor
#' at age x: the expected present value of a benefit of 1 paid on death, as a
#' whole-life, term or endowment assurance.
#'
#' An annuity-due (`due = TRUE`) pays at the start of each year, the first
#' payment now; an immediate annuity (`due = FALSE`) pays at the end of each
#' year. With a term `n` the payments stop after n years (a temporary
#' annuity); without one they continue for life.
#'
#' An assurance pays at the end of the year of death. Without a term it is a
#' whole-life assurance; with a term `n` it is a term assurance (death within
#' n years only) or, with `endowment = TRUE`, an endowment assurance (death
#' within n years, or survival to the end of them).
#'
#' @param x The age of the life. It must be an age in the basis.
#' @inheritParams sc_factors
#' @param n For `sc_annuity()`, the most yearly payments made; for
#'   `sc_assurance()`, the term in years. Left `NULL`: the whole of life.
#' @param due `TRUE`: an annuity-due, paid in advance (`äx`, or `äx:n` with
#'   a term). `FALSE`: an immediate annuity, paid in arrears (ax = äx - 1, or
#'   with a term ax:n = äx:n - 1 + nEx).
#' @param endowment Used only with `n`. `FALSE`: the term assurance
#'   A¹x:n = (Mx - Mx+n) / Dx. `TRUE`: the endowment assurance
#'   Ax:n = A¹x:n + nEx, which also pays on survival.
#' @return A number, the factor: multiply it by the yearly payment (or the
#'   sum assured) to get the expected present value. An error if age `x` is
#'   not in the basis.
#' @examples
#' sc_annuity(65, i = 0.04)                         # annuity-due for life
#' sc_annuity(65, i = 0.04, n = 10, due = FALSE)    # immediate annuity for 10 years
#' sc_assurance(40, i = 0.04, n = 20)
#' @export
sc_annuity <- function(x, basis = NULL, df = NULL, ..., i = 0.04, n = NULL, due = TRUE) {
  n <- .sc_term_n(n)
  f <- sc_df(sc_factors(basis, df, ..., i = i, n = n))
  row <- f[f$age == x, , drop = FALSE]
  if (!nrow(row)) stop(sprintf("age %s is not in the basis", format(x)), call. = FALSE)
  if (!is.null(n)) {
    val <- row[[sprintf("äx:%d", n)]][1]
    return(if (due) val else val - (1 - row[[sprintf("%dEx", n)]][1]))
  }
  row[[if (due) "äx" else "ax"]][1]
}

#' @rdname sc_annuity
#' @export
sc_assurance <- function(x, basis = NULL, df = NULL, ..., i = 0.04, n = NULL, endowment = FALSE) {
  n <- .sc_term_n(n)
  f <- sc_df(sc_factors(basis, df, ..., i = i, n = n))
  row <- f[f$age == x, , drop = FALSE]
  if (!nrow(row)) stop(sprintf("age %s is not in the basis", format(x)), call. = FALSE)
  if (!is.null(n)) return(row[[if (endowment) sprintf("Ax:%d", n) else sprintf("A¹x:%d", n)]][1])
  row[["Ax"]][1]
}

#' Net premium grid
#'
#' Computes a grid of annual net premiums by age and policy term for a term
#' assurance, an endowment or a whole-life policy. The net premium is the
#' level yearly amount, paid in advance while the policy is in force, whose
#' expected present value equals that of the benefit (the equivalence
#' principle): P = per * A / ä, with A the assurance factor and ä the
#' annuity-due factor of [sc_factors()]. It carries no expense loading and no
#' profit margin: a pure risk premium.
#'
#' @inheritParams sc_commutation
#' @param product The benefit priced (capitals ignored):
#'   * `"term"`: the sum assured on death within the term,
#'     P = per * A¹x:n / äx:n;
#'   * `"endowment"` (anything starting with `endow`): the sum assured on
#'     death within the term or on survival to its end,
#'     P = per * Ax:n / äx:n;
#'   * `"whole-life"` (anything starting with `whole`, such as
#'     `"whole_life"`): the sum assured on death whenever it happens,
#'     premiums payable for life, P = per * Mx / Nx.
#' @param ages `c(from, to)`: the first and last age of the grid. Left
#'   `NULL`: 20 to 65.
#' @param step The spacing of the ages in the grid, in years.
#' @param terms The policy terms in years, one column each. Ignored for
#'   whole-life.
#' @param per The sum assured the premium is quoted for: 1000 gives a
#'   premium per 1,000 of cover.
#' @return A `scelo_table`, one row per age: `age`, then one column per term
#'   named `n=10`, `n=15` and so on (for whole-life, the single column
#'   `whole life`). A cell is blank (`NA`) where age + term runs past the
#'   last age of your basis; a Gompertz-Makeham law is extended far enough to
#'   fill every cell.
#' @examples
#' sc_premium(i = 0.04, product = "term")
#' sc_premium(product = "whole-life", ages = c(30, 60), step = 10)
#' @export
sc_premium <- function(basis = NULL, df = NULL, ..., i = 0.04, product = "term", ages = NULL, step = 5, terms = c(10, 15, 20, 25, 30), per = 1000) {
  .sc_tool("sc_premium", .sc_args(i = i, product = product, ages = ages, step = step, terms = terms, per = per), .sc_basis_input(basis, df), {
    product <- tolower(product)
    product <- switch(substr(product, 1, 5), endow = "endowment", whole = "whole-life", product)
    if (!product %in% c("term", "endowment", "whole-life")) stop("product must be term, endowment or whole-life", call. = FALSE)
    ar <- .sc_ages_arg(ages)
    if (is.null(ar)) ar <- c(20L, 65L)
    lo <- if (is.na(ar[1])) 20L else ar[1]
    hi <- if (is.na(ar[2])) 65L else ar[2]
    terms <- if (length(terms)) as.integer(terms) else c(10L, 15L, 20L, 25L, 30L)
    max_term <- max(terms)
    law_like <- is.null(basis) || is.character(basis) || (is.list(basis) && !is.data.frame(basis) && !inherits(basis, "scelo_qx"))
    want <- if (law_like && is.null(df)) c(min(lo, 20L), max(hi + max_term, 110L)) else NULL
    q <- sc_qx(basis, df, ..., ages = want)
    L <- .sc_life_cols(q, 1e5)
    C <- .sc_commutation(L, i)
    Dx <- C$Dx
    Nx <- C$Nx
    Mx <- C$Mx
    m <- length(Dx)
    grid <- if (hi < lo) integer() else seq.int(lo, hi, by = step)
    k <- match(grid, L$age)
    grid <- grid[!is.na(k)]
    k <- k[!is.na(k)]
    if (!length(grid)) stop("no ages in the requested range are covered by the mortality basis", call. = FALSE)
    out <- data.frame(age = grid)
    if (product == "whole-life") {
      out[["whole life"]] <- per * Mx[k] / Nx[k]
    } else {
      for (n in terms) {
        kn <- k + n
        ok <- kn <= m
        idx <- ifelse(ok, kn, 1L)
        adue <- (Nx[k] - Nx[idx]) / Dx[k]
        term <- (Mx[k] - Mx[idx]) / Dx[k]
        endow <- term + Dx[idx] / Dx[k]
        out[[sprintf("n=%d", n)]] <- ifelse(ok, per * (if (product == "endowment") endow else term) / adue, NA_real_)
      }
    }
    label <- c(term = "term assurance", endowment = "endowment", `whole-life` = "whole-life")[[product]]
    sc_table(out, title = sprintf("Net premium per %s SA · %s · %s · i = %s", .sc_comma(per), label, q$label, .sc_pct(i)),
             basis = sprintf("%s · %s · i = %s", label, q$label, .sc_pct(i)), stage = "hard",
             notes = c(q$notes,
                       sprintf("Annual net (equivalence-principle) premium per %s sum assured, payable in advance throughout the term (whole of life for whole-life): P = %s·A/ä. No expense loading, no profit margin: a pure risk premium.", .sc_comma(per), .sc_comma(per)),
                       sprintf("Interest %s.", .sc_pct(i))))
  })
}

# ── experience ──────────────────────────────────────────────────────────────

.sc_band_label <- function(b, band) sprintf("%d–%d", as.integer(b), as.integer(b + band - 1))

#' Actual vs expected by age band
#'
#' Compares the deaths that happened with the deaths a mortality basis
#' predicts, by age band (an actual-versus-expected, or A/E, study). For each
#' row, expected deaths = exposure * qx of the expected basis at that age (qx
#' is the probability of dying within the year). The rows are summed into
#' `band`-year age bands and A/E = actual deaths / expected deaths. A/E above
#' 1 means more deaths than the basis predicts (heavier mortality), below 1
#' fewer. A total row closes the table.
#'
#' @param df The experience: one row per age (or per finer cell) with an
#'   age, the deaths observed and the exposure.
#' @param expected The mortality basis to compare against: a data frame with
#'   age and qx columns, a numeric vector of qx named by age, a list of
#'   Gompertz-Makeham parameters, `"makeham"` / `"gompertz"`, or a `scelo_qx`
#'   ([sc_qx()] describes each). Left `NULL`: Scelo's ILLUSTRATIVE
#'   Gompertz-Makeham basis. An age the basis does not cover adds no expected
#'   deaths.
#' @param age Name of the age column. Left `NULL`, it is found by name:
#'   `age`, `age_at_entry`, `attained_age`, `x` and similar.
#' @param deaths Name of the column of deaths observed. Found by name:
#'   `deaths`, `d`, `dx`, `actual_deaths`, `died`, `events`, `actual`. A
#'   blank cell counts as 0.
#' @param exposure Name of the exposure column: the lives or life-years at
#'   risk. Found by name: `exposure`, `exposed_to_risk`, `etr`,
#'   `person_years`, `policy_years` and similar. A row with a missing age or
#'   exposure is left out.
#' @param band The width of the age bands in years: 5 gives 60–64, 65–69
#'   and so on; 1 gives single ages.
#' @param by Name of a column to split the study by (sex, smoker status,
#'   product): one block of age bands per value. The total row is for all
#'   values together.
#' @return A `scelo_table`: one row per age band (per value of `by` when
#'   given), then a `total` row, with the columns `age band`, `exposure`,
#'   `actual deaths`, `expected deaths`, `A/E` (actual / expected) and
#'   `crude qx` (actual deaths / exposure). With `by`, its column comes first
#'   and reads `all` on the total row.
#' @examples
#' x <- data.frame(age = rep(60:69, each = 3), deaths = rep(c(1, 0, 2), 10), exposure = 100)
#' sc_ae(x)
#' @export
sc_ae <- function(df, expected = NULL, age = NULL, deaths = NULL, exposure = NULL, band = 5, by = NULL) {
  .sc_tool("sc_ae", .sc_args(band = band, by = by), df, {
    a <- sc_infer(df, "age", age)
    d <- sc_infer(df, "deaths", deaths, exclude = a)
    e <- sc_infer(df, "exposure", exposure, exclude = c(a, d))
    if (!is.null(by) && !by %in% names(df)) stop(sprintf('column "%s" is not in the data (have: %s)', by, paste(names(df), collapse = ", ")), call. = FALSE)
    w_age <- round(.sc_to_num(df[[a]]))
    w_d <- .sc_to_num(df[[d]])
    w_e <- .sc_to_num(df[[e]])
    keep <- !is.na(w_age) & !is.na(w_e)
    w_age <- w_age[keep]
    w_d <- w_d[keep]
    w_e <- w_e[keep]
    w_by <- if (!is.null(by)) df[[by]][keep] else NULL
    w_d[is.na(w_d)] <- 0
    if (!length(w_age)) stop("no usable rows: age and exposure must be numeric", call. = FALSE)
    lo <- min(w_age)
    hi <- max(w_age)
    q <- if (is.null(expected)) sc_qx("makeham", ages = c(lo, hi)) else sc_qx(expected, NULL, ages = c(lo, hi))
    q_at <- q$qx[match(w_age, q$ages)]
    q_at[is.na(q_at)] <- 0
    w_x <- w_e * q_at
    bandv <- floor(w_age / band) * band
    key <- if (!is.null(by)) paste(w_by, bandv, sep = "\r") else as.character(bandv)
    uk <- unique(key)
    gi <- match(key, uk)
    first <- match(uk, key)
    sums <- rowsum(cbind(e = w_e, d = w_d, x = w_x), gi)
    g_band <- bandv[first]
    g_by <- w_by[first]
    o <- if (!is.null(by)) order(g_by, g_band, method = "radix") else order(g_band)
    ex <- sums[o, "e"]
    ac <- sums[o, "d"]
    xp <- sums[o, "x"]
    out <- data.frame(`age band` = .sc_band_label(g_band[o], band), exposure = ex, `actual deaths` = ac, `expected deaths` = xp,
                      `A/E` = ifelse(xp > 0, ac / xp, NA_real_), `crude qx` = ifelse(ex > 0, ac / ex, NA_real_), check.names = FALSE, stringsAsFactors = FALSE)
    tot <- data.frame(`age band` = "total", exposure = sum(w_e), `actual deaths` = sum(w_d), `expected deaths` = sum(w_x), check.names = FALSE, stringsAsFactors = FALSE)
    tot[["A/E"]] <- if (tot[["expected deaths"]] > 0) tot[["actual deaths"]] / tot[["expected deaths"]] else NA_real_
    tot[["crude qx"]] <- if (tot$exposure > 0) tot[["actual deaths"]] / tot$exposure else NA_real_
    if (!is.null(by)) {
      out <- cbind(stats::setNames(data.frame(g_by[o], stringsAsFactors = FALSE), by), out)
      tot <- cbind(stats::setNames(data.frame("all", stringsAsFactors = FALSE), by), tot)
    }
    out <- rbind(out, tot)
    rownames(out) <- NULL
    sc_table(out, title = sprintf("Actual vs expected · %s / %s vs %s", d, e, q$label), basis = sprintf("expected: %s", q$label), stage = "hard",
             notes = c(q$notes, sprintf("Expected deaths = exposure × qx(expected basis) at each age, summed into %s-year bands. A/E > 1 means heavier mortality than the basis.", format(band))))
  })
}

#' Group a policy file into model points
#'
#' Groups a policy-by-policy file into model points: one row for each age
#' band, sex and policy term, standing for all the policies in it. Model
#' points let a projection run on a few hundred rows instead of on every
#' policy. The columns have the names of lifelib's basic_term model-point
#' table.
#'
#' @param df The policy file, one row per policy.
#' @param age Name of the column of age at entry. Left `NULL`, it is found
#'   by name: `age`, `age_at_entry`, `issue_age` and similar. Rows without an
#'   age are left out.
#' @param sex Name of the sex column (found by name: `sex`, `gender`).
#'   Values are cut to their first letter in capitals (`M`, `F`); a blank
#'   becomes `?`. Without a sex column all policies are grouped under `all`.
#' @param term Name of the column of policy term in years (found by name:
#'   `policy_term`, `term`, `term_years`). Without one, the grouping is by
#'   age band and sex only.
#' @param sum_assured Name of the sum assured column (found by name:
#'   `sum_assured`, `sa`, `face_amount`, `benefit`, `sum_insured`). Without
#'   one it is 0.
#' @param premium_col Name of the column of premium per policy (found by
#'   name: `premium_pp`, `premium`, `annual_premium`, `monthly_premium`,
#'   `prem`). Without one the mean is 0.
#' @param band The width of the age bands in years.
#' @return A `scelo_table`, one row per group, with the columns
#'   * `model_point_id`: `MP0001`, `MP0002` and so on;
#'   * `age_band`: for example `30–34`;
#'   * `age_at_entry`: the mean age of the group, rounded to a whole year;
#'   * `sex` and `policy_term`: the values grouped on;
#'   * `policy_count`: the number of policies in the group;
#'   * `sum_assured`: the mean sum assured per policy (`policy_count` ×
#'     `sum_assured` is the group's total);
#'   * `premium_pp`: the mean premium per policy.
#'
#'   The table goes straight into [sc_basicterm()], [sc_csm()] and
#'   [sc_scr_life()], which multiply each row by its `policy_count`. (Before
#'   0.1.3 `sum_assured` held the group's total, so a projection of the
#'   grouped table counted it `policy_count` times.)
#'
#'   Grouping loses the differences inside a band: compare a liability figure
#'   on the grouped and the ungrouped file before relying on it.
#' @examples
#' sc_model_points(sc_sample("lifelib-mp"))
#' @export
sc_model_points <- function(df, age = NULL, sex = NULL, term = NULL, sum_assured = NULL, premium_col = NULL, band = 5) {
  .sc_tool("sc_model_points", .sc_args(band = band), df, {
    a <- sc_infer(df, "age", age)
    s <- sc_infer(df, "sex", sex, required = FALSE)
    t <- sc_infer(df, "policy_term", term, required = FALSE, exclude = a)
    sa <- sc_infer(df, "sum_assured", sum_assured, required = FALSE)
    pr <- sc_infer(df, "premium", premium_col, required = FALSE)
    agev <- .sc_to_num(df[[a]])
    keep <- !is.na(agev)
    n <- nrow(df)
    sexv <- if (is.null(s)) rep("all", n) else {
      v <- df[[s]]
      u <- substr(toupper(trimws(as.character(v))), 1, 1)
      u[is.na(v) | is.na(u) | u == ""] <- "?"
      u
    }
    termv <- if (is.null(t)) rep(NA_real_, n) else .sc_to_num(df[[t]])
    sav <- if (is.null(sa)) rep(0, n) else { v <- .sc_to_num(df[[sa]]); v[is.na(v)] <- 0; v }
    premv <- if (is.null(pr)) rep(0, n) else { v <- .sc_to_num(df[[pr]]); v[is.na(v)] <- 0; v }
    agev <- agev[keep]
    sexv <- sexv[keep]
    termv <- termv[keep]
    sav <- sav[keep]
    premv <- premv[keep]
    bandv <- floor(agev / band) * band
    key <- paste(bandv, sexv, termv, sep = "\r")
    uk <- unique(key)
    gi <- match(key, uk)
    first <- match(uk, key)
    cnt <- tabulate(gi, nbins = length(uk))
    age_mean <- as.numeric(rowsum(agev, gi)) / cnt
    sa_mean <- as.numeric(rowsum(sav, gi)) / cnt
    prem_mean <- as.numeric(rowsum(premv, gi)) / cnt
    g_band <- bandv[first]
    g_sex <- sexv[first]
    g_term <- termv[first]
    o <- order(g_band, g_sex, g_term, method = "radix", na.last = TRUE)
    out <- data.frame(
      model_point_id = sprintf("MP%04d", seq_along(uk)),
      age_band = .sc_band_label(g_band[o], band),
      age_at_entry = as.integer(round(age_mean[o])),
      sex = g_sex[o],
      policy_term = g_term[o],
      policy_count = cnt[o],
      sum_assured = sa_mean[o],
      premium_pp = prem_mean[o],
      stringsAsFactors = FALSE
    )
    sc_table(out, title = sprintf("Model points · %s policies → %d groups", .sc_int_comma(nrow(df)), nrow(out)), basis = sprintf("%sy bands", format(band)), stage = "hard", notes = c(
      sprintf("Grouped by %s-year age band%s%s: policy_count = policies in the group, sum_assured and premium_pp = mean per policy, age_at_entry = group mean (rounded). Shape matches lifelib's basic_term model-point table: policy_count × sum_assured is the group's total.",
              format(band), if (!is.null(s)) " × sex" else "", if (!is.null(t)) " × policy term" else ""),
      "Grouping loses within-band heterogeneity: validate a liability metric on grouped vs seriatim before relying on it."
    ))
  })
}

# ── survival helpers ────────────────────────────────────────────────────────

#' Survival curve from a qx vector
#'
#' Turns a run of yearly death probabilities qx into survival probabilities
#' tpx: the chance that the life is still alive t years on.
#'
#' @param q Numeric vector of qx (the probability of dying within the year)
#'   for consecutive ages, starting at the life's present age. Names, if
#'   any, are ignored.
#' @param t A number of years. Left `NULL`, the whole curve is returned.
#' @return Without `t`: a numeric vector of tpx named by the years 0, 1, ...,
#'   `length(q)`, starting at 1. With `t`: the single probability of
#'   surviving t years.
#' @examples
#' sc_survival(c(0.1, 0.2, 1))
#' sc_survival(c(0.1, 0.2, 1), t = 2)
#' @export
sc_survival <- function(q, t = NULL) {
  qs <- as.numeric(q)
  s <- stats::setNames(c(1, cumprod(1 - qs)), seq(0, length(qs)))
  if (!is.null(t)) unname(s[t + 1]) else s
}

#' Life expectancy from a qx vector
#'
#' Computes the expected number of further years of life from a run of yearly
#' death probabilities qx starting at the life's present age. The curtate
#' expectation counts whole years survived: the sum of tpx (the probability
#' of surviving t years) over t = 1, 2, ... The complete expectation adds
#' half a year, taking deaths to fall evenly over each year. Give qx up to
#' the end of the table: a vector cut short understates the expectation.
#'
#' @param q Numeric vector of qx (the probability of dying within the year)
#'   for consecutive ages, starting at the life's present age.
#' @param curtate `FALSE`: the complete expectation of life (curtate + 0.5).
#'   `TRUE`: the curtate expectation (whole years only).
#' @return A number: the expectation of life in years.
#' @examples
#' sc_life_expectancy(sc_makeham(40:110))
#' @export
sc_life_expectancy <- function(q, curtate = FALSE) {
  curt <- sum(cumprod(1 - as.numeric(q)))
  if (curtate) curt else curt + 0.5
}

#' Close a mortality table
#'
#' Closes a mortality table: sets qx (the probability of dying within the
#' year) to 1 at the last age, so that nobody survives beyond it.
#'
#' @param q A numeric vector of qx named by age (unnamed: ages 0, 1, ...).
#' @param omega The limiting age: ages above it are dropped and the last age
#'   left is closed. Left `NULL`, the table is closed at the last age it
#'   has.
#' @return The vector, ending in qx = 1.
#' @examples
#' sc_close_table(sc_makeham(60:120), omega = 110)
#' @export
sc_close_table <- function(q, omega = NULL) {
  s <- q
  if (!is.null(omega)) {
    idx <- if (is.null(names(s))) seq_along(s) - 1 else as.numeric(names(s))
    s <- s[!is.na(idx) & idx <= omega]
  }
  if (!length(s)) stop("no ages at or below omega", call. = FALSE)
  s[length(s)] <- 1
  s
}

# ── graduation ──────────────────────────────────────────────────────────────

#' Whittaker-Henderson graduation
#'
#' Smooths crude mortality rates by age into a graduated curve, with the
#' Whittaker-Henderson method. The graduated rates g minimise
#' `sum(w * (g - u)^2) + h * sum((Delta^z g)^2)`, where u are the crude
#' rates, w the weights and Delta^z g the z-th differences of g across ages.
#' The first part keeps the curve close to the data, the second keeps it
#' smooth, and `h` sets the balance between the two. Check the signs of the
#' residuals before adopting a graduation.
#'
#' @param crude The crude rates: a numeric vector of qx (the probability of
#'   dying within the year) named by age (unnamed: ages 0, 1, ...), or a data
#'   frame with an age column and deaths and exposure columns (or a qx
#'   column), read as [sc_qx()] reads a frame.
#' @param weights One weight per age: how much each crude rate is trusted.
#'   Left `NULL`: the exposure at each age when `crude` is a frame with an
#'   exposure column, otherwise equal weights. Weights are rescaled to
#'   average 1, so `h` means the same whatever their size.
#' @param h The smoothing parameter: the larger it is, the smoother the
#'   curve and the further it may move from the crude rates.
#' @param z The order of the differences penalised: 2 penalises curvature
#'   (pulls towards a straight line), 3 penalises change of curvature (pulls
#'   towards a parabola).
#' @param log `TRUE`: graduate log qx, so the graduated rates stay positive
#'   (an age with a crude rate of 0 gets weight 0). `FALSE`: graduate qx
#'   itself.
#' @return A `scelo_table`, one row per age: `age`, `crude`, `graduated`,
#'   `residual` (crude - graduated) and `weight` (after rescaling).
#' @examples
#' crude <- sc_makeham(30:89) * exp(rnorm(60, 0, 0.15))
#' sc_graduate(crude, h = 100)
#' @export
sc_graduate <- function(crude, weights = NULL, h = 100, z = 2, log = TRUE) {
  .sc_tool("sc_graduate", .sc_args(h = h, z = z, log = log), if (is.data.frame(crude)) crude else NULL, {
    if (is.data.frame(crude)) {
      q <- sc_qx(NULL, crude)
      ages <- as.numeric(q$ages)
      y <- q$qx
      if (is.null(weights)) {
        a <- sc_infer(crude, "age")
        e <- sc_infer(crude, "exposure", required = FALSE)
        if (!is.null(e)) {
          ag <- round(.sc_to_num(crude[[a]]))
          ev <- .sc_to_num(crude[[e]])
          ok <- !is.na(ag) & !is.na(ev)
          w_age <- rowsum(ev[ok], ag[ok])
          weights <- as.numeric(w_age[match(ages, as.numeric(rownames(w_age))), 1])
          weights[is.na(weights)] <- 0
        }
      }
    } else {
      y <- as.numeric(crude)
      ages <- if (is.null(names(crude))) seq_along(y) - 1 else as.numeric(names(crude))
    }
    n <- length(y)
    w <- if (is.null(weights)) rep(1, n) else as.numeric(weights)
    w[!is.finite(w) | w <= 0] <- 0
    if (log) {
      ok <- !is.na(y) & y > 0
      yy <- numeric(n)
      yy[ok] <- base::log(y[ok])
      w[!ok] <- 0
    } else {
      yy <- y
    }
    if (any(w > 0)) w <- w / mean(w[w > 0])
    K <- diag(n)
    for (k in seq_len(z)) K <- diff(K)
    A <- diag(w, nrow = n) + h * crossprod(K)
    g <- as.numeric(solve(A, w * yy))
    grad <- if (log) exp(g) else g
    out <- data.frame(age = if (all(ages == round(ages))) as.integer(ages) else ages, crude = y, graduated = grad, residual = y - grad, weight = w)
    sc_table(out, title = sprintf("Whittaker–Henderson graduation · h = %s, z = %s", .sc_g(h), format(z)),
             basis = sprintf("WH(h=%s, z=%s)%s", .sc_g(h), format(z), if (log) " on log qx" else ""), stage = "hard", notes = c(
      "Minimises Σ w·(graduated − crude)² + h·Σ(Δᶻ graduated)²: larger h smooths harder; z = 2 penalises curvature, z = 3 penalises change of curvature.",
      "Check the residual signs and a chi-square / runs test before adopting; a graduation that drifts from the crude rates at the old ages is the usual failure."
    ))
  })
}

# ── Lee-Carter ──────────────────────────────────────────────────────────────

#' Lee-Carter mortality projection
#'
#' Fits the Lee-Carter mortality model to rates by year and age, and projects
#' mortality forward. The model is `log m(x, t) = a_x + b_x * k_t`: a_x is
#' the average log rate at age x, k_t the level of mortality in year t, and
#' b_x how strongly age x follows it. It is fitted by a singular value
#' decomposition (SVD) of the log rates, with the sum of b_x set to 1 and the
#' sum of k_t set to 0; k_t is then projected as a random walk with drift.
#'
#' @param df Rates in long form: one row per year and age. Rates must be
#'   positive; an age with a gap in any year is left out. At least 3 years
#'   and 2 ages are needed.
#' @param year Name of the calendar-year column. Left `NULL`, it is found by
#'   name: `year`, `calendar_year`, `cal_year`, `period`, `yr`.
#' @param age Name of the age column. Left `NULL`, it is found by name:
#'   `age`, `attained_age`, `x` and similar.
#' @param rate Name of the rate column: qx (the probability of dying within
#'   the year) or the central rate mx. Left `NULL`, a qx column is found by
#'   name (`qx`, `q_x`, `mortality`, `mortality_rate`, `death_rate`), failing
#'   that an mx column (`mx`, `m_x`, `central_rate`, `hazard`, `mu`).
#' @param horizon The number of years to project beyond the last year of the
#'   data.
#' @param headline_age The age whose projected rate is tabulated. The
#'   nearest fitted age is used when this one is not in the data.
#' @return A `scelo_lee_carter`: a list with
#'   * `ax`: a_x, the average log rate at each age (named by age);
#'   * `bx`: b_x, how strongly each age follows the time index (named by age;
#'     sums to 1);
#'   * `kt`: k_t, the level of mortality in each fitted year (named by year;
#'     sums to 0);
#'   * `drift`: the average yearly change in k_t (negative when mortality is
#'     improving), and `drift_se`, its standard error;
#'   * `forecast`: a `scelo_table` with one row per projected year: `year`,
#'     `kt`, `rate@<age>` (the projected rate at the headline age), `lower95`
#'     and `upper95` (a 95 % interval from the uncertainty of the drift and
#'     the year-to-year variation). Its notes give the implied yearly
#'     improvement;
#'   * `explained`: the share (0 to 1) of the variation in the log rates that
#'     the first SVD component explains.
#' @examples
#' d <- expand.grid(year = 1990:2019, age = 50:90)
#' d$qx <- exp(-9 + 0.09 * d$age - 0.015 * (d$year - 1990))
#' lc <- sc_lee_carter(d, horizon = 5)
#' lc$drift
#' @export
sc_lee_carter <- function(df, year = NULL, age = NULL, rate = NULL, horizon = 10, headline_age = 65) {
  .sc_tool("sc_lee_carter", .sc_args(horizon = horizon, headline_age = headline_age), df, {
    y <- sc_infer(df, "year", year)
    a <- sc_infer(df, "age", age, exclude = y)
    r <- if (!is.null(rate)) sc_infer(df, "qx", rate) else sc_infer(df, "qx", NULL, required = FALSE, exclude = c(y, a))
    if (is.null(r)) r <- sc_infer(df, "mx", NULL, exclude = c(y, a))
    yr <- .sc_to_num(df[[y]])
    ag <- .sc_to_num(df[[a]])
    m <- .sc_to_num(df[[r]])
    ok <- !is.na(yr) & !is.na(ag) & !is.na(m) & m > 0
    piv <- tapply(m[ok], list(yr[ok], ag[ok]), mean)
    piv <- piv[, colSums(is.na(piv)) == 0, drop = FALSE]
    if (nrow(piv) < 3 || ncol(piv) < 2) stop("Lee–Carter needs at least 3 years × 2 ages with positive rates", call. = FALSE)
    M <- base::log(unclass(piv))
    ax_ <- colMeans(M)
    C <- sweep(M, 2, ax_)
    sv <- svd(C)
    b_raw <- sv$v[, 1]
    k_raw <- sv$u[, 1] * sv$d[1]
    s <- sum(b_raw)
    bx_ <- b_raw / s
    kt_ <- k_raw * s
    kt_ <- kt_ - mean(kt_)
    explained <- sv$d[1]^2 / sum(sv$d^2)
    dk <- diff(kt_)
    drift <- mean(dk)
    sigma <- if (length(dk) > 1) stats::sd(dk) else 0
    drift_se <- if (length(dk)) sigma / sqrt(length(dk)) else 0
    years <- as.numeric(rownames(piv))
    ages <- as.numeric(colnames(piv))
    h <- seq_len(horizon)
    k_last <- kt_[length(kt_)]
    k_fc <- k_last + drift * h
    k_sd <- sqrt(h * sigma^2 + (h * drift_se)^2)
    ages_i <- as.integer(ages)
    ha <- if (headline_age %in% ages_i) as.integer(headline_age) else ages_i[which.min(abs(ages_i - headline_age))]
    j <- which(ages_i == ha)[1]
    m_now <- exp(ax_[j] + bx_[j] * k_last)
    m_fc <- exp(ax_[j] + bx_[j] * k_fc)
    lo <- exp(ax_[j] + bx_[j] * (k_fc - 1.96 * k_sd * sign(bx_[j])))
    hi <- exp(ax_[j] + bx_[j] * (k_fc + 1.96 * k_sd * sign(bx_[j])))
    fc <- data.frame(year = as.integer(years[length(years)] + h), kt = k_fc, m_fc, lower95 = pmin(lo, hi), upper95 = pmax(lo, hi), check.names = FALSE)
    names(fc)[3] <- sprintf("rate@%d", ha)
    improvement <- 1 - (m_fc[horizon] / m_now)^(1 / horizon)
    t <- sc_table(fc, title = sprintf("Lee–Carter forecast · age %d · %sy", ha, format(horizon)),
                  basis = sprintf("SVD fit on %d years × %d ages · RWD drift %.4f", length(years), length(ages), drift), stage = "hard", notes = c(
      sprintf("log m(x,t) = a_x + b_x·k_t with Σb = 1, Σk = 0; k_t projected as a random walk with drift %.4f (σ %.4f); interval = ±1.96·√(h·σ² + (h·se_drift)²).", drift, sigma),
      sprintf("Implied annual improvement at age %d: %.2f%% (first component explains %.1f%% of the log-rate variance).", ha, improvement * 100, explained * 100)
    ))
    structure(list(ax = stats::setNames(as.numeric(ax_), ages_i), bx = stats::setNames(as.numeric(bx_), ages_i), kt = stats::setNames(as.numeric(kt_), as.integer(years)),
                   drift = drift, drift_se = drift_se, forecast = t, explained = explained), class = c("scelo_lee_carter", "list"))
  })
}

#' @export
print.scelo_lee_carter <- function(x, ...) {
  cat(sprintf("Lee–Carter: %d ages × %d years · drift %.4f (se %.4f) · first SVD component explains %.1f%%\n",
              length(x$ax), length(x$kt), x$drift, x$drift_se, 100 * x$explained))
  print(x$forecast, ...)
  invisible(x)
}

# ── Kaplan-Meier ────────────────────────────────────────────────────────────

.SC_EVENT_TOKENS <- c("1", "true", "yes", "y", "dead", "died", "event", "claim")

.sc_event_flag <- function(v, tokens = .SC_EVENT_TOKENS) {
  s <- tolower(trimws(as.character(v)))
  as.integer(!is.na(s) & s %in% tokens)
}

.sc_km_one <- function(t, e) {
  times <- sort(unique(t[e == 1]))
  n <- length(t)
  st <- sort(t)
  at_risk <- as.numeric(n - findInterval(times, st, left.open = TRUE))
  d_t <- as.numeric(tabulate(match(t[e == 1], times), nbins = length(times)))
  cens <- match(t[e == 0], times)
  c_t <- tabulate(cens[!is.na(cens)], nbins = length(times))
  S <- cumprod(1 - d_t / at_risk)
  var_acc <- cumsum(ifelse(at_risk - d_t > 0, d_t / (at_risk * (at_risk - d_t)), 0))
  se <- S * sqrt(var_acc)
  inside <- S > 0 & S < 1
  lo <- hi <- S
  z <- 1.96 * sqrt(var_acc[inside]) / abs(base::log(S[inside]))
  lo[inside] <- S[inside]^exp(z)
  hi[inside] <- S[inside]^exp(-z)
  data.frame(time = times, at_risk = as.integer(at_risk), events = as.integer(d_t), censored = as.integer(c_t), S = S, se = se, lower95 = lo, upper95 = hi)
}

#' Kaplan-Meier survival
#'
#' Estimates a survival curve from observed durations, some of them cut short
#' (the Kaplan-Meier estimator). Each row is one life or policy: how long it
#' was observed, and whether the observation ended with the event (a death, a
#' claim, a lapse) or was censored (still alive or in force when observation
#' stopped). The estimate of surviving beyond time t is the product, over the
#' event times up to t, of (1 - d / n), with d the events at that time and n
#' the number still at risk just before it. Censored rows count in n until
#' they leave.
#'
#' @param df One row per life or policy.
#' @param duration Name of the column of time observed, in any one unit
#'   (years, months, days). Left `NULL`, it is found by name: `duration`,
#'   `time`, `t`, `survival_time`, `policy_duration`, `tenure`.
#' @param event Name of the column saying whether the event happened. The
#'   values `1`, `TRUE`, `yes`, `y`, `dead`, `died`, `event`, `claim` and
#'   `lapsed` (capitals ignored) count as the event; anything else counts as
#'   censored. Left `NULL`, the column is found by name: `event`, `status`,
#'   `died`, `death`, `claimed`, `lapsed`.
#' @param by Name of a column to split by: one curve per value.
#' @return A `scelo_table`: one row per time at which an event happened (per
#'   value of `by` when given, in a first column of that name), with the
#'   columns
#'   * `time`: the event time;
#'   * `at_risk`: the number still under observation just before it;
#'   * `events`: the number of events at that time;
#'   * `censored`: the number censored at exactly that time;
#'   * `S`: the estimated probability of surviving beyond that time;
#'   * `se`: the standard error of S (Greenwood's formula);
#'   * `lower95`, `upper95`: 95 % confidence bounds for S, worked on the
#'     log(-log S) scale so that they stay between 0 and 1.
#' @examples
#' sc_kaplan_meier(data.frame(time = c(1, 2, 2, 3, 5, 8, 8, 9), status = c(1, 1, 0, 1, 0, 1, 1, 0)))
#' @export
sc_kaplan_meier <- function(df, duration = NULL, event = NULL, by = NULL) {
  .sc_tool("sc_kaplan_meier", .sc_args(by = by), df, {
    d <- sc_infer(df, "duration", duration)
    e <- sc_infer(df, "event", event, exclude = d)
    if (!is.null(by) && !by %in% names(df)) stop(sprintf('column "%s" is not in the data (have: %s)', by, paste(names(df), collapse = ", ")), call. = FALSE)
    t <- .sc_to_num(df[[d]])
    ev <- .sc_event_flag(df[[e]], c(.SC_EVENT_TOKENS, "lapsed"))
    keep <- !is.na(t)
    if (!is.null(by)) {
      g <- df[[by]]
      keep <- keep & !is.na(g)
      t <- t[keep]
      ev <- ev[keep]
      g <- g[keep]
      lv <- unique(g)
      lv <- lv[order(lv, method = "radix")]
      frames <- lapply(lv, function(l) {
        f <- .sc_km_one(t[g == l], ev[g == l])
        cbind(stats::setNames(data.frame(rep(l, nrow(f)), stringsAsFactors = FALSE), by), f)
      })
      out <- do.call(rbind, frames)
    } else {
      out <- .sc_km_one(t[keep], ev[keep])
    }
    rownames(out) <- NULL
    sc_table(out, title = paste0("Kaplan–Meier survival", if (!is.null(by)) paste0(" by ", by) else ""), basis = sprintf("%s / %s", d, e), stage = "hard", notes = c(
      "S(t) = Π (1 − d_j/n_j) over event times ≤ t; SE by Greenwood; 95 % bounds on the log(−log S) scale."
    ))
  })
}

# ── exposure ────────────────────────────────────────────────────────────────

# pandas.to_datetime(errors = "coerce") for the date shapes actuarial extracts use.
.sc_date <- function(v) {
  if (inherits(v, "Date")) return(v)
  if (inherits(v, "POSIXt")) return(as.Date(v))
  if (is.numeric(v)) return(as.Date(v, origin = "1970-01-01"))
  s <- trimws(as.character(v))
  out <- rep(as.Date(NA), length(s))
  nz <- !is.na(s) & nzchar(s)
  if (any(nz)) {
    out[nz] <- tryCatch(as.Date(s[nz], tryFormats = c("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y%m%d"), optional = TRUE),
                        error = function(err) rep(as.Date(NA), sum(nz)))
  }
  out
}

#' Central exposure by age
#'
#' Computes the central exposure to risk by age from policy start and end
#' dates: the policy-years lived at each age, with the deaths. The time
#' between each policy's start and end is cut at its birthdays, and each
#' piece is added to the whole age the life had then (age last birthday).
#' With an `event` column, a death is counted at the age at exit. Deaths over
#' exposure is then a central rate of mortality, which [sc_mx_to_qx()] turns
#' into qx.
#'
#' @param df One row per policy or life.
#' @param start Name of the column with the date observation starts: a
#'   `Date`, a date-time, or text. Text is best written as `2020-01-31`;
#'   `2020/01/31`, `01/31/2020` (month first; day first only when the first
#'   date cannot be read month first), `31-01-2020` and `20200131` are also
#'   read, one form for the whole column.
#' @param end Name of the column with the date observation ends: death, exit
#'   or the end of the study. A row with a missing date, or whose end is not
#'   after its start, is left out.
#' @param birth Name of the date-of-birth column. Age at the start is then
#'   (start - birth) in days / 365.25. Left `NULL`, `age_col` is used.
#' @param age_col Name of the column of age at the start date (it may be
#'   fractional), used when `birth` is not given. Left `NULL`, it is found by
#'   name: `age`, `age_at_entry`, `issue_age` and similar.
#' @param event Name of the column saying whether observation ended in
#'   death: `1`, `TRUE`, `yes`, `y`, `dead`, `died`, `event` and `claim`
#'   (capitals ignored) count as a death, anything else does not. Left
#'   `NULL`, no deaths are counted.
#' @param by_year `TRUE`: split the exposure by calendar year as well,
#'   adding a `year` column. Each piece between two birthdays goes to the
#'   calendar year in which it starts.
#' @param age_basis The age definition. Only `"last"` (age last birthday) is
#'   implemented, and the argument has no effect.
#' @return A `scelo_table`, one row per age (per age and year with
#'   `by_year`): `age`, `year` (with `by_year`), `exposure` (policy-years),
#'   `deaths` and `crude_qx` (deaths / exposure, a central rate).
#' @examples
#' sc_exposure(data.frame(start = "2020-01-01", end = "2022-01-01", age = 40.5, died = 1),
#'             "start", "end", event = "died")
#' @export
sc_exposure <- function(df, start, end, birth = NULL, age_col = NULL, event = NULL, by_year = FALSE, age_basis = "last") {
  .sc_tool("sc_exposure", .sc_args(start = start, end = end, birth = birth, event = event, by_year = by_year), df, {
    for (col in c(start, end, birth, event)) if (!col %in% names(df)) stop(sprintf('column "%s" is not in the data (have: %s)', col, paste(names(df), collapse = ", ")), call. = FALSE)
    s <- .sc_date(df[[start]])
    e <- .sc_date(df[[end]])
    age0 <- if (!is.null(birth)) as.numeric(s - .sc_date(df[[birth]])) / 365.25 else .sc_to_num(df[[sc_infer(df, "age", age_col)]])
    ev <- if (!is.null(event)) .sc_event_flag(df[[event]]) else rep(0L, nrow(df))
    ok <- !is.na(s) & !is.na(e) & !is.na(age0) & e > s
    idx <- which(ok)
    a0 <- age0[idx]
    total <- as.numeric(e[idx] - s[idx]) / 365.25
    k_lo <- floor(a0 + 1e-9)
    k_hi <- floor(a0 + total - 1e-9)
    npc <- pmax(0, k_hi - k_lo + 1)
    rep_i <- rep(seq_along(idx), npc)
    k <- rep(k_lo, npc) + sequence(npc) - 1
    a0r <- a0[rep_i]
    from <- pmax(a0r, k)
    to <- pmin(a0r + total[rep_i], k + 1)
    expo <- to - from
    piece <- expo > 1e-9
    k <- k[piece]
    expo <- expo[piece]
    yr_e <- if (by_year) as.POSIXlt(as.POSIXct(s[idx][rep_i[piece]], tz = "UTC") + (from[piece] - a0r[piece]) * 365.25 * 86400, tz = "UTC")$year + 1900 else rep(0L, length(k))
    died <- ev[idx] == 1
    a_end <- floor(a0[died] + total[died] - 1e-9)
    yr_d <- if (by_year) as.POSIXlt(e[idx][died])$year + 1900 else rep(0L, length(a_end))
    key_e <- paste(k, yr_e)
    key_d <- paste(a_end, yr_d)
    keys <- unique(c(key_e, key_d))
    if (length(keys)) {
      parts <- do.call(rbind, strsplit(keys, " ", fixed = TRUE))
      age_k <- as.integer(parts[, 1])
      yr_k <- as.integer(parts[, 2])
      o <- order(age_k, yr_k)
      keys <- keys[o]
      age_k <- age_k[o]
      yr_k <- yr_k[o]
      exp_sum <- if (length(key_e)) rowsum(expo, key_e) else NULL
      dth_sum <- if (length(key_d)) rowsum(rep(1, length(key_d)), key_d) else NULL
      exposure <- if (is.null(exp_sum)) rep(0, length(keys)) else { v <- exp_sum[match(keys, rownames(exp_sum)), 1]; v[is.na(v)] <- 0; v }
      deaths <- if (is.null(dth_sum)) rep(0, length(keys)) else { v <- dth_sum[match(keys, rownames(dth_sum)), 1]; v[is.na(v)] <- 0; v }
      out <- data.frame(age = age_k)
      if (by_year) out$year <- yr_k
      out$exposure <- as.numeric(exposure)
      out$deaths <- as.numeric(deaths)
      out$crude_qx <- ifelse(out$exposure > 0, out$deaths / out$exposure, NA_real_)
    } else {
      out <- data.frame(age = integer(), exposure = numeric(), deaths = numeric())
      if (by_year) out <- data.frame(age = integer(), year = integer(), exposure = numeric(), deaths = numeric())
    }
    sc_table(out, title = paste0("Central exposure by age", if (by_year) " × year" else ""), basis = "policy-years, age last birthday", stage = "hard", notes = c(
      "Exposure in policy-years split at each birthday; deaths are allocated to the age at exit. Crude qx = deaths / exposure is a central rate (m_x); convert with q = m/(1 + m/2) if an initial rate is needed."
    ))
  })
}

# ── BasicTerm projection (lifelib basiclife port) ──────────────────────────

#' Scelo's illustrative BasicTerm assumptions
#'
#' Holds the assumptions of the BasicTerm projection ([sc_basicterm()]):
#' mortality, lapses, expenses, discounting, and the dials the solvency
#' stresses turn. The defaults are Scelo's ILLUSTRATIVE basis, the one Scelo
#' IDE uses. They are not a priced or published basis: replace them before
#' relying on a figure. Change any of them by name, as in
#' `sc_basicterm_assumptions(lapse_rate = 0.08)`.
#'
#' @param mort_A,mort_B,mort_c Annual mortality is
#'   `q(x) = A + B * c^x` at age x, kept between 0 and 0.95. These are A, B
#'   and c.
#' @param lapse_rate The share of in-force policies that lapse each year
#'   (applied month by month).
#' @param expense_acq_pp The acquisition expense per policy, paid once at
#'   issue (only by policies with no duration yet).
#' @param expense_maint_pp_mth The maintenance expense per in-force policy
#'   per month.
#' @param disc_rate The annual effective discount rate for the present
#'   values.
#' @param pricing_loading Used only when the model-point file has no premium
#'   column: the monthly premium is then sum assured * q(age at entry) / 12 *
#'   this loading.
#' @param mort_mult Multiplies every mortality rate (1.15 is the +15 %
#'   mortality stress).
#' @param lapse_mult Multiplies the annual lapse rate.
#' @param mass_lapse The share of policies that lapse at once at the
#'   valuation date (0.4 is 40 %).
#' @param expense_mult Multiplies both expenses.
#' @param expense_inflation The yearly growth of the maintenance expense
#'   (0.01 is 1 % a year).
#' @param cat_add Added to the annual mortality rate in the first 12 months
#'   (the catastrophe stress).
#' @param premium_mult Multiplies every premium (2 doubles them).
#' @return A named list of the fifteen assumptions.
#' @examples
#' sc_basicterm_assumptions(lapse_rate = 0.08)
#' @export
sc_basicterm_assumptions <- function(mort_A = 0.00022, mort_B = 2.7e-6, mort_c = 1.124, lapse_rate = 0.05, expense_acq_pp = 100, expense_maint_pp_mth = 5,
                                     disc_rate = 0.03, pricing_loading = 1.12, mort_mult = 1, lapse_mult = 1, mass_lapse = 0, expense_mult = 1,
                                     expense_inflation = 0, cat_add = 0, premium_mult = 1) {
  list(mort_A = mort_A, mort_B = mort_B, mort_c = mort_c, lapse_rate = lapse_rate, expense_acq_pp = expense_acq_pp, expense_maint_pp_mth = expense_maint_pp_mth,
       disc_rate = disc_rate, pricing_loading = pricing_loading, mort_mult = mort_mult, lapse_mult = lapse_mult, mass_lapse = mass_lapse,
       expense_mult = expense_mult, expense_inflation = expense_inflation, cat_add = cat_add, premium_mult = premium_mult)
}

#' BasicTerm monthly projection
#'
#' Projects a book of term-life policies month by month: premiums, claims,
#' expenses and policies in force, with their present values. It follows
#' lifelib's BasicTerm_ME model, in base R, on Scelo's ILLUSTRATIVE
#' assumptions. Each model point runs from its present duration to the end of
#' its term. Every month some policyholders die (their sum assured is paid as
#' a claim), some of the others lapse, and those in force pay a premium and
#' cost a maintenance expense; a policy at issue also costs an acquisition
#' expense.
#'
#' @param mp The model-point file: one row per policy, or per group of
#'   identical policies. Its columns are found by name (capitals and
#'   punctuation ignored):
#'   * age at entry (`age_at_entry`, `age`, `issue_age`): needed;
#'   * sum assured per policy (`sum_assured`, `sa`, `face_amount`, `benefit`,
#'     `sum_insured`): needed;
#'   * policy term in years (`policy_term`, `term`, `term_years`): needed;
#'   * number of policies the row stands for (`policy_count`, `count`, `n`,
#'     `policies`): 1 when there is no such column;
#'   * months already in force (`duration_mth`, `duration_months`,
#'     `duration`, `dur_mth`, `elapsed_mth`): 0 when there is no such column;
#'   * monthly premium per policy (`premium_pp`, `premium`,
#'     `monthly_premium`, `prem`; a column whose name contains `annual` or
#'     ends in `_pa` is divided by 12). Without a premium column the premium
#'     is sum assured * q(age at entry) / 12 * `pricing_loading`.
#'
#'   A row with a missing or non-positive age, sum assured or term is
#'   dropped, and the notes say how many were. A sex column is not used:
#'   mortality is the same for everyone.
#' @param assumptions The basis: a list as from [sc_basicterm_assumptions()]
#'   (a list naming only some assumptions keeps the defaults for the rest;
#'   an unknown name is an error). Left `NULL`: the illustrative defaults.
#' @param max_months The most months projected.
#' @return A `scelo_table`, one row per month, with the columns
#'   * `month`: 0 for the first month;
#'   * `premiums`, `claims`, `expenses`: the cash flows of the month, for the
#'     whole book;
#'   * `net_cf`: premiums - claims - expenses;
#'   * `discount`: the discount factor at `disc_rate`;
#'   * `pv_net_cf`: net_cf * discount;
#'   * `inforce_policies`, `inforce_sum_assured`: the policies and the sum
#'     assured in force at the start of the month.
#'
#'   Its attributes hold `pv` (a list of the present values of `premiums`,
#'   `claims`, `expenses` and `net`), `break_even_month` (the first month by
#'   which the running total of undiscounted net cash flow is no longer
#'   negative, or `NA`), `assumptions` and `model_points` (the rows used).
#'   The notes repeat the present values and the basis.
#' @examples
#' bt <- sc_basicterm(sc_sample("lifelib-mp"))
#' attr(bt, "pv")
#' @export
sc_basicterm <- function(mp, assumptions = NULL, max_months = 1200) {
  .sc_tool("sc_basicterm", .sc_args(max_months = max_months), mp, .sc_basicterm_core(mp, assumptions, max_months))
}

# The projection itself (not audited: sc_scr_life / sc_csm call it many times).
.sc_basicterm_core <- function(mp, assumptions = NULL, max_months = 1200) {
  {
    defaults <- sc_basicterm_assumptions()
    extra <- setdiff(names(assumptions), names(defaults))
    if (length(extra)) stop(sprintf("unknown assumption(s): %s (know %s)", paste(extra, collapse = ", "), paste(names(defaults), collapse = ", ")), call. = FALSE)
    asm <- utils::modifyList(defaults, as.list(assumptions %||% list()))
    a <- sc_infer(mp, "age", NULL)
    sa <- sc_infer(mp, "sum_assured", NULL)
    tm <- sc_infer(mp, "policy_term", NULL, exclude = a)
    cnt <- sc_infer(mp, "count", NULL, required = FALSE)
    dur <- names(mp)[gsub("_", "", tolower(names(mp)), fixed = TRUE) %in% c("durationmth", "durationmonths", "duration", "durmth", "elapsedmth")][1]
    prem <- sc_infer(mp, "premium", NULL, required = FALSE)
    age0 <- .sc_to_num(mp[[a]])
    sum_assured <- .sc_to_num(mp[[sa]])
    term_y <- .sc_to_num(mp[[tm]])
    count <- if (!is.null(cnt)) { v <- .sc_to_num(mp[[cnt]]); v[is.na(v)] <- 1; v } else rep(1, nrow(mp))
    duration <- if (!is.na(dur)) { v <- .sc_to_num(mp[[dur]]); v[is.na(v)] <- 0; v } else rep(0, nrow(mp))
    ok <- is.finite(age0) & is.finite(sum_assured) & is.finite(term_y) & age0 > 0 & sum_assured > 0 & term_y > 0
    dropped <- sum(!ok)
    age0 <- age0[ok]
    sum_assured <- sum_assured[ok]
    term_y <- term_y[ok]
    count <- count[ok]
    duration <- duration[ok]
    n <- length(age0)
    if (n == 0) stop("no usable model points: need age_at_entry, sum_assured and policy_term > 0", call. = FALSE)
    q_annual <- function(x) pmin(pmax((asm$mort_A + asm$mort_B * asm$mort_c^x) * asm$mort_mult, 0), 0.95)
    if (!is.null(prem)) {
      premium_pp <- .sc_to_num(mp[[prem]])[ok]
      premium_pp[is.na(premium_pp)] <- 0
      if (grepl("annual", tolower(prem), fixed = TRUE) || endsWith(tolower(prem), "_pa")) premium_pp <- premium_pp / 12
      source <- "model-point file"
    } else {
      premium_pp <- pmax(sum_assured * (q_annual(age0) / 12) * asm$pricing_loading, 0.01)
      source <- "SA × q(x0)/12 × loading"
    }
    premium_pp <- premium_pp * asm$premium_mult
    term_m <- floor(term_y * 12) - duration
    horizon <- as.integer(min(max_months, max(1, max(term_m, na.rm = TRUE))))
    lapse_m <- 1 - (1 - min(max(asm$lapse_rate * asm$lapse_mult, 0), 0.999))^(1 / 12)
    pols <- as.numeric(count) * (1 - asm$mass_lapse)
    prem_cf <- claim_cf <- exp_cf <- net_cf <- inforce_sa <- inforce_pols <- numeric(horizon)
    disc <- (1 + asm$disc_rate)^(-(seq_len(horizon) - 1) / 12)
    used <- horizon
    for (t in seq_len(horizon) - 1) {
      active <- (t < term_m) & (pols > 1e-8)
      if (!any(active)) {
        used <- t
        break
      }
      act <- as.numeric(active)
      inforce_sa[t + 1] <- sum(act * pols * sum_assured)
      inforce_pols[t + 1] <- sum(act * pols)
      age_now <- age0 + (duration + t) / 12
      qa <- q_annual(age_now) + if (t < 12) asm$cat_add else 0
      qm <- 1 - (1 - pmin(pmax(qa, 0), 0.999))^(1 / 12)
      pd_ <- act * pols * qm
      pl <- act * (pols - pd_) * lapse_m
      claims <- pd_ * sum_assured
      prems <- act * pols * premium_pp
      acq <- as.numeric(active & t == 0 & duration == 0) * asm$expense_acq_pp * asm$expense_mult * pols
      infl <- (1 + asm$expense_inflation)^(t %/% 12)
      exps <- acq + act * pols * asm$expense_maint_pp_mth * asm$expense_mult * infl
      prem_cf[t + 1] <- sum(prems)
      claim_cf[t + 1] <- sum(claims)
      exp_cf[t + 1] <- sum(exps)
      net_cf[t + 1] <- prem_cf[t + 1] - claim_cf[t + 1] - exp_cf[t + 1]
      pols <- pols - pd_ - pl
    }
    if (used < horizon) {
      keep <- seq_len(used)
      prem_cf <- prem_cf[keep]
      claim_cf <- claim_cf[keep]
      exp_cf <- exp_cf[keep]
      net_cf <- net_cf[keep]
      disc <- disc[keep]
      inforce_sa <- inforce_sa[keep]
      inforce_pols <- inforce_pols[keep]
    }
    out <- data.frame(month = seq_along(net_cf) - 1L, premiums = prem_cf, claims = claim_cf, expenses = exp_cf, net_cf = net_cf, discount = disc, pv_net_cf = net_cf * disc,
                      inforce_policies = inforce_pols, inforce_sum_assured = inforce_sa)
    pv <- list(premiums = sum(prem_cf * disc), claims = sum(claim_cf * disc), expenses = sum(exp_cf * disc), net = sum(net_cf * disc))
    cum <- cumsum(net_cf)
    j <- which(cum[-1] >= 0)
    be <- if (length(j)) as.integer(j[1]) else NA_integer_
    t <- sc_table(out, title = sprintf("BasicTerm projection · %s model points · %d months", .sc_int_comma(n), length(net_cf)),
                  basis = sprintf("lifelib basiclife/BasicTerm_ME semantics · premiums: %s", source), stage = "hard", notes = c(
      sprintf("PV net cash flow %s = premiums %s − claims %s − expenses %s at %.1f%% p.a.; break-even month %s.",
              .sc_comma(pv$net), .sc_comma(pv$premiums), .sc_comma(pv$claims), .sc_comma(pv$expenses), asm$disc_rate * 100, if (is.na(be)) "never" else be),
      sprintf("Makeham q = clamp(A + B·cˣ, 0, 0.95) with A = %s, B = %s, c = %s; lapse %.0f%% p.a.; acquisition %s per policy at issue, maintenance %s per policy-month. Illustrative assumptions, not a priced basis.",
              .sc_repr(asm$mort_A), .sc_repr(asm$mort_B), .sc_repr(asm$mort_c), asm$lapse_rate * 100, .sc_g(asm$expense_acq_pp), .sc_g(asm$expense_maint_pp_mth)),
      if (dropped) sprintf("%d model points dropped (missing or non-positive age / sum assured / term).", dropped) else NULL
    ))
    attr(t, "pv") <- pv
    attr(t, "break_even_month") <- be
    attr(t, "assumptions") <- asm
    attr(t, "model_points") <- n
    t
  }
}

# ── Solvency II life SCR and IFRS 17 CSM on the BasicTerm projection ───────

#' Solvency II standard-formula life underwriting shocks
#'
#' The Solvency II standard-formula stresses for life underwriting risk that
#' [sc_scr_life()] applies (Delegated Regulation (EU) 2015/35, Articles 137
#' to 143): `mortality` (+15 % on every mortality rate), `longevity` (-20 %
#' on every mortality rate), `lapse_up` and `lapse_down` (+50 % and -50 % on
#' the lapse rate), `lapse_mass` (40 % of policies lapse at once), `expense`
#' (+10 % on expenses), `expense_inflation` (1 % a year more expense
#' inflation) and `cat` (0.0015 added to mortality rates in the first year:
#' the catastrophe stress).
#' @format A named numeric vector.
#' @export
SC_SII_LIFE_SHOCKS <- c(mortality = 0.15, longevity = -0.20, lapse_up = 0.50, lapse_down = -0.50, lapse_mass = 0.40, expense = 0.10, expense_inflation = 0.01, cat = 0.0015)

.sc_bel <- function(mp, asm, ...) {
  pv <- attr(.sc_basicterm_core(mp, utils::modifyList(asm, list(...))), "pv")
  pv$claims + pv$expenses - pv$premiums
}

#' Solvency II life SCR on the BasicTerm projection
#'
#' Computes the Solvency II standard-formula solvency capital requirement
#' (SCR) for the life underwriting risk of a term-life book. The SCR is the
#' capital needed to withstand a loss expected once in 200 years. For each
#' sub-risk the BasicTerm projection ([sc_basicterm()]) is run again under
#' the prescribed stress, and the capital charge is the rise in the
#' best-estimate liability (BEL: the present value of claims and expenses
#' less that of premiums), never less than zero. The charges are then
#' combined with the standard-formula correlation matrix,
#' `SCR = sqrt(v' rho v)`, which comes to less than their sum: the difference
#' is the diversification benefit.
#'
#' The stresses ([SC_SII_LIFE_SHOCKS]): mortality rates +15 %; longevity,
#' mortality rates -20 %; lapse, the worst of lapse rates +50 %, lapse rates
#' -50 % and 40 % of policies lapsing at once; expenses +10 % with 1 % a year
#' more inflation; catastrophe, 0.0015 added to mortality rates in the first
#' year. Disability and revision risk do not arise on term assurance and
#' are 0. The projection basis is illustrative: replace the assumptions
#' before relying on the figure.
#'
#' @param mp The model-point file, as [sc_basicterm()] reads it.
#' @param assumptions The basis before stress: a list as from
#'   [sc_basicterm_assumptions()]. Left `NULL`: the illustrative defaults.
#' @param shocks Stresses to use in place of the standard ones, as a named
#'   vector with any of `mortality`, `longevity`, `lapse_up`, `lapse_down`,
#'   `lapse_mass`, `expense`, `expense_inflation`, `cat`. A name left out
#'   keeps its standard value.
#' @param corr The correlation matrix between the sub-risks, with their
#'   names on rows and columns. Left `NULL`: the Solvency II life matrix
#'   ([SC_SII_LIFE_CORR]).
#' @return A `scelo_table` with one row per sub-risk (`mortality`,
#'   `longevity`, `disability`, `lapse`, `expense`, `revision`, `cat`), then
#'   the rows `sum` (the charges added up), `SCR` and `diversification`
#'   (SCR - sum). Columns: `module` (the row's name), `charge` (the capital
#'   charge), `marginal` (the sub-risk's contribution to the SCR after
#'   diversification) and `share` (that contribution as a share of the SCR).
#'
#'   Its attributes hold `scr`, `bel` (before stress), `charges`, `lapse`
#'   (the three lapse results, `up`, `down` and `mass`) and `shocks` (the
#'   stresses used).
#' @examples
#' s <- sc_scr_life(sc_sample("lifelib-mp"))
#' attr(s, "scr")
#' @export
sc_scr_life <- function(mp, assumptions = NULL, shocks = NULL, corr = NULL) {
  .sc_tool("sc_scr_life", list(), mp, {
    asm <- utils::modifyList(sc_basicterm_assumptions(), as.list(assumptions %||% list()))
    sh <- SC_SII_LIFE_SHOCKS
    if (!is.null(shocks)) sh[names(shocks)] <- shocks
    base <- .sc_bel(mp, asm)
    lapse <- c(up = .sc_bel(mp, asm, lapse_mult = asm$lapse_mult * (1 + sh[["lapse_up"]])) - base,
               down = .sc_bel(mp, asm, lapse_mult = asm$lapse_mult * (1 + sh[["lapse_down"]])) - base,
               mass = .sc_bel(mp, asm, mass_lapse = sh[["lapse_mass"]]) - base)
    worst <- names(lapse)[which.max(lapse)]
    charges <- c(
      mortality = .sc_bel(mp, asm, mort_mult = asm$mort_mult * (1 + sh[["mortality"]])) - base,
      longevity = .sc_bel(mp, asm, mort_mult = asm$mort_mult * (1 + sh[["longevity"]])) - base,
      disability = 0,
      lapse = unname(lapse[worst]),
      expense = .sc_bel(mp, asm, expense_mult = asm$expense_mult * (1 + sh[["expense"]]), expense_inflation = asm$expense_inflation + sh[["expense_inflation"]]) - base,
      revision = 0,
      cat = .sc_bel(mp, asm, cat_add = asm$cat_add + sh[["cat"]]) - base
    )
    charges <- pmax(charges, 0)
    was <- .sc_env$enabled
    .sc_env$enabled <- FALSE
    agg <- tryCatch(sc_aggregate_scr(charges, corr %||% SC_SII_LIFE_CORR), finally = { .sc_env$enabled <- was })
    scr <- agg$charge[agg$module == "SCR"]
    t <- sc_table(agg, title = sprintf("Solvency II life SCR · %s model points · BasicTerm projection", .sc_int_comma(nrow(mp))), stage = "hard",
                  basis = sprintf("standard-formula shocks on Scelo's illustrative BasicTerm basis · BEL %s", .sc_comma(base)), notes = c(
      sprintf("SCR_life = %s (undiversified %s); BEL (PV outflows − PV premiums) %s. Lapse charge is the worst of up / down / mass: %s (%s).",
              .sc_comma(scr), .sc_comma(sum(charges)), .sc_comma(base), worst, .sc_comma(lapse[[worst]])),
      "Charges = ΔBEL under each shock, floored at 0, aggregated with the SII life correlation matrix; disability and revision are 0 for term assurance. The projection basis is illustrative: replace the assumptions before relying on the figure."
    ))
    attr(t, "scr") <- scr
    attr(t, "bel") <- base
    attr(t, "charges") <- charges
    attr(t, "lapse") <- lapse
    attr(t, "shocks") <- sh
    t
  })
}

#' IFRS 17 CSM on the BasicTerm projection
#'
#' Computes the IFRS 17 contractual service margin (CSM) of a term-life book
#' when the contracts are first recognised, and releases it over the years of
#' cover. The CSM is the profit a group of insurance contracts is expected to
#' earn, not yet recognised: it is set up at the start, so that no profit is
#' shown on day one, and released to profit or loss as cover is given.
#'
#' Under the general measurement model (GMM), on the BasicTerm projection
#' ([sc_basicterm()]):
#'
#' * the fulfilment cash flows (FCF) are the present value of claims and
#'   expenses, less that of premiums, plus the risk adjustment (RA) for
#'   non-financial risk;
#' * when the FCF are negative (the premiums more than cover the outgo), the
#'   CSM at the start is -FCF. When they are positive the contracts are
#'   onerous: the CSM is 0 and the FCF are the loss component, a loss
#'   recognised at once;
#' * each year a share of the CSM is released in proportion to the coverage
#'   units of the year (the mean sum assured in force) over the discounted
#'   coverage units still to come, and interest is added to the rest at the
#'   discount rate.
#'
#' The bundled sample `lifelib-mp` is onerous on the illustrative basis
#' (CSM 0, with a loss component); the second example below triples the
#' premiums to show a CSM.
#'
#' @param mp The model-point file, as [sc_basicterm()] reads it.
#' @param assumptions The basis: a list as from
#'   [sc_basicterm_assumptions()]. Left `NULL`: the illustrative defaults.
#'   Its `disc_rate` is the rate at which the CSM earns interest.
#' @param ra The risk adjustment, as a fraction of the amount `ra_of` names
#'   (0.05 is 5 %). 0 means no risk adjustment.
#' @param ra_of What `ra` is a fraction of:
#'   * `"claims"`: the present value of claims;
#'   * `"outflows"` (any value other than `"claims"`): the present value of
#'     claims and expenses.
#' @return A `scelo_table`, one row per year of cover, with the columns
#'   `year`, `coverage_units` (the mean sum assured in force in the year),
#'   `csm_open` (the CSM at the start of the year), `release` (the amount
#'   released to profit or loss), `accretion` (the interest added) and
#'   `csm_close` (csm_open - release + accretion).
#'
#'   Its attributes hold `csm0` (the CSM at the start), `loss_component`,
#'   `ra` (the risk adjustment as an amount), `pv` (the present values of
#'   premiums, claims and expenses) and `fcf`. The first note states the CSM
#'   and how it was reached.
#' @examples
#' c <- sc_csm(sc_sample("lifelib-mp"), ra = 0.05)
#' attr(c, "csm0")
#' c3 <- sc_csm(sc_sample("lifelib-mp"), sc_basicterm_assumptions(premium_mult = 3), ra = 0.05)
#' attr(c3, "csm0")
#' @export
sc_csm <- function(mp, assumptions = NULL, ra = 0, ra_of = "claims") {
  .sc_tool("sc_csm", list(ra = ra), mp, {
    asm <- utils::modifyList(sc_basicterm_assumptions(), as.list(assumptions %||% list()))
    proj <- .sc_basicterm_core(mp, asm)
    pv <- attr(proj, "pv")
    ra_base <- if (ra_of == "claims") pv$claims else pv$claims + pv$expenses
    ra_amt <- ra * ra_base
    fcf <- pv$claims + pv$expenses - pv$premiums + ra_amt
    csm0 <- max(-fcf, 0)
    loss <- max(fcf, 0)
    yr <- proj$month %/% 12
    cu <- tapply(proj$inforce_sum_assured, yr, mean)
    v <- 1 / (1 + asm$disc_rate)
    bal <- csm0
    rows <- vector("list", length(cu))
    for (k in seq_along(cu)) {
      future <- as.numeric(cu[k:length(cu)])
      w <- future * v^(seq_along(future) - 1)
      release <- if (sum(w) > 0) bal * (future[1] / sum(w)) else bal
      accretion <- (bal - release) * asm$disc_rate
      close <- bal - release + accretion
      rows[[k]] <- data.frame(year = as.integer(names(cu)[k]) + 1L, coverage_units = future[1], csm_open = bal, release = release, accretion = accretion, csm_close = close)
      bal <- close
    }
    out <- do.call(rbind, rows)
    t <- sc_table(out, title = sprintf("IFRS 17 CSM · %s model points · BasicTerm projection", .sc_int_comma(nrow(mp))), stage = "hard",
                  basis = sprintf("GMM at initial recognition · RA %.1f%% of PV %s · discount %.1f%%", ra * 100, ra_of, asm$disc_rate * 100), notes = c(
      sprintf("CSM₀ = %s%s: PV premiums %s − PV claims %s − PV expenses %s − RA %s.", .sc_comma(csm0), if (loss > 0) sprintf(" (loss component %s)", .sc_comma(loss)) else "",
              .sc_comma(pv$premiums), .sc_comma(pv$claims), .sc_comma(pv$expenses), .sc_comma(ra_amt)),
      "Release_t = CSM_t × CU_t / Σ_{s≥t} CU_s v^{s−t} with coverage units = mean in-force sum assured in the year; accretion at the locked-in rate on the post-release balance. Illustrative projection basis; no risk adjustment unless `ra` is given."
    ))
    attr(t, "csm0") <- csm0
    attr(t, "loss_component") <- loss
    attr(t, "ra") <- ra_amt
    attr(t, "pv") <- pv
    attr(t, "fcf") <- fcf
    t
  })
}
