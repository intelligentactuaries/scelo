# Profiling: the column summary and the descriptive report, one definition.
#
# sc_profile(df) is the IDE's column-summary header (type, missing, unique,
# five-number summary, Tukey fences, outlier count, quintiles, top values,
# date range). sc_describe(df) is the descriptive report every Scelo surface
# prints: Bessel sd, type-7 quantiles, adjusted Fisher-Pearson G1 / G2 shape,
# Jarque-Bera normality, ranked by coefficient of variation. Both follow
# packages/scelo-core exactly, so a median printed here is the median the
# IDE prints for the same file.

.SC_DATE_SHAPE_RE <- "^([0-9]{4})[-/]([0-9]{2})[-/]([0-9]{2})([T ][^ ].*)?$"

.sc_is_missing <- function(v) is.na(v) | (is.character(v) & !is.na(v) & v == "")

.sc_num_or_na <- function(v) {
  # a cell as a number when it is one, or a strictly numeric string (as the IDE types it at import), else NA
  if (is.numeric(v)) return(v)
  if (is.logical(v)) return(rep(NA_real_, length(v)))
  s <- trimws(as.character(v))
  ok <- !is.na(s) & grepl(.SC_NUMERIC_STRING_RE, s) & !grepl("^[+-]?0[0-9]", s)
  out <- rep(NA_real_, length(s))
  out[ok] <- suppressWarnings(as.numeric(s[ok]))
  out[!is.finite(out)] <- NA_real_
  out
}

.sc_date_year <- function(s) {
  m <- regmatches(s, regexec(.SC_DATE_SHAPE_RE, s))
  vapply(m, function(g) {
    if (length(g) < 4) return(NA_integer_)
    mo <- as.integer(g[3]); d <- as.integer(g[4])
    if (is.na(mo) || mo < 1 || mo > 12 || is.na(d) || d < 1 || d > 31) NA_integer_ else as.integer(g[2])
  }, integer(1))
}

#' Scelo's type of a column
#'
#' Decides what kind of data a column holds, by Scelo's rules: number, date,
#' string or bool. Scelo types a column by what most of its cells are, not
#' by its R class alone, so a character column that is nearly all numbers is
#' still treated as numeric. Missing cells (`NA` or empty string) are
#' ignored.
#' @param col A vector (one column of a data frame).
#' @return One string:
#'   * `"bool"`: a logical vector.
#'   * `"number"`: a numeric vector, or a text vector in which at least
#'     80 % of the non-missing cells are numbers or number text (`"12"`,
#'     `"3.5"`; not `"007"`, `"R 12"` or `"12%"`).
#'   * `"date"`: a `Date` or `POSIXt` vector, or a text vector in which at
#'     least 80 % of a probe of up to 200 text cells (and at least 8) are
#'     ISO dates, year first: `2024-01-31` or `2024/01/31`, with or without
#'     a time. Other date layouts (`31/01/2024`) count as strings until
#'     [sc_clean()] parses them.
#'   * `"string"`: anything else, including a column with no values.
#' @examples
#' sc_column_type(c("1", "2", "3", "4", "n/a?"))
#' @export
sc_column_type <- function(col) {
  if (is.logical(col)) return("bool")
  if (is.numeric(col)) return("number")
  if (inherits(col, c("Date", "POSIXt"))) return("date")
  vals <- col[!.sc_is_missing(col)]
  if (!length(vals)) return("string")
  nums <- .sc_num_or_na(vals)
  if (sum(!is.na(nums)) / length(vals) >= 0.8) return("number")
  strs <- as.character(vals[is.character(vals) | is.factor(vals)])
  if (length(strs)) {
    stride <- max(1L, length(strs) %/% 200L)
    probe <- utils::head(strs[seq(1, length(strs), by = stride)], 200)
    if (length(probe) >= 8 && sum(!is.na(.sc_date_year(probe))) / length(probe) >= 0.8) return("date")
  }
  "string"
}

#' Type-7 quantile
#'
#' Computes one or more quantiles of a set of numbers (the median is the 0.5
#' quantile), ignoring missing and non-finite values. Uses the "type 7"
#' definition, the default in R, numpy and Excel's `PERCENTILE.INC`: the
#' values are sorted and the quantile is read at position (n - 1) * q,
#' interpolating linearly between neighbours. Every Scelo quartile, fence
#' and median is this quantile.
#' @param x A numeric vector. `NA` and infinite values are left out.
#' @param q The probability or probabilities wanted, each between 0 and 1
#'   (0.25 = lower quartile, 0.5 = median, 0.75 = upper quartile).
#' @return A numeric vector, one quantile per element of `q`; zeros when
#'   `x` has no usable number.
#' @examples
#' sc_quantile(c(1, 2, 3, 4), 0.5)
#' @export
sc_quantile <- function(x, q) {
  x <- as.numeric(x)
  x <- x[is.finite(x)]
  if (!length(x)) return(rep(0, length(q)))
  unname(stats::quantile(x, q, type = 7, names = FALSE))
}

#' Tukey box statistics
#'
#' Computes the numbers a box plot is drawn from: quartiles, whiskers,
#' fences and the outliers beyond them. This is Tukey's rule. The
#' interquartile range (IQR) is q3 - q1; the fences sit 1.5 IQR below q1 and
#' above q3; values outside the fences are outliers and the whiskers end at
#' the most extreme values inside them.
#'
#' When the IQR is 0 (at least half the values are identical) the fences
#' would fall on the quartiles and flag everything else, so no outliers are
#' reported and the whiskers span the whole range.
#' @param x A numeric vector. `NA` and infinite values are left out.
#' @return `NULL` when there is no usable number. Otherwise a list with `lo`
#'   and `hi` (the whisker ends), `q1`, `median`, `q3`, `lo_fence`,
#'   `hi_fence`, `iqr` and `outliers` (the sorted values outside the
#'   fences).
#' @examples
#' sc_box(c(1, 2, 3, 4, 100))$outliers
#' @export
sc_box <- function(x) {
  x <- sort(as.numeric(x)[is.finite(as.numeric(x))])
  if (!length(x)) return(NULL)
  qs <- sc_quantile(x, c(0.25, 0.5, 0.75))
  iqr <- qs[3] - qs[1]
  if (iqr == 0) return(list(lo = x[1], q1 = qs[1], median = qs[2], q3 = qs[3], hi = x[length(x)], lo_fence = qs[1], hi_fence = qs[3], iqr = 0, outliers = numeric()))
  lo_f <- qs[1] - 1.5 * iqr
  hi_f <- qs[3] + 1.5 * iqr
  inside <- x[x >= lo_f & x <= hi_f]
  list(lo = if (length(inside)) inside[1] else x[1], q1 = qs[1], median = qs[2], q3 = qs[3], hi = if (length(inside)) inside[length(inside)] else x[length(x)],
       lo_fence = lo_f, hi_fence = hi_f, iqr = iqr, outliers = x[x < lo_f | x > hi_f])
}

#' Tukey fences
#'
#' Computes the two cut-offs beyond which a value counts as an outlier: the
#' lower fence q1 - k * IQR and the upper fence q3 + k * IQR, where q1 and
#' q3 are the quartiles and IQR (the interquartile range) is q3 - q1.
#' @param x A numeric vector. `NA` and infinite values are left out.
#' @param k How many interquartile ranges beyond the quartiles the fences
#'   sit. 1.5 (the default) is the usual box-plot rule; 3 marks only "far
#'   out" values.
#' @return `c(lower fence, upper fence)`.
#' @examples
#' sc_fences(c(1, 2, 3, 4, 100))
#' @export
sc_fences <- function(x, k = 1.5) {
  qs <- sc_quantile(x, c(0.25, 0.75))
  c(qs[1] - k * (qs[2] - qs[1]), qs[2] + k * (qs[2] - qs[1]))
}

#' Interquartile range (type 7)
#'
#' Computes the interquartile range (IQR): the upper quartile minus the
#' lower quartile, the spread of the middle half of the data.
#' @param x A numeric vector. `NA` and infinite values are left out.
#' @return One number, q3 - q1, with the quartiles as [sc_quantile()]
#'   computes them (type 7).
#' @examples
#' sc_iqr(c(1, 2, 3, 4, 100))
#' @export
sc_iqr <- function(x) { qs <- sc_quantile(x, c(0.25, 0.75)); qs[2] - qs[1] }

.sc_moments <- function(x) {
  n <- length(x)
  mean <- mean(x)
  dev <- x - mean
  m2 <- mean(dev^2); m3 <- mean(dev^3); m4 <- mean(dev^4)
  sd <- if (n > 1) sqrt(m2 * n / (n - 1)) else 0
  g1 <- if (m2 > 0) m3 / m2^1.5 else NA_real_
  g2 <- if (m2 > 0) m4 / m2^2 - 3 else NA_real_
  skew <- if (!is.na(g1) && n > 2) sqrt(n * (n - 1)) / (n - 2) * g1 else NA_real_
  kurt <- if (!is.na(g2) && n > 3) (n - 1) / ((n - 2) * (n - 3)) * ((n + 1) * g2 + 6) else NA_real_
  jb <- if (!is.na(g1) && !is.na(g2) && n >= 8) { s <- n / 6 * (g1^2 + g2^2 / 4); c(s, exp(-s / 2)) } else c(NA_real_, NA_real_)
  list(mean = mean, sd = sd, skewness = skew, kurtosis = kurt, jb = jb[1], jb_p = jb[2])
}

#' Shape statistics
#'
#' @description
#' Three measures of the shape of a distribution.
#'
#' `sc_skew()` measures how lopsided it is: 0 for a symmetric distribution,
#' positive for a long right tail, negative for a long left tail. It is the
#' adjusted Fisher-Pearson sample skewness G1, the small-sample-corrected
#' figure that Excel's `SKEW`, SAS and `e1071::skewness(type = 2)` report.
#'
#' `sc_kurt()` measures how heavy the tails are compared with a normal
#' distribution (excess kurtosis: about 0 for a normal, positive for heavier
#' tails). It is the adjusted sample excess kurtosis G2 (Excel's `KURT`,
#' SAS, `e1071::kurtosis(type = 2)`).
#'
#' `sc_jarque_bera()` tests whether the numbers could have come from a
#' normal distribution (the Jarque-Bera test). The statistic is
#' n/6 * (g1^2 + g2^2 / 4), where g1 and g2 are the plain (unadjusted)
#' sample skewness and excess kurtosis; under normality it follows a
#' chi-square distribution with 2 degrees of freedom, which gives the
#' p-value. A small p-value (below 0.05, say) is evidence against normality.
#' @param x A numeric vector. `NA` and infinite values are left out.
#' @return `sc_skew()` and `sc_kurt()` one number (`NA` with fewer than 3 and
#'   4 values respectively, or when every value is the same);
#'   `sc_jarque_bera()` a named vector `c(stat, p)` (`NA` with fewer than 8
#'   values).
#' @examples
#' sc_skew(c(1, 2, 3, 4, 100))
#' sc_kurt(c(1, 2, 3, 4, 100))
#' sc_jarque_bera(0:9)
#' @export
sc_skew <- function(x) .sc_moments(.sc_finite(x))$skewness

#' @rdname sc_skew
#' @export
sc_kurt <- function(x) .sc_moments(.sc_finite(x))$kurtosis

#' @rdname sc_skew
#' @export
sc_jarque_bera <- function(x) { m <- .sc_moments(.sc_finite(x)); c(stat = m$jb, p = m$jb_p) }

.sc_finite <- function(x) { v <- suppressWarnings(as.numeric(x)); v[is.finite(v)] }

.sc_profile_column <- function(col, name) {
  total <- length(col)
  miss <- .sc_is_missing(col)
  present <- col[!miss]
  type <- sc_column_type(col)
  meta <- list(column = name, type = type, count = total, missing = sum(miss), missing_pct = if (total) sum(miss) / total else 0,
               unique = length(unique(as.character(present))), mixed = NA_integer_, min = NA_real_, q1 = NA_real_, median = NA_real_, mean = NA_real_,
               q3 = NA_real_, max = NA_real_, lo_fence = NA_real_, hi_fence = NA_real_, outliers = NA_integer_, top_values = NA_character_,
               date_min = NA_character_, date_max = NA_character_)
  if (type == "number") {
    nums <- if (is.numeric(present)) present else .sc_num_or_na(present)
    mixed <- sum(is.na(nums))
    arr <- nums[is.finite(nums)]
    if (mixed > 0) meta$mixed <- mixed
    if (length(arr)) {
      b <- sc_box(arr)
      meta$min <- min(arr); meta$max <- max(arr); meta$mean <- mean(arr)
      meta$q1 <- b$q1; meta$median <- b$median; meta$q3 <- b$q3; meta$lo_fence <- b$lo_fence; meta$hi_fence <- b$hi_fence; meta$outliers <- length(b$outliers)
    }
  } else if (type == "date") {
    s <- if (inherits(present, "Date")) format(present) else as.character(present)
    ok <- s[!is.na(.sc_date_year(s))]
    if (length(ok)) { meta$date_min <- min(ok); meta$date_max <- max(ok) }
  } else {
    tv <- sort(table(as.character(present)), decreasing = TRUE)
    tv <- utils::head(tv, 8)
    meta$top_values <- paste(sprintf("%s (%d)", names(tv), as.integer(tv)), collapse = ", ")
  }
  meta
}

#' Per-column summary
#'
#' Summarises every column of a data frame in one row: its type, how much
#' is missing, how many distinct values, and its distribution. The first
#' thing to run on a new extract. It gives the same figures Scelo IDE shows
#' above each column: for numbers the five-number summary (min, lower
#' quartile, median, upper quartile, max), the mean, the Tukey outlier
#' fences and how many values lie outside them; for text and logical columns
#' the most common values; for dates the range.
#' @param df A data frame, one column per variable.
#' @param columns Names of the columns to summarise. `NULL` (the default)
#'   takes every column.
#' @return A `scelo_table`, one row per column:
#'   * `column`: the column name.
#'   * `type`: `number`, `date`, `string` or `bool` (see
#'     [sc_column_type()]).
#'   * `count`: number of rows.
#'   * `missing`, `missing_pct`: missing cells (`NA` or empty string) as a
#'     count and as a share between 0 and 1.
#'   * `unique`: distinct non-missing values.
#'   * `mixed`: cells that are not numbers in a number-typed column
#'     (`"6+"`); every numeric figure leaves them out.
#'   * `min`, `q1`, `median`, `mean`, `q3`, `max`: the distribution of a
#'     numeric column.
#'   * `lo_fence`, `hi_fence`, `outliers`: the Tukey fences (q1 - 1.5 IQR
#'     and q3 + 1.5 IQR, IQR being the interquartile range q3 - q1) and the
#'     number of values outside them.
#'   * `top_values`: the most common values with their counts, up to 8
#'     (text and logical columns).
#'   * `date_min`, `date_max`: first and last date (date columns).
#'
#'   Figures that do not apply to a column are `NA`. The notes give the
#'   total of missing cells and name any column with `mixed` cells.
#' @examples
#' sc_profile(sc_sample("claims"))
#' @export
sc_profile <- function(df, columns = NULL) {
  .sc_tool("sc_profile", list(df = df), df, {
    cols <- columns %||% names(df)
    metas <- lapply(cols, function(c) .sc_profile_column(df[[c]], c))
    out <- do.call(rbind, lapply(metas, function(m) as.data.frame(m, stringsAsFactors = FALSE)))
    notes <- character()
    nmiss <- sum(out$missing)
    if (nmiss) notes <- c(notes, sprintf("%s missing cells across %d columns (null or empty string).", format(nmiss, big.mark = ","), sum(out$missing > 0)))
    mixed <- out$column[!is.na(out$mixed)]
    if (length(mixed)) notes <- c(notes, sprintf("Non-numeric residue in number-typed columns (%s): excluded from every numeric stat; see sc_clean.", paste(mixed, collapse = ", ")))
    sc_table(out, title = sprintf("profile · %s rows × %d columns", format(nrow(df), big.mark = ","), length(cols)), notes = notes)
  })
}

#' Descriptive statistics, ranked by coefficient of variation
#'
#' Computes descriptive statistics (mean, spread, quartiles, shape,
#' normality) for every numeric column, most variable column first. Rows are
#' ranked by the coefficient of variation (CV: standard deviation divided by
#' the absolute mean), so the columns that vary most relative to their own
#' size come first and a premium held in cents cannot outrank a loss ratio
#' merely because its numbers are bigger. Columns whose mean is about 0 (CV
#' undefined) come last, ordered by standard deviation. Logical, date and
#' text columns are skipped; number text in a text column is read as
#' numbers.
#' @param df A data frame.
#' @param columns Names of the columns to consider. `NULL` (the default)
#'   takes every column; the non-numeric ones are skipped.
#' @param top Keep only the first `top` rows of the ranking. `NULL` (the
#'   default) keeps all.
#' @return A `scelo_table`, one row per numeric column:
#'   * `column`: the column name.
#'   * `n`: number of usable (finite numeric) values.
#'   * `missing`, `missing_pct`: rows without a usable value, as a count and
#'     as a share between 0 and 1.
#'   * `mean`; `sd`: sample standard deviation (divisor n - 1); `se`:
#'     standard error of the mean, sd / sqrt(n); `cv`: coefficient of
#'     variation, sd / |mean|.
#'   * `min`, `q1`, `median`, `q3`, `max`; `iqr`: interquartile range,
#'     q3 - q1 (type-7 quantiles).
#'   * `skewness`: adjusted Fisher-Pearson G1; `kurtosis`: adjusted excess
#'     kurtosis G2 (see [sc_skew()]).
#'   * `jarque_bera`, `jb_p`: the Jarque-Bera normality statistic and its
#'     p-value (see [sc_jarque_bera()]; `NA` below 8 values).
#'
#'   The notes name the column with the widest relative spread and count
#'   the columns that are more than 10 % missing. It is an error when no
#'   numeric column is found.
#' @examples
#' sc_describe(sc_sample("claims"))
#' @export
sc_describe <- function(df, columns = NULL, top = NULL) {
  .sc_tool("sc_describe", list(df = df), df, {
    cols <- columns %||% names(df)
    total <- nrow(df)
    rows <- list()
    for (c in cols) {
      s <- df[[c]]
      if (is.logical(s) || inherits(s, c("Date", "POSIXt"))) next
      v <- if (is.numeric(s)) s else .sc_num_or_na(s)
      arr <- sort(v[is.finite(v)])
      n <- length(arr)
      if (!n) next
      m <- .sc_moments(arr)
      qs <- sc_quantile(arr, c(0.25, 0.5, 0.75))
      cv <- if (abs(m$mean) > 1e-12) m$sd / abs(m$mean) else NA_real_
      rows[[length(rows) + 1]] <- data.frame(column = c, n = n, missing = total - n, missing_pct = if (total) (total - n) / total else 0, mean = m$mean, sd = m$sd,
                                             se = m$sd / sqrt(n), cv = cv, min = arr[1], q1 = qs[1], median = qs[2], q3 = qs[3], max = arr[n], iqr = qs[3] - qs[1],
                                             skewness = m$skewness, kurtosis = m$kurtosis, jarque_bera = m$jb, jb_p = m$jb_p, stringsAsFactors = FALSE)
    }
    if (!length(rows)) stop("No numeric columns found: nothing to summarise.", call. = FALSE)
    out <- do.call(rbind, rows)
    out <- out[order(is.na(out$cv), -ifelse(is.na(out$cv), 0, out$cv), -out$sd), ]
    rownames(out) <- NULL
    if (!is.null(top)) out <- utils::head(out, top)
    lead <- out[1, ]
    notes <- c(sprintf("%d numeric columns profiled: sample moments (Bessel), type-7 quantiles, G1/G2 shape, Jarque-Bera normality.", nrow(out)),
               sprintf("Widest relative spread is `%s`%s: mean %.4g, sd %.4g, range [%.4g, %.4g].", lead$column, if (!is.na(lead$cv)) sprintf(" (CV %.2f)", lead$cv) else "", lead$mean, lead$sd, lead$min, lead$max))
    gappy <- sum(out$missing_pct > 0.1)
    if (gappy) notes <- c(notes, sprintf("%d column(s) are >10%% missing/non-numeric: worth resolving before any fit.", gappy))
    sc_table(out, title = sprintf("describe · %s rows", format(total, big.mark = ",")), notes = notes)
  })
}

#' Scelo types of every column
#'
#' Reports what kind of data each column of a data frame holds: number,
#' date, string or bool.
#' @param df A data frame.
#' @return A character vector named by column, each value one of
#'   `"number"`, `"date"`, `"string"`, `"bool"` as [sc_column_type()] decides
#'   it.
#' @examples
#' sc_types(sc_sample("claims"))
#' @export
sc_types <- function(df) vapply(df, sc_column_type, character(1))

#' Missing cells per column, worst first
#'
#' Counts the missing cells in each column, worst column first. A cell is
#' missing when it is `NA` or an empty string.
#' @param df A data frame.
#' @return A data frame with one row per column of `df`: `column` (its
#'   name), `missing` (the count) and `pct` (the share of rows, between 0
#'   and 1), sorted by `missing` from most to least.
#' @examples
#' head(sc_missing(sc_sample("claims")), 3)
#' @export
sc_missing <- function(df) {
  m <- vapply(df, function(s) sum(.sc_is_missing(s)), numeric(1))
  out <- data.frame(column = names(df), missing = m, pct = if (nrow(df)) m / nrow(df) else 0, stringsAsFactors = FALSE)
  out <- out[order(-out$missing), ]
  rownames(out) <- NULL
  out
}

#' One- or two-way frequency table (Stata's tab)
#'
#' Counts the rows for each value of a column, or for each combination of
#' two columns.
#' @param df A data frame.
#' @param col The column to tabulate (the rows of the table).
#' @param by A second column to cross it with (the columns of the table).
#'   `NULL` (the default) gives a one-way table of `col` alone.
#' @param pct For a two-way table: `FALSE` (the default) gives counts with
#'   a `Sum` row and column of totals; `TRUE` gives row percentages (each
#'   row adds to 100) without totals. A one-way table always shows both the
#'   count and the percentage.
#' @return One-way: a data frame with the values of `col`, most frequent
#'   first (missing cells counted as a value of their own), `count` and
#'   `pct` (percentage of all rows, 0 to 100). Two-way: a `table` with one
#'   row per value of `col` and one column per value of `by` (rows with a
#'   missing value in either column are left out).
#' @examples
#' sc_tab(sc_sample("claims"), "line")
#' sc_tab(sc_sample("claims"), "line", "sex")
#' @export
sc_tab <- function(df, col, by = NULL, pct = FALSE) {
  for (c in c(col, by)) if (!c %in% names(df)) stop(sprintf('column "%s" is not in the data (have: %s)', c, paste(names(df), collapse = ", ")), call. = FALSE)
  if (is.null(by)) {
    t <- table(df[[col]], useNA = "ifany")
    t <- sort(t, decreasing = TRUE)
    out <- data.frame(value = names(t), count = as.integer(t), pct = 100 * as.integer(t) / sum(t), stringsAsFactors = FALSE)
    names(out)[1] <- col
    return(out)
  }
  ct <- table(df[[col]], df[[by]])
  if (pct) return(100 * prop.table(ct, 1))
  stats::addmargins(ct)
}

#' Correlation matrix of the numeric columns
#'
#' Computes the correlation between every pair of numeric columns. Only
#' numeric columns are used (logical and text columns are left out). Each
#' pair is correlated over the rows where both values are present.
#' @param df A data frame.
#' @param method Which correlation coefficient:
#'   * `"pearson"` (the default): the usual linear correlation.
#'   * `"spearman"`: rank correlation; picks up any monotone relationship
#'     and is not thrown by outliers.
#'   * `"kendall"`: Kendall's tau, a rank correlation based on concordant
#'     and discordant pairs.
#' @param min_abs Hide weak correlations: cells whose absolute value is
#'   below this become `NA`, so the strong ones stand out. 0 (the default)
#'   keeps everything.
#' @return A square matrix with the numeric column names on both axes and
#'   values between -1 and 1.
#' @examples
#' sc_corr(sc_sample("claims"), min_abs = 0.5)
#' @export
sc_corr <- function(df, method = "pearson", min_abs = 0) {
  c <- stats::cor(df[.sc_numeric_columns(df)], method = method, use = "pairwise.complete.obs")
  if (min_abs > 0) c[abs(c) < min_abs] <- NA
  c
}

#' Rows outside / inside the Tukey fences of a column
#'
#' `sc_outliers()` returns the rows whose value in one column is an outlier:
#' below q1 - k * IQR or above q3 + k * IQR (q1 and q3 the quartiles, IQR
#' the interquartile range q3 - q1; see [sc_fences()]). `sc_inliers()`
#' returns the rows it leaves behind. Rows where the value is missing or not
#' a number are never outliers, so the two together always give back every
#' row.
#' @param df A data frame.
#' @param col The numeric column to test.
#' @param k How many interquartile ranges beyond the quartiles a value must
#'   lie to count as an outlier. 1.5 (the default) is the usual box-plot
#'   rule; 3 keeps only the extreme ones.
#' @return A data frame: the rows of `df` (all columns) that are outliers
#'   (`sc_outliers()`) or are not (`sc_inliers()`).
#' @examples
#' nrow(sc_outliers(sc_sample("claims"), "paid"))
#' nrow(sc_inliers(sc_sample("claims"), "paid"))
#' @export
sc_outliers <- function(df, col, k = 1.5) {
  f <- sc_fences(df[[col]], k)
  v <- suppressWarnings(as.numeric(df[[col]]))
  df[!is.na(v) & (v < f[1] | v > f[2]), , drop = FALSE]
}

#' @rdname sc_outliers
#' @export
sc_inliers <- function(df, col, k = 1.5) {
  f <- sc_fences(df[[col]], k)
  v <- suppressWarnings(as.numeric(df[[col]]))
  df[!(!is.na(v) & (v < f[1] | v > f[2])), , drop = FALSE]
}
