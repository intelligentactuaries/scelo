# Reserving: triangles and the classical reserving methods, in base R.
#
# sc_triangle(df) builds an origin × development triangle from a claims file
# (columns inferred: origin / development or payment period / amount), exactly
# as Scelo IDE's run-off table does. sc_chain_ladder, sc_mack, sc_bf,
# sc_cape_cod and sc_bootstrap then work on the triangle, and sc_reserve(df)
# runs the lot in one line.
#
# The engine indexes purely by development *period*, like the IDE's numpy
# bridge (apps/web/src/components/Scelo/bridges/chainladderPython.ts): it does
# not infer development from calendar dates, so a development-truncated
# parallelogram does not grow phantom origins. Mack's standard error is the
# full 1993 formula including the inter-origin covariance term; the bootstrap
# is the over-dispersed Poisson (England & Verrall) with gamma process error.
#
# A triangle is a scelo_table whose rownames are the origins and whose column
# names are the development lags ("0", "1", ...), flagged with the attributes
# scelo_triangle = TRUE and cumulative = TRUE / FALSE. Every method also
# accepts a plain numeric matrix, or the long claims file itself.

# ── small shared helpers ────────────────────────────────────────────────────

# Python's f"{x:,.0f}" / f"{x:,.1f}": thousands separators, fixed decimals.
.sc_thousands <- function(x, digits = 0) formatC(x, format = "f", digits = digits, big.mark = ",")

# Python's f"{x:g}": six significant digits, no trailing zeros.
.sc_gnum <- function(x) trimws(formatC(x, format = "g", digits = 6))

.sc_nansum <- function(x) sum(x, na.rm = TRUE)

# Python's _period(): an origin / payment period as an integer year or index.
.sc_period <- function(v) {
  if (is.numeric(v)) return(as.integer(round(v)))
  if (inherits(v, c("Date", "POSIXt"))) return(as.integer(format(v, "%Y")))
  s <- trimws(as.character(v))
  out <- suppressWarnings(as.integer(round(as.numeric(s))))
  miss <- is.na(out) & !is.na(s)
  if (any(miss)) {
    four <- substr(s[miss], 1, 4)
    ok <- nchar(s[miss]) >= 4 & grepl("^[0-9]{4}$", four)
    out[miss] <- ifelse(ok, suppressWarnings(as.integer(four)), NA_integer_)
  }
  out
}

.sc_as_num <- function(v) {
  if (is.numeric(v)) return(as.numeric(v))
  if (is.logical(v)) return(as.numeric(v))
  suppressWarnings(as.numeric(as.character(v)))
}

# Run expr with R's RNG seeded (when seed is given) and the caller's RNG state
# put back afterwards, so a seeded simulation is reproducible without
# clobbering the session's random stream (numpy's default_rng(seed) is local).
.sc_with_seed <- function(seed, expr) {
  if (is.null(seed)) return(expr)
  had <- exists(".Random.seed", envir = globalenv(), inherits = FALSE)
  old <- if (had) get(".Random.seed", envir = globalenv(), inherits = FALSE) else NULL
  on.exit(if (had) assign(".Random.seed", old, envir = globalenv()) else suppressWarnings(rm(".Random.seed", envir = globalenv())), add = TRUE)
  set.seed(seed)
  expr
}

# Minimum-norm least squares (numpy.linalg.lstsq with rcond = None) via SVD.
.sc_lstsq <- function(X, y) {
  s <- svd(X)
  tol <- max(dim(X)) * max(s$d) * .Machine$double.eps
  pos <- s$d > tol
  if (!any(pos)) return(rep(0, ncol(X)))
  as.vector(s$v[, pos, drop = FALSE] %*% ((t(s$u[, pos, drop = FALSE]) %*% y) / s$d[pos]))
}

# ── triangle construction ───────────────────────────────────────────────────

.sc_is_triangle <- function(x) isTRUE(attr(x, "scelo_triangle"))

.sc_cumulate <- function(arr) {
  for (i in seq_len(nrow(arr))) {
    ok <- !is.na(arr[i, ])
    if (any(ok)) arr[i, ok] <- cumsum(arr[i, ok])
  }
  arr
}

.sc_decumulate <- function(arr) {
  for (i in seq_len(nrow(arr))) {
    ok <- !is.na(arr[i, ])
    if (any(ok)) arr[i, ok] <- diff(c(0, arr[i, ok]))
  }
  arr
}

# A triangle (scelo_table, data.frame or matrix) as a double matrix with the
# origins as rownames and the development lags as column names.
.sc_tri_matrix <- function(tri) {
  if (is.data.frame(tri)) {
    df <- if (inherits(tri, "scelo_table")) sc_df(tri) else tri
    bad <- names(df)[!vapply(df, is.numeric, logical(1))]
    if (length(bad)) stop(sprintf("triangle columns must be numeric (development lags): %s. Use sc_from_wide() for a wide file or sc_triangle() for a long one", paste(bad, collapse = ", ")), call. = FALSE)
    C <- as.matrix(df)
    dimnames(C) <- list(rownames(df), names(df))
  } else {
    C <- as.matrix(tri)
    if (is.null(rownames(C))) rownames(C) <- as.character(seq_len(nrow(C)) - 1L)
    if (is.null(colnames(C))) colnames(C) <- as.character(seq_len(ncol(C)) - 1L)
  }
  storage.mode(C) <- "double"
  C
}

.sc_wrap_triangle <- function(C, title, cumulative, basis = NULL, notes = character()) {
  t <- sc_table(as.data.frame(C, stringsAsFactors = FALSE), title = title, basis = basis, notes = notes, stage = "hard")
  attr(t, "scelo_triangle") <- TRUE
  attr(t, "cumulative") <- cumulative
  t
}

# A long claims file (has an origin-ish column) rather than a wide triangle.
.sc_looks_long <- function(df) is.data.frame(df) && !is.null(sc_infer(df, "origin", required = FALSE))

# Long file → triangle; anything already triangle-shaped passes through.
.sc_as_triangle <- function(tri) {
  if (is.data.frame(tri) && !.sc_is_triangle(tri) && .sc_looks_long(tri)) sc_triangle(tri) else tri
}

.sc_cum <- function(tri) {
  C <- .sc_tri_matrix(tri)
  if (sc_is_cumulative(tri)) C else .sc_cumulate(C)
}

#' Origin × development triangle from a long claims file
#'
#' Builds an origin × development triangle (a run-off triangle) from a long
#' claims file, one row per payment or movement. Each row's amount is added
#' into the cell for its origin period and its development lag (the number of
#' periods from the origin to the payment). Rows are read as INCREMENTAL
#' amounts by default and are accumulated along development. Cells after the
#' latest observed diagonal are `NA`; cells inside it with no claims are 0.
#' The engine works on development periods only: it never works development
#' out from calendar dates.
#'
#' The result is a `scelo_table` with the origins as rownames and the
#' development lags as column names (`"0"`, `"1"`, ...), carrying the
#' attributes `scelo_triangle = TRUE` and `cumulative`.
#'
#' @param df The claims file, a data frame with one row per amount. A triangle
#'   made by `sc_triangle()` or [sc_from_wide()] is returned unchanged.
#' @param origin Name of the column holding the origin period (accident,
#'   underwriting or policy year): a whole-number year, a date, or text that
#'   starts with a four-digit year. Left `NULL`, the first column named like
#'   `origin`, `origin_year`, `accident_year`, `ay`, `uw_year` or
#'   `underwriting_year` is used.
#' @param dev Name of the column holding the development lag as a whole
#'   number of periods (0 = the origin period itself). Left `NULL`, the first
#'   column named like `development`, `dev`, `dev_period`,
#'   `development_year`, `lag` or `delay` is used; if the file has none,
#'   `payment` is used instead.
#' @param value Name of the column holding the amount to sum. Left `NULL`,
#'   the first column named like `paid`, `incurred`, `paid_amount`, `claims`,
#'   `amount` or `loss` is used, in that order: a file with both `paid` and
#'   `incurred` gives a paid triangle unless you pass `value = "incurred"`.
#' @param payment Name of the column holding the calendar period of the
#'   payment, for a file with no lag column: lag = payment period − origin
#'   period. Left `NULL`, columns named like `payment_year`, `calendar_year`
#'   or `paid_year` are tried.
#' @param cumulative `TRUE` (the default) returns a cumulative triangle (each
#'   cell is the total up to that lag); `FALSE` returns an incremental one
#'   (the amount in that lag alone).
#' @param incremental_input `TRUE` (the default) when each row of the file is
#'   the amount for its own period (the usual transaction extract); `FALSE`
#'   when the file already holds cumulative figures per origin and lag.
#' @return A `scelo_table` triangle: one row per origin period (rownames),
#'   one column per development lag (`"0"`, `"1"`, ...). The notes say how
#'   many rows were summed, how many were skipped (unreadable origin, lag or
#'   amount, or a negative lag) and where the lag came from.
#' @examples
#' tri <- sc_triangle(sc_sample("claims"))
#' tri
#' sc_triangle(sc_sample("claims"), cumulative = FALSE)
#' @export
sc_triangle <- function(df, origin = NULL, dev = NULL, value = NULL, payment = NULL, cumulative = TRUE, incremental_input = TRUE) {
  if (.sc_is_triangle(df)) return(df)
  .sc_tool("sc_triangle", Filter(Negate(is.null), list(origin = origin, dev = dev, value = value, payment = payment, cumulative = cumulative, incremental_input = incremental_input)), df, {
    o <- sc_infer(df, "origin", origin)
    v <- sc_infer(df, "value", value, exclude = o)
    d <- NULL
    if (!is.null(dev) || is.null(payment)) d <- sc_infer(df, "development", dev, required = FALSE, exclude = c(o, v))
    p <- NULL
    if (is.null(d)) {
      p <- sc_infer(df, "payment", payment, required = FALSE, exclude = c(o, v))
      if (is.null(p)) stop("need a development-lag column (dev=) or a payment-period column (payment=)", call. = FALSE)
    }
    origins <- .sc_period(df[[o]])
    vals <- .sc_as_num(df[[v]])
    lags <- if (!is.null(d)) round(.sc_as_num(df[[d]])) else .sc_period(df[[p]]) - origins
    keep <- !is.na(origins) & !is.na(vals) & !is.na(lags) & lags >= 0
    skipped <- sum(!keep)
    if (!any(keep)) stop("no (origin, development, value) triples could be read", call. = FALSE)
    og <- origins[keep]
    lg <- as.integer(lags[keep])
    orig_levels <- sort(unique(og))
    lag_levels <- seq(min(lg), max(lg))
    wide <- tapply(vals[keep], list(factor(og, levels = orig_levels), factor(lg, levels = lag_levels)), sum)
    arr <- matrix(as.numeric(wide), length(orig_levels), length(lag_levels))
    # Fill inside the observed region with 0 (no claims that period), leave the future NA.
    latest <- max(og + lg)
    arr[is.na(arr) & outer(orig_levels, lag_levels, "+") <= latest] <- 0
    if (incremental_input && cumulative) {
      arr <- .sc_cumulate(arr)
    } else if (!incremental_input && !cumulative) {
      arr <- .sc_decumulate(arr)
    }
    dimnames(arr) <- list(as.character(orig_levels), as.character(lag_levels))
    notes <- c(
      sprintf("%d origin periods × %d development lags, summed from %s rows%s. Input rows treated as %s amounts.", nrow(arr), ncol(arr), format(nrow(df), big.mark = ","),
              if (skipped) sprintf(" (%d rows skipped: unreadable origin / lag / value)", skipped) else "", if (incremental_input) "incremental" else "cumulative"),
      if (!is.null(p)) sprintf("Development lag = %s − %s.", p, o) else sprintf("Development lag read from `%s`.", d)
    )
    .sc_wrap_triangle(arr, title = sprintf("%s triangle · %s by %s × development", if (cumulative) "Cumulative" else "Incremental", v, o),
                      cumulative = cumulative, basis = sprintf("%s · %s × dev", v, o), notes = notes)
  })
}

#' Wrap an already-wide triangle
#'
#' Marks a triangle you already hold in wide form (one row per origin, one
#' column per development lag) as a Scelo triangle. Use it when the triangle
#' comes from a spreadsheet or a matrix rather than from a long claims file
#' (for that, use [sc_triangle()]). The figures are not changed; the result
#' is what [sc_chain_ladder()], [sc_mack()], [sc_bf()], [sc_cape_cod()] and
#' [sc_bootstrap()] take.
#'
#' @param data The figures, `NA` in the cells that are not yet observed: a
#'   numeric matrix, a list of row vectors, or a data frame. A data frame
#'   keeps its column labels when every one is a whole number (`"dev 1"`
#'   reads as 1) and is otherwise relabelled 0, 1, 2, ... in order; a column
#'   named like an origin (`origin`, `accident_year`, ...) supplies the
#'   origin labels and is taken out of the figures.
#' @param origins Origin labels, one per row. Left `NULL`, they come from the
#'   data frame's origin column or rownames, the matrix's rownames, or
#'   0, 1, 2, ...
#' @param cumulative States what the figures are: `TRUE` (the default) for
#'   cumulative amounts, `FALSE` for incremental ones. Nothing is converted.
#' @return A `scelo_table` triangle (rownames: origins; columns: development
#'   lags `"0"`, `"1"`, ...).
#' @examples
#' sc_from_wide(rbind(c(100, 150, 175), c(110, 160, NA), c(120, NA, NA)), origins = 2019:2021)
#' @export
sc_from_wide <- function(data, origins = NULL, cumulative = TRUE) {
  if (is.data.frame(data)) {
    df <- data
    if (is.null(origins)) {
      oc <- sc_find_column(names(df), SC_COLUMN_ALIASES$origin)
      if (!is.null(oc)) {
        origins <- df[[oc]]
        df[[oc]] <- NULL
      } else {
        origins <- if (.row_names_info(df) < 0) seq_len(nrow(df)) - 1L else rownames(df)
      }
    }
    labels <- sub("^[dev ]+", "", as.character(names(df)))
    if (!all(grepl("^[0-9]+$", labels))) labels <- as.character(seq_len(ncol(df)) - 1L)
    C <- as.matrix(df)
  } else {
    C <- if (is.list(data)) do.call(rbind, lapply(data, as.numeric)) else as.matrix(data)
    if (is.null(origins)) origins <- if (!is.null(rownames(C))) rownames(C) else seq_len(nrow(C)) - 1L
    labels <- as.character(seq_len(ncol(C)) - 1L)
  }
  if (length(origins) != nrow(C)) stop(sprintf("origins must have one label per row (%d), got %d", nrow(C), length(origins)), call. = FALSE)
  storage.mode(C) <- "double"
  dimnames(C) <- list(as.character(origins), labels)
  .sc_wrap_triangle(C, title = sprintf("%s triangle", if (cumulative) "Cumulative" else "Incremental"), cumulative = cumulative)
}

#' Cumulative and incremental triangles
#'
#' `sc_is_cumulative()` tells whether a triangle holds cumulative amounts
#' (each cell is the total up to that lag) or incremental ones (the amount in
#' that lag alone). `sc_to_incremental()` converts a cumulative triangle to
#' an incremental one, and `sc_to_cumulative()` the other way, by taking
#' differences or running totals along development.
#'
#' @param tri A triangle: rows are origin periods, columns are development
#'   lags, `NA` where a cell is not yet observed. One made by [sc_triangle()]
#'   or [sc_from_wide()] answers from the form it was built in; a plain data
#'   frame or matrix is judged cumulative when no row ever decreases from one
#'   lag to the next.
#' @return `sc_is_cumulative()`: `TRUE` for cumulative, `FALSE` for
#'   incremental. `sc_to_incremental()` and `sc_to_cumulative()`: a
#'   `scelo_table` triangle in the form asked for (the input itself when it
#'   is already in that form).
#' @examples
#' tri <- sc_triangle(sc_sample("claims"))
#' sc_is_cumulative(tri)
#' sc_to_incremental(tri)
#' @export
sc_is_cumulative <- function(tri) {
  if (.sc_is_triangle(tri)) return(isTRUE(attr(tri, "cumulative") %||% TRUE))
  C <- .sc_tri_matrix(tri)
  if (ncol(C) < 2) return(TRUE)
  d <- C[, -1, drop = FALSE] - C[, -ncol(C), drop = FALSE]
  d <- d[is.finite(d)]
  !length(d) || min(d) >= 0
}

#' @rdname sc_is_cumulative
#' @export
sc_to_incremental <- function(tri) {
  if (!sc_is_cumulative(tri)) return(tri)
  .sc_wrap_triangle(.sc_decumulate(.sc_tri_matrix(tri)), title = "Incremental triangle", cumulative = FALSE)
}

#' @rdname sc_is_cumulative
#' @export
sc_to_cumulative <- function(tri) {
  if (sc_is_cumulative(tri)) return(tri)
  .sc_wrap_triangle(.sc_cumulate(.sc_tri_matrix(tri)), title = "Cumulative triangle", cumulative = TRUE)
}

#' Latest diagonal
#'
#' Reads the latest diagonal of a triangle: the most recent cumulative amount
#' of each origin (the paid- or incurred-to-date).
#' @param tri A triangle (see [sc_triangle()] and [sc_from_wide()]), a numeric
#'   matrix, or a long claims file, which is turned into a triangle first. An
#'   incremental triangle is accumulated first.
#' @return A named numeric vector, one value per origin (`NA` for an origin
#'   with no observed cell).
#' @examples
#' sc_latest_diagonal(sc_triangle(sc_sample("claims")))
#' @export
sc_latest_diagonal <- function(tri) {
  tri <- .sc_as_triangle(tri)
  C <- .sc_cum(tri)
  pr <- .sc_project(C, rep(1, max(ncol(C) - 1L, 0L)))
  stats::setNames(pr$latest, rownames(C))
}

# ── development factors ─────────────────────────────────────────────────────

# Age-to-age factors with Mack's σ² and the column volumes S_k.
.sc_factors <- function(C, average = "volume", n_periods = NULL) {
  average <- tolower(as.character(average)[1])
  if (!average %in% c("volume", "simple", "regression")) stop(sprintf("average must be one of 'volume', 'simple', 'regression', not '%s'", average), call. = FALSE)
  n_d <- ncol(C)
  m <- max(n_d - 1L, 0L)
  f <- rep(1, m)
  sig2 <- numeric(m)
  S <- numeric(m)
  nk <- integer(m)
  for (k in seq_len(m)) {
    a <- C[, k]
    b <- C[, k + 1L]
    ok <- which(is.finite(a) & is.finite(b) & a != 0)
    if (!is.null(n_periods) && length(ok) > n_periods) ok <- ok[seq(length(ok) - n_periods + 1L, length(ok))]
    if (!length(ok)) next
    a <- a[ok]
    b <- b[ok]
    f[k] <- switch(average, simple = mean(b / a), regression = sum(a * b) / sum(a * a), sum(b) / sum(a))
    S[k] <- sum(a)
    nk[k] <- length(ok)
    if (length(ok) >= 2) sig2[k] <- sum(a * (b / a - f[k])^2) / (length(ok) - 1)
  }
  # Mack's tail σ² convention for the last factor when it has < 2 observations
  for (k in seq_len(m)) {
    if (nk[k] < 2) {
      if (k >= 3 && sig2[k - 2] > 0) {
        sig2[k] <- min(sig2[k - 1]^2 / sig2[k - 2], sig2[k - 2], sig2[k - 1])
      } else if (k >= 2) {
        sig2[k] <- sig2[k - 1]
      }
    }
  }
  list(f = f, sigma2 = sig2, S = S, n = nk)
}

# Latest, last observed column (1-based), cdf and ultimate per origin under factors f (with tail).
.sc_project <- function(C, f, tail_factor = 1) {
  n_o <- nrow(C)
  cdf_ <- rev(cumprod(rev(c(f, tail_factor))))
  fin <- is.finite(C)
  last_k <- rep(1L, n_o)
  latest <- rep(NA_real_, n_o)
  for (i in seq_len(n_o)) {
    w <- which(fin[i, ])
    if (length(w)) {
      last_k[i] <- w[length(w)]
      latest[i] <- C[i, last_k[i]]
    }
  }
  list(latest = latest, last_k = last_k, cdf = cdf_, ult = latest * cdf_[last_k])
}

.sc_dev_names <- function(devs) sprintf("%s→%s", devs[-length(devs)], devs[-1])

#' Age-to-age factors
#'
#' Tabulates the age-to-age (ATA) factors of a triangle: for each origin, the
#' ratio of each cumulative amount to the one a lag earlier,
#' C(o,k+1) / C(o,k). The individual ratios show how each origin developed;
#' the two average rows under them are the link ratios a chain ladder would
#' select.
#' @param tri A triangle (see [sc_triangle()] and [sc_from_wide()]), a numeric
#'   matrix, or a long claims file, which is turned into a triangle first. An
#'   incremental triangle is accumulated first.
#' @return A `scelo_table` with one row per origin (rownames) and one column
#'   per development step (`0→1`, `1→2`, ...), `NA` where either cell is
#'   missing or the earlier one is 0, followed by the rows `volume-weighted`
#'   (Σ C(o,k+1) / Σ C(o,k)) and `simple average` (the mean of the ratios).
#' @examples
#' sc_ata(sc_triangle(sc_sample("claims")))
#' @export
sc_ata <- function(tri) {
  tri <- .sc_as_triangle(tri)
  C <- .sc_cum(tri)
  n_d <- ncol(C)
  if (n_d < 2) stop("a triangle needs at least two development lags for age-to-age factors", call. = FALSE)
  a <- C[, -n_d, drop = FALSE]
  b <- C[, -1, drop = FALSE]
  R <- b / a
  R[!(is.finite(a) & is.finite(b) & a != 0)] <- NA_real_
  out <- rbind(R, `volume-weighted` = .sc_factors(C, "volume")$f, `simple average` = .sc_factors(C, "simple")$f)
  colnames(out) <- .sc_dev_names(colnames(C))
  sc_table(as.data.frame(out, stringsAsFactors = FALSE), title = "Age-to-age factors", stage = "hard")
}

#' Link ratios and cumulative development factors
#'
#' `sc_ldf()` selects the loss development factors (LDFs, also called link
#' ratios) of a triangle: factor f_k takes a cumulative amount from lag k to
#' lag k+1. `sc_cdf()` computes the cumulative development factors (CDFs):
#' CDF_k is the product of the LDFs from lag k onward, tail included, so
#' ultimate = latest amount × CDF at the origin's latest lag, and 1 / CDF is
#' the share already developed.
#' @param tri A triangle (see [sc_triangle()] and [sc_from_wide()]), a numeric
#'   matrix, or a long claims file, which is turned into a triangle first. An
#'   incremental triangle is accumulated first.
#' @param average How each link ratio (the factor from one development lag to
#'   the next) is averaged over the origins: `"volume"` (the default), the
#'   volume-weighted classical chain-ladder factor f_k = Σ C(o,k+1) / Σ C(o,k);
#'   `"simple"`, the plain mean of the individual ratios C(o,k+1) / C(o,k);
#'   or `"regression"`, least squares through the origin,
#'   Σ C(o,k)·C(o,k+1) / Σ C(o,k)². Any other value is refused.
#' @param n_periods Use only the latest `n_periods` origins that have both
#'   cells for each factor (for example 3 for a three-year average). Left
#'   `NULL`, all origins are used.
#' @param tail_factor Factor for development beyond the last lag of the
#'   triangle (1 = the oldest origin is fully developed). [sc_tail()]
#'   estimates one from the pattern of the link ratios.
#' @return A named numeric vector. `sc_ldf()`: one factor per development
#'   step (`0→1`, `1→2`, ...) and a last entry `tail` holding `tail_factor`.
#'   `sc_cdf()`: named by development lag, the factor to ultimate from that
#'   lag (the last lag carries `tail_factor`).
#' @examples
#' tri <- sc_triangle(sc_sample("claims"))
#' sc_ldf(tri)
#' sc_cdf(tri)
#' @export
sc_ldf <- function(tri, average = "volume", n_periods = NULL, tail_factor = 1) {
  tri <- .sc_as_triangle(tri)
  C <- .sc_cum(tri)
  f <- .sc_factors(C, average, n_periods)$f
  stats::setNames(c(f, tail_factor), c(if (ncol(C) >= 2) .sc_dev_names(colnames(C)) else character(), "tail"))
}

#' @rdname sc_ldf
#' @export
sc_cdf <- function(tri, average = "volume", n_periods = NULL, tail_factor = 1) {
  tri <- .sc_as_triangle(tri)
  f <- unname(sc_ldf(tri, average, n_periods, tail_factor))
  cdf_ <- rev(cumprod(rev(f)))
  stats::setNames(cdf_, colnames(.sc_tri_matrix(tri))[seq_along(cdf_)])
}

# ── result type ─────────────────────────────────────────────────────────────

.sc_reserving <- function(method, table, ibnr, ultimate, latest, factors = numeric(), cdf = numeric(), se = NULL, cv = NULL, detail = list()) {
  structure(list(method = method, table = table, ibnr = ibnr, ultimate = ultimate, latest = latest, factors = factors, cdf = cdf, se = se, cv = cv, detail = detail),
            class = c("scelo_reserving", "list"))
}

#' Reserving results
#'
#' Holds what a reserving method returns: the per-origin table and the book
#' totals. [sc_chain_ladder()], [sc_mack()], [sc_bf()], [sc_cape_cod()] and
#' [sc_bootstrap()] all return a `scelo_reserving` list with these elements:
#'
#' - `method`: `"chain-ladder"`, `"mack"`, `"bornhuetter-ferguson"`,
#'   `"cape-cod"` or `"bootstrap"`;
#' - `table`: a `scelo_table` with one row per origin and a `total` row:
#'   `origin`, `latest` (cumulative amount to date), `cdf` (cumulative
#'   development factor to ultimate at the origin's latest lag),
#'   `pct_developed` (1 / cdf), `ultimate`, `ibnr`, plus the method's own
#'   columns;
#' - `ibnr`: the total reserve, ultimate − latest summed over the origins;
#' - `ultimate`, `latest`: the totals of the ultimates and of the latest
#'   diagonal;
#' - `factors`: the selected link ratios, one per development step;
#' - `cdf`: the cumulative development factors to ultimate, one per lag;
#' - `se`, `cv`: the standard error of the total reserve and its coefficient
#'   of variation (se / ibnr), for the methods that give one (Mack,
#'   bootstrap), otherwise `NULL`;
#' - `detail`: the method's working figures (see each method).
#'
#' IBNR (incurred but not reported) here means ultimate minus the latest
#' diagonal: on a paid triangle that is the whole outstanding reserve, on an
#' incurred triangle it is the pure IBNR. Printing shows a headline, then
#' the table; `summary()` gives the headline figures as a one-row data frame.
#'
#' @param x,object A `scelo_reserving` result.
#' @param ... Passed on to the table's print method; ignored by `summary()`.
#' @return `print()` returns `x` invisibly; `summary()` a one-row data frame
#'   with `method`, `latest`, `ultimate`, `ibnr` and, where the method has
#'   one, `se` and `cv`.
#' @name scelo_reserving
#' @examples
#' cl <- sc_chain_ladder(sc_sample("claims"))
#' cl
#' summary(cl)
NULL

#' @rdname scelo_reserving
#' @export
print.scelo_reserving <- function(x, ...) {
  head <- sprintf("%s: IBNR %s · ultimate %s · latest %s", x$method, .sc_thousands(x$ibnr), .sc_thousands(x$ultimate), .sc_thousands(x$latest))
  if (!is.null(x$se)) head <- paste0(head, sprintf(" · SE %s (CV %s)", .sc_thousands(x$se), if (is.null(x$cv) || is.na(x$cv)) "NA" else sprintf("%.1f%%", 100 * x$cv)))
  cat(head, "\n", sep = "")
  print(x$table, ...)
  invisible(x)
}

#' @rdname scelo_reserving
#' @export
summary.scelo_reserving <- function(object, ...) {
  s <- data.frame(method = object$method, latest = object$latest, ultimate = object$ultimate, ibnr = object$ibnr, stringsAsFactors = FALSE)
  if (!is.null(object$se)) {
    s$se <- object$se
    s$cv <- if (is.null(object$cv)) NA_real_ else object$cv
  }
  s
}

# Per-origin reserve table with a "total" row (column sums, NA-skipping).
.sc_res_table <- function(idx, latest, ult, extra = NULL, last_k = NULL, cdf_ = NULL) {
  out <- data.frame(origin = as.character(idx), latest = latest, ultimate = ult, ibnr = ult - latest, stringsAsFactors = FALSE)
  if (!is.null(last_k) && !is.null(cdf_)) {
    out <- data.frame(origin = out$origin, latest = out$latest, cdf = cdf_[last_k], pct_developed = 1 / cdf_[last_k], ultimate = out$ultimate, ibnr = out$ibnr, stringsAsFactors = FALSE)
  }
  for (nm in names(extra)) out[[nm]] <- extra[[nm]]
  total <- out[1, , drop = FALSE]
  total$origin <- "total"
  for (nm in names(out)[-1]) total[[nm]] <- if (nm %in% c("cdf", "pct_developed")) NA_real_ else .sc_nansum(out[[nm]])
  out <- rbind(out, total)
  rownames(out) <- NULL
  out
}

# ── methods ─────────────────────────────────────────────────────────────────

#' Chain ladder
#'
#' Projects a triangle to ultimate with the chain-ladder method and gives the
#' reserve per origin. The link ratio of each development step is averaged
#' over the origins, the ratios are multiplied into a cumulative development
#' factor (CDF) per lag, and each origin's ultimate is its latest cumulative
#' amount times the CDF at its latest lag. The reserve, shown as IBNR
#' (incurred but not reported), is ultimate − latest.
#' @param tri The triangle (see [sc_triangle()] and [sc_from_wide()]),
#'   cumulative or incremental, or a numeric matrix with origins in rows and
#'   development lags in columns. A long claims file is also accepted: it is
#'   turned into a triangle first with `sc_triangle(tri)` and its inferred
#'   columns.
#' @param average How each link ratio (the factor from one development lag to
#'   the next) is averaged over the origins: `"volume"` (the default), the
#'   volume-weighted classical chain-ladder factor f_k = Σ C(o,k+1) / Σ C(o,k);
#'   `"simple"`, the plain mean of the individual ratios C(o,k+1) / C(o,k);
#'   or `"regression"`, least squares through the origin,
#'   Σ C(o,k)·C(o,k+1) / Σ C(o,k)². Any other value is refused.
#' @param n_periods Use only the latest `n_periods` origins that have both
#'   cells for each link ratio. Left `NULL`, all origins are used.
#' @param tail_factor Factor for development beyond the last lag of the
#'   triangle (1 = the oldest origin is fully developed). [sc_tail()]
#'   estimates one from the pattern of the link ratios.
#' @return A [scelo_reserving] result (method `"chain-ladder"`). Its `table`
#'   has one row per origin and a `total` row, with `origin`, `latest`,
#'   `cdf`, `pct_developed`, `ultimate` and `ibnr`; `factors` holds the link
#'   ratios, `cdf` the factors to ultimate, and `detail` Mack's `sigma2` and
#'   the column volumes `S`.
#' @examples
#' sc_chain_ladder(sc_sample("claims"))
#' @export
sc_chain_ladder <- function(tri, average = "volume", n_periods = NULL, tail_factor = 1) {
  .sc_tool("sc_chain_ladder", Filter(Negate(is.null), list(average = average, n_periods = n_periods, tail_factor = tail_factor)), tri, {
    tri <- .sc_as_triangle(tri)
    C <- .sc_cum(tri)
    fx <- .sc_factors(C, average, n_periods)
    pr <- .sc_project(C, fx$f, tail_factor)
    basis <- paste0(sprintf("%s-weighted link ratios", average), if (!is.null(n_periods)) sprintf(" · last %s", format(n_periods)) else "",
                    if (tail_factor != 1) sprintf(" · tail %s", format(tail_factor)) else "")
    table <- sc_table(.sc_res_table(rownames(C), pr$latest, pr$ult, last_k = pr$last_k, cdf_ = pr$cdf), title = "Chain ladder", basis = basis, stage = "hard",
                      notes = "f_k = Σ C(o,k+1) / Σ C(o,k) over origins with both cells; CDF_k = Π f_j (j ≥ k); ultimate = latest × CDF.")
    .sc_reserving("chain-ladder", table, .sc_nansum(pr$ult - pr$latest), .sc_nansum(pr$ult), .sc_nansum(pr$latest), fx$f, pr$cdf,
                  detail = list(sigma2 = fx$sigma2, S = fx$S))
  })
}

#' Mack chain ladder
#'
#' Runs the chain ladder with Mack's (1993) standard error: the same reserve,
#' plus how uncertain it is. The point estimate is the chain ladder's. The
#' mean squared error (MSE) of each origin's reserve adds process error and
#' parameter (estimation) error; the total also carries the covariance
#' between origins that share the same estimated factors. SE (standard
#' error) = √MSE and CV (coefficient of variation) = SE / IBNR (incurred but
#' not reported, the reserve).
#'
#' σ̂²_k = Σ C(o,k)(C(o,k+1)/C(o,k) − f̂_k)² / (n_k − 1); where a step has
#' fewer than two observations σ² uses Mack's extrapolation
#' min(σ⁴_(k−1)/σ²_(k−2), σ²_(k−2), σ²_(k−1)). Mack's formula is derived for
#' `average = "volume"`; the tail factor adds no variance of its own.
#' @inheritParams sc_chain_ladder
#' @return A [scelo_reserving] result (method `"mack"`). Its `table` has the
#'   chain-ladder columns plus `se` (standard error of the reserve) and `cv`
#'   (se / ibnr); `se` and `cv` on the result are the total's, and `detail`
#'   holds `sigma2`, the column volumes `S` and `mse_by_origin`. ±1.96 × SE
#'   is a normal-approximation interval, not a tail quantile.
#' @examples
#' sc_mack(sc_sample("claims"))
#' @export
sc_mack <- function(tri, average = "volume", tail_factor = 1) {
  .sc_tool("sc_mack", list(average = average, tail_factor = tail_factor), tri, {
    tri <- .sc_as_triangle(tri)
    C <- .sc_cum(tri)
    n_o <- nrow(C)
    n_d <- ncol(C)
    fx <- .sc_factors(C, average)
    f <- fx$f
    sig2 <- fx$sigma2
    S <- fx$S
    pr <- .sc_project(C, f, tail_factor)
    latest <- pr$latest
    last_k <- pr$last_k
    cdf_ <- pr$cdf
    ult <- pr$ult
    # completed triangle Ĉ
    Chat <- C
    for (k in seq_len(n_d)[-1]) {
      rows <- last_k < k
      if (any(rows)) Chat[rows, k] <- Chat[rows, k - 1] * f[k - 1]
    }
    m <- n_d - 1L
    valid <- if (m > 0) f != 0 & S > 0 else logical()
    term <- ifelse(valid, sig2 / f^2, 0)
    mse_i <- numeric(n_o)
    if (m > 0) {
      K <- matrix(seq_len(m), n_o, m, byrow = TRUE)
      A <- Chat[, seq_len(m), drop = FALSE]
      T <- matrix(term, n_o, m, byrow = TRUE)
      Sm <- matrix(S, n_o, m, byrow = TRUE)
      V <- matrix(valid, n_o, m, byrow = TRUE)
      use <- K >= last_k & V & is.finite(A) & A != 0
      acc <- rowSums(ifelse(use, T * (1 / A + 1 / Sm), 0))
      mse_i <- ifelse(is.finite(ult), ult^2 * acc, 0)
    }
    total <- sum(mse_i)
    if (m > 0 && n_o > 1) {
      term2 <- ifelse(valid, term / S, 0)
      sfx <- c(rev(cumsum(rev(term2))), 0)  # sfx[k] = Σ_{j ≥ k} term2_j, sfx[n_d] = 0
      KK <- outer(last_k, last_k, pmax)
      U <- outer(ult, ult)
      U[!is.finite(U)] <- 0
      M <- matrix(sfx[KK], n_o, n_o)
      total <- total + sum(2 * U * M * upper.tri(M))
    }
    ibnr <- .sc_nansum(ult - latest)
    se <- sqrt(max(total, 0))
    se_i <- sqrt(pmax(mse_i, 0))
    res_i <- ult - latest
    cv_i <- ifelse(!is.na(res_i) & res_i > 0, se_i / ifelse(!is.na(res_i) & res_i > 0, res_i, 1), NA_real_)
    tab <- .sc_res_table(rownames(C), latest, ult, list(se = se_i, cv = cv_i), last_k, cdf_)
    tab$se[nrow(tab)] <- se
    tab$cv[nrow(tab)] <- if (ibnr != 0) se / ibnr else NA_real_
    table <- sc_table(tab, title = "Mack chain ladder", basis = sprintf("%s-weighted link ratios · Mack (1993) MSE", average), stage = "hard",
                      notes = "SE is the square root of Mack's MSE: process + estimation error per origin, plus the inter-origin covariance in the total. ±1.96·SE is a normal-approximation interval, not a tail quantile.")
    .sc_reserving("mack", table, ibnr, .sc_nansum(ult), .sc_nansum(latest), f, cdf_, se = se, cv = if (ibnr != 0) se / ibnr else NULL,
                  detail = list(sigma2 = sig2, S = S, mse_by_origin = mse_i))
  })
}

#' Bornhuetter–Ferguson
#'
#' Reserves a triangle with the Bornhuetter-Ferguson (BF) method: an a-priori
#' ultimate times the share still to develop. Reserve = a-priori ultimate ×
#' (1 − 1/CDF), where CDF is the chain-ladder cumulative development factor
#' at the origin's latest lag, so 1 − 1/CDF is the share of the ultimate not
#' yet reported. Unlike the chain ladder, the reserve does not move with the
#' latest diagonal, which steadies the young origins. The a-priori ultimate
#' per origin is taken from the first of these that is given: `apriori`;
#' `premium` × `elr`; otherwise the average chain-ladder ultimate of the
#' book, the same for every origin.
#' @inheritParams sc_chain_ladder
#' @param apriori The a-priori (expected) ultimate: one number used for every
#'   origin; a vector with one value per origin, oldest first; or the result
#'   of another method (for example `sc_chain_ladder(tri)`), whose per-origin
#'   ultimates are used.
#' @param premium Premium per origin, oldest first. Used only together with
#'   `elr`.
#' @param elr Expected loss ratio (ELR) as a fraction (0.7 = 70 %): the
#'   a-priori ultimate is `premium` × `elr`.
#' @return A [scelo_reserving] result (method `"bornhuetter-ferguson"`). Its
#'   `table` has the chain-ladder columns plus `apriori` (the a-priori
#'   ultimate used) and `pct_unreported` (1 − 1/cdf); here `ultimate` =
#'   latest + reserve. The basis line names where the a-priori came from; so
#'   does `detail$apriori_source`.
#' @examples
#' tri <- sc_triangle(sc_sample("claims"))
#' sc_bf(tri, apriori = sc_chain_ladder(tri))
#' sc_bf(tri, apriori = 500000)
#' @export
sc_bf <- function(tri, apriori = NULL, premium = NULL, elr = NULL, average = "volume", tail_factor = 1) {
  .sc_tool("sc_bf", Filter(Negate(is.null), list(apriori = apriori, premium = premium, elr = elr, average = average, tail_factor = tail_factor)), tri, {
    tri <- .sc_as_triangle(tri)
    C <- .sc_cum(tri)
    n_o <- nrow(C)
    fx <- .sc_factors(C, average)
    pr <- .sc_project(C, fx$f, tail_factor)
    if (inherits(apriori, "scelo_reserving")) {
      tab <- apriori$table
      prior <- as.numeric(tab$ultimate[tab$origin != "total"])
      source <- sprintf("%s ultimates", apriori$method)
    } else if (!is.null(apriori) && length(apriori) == 1) {
      prior <- rep(as.numeric(apriori), n_o)
      source <- "given a-priori"
    } else if (!is.null(apriori)) {
      prior <- as.numeric(apriori)
      source <- "given a-priori per origin"
    } else if (!is.null(premium) && !is.null(elr)) {
      prior <- as.numeric(premium) * as.numeric(elr)
      source <- sprintf("premium × ELR %.2f%%", 100 * elr)
    } else {
      prior <- rep(mean(pr$ult, na.rm = TRUE), n_o)
      source <- "book-average chain-ladder ultimate"
    }
    if (length(prior) != n_o) stop(sprintf("a-priori ultimates must have one value per origin (%d), got %d", n_o, length(prior)), call. = FALSE)
    pct_unrep <- 1 - 1 / pr$cdf[pr$last_k]
    res <- prior * pct_unrep
    ult <- pr$latest + res
    tab <- .sc_res_table(rownames(C), pr$latest, ult, list(apriori = prior, pct_unreported = pct_unrep), pr$last_k, pr$cdf)
    tab$pct_unreported[nrow(tab)] <- NA_real_
    table <- sc_table(tab, title = "Bornhuetter–Ferguson", basis = sprintf("a-priori: %s", source), stage = "hard",
                      notes = "Reserve = a-priori ultimate × (1 − 1/CDF): the expected unreported share of the prior, unmoved by the latest diagonal.")
    .sc_reserving("bornhuetter-ferguson", table, .sc_nansum(res), .sc_nansum(ult), .sc_nansum(pr$latest), fx$f, pr$cdf, detail = list(apriori_source = source))
  })
}

#' Cape Cod
#'
#' Reserves a triangle with the Cape Cod (Stanard-Bühlmann) method: one loss
#' ratio for the whole book, estimated from the triangle itself. The expected
#' loss ratio (ELR) is the claims to date over the premium "used up" so far:
#' ELR = Σ latest / Σ (premium / CDF), where CDF is the chain-ladder
#' cumulative development factor at each origin's latest lag. The reserve is
#' then Bornhuetter-Ferguson's with that ratio: premium × ELR × (1 − 1/CDF).
#' @inheritParams sc_chain_ladder
#' @param premium Premium per origin, oldest first, one value per row of the
#'   triangle.
#' @return A [scelo_reserving] result (method `"cape-cod"`). Its `table` has
#'   the chain-ladder columns plus `premium` and `used_premium` (premium /
#'   cdf); the basis line and `detail$elr` give the loss ratio found.
#' @examples
#' sc_cape_cod(sc_triangle(sc_sample("claims")), premium = rep(800000, 7))
#' @export
sc_cape_cod <- function(tri, premium, average = "volume", tail_factor = 1) {
  .sc_tool("sc_cape_cod", list(premium = premium, average = average, tail_factor = tail_factor), tri, {
    tri <- .sc_as_triangle(tri)
    C <- .sc_cum(tri)
    fx <- .sc_factors(C, average)
    pr <- .sc_project(C, fx$f, tail_factor)
    prem <- as.numeric(premium)
    if (length(prem) != nrow(C)) stop(sprintf("premium must have one value per origin (%d), got %d", nrow(C), length(prem)), call. = FALSE)
    used <- prem / pr$cdf[pr$last_k]
    elr <- .sc_nansum(pr$latest) / .sc_nansum(used)
    res <- prem * elr * (1 - 1 / pr$cdf[pr$last_k])
    ult <- pr$latest + res
    table <- sc_table(.sc_res_table(rownames(C), pr$latest, ult, list(premium = prem, used_premium = used), pr$last_k, pr$cdf), title = "Cape Cod", stage = "hard",
                      basis = sprintf("ELR %.2f%% from used-up premium", 100 * elr),
                      notes = "ELR = Σ latest / Σ (premium / CDF), one loss ratio for the book; reserve = premium × ELR × (1 − 1/CDF).")
    .sc_reserving("cape-cod", table, .sc_nansum(res), .sc_nansum(ult), .sc_nansum(pr$latest), fx$f, pr$cdf, detail = list(elr = elr))
  })
}

#' ODP bootstrap
#'
#' Simulates the distribution of the reserve by bootstrapping the triangle
#' (over-dispersed Poisson model, ODP, England & Verrall). The chain ladder
#' is fitted, the scaled Pearson residuals of the incremental amounts are
#' resampled with replacement to make `n` pseudo-triangles, each is refitted
#' by chain ladder and projected, and (with `process = TRUE`) every future
#' increment is drawn from a gamma distribution so that process error is
#' included as well as estimation error. The result is a full distribution
#' of the reserve, not only a standard error. No tail factor is applied.
#' Uses R's random number generator: `seed` makes a run reproducible (the
#' session's random state is restored afterwards).
#' @inheritParams sc_chain_ladder
#' @param n Number of simulated pseudo-triangles.
#' @param seed Seed for R's random number generator, so the same call gives
#'   the same figures; `NULL` continues the session's stream.
#' @param process `TRUE` (the default) adds process error (gamma draws with
#'   mean equal to the projected increment and variance φ × mean); `FALSE`
#'   leaves estimation error only.
#' @return A [scelo_reserving] result (method `"bootstrap"`). Its `table` has
#'   the chain-ladder columns plus `se` (standard deviation of the simulated
#'   reserve); here `ibnr` is the MEAN simulated reserve, so it is close to
#'   but not equal to the chain-ladder figure. `se` and `cv` on the result
#'   are the total's. `detail` holds `p5`, `p50`, `p75`, `p95` and `p99`
#'   (quantiles of the total reserve), `totals` (every simulated total),
#'   `by_origin` (simulations × origins) and `phi` (the dispersion φ).
#' @examples
#' sc_bootstrap(sc_triangle(sc_sample("claims")), n = 200, seed = 1)
#' @export
sc_bootstrap <- function(tri, n = 1000, seed = 42, process = TRUE, average = "volume") {
  .sc_tool("sc_bootstrap", Filter(Negate(is.null), list(n = n, seed = seed, process = process, average = average)), tri, {
    tri <- .sc_as_triangle(tri)
    C <- .sc_cum(tri)
    n_o <- nrow(C)
    n_d <- ncol(C)
    n <- as.integer(n)
    fx <- .sc_factors(C, average)
    f <- fx$f
    pr <- .sc_project(C, f)
    latest <- pr$latest
    last_k <- pr$last_k
    cdf_ <- pr$cdf
    K <- matrix(seq_len(n_d), n_o, n_d, byrow = TRUE)
    # fitted cumulative (backwards from ultimate) and incremental
    Chat <- outer(pr$ult, 1 / cdf_)
    Chat[K > last_k] <- NA_real_
    m_hat <- Chat - cbind(0, Chat[, -n_d, drop = FALSE])
    m_obs <- C - cbind(0, C[, -n_d, drop = FALSE])
    mask <- is.finite(m_obs) & is.finite(m_hat) & m_hat > 0
    res <- (m_obs[mask] - m_hat[mask]) / sqrt(m_hat[mask])
    n_obs <- sum(mask)
    dof <- max(n_obs - (n_o + n_d - 1), 1)
    phi <- sum(res^2) / dof
    res_adj <- res * sqrt(n_obs / dof)
    sqrt_mhat <- sqrt(m_hat[mask])
    obs_na <- !is.finite(C)
    future <- K[, -1, drop = FALSE] > last_k  # cell k+1 lies beyond the observed diagonal
    Ucum <- upper.tri(diag(n_d), diag = TRUE) * 1  # row cumsum as one matrix product
    by_origin <- matrix(0, n, n_o)
    .sc_with_seed(seed, {
      for (s in seq_len(n)) {
        m_star <- m_hat
        m_star[mask] <- m_hat[mask] + res_adj[sample.int(n_obs, n_obs, replace = TRUE)] * sqrt_mhat
        m_star[!is.finite(m_star)] <- 0
        C_star <- m_star %*% Ucum
        C_star[obs_na] <- NA_real_
        f_star <- .sc_factors(C_star, average)$f
        proj <- C_star
        for (k in seq_len(n_d - 1L)) {
          rows <- last_k <= k
          if (any(rows)) proj[rows, k + 1L] <- proj[rows, k] * f_star[k]
        }
        inc <- proj[, -1, drop = FALSE] - proj[, -n_d, drop = FALSE]
        inc[!future] <- 0
        if (process && phi > 0) {
          pos <- future & !is.na(inc) & inc > 0
          if (any(pos)) inc[pos] <- stats::rgamma(sum(pos), shape = inc[pos] / phi, scale = phi)
        }
        by_origin[s, ] <- rowSums(inc)
      }
    })
    totals <- rowSums(by_origin)
    ibnr <- mean(totals)
    se <- if (n > 1) stats::sd(totals) else 0
    q <- stats::quantile(totals, c(0.05, 0.5, 0.75, 0.95, 0.99), names = FALSE, type = 7)
    res_mean <- colMeans(by_origin)
    se_o <- if (n > 1) apply(by_origin, 2, stats::sd) else rep(0, n_o)
    tab <- .sc_res_table(rownames(C), latest, latest + res_mean, list(se = se_o), last_k, cdf_)
    tab$se[nrow(tab)] <- se
    table <- sc_table(tab, title = sprintf("ODP bootstrap · %s simulations", formatC(n, format = "d", big.mark = ",")), stage = "hard",
                      basis = paste0(sprintf("φ = %s", .sc_thousands(phi, 1)), if (process) " · gamma process error" else " · estimation error only"),
                      notes = c(sprintf("Total reserve p5 %s · p50 %s · p75 %s · p95 %s · p99 %s.", .sc_thousands(q[1]), .sc_thousands(q[2]), .sc_thousands(q[3]), .sc_thousands(q[4]), .sc_thousands(q[5])),
                                "Residuals are bias-adjusted Pearson residuals of the incremental ODP fit, resampled with replacement; each pseudo-triangle is refitted by chain ladder and projected with gamma process error."))
    .sc_reserving("bootstrap", table, ibnr, .sc_nansum(latest) + ibnr, .sc_nansum(latest), f, cdf_, se = se, cv = if (ibnr != 0) se / ibnr else NULL,
                  detail = list(totals = totals, phi = phi, p5 = q[1], p50 = q[2], p75 = q[3], p95 = q[4], p99 = q[5], by_origin = by_origin))
  })
}

#' Tail factor from the development pattern
#'
#' Estimates a tail factor: the development still to come after the last lag
#' of the triangle, extrapolated from the link ratios. A curve is fitted to
#' the link ratios that are above 1 and continued for `horizon` further
#' periods; the tail factor is the product of the extrapolated ratios. Pass
#' it as `tail_factor` to [sc_chain_ladder()], [sc_mack()], [sc_bf()] or
#' [sc_cape_cod()].
#' @param factors The link ratios in development order, for example
#'   `sc_ldf(tri)` or a result's `factors`. Ratios at or below 1 (and the
#'   `tail` entry of [sc_ldf()]) are left out of the fit.
#' @param method The curve fitted to f_k − 1, where k = 1, 2, ... counts the
#'   ratios kept: `"exponential"` (the default), exponential decay,
#'   ln(f_k − 1) = a + b·k; or `"power"`, inverse power,
#'   ln(f_k − 1) = a + b·ln k, a slower decay that gives a heavier tail. Any
#'   other value is refused.
#' @param n_fit Fit only the last `n_fit` ratios. Left `NULL`, all ratios
#'   above 1 are used.
#' @param horizon Number of further development periods to extrapolate over.
#' @return A single tail factor (1 when no ratio is above 1).
#' @examples
#' sc_tail(c(1.5, 1.2, 1.1, 1.05, 1.02))
#' @export
sc_tail <- function(factors, method = "exponential", n_fit = NULL, horizon = 50) {
  method <- tolower(as.character(method)[1])
  if (!method %in% c("exponential", "power")) stop(sprintf("method must be 'exponential' or 'power', not '%s'", method), call. = FALSE)
  f <- as.numeric(factors)
  f <- f[is.finite(f) & f > 1]
  if (!length(f)) return(1)
  if (!is.null(n_fit) && n_fit != 0) f <- utils::tail(f, n_fit)
  k <- as.numeric(seq_along(f))
  y <- log(f - 1)
  X <- cbind(1, if (method == "power") log(k) else k)
  beta <- .sc_lstsq(X, y)
  if (horizon < 1) return(1)
  kk <- length(f) + seq_len(horizon)
  Xk <- cbind(1, if (method == "power") log(kk) else kk)
  prod(1 + exp(as.vector(Xk %*% beta)))
}

#' Reserve summary in one line
#'
#' Runs the four reserving methods on a claims file (or a triangle) and sets
#' their answers side by side. Builds the triangle with [sc_triangle()], then
#' runs [sc_chain_ladder()], [sc_mack()], [sc_bf()] (Bornhuetter-Ferguson,
#' seeded with the chain-ladder ultimates) and [sc_bootstrap()]
#' (over-dispersed Poisson) with their defaults. IBNR (incurred but not
#' reported) is ultimate − latest.
#' @param df A long claims data frame, one row per amount (columns inferred
#'   as in [sc_triangle()]), or a triangle.
#' @param n_boot Number of bootstrap simulations.
#' @param seed Seed of the bootstrap; `NULL` continues the session's random
#'   stream.
#' @param ... Passed to [sc_triangle()] when `df` is a claims file: `origin`,
#'   `dev`, `value`, `payment`, `cumulative`, `incremental_input`.
#' @return A `scelo_table` with one row per method (`chain-ladder`, `mack`,
#'   `bornhuetter-ferguson`, `bootstrap`): `method`, `latest`, `ultimate`,
#'   `ibnr`, `se` and `cv` (standard error and coefficient of variation of
#'   the reserve; Mack and bootstrap only) and `p95` / `p99` (quantiles of
#'   the bootstrap reserve). The notes give the Mack ±1.96 × SE interval. The
#'   full results and the triangle are in `attr(, "results")` under
#'   `chain_ladder`, `mack`, `bf`, `bootstrap` and `triangle`.
#' @examples
#' sc_reserve(sc_sample("claims"), n_boot = 200)
#' @export
sc_reserve <- function(df, n_boot = 1000, seed = 42, ...) {
  .sc_tool("sc_reserve", Filter(Negate(is.null), list(n_boot = n_boot, seed = seed)), df, {
    tri <- if (.sc_is_triangle(df)) df else sc_triangle(df, ...)
    cl <- sc_chain_ladder(tri)
    mk <- sc_mack(tri)
    b <- sc_bf(tri, apriori = cl)
    bs <- sc_bootstrap(tri, n = n_boot, seed = seed)
    out <- data.frame(method = c(cl$method, mk$method, b$method, bs$method),
                      latest = c(cl$latest, mk$latest, b$latest, bs$latest),
                      ultimate = c(cl$ultimate, mk$ultimate, b$ultimate, bs$ultimate),
                      ibnr = c(cl$ibnr, mk$ibnr, b$ibnr, bs$ibnr),
                      se = c(NA_real_, mk$se, NA_real_, bs$se),
                      cv = c(NA_real_, mk$cv %||% NA_real_, NA_real_, bs$cv %||% NA_real_),
                      p95 = c(NA_real_, NA_real_, NA_real_, bs$detail$p95),
                      p99 = c(NA_real_, NA_real_, NA_real_, bs$detail$p99), stringsAsFactors = FALSE)
    t <- sc_table(out, title = "Reserve summary", basis = if (inherits(tri, "scelo_table")) attr(tri, "basis") else NULL, stage = "hard",
                  notes = c(sprintf("Triangle: %d origins × %d lags. Mack SE ±1.96 → [%s, %s]; bootstrap p95 %s.", nrow(tri), ncol(tri),
                                    .sc_thousands(mk$ibnr - 1.96 * mk$se), .sc_thousands(mk$ibnr + 1.96 * mk$se), .sc_thousands(bs$detail$p95)),
                            "Chain ladder and Mack share the point estimate; BF is seeded with the chain-ladder ultimates; the bootstrap is ODP with gamma process error."))
    attr(t, "results") <- list(chain_ladder = cl, mack = mk, bf = b, bootstrap = bs, triangle = tri)
    t
  })
}
