# Combine: joining and appending datasets with the IDE's rules.
#
# sc_combine(a, b) decides for you: when the schemas overlap it appends
# (with exact-duplicate removal), when a shared high-cardinality key with
# value overlap exists it left-joins on it. sc_suggest_combine() shows the
# evidence behind that decision; sc_join() / sc_append() are the explicit
# forms; sc_diff() and sc_tieout() compare two frames cell by cell.
#
# Join semantics follow apps/web/src/components/Scelo/combineData.ts (and
# packages/scelo-py/src/scelo/combine.py): the key is matched
# case-insensitively, the first right-hand match wins (a join never
# multiplies rows), clashing column names get _2, _3 ...

.SC_ID_LIKE_RE <- "(^|_)(id|key|number|no|policy|claim|member|customer|client)s?($|_)"
.SC_SAMPLE_LIMIT <- 5000L

.sc_norm_name <- function(c) tolower(trimws(as.character(c)))

# other column → base column with the same normalised name (named character vector).
.sc_aliases <- function(base, other) {
  base_norm <- .sc_norm_name(names(base))
  base_map <- stats::setNames(names(base), base_norm)
  base_map <- base_map[!duplicated(base_norm, fromLast = TRUE)]
  on <- .sc_norm_name(names(other))
  hit <- on %in% names(base_map)
  stats::setNames(unname(base_map[on[hit]]), names(other)[hit])
}

# Cell as text for key matching: numbers print as R prints them, NA / "" count as no key.
.sc_key_text <- function(x) {
  s <- if (is.factor(x)) as.character(x) else if (inherits(x, "Date")) format(x) else as.character(x)
  s[is.na(x) | is.na(s) | s == ""] <- NA_character_
  s
}

.sc_uniqueness <- function(s) {
  k <- .sc_key_text(utils::head(s, .SC_SAMPLE_LIMIT))
  k <- k[!is.na(k)]
  if (length(k)) length(unique(k)) / length(k) else 0
}

.sc_overlap <- function(a, b) {
  ka <- .sc_key_text(utils::head(a, .SC_SAMPLE_LIMIT))
  ka <- ka[!is.na(ka)]
  kb <- as.character(utils::head(b, .SC_SAMPLE_LIMIT))
  kb <- kb[!is.na(kb)]
  if (length(ka)) mean(ka %in% kb) else 0
}

# Candidate join keys, best first: list(key, right_key, uniqueness, overlap, score).
.sc_keys <- function(base, other) {
  al <- .sc_aliases(base, other)
  out <- list()
  for (oc in names(al)) {
    bc <- al[[oc]]
    u <- max(.sc_uniqueness(base[[bc]]), .sc_uniqueness(other[[oc]]))
    if (u < 0.9) next
    ov <- .sc_overlap(base[[bc]], other[[oc]])
    if (ov < 0.3) next
    score <- ov * u + (if (grepl(.SC_ID_LIKE_RE, bc, ignore.case = TRUE, perl = TRUE)) 0.15 else 0)
    out[[length(out) + 1L]] <- list(key = bc, right_key = oc, uniqueness = u, overlap = ov, score = score)
  }
  if (length(out)) out <- out[order(-vapply(out, function(k) k$score, numeric(1)))]
  out
}

# sc_fn(a, b, c), sc_fn(list(a, b, c)) and sc_fn(a, list(b, c)) as one flat
# list of data frames (at least two).
.sc_frames <- function(fn, base, others) {
  out <- list()
  add <- function(x) {
    if (is.data.frame(x)) {
      out[[length(out) + 1L]] <<- x
    } else if (is.list(x)) {
      for (y in x) add(y)
    } else {
      stop(sprintf("%s combines data frames; got %s. Pass them one after another or as one list: %s(a, b, c) or %s(list(a, b, c)).",
                   fn, class(x)[1], fn, fn), call. = FALSE)
    }
  }
  add(base)
  for (o in others) add(o)
  if (length(out) < 2L) stop(sprintf("%s needs at least two datasets; got %d.", fn, length(out)), call. = FALSE)
  out
}

# Frames first, then whatever was passed by position after them (where
# `key` and `dedupe` sat before 0.1.3).
.sc_split_legacy <- function(others) {
  n <- length(others)
  while (n > 0L && !is.list(others[[n]])) n <- n - 1L
  list(frames = others[seq_len(n)], legacy = if (n < length(others)) others[(n + 1L):length(others)] else list())
}

# One value for every step, or one value per added dataset.
.sc_per_step <- function(name, value, steps) {
  if (is.null(value)) return(vector("list", steps))
  if (length(value) == 1L) return(rep(as.list(value), steps))
  if (length(value) != steps) {
    stop(sprintf("%s has %d value(s) but %d dataset(s) are being added: give one value, or one per added dataset.", name, length(value), steps), call. = FALSE)
  }
  as.list(value)
}

.SC_JOIN_LEFT <- c("left", "join", "join-left")
.SC_JOIN_INNER <- c("inner", "join-inner")

.sc_join_how <- function(how) {
  h <- if (is.null(how)) "left" else tolower(trimws(as.character(how)[1]))
  if (h %in% .SC_JOIN_LEFT) return("left")
  if (h %in% .SC_JOIN_INNER) return("inner")
  stop(sprintf("how = \"%s\" is not a join this function does: use \"left\" (keep every base row) or \"inner\" (keep only base rows with a match).", how), call. = FALSE)
}

.sc_plain_df <- function(x) if (inherits(x, "scelo_table")) sc_df(x) else as.data.frame(x, stringsAsFactors = FALSE)

.sc_suggest2 <- function(base, other) {
  al <- .sc_aliases(base, other)
  union <- ncol(base) + ncol(other) - length(al)
  schema_overlap <- if (union) length(al) / union else 0
  keys <- .sc_keys(base, other)
  best <- if (length(keys)) keys[[1]] else NULL
  if (schema_overlap >= 0.8 && !is.null(best) && best$overlap >= 0.7 && ncol(other) > length(al)) {
    strategy <- "join-left"; key <- best$key; conf <- 0.75; dedupe <- FALSE
  } else if (schema_overlap >= 0.8) {
    strategy <- "append"; key <- NULL; dedupe <- TRUE
    conf <- if (!is.null(best) && best$overlap >= 0.7) 0.6 else 0.9
  } else if (!is.null(best) && best$overlap >= 0.5) {
    strategy <- "join-left"; key <- best$key; conf <- min(0.95, best$score); dedupe <- FALSE
  } else {
    strategy <- "append"; key <- NULL; dedupe <- FALSE
    conf <- if (schema_overlap >= 0.5) 0.5 else 0.25
  }
  row <- data.frame(
    strategy = strategy, key = if (is.null(key)) NA_character_ else key,
    right_key = if (!is.null(best) && !is.null(key)) best$right_key else NA_character_,
    confidence = conf, dedupe_exact = dedupe, schema_overlap = schema_overlap, shared_columns = length(al),
    candidate_keys = paste(vapply(keys, function(k) k$key, character(1)), collapse = ", "),
    stringsAsFactors = FALSE
  )
  list(row = row, keys = keys)
}

#' Say how datasets should be combined
#'
#' Says whether two or more datasets should be appended or joined, and
#' shows the evidence. Each added dataset is compared with what has been
#' combined so far. It is appended (rows added below) when at least 80\% of
#' the columns line up, and joined (columns added alongside) when the two
#' share a column that is at least 90\% unique and whose values overlap by at
#' least 50\%. This is the decision [sc_combine()] takes; nothing is
#' combined here.
#' @param base The first data frame, or all of them as one list.
#' @param ... The data frames to add, in order. Any number.
#' @return A `scelo_table` with one row per added dataset: `strategy`
#'   (`"append"` or `"join-left"`), `key` and `right_key` (the join columns
#'   in the base and in the added dataset, `NA` for an append), `confidence`
#'   (0 to 1: 0.7 and over is high, 0.4 and over medium), `dedupe_exact`
#'   (whether exact duplicate rows would be dropped), `schema_overlap` (share
#'   of columns the two have in common), `shared_columns` and
#'   `candidate_keys`. With more than one added dataset a `dataset` column
#'   numbers them from 2. `attr(, "keys")` holds the scored candidate keys of
#'   the first step, `attr(, "steps")` of every step.
#' @examples
#' a <- data.frame(policy_id = c("P1", "P2", "P3"), premium = 1:3)
#' b <- data.frame(Policy_ID = c("P1", "P2", "P2", "P4"), claims = 0:3, premium = 9)
#' sc_suggest_combine(a, b)
#' sc_suggest_combine(a, b, data.frame(policy_id = c("P1", "P3"), paid = 5:6))
#' @export
sc_suggest_combine <- function(base, ...) {
  frames <- .sc_frames("sc_suggest_combine", base, list(...))
  .sc_tool("sc_suggest_combine", list(base = frames[[1]], other = frames[[2]], n = length(frames)), frames[[1]], {
    rows <- list(); steps <- list()
    out <- frames[[1]]
    for (i in seq_along(frames)[-1]) {
      s <- .sc_suggest2(out, frames[[i]])
      rows[[length(rows) + 1L]] <- if (length(frames) > 2L) cbind(data.frame(dataset = i), s$row) else s$row
      steps[[length(steps) + 1L]] <- s$keys
      if (i < length(frames)) {
        out <- if (s$row$strategy == "join-left") {
          .sc_join2(out, frames[[i]], s$row$key, s$row$right_key, "left")$df
        } else {
          .sc_append2(out, frames[[i]], isTRUE(s$row$dedupe_exact))$df
        }
      }
    }
    t <- sc_table(do.call(rbind, rows), title = "Combine suggestion", stage = "soft", notes = c(
      "Append when ≥ 80 % of the columns line up (with exact-duplicate removal); join-left when a ≥ 90 %-unique shared column has ≥ 50 % value overlap. Confidence ≥ 0.7 high, ≥ 0.4 medium.",
      if (length(frames) > 2L) "Each dataset is compared with the combination of the ones before it."
    ))
    attr(t, "keys") <- steps[[1]]
    attr(t, "steps") <- steps
    t
  })
}

# One join step: list(df, key, note).
.sc_join2 <- function(base, other, key = NULL, right_key = NULL, how = "left") {
  if (is.null(key) || (length(key) == 1L && is.na(key))) {
    ks <- .sc_keys(base, other)
    if (!length(ks)) stop("no shared key column: pass key=<column>", call. = FALSE)
    key <- ks[[1]]$key; right_key <- ks[[1]]$right_key
  }
  if (!key %in% names(base)) stop(sprintf("key %s not in base dataset", key), call. = FALSE)
  rk <- right_key
  if (is.null(rk) || (length(rk) == 1L && is.na(rk))) {
    same <- names(other)[.sc_norm_name(names(other)) == .sc_norm_name(key)]
    rk <- if (length(same)) same[1] else key
  }
  if (!rk %in% names(other)) stop(sprintf("key %s not in second dataset", rk), call. = FALSE)
  base_set <- .sc_norm_name(names(base))
  rename <- character()
  for (c in setdiff(names(other), rk)) {
    name <- c
    if (.sc_norm_name(name) %in% base_set) {
      n <- 2L
      while (.sc_norm_name(sprintf("%s_%d", c, n)) %in% base_set) n <- n + 1L
      name <- sprintf("%s_%d", c, n)
    }
    base_set <- c(base_set, .sc_norm_name(name))
    rename[c] <- name
  }
  right <- other[setdiff(names(other), rk)]
  names(right) <- unname(rename[names(right)])
  rk_vals <- .sc_key_text(other[[rk]])
  valid <- !is.na(rk_vals)
  dup_right <- sum(duplicated(rk_vals[valid]))
  first <- valid & !duplicated(rk_vals)
  right <- right[first, , drop = FALSE]
  idx <- match(.sc_key_text(base[[key]]), rk_vals[first])
  matched <- sum(!is.na(idx))
  keep <- if (how == "left") seq_len(nrow(base)) else which(!is.na(idx))
  left <- .sc_plain_df(base)
  merged <- left[keep, , drop = FALSE]
  picked <- right[idx[keep], , drop = FALSE]
  for (c in names(picked)) merged[[c]] <- picked[[c]]
  rownames(merged) <- NULL
  renamed <- rename[rename != names(rename)]
  note <- paste0(
    sprintf("%s of %s base rows matched; %s unmatched%s; %d duplicate right keys ignored (first wins).",
            .sc_fmt_n(matched), .sc_fmt_n(nrow(base)), .sc_fmt_n(nrow(base) - matched), if (how == "left") " kept with nulls" else " dropped", dup_right),
    if (length(renamed)) sprintf(" Renamed: %s.", paste(sprintf("%s→%s", names(renamed), renamed), collapse = ", ")) else ""
  )
  list(df = merged, key = key, note = note)
}

#' Join datasets onto a base dataset
#'
#' Adds the columns of one or more datasets to a base dataset by matching
#' rows on a key column. The join never multiplies rows: keys are compared
#' as text, and when an added dataset holds a key more than once its first
#' row wins. A column whose name is already in use is renamed with `_2`,
#' `_3` and so on. With several datasets each is joined in turn onto the
#' result so far.
#' @param base The data frame whose rows are kept, or all the data frames
#'   as one list (the first is the base).
#' @param ... The data frames to join on, in order. Any number.
#' @param key The key column in `base`. `NULL` (the default) chooses the
#'   best shared column: nearly unique, values overlapping, a name that
#'   looks like an identifier preferred. Give a vector to use a different
#'   key for each added dataset.
#' @param right_key The key column in the added dataset when it is named
#'   differently. `NULL` uses the column with the same name as `key`,
#'   whatever its case.
#' @param how `"left"` (the default) keeps every base row and leaves the new
#'   columns `NA` where nothing matched. `"inner"` keeps only the base rows
#'   that found a match in every added dataset. (`"join"` and `"join-left"`
#'   mean `"left"`; `"join-inner"` means `"inner"`.)
#' @return A `scelo_table`: the base rows with the added columns. The notes
#'   say, for each dataset, how many rows matched, how many did not, how
#'   many duplicate keys were ignored and which columns were renamed.
#' @examples
#' a <- data.frame(policy_id = c("P1", "P2", "P3"), premium = 1:3)
#' b <- data.frame(Policy_ID = c("P1", "P2", "P2", "P4"), claims = 0:3, premium = 9)
#' sc_join(a, b)
#' sc_join(a, b, data.frame(policy_id = c("P1", "P3"), paid = 5:6), key = "policy_id")
#' @export
sc_join <- function(base, ..., key = NULL, right_key = NULL, how = "left") {
  parts <- .sc_split_legacy(list(...))
  if (length(parts$legacy)) {   # sc_join(a, b, "policy_id", "Policy_ID", "inner"): the positions before 0.1.3
    if (length(parts$legacy) > 3L) stop("sc_join takes data frames, then key =, right_key = and how = by name.", call. = FALSE)
    legacy <- c(parts$legacy, list(key, right_key, how)[-seq_along(parts$legacy)])
    key <- legacy[[1]]; right_key <- legacy[[2]]; how <- legacy[[3]]
  }
  frames <- .sc_frames("sc_join", base, parts$frames)
  .sc_tool("sc_join", list(base = frames[[1]], other = frames[[2]], n = length(frames), key = key, right_key = right_key, how = how), frames[[1]], {
    steps <- length(frames) - 1L
    keys <- .sc_per_step("key", key, steps); rkeys <- .sc_per_step("right_key", right_key, steps); h <- .sc_join_how(how)
    out <- frames[[1]]; notes <- character(); used <- character()
    for (i in seq_len(steps)) {
      r <- .sc_join2(out, frames[[i + 1L]], keys[[i]], rkeys[[i]], h)
      out <- r$df; used <- c(used, r$key)
      notes <- c(notes, if (steps == 1L) r$note else sprintf("dataset %d on %s: %s", i + 1L, r$key, r$note))
    }
    title <- if (steps == 1L) sprintf("%s join on %s", h, used[1]) else sprintf("%s join · %d datasets on %s", h, steps + 1L, paste(unique(used), collapse = ", "))
    sc_table(out, title = title, stage = "soft", notes = notes)
  })
}

# Stack two frames on the union of their columns (a's order first); a column
# missing on one side is filled with NA of the other side's type.
.sc_rbind_union <- function(a, b, cols) {
  out <- lapply(cols, function(c) {
    va <- if (c %in% names(a)) a[[c]] else NULL
    vb <- if (c %in% names(b)) b[[c]] else NULL
    if (is.factor(va)) va <- as.character(va)
    if (is.factor(vb)) vb <- as.character(vb)
    if (is.null(va)) va <- rep(vb[NA_integer_], nrow(a))
    if (is.null(vb)) vb <- rep(va[NA_integer_], nrow(b))
    da <- inherits(va, c("Date", "POSIXt")); db <- inherits(vb, c("Date", "POSIXt"))
    if (da != db || (da && db && !identical(class(va), class(vb)))) {
      va <- if (da) format(va) else as.character(va)
      vb <- if (db) format(vb) else as.character(vb)
    }
    c(va, vb)
  })
  names(out) <- cols
  out <- as.data.frame(out, stringsAsFactors = FALSE, check.names = FALSE, optional = TRUE)
  names(out) <- cols
  out
}

# One append step: list(df, note).
.sc_append2 <- function(base, other, dedupe = TRUE) {
  al <- .sc_aliases(base, other)
  mapped <- .sc_plain_df(other)
  nm <- names(mapped)
  nm[match(names(al), nm)] <- unname(al)
  names(mapped) <- nm
  new_cols <- setdiff(nm, names(base))
  out <- .sc_rbind_union(.sc_plain_df(base), mapped, c(names(base), new_cols))
  n_before <- nrow(out)
  if (dedupe) {
    out <- out[!.sc_duplicated_rows(out), , drop = FALSE]
    rownames(out) <- NULL
  }
  note <- if (dedupe) {
    sprintf("%s rows appended; %d new column(s); %s exact duplicates dropped.", .sc_fmt_n(nrow(other)), length(new_cols), .sc_fmt_n(n_before - nrow(out)))
  } else {
    sprintf("%s rows appended; %d new column(s).", .sc_fmt_n(nrow(other)), length(new_cols))
  }
  list(df = out, note = note)
}

#' Append datasets below a base dataset
#'
#' Stacks one or more datasets below a base dataset, lining the columns up
#' by name. Column names are matched whatever their case or surrounding
#' spaces. Every column of every dataset is kept: the base's columns first,
#' in its order, then any new ones, `NA` where a dataset did not have them.
#' `sc_stack()` is another name for this function.
#' @param base The first data frame, or all of them as one list.
#' @param ... The data frames to add below it, in order. Any number.
#' @param dedupe `TRUE` (the default) drops rows that are exact duplicates
#'   of an earlier row, in every column. `FALSE` keeps every row.
#' @return A `scelo_table` of all the rows. The notes say, for each added
#'   dataset, how many rows and new columns it brought and how many
#'   duplicates were dropped.
#' @examples
#' a <- data.frame(policy_id = c("P1", "P2", "P3"), premium = 1:3)
#' sc_append(a, data.frame(policy_id = c("P1", "P2", "P3"), premium = c(1, 2, 5)))
#' sc_append(list(a, a, a), dedupe = FALSE)
#' @export
sc_append <- function(base, ..., dedupe = TRUE) {
  parts <- .sc_split_legacy(list(...))
  if (length(parts$legacy)) {   # sc_append(a, b, FALSE): the position before 0.1.3
    if (length(parts$legacy) != 1L || !is.logical(parts$legacy[[1]])) stop("sc_append takes data frames, then dedupe = TRUE or FALSE by name.", call. = FALSE)
    dedupe <- isTRUE(parts$legacy[[1]])
  }
  frames <- .sc_frames("sc_append", base, parts$frames)
  .sc_tool("sc_append", list(base = frames[[1]], other = frames[[2]], n = length(frames), dedupe = dedupe), frames[[1]], {
    out <- frames[[1]]; notes <- character()
    for (i in seq_along(frames)[-1]) {
      r <- .sc_append2(out, frames[[i]], dedupe)
      out <- r$df
      notes <- c(notes, if (length(frames) == 2L) r$note else sprintf("dataset %d: %s", i, r$note))
    }
    sc_table(out, title = if (length(frames) == 2L) "append" else sprintf("append · %d datasets", length(frames)), stage = "soft", notes = notes)
  })
}

#' @rdname sc_append
#' @export
sc_stack <- sc_append

#' Combine datasets into one
#'
#' Combines two or more datasets, choosing for each whether to append its
#' rows or join its columns. Datasets are added one at a time to the result
#' so far. Unless `how` says otherwise, each step does what
#' [sc_suggest_combine()] proposes: append when the columns line up, join
#' on a shared key when one exists. The notes record every step and how
#' confident the choice was.
#' @param base The first data frame, or all of them as one list.
#' @param ... The data frames to add, in order. Any number.
#' @param key The key column for the joins. `NULL` lets each join pick its
#'   own (see [sc_join()]). A vector gives one key per added dataset.
#' @param how What to do at each step. `NULL` (the default) chooses each
#'   step from the data. One value applies to every step; a vector gives one
#'   per added dataset. `"append"` stacks the rows below, dropping exact
#'   duplicates. `"join"`, `"join-left"` or `"left"` joins on the key and
#'   keeps every row of the result so far. `"inner"` or `"join-inner"` joins
#'   and keeps only the rows that found a match. `"auto"` chooses from the
#'   data, for use inside a vector.
#' @return A `scelo_table`: the combined dataset, with one or two notes per
#'   step.
#' @examples
#' a <- data.frame(policy_id = c("P1", "P2", "P3"), premium = 1:3)
#' sc_combine(a, data.frame(policy_id = c("P1", "P2", "P3"), premium = c(1, 2, 5)))
#' sc_combine(list(a, a, a), how = "append")
#' @export
sc_combine <- function(base, ..., key = NULL, how = NULL) {
  frames <- .sc_frames("sc_combine", base, list(...))
  others <- frames[-1]
  .sc_tool("sc_combine", list(base = frames[[1]], n = length(others), key = key, how = how), frames[[1]], {
    steps <- length(others)
    hows <- .sc_per_step("how", how, steps); keys <- .sc_per_step("key", key, steps)
    out <- frames[[1]]
    notes <- character()
    for (i in seq_len(steps)) {
      other <- others[[i]]
      h <- if (is.null(hows[[i]]) || is.na(hows[[i]])) NULL else tolower(trimws(as.character(hows[[i]])))
      k <- if (is.null(keys[[i]]) || is.na(keys[[i]])) NULL else keys[[i]]
      forced <- !is.null(h) && !h %in% c("auto", "suggest")
      if (identical(h, "append")) {
        step <- sc_append(out, other)
      } else if (forced && h %in% .SC_JOIN_LEFT) {
        step <- sc_join(out, other, key = k)
      } else if (forced && h %in% .SC_JOIN_INNER) {
        step <- sc_join(out, other, key = k, how = "inner")
      } else if (!forced) {
        s <- sc_suggest_combine(out, other)
        step <- if (s$strategy == "join-left") {
          if (is.null(k)) sc_join(out, other, key = s$key, right_key = s$right_key) else sc_join(out, other, key = k)
        } else {
          sc_append(out, other, dedupe = isTRUE(s$dedupe_exact))
        }
        notes <- c(notes, sprintf("%s (confidence %.2f)", s$strategy, s$confidence))
      } else {
        stop(sprintf("how = \"%s\" is not a way to combine: use \"append\", \"join\" (left join), \"inner\", or leave it out to let each step be chosen from the data.", hows[[i]]), call. = FALSE)
      }
      notes <- c(notes, sc_notes(step))
      out <- step
    }
    sc_table(.sc_plain_df(out), title = sprintf("combine · %d datasets", steps + 1L), stage = "soft", notes = notes)
  })
}

#' List the cells in which two versions of a dataset differ
#'
#' Lists the cells in which two data frames differ, for example a dataset
#' before and after a change. The rows of the two are paired, by a key column
#' or by position, and every column the two share is compared cell by cell.
#' Numeric columns differ when the gap is larger than `tol`; all other columns
#' are compared as text. A cell missing in both is not a difference; a cell
#' missing in one only is. Rows and columns that only one data frame has are
#' not compared, only counted in the note.
#' @param a The first version, a data frame.
#' @param b The second version, a data frame.
#' @param key Name of the column that identifies a row in both (a policy or
#'   claim number). Rows are paired on equal values of it, so the row order may
#'   differ. It must hold each value once in each of the two: a repeated value is
#'   refused, because its rows could not be paired. Left `NULL`:
#'   rows are paired by position, the first with the first.
#' @param tol The largest gap between two numbers that still counts as equal.
#'   The default, 0, reports every difference, however small; use, say, 0.005
#'   to ignore rounding in cents.
#' @return A `scelo_table` with one row per differing cell and the columns
#'   * `key`: the row's value of `key` (as text), or its row number when no key
#'     was given;
#'   * `column`: the column the cell is in;
#'   * `a` and `b`: the two values (as text unless every differing cell is a
#'     number);
#'   * `delta`: `a` minus `b` for numeric columns, `NA` for the others.
#'
#'   The title gives the number of differing cells. The note gives the number
#'   of rows paired, the rows only in `a` and only in `b`, and the columns only
#'   one of them has.
#' @examples
#' a <- data.frame(id = c(1, 2, 3), paid = c(100, 200, 300))
#' b <- data.frame(id = c(1, 2, 4), paid = c(100, 250, 300))
#' sc_diff(a, b, key = "id")
#' nrow(sc_diff(a, b, key = "id", tol = 60))
#' @export
sc_diff <- function(a, b, key = NULL, tol = 0) {
  if (!is.null(key)) {
    ka <- as.character(a[[key]]); kb <- as.character(b[[key]])
    for (side in c("a", "b")) {
      k <- if (side == "a") ka else kb
      if (anyDuplicated(k)) stop(sprintf("diff pairs rows by `%s`, so each value may occur once: '%s' occurs more than once in %s", key, k[anyDuplicated(k)], side), call. = FALSE)
    }
    common <- ka[ka %in% kb]
    ia <- match(common, ka); ib <- match(common, kb)
    only_a_rows <- sum(!ka %in% kb); only_b_rows <- sum(!kb %in% ka)
    cols <- setdiff(intersect(names(a), names(b)), key)
  } else {
    n <- min(nrow(a), nrow(b))
    common <- seq_len(n)
    ia <- ib <- seq_len(n)
    only_a_rows <- nrow(a) - n; only_b_rows <- nrow(b) - n
    cols <- intersect(names(a), names(b))
  }
  chunks <- list()
  for (c in cols) {
    va <- a[[c]][ia]; vb <- b[[c]][ib]
    num <- is.numeric(va) && is.numeric(vb)
    if (num) {
      d <- abs(as.numeric(va) - as.numeric(vb))
      m <- (!is.na(d) & d > tol) | (is.na(va) != is.na(vb))
    } else {
      sa <- as.character(va); sb <- as.character(vb)
      m <- !(is.na(sa) & is.na(sb)) & (is.na(sa) != is.na(sb) | (!is.na(sa) & !is.na(sb) & sa != sb))
    }
    if (any(m)) chunks[[length(chunks) + 1L]] <- list(key = common[m], column = rep(c, sum(m)), a = va[m], b = vb[m], delta = if (num) as.numeric(va[m]) - as.numeric(vb[m]) else rep(NA_real_, sum(m)))
  }
  all_num <- length(chunks) > 0 && all(vapply(chunks, function(ch) is.numeric(ch$a) && is.numeric(ch$b), logical(1)))
  cell <- function(v) if (all_num) as.numeric(v) else as.character(v)
  out <- if (length(chunks)) {
    data.frame(
      key = if (is.null(key)) as.integer(unlist(lapply(chunks, `[[`, "key"))) else as.character(unlist(lapply(chunks, `[[`, "key"))),
      column = unlist(lapply(chunks, `[[`, "column")),
      a = unlist(lapply(chunks, function(ch) cell(ch$a))), b = unlist(lapply(chunks, function(ch) cell(ch$b))),
      delta = unlist(lapply(chunks, `[[`, "delta")), stringsAsFactors = FALSE
    )
  } else {
    data.frame(key = character(), column = character(), a = character(), b = character(), delta = numeric(), stringsAsFactors = FALSE)
  }
  only_a <- setdiff(names(a), names(b)); only_b <- setdiff(names(b), names(a))
  sc_table(out, title = sprintf("diff · %d differing cells", nrow(out)), stage = "hard", notes = sprintf(
    "%s aligned rows; rows only in a: %d, only in b: %d; columns only in a: %s, only in b: %s.",
    .sc_fmt_n(length(common)), only_a_rows, only_b_rows,
    if (length(only_a)) paste(only_a, collapse = ", ") else "none", if (length(only_b)) paste(only_b, collapse = ", ") else "none"
  ))
}

#' Check that two results agree
#'
#' Checks that two results agree to within a tolerance: two numbers, two
#' vectors or two whole data frames. Use it to confirm that a figure computed
#' two ways, or in two tools, is the same. Data frames and vectors are compared
#' cell by cell in the order given: the first row with the first row, the first
#' column with the first column. Row names and column names are not looked at.
#' Cells that are numbers on both sides must be within the tolerance; all other
#' cells (text, or missing on either side) must read the same as text.
#' @param a The first result: a number, a vector or a data frame.
#' @param b The second result. When the two do not have the same number of rows
#'   and columns the answer is `FALSE`.
#' @param tol The largest gap that still counts as agreement.
#' @param rel How `tol` is read. `FALSE` (the default): as an absolute gap, |a
#'   - b| at most `tol`. `TRUE`: as a share of the larger of the two figures,
#'   |a - b| at most `tol` times max(|a|, |b|), so 0.01 means within 1 %.
#' @return `TRUE` when every cell agrees, `FALSE` otherwise.
#' @examples
#' sc_tieout(100, 100.0000001)
#' sc_tieout(100, 101, tol = 0.02, rel = TRUE)
#' sc_tieout(data.frame(x = 1:3), data.frame(x = c(1, 2, 5)))
#' @export
sc_tieout <- function(a, b, tol = 1e-6, rel = FALSE) {
  if (is.atomic(a) && is.atomic(b) && length(a) == 1 && length(b) == 1 && is.numeric(a) && is.numeric(b)) {
    d <- abs(as.numeric(a) - as.numeric(b))
    return(d <= (if (rel) tol * max(abs(as.numeric(a)), abs(as.numeric(b)), 1e-300) else tol))
  }
  A <- if (is.data.frame(a)) as.data.frame(a) else data.frame(x = a, stringsAsFactors = FALSE)
  B <- if (is.data.frame(b)) as.data.frame(b) else data.frame(x = b, stringsAsFactors = FALSE)
  if (nrow(A) != nrow(B) || ncol(A) != ncol(B)) return(FALSE)
  tonum <- function(df) vapply(df, function(col) suppressWarnings(as.numeric(if (is.factor(col)) as.character(col) else col)), numeric(nrow(df)))
  An <- matrix(tonum(A), nrow(A)); Bn <- matrix(tonum(B), nrow(B))
  num <- !is.na(An) & !is.na(Bn)
  ok <- if (rel) abs(An[num] - Bn[num]) <= tol * pmax(abs(An[num]), abs(Bn[num])) else abs(An[num] - Bn[num]) <= tol
  if (!all(ok)) return(FALSE)
  rest <- !num
  if (!any(rest)) return(TRUE)
  As <- matrix(vapply(A, as.character, character(nrow(A))), nrow(A)); Bs <- matrix(vapply(B, as.character, character(nrow(B))), nrow(B))
  x <- As[rest]; y <- Bs[rest]
  all((is.na(x) & is.na(y)) | (!is.na(x) & !is.na(y) & x == y))
}
