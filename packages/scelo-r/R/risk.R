# Risk: tail measures, aggregate loss, distribution fitting, credibility,
# capital aggregation.
#
# A pricing or capital number is only as good as the distribution behind it,
# so these functions keep the model explicit: sc_aggregate_loss() builds
# S = X1 + ... + XN on a lattice by Panjer recursion or FFT (or by Monte
# Carlo) from a named frequency and severity, sc_fit() ranks maximum-
# likelihood fits of the usual severity families with a KS distance next to
# the AIC, sc_credibility() is Buhlmann-Straub with its EPV / VHM / K in the
# basis line, and sc_aggregate_scr() is the Solvency-II-style square-root
# aggregation with the standard-formula life matrix as default. Everything
# follows packages/scelo-py/src/scelo/risk.py so a VaR printed here is the
# VaR the Python package prints for the same inputs; base R's d/p/r functions
# replace the numpy fallbacks.

.SC_FREQ_KEYS <- c("lam", "r", "beta", "m", "q")
.SC_SEV_KEYS <- c("mu", "sigma", "alpha", "theta", "shape", "scale", "rate")

.sc_split_params <- function(params) {
  list(freq = params[intersect(names(params), .SC_FREQ_KEYS)], sev = params[intersect(names(params), .SC_SEV_KEYS)])
}

.sc_is_negbin <- function(d) d %in% c("negbin", "nbinom", "negative-binomial")

.sc_fmt_g <- function(v) if (is.infinite(v)) if (v > 0) "inf" else "-inf" else sprintf("%g", v)

.sc_fmt_comma <- function(v, digits = 2) formatC(v, format = "f", digits = digits, big.mark = ",")

# ── tail measures ──────────────────────────────────────────────────────────

#' Value at risk and tail value at risk of a loss sample
#'
#' `sc_var()` computes the value at risk (VaR) of a sample of losses: the
#' loss that is exceeded only with probability 1 − p. It is the p-quantile of
#' the sample, with linear interpolation between order statistics (quantile
#' type 7, the R default). `sc_tvar()` computes the tail value at risk (TVaR,
#' also called expected shortfall): the average loss in the worst 1 − p of
#' cases, the mean of the sample values at or above the VaR, so it is never
#' below the VaR and, unlike the VaR, it looks at how bad the tail is.
#' `sc_es()` is another name for `sc_tvar()`. Missing values are dropped.
#'
#' @param x The losses: simulated totals, a history, or any sample (larger =
#'   worse).
#' @param p Probability level between 0 and 1 (may be a vector). The default
#'   0.995 is the 1-in-200-year level Solvency II uses.
#' @return A number: the VaR or TVaR at level `p` (a vector, one per level,
#'   when `p` is one).
#' @examples
#' x <- sc_simulate_losses("poisson", "lognormal", lam = 5, mu = 8, sigma = 1, n_sims = 2000)
#' sc_var(x, 0.99)
#' sc_tvar(x, 0.99)
#' @export
sc_var <- function(x, p = 0.995) {
  arr <- as.numeric(x)
  arr <- arr[!is.na(arr)]
  unname(stats::quantile(arr, p, type = 7, names = FALSE))
}

#' @rdname sc_var
#' @export
sc_tvar <- function(x, p = 0.995) {
  arr <- as.numeric(x)
  arr <- arr[!is.na(arr)]
  vapply(p, function(pp) {
    q <- stats::quantile(arr, pp, type = 7, names = FALSE)
    tail <- arr[arr >= q]
    if (length(tail)) mean(tail) else q
  }, numeric(1))
}

#' @rdname sc_var
#' @export
sc_es <- sc_tvar

# ── aggregate loss ────────────────────────────────────────────────────────

# Frequency pmf on 0..n_max for poisson / negbin / binomial.
.sc_freq_pmf <- function(dist, n_max, params) {
  k <- 0:n_max
  dist <- tolower(dist)
  if (dist == "poisson") return(stats::dpois(k, as.numeric(params$lam)))
  if (.sc_is_negbin(dist)) return(stats::dnbinom(k, size = as.numeric(params$r), prob = 1 / (1 + as.numeric(params$beta))))
  if (dist == "binomial") return(stats::dbinom(k, as.integer(params$m), as.numeric(params$q)))
  stop("frequency must be poisson, negbin or binomial", call. = FALSE)
}

# CDF of a named severity distribution (Loss Models parameterisation) as a function of x.
.sc_cdf <- function(name, kw) {
  name <- tolower(name)
  if (name == "lognormal") {
    mu <- as.numeric(kw$mu); s <- as.numeric(kw$sigma)
    return(function(x) ifelse(x > 0, stats::plnorm(pmax(x, 1e-300), mu, s), 0))
  }
  if (name == "exponential") {
    th <- if (!is.null(kw$theta)) as.numeric(kw$theta) else 1 / (if (!is.null(kw$rate)) as.numeric(kw$rate) else 1)
    return(function(x) ifelse(x > 0, 1 - exp(-x / th), 0))
  }
  if (name == "gamma") {
    a <- as.numeric(kw$alpha); th <- as.numeric(kw$theta)
    return(function(x) ifelse(x > 0, stats::pgamma(pmax(x, 0), shape = a, scale = th), 0))
  }
  if (name == "pareto") {
    a <- as.numeric(kw$alpha); th <- as.numeric(kw$theta)
    return(function(x) ifelse(x > 0, 1 - (th / (th + pmax(x, 0)))^a, 0))
  }
  if (name == "weibull") {
    k <- as.numeric(kw$shape); lam <- as.numeric(kw$scale)
    return(function(x) ifelse(x > 0, 1 - exp(-(pmax(x, 0) / lam)^k), 0))
  }
  stop("severity must be lognormal, exponential, gamma, pareto or weibull", call. = FALSE)
}

# Severity pmf on the lattice 0, h, 2h, ... (rounding method) from a named distribution or an empirical sample.
.sc_discretise <- function(sev, h, n, kw) {
  x <- (0:(n - 1)) * h
  if (is.character(sev)) {
    cdf <- .sc_cdf(sev, kw)
    up <- cdf(x + h / 2)
    lo <- c(0, up[-n])
    f <- up - lo
    f[n] <- f[n] + max(0, 1 - up[n])
    return(f)
  }
  arr <- as.numeric(sev)
  idx <- pmin(pmax(round(arr / h), 0), n - 1)
  tabulate(idx + 1, nbins = n) / length(arr)
}

#' Panjer recursion
#'
#' Computes the probability distribution of total claims by the Panjer
#' recursion, from a claim-count distribution and a claim-size distribution
#' already placed on an equally spaced grid. The total is
#' S = X1 + ... + XN, with N the number of claims and X the size of one
#' claim. The recursion is exact for a claim size that takes only the values
#' 0, h, 2h, ... and a claim count that is Poisson, negative binomial or
#' binomial (the (a, b, 0) class). [sc_aggregate_loss()] builds the grid for
#' you and reports the risk measures; use `sc_panjer()` when you want the
#' whole distribution.
#'
#' @param frequency Name of the claim-count distribution: `"poisson"`,
#'   `"negbin"` (also `"nbinom"` or `"negative-binomial"`) or `"binomial"`.
#' @param severity The claim-size probabilities on the grid: element j + 1 is
#'   P(X = j·h). They should sum to 1. The result is on the same grid.
#' @param ... The claim-count parameters by name: `lam` (Poisson mean); `r`
#'   and `beta` (negative binomial, mean r·beta); `m` and `q` (binomial: m
#'   risks, claim probability q).
#' @return The probabilities of the total, same length as `severity`: element
#'   s + 1 is P(S = s·h). Probability beyond the end of the grid is left out,
#'   so a sum well below 1 means the grid is too short.
#' @examples
#' f <- c(0, 0.5, 0.3, 0.2, rep(0, 60))
#' g <- sc_panjer("poisson", f, lam = 2)
#' sum(g)                          # total mass
#' sum((seq_along(g) - 1) * g)     # mean on the lattice = 2 * E[X]
#' @export
sc_panjer <- function(frequency, severity, ...) {
  if (!is.character(frequency)) stop("pass a frequency name (poisson / negbin / binomial) with its parameters", call. = FALSE)
  fk <- list(...)
  f <- as.numeric(severity)
  n <- length(f)
  dist <- tolower(frequency)
  if (dist == "poisson") {
    lam <- as.numeric(fk$lam)
    a <- 0; b <- lam
    p0 <- exp(-lam * (1 - f[1]))
  } else if (.sc_is_negbin(dist)) {
    r <- as.numeric(fk$r); beta <- as.numeric(fk$beta)
    a <- beta / (1 + beta); b <- (r - 1) * beta / (1 + beta)
    p0 <- (1 + beta * (1 - f[1]))^-r
  } else if (dist == "binomial") {
    m <- as.integer(fk$m); q <- as.numeric(fk$q)
    a <- -q / (1 - q); b <- (m + 1) * q / (1 - q)
    p0 <- (1 + q * (f[1] - 1))^m
  } else {
    stop("Panjer frequency must be poisson, negbin or binomial", call. = FALSE)
  }
  g <- numeric(n)
  g[1] <- p0
  den <- 1 - a * f[1]
  af <- a * f
  bf <- b * f
  for (s in seq_len(n - 1)) {
    j <- seq_len(s)
    g[s + 1] <- sum((af[j + 1] + bf[j + 1] * j / s) * g[s - j + 1]) / den
  }
  g
}

.sc_mean_freq <- function(dist, kw) {
  d <- tolower(dist)
  if (d == "poisson") return(as.numeric(kw$lam))
  if (.sc_is_negbin(d)) return(as.numeric(kw$r) * as.numeric(kw$beta))
  as.numeric(kw$m) * as.numeric(kw$q)
}

.sc_mean_sev <- function(sev, kw) {
  if (!is.character(sev)) return(mean(as.numeric(sev)))
  s <- tolower(sev)
  if (s == "lognormal") return(exp(as.numeric(kw$mu) + as.numeric(kw$sigma)^2 / 2))
  if (s == "exponential") return(if (!is.null(kw$theta)) as.numeric(kw$theta) else 1 / (if (!is.null(kw$rate)) as.numeric(kw$rate) else 1))
  if (s == "gamma") return(as.numeric(kw$alpha) * as.numeric(kw$theta))
  if (s == "pareto") return(if (as.numeric(kw$alpha) > 1) as.numeric(kw$theta) / (as.numeric(kw$alpha) - 1) else Inf)
  if (s == "weibull") return(as.numeric(kw$scale) * gamma(1 + 1 / as.numeric(kw$shape)))
  stop("severity must be lognormal, exponential, gamma, pareto or weibull", call. = FALSE)
}

.sc_sample_freq <- function(dist, kw, n) {
  d <- tolower(dist)
  if (d == "poisson") return(stats::rpois(n, as.numeric(kw$lam)))
  if (.sc_is_negbin(d)) return(stats::rnbinom(n, size = as.numeric(kw$r), prob = 1 / (1 + as.numeric(kw$beta))))
  stats::rbinom(n, as.integer(kw$m), as.numeric(kw$q))
}

.sc_sample_sev <- function(sev, kw, n) {
  if (!is.character(sev)) return(sample(as.numeric(sev), n, replace = TRUE))
  s <- tolower(sev)
  if (s == "lognormal") return(stats::rlnorm(n, as.numeric(kw$mu), as.numeric(kw$sigma)))
  if (s == "exponential") return(stats::rexp(n, 1 / (if (!is.null(kw$theta)) as.numeric(kw$theta) else 1 / (if (!is.null(kw$rate)) as.numeric(kw$rate) else 1))))
  if (s == "gamma") return(stats::rgamma(n, shape = as.numeric(kw$alpha), scale = as.numeric(kw$theta)))
  if (s == "pareto") return(as.numeric(kw$theta) * ((1 - stats::runif(n))^(-1 / as.numeric(kw$alpha)) - 1))
  if (s == "weibull") return(stats::rweibull(n, shape = as.numeric(kw$shape), scale = as.numeric(kw$scale)))
  stop("severity must be lognormal, exponential, gamma, pareto or weibull", call. = FALSE)
}

# Aggregate the severities X into per-simulation totals given the counts N (sum(N) == length(X)).
.sc_aggregate_sims <- function(N, X, n_sims) {
  S <- numeric(n_sims)
  if (length(X)) {
    agg <- rowsum(X, rep(seq_len(n_sims), N))
    S[as.integer(rownames(agg))] <- agg[, 1]
  }
  S
}

#' Aggregate loss distribution
#'
#' Computes the compound (aggregate) loss distribution for a named
#' claim-count distribution and a named claim-size distribution, and reports
#' its mean, standard deviation and tail measures. The total loss is
#' S = X1 + ... + XN: N claims in the period (the frequency), each of size X
#' (the severity), all independent. The table gives, at each probability
#' level, the value at risk (VaR, the quantile of S) and the tail value at
#' risk (TVaR, the mean of S at or above the VaR). The mean, standard
#' deviation (sd) and coefficient of variation (CV) are in the notes.
#'
#' @param frequency The claim-count (frequency) distribution, by name, with
#'   its parameters passed by name: `"poisson"` (`lam`, the mean number of
#'   claims); `"negbin"`, also `"nbinom"` or `"negative-binomial"` (`r` and
#'   `beta`, with mean r·beta and variance r·beta·(1+beta)); or `"binomial"`
#'   (`m` risks, each claiming with probability `q`).
#' @param severity The claim-size (severity) distribution, by name, with its
#'   parameters passed by name (Loss Models notation): `"lognormal"` (`mu`
#'   and `sigma`, the mean and standard deviation of ln X); `"gamma"` (shape
#'   `alpha` and scale `theta`, mean alpha·theta); `"pareto"` (shape `alpha`
#'   and scale `theta`: the Pareto type II or Lomax,
#'   F(x) = 1 − (theta / (theta + x))^alpha, with mean theta / (alpha − 1));
#'   `"exponential"` (mean `theta`, or `rate` = 1 / theta); or `"weibull"`
#'   (`shape` and `scale`). A numeric vector of observed claim amounts may be
#'   given instead of a name: the empirical distribution of that sample is
#'   used.
#' @param method How the distribution of S is computed: `"panjer"` (the
#'   default), the Panjer recursion, exact once the severity is placed on a
#'   grid (lattice) of step `h`; `"fft"`, the fast Fourier transform on the
#'   same grid; or `"mc"`, Monte Carlo with `n_sims` simulated periods. Any
#'   other value is refused.
#' @param h Grid step, in the units of the claim amounts (`"panjer"` and
#'   `"fft"`). Left `NULL`, it is set so that the `n` grid points span 20
#'   times the mean total loss.
#' @param n Number of grid points (`"panjer"` and `"fft"`). The grid runs
#'   from 0 to (n − 1)·h.
#' @param n_sims Number of simulated periods (`"mc"` only).
#' @param seed Seed for R's random number generator (`"mc"` only), set with
#'   `set.seed()` so the same call gives the same figures; `NULL` leaves the
#'   generator alone.
#' @param quantiles Probability levels for the rows of the table.
#' @param ... The parameters of the two distributions, by name: `lam`, `r`,
#'   `beta`, `m`, `q` for the frequency; `mu`, `sigma`, `alpha`, `theta`,
#'   `shape`, `scale`, `rate` for the severity. They come before the options
#'   so that `q = ` and `m = ` can never be mistaken for `quantiles` or
#'   `method`: give the options by full name.
#' @return A `scelo_table` with one row per level and columns `p` (the
#'   probability level), `VaR` and `TVaR`. The note gives the mean, sd and CV
#'   of S, also kept in the attributes `mean` and `sd`. The basis line names
#'   the method and the grid; it says `WARNING lattice too short` when less
#'   than 99.9 % of the probability fits on the grid: raise `n` or `h`.
#' @examples
#' a <- sc_aggregate_loss("poisson", "lognormal", lam = 5, mu = 8, sigma = 1, h = 100, n = 1024)
#' a
#' attr(a, "mean")
#' @export
sc_aggregate_loss <- function(frequency = "poisson", severity = "lognormal", ..., method = "panjer", h = NULL, n = 4096L, n_sims = 100000L, seed = 42L,
                              quantiles = c(0.5, 0.75, 0.9, 0.95, 0.99, 0.995)) {
  params <- list(...)
  if (length(params) && (is.null(names(params)) || any(!nzchar(names(params))))) stop("frequency and severity parameters must be named (lam = , mu = , sigma = , ...)", call. = FALSE)
  .sc_tool("sc_aggregate_loss", c(list(frequency = frequency, severity = severity, method = method, h = h, n = n), params), NULL, {
    sp <- .sc_split_params(params)
    fk <- sp$freq
    sk <- sp$sev
    n <- as.integer(n)
    method <- tolower(as.character(method)[1])
    if (!method %in% c("fft", "panjer", "mc")) stop(sprintf("method must be 'fft', 'panjer' or 'mc', not '%s'", method), call. = FALSE)
    if (method == "mc") {
      if (!is.null(seed)) set.seed(seed)
      N <- .sc_sample_freq(frequency, fk, n_sims)
      X <- .sc_sample_sev(severity, sk, sum(N))
      S <- .sc_aggregate_sims(N, X, n_sims)
      mean <- mean(S)
      sd <- stats::sd(S)
      qs <- stats::quantile(S, quantiles, type = 7, names = FALSE)
      tv <- vapply(qs, function(q) if (any(S >= q)) mean(S[S >= q]) else q, numeric(1))
      basis <- sprintf("Monte Carlo · %s simulations", format(n_sims, big.mark = ",", scientific = FALSE))
    } else {
      if (is.null(h)) {
        mean_sev <- .sc_mean_sev(severity, sk)
        mean_n <- .sc_mean_freq(frequency, fk)
        h <- max(mean_sev * mean_n * 20 / n, 1e-9)
      }
      f <- .sc_discretise(severity, h, n, sk)
      if (method == "panjer") {
        g <- do.call(sc_panjer, c(list(frequency, f), fk))
      } else {
        pn <- .sc_freq_pmf(frequency, n, fk)
        phi <- stats::fft(f)
        pgf <- complex(n)
        for (p_ in rev(pn)) pgf <- pgf * phi + p_   # P_N(z) = sum p_n z^n at z = phi (Horner)
        g <- Re(stats::fft(pgf, inverse = TRUE)) / n
        g <- pmax(g, 0)
        g <- g / sum(g)
      }
      x <- (0:(n - 1)) * h
      mean <- sum(x * g)
      sd <- sqrt(max(sum(x * x * g) - mean^2, 0))
      cdf <- cumsum(g)
      qs <- vapply(quantiles, function(q) { i <- match(TRUE, cdf >= q); x[if (is.na(i)) n else i] }, numeric(1))
      tv <- vapply(qs, function(q) { m <- x >= q; if (sum(g[m]) > 0) sum(x[m] * g[m]) / sum(g[m]) else q }, numeric(1))
      basis <- sprintf("%s · lattice h = %s × %d", method, .sc_fmt_g(h), n)
      if (cdf[n] < 0.999) basis <- paste0(basis, " · WARNING lattice too short")
    }
    out <- data.frame(p = quantiles, VaR = qs, TVaR = tv)
    fk_txt <- paste(sprintf("%s=%s", names(fk), vapply(fk, function(v) .sc_fmt_g(as.numeric(v)), character(1))), collapse = ", ")
    cv <- if (mean != 0) sd / mean else NaN
    t <- sc_table(out, title = sprintf("Aggregate loss · %s(%s) × %s", frequency, fk_txt, if (is.character(severity)) severity else "empirical"),
                  basis = basis, stage = "hard", notes = sprintf("Mean %s · sd %s · CV %.3f.", .sc_fmt_comma(mean), .sc_fmt_comma(sd), cv))
    attr(t, "mean") <- mean
    attr(t, "sd") <- sd
    t
  })
}

#' Simulated aggregate annual losses
#'
#' Simulates total losses for a named claim-count distribution and a named
#' claim-size distribution: one total per simulated year. Each simulation
#' draws a number of claims N, then N claim sizes, and adds them up. Feed the
#' result to [sc_var()] and [sc_tvar()], or use [sc_aggregate_loss()] for the
#' risk measures in one call. Uses R's random number generator
#' (`set.seed(seed)`).
#'
#' @inheritParams sc_aggregate_loss
#' @param n_sims Number of simulated years.
#' @param seed Seed for R's random number generator, set with `set.seed()` so
#'   the same call gives the same losses; `NULL` leaves the generator alone.
#' @return A numeric vector of length `n_sims`: the simulated total loss of
#'   each year.
#' @examples
#' S <- sc_simulate_losses("poisson", "lognormal", lam = 5, mu = 8, sigma = 1, n_sims = 1000)
#' mean(S)
#' @export
sc_simulate_losses <- function(frequency = "poisson", severity = "lognormal", ..., n_sims = 10000L, seed = 42L) {
  if (!is.null(seed)) set.seed(seed)
  sp <- .sc_split_params(list(...))
  N <- .sc_sample_freq(frequency, sp$freq, n_sims)
  X <- .sc_sample_sev(severity, sp$sev, sum(N))
  .sc_aggregate_sims(N, X, n_sims)
}

# ── distribution fitting ──────────────────────────────────────────────────

#' Lognormal parameters from a mean and sd
#'
#' Converts the mean and standard deviation of a lognormal amount into the
#' parameters μ and σ the lognormal is written with: σ² = ln(1 + (sd / mean)²)
#' and μ = ln(mean) − σ² / 2. These are the `mu` and `sigma` that
#' [sc_aggregate_loss()] and [sc_simulate_losses()] take for a `"lognormal"`
#' severity.
#'
#' @param mean Mean of the amount itself (not of its logarithm), above 0.
#' @param sd Standard deviation of the amount itself.
#' @return `c(mu = , sigma = )`: the mean and standard deviation of ln X.
#' @examples
#' sc_lognormal_params(1000, 500)
#' @export
sc_lognormal_params <- function(mean, sd) {
  s2 <- log(1 + (sd / mean)^2)
  c(mu = log(mean) - s2 / 2, sigma = sqrt(s2))
}

.sc_mle <- function(dist, x) {
  dist <- tolower(dist)
  n <- length(x)
  lx <- log(x)
  if (dist == "lognormal") {
    mu <- mean(lx)
    s <- sqrt(mean((lx - mu)^2))
    ll <- sum(-lx - log(s * sqrt(2 * pi)) - (lx - mu)^2 / (2 * s * s))
    return(list(params = list(mu = mu, sigma = s), ll = ll))
  }
  if (dist == "exponential") {
    th <- mean(x)
    return(list(params = list(theta = th), ll = -n * log(th) - sum(x) / th))
  }
  if (dist == "pareto") {
    # Lomax (Pareto type II): theta profiled over a geometric grid around the data scale, alpha closed-form given theta
    grid <- exp(seq(log(min(x) / 10), log(max(x) * 10), length.out = 200))
    best <- NULL
    for (th in grid) {
      a <- n / sum(log1p(x / th))
      ll <- n * log(a) + n * a * log(th) - (a + 1) * sum(log(x + th))
      if (is.null(best) || ll > best$ll) best <- list(params = list(alpha = a, theta = th), ll = ll)
    }
    return(best)
  }
  if (dist == "gamma") {
    s <- log(mean(x)) - mean(lx)
    a <- (3 - s + sqrt((s - 3)^2 + 24 * s)) / (12 * s)
    for (i in 1:50) a <- a - (log(a) - digamma(a) - s) / (1 / a - trigamma(a))   # Newton on the profile likelihood
    th <- mean(x) / a
    ll <- sum((a - 1) * lx - x / th - a * log(th) - lgamma(a))
    return(list(params = list(alpha = a, theta = th), ll = ll))
  }
  if (dist == "weibull") {
    k <- 1
    for (i in 1:100) {   # Newton for the shape
      xk <- x^k
      g <- sum(xk * lx) / sum(xk) - 1 / k - mean(lx)
      gp <- (sum(xk * lx * lx) * sum(xk) - sum(xk * lx)^2) / sum(xk)^2 + 1 / k^2
      k_new <- k - g / gp
      if (abs(k_new - k) < 1e-10) {
        k <- k_new
        break
      }
      k <- max(k_new, 1e-3)
    }
    lam <- (sum(x^k) / n)^(1 / k)
    ll <- sum(log(k) - k * log(lam) + (k - 1) * lx - (x / lam)^k)
    return(list(params = list(shape = k, scale = lam), ll = ll))
  }
  stop(sprintf("unknown distribution %s", dist), call. = FALSE)
}

#' Maximum-likelihood severity fits
#'
#' Fits claim-size (severity) distributions to a sample of amounts by maximum
#' likelihood and ranks them, best fit first. Each named distribution is
#' fitted to the positive values of `x`; the table is sorted by the Akaike
#' information criterion (AIC = 2k − 2·log-likelihood, k parameters; lower is
#' better) and also shows the Kolmogorov-Smirnov (KS) distance, the largest
#' gap between the sample's and the fitted distribution function (smaller is
#' better).
#'
#' @param x The sample, for example claim amounts. Missing and non-positive
#'   values are dropped; at least 5 positive values are needed.
#' @param dists Which distributions to fit, by name (capitals ignored), with the
#'   parameters each reports (Loss Models notation): `"lognormal"` (`mu`,
#'   `sigma`: mean and standard deviation of ln X); `"gamma"` (shape `alpha`,
#'   scale `theta`); `"pareto"` (shape `alpha`, scale `theta`: Pareto type
#'   II, Lomax); `"weibull"` (`shape`, `scale`); `"exponential"` (mean
#'   `theta`). All five by default. A name that is not one of these gives a
#'   row marked `failed`.
#' @return A `scelo_table` with one row per distribution, best AIC first, and
#'   columns `distribution`, `params` (the fitted parameters as text),
#'   `loglik` (log-likelihood), `aic`, `ks` and one `p_<name>` column per
#'   parameter (`p_mu`, `p_sigma`, `p_alpha`, `p_theta`, `p_shape`,
#'   `p_scale`), `NA` where a distribution does not have that parameter.
#' @examples
#' sc_fit(rlnorm(300, 8, 1))
#' @export
sc_fit <- function(x, dists = c("lognormal", "gamma", "pareto", "weibull", "exponential")) {
  .sc_tool("sc_fit", list(x = x, dists = dists), NULL, {
    arr <- as.numeric(x)
    arr <- arr[!is.na(arr)]
    arr <- arr[arr > 0]
    n <- length(arr)
    if (n < 5) stop("need at least 5 positive observations", call. = FALSE)
    xs <- sort(arr)
    emp_hi <- (1:n) / n
    emp_lo <- (0:(n - 1)) / n
    rows <- lapply(dists, function(d) {
      fit <- tryCatch(.sc_mle(d, arr), error = function(e) e)
      if (inherits(fit, "error")) return(list(distribution = d, params = paste("failed:", conditionMessage(fit)), loglik = NA_real_, aic = NA_real_, ks = NA_real_))
      params <- fit$params
      k <- length(params)
      F <- .sc_cdf(d, params)(xs)
      ks <- max(max(abs(emp_hi - F)), max(abs(F - emp_lo)))
      row <- list(distribution = d, params = paste(sprintf("%s=%.6g", names(params), unlist(params)), collapse = ", "), loglik = fit$ll, aic = 2 * k - 2 * fit$ll, ks = ks)
      for (nm in names(params)) row[[paste0("p_", nm)]] <- params[[nm]]
      row
    })
    cols <- unique(unlist(lapply(rows, names)))
    out <- as.data.frame(lapply(cols, function(c) {
      v <- lapply(rows, function(r) if (is.null(r[[c]])) NA else r[[c]])
      if (c %in% c("distribution", "params")) vapply(v, as.character, character(1)) else vapply(v, as.numeric, numeric(1))
    }), stringsAsFactors = FALSE)
    names(out) <- cols
    out <- out[order(out$aic), , drop = FALSE]
    rownames(out) <- NULL
    sc_table(out, title = sprintf("Severity fits · n = %s", format(n, big.mark = ",")), basis = "maximum likelihood", stage = "hard", notes = c(
      "Ranked by AIC (lower is better); KS is the empirical-vs-fitted sup distance. Lognormal / exponential / pareto are closed-form MLEs; gamma and weibull are numerical."
    ))
  })
}

# ── credibility ───────────────────────────────────────────────────────────

#' Buhlmann-Straub credibility by group
#'
#' Computes Buhlmann-Straub credibility premiums by group: blends each
#' group's own average with the overall average, trusting a group more the
#' more exposure it has. Credibility premium = Z * (group mean) +
#' (1 - Z) * mu, where mu is the overall weighted mean and the credibility
#' factor is Z = w / (w + K) for a group with total weight w. K = EPV / VHM:
#' the expected process variance (EPV, the variation within groups) over the
#' variance of hypothetical means (VHM, the variation between the groups'
#' true means), both estimated from the data. `sc_buhlmann()` is another
#' name for this function.
#'
#' @param df A data frame with one row per observation, for example one per
#'   group per year.
#' @param group Name of the column that names the group (risk class, region,
#'   scheme). Left `NULL`, the first column named like `group`, `segment`,
#'   `class`, `cohort`, `risk_class`, `region` or `band` is used.
#' @param value Name of the numeric column holding the observation to be made
#'   credible: a loss ratio, a claim frequency, a cost per unit of exposure.
#'   Left `NULL`, the first numeric column that is not the group or the
#'   weight is used.
#' @param weight Name of the column holding the exposure behind each
#'   observation (premium, policy-years, lives). Left `NULL`, every row has
#'   weight 1, which is the plain Buhlmann model.
#' @return A `scelo_table` with one row per group, largest weight first: the
#'   group column, `n` (rows), `weight` (total exposure), `mean` (the group's
#'   weighted mean), `Z` (credibility factor, 0 to 1) and
#'   `credibility_premium`. The basis line gives mu, EPV, VHM and K. When the
#'   groups cannot be told apart from noise (VHM at or below 0), Z is 0 for
#'   every group and each premium is mu.
#' @examples
#' df <- data.frame(group = rep(c("A", "B", "C"), c(6, 4, 2)),
#'                  lr = c(0.7, 0.8, 0.65, 0.75, 0.7, 0.72, 0.9, 0.95, 0.85, 0.88, 0.5, 0.55))
#' sc_credibility(df)
#' @export
sc_credibility <- function(df, group = NULL, value = NULL, weight = NULL) {
  .sc_tool("sc_credibility", list(df = df, group = group, value = value, weight = weight), df, {
    g <- sc_infer(df, "group", group)
    vcol <- value
    if (is.null(vcol)) {
      cand <- setdiff(.sc_numeric_columns(df), c(g, weight))
      if (length(cand)) vcol <- cand[1]
    }
    if (is.null(vcol)) stop("pass value=<numeric column>", call. = FALSE)
    w <- if (!is.null(weight)) .sc_num_or_na(df[[weight]]) else rep(1, nrow(df))
    x <- .sc_num_or_na(df[[vcol]])
    gv <- df[[g]]
    if (is.factor(gv)) gv <- as.character(gv)
    keep <- !is.na(gv) & !is.na(x) & !is.na(w)
    gv <- gv[keep]; x <- x[keep]; w <- w[keep]
    gl <- sort(unique(gv), method = "radix")
    gi <- match(gv, gl)
    G <- length(gl)
    w_g <- as.numeric(rowsum(w, gi))
    m_g <- as.numeric(rowsum(w * x, gi)) / w_g
    n_g <- tabulate(gi, G)
    mu <- sum(w * x) / sum(w)
    # EPV (within) and VHM (between), Buhlmann-Straub estimators
    r <- w * (x - m_g[gi])^2
    multi <- n_g[gi] > 1
    within <- sum(r[multi])
    dof <- sum(n_g[n_g > 1] - 1)
    epv <- if (dof > 0) within / dof else 0
    W <- sum(w_g)
    between_num <- sum(w_g * (m_g - mu)^2) - epv * (G - 1)
    between_den <- W - sum(w_g^2) / W
    vhm <- if (between_den > 0) max(between_num / between_den, 0) else 0
    K <- if (vhm > 0) epv / vhm else Inf
    Z <- if (is.finite(K)) w_g / (w_g + K) else rep(0, G)
    prem <- Z * m_g + (1 - Z) * mu
    out <- data.frame(gl, n = n_g, weight = w_g, mean = m_g, Z = Z, credibility_premium = prem, stringsAsFactors = FALSE)
    names(out)[1] <- g
    out <- out[order(-out$weight), , drop = FALSE]
    rownames(out) <- NULL
    g4 <- function(v) if (is.infinite(v)) "inf" else sprintf("%.4g", v)
    sc_table(out, title = sprintf("Bühlmann–Straub credibility · %s by %s", vcol, g), basis = sprintf("μ %s · EPV %s · VHM %s · K %s", g4(mu), g4(epv), g4(vhm), g4(K)), stage = "hard", notes = c(
      "Z = w/(w + K) with K = EPV/VHM; the credibility premium shrinks each group's mean toward the collective mean μ. VHM ≤ 0 gives K = ∞ and Z = 0: the groups are not distinguishable from noise."
    ))
  })
}

#' @rdname sc_credibility
#' @export
sc_buhlmann <- sc_credibility

#' Limited-fluctuation (classical) credibility
#'
#' `sc_limited_fluctuation()` computes limited-fluctuation (classical)
#' credibility: how much weight a claims experience of `n` claims deserves.
#' The experience is fully credible when it has at least
#' n0 = (z / k)^2 * (1 + cv^2) claims, where z is the standard normal
#' quantile at (1 + p) / 2: enough for the observed result to be within k of
#' its expected value, either way, with probability p. With fewer claims the
#' credibility factor follows the square-root rule
#' `Z = min(1, sqrt(n / n0))`. `sc_full_credibility()` returns the
#' full-credibility standard n0 itself (about 1,082 claims at the defaults).
#'
#' @param n Number of claims in the experience.
#' @param p Probability with which the result must fall within the tolerance.
#' @param k Tolerance, as a fraction of the expected value (0.05 = within
#'   5 %).
#' @param cv Coefficient of variation (standard deviation / mean) of the
#'   claim size, when total claim amounts are being made credible. Left
#'   `NULL`, the standard is for claim counts only.
#' @param partial `TRUE` (the default) returns the credibility factor Z for
#'   `n` claims. `FALSE` returns the full-credibility standard n0 (`n` is not
#'   used).
#' @return A number: Z between 0 and 1, or the number of claims n0.
#' @examples
#' sc_full_credibility(0.9, 0.05)
#' sc_limited_fluctuation(270.5, p = 0.9, k = 0.05)
#' @export
sc_limited_fluctuation <- function(n, p = 0.9, k = 0.05, cv = NULL, partial = TRUE) {
  z <- stats::qnorm((1 + p) / 2)
  n0 <- (z / k)^2 * (1 + (cv %||% 0)^2)
  if (partial) min(1, sqrt(n / n0)) else n0
}

#' @rdname sc_limited_fluctuation
#' @export
sc_full_credibility <- function(p = 0.9, k = 0.05, cv = NULL) sc_limited_fluctuation(0, p = p, k = k, cv = cv, partial = FALSE)

# ── capital aggregation ───────────────────────────────────────────────────

.sc_corr_matrix <- function(values, names) matrix(values, length(names), length(names), byrow = TRUE, dimnames = list(names, names))

#' Solvency II standard-formula correlation matrices
#'
#' The correlations the Solvency II (SII) standard formula uses to combine
#' capital charges, for [sc_aggregate_scr()].
#' `SC_SII_LIFE_CORR`: between the life underwriting risks (Delegated
#' Regulation Annex IV): `mortality`, `longevity`, `disability`, `lapse`,
#' `expense`, `revision`, `cat` (catastrophe). It is the default matrix of
#' [sc_aggregate_scr()].
#' `SC_SII_NONLIFE_CORR`: between the non-life underwriting sub-modules:
#' `premium_reserve` (premium and reserve risk), `lapse`, `cat`.
#' `SC_SII_BSCR_CORR`: between the risk modules of the basic solvency capital
#' requirement (BSCR): `market`, `default` (counterparty default), `life`,
#' `health`, `non_life`.
#' @format Square numeric matrices with the module names as row and column
#'   names.
#' @export
SC_SII_LIFE_CORR <- .sc_corr_matrix(c(
  1, -0.25, 0.25, 0, 0.25, 0, 0.25,
  -0.25, 1, 0, 0.25, 0.25, 0.25, 0,
  0.25, 0, 1, 0, 0.5, 0, 0.25,
  0, 0.25, 0, 1, 0.5, 0, 0.25,
  0.25, 0.25, 0.5, 0.5, 1, 0.5, 0.25,
  0, 0.25, 0, 0, 0.5, 1, 0,
  0.25, 0, 0.25, 0.25, 0.25, 0, 1
), c("mortality", "longevity", "disability", "lapse", "expense", "revision", "cat"))

#' @rdname SC_SII_LIFE_CORR
#' @export
SC_SII_NONLIFE_CORR <- .sc_corr_matrix(c(1, 0, 0.25, 0, 1, 0.25, 0.25, 0.25, 1), c("premium_reserve", "lapse", "cat"))

#' @rdname SC_SII_LIFE_CORR
#' @export
SC_SII_BSCR_CORR <- .sc_corr_matrix(c(
  1, 0.25, 0.25, 0.25, 0.25,
  0.25, 1, 0.25, 0.25, 0.5,
  0.25, 0.25, 1, 0.25, 0,
  0.25, 0.25, 0.25, 1, 0,
  0.25, 0.5, 0, 0, 1
), c("market", "default", "life", "health", "non_life"))

#' Square-root capital aggregation
#'
#' Combines the capital charges of several risks into one solvency capital
#' requirement (SCR), allowing for the correlations between them.
#' SCR = sqrt(v' rho v), where v holds the charge of each risk module and rho
#' is their correlation matrix: the square-root formula of the Solvency II
#' (SII) standard formula. Because the risks are not perfectly correlated the
#' SCR is below the plain sum of the charges; the difference is the
#' diversification benefit.
#'
#' @param modules The capital charge of each module, by name: a named numeric
#'   vector or named list, for example
#'   `c(mortality = 100, lapse = 200, expense = 80)`.
#' @param corr Correlation matrix (or data frame) with the module names as
#'   row and column names. Left `NULL`, [SC_SII_LIFE_CORR] is used
#'   (mortality, longevity, disability, lapse, expense, revision, cat);
#'   [SC_SII_NONLIFE_CORR] and [SC_SII_BSCR_CORR] are also provided. A module
#'   whose name is not in the matrix is treated as uncorrelated with the
#'   others.
#' @return A `scelo_table` with one row per module and columns `module`,
#'   `charge`, `marginal` (the module's Euler contribution
#'   v_i * (rho v)_i / SCR; these sum to the SCR) and `share` (marginal /
#'   SCR), followed by the rows `sum` (the undiversified total), `SCR` and
#'   `diversification` (SCR − sum, negative when there is a benefit).
#' @examples
#' sc_aggregate_scr(c(mortality = 100, longevity = 50, lapse = 200, expense = 80, cat = 40))
#' @export
sc_aggregate_scr <- function(modules, corr = NULL) {
  .sc_tool("sc_aggregate_scr", list(modules = modules, corr = corr), NULL, {
    v <- unlist(modules)
    nms <- names(v)
    if (is.null(nms) || any(!nzchar(nms))) stop("modules must be named", call. = FALSE)
    v <- as.numeric(v)
    rho <- if (is.null(corr)) SC_SII_LIFE_CORR else as.matrix(corr)
    R <- diag(length(nms))
    dimnames(R) <- list(nms, nms)
    ra <- intersect(nms, rownames(rho))
    rb <- intersect(nms, colnames(rho))
    if (length(ra) && length(rb)) R[ra, rb] <- rho[ra, rb]
    Rv <- as.vector(R %*% v)
    scr <- sqrt(max(sum(v * Rv), 0))
    contrib <- if (scr > 0) v * Rv / scr else 0 * v
    share <- if (scr > 0) contrib / scr else rep(NA_real_, length(v))
    out <- data.frame(module = c(nms, "sum", "SCR", "diversification"), charge = c(v, sum(v), scr, scr - sum(v)),
                      marginal = c(contrib, NA, NA, NA), share = c(share, NA, NA, NA), stringsAsFactors = FALSE)
    div <- if (sum(v) != 0) 1 - scr / sum(v) else 0
    sc_table(out, title = "Capital aggregation", basis = if (is.null(corr)) "SII life correlation matrix" else "given correlation matrix", stage = "hard", notes = c(
      sprintf("SCR = √(vᵀρv) = %s vs undiversified sum %s (%.1f%% diversification). Marginal contributions (Euler) sum to the SCR.", .sc_fmt_comma(scr, 0), .sc_fmt_comma(sum(v), 0), 100 * div)
    ))
  })
}
