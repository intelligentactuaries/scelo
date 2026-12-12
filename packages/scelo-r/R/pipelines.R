# One-liners: whole workflows as single calls, Stata-style.
#
# sc_reserve("claims.csv") (in reserving.R), sc_experience("deaths.csv"),
# sc_price("policies.csv", "claims ~ C(region)") and sc_quick("file") each
# run a complete, audited chain and hand back hard tables. They add no
# maths of their own: every step is one of the tools functions, so the
# audit trail shows the chain and the caveats of each step travel with the
# result (the graduation and the life table ride as attributes of the A/E
# table, the models as attributes of the relativities).

.sc_frame <- function(x) if (is.data.frame(x)) x else sc_load(x)

.sc_formula_string <- function(formula) {
  if (inherits(formula, "formula")) paste(deparse(formula, width.cutoff = 500L), collapse = " ") else as.character(formula)
}

#' Mortality experience study in one line
#'
#' Runs a whole mortality experience study in one call: compares actual
#' deaths with expected, smooths the observed rates and builds a life table
#' from them.
#'
#' Three steps, each one of the life functions:
#'
#' 1. [sc_ae()]: actual deaths against the deaths a mortality basis
#'    predicts, by age band. A/E (actual over expected) above 1 means more
#'    deaths than the basis predicts.
#' 2. [sc_graduate()]: the crude rates (deaths / exposure at each age) are
#'    smoothed into a graduated curve by the Whittaker-Henderson (WH)
#'    method.
#' 3. [sc_life_table()]: a life table (survivors, deaths, expectation of
#'    life) is built on the graduated rates.
#' @param data The experience, as a data frame or as a file to load
#'   (anything [sc_load()] reads): one row per age, or per finer cell, with
#'   an age, the deaths observed and the exposure (lives or life-years at
#'   risk).
#' @param expected The mortality basis to compare against, in any form
#'   [sc_ae()] takes: a data frame with age and qx columns (qx is the
#'   probability of dying within the year), a numeric vector of qx named by
#'   age, a list of Gompertz-Makeham parameters, `"makeham"` / `"gompertz"`,
#'   or a `scelo_qx` (see [sc_qx()]). `NULL`: Scelo's ILLUSTRATIVE
#'   Gompertz-Makeham basis, which is not a published table.
#' @param h Smoothing strength of the graduation: larger gives a smoother
#'   curve, smaller keeps it closer to the crude rates.
#' @param band Width of the age bands of the A/E table, in years; 1 gives
#'   single ages.
#' @param age,deaths,exposure The column names, when they cannot be found by
#'   name. `NULL`: `age` is looked up as `age`, `age_at_entry`,
#'   `attained_age`, `x`, ...; `deaths` as `deaths`, `d`, `dx`,
#'   `actual_deaths`, `died`, ...; `exposure` as `exposure`,
#'   `exposed_to_risk`, `etr`, `person_years`, ...
#' @return A `scelo_table`, the A/E table from [sc_ae()]: one row per age
#'   band and a total row. The attribute `graduated` holds the graduation
#'   (crude and graduated rate by age) and `life_table` the life table on
#'   the graduated rates; a note gives the expectation of life at the first
#'   age.
#' @examples
#' x <- data.frame(age = rep(40:79, each = 2), deaths = rep(c(1, 2), 40), exposure = 500)
#' e <- sc_experience(x)
#' attr(e, "life_table")$ex[1]
#' @export
sc_experience <- function(data, expected = NULL, h = 100, band = 5, age = NULL, deaths = NULL, exposure = NULL) {
  df <- .sc_frame(data)
  .sc_tool("sc_experience", Filter(Negate(is.null), list(expected = if (is.data.frame(expected)) "<data.frame>" else expected, h = h, band = band)), df, {
    a <- sc_infer(df, "age", age)
    d <- sc_infer(df, "deaths", deaths, exclude = a)
    e <- sc_infer(df, "exposure", exposure, exclude = c(a, d))
    aet <- sc_ae(df, expected, age = a, deaths = d, exposure = e, band = band)
    sub <- df[c(a, d, e)]
    names(sub) <- c("age", "deaths", "exposure")
    g <- sc_graduate(sub, h = h)
    gq <- stats::setNames(g$graduated, g$age)
    lt <- sc_life_table(gq)
    aet <- sc_note(aet, sprintf("Graduated crude rates (WH h=%g) and the life table on them sit in attr(, \"graduated\") / attr(, \"life_table\"); e(%d) = %.2f on the graduated basis.",
                                h, as.integer(lt$age[1]), lt$ex[1]))
    attr(aet, "graduated") <- g
    attr(aet, "life_table") <- lt
    aet
  })
}

#' Frequency (and severity) GLM pricing in one line
#'
#' Prices a book in one call: fits a claim-frequency model, optionally a
#' claim-severity model, and returns the rating relativities.
#'
#' The frequency model is a generalised linear model (GLM) fitted with
#' [sc_glm()] on the formula given. When `severity` names a claim-amount
#' column, a gamma GLM is fitted for the amount on the same rating factors,
#' using the rows with a positive amount, and the two sets of relativities
#' are multiplied into a pure-premium relativity per level. Rates multiply:
#' rate = base rate times one relativity per factor. For example
#' `sc_price(df, "claims ~ C(region) + age", offset = "exposure", severity = "paid")`.
#' @param data The policies or claims, as a data frame or as a file to load.
#' @param formula The frequency model, `"count ~ term + term"` (a string or
#'   a formula): the claim-count column on the left, the rating factors on
#'   the right, `C(name)` for a categorical (see [sc_glm()]).
#' @param family Distribution of the frequency model. Relativities need a
#'   log link, so it must be a family whose own link is log: `"poisson"`
#'   (claim counts, the usual choice), `"gamma"`, `"tweedie"` or
#'   `"inverse_gaussian"`. `"gaussian"` and `"binomial"` raise an error
#'   here; fit those with [sc_glm()] directly.
#' @param offset Column holding the exposure of each row; it enters the
#'   frequency model as `log(offset)`.
#' @param severity Column holding the claim amount. Given, a gamma severity
#'   model is fitted and the result gains `severity` and `pure_premium`
#'   columns. `NULL`: frequency only.
#' @param by Column or columns for the frequency x severity summary kept in
#'   the `summary` attribute (see [sc_freq_sev()]). The summary is made when
#'   `by` or `severity` is given.
#' @return A `scelo_table` with one row per level of each rating factor
#'   (base levels marked `(base)`, numeric terms as `per unit`): `factor`,
#'   `level`, `frequency` (the frequency relativity) and, with `severity`,
#'   `severity` (its relativity) and `pure_premium` (their product). The
#'   basis gives the base rates. The attributes `frequency` and `severity`
#'   hold the fitted models (`scelo_glm`; the second is `NULL` without
#'   `severity`) and `summary` the frequency x severity table or `NULL`.
#' @examples
#' claims <- sc_sample("claims")
#' claims$n <- as.integer(claims$paid > 20000)
#' p <- sc_price(claims, "n ~ C(line)")
#' p$frequency
#' @export
sc_price <- function(data, formula, family = "poisson", offset = NULL, severity = NULL, by = NULL) {
  df <- .sc_frame(data)
  formula <- .sc_formula_string(formula)
  .sc_tool("sc_price", Filter(Negate(is.null), list(formula = formula, family = family, offset = offset, severity = severity, by = by)), df, {
    freq <- sc_glm(df, formula, family, offset = offset)
    rel <- sc_relativities(freq)
    out <- sc_df(rel)
    names(out)[names(out) == "relativity"] <- "frequency"
    sev_model <- NULL
    basis <- sprintf("frequency %s base %.4g", family, attr(rel, "base_rate"))
    if (!is.null(severity)) {
      rhs <- sub("^[^~]*~", "", formula)
      amount <- suppressWarnings(as.numeric(df[[severity]]))
      sev_model <- sc_glm(df[!is.na(amount) & amount > 0, , drop = FALSE], paste0(severity, " ~", rhs), "gamma")
      srel <- sc_relativities(sev_model)
      sd <- sc_df(srel)
      out$severity <- sd$relativity[match(paste(out$factor, out$level, sep = "\r"), paste(sd$factor, sd$level, sep = "\r"))]
      out$pure_premium <- out$frequency * out$severity
      basis <- paste0(basis, sprintf(" · severity gamma base %.4g", attr(srel, "base_rate")))
    }
    out$estimate <- NULL
    t <- sc_table(out, title = sprintf("Pricing relativities · %s", formula), basis = basis, stage = "hard",
                  notes = "Relativities multiply: rate = base × Π relativity(level). Base levels are the most frequent level of each factor.")
    attr(t, "frequency") <- freq
    attr(t, "severity") <- sev_model
    attr(t, "summary") <- if (!is.null(by) || !is.null(severity)) sc_freq_sev(df, by, count = trimws(sub("~.*$", "", formula)), amount = severity, exposure = offset) else NULL
    t
  })
}

#' Load, profile and describe in one go
#'
#' Takes a first look at a file or a data frame in one call: what each
#' column holds, and what cleaning it needs.
#'
#' It runs [sc_profile()] (one row per column: type, missing values,
#' distinct values, summary figures), [sc_describe()] (the descriptive
#' statistics of the numeric columns) and [sc_suggest()] (the cleaning steps
#' the data asks for) and returns the profile with the other two attached.
#' Nothing is changed in the data.
#' @param data A data frame, or a file to load (anything [sc_load()] reads).
#' @return A `scelo_table`, the profile, with one row per column. Its notes
#'   say how many cleaning steps are proposed and how many of them are safe,
#'   and name the numeric column with the widest relative spread
#'   (coefficient of variation, CV). The attribute `plan` holds the cleaning
#'   plan from [sc_suggest()] and `describe` the descriptive statistics
#'   (`NULL` when the frame has nothing to describe).
#' @examples
#' q <- sc_quick(sc_sample("dirty"))
#' nrow(attr(q, "plan"))
#' @export
sc_quick <- function(data) {
  df <- .sc_frame(data)
  p <- sc_profile(df)
  d <- tryCatch(sc_describe(df), error = function(e) NULL)
  plan <- sc_suggest(df)
  p <- sc_note(p, sprintf("Cleaning plan: %d op(s) (%d safe); see attr(, \"plan\").", nrow(plan), if (nrow(plan)) sum(plan$safe, na.rm = TRUE) else 0L))
  if (!is.null(d) && nrow(d) && any(!is.na(d$cv))) p <- sc_note(p, sprintf("Widest relative spread: `%s` (CV %.2f).", d$column[1], d$cv[1]))
  attr(p, "plan") <- plan
  attr(p, "describe") <- d
  p
}

#' The one-screen cheat-sheet
#'
#' `sc_cheatsheet()` prints the one-screen map of the library: the main
#' functions of each stage (soft data, tools, hard data, charts) with a
#' typical call. `SC_CHEATSHEET` is the same text as a string.
#' @format `SC_CHEATSHEET`: a single string; `sc_cheatsheet()` prints it.
#' @return `sc_cheatsheet()` prints the text and returns it invisibly.
#' @examples
#' sc_cheatsheet()
#' @export
SC_CHEATSHEET <- paste(c(
  "scelo · soft data → tools → hard data                 library(scelo)",
  "──────────────────────────────────────────────────────────────────────────",
  "SOFT    df <- sc_load(\"x.csv\")      sc_profile(df)   sc_describe(df)   sc_tab(df, \"line\")",
  "        sc_suggest(df)              sc_clean(df)     sc_clean(df, \"all\")  sc_combine(a, b)",
  "TOOLS   life      sc_life_table()  sc_commutation(i = .04)  sc_factors(i = .04, n = 10)  sc_premium()",
  "                  sc_ae(df)  sc_ae_test(a, e)  sc_graduate(qx)  sc_lee_carter(df)  sc_kaplan_meier(df)  sc_basicterm(mp)",
  "                  sc_scr_life(mp)  sc_csm(mp, ra = .05)  sc_lifelib_run(\"basiclife\", \"BasicTerm_ME\", mp)",
  "                  sc_epv(cf, x, i = .04)  sc_mx_to_qx(m)  sc_exposure(df, \"start\", \"end\")",
  "        reserving sc_triangle(df)  sc_chain_ladder(tri)  sc_mack(tri)  sc_bf(tri)  sc_bootstrap(tri)",
  "                  sc_reserve(\"claims.csv\")",
  "        finance   sc_discount_curve(.04)  sc_smith_wilson(t, r)  sc_pv(cf, .05)  sc_irr(cf)  sc_annuity_certain(10, .05)",
  "                  sc_nominal(i, 12)  sc_force(i)  sc_duration(cf, i)  sc_bond_price(100, .05, 10, .06)",
  "        risk      sc_var(x)  sc_tvar(x)  sc_aggregate_loss(\"poisson\", \"lognormal\", lam = 5, mu = 8, sigma = 1)",
  "                  sc_fit(x)  sc_credibility(df, \"group\", \"lr\")  sc_aggregate_scr(list(...))  sc_risk_margin(scr, .04)",
  "        pricing   sc_glm(df, \"claims ~ C(region)+age\", \"poisson\", offset = \"exposure\")  sc_relativities(m)",
  "                  sc_freq_sev(df, \"region\")  sc_loss_ratio(df, \"line\")  sc_lift(y, pred)",
  "        fairness  sc_fairness(df, \"y\", \"score\", \"group\")  sc_fairness_audit(df, \"score\", \"prot\", \"age\")",
  "        climate   sc_ensemble(df, \"t2m\")  sc_return_period(x)  sc_parametric_trigger(x)",
  "        forecast  sc_wmtr(\"pension scheme, weakening covenant\")  sc_sensitivity(...)",
  "        swarm     sc_council(\"…\")  sc_society(\"…\")  sc_augment(df, \"…\")   (Scelo IDE must be open: it runs the swarm)",
  "HARD    sc_hard(t)  sc_report(t1, t2, to = \"pack.html\")  sc_export(t, \"out.csv\")  sc_audit()  sc_verify(t)",
  "CHARTS  sc_plot_rates(df, \"country\", \"lapsed\")  sc_plot_relativities(glm)  sc_plot_projection(bt)  sc_plot_scr(s)  sc_plot_csm(c)",
  "        sc_plot_bars(x)  sc_plot_lines(df, \"x\", c(\"a\", \"b\"))  sc_plot_triangle(tri)   (base graphics)",
  "        sc_experience(\"deaths.csv\")  sc_price(df, \"claims ~ C(region)\")  sc_quick(\"file\")   ← whole workflows, one call",
  ""
), collapse = "\n")

#' @rdname SC_CHEATSHEET
#' @export
sc_cheatsheet <- function() {
  cat(SC_CHEATSHEET)
  invisible(SC_CHEATSHEET)
}
