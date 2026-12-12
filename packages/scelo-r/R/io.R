# Loading and saving: the soft-data intake, with Scelo's typing rules.
#
# sc_load(path) reads CSV / TSV / TXT (delimiter sniffed) / RDS and applies
# the same cell coercion Scelo IDE applies at import (coerceCsvCell in
# packages/scelo-core): a small set of missing tokens becomes NA, only
# strictly numeric strings become numbers, id-like integers ("007", > 2^53)
# stay strings. Nothing else is touched: cleaning is an explicit, auditable
# step (sc_clean), not something that happens on the way in.

SC_MISSING_CELL_TOKENS <- c("null", "na", "n/a", "nan", "none", "-")
.SC_NUMERIC_STRING_RE <- "^[+-]?([0-9]+(\\.[0-9]*)?|\\.[0-9]+)([eE][+-]?[0-9]+)?$"

#' Scelo's import-time cell rule
#'
#' @description
#' Types raw text cells the way Scelo IDE types them at import: a missing
#' marker becomes `NA`, number text becomes a number, anything else is left
#' as text. The rule is deliberately strict so that nothing is guessed. Each
#' cell is trimmed, then:
#'
#' * the empty string and the words `null`, `na`, `n/a`, `nan`, `none`, `-`
#'   (any letter case) become `NA`;
#' * text that is entirely a number (`"42"`, `"-3.5"`, `"1e3"`) becomes a
#'   number;
#' * whole numbers with a leading zero (`"007"`) and whole numbers beyond
#'   2^53 stay text, because they are identifiers (policy numbers, ID
#'   numbers), not quantities;
#' * everything else (`"R 1,200"`, `"12%"`, `"0x1f"`, dates) is returned as
#'   the trimmed text. Turning those into numbers and dates is a cleaning
#'   step ([sc_clean()]), not an import step.
#'
#' @param x A character vector of raw cells (other vectors are converted
#'   with `as.character()`).
#' @return A list with one typed cell per element of `x`: a number, a
#'   string or `NA`. Use [sc_coerce()] to type a whole data frame.
#' @examples
#' sc_coerce_cell(c(" 42 ", "007", "NA", "1e3", "0x1f"))
#' @export
sc_coerce_cell <- function(x) {
  s <- trimws(as.character(x))
  out <- as.list(s)
  miss <- is.na(s) | s == "" | (nchar(s) <= 4 & tolower(s) %in% SC_MISSING_CELL_TOKENS)
  num <- !miss & grepl(.SC_NUMERIC_STRING_RE, s)
  plain_int <- num & grepl("^[+-]?[0-9]+$", s)
  leading0 <- plain_int & grepl("^[+-]?0[0-9]", s)
  vals <- suppressWarnings(as.numeric(s))
  big <- plain_int & !is.na(vals) & abs(vals) > 2^53 - 1
  keep_str <- leading0 | big
  for (i in which(miss)) out[[i]] <- NA
  for (i in which(num & !keep_str & is.finite(vals))) out[[i]] <- vals[i]
  out
}

.sc_is_text <- function(col) is.character(col) || is.factor(col)

.sc_coerce_column <- function(col) {
  s <- as.character(col)
  cells <- sc_coerce_cell(s)
  is_num <- vapply(cells, is.numeric, logical(1))
  is_na <- vapply(cells, function(v) length(v) == 1 && is.na(v), logical(1))
  if (all(is_na)) return(rep(NA_character_, length(cells)))
  if (all(is_num | is_na)) {
    v <- vapply(cells, function(c) if (is.numeric(c)) c else NA_real_, numeric(1))
    if (all(is.na(v) | v == round(v)) && !any(is.na(v)) && all(abs(v) < .Machine$integer.max)) return(as.integer(v))
    return(v)
  }
  # mixed: keep the numeric cells as numbers inside a list? R columns are typed; keep character but
  # with the coerced strings (trimmed) so the cleaning layer can type it (coerce-numeric).
  vapply(cells, function(c) if (length(c) == 1 && is.na(c)) NA_character_ else as.character(c), character(1))
}

#' Apply Scelo's import coercion to every text column
#'
#' Types every text column of a data frame the way Scelo IDE types a file at
#' import. Each cell of a character or factor column goes through
#' [sc_coerce_cell()]. A column whose cells are all numbers afterwards
#' becomes numeric (integer when every value is whole and none is missing);
#' a column that still holds some text stays character, trimmed, with its
#' missing markers as `NA`, so the odd cells (`"6+"` in a column of numbers)
#' stay visible for [sc_clean()] to deal with. Columns that are already
#' numeric, logical or dates are not touched.
#'
#' [sc_load()] does this for you; call `sc_coerce()` on a frame you read some
#' other way (`read.csv(colClasses = "character")`, a database query).
#'
#' @param df A data frame.
#' @return A data frame with the same columns, the text ones typed.
#' @examples
#' str(sc_coerce(data.frame(n = c("1", "2"), id = c("007", "NA"))))
#' @export
sc_coerce <- function(df) {
  for (c in names(df)) if (.sc_is_text(df[[c]])) df[[c]] <- .sc_coerce_column(df[[c]])
  df
}

#' Guess a delimiter the way the IDE does
#'
#' Works out which character separates the columns of a text file: comma,
#' tab or semicolon. Reads the start of the file, refuses binary content (a
#' NUL byte, or more than 2 % control bytes), drops the last line read (it
#' may be cut off), keeps up to 20 non-empty lines and picks the candidate
#' that appears on every one of them the most times (the highest minimum
#' count per line). This is the rule [sc_load()] applies to `.txt` and other
#' unrecognised extensions.
#' @param path The file to inspect.
#' @param nbytes How many bytes to read from the start of the file (1024 =
#'   the first kilobyte).
#' @return `","`, `"\t"` (tab) or `";"`; `NULL` when the file is binary,
#'   empty, or has no candidate on every line (it does not look like
#'   delimited text).
#' @examples
#' sc_sniff(system.file("extdata", "claims.csv", package = "scelo"))
#' @export
sc_sniff <- function(path, nbytes = 1024L) {
  raw <- readBin(path, "raw", nbytes)
  if (!length(raw)) return(NULL)
  b <- as.integer(raw)
  if (any(b == 0L)) return(NULL)
  control <- sum(b < 32L & !(b %in% c(9L, 10L, 13L)))
  if (control / length(b) > 0.02) return(NULL)
  text <- rawToChar(raw[b != 0L])
  Encoding(text) <- "UTF-8"
  lines <- strsplit(text, "\r?\n")[[1]]
  if (length(lines) > 1) lines <- lines[-length(lines)]
  lines <- utils::head(lines[nzchar(trimws(lines))], 20)
  if (!length(lines)) return(NULL)
  best <- NULL
  best_min <- 0L
  for (cand in c(",", "\t", ";")) {
    m <- min(vapply(lines, function(l) lengths(regmatches(l, gregexpr(cand, l, fixed = TRUE))), integer(1)))
    if (m >= 1L && m > best_min) {
      best <- cand
      best_min <- m
    }
  }
  best
}

.sc_dedupe_header <- function(cols) {
  cols <- trimws(cols)
  cols[cols == ""] <- "column"
  out <- cols
  seen <- list()
  for (i in seq_along(cols)) {
    n <- cols[i]
    if (!is.null(seen[[n]])) {
      seen[[n]] <- seen[[n]] + 1L
      out[i] <- paste0(n, "_", seen[[n]])
    } else {
      seen[[n]] <- 1L
    }
  }
  out
}

#' Read a file into a data frame with Scelo's import typing
#'
#' Reads a data file and types its columns the way Scelo IDE does at import.
#' Text files are read with every cell as text and then typed by
#' [sc_coerce()] (missing markers to `NA`, number text to numbers,
#' identifiers such as `"007"` kept as text); their column names are
#' trimmed, an empty name becomes `column` and a repeated name gets `_2`,
#' `_3`, and so on. Nothing else is changed on the way in: currency strings,
#' percentages and dates stay as they are in the file until you call
#' [sc_clean()]. The read is recorded in the audit trail ([sc_audit()]).
#' @param path The file to read. The extension decides the reader:
#'   * `.csv`: comma-separated text.
#'   * `.tsv`: tab-separated text.
#'   * `.rds`: an R object saved with [saveRDS()] or [sc_save()].
#'   * `.txt` or any other extension: delimited text whose delimiter
#'     (comma, tab or semicolon) is worked out by [sc_sniff()].
#' @param rows Keep at most this many rows: a larger file is cut to a
#'   uniform random sample of `rows` rows in file order (see
#'   [sc_reservoir()]). Scelo IDE uses 250 000. `NULL` (the default) keeps
#'   every row.
#' @param sep For text files, the delimiter to use instead of the one
#'   implied by the extension, for example `"|"`. Not used for `.rds`.
#' @param coerce `TRUE` (the default) types the text columns with
#'   [sc_coerce()]. `FALSE` returns the columns as read (text files: every
#'   cell as text, missing cells as empty strings).
#' @param seed Seed for the row sample when `rows` cuts the file, so the
#'   same rows are kept on every run.
#' @param ... Passed to [utils::read.table()] for text files, for example
#'   `skip = 2`.
#' @return A data frame with attributes `name` (the file name) and `source`
#'   (its full path); a sampled frame also carries `sampled`, `sample_kind`
#'   and `source_total_rows`.
#' @examples
#' df <- sc_load(system.file("extdata", "claims.csv", package = "scelo"))
#' head(df)
#' @export
sc_load <- function(path, rows = NULL, sep = NULL, coerce = TRUE, seed = NULL, ...) {
  if (!file.exists(path)) stop(sprintf("%s does not exist", path), call. = FALSE)
  ext <- tolower(tools::file_ext(path))
  if (ext == "rds") {
    df <- readRDS(path)
  } else {
    if (is.null(sep)) sep <- switch(ext, tsv = "\t", csv = ",", sc_sniff(path))
    if (is.null(sep)) stop(sprintf("%s does not look like delimited text (binary content, or no consistent delimiter in the first KB): try .csv, .tsv", basename(path)), call. = FALSE)
    df <- utils::read.table(path, sep = sep, header = TRUE, colClasses = "character", na.strings = character(), quote = "\"", comment.char = "",
                            check.names = FALSE, strip.white = FALSE, blank.lines.skip = TRUE, encoding = "UTF-8", fileEncoding = "UTF-8-BOM", stringsAsFactors = FALSE, ...)
    names(df) <- .sc_dedupe_header(names(df))
  }
  if (coerce) df <- sc_coerce(df)
  if (!is.null(rows) && nrow(df) > rows) df <- sc_reservoir(df, rows, seed = seed)
  attr(df, "name") <- basename(path)
  attr(df, "source") <- normalizePath(path)
  .sc_record("sc_load", list(path = path), NULL, df, 0)
  df
}

#' Uniform reservoir sample in original order
#'
#' Cuts a large data frame down to `n` rows chosen uniformly at random,
#' keeping the rows in their original order. Every row has the same chance
#' of being kept, so totals and rates estimated from the sample are
#' unbiased. This is what Scelo IDE does to a file with more than 250 000
#' rows; `sc_load(path, rows = n)` calls it for you. A frame with `n` rows or
#' fewer is returned as it is.
#' @param df A data frame.
#' @param n The number of rows to keep.
#' @param seed Seed for the random choice. Give one to get the same rows
#'   every time; `NULL` (the default) gives a fresh sample on each call.
#' @return `n` rows of `df` (row names reset) with three attributes saying
#'   that it is a sample: `sampled` (`TRUE`), `sample_kind` (`"uniform"`) and
#'   `source_total_rows` (the row count before sampling); `df` itself when
#'   it has `n` rows or fewer.
#' @examples
#' nrow(sc_reservoir(sc_sample("claims"), 10, seed = 1))
#' @export
sc_reservoir <- function(df, n, seed = NULL) {
  if (nrow(df) <= n) return(df)
  if (!is.null(seed)) set.seed(seed)
  idx <- sort(sample.int(nrow(df), n))
  out <- df[idx, , drop = FALSE]
  rownames(out) <- NULL
  attr(out, "sampled") <- TRUE
  attr(out, "sample_kind") <- "uniform"
  attr(out, "source_total_rows") <- nrow(df)
  out
}

#' Write a frame by extension
#'
#' Writes a data frame or a `scelo_table` to a file, in the format its
#' extension names. The file is written under a temporary name
#' (`<file>.partial`) and renamed when complete, so a failed write never
#' leaves a half-written file in place of a good one. Missing folders in the
#' path are created.
#' @param df A data frame or `scelo_table`.
#' @param path Where to write it. The extension decides the format:
#'   * `.csv`: comma-separated text, no row names, missing values as empty
#'     cells.
#'   * `.tsv`: the same, tab-separated.
#'   * `.txt`: the same as `.csv` (comma-separated).
#'   * `.rds`: the R object itself with [saveRDS()], Scelo attributes
#'     included.
#'   * `.json`: a JSON array with one object per row (needs the jsonlite
#'     package).
#'   * `.md`: a Markdown table. For a `scelo_table` the title, basis, notes
#'     and provenance line are written with it (see [sc_markdown()]).
#'   * `.html`, `.htm`: the same block as a self-contained HTML page.
#'
#'   Any other extension is an error.
#' @param ... Passed to the writer: [utils::write.table()] for `.csv`,
#'   `.tsv` and `.txt`, [saveRDS()] for `.rds`. Not used for the other
#'   formats.
#' @return The path, invisibly.
#' @examples
#' p <- sc_save(sc_sample("claims"), file.path(tempdir(), "claims.csv"))
#' file.exists(p)
#' @export
sc_save <- function(df, path, ...) {
  ext <- tolower(tools::file_ext(path))
  dir.create(dirname(path), showWarnings = FALSE, recursive = TRUE)
  tmp <- paste0(path, ".partial")
  plain <- if (inherits(df, "scelo_table")) sc_df(df) else as.data.frame(df)
  if (ext %in% c("csv", "tsv", "txt")) {
    utils::write.table(plain, tmp, sep = if (ext == "tsv") "\t" else ",", row.names = FALSE, qmethod = "double", na = "", ...)
  } else if (ext == "rds") {
    saveRDS(df, tmp, ...)
  } else if (ext == "json") {
    .sc_need("jsonlite")
    writeLines(jsonlite::toJSON(plain, dataframe = "rows", pretty = TRUE, na = "null", digits = NA), tmp)
  } else if (ext == "md") {
    writeLines(sc_markdown(df), tmp)
  } else if (ext %in% c("html", "htm")) {
    writeLines(.sc_md_to_html(sc_markdown(df)), tmp)
  } else {
    stop(sprintf("unsupported extension '%s'", ext), call. = FALSE)
  }
  file.rename(tmp, path)
  invisible(path)
}

.sc_need <- function(pkg, why = NULL) {
  if (!requireNamespace(pkg, quietly = TRUE)) stop(sprintf("package '%s' is needed%s: install.packages(\"%s\")", pkg, if (is.null(why)) "" else paste0(" ", why), pkg), call. = FALSE)
  invisible(TRUE)
}

.SC_SAMPLES <- data.frame(
  key = c("claims", "climate", "dirty", "wmtr-scenarios", "lifelib-mp", "workspace-demo"),
  title = c("Synthetic claims", "Climate reanalysis ensemble", "Messy intake (dirty demo)", "WMTR forecast scenarios", "Lifelib model points", "Workspace demo"),
  about = c(
    "P&C reserving / pricing demo: 79 rows of an incomplete claims triangle (origins 2018-2024) with policy, line, state, age, sex, paid, incurred, settled.",
    "30 daily records for one grid cell (Pretoria, Jan 2024): 2-m temperature and precipitation under ERA5 / MERRA-2 / JRA-3Q.",
    "53-row customer ledger with every real-world mess: currency strings, %-numbers, sentinel ages, mixed booleans and date formats, mojibake, NBSP / zero-width characters, missing markers, duplicate rows.",
    "12 scenario rows for the W(M, T, R) Monte Carlo forecast: alpha_m / alpha_t / alpha_r, relational weights, shock, horizon.",
    "100-row in-force term-life model-point file shaped like lifelib's basic_term_sample.",
    "2,000-policy synthetic annuity book: three low-variance real drivers acting through nonlinear channels, a crude-rate level, ten high-variance nuisance columns."
  ),
  stringsAsFactors = FALSE
)

#' The bundled sample datasets
#'
#' Lists the sample datasets that ship with the package (the same six Scelo
#' IDE offers, byte-identical).
#' @return A data frame with one row per sample: `key` (the name to pass to
#'   [sc_sample()]), `title` and `about` (what the data is and how many rows
#'   it has).
#' @examples
#' sc_samples()$key
#' @export
sc_samples <- function() .SC_SAMPLES

#' Load a bundled sample
#'
#' Loads one of the sample datasets that ship with the package, typed as
#' [sc_load()] types any file.
#' @param key Which sample (letter case is ignored and `_` may be written
#'   for `-`):
#'   * `"claims"` (the default): 79 rows of a general-insurance claims
#'     triangle (origin years 2018 to 2024): `policy_id`, `origin_year`,
#'     `dev_period`, `line`, `state`, `age`, `sex`, `paid`, `incurred`,
#'     `settled`. For reserving and pricing.
#'   * `"climate"`: 30 daily records for one grid cell (Pretoria, January
#'     2024): 2-metre air temperature (`t2m_*`) and precipitation (`pr_*`)
#'     from three climate reanalyses (ERA5, MERRA-2, JRA-3Q).
#'   * `"dirty"`: a 53-row customer ledger with every common data problem
#'     (currency strings, percentages as text, placeholder ages, mixed
#'     booleans and date formats, broken encoding, stray spaces, missing
#'     markers, duplicate rows). For [sc_clean()].
#'   * `"wmtr-scenarios"`: 12 scenario rows for the W(M, T, R) survival
#'     forecast ([sc_wmtr()]; W is built from material, time and relational
#'     capital): the weights, shock level and horizon of each scenario.
#'   * `"lifelib-mp"`: 100 in-force term-life model points shaped like
#'     lifelib's `basic_term_sample` (`age_at_entry`, `sex`, `sum_assured`,
#'     `policy_term`, `duration_mth`, `premium_pp`). For [sc_basicterm()],
#'     [sc_scr_life()] and [sc_csm()].
#'   * `"workspace-demo"`: a 2,000-policy synthetic annuity book with three
#'     real drivers and ten nuisance columns. For the workspace diagnostics.
#' @param ... Passed to [sc_load()], for example `rows = 20`.
#' @return A data frame, with the sample's title in its `name` attribute.
#'   An unknown `key` is an error that lists the six samples.
#' @examples
#' head(sc_sample("claims"))
#' @export
sc_sample <- function(key = "claims", ...) {
  k <- gsub("_", "-", tolower(trimws(key)))
  if (!k %in% .SC_SAMPLES$key) stop(sprintf("unknown sample '%s': choose from %s", key, paste(.SC_SAMPLES$key, collapse = ", ")), call. = FALSE)
  df <- sc_load(.sc_extdata(paste0(k, ".csv")), ...)
  attr(df, "name") <- .SC_SAMPLES$title[.SC_SAMPLES$key == k]
  df
}

# Path of a bundled data file: the installed package, or inst/extdata when the
# sources are being run directly (dev/run-tests.R).
.sc_extdata <- function(file) {
  p <- system.file("extdata", file, package = "scelo")
  if (nzchar(p)) return(p)
  for (cand in c(file.path("inst", "extdata", file), file.path("..", "..", "inst", "extdata", file))) if (file.exists(cand)) return(normalizePath(cand))
  stop(sprintf("bundled file %s not found", file), call. = FALSE)
}
