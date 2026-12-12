# A scelo_table is a data.frame that carries its own caveats.
#
# Every table-shaped Scelo result is one: a plain data.frame (subset it,
# merge it, plot it) with four extra attributes that survive the common
# operations: title, basis (one line of provenance), notes (what an actuary
# should know before trusting it) and provenance (the stamp sc_hard() adds:
# content hash, time, scelo version, audit trail). Printing shows the frame
# and then the notes, so the caveat is on screen at the moment the number is.

#' Make a scelo table
#'
#' Turns a data frame into a `scelo_table`, the type every table-shaped
#' Scelo result uses: a data frame that carries a title, a basis, notes and
#' a provenance stamp. It is still a data frame, so you subset, merge and
#' plot it as usual. Printing it prints the figures and then the title, the
#' basis, each note and, once stamped, the provenance line, so the caveat
#' is on screen whenever the number is. When `df` is already a `scelo_table`
#' its title, basis, notes and provenance are kept unless given again here.
#'
#' @param df A data frame (the figures).
#' @param title One line naming the table.
#' @param basis One line stating the basis the figures rest on, for example
#'   `"Gompertz-Makeham (illustrative), i = 4 %"`.
#' @param notes A character vector of caveats and explanations to print
#'   under the table, one element each.
#' @param stage A label for where the table stands in the pipeline:
#'   * `"soft"` (the default): data still being prepared (loaded, profiled,
#'     cleaned).
#'   * `"hard"`: a result, the output of a tool or a table stamped by
#'     [sc_hard()].
#'
#'   It is a label only; no function behaves differently because of it.
#' @param provenance The stamp [sc_hard()] writes (content hash, time,
#'   versions, audit steps). Leave it to [sc_hard()].
#' @return A `scelo_table` with attributes `title`, `basis`, `notes`,
#'   `provenance` and `stage`.
#' @examples
#' t <- sc_table(data.frame(x = 1:3), title = "three rows", notes = "toy")
#' print(t)
#' @export
sc_table <- function(df, title = NULL, basis = NULL, notes = character(), stage = "soft", provenance = NULL) {
  df <- as.data.frame(df, stringsAsFactors = FALSE)
  if (inherits(df, "scelo_table")) {
    if (is.null(title)) title <- attr(df, "title")
    if (is.null(basis)) basis <- attr(df, "basis")
    if (!length(notes)) notes <- attr(df, "notes")
    if (is.null(provenance)) provenance <- attr(df, "provenance")
  }
  attr(df, "title") <- title
  attr(df, "basis") <- basis
  attr(df, "notes") <- as.character(notes %||% character())
  attr(df, "provenance") <- provenance
  attr(df, "stage") <- stage
  class(df) <- unique(c("scelo_table", class(df)))
  df
}

`%||%` <- function(a, b) if (is.null(a)) b else a

#' Notes, title and basis of a Scelo result
#'
#' Read what a Scelo table carries beside its figures: `sc_notes()` returns
#' the notes (the caveats and explanations that print under the table),
#' `sc_title()` its title and `sc_basis()` the one-line statement of the
#' basis the figures rest on.
#' @param x A `scelo_table` or another Scelo result. Any other object is
#'   accepted and simply has none of these.
#' @return `sc_notes()` a character vector, in the order the notes were
#'   added (empty when there are none); `sc_title()` and `sc_basis()` a
#'   string, or `NULL` when not set.
#' @examples
#' sc_notes(sc_life_table())
#' @export
sc_notes <- function(x) as.character(attr(x, "notes") %||% character())

#' @rdname sc_notes
#' @export
sc_title <- function(x) attr(x, "title")

#' @rdname sc_notes
#' @export
sc_basis <- function(x) attr(x, "basis")

#' Append a note to a table
#'
#' Adds one note to a table. Notes print under the table and travel with it
#' into reports.
#' @param x A `scelo_table`.
#' @param text The caveat or explanation to add (a string).
#' @return The table, with the note added after the existing ones.
#' @examples
#' sc_notes(sc_note(sc_table(data.frame(x = 1)), "toy data"))
#' @export
sc_note <- function(x, text) {
  attr(x, "notes") <- c(sc_notes(x), text)
  x
}

#' Plain data frame
#'
#' Gives a Scelo table as an ordinary data frame, without the title, basis,
#' notes, provenance and stage.
#' @param x A `scelo_table` (a plain data frame is returned unchanged).
#' @return A data frame with the same figures.
#' @examples
#' class(sc_df(sc_table(data.frame(x = 1:3), title = "three rows")))
#' @export
sc_df <- function(x) {
  for (a in c("title", "basis", "notes", "provenance", "stage")) attr(x, a) <- NULL
  class(x) <- "data.frame"
  x
}

.sc_footer <- function(x) {
  out <- character()
  if (!is.null(attr(x, "title"))) out <- c(out, paste0("— ", attr(x, "title")))
  if (!is.null(attr(x, "basis"))) out <- c(out, paste0("  basis: ", attr(x, "basis")))
  for (n in sc_notes(x)) out <- c(out, paste0("  · ", n))
  p <- attr(x, "provenance")
  if (!is.null(p) && !is.null(p$hash)) out <- c(out, sprintf("  hard · %s · scelo %s · %s", substr(p$hash, 1, 12), p$scelo, p$at))
  out
}

#' @export
print.scelo_table <- function(x, ..., n = getOption("scelo.print_rows", 60L)) {
  df <- sc_df(x)
  if (nrow(df) > n) {
    print(utils::head(df, n), ...)
    cat(sprintf("  ... %d more rows (options(scelo.print_rows = N) to show more)\n", nrow(df) - n))
  } else {
    print(df, ...)
  }
  foot <- .sc_footer(x)
  if (length(foot)) cat(foot, sep = "\n")
  invisible(x)
}

#' @export
`[.scelo_table` <- function(x, i, j, ..., drop = FALSE) {
  keep <- c("title", "basis", "notes", "provenance", "stage")
  attrs <- lapply(keep, function(a) attr(x, a))
  out <- NextMethod()
  if (is.data.frame(out)) {
    for (k in seq_along(keep)) attr(out, keep[k]) <- attrs[[k]]
    class(out) <- unique(c("scelo_table", class(out)))
  }
  out
}

#' @export
as.data.frame.scelo_table <- function(x, ...) sc_df(x)

#' Format a table as a Markdown report block
#'
#' Formats a table as a block of Markdown text: title, basis, the figures as
#' a Markdown pipe table, the notes and the provenance line. This is the
#' block [sc_report()] writes for each table and what
#' `sc_save(table, "x.md")` puts in the file.
#' @param x A data frame or `scelo_table`.
#' @param digits Number of significant digits numbers are written with (6 by
#'   default).
#' @return One string of Markdown.
#' @examples
#' cat(sc_markdown(sc_table(data.frame(x = 1:3), title = "three rows", notes = "toy")))
#' @export
sc_markdown <- function(x, digits = 6) {
  df <- if (inherits(x, "scelo_table")) sc_df(x) else as.data.frame(x)
  out <- character()
  if (!is.null(attr(x, "title"))) out <- c(out, paste0("### ", attr(x, "title")))
  if (!is.null(attr(x, "basis"))) out <- c(out, paste0("*Basis:* ", attr(x, "basis")))
  out <- c(out, "", .sc_pipe_table(df, digits))
  if (length(sc_notes(x))) out <- c(out, "", paste0("- ", sc_notes(x)))
  p <- attr(x, "provenance")
  if (!is.null(p) && !is.null(p$hash)) out <- c(out, "", sprintf("<sub>hard · %s · scelo %s · %s</sub>", substr(p$hash, 1, 16), p$scelo, p$at))
  paste(out, collapse = "\n")
}

.sc_fmt_cell <- function(v, digits) {
  if (is.numeric(v)) ifelse(is.na(v), "", formatC(v, digits = digits, format = "g", big.mark = ",")) else ifelse(is.na(v), "", as.character(v))
}

.sc_pipe_table <- function(df, digits = 6) {
  if (!nrow(df)) return("(empty)")
  cells <- vapply(names(df), function(c) .sc_fmt_cell(df[[c]], digits), character(nrow(df)))
  if (is.null(dim(cells))) cells <- matrix(cells, nrow = 1)
  header <- paste0("| ", paste(names(df), collapse = " | "), " |")
  sep <- paste0("|", paste(rep("---", ncol(df)), collapse = "|"), "|")
  body <- apply(cells, 1, function(r) paste0("| ", paste(r, collapse = " | "), " |"))
  c(header, sep, body)
}
