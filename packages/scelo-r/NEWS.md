# scelo 0.1.3

A round of fixes from people using the package, and a help page for every function that says what it does and what each argument takes. (The number follows the Python package: 0.1.2 was a Python-only release.)

Asked for:

* **Cleaning one column at a time.** `sc_clean()` takes a named list of column = method, for example `sc_clean(df, list(premium = "parse-numbers", age = c("sentinels", "median")))`, with settings where a method has them (`list(age = list(impute = 40))`). `columns =` limits the usual plan to the columns you name. `sc_clean(df)` and `sc_clean(df, "all")` are unchanged.
* **Combining more than two datasets.** `sc_join()`, `sc_append()`, `sc_stack()`, `sc_combine()` and `sc_suggest_combine()` take any number of datasets (`sc_join(policies, claims, regions, key = "policy_id")`, or one list). Calls with two datasets give what they gave before.
* **Clearer help.** Every help page opens with what the function computes, describes each argument and its options, and lists the columns of what comes back. Abbreviations (CSM, SCR, SVD, PV, t2m and the rest) are spelled out where they are first used.

Fixed:

* **The swarm.** `sc_connect(url)` now checks the address and warns at once when nothing answers there. The error says that the swarm is a separate program that Scelo IDE runs, names the address that was tried, and says how to start it. When no address was given and the IDE had to take the next free port, the client finds it.
* **`sc_plot_csm()` on onerous contracts.** The bundled `lifelib-mp` sample is onerous on the default assumptions, so it has no CSM, and the chart was two empty panels of zeros. It now says so, with the loss component and the present values behind it.
* **`sc_model_points()` fed `sc_basicterm()` a total as if it were per policy.** `sum_assured` is now the mean per policy, as in lifelib's model-point table, so a projection of grouped model points gives the same claims as the policies they stand for. Before, claims of a group were counted `policy_count` times.
* **The safe boolean step lost the 1s and 0s.** In a yes / no column that also held the numbers 1 and 0, `sc_clean(df)` (and `sc_booleans()`) turned those cells into `NA`: 8 cells of the bundled `dirty` sample. They are now read as `TRUE` and `FALSE`.
* `sc_impute(strategy = )` refuses a misspelt strategy, where it filled with the commonest value. `sc_diff()` refuses a key that repeats, where it paired every such row with the first match and reported no difference. `sc_future_years()` without named columns leaves a column alone unless its values read as years (`payroll` contains `yr`).
* A column named `censored` is no longer taken for the event column of `sc_kaplan_meier()`.
* `sc_hull_white()` with fewer `theta` values than years keeps the last one, where it started again from the first.
* `sc_aal()` with `frequencies` leaves out an event whose loss is missing as a pair, and refuses vectors of different lengths; before, it recycled them and returned a wrong figure.
* `sc_disparate_impact()` reads a score above 1 the way `sc_fairness()` does (cut at the threshold).
* `sc_fit()` ignores capitals in distribution names.
* Misspelt options are refused with the list of valid ones, where they silently meant a default: `how =` of `sc_join()`, `average =` of the reserving functions, `method =` of `sc_tail()` and `sc_aggregate_loss()`.

# scelo 0.1.1

* `sc_tab()` names a column that is not in the data, instead of returning an empty table (one-way) or failing with "invalid 'length.out' value" (two-way).
* `sc_fairness_audit()` names a text column it cannot use and says what to pass (a 0/1 indicator), instead of "need at least 10 complete rows".
* `sc_lifelib_run()` says why reticulate could not start Python (for example a `libpython` the system loader refuses), instead of reporting lifelib as not installed.

# scelo 0.1.0

First release: the Scelo IDE brain layer as an R package.

* Soft data: `sc_load`, `sc_profile`, `sc_describe`, `sc_tab`, `sc_suggest`, `sc_clean` (the IDE's 18 cleaning ops with their thresholds), `sc_combine`.
* Life: `sc_life_table`, `sc_commutation`, `sc_factors`, `sc_premium`, `sc_ae`, `sc_model_points`, `sc_graduate`, `sc_lee_carter`, `sc_kaplan_meier`, `sc_exposure`, `sc_basicterm` (with shock dials), `sc_scr_life`, `sc_csm`, `sc_lifelib_run`, `sc_epv`.
* Reserving: `sc_triangle`, `sc_chain_ladder`, `sc_mack`, `sc_bf`, `sc_cape_cod`, `sc_bootstrap`, `sc_tail`, `sc_reserve`.
* Finance: `sc_discount_curve`, `sc_smith_wilson`, `sc_nelson_siegel`, `sc_nss`, `sc_hull_white`, the Exam-FM helpers.
* Risk: `sc_var`, `sc_tvar`, `sc_aggregate_loss` (Panjer / FFT / Monte Carlo), `sc_fit`, `sc_credibility`, `sc_aggregate_scr`, `sc_risk_margin`.
* Pricing and fairness: `sc_glm`, `sc_relativities`, `sc_freq_sev`, `sc_loss_ratio`, `sc_lift`, `sc_gini`, `sc_fairness`, `sc_fairness_audit`.
* Forecast and swarm: `sc_wmtr` (bit-exact with the IDE's engine), `sc_sensitivity`, `sc_council`, `sc_society`, `sc_augment`.
* Hard data: `sc_hard`, `sc_report`, `sc_export`, `sc_audit`, `sc_verify`, snapshots.
* Charts (base graphics): `sc_plot_bars`, `sc_plot_rates`, `sc_plot_relativities`, `sc_plot_projection`, `sc_plot_scr`, `sc_plot_csm`, `sc_plot_lines`, `sc_plot_triangle`, on a colour-vision-validated palette (`sc_palette`).
