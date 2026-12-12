# Workspace: the Hard Data layer's "global workspace" diagnostics.
#
# A port of the IDE's numpy bottleneck bridge (apps/web/.../bridges/
# bottleneckPython.ts) and the active-subspace pieces around it: which few
# directions in the drivers the report heads actually turn on, how sparse
# and non-negative the broadcast from codes to heads is, and whether the
# codes are causally aligned with the marginal slopes. The linear special
# case with one code is exactly Lee-Carter; see Denewade (2026), "A Global
# Workspace for Actuarial Models". The eigen-decompositions are base R's
# eigen(); the projected-gradient fit of the broadcast runs on all heads at
# once (one matrix update per step instead of one per head), which gives
# the numpy bridge's numbers in a fraction of its time.

#' Participation ratio
#'
#' Counts how many directions really matter in a set of eigenvalues: the
#' participation ratio (sum of lambda)^2 / sum of lambda^2.
#'
#' The eigenvalues of a covariance matrix say how much of the variation each
#' direction carries. When one eigenvalue holds everything the ratio is 1;
#' when k eigenvalues are equal and the rest are zero it is k. In between it
#' is a fractional "effective number" of directions.
#' @param eigenvalues A numeric vector of eigenvalues (lambda). Zero,
#'   negative and missing entries are ignored.
#' @return A number: (sum of the eigenvalues)^2 / (sum of their squares); 0
#'   when none is positive.
#' @examples
#' sc_participation_ratio(c(3, 1, 0.1))
#' @export
sc_participation_ratio <- function(eigenvalues) {
  w <- as.numeric(eigenvalues)
  w <- w[!is.na(w) & w > 0]
  if (!length(w)) return(0)
  sum(w)^2 / sum(w^2)
}

# Name a direction by its largest loadings: "mortality trend up, cohort effect down".
.sc_name_code <- function(loadings, cols) {
  ord <- order(-abs(loadings))
  top <- abs(loadings[ord[1]])
  parts <- character()
  for (j in utils::head(ord, 3)) {
    if (top > 0 && abs(loadings[j]) >= 0.35 * top) {
      parts <- c(parts, paste(gsub("[_-]", " ", as.character(cols[j])), if (loadings[j] > 0) "up" else "down"))
    }
  }
  if (length(parts)) paste(parts, collapse = ", ") else "mixed"
}

# Numeric matrix of the named columns, complete rows only, thinned to max_rows
# by a regular stride (the IDE's cap).
.sc_numeric_matrix <- function(df, cols, max_rows) {
  X <- as.data.frame(lapply(df[cols], function(v) suppressWarnings(as.numeric(if (is.factor(v)) as.character(v) else v))))
  X <- X[stats::complete.cases(X), , drop = FALSE]
  if (nrow(X) > max_rows) {
    step <- max(1L, nrow(X) %/% max_rows)
    X <- X[seq(1L, nrow(X), by = step), , drop = FALSE]
  }
  m <- as.matrix(X)
  dimnames(m) <- NULL
  m
}

.sc_standardise <- function(X) {
  mu <- colMeans(X)
  sd <- apply(X, 2, stats::sd)
  sd[sd < 1e-9] <- 1
  sweep(sweep(X, 2, mu, "-"), 2, sd, "/")
}

#' Workspace bottleneck
#'
#' Finds the few underlying directions (codes) behind a set of numeric
#' columns and shows how strongly each code feeds each column.
#'
#' The columns are standardised (mean 0, standard deviation 1) and their `r`
#' leading principal directions are taken: the eigenvectors of their
#' covariance matrix with the largest eigenvalues, as in principal component
#' analysis (PCA). These are the codes, each named after the columns that
#' weigh most in it ("mortality trend up, cohort effect down"). Every
#' column, called a head here, is then rebuilt from the codes with weights
#' that may not be negative; small weights are pushed to exactly zero by a
#' penalty. The table of weights, heads x codes, is the broadcast. Four
#' figures say how good the picture is:
#'
#' * participation ratio (PR): the effective number of codes in use;
#' * reconstruction R^2: the share of the columns' variance the codes
#'   reproduce, averaged over the columns;
#' * causal alignment: how well each code's weights match the slopes of the
#'   columns on that code (squared correlation, averaged over codes);
#' * sparsity: the share of weights that are practically zero (below 2\% of
#'   the largest).
#'
#' At least 10 complete rows and 3 columns are needed.
#' @param df A data frame with one row per observation (policy, scenario,
#'   model run).
#' @param columns The columns to analyse. `NULL`: every numeric column. Rows
#'   with a missing value in any of them are left out.
#' @param r Number of codes to keep. It is held between 1 and the number of
#'   columns minus 1.
#' @param l1 Strength of the penalty that pushes small broadcast weights to
#'   zero (an L1, or lasso, penalty). Larger gives a sparser broadcast.
#' @param max_rows A larger frame is thinned to about this many rows by
#'   taking every k-th row, to keep the fit fast.
#' @return A `scelo_table`, the broadcast: one row per column (named in
#'   `head`) and one column per code, named `code k: <name>`, holding the
#'   weight, 0 or positive, with which the code feeds that column. The basis
#'   line gives the four figures. Attributes: `participation_ratio`,
#'   `reconstruction_r2`, `causal_alignment`, `sparsity`, `code_loadings` (a
#'   data frame, columns x codes, of each code's make-up) and `eigenvalues`
#'   (all of them, largest first).
#' @examples
#' ws <- sc_sample("workspace-demo")
#' b <- sc_bottleneck(ws[, 1:6], r = 2)
#' attr(b, "causal_alignment")
#' @export
sc_bottleneck <- function(df, columns = NULL, r = 3, l1 = 1e-3, max_rows = 20000) {
  .sc_tool("sc_bottleneck", list(df = df, columns = columns, r = r, l1 = l1), df, {
    cols <- if (!is.null(columns)) as.character(columns) else .sc_numeric_columns(df)
    X <- .sc_numeric_matrix(df, cols, max_rows)
    if (nrow(X) < 10 || ncol(X) < 3) stop("need at least 10 complete rows and 3 numeric columns", call. = FALSE)
    p <- ncol(X)
    r <- max(1L, min(as.integer(r), p - 1L))
    Z <- .sc_standardise(X)
    C <- stats::cov(Z)
    e <- eigen(C, symmetric = TRUE)
    w <- e$values
    Vr <- e$vectors[, seq_len(r), drop = FALSE]
    codes <- Z %*% Vr
    rowsum <- rowSums(Z)
    for (k in seq_len(r)) {
      if (stats::sd(rowsum) > 0 && stats::sd(codes[, k]) > 0 && stats::cor(codes[, k], rowsum) < 0) {
        Vr[, k] <- -Vr[, k]
        codes[, k] <- -codes[, k]
      }
    }
    G <- crossprod(codes)
    lr <- 1 / (sum(diag(G)) + 1e-9)
    Gt <- crossprod(Z, codes) # p x r: codes' z_c for every head at once
    B <- matrix(0, p, r)
    for (i in seq_len(300)) B <- pmax(B - lr * (B %*% G - Gt + l1), 0)
    recon <- codes %*% t(B)
    ss_res <- colSums((Z - recon)^2)
    ss_tot <- colSums(Z^2)
    r2 <- mean(pmin(1, pmax(0, 1 - ss_res / ifelse(ss_tot > 0, ss_tot, 1))))
    aligns <- numeric()
    for (k in seq_len(r)) {
      zk <- codes[, k]
      vk <- mean((zk - mean(zk))^2)
      slopes <- if (vk > 0) as.numeric(stats::cov(Z, zk)) / vk else rep(0, p)
      if (stats::sd(B[, k]) > 0 && stats::sd(slopes) > 0) aligns <- c(aligns, stats::cor(B[, k], slopes)^2)
    }
    align <- if (length(aligns)) mean(aligns) else 0
    pr <- sc_participation_ratio(w[seq_len(r)])
    sparsity <- if (length(B) && max(abs(B)) > 0) mean(abs(B) < 0.02 * max(abs(B))) else 1
    names <- vapply(seq_len(r), function(k) .sc_name_code(Vr[, k], cols), character(1))
    out <- data.frame(head = cols, stringsAsFactors = FALSE)
    for (k in seq_len(r)) out[[sprintf("code %d: %s", k, names[k])]] <- B[, k]
    t <- sc_table(out, title = sprintf("Workspace bottleneck · %d codes · %s rows", r, format(nrow(X), big.mark = ",")),
                  basis = sprintf("PR %.2f · reconstruction R² %.2f · causal alignment %.2f · sparsity %.2f", pr, r2, align, sparsity), stage = "hard", notes = c(
      "Codes are the leading eigenvectors of the standardised driver covariance, oriented positively; the broadcast B ≥ 0 is fitted by projected gradient with an L1 penalty (300 steps).",
      "Participation ratio = effective number of codes; causal alignment = how well each code's broadcast matches the marginal slopes of the heads on that code."
    ))
    loadings <- as.data.frame(Vr)
    names(loadings) <- names
    loadings <- cbind(data.frame(head = cols, stringsAsFactors = FALSE), loadings)
    attr(t, "participation_ratio") <- pr
    attr(t, "reconstruction_r2") <- r2
    attr(t, "causal_alignment") <- align
    attr(t, "sparsity") <- sparsity
    attr(t, "code_loadings") <- loadings
    attr(t, "eigenvalues") <- w
    t
  })
}

#' Active subspace of a readout
#'
#' Finds the few combinations of inputs that an output actually responds to
#' (its active subspace), and how much each one matters.
#'
#' An output (the readout: a premium, a reserve, an annuity value) may
#' depend on many drivers yet change along only a few directions in them. To
#' find those directions the readout is first approximated by a quadratic
#' surface in the standardised drivers (a regression on the drivers, their
#' squares and their pairwise products). The gradient of that surface, the
#' direction of steepest change, is taken at every row, and the matrix
#' C = E(grad f grad f'), the average of the gradients' outer products, is
#' split into its eigenvectors. An eigenvector with a large eigenvalue is a
#' direction along which the readout changes a lot; one with a near-zero
#' eigenvalue can be ignored.
#'
#' Each direction is reported with its sensitivity share (how much of the
#' readout's responsiveness it carries) beside its variance share (how much
#' of the drivers' own variation lies along it). A direction can carry most
#' of the decision and almost none of the variance: that is the workspace
#' signature, and it is why a method that looks only at variance, such as
#' principal component analysis (PCA), can miss what matters.
#' @param df A data frame with one row per observation.
#' @param readout The output column to explain.
#' @param drivers The input columns. `NULL`: every numeric column except
#'   `readout`. Rows with a missing value are left out.
#' @param max_rows A larger frame is thinned to about this many rows by
#'   taking every k-th row.
#' @return A `scelo_table` with one row per direction, the most important
#'   first, six at most: `direction` (its rank, 1 for the most sensitive);
#'   `eigenvalue` (mean squared slope of the readout along it);
#'   `sensitivity_share` (its eigenvalue as a share of the total);
#'   `variance_share` (the share of the drivers' variance along it); `name`
#'   (the drivers that weigh most in it, with their sign); `loadings` (every
#'   driver with a weight of at least 0.2 in it). The basis gives the number
#'   of drivers, the R^2 of the quadratic approximation (how far to trust
#'   it), the rank (the number of directions with an eigenvalue above 0.1\%
#'   of the largest) and the participation ratio (PR). Attributes: `rank`,
#'   `participation_ratio`, `surrogate_r2`, `sensitivity_spectrum` (all
#'   eigenvalues of C), `variance_spectrum` (eigenvalues of the drivers'
#'   covariance) and `directions` (the eigenvectors, one per column).
#' @examples
#' ws <- sc_sample("workspace-demo")
#' a <- sc_active_subspace(ws, "annuity_60", drivers = c("mortality_trend", "cohort_effect", "smoking_index", "crude_rate"))
#' attr(a, "rank")
#' @export
sc_active_subspace <- function(df, readout, drivers = NULL, max_rows = 20000) {
  .sc_tool("sc_active_subspace", list(df = df, readout = readout, drivers = drivers), df, {
    if (!readout %in% names(df)) stop(sprintf('column "%s" is not in the data (have: %s)', readout, paste(names(df), collapse = ", ")), call. = FALSE)
    cols <- if (!is.null(drivers)) as.character(drivers) else setdiff(.sc_numeric_columns(df), readout)
    M <- .sc_numeric_matrix(df, c(cols, readout), max_rows)
    X <- M[, seq_along(cols), drop = FALSE]
    y <- M[, length(cols) + 1L]
    Z <- .sc_standardise(X)
    n <- nrow(Z)
    p <- ncol(Z)
    # quadratic surrogate: y ~ b0 + sum b_i z_i + sum_{i<=j} c_ij z_i z_j
    pairs <- which(upper.tri(diag(p), diag = TRUE), arr.ind = TRUE)
    pairs <- pairs[order(pairs[, 1], pairs[, 2]), , drop = FALSE]
    Fm <- cbind(1, Z, Z[, pairs[, 1], drop = FALSE] * Z[, pairs[, 2], drop = FALSE])
    fit <- stats::lm.fit(Fm, y)
    beta <- fit$coefficients
    beta[is.na(beta)] <- 0
    yhat <- as.numeric(Fm %*% beta)
    r2 <- if (stats::var(y) > 0) 1 - sum((y - yhat)^2) / sum((y - mean(y))^2) else 0
    lin <- beta[1 + seq_len(p)]
    Q <- matrix(0, p, p) # symmetric: 2 c_ii on the diagonal, c_ij off it
    for (k in seq_len(nrow(pairs))) {
      i <- pairs[k, 1]; j <- pairs[k, 2]
      if (i == j) Q[i, i] <- 2 * beta[1 + p + k] else { Q[i, j] <- beta[1 + p + k]; Q[j, i] <- beta[1 + p + k] }
    }
    grads <- matrix(lin, n, p, byrow = TRUE) + Z %*% Q
    Cf <- crossprod(grads) / n
    e <- eigen(Cf, symmetric = TRUE)
    w <- e$values
    V <- e$vectors
    CZ <- stats::cov(Z)
    var_eig <- sort(eigen(CZ, symmetric = TRUE, only.values = TRUE)$values, decreasing = TRUE)
    tau <- if (w[1] > 0) 1e-3 * w[1] else 0
    rank <- sum(w > tau)
    kk <- seq_len(min(6L, p))
    rows <- lapply(kk, function(k) {
      v <- V[, k]
      vshare <- if (sum(var_eig) > 0) as.numeric(t(v) %*% CZ %*% v) / sum(var_eig) else 0
      keep <- abs(v) >= 0.2
      data.frame(direction = k, eigenvalue = w[k], sensitivity_share = if (sum(w) > 0) w[k] / sum(w) else 0, variance_share = vshare,
                 name = .sc_name_code(v, cols), loadings = paste(sprintf("%s:%+.2f", cols[keep], v[keep]), collapse = ", "), stringsAsFactors = FALSE)
    })
    out <- do.call(rbind, rows)
    pr <- sc_participation_ratio(w)
    t <- sc_table(out, title = sprintf("Active subspace · %s", readout), basis = sprintf("%d drivers · surrogate R² %.2f · rank %d · PR %.2f", p, r2, rank, pr), stage = "hard", notes = c(
      "Directions are eigenvectors of C = E[∇f∇fᵀ] for a quadratic surrogate of the readout; sensitivity share is the share of C's trace, variance share the share of input variance the direction occupies.",
      sprintf("Workspace variance fraction %.3f over the %d active directions.", sum(utils::head(out$variance_share, rank)), rank)
    ))
    attr(t, "rank") <- rank
    attr(t, "participation_ratio") <- pr
    attr(t, "surrogate_r2") <- r2
    attr(t, "sensitivity_spectrum") <- w
    attr(t, "variance_spectrum") <- var_eig
    attr(t, "directions") <- V
    t
  })
}
