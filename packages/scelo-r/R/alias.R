# Column inference: the reason sc_triangle(df) needs no arguments.
#
# Every tools function accepts explicit column names, but when you leave
# them out it looks the columns up here: case- and punctuation-insensitive
# matches against the alias lists Scelo IDE uses for its own table
# suggestions, so accident_year / AY / Origin Year all resolve to origin.

.sc_lc <- function(s) gsub("[^a-z0-9]", "", tolower(as.character(s)))

#' Column aliases Scelo recognises
#'
#' The column names Scelo recognises for each role when a function is left
#' to find its columns by itself: one entry per role, each a vector of the
#' spellings accepted, preferred name first. Names are compared without
#' regard to letter case, spaces or punctuation, so `"Accident Year"`
#' matches `accident_year`. The roles: `age`, `qx` (mortality rate), `mx`
#' (central death rate), `lx` (survivors), `deaths`, `exposure`, `expected`,
#' `actual`, `origin`, `development`, `payment` (calendar year), `value`
#' (claim amount), `premium`, `count`, `tenor`, `rate`, `sex`,
#' `policy_term`, `sum_assured`, `year`, `date`, `duration`, `event`,
#' `group`. [sc_infer()] says what each one means.
#' @format A named list of character vectors.
#' @examples
#' SC_COLUMN_ALIASES$origin
#' @export
SC_COLUMN_ALIASES <- list(
  age = c("age", "age_at_entry", "ageatentry", "issue_age", "attained_age", "x", "age_x", "age_band", "ageband", "age_last", "age_nearest", "entry_age", "age_years"),
  qx = c("qx", "q_x", "mortality", "mortality_rate", "death_rate", "q", "prob_death", "rate", "qx_ult"),
  mx = c("mx", "m_x", "central_rate", "hazard", "mu", "mu_x", "force_of_mortality"),
  lx = c("lx", "l_x", "lives", "survivors", "l"),
  deaths = c("deaths", "death", "d", "dx", "actual_deaths", "claims_count", "n_deaths", "died", "events", "actual"),
  exposure = c("exposure", "exposures", "exposed", "exposed_to_risk", "etr", "lives_exposed", "person_years", "policy_years", "central_exposure", "initial_exposure", "expo", "e", "ex", "time_at_risk"),
  expected = c("expected", "expected_deaths", "exp_deaths", "e_deaths", "expected_claims"),
  origin = c("origin", "origin_year", "accident_year", "accidentyear", "ay", "uw_year", "underwriting_year", "occurrence_year", "loss_year", "year_of_origin", "cohort", "origin_period", "accident_period", "acc_year", "accyear", "uwy", "policy_year"),
  development = c("development", "dev", "development_period", "dev_period", "development_year", "dev_year", "lag", "delay", "age_months", "development_lag", "dev_lag", "period", "devyear", "development_months"),
  payment = c("payment_year", "calendar_year", "paid_year", "settlement_year", "transaction_year", "report_year", "valuation_year", "cal_year", "calendar_period", "payment_period", "cy"),
  value = c("paid", "incurred", "paid_amount", "incurred_amount", "claims", "claim_amount", "amount", "loss", "losses", "payments", "value", "cumulative", "reported", "paid_claims", "incurred_claims", "claim", "cost", "severity"),
  premium = c("premium_pp", "premium", "annual_premium", "monthly_premium", "prem", "earned_premium", "written_premium", "gwp", "gep", "premiums", "ep"),
  tenor = c("tenor", "maturity", "term", "years", "year", "t", "maturity_years", "tenor_years"),
  rate = c("rate", "zero_rate", "spot", "spot_rate", "yield", "zero", "swap_rate", "par_rate", "interest_rate", "zero_coupon", "spot_yield", "r"),
  sex = c("sex", "gender", "male_female", "m_f"),
  policy_term = c("policy_term", "policyterm", "term", "term_years", "policy_term_years", "duration_years"),
  sum_assured = c("sum_assured", "sumassured", "sa", "face_amount", "face", "benefit", "sum_insured", "si", "coverage"),
  count = c("count", "policy_count", "policycount", "n", "number", "claim_count", "frequency", "num_claims", "nclaims", "claims_count", "policies"),
  year = c("year", "calendar_year", "cal_year", "period", "yr"),
  date = c("date", "as_at", "valuation_date", "effective_date", "start_date", "issue_date"),
  duration = c("duration", "time", "t", "survival_time", "policy_duration", "tenure"),
  event = c("event", "status", "died", "death", "claimed", "lapsed"),
  group = c("group", "segment", "class", "cohort", "risk_class", "region", "band"),
  actual = c("actual", "observed", "actual_claims", "actual_deaths", "deaths", "claims")
)

#' Find a column by alias
#'
#' Finds the column that goes by one of several possible names, ignoring
#' letter case, spaces and punctuation. Names are compared after
#' lower-casing and dropping everything that is not a letter or a digit, so
#' `"Accident Year"`, `"accident_year"` and `"AccidentYear"` are the same
#' name. The aliases are tried in order and the first one that matches a
#' column wins.
#' @param columns The column names to search, for example `names(df)`.
#' @param aliases The spellings to look for, most preferred first, for
#'   example `SC_COLUMN_ALIASES$origin`.
#' @return The matching column name exactly as it is written in `columns`;
#'   `NULL` when nothing matches.
#' @examples
#' sc_find_column(c("Accident Year", "Paid"), SC_COLUMN_ALIASES$origin)
#' @export
sc_find_column <- function(columns, aliases) {
  keys <- .sc_lc(columns)
  for (a in aliases) {
    hit <- match(.sc_lc(a), keys)
    if (!is.na(hit)) return(columns[hit])
  }
  NULL
}

#' Resolve a column for a role
#'
#' Works out which column of a data frame plays a given role (the age, the
#' origin year, the claim amount, and so on), from its name. This is what
#' lets `sc_triangle(df)` and the other tools run without column arguments.
#' A column name you pass explicitly always wins; otherwise the frame's
#' columns are matched against the spellings Scelo knows for the role
#' (`SC_COLUMN_ALIASES[[role]]`), ignoring letter case, spaces and
#' punctuation.
#' @param df A data frame.
#' @param role What the column is for. One of the names of
#'   [SC_COLUMN_ALIASES]:
#'   * `"age"`: age (`age`, `age_at_entry`, `x`, ...).
#'   * `"qx"`: mortality rate, the probability of death within a year
#'     (`qx`, `mortality_rate`, ...).
#'   * `"mx"`: central death rate or force of mortality (`mx`, `hazard`,
#'     `mu`, ...).
#'   * `"lx"`: number of survivors in a life table (`lx`, `lives`, ...).
#'   * `"deaths"`: actual deaths or event counts (`deaths`, `dx`, `died`,
#'     ...).
#'   * `"exposure"`: exposed to risk (`exposure`, `etr`, `person_years`,
#'     ...).
#'   * `"expected"`: expected deaths or claims (`expected`, ...).
#'   * `"actual"`: actual counts in an actual-versus-expected comparison
#'     (`actual`, `observed`, ...).
#'   * `"origin"`: origin period of a claims triangle (`origin_year`,
#'     `accident_year`, `ay`, `uw_year`, ...).
#'   * `"development"`: development period (`dev`, `dev_period`, `lag`,
#'     ...).
#'   * `"payment"`: calendar or payment year (`payment_year`,
#'     `calendar_year`, `cy`, ...).
#'   * `"value"`: claim amount (`paid`, `incurred`, `amount`, `loss`, ...).
#'   * `"premium"`: premium (`premium`, `premium_pp`, `earned_premium`,
#'     `gwp`, ...).
#'   * `"count"`: number of policies or claims (`count`, `policy_count`,
#'     `claim_count`, ...).
#'   * `"tenor"`: term to maturity of a rate (`tenor`, `maturity`, `term`,
#'     ...).
#'   * `"rate"`: interest rate (`rate`, `zero_rate`, `spot`, `yield`, ...).
#'   * `"sex"`: sex (`sex`, `gender`, ...).
#'   * `"policy_term"`: policy term in years (`policy_term`, ...).
#'   * `"sum_assured"`: sum assured (`sum_assured`, `sa`, `face_amount`,
#'     ...).
#'   * `"year"`: calendar year (`year`, `calendar_year`, ...).
#'   * `"date"`: a date (`date`, `valuation_date`, ...).
#'   * `"duration"`: time to event in a survival study (`duration`, `time`,
#'     `tenure`, ...).
#'   * `"event"`: event indicator in a survival study (`event`, `status`,
#'     `lapsed`, ...).
#'   * `"group"`: grouping variable (`group`, `segment`, `class`, ...).
#' @param explicit A column name given by the caller. When present it is
#'   checked to be a column of `df` and returned; nothing is inferred.
#'   `NULL` (the default) infers the column.
#' @param required What to do when no column matches: `TRUE` (the default)
#'   stops with an error naming the role, the spellings tried and the
#'   columns available; `FALSE` returns `NULL`.
#' @param exclude Columns that must not be chosen, usually those already
#'   taken for another role, so one column is not used twice.
#' @return The column name; `NULL` only when nothing matches and `required`
#'   is `FALSE`.
#' @examples
#' sc_infer(data.frame(`Accident Year` = 2020, Paid = 1, check.names = FALSE), "origin")
#' @export
sc_infer <- function(df, role, explicit = NULL, required = TRUE, exclude = character()) {
  if (!is.null(explicit)) {
    if (!explicit %in% names(df)) stop(sprintf('column "%s" is not in the data (have: %s)', explicit, paste(names(df), collapse = ", ")), call. = FALSE)
    return(explicit)
  }
  aliases <- SC_COLUMN_ALIASES[[role]]
  if (is.null(aliases)) stop(sprintf("unknown column role '%s'", role), call. = FALSE)
  hit <- sc_find_column(setdiff(names(df), exclude), aliases)
  if (is.null(hit) && required) {
    stop(sprintf("could not infer the %s column: pass %s = <name>. Tried %s...; columns: %s", role, role,
                 paste(utils::head(aliases, 6), collapse = ", "), paste(names(df), collapse = ", ")), call. = FALSE)
  }
  hit
}

.sc_numeric_columns <- function(df) names(df)[vapply(df, function(c) is.numeric(c) && !is.logical(c), logical(1))]
