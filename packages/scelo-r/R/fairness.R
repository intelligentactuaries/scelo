# Fairness: group metrics and the IDE's protected-direction audit.
#
# A rating model can discriminate without ever seeing the protected
# attribute, so two readouts live here. sc_fairness() gives the standard
# group metrics (demographic parity, disparate impact / four-fifths, equal
# opportunity, equalised odds, calibration by group) for a score or a
# decision. sc_fairness_audit() is the Hard Data layer's indirect-
# discrimination readout (workspace/fairness.ts): residualise a prediction
# on the legitimate factors, measure how much of what is left aligns with
# the protected attribute, and show the same numbers after mitigation, so
# the before / after sits in one table. Both follow
# packages/scelo-py/src/scelo/fairness.py.

.sc_binary <- function(s) {
  if (is.logical(s)) return(as.numeric(s))
  v <- .sc_num_or_na(s)
  if (!anyNA(v)) return(v)
  as.numeric(tolower(trimws(as.character(s))) %in% c("1", "true", "yes", "y", "t"))
}

.sc_nanmax <- function(v) if (all(is.na(v))) NA_real_ else max(v, na.rm = TRUE)
.sc_nanmin <- function(v) if (all(is.na(v))) NA_real_ else min(v, na.rm = TRUE)

#' Group fairness metrics
#'
#' Compares how a score or a decision treats each group: how often each
#' group is selected, and how often the decision is right or wrong for it.
#'
#' Use it to check a pricing, underwriting, claims or fraud model for
#' unequal treatment of, say, the sexes or the provinces. The rows are split
#' by `group`; in each group the decision (`pred`) is set against what
#' actually happened (`y`), and the table gives one row per group with the
#' measures listed under Value. The notes then state the gaps between the
#' groups, which are the standard fairness tests:
#'
#' * demographic parity: every group is selected at the same rate (the gap
#'   is the highest selection rate minus the lowest);
#' * disparate impact: each group's selection rate divided by the highest
#'   group's. The four-fifths rule flags a ratio below 0.8;
#' * equal opportunity: among the cases whose outcome was 1, every group is
#'   selected at the same rate (the gap in the true positive rate);
#' * equalised odds: that, and the same among the cases whose outcome was 0
#'   (the gap in the false positive rate).
#'
#' "Selected" means a positive decision, whatever that is in your data. If a
#' positive decision is the bad one (flagged for investigation, declined),
#' the group with the highest rate is the worst treated, not the best.
#'
#' @param df A data frame with one row per case (policy, applicant, claim).
#' @param y Column holding what actually happened: 1 / 0, `TRUE` / `FALSE`,
#'   or text, where `1`, `true`, `yes`, `y` and `t` (any case) count as 1
#'   and anything else as 0.
#' @param pred Column holding the model's output: either a decision already
#'   (only 0 and 1), or a score or probability. It is read as a score when
#'   any value lies strictly between 0 and 1 or above 1, and is then turned
#'   into a decision: 1 where the score is at or above `threshold`.
#' @param group Column holding the group of each case (sex, province, age
#'   band). Its values are read as text labels.
#' @param threshold The score at or above which the decision is positive.
#'   Not used when `pred` is already a 0 / 1 decision.
#' @return A `scelo_table` with one row per group, in order of first
#'   appearance: the `group` column under its own name (the group's label);
#'   `n` (number of cases); `base_rate` (share of the group whose outcome
#'   `y` is 1); `selection_rate` (share of the group with a positive
#'   decision); `tpr` (true positive rate, TPR: the share of the group's
#'   outcome-1 cases that got a positive decision); `fpr` (false positive
#'   rate, FPR: the share of the group's outcome-0 cases that got a positive
#'   decision); `precision` (of the group's positive decisions, the share
#'   whose outcome was 1: calibration of the positive decision);
#'   `mean_score` (mean of `pred`); `disparate_impact` (the group's
#'   selection rate divided by the highest selection rate of any group, so 1
#'   for that group). The notes give the demographic parity gap, the lowest
#'   disparate impact and whether it passes the four-fifths rule, the
#'   equal-opportunity (TPR) gap and the equalised-odds FPR gap. The basis
#'   records the threshold.
#' @examples
#' df <- data.frame(g = rep(c("a", "b"), 50), y = rep(c(0, 1, 1, 0), 25),
#'                  score = rep(c(0.7, 0.4, 0.8, 0.3), 25))
#' sc_fairness(df, "y", "score", "g")
#' @export
sc_fairness <- function(df, y, pred, group, threshold = 0.5) {
  .sc_tool("sc_fairness", list(df = df, y = y, pred = pred, group = group, threshold = threshold), df, {
    yy <- .sc_binary(df[[y]])
    pp <- .sc_num_or_na(df[[pred]])
    score_like <- (!all(is.na(pp)) && max(pp, na.rm = TRUE) > 1) || any(pp > 0 & pp < 1, na.rm = TRUE)
    dec <- if (score_like) as.numeric(!is.na(pp) & pp >= threshold) else pp
    g <- as.character(df[[group]])
    lvls <- unique(g)
    rows <- lapply(lvls, function(lv) {
      m <- if (is.na(lv)) is.na(g) else !is.na(g) & g == lv
      d <- dec[m]
      pos <- yy[m] == 1
      neg <- yy[m] == 0
      data.frame(group = lv, n = sum(m), base_rate = mean(yy[m]), selection_rate = mean(d),
                 tpr = if (any(pos, na.rm = TRUE)) mean(d[which(pos)]) else NA_real_,
                 fpr = if (any(neg, na.rm = TRUE)) mean(d[which(neg)]) else NA_real_,
                 precision = if (any(d == 1, na.rm = TRUE)) mean(yy[m][which(d == 1)]) else NA_real_,
                 mean_score = mean(pp[m], na.rm = TRUE), stringsAsFactors = FALSE)
    })
    out <- do.call(rbind, rows)
    names(out)[1] <- group
    out$disparate_impact <- out$selection_rate / .sc_nanmax(out$selection_rate)
    di_min <- .sc_nanmin(out$disparate_impact)
    notes <- c(
      paste0(sprintf("Demographic parity gap %.3f; disparate impact min %.3f", .sc_nanmax(out$selection_rate) - .sc_nanmin(out$selection_rate), di_min),
             if (!is.na(di_min) && di_min < 0.8) " (below the four-fifths rule)" else " (passes the four-fifths rule)", "."),
      sprintf("Equal-opportunity gap (TPR) %.3f; equalised-odds FPR gap %.3f.", .sc_nanmax(out$tpr) - .sc_nanmin(out$tpr), .sc_nanmax(out$fpr) - .sc_nanmin(out$fpr))
    )
    sc_table(out, title = sprintf("Fairness · %s vs %s by %s", pred, y, group), basis = sprintf("threshold %s", format(threshold)), stage = "hard", notes = notes)
  })
}

#' Disparate impact
#'
#' Divides each group's selection rate by the highest group's: the ratio the
#' four-fifths rule tests.
#'
#' The selection rate of a group is the share of its cases with a positive
#' decision. Disparate impact is that rate divided by the rate of the group
#' selected most often, so the most-selected group scores 1 and the others
#' score between 0 and 1. Under the four-fifths rule a ratio below 0.8 calls
#' for an explanation. `sc_parity()` is another name for this function;
#' [sc_fairness()] gives the same ratio beside the other group measures.
#'
#' @param df A data frame with one row per case.
#' @param pred Column holding a 0 / 1 decision, or a score. When any value
#'   lies strictly between 0 and 1, or above 1, the column is read as a score
#'   and cut at `threshold` (the same reading as [sc_fairness()]); otherwise
#'   its 0 / 1 values are averaged as they are.
#' @param group Column holding the group of each case. Its values are read
#'   as text labels.
#' @param threshold The score at or above which the decision is positive.
#'   Not used when `pred` is already a 0 / 1 decision.
#' @return A named numeric vector with one value per group, named by the
#'   group's label in sorted order: its selection rate divided by the highest
#'   selection rate. The highest is 1.
#' @examples
#' df <- data.frame(g = rep(c("a", "b"), 50), score = rep(c(0.7, 0.4, 0.8, 0.3), 25))
#' sc_disparate_impact(df, "score", "g")
#' @export
sc_disparate_impact <- function(df, pred, group, threshold = 0.5) {
  pp <- .sc_num_or_na(df[[pred]])
  # the same reading of `pred` as sc_fairness(): anything that is not plain 0 / 1 is a score to cut at the threshold
  score_like <- (!all(is.na(pp)) && max(pp, na.rm = TRUE) > 1) || any(pp > 0 & pp < 1, na.rm = TRUE)
  dec <- if (score_like) as.numeric(!is.na(pp) & pp >= threshold) else pp
  g <- as.character(df[[group]])
  keep <- !is.na(g)
  lv <- sort(unique(g[keep]), method = "radix")
  s <- as.numeric(rowsum(dec[keep], match(g[keep], lv))) / tabulate(match(g[keep], lv), length(lv))
  names(s) <- lv
  s / max(s, na.rm = TRUE)
}

#' @rdname sc_disparate_impact
#' @export
sc_parity <- sc_disparate_impact

.sc_ols_fit <- function(X, y) {
  Xi <- cbind(1, X)
  as.vector(qr.fitted(qr(Xi), y))
}

#' Protected-direction audit
#'
#' Tests a prediction for indirect discrimination: how much of what the
#' legitimate rating factors do not explain lines up with a protected
#' attribute.
#'
#' A model can discriminate indirectly: it never sees the protected
#' attribute (sex, race, disability) but leans on other inputs that stand in
#' for it. This audit looks for that in the predictions themselves:
#'
#' 1. `pred` is regressed on the `legitimate` factors by ordinary least
#'    squares (OLS). The fitted part is what those factors explain; the
#'    residual is everything else in the prediction.
#' 2. `alignment` = corr(residual, protected)^2 * var(residual) / var(pred):
#'    the share of the prediction's variance that is both unexplained by the
#'    legitimate factors and in line with the protected attribute. 0 means
#'    the unexplained part has nothing to do with it.
#' 3. `disparity` = the absolute gap in mean prediction between the rows at
#'    or above the median of `protected` and the rows below it, divided by
#'    the standard deviation of the prediction. For a 0 / 1 indicator that
#'    is the gap between the two groups in standard deviations.
#' 4. `fit_to_legitimate` says how closely the prediction follows its
#'    legitimate fit: 1 - sum((prediction - fit)^2) / sum((fit - mean
#'    fit)^2), so 1 means identical.
#'
#' The `after` row repeats the three figures for a mitigated prediction: the
#' legitimate fit plus the residual with its straight-line dependence on the
#' protected attribute taken out. Alignment falls to zero by construction;
#' the row shows what disparity is left and how closely the mitigated
#' prediction follows the legitimate fit.
#'
#' Rows with a missing value in any of the columns are left out; at least 10
#' complete rows are needed.
#'
#' @param df A data frame with one row per case.
#' @param pred Numeric column holding the prediction to audit (a premium, a
#'   rate, a score).
#' @param protected Numeric column holding the protected attribute: a 0 / 1
#'   indicator of group membership, or a numeric stand-in. A text column
#'   raises an error that shows how to make the indicator.
#' @param legitimate Character vector of numeric columns that may properly
#'   drive the prediction (age, sum assured, claims history).
#' @return A `scelo_table` with two rows, `before` and `after` mitigation,
#'   and columns `stage`, `alignment`, `disparity` and `fit_to_legitimate`
#'   as defined above. The basis names the legitimate factors and the number
#'   of rows used. The `mitigated` attribute holds the mitigated prediction,
#'   named by the rows used.
#' @examples
#' set.seed(1)
#' df <- data.frame(age = sample(18:69, 400, TRUE), prot = rbinom(400, 1, 0.3))
#' df$score <- 0.02 * df$age + 0.5 * df$prot + rnorm(400, 0, 0.1)
#' sc_fairness_audit(df, "score", "prot", "age")
#' @export
sc_fairness_audit <- function(df, pred, protected, legitimate) {
  .sc_tool("sc_fairness_audit", list(df = df, pred = pred, protected = protected, legitimate = legitimate), df, {
    legitimate <- as.character(legitimate)
    cols <- c(pred, protected, legitimate)
    missing <- setdiff(cols, names(df))
    if (length(missing)) stop(sprintf("column \"%s\" is not in the data (have: %s)", missing[1], paste(names(df), collapse = ", ")), call. = FALSE)
    d <- as.data.frame(lapply(df[cols], .sc_num_or_na), stringsAsFactors = FALSE)
    names(d) <- cols
    for (c in cols) if (all(is.na(d[[c]])) && any(!is.na(df[[c]])))
      stop(sprintf('column "%s" is not numeric: sc_fairness_audit needs numbers, so pass a protected group as a 0/1 indicator (df$%s_flag <- as.integer(df$%s == "...")) or a numeric proxy', c, c, c), call. = FALSE)
    d <- d[stats::complete.cases(d), , drop = FALSE]
    if (nrow(d) < 10) stop("need at least 10 complete rows", call. = FALSE)
    p <- d[[pred]]
    A <- d[[protected]]
    L <- as.matrix(d[legitimate])
    fit <- .sc_ols_fit(L, p)
    resid <- p - fit
    pvar <- function(v) mean((v - mean(v))^2)
    psd <- function(v) sqrt(pvar(v))
    alignment <- function(r) if (psd(r) == 0 || psd(A) == 0) 0 else stats::cor(r, A)^2 * pvar(r) / pvar(p)
    disparity <- function(x) {
      hi <- A >= stats::median(A)
      if (all(hi) || !any(hi)) hi <- A > stats::median(A)
      if (all(hi) || !any(hi)) return(0)
      abs(mean(x[hi]) - mean(x[!hi])) / (if (psd(x) != 0) psd(x) else 1)
    }
    r2 <- function(x) if (pvar(fit) != 0) 1 - sum((x - fit)^2) / sum((fit - mean(fit))^2) else 0
    resid_clean <- resid - .sc_ols_fit(matrix(A, ncol = 1), resid) + mean(resid)
    p_after <- fit + resid_clean
    out <- data.frame(stage = c("before", "after"), alignment = c(alignment(resid), alignment(p_after - fit)),
                      disparity = c(disparity(p), disparity(p_after)), fit_to_legitimate = c(r2(p), r2(p_after)), stringsAsFactors = FALSE)
    t <- sc_table(out, title = sprintf("Protected-direction audit · %s vs %s", pred, protected),
                  basis = sprintf("legitimate: %s · n = %s", paste(legitimate, collapse = ", "), format(nrow(d), big.mark = ",")), stage = "hard", notes = c(
                    "alignment = share of the prediction's non-legitimate variation aligned with the protected attribute; disparity = |mean gap| / sd across the protected median split. Mitigation orthogonalises the residual to the protected attribute and keeps the legitimate fit."
                  ))
    attr(t, "mitigated") <- stats::setNames(p_after, rownames(d))
    t
  })
}
