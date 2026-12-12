# Changelog

## 0.1.3 (2026-12-12)

A round of fixes from people using the library, and a description for
every function that says what it does and what each argument takes.

Asked for:

- **Cleaning one column at a time.** `sc.clean` takes `{column: method}`,
  for example `sc.clean(df, {"premium": "parse-numbers", "age": ["sentinels",
  "median"]})`, with settings where a method has them
  (`{"age": {"impute": 40}}`). `columns=[...]` limits the usual plan to the
  columns you name. `sc.clean(df)` and `sc.clean(df, "all")` are unchanged.
- **Combining more than two datasets.** `sc.join`, `sc.append`, `sc.stack`,
  `sc.combine` and `sc.suggest_combine` take any number of datasets
  (`sc.join(policies, claims, regions, key="policy_id")`, or one list).
  Calls with two datasets give what they gave before.
- **Argument help in the editor.** Every public function has a description
  with a Parameters section naming each argument and its options, and the
  package ships type information (`py.typed`), so VS Code and other editors
  show the arguments of the function you are typing, not `(*args, **kwargs)`.
  Abbreviations (CSM, SCR, SVD, PV, t2m and the rest) are spelled out where
  they are first used.

Fixed:

- **The swarm.** `sc.connect(url)` now checks the address and warns at once
  when nothing answers there. The error says that the swarm is a separate
  program that Scelo IDE runs, names the address that was tried (the one you
  gave, not the default), and says how to start it. When no address was
  given and the IDE had to take the next free port, the client finds it.
- **Charts on a damaged matplotlib install.** Every chart failed with
  `FileNotFoundError: ... LastResortHE-Regular.ttf` where that file of
  matplotlib 3.11 is missing or unreadable (installs inside OneDrive and
  other synced folders). The charts now draw without it.
- **`sc.plot_csm` on onerous contracts.** The bundled `lifelib-mp` sample
  is onerous on the default assumptions, so it has no CSM, and the chart
  was two empty panels of zeros. It now says so, with the loss component
  and the present values behind it. `sc.csm(mp,
  sc.BasicTermAssumptions(premium_mult=3), ra=0.05)` gives the run-off
  chart the R help shows.
- **`sc.model_points` fed `sc.basicterm` a total as if it were per
  policy.** `sum_assured` is now the mean per policy, as in lifelib's
  model-point table, so a projection of grouped model points gives the same
  claims as the policies they stand for. Before, claims of a group were
  counted `policy_count` times.
- **The safe boolean step lost the 1s and 0s.** In a yes / no column that
  also held the numbers 1 and 0, `sc.clean(df)` (and `sc.booleans`) turned
  those cells into missing values: 8 cells of the bundled `dirty` sample.
  They are now read as true and false.
- `sc.kaplan_meier` and `sc.exposure` read an event column of floats
  (`1.0` / `0.0`); before, every row counted as censored. A column named
  `censored` is no longer taken for the event column.
- `sc.save(table, "x.html")` and `sc.export` write every row of a table;
  tables of more than 60 rows were cut to a preview.
- `sc.from_wide` reads column labels such as `"dev 0"` and takes an
  `origin` column as the row labels.
- `sc.hull_white` with fewer `theta` values than years keeps the last one,
  where it failed with an IndexError.
- `sc.aal` with `frequencies` leaves out an event whose loss is missing as
  a pair, and refuses lists of different lengths.
- `sc.disparate_impact` reads a score above 1 the way `sc.fairness` does
  (cut at the threshold).
- Distribution names ignore capitals on every path of `sc.aggregate_loss`
  and in `sc.fit`.
- Misspelt options are refused with the list of valid ones, where they
  silently meant a default: `how=` of `sc.join`, `average=` of the
  reserving functions, `method=` of `sc.tail` and `sc.aggregate_loss`,
  `engine=` of `sc.glm`. `sc.qx("...")` with an unknown name says so.
- `sc.impute(strategy=...)` refuses a misspelt strategy, where it filled
  with the commonest value. `sc.diff` refuses a key that repeats, where it
  failed with an IndexError. `sc.future_years` without named columns leaves
  a column alone unless its values read as years (`payroll` contains `yr`).
  The single-step helpers (`sc.trim` and the others) take `df.columns[:2]`
  as well as a list.
- `sc.report(..., to=)` creates the folder when it does not exist.
- The tests in the source package run on their own (one of them needed
  pytest imported).

## 0.1.2 (2026-12-07)

Every tool takes the frame you have. Nullable (`Int64`, `Float64`,
`string`, `boolean`), categorical, Arrow-backed (pandas 3 with pyarrow,
`dtype_backend="pyarrow"`) and sparse columns, and object columns holding
numbers, are read the way `sc.load` would have typed them, so you never
convert anything before calling Scelo and no tool meets `pd.NA`.

- `sc.suggest`, `sc.clean`, `sc.profile`, `sc.types`, `sc.missing`,
  `sc.unique` and `sc.column_type` no longer fail on categorical columns,
  and give the same plan, profile and cleaned values for a nullable,
  categorical or Arrow copy of a frame as for the frame itself.
- `sc.impute` no longer fails filling a median into an `Int64` column or a
  mode into a `string` column; `sc.diff` no longer fails on boolean or
  nullable columns; `sc.reserve`, `sc.triangle`, `sc.gini`,
  `sc.disparate_impact`, `sc.fairness` and `sc.tieout` read nullable
  columns with gaps on pandas 1.5.
- An object column of numbers (`astype(object)`, JSON) is typed `number`,
  not `string`, so its outliers are found and capped.
- Frames the cleaning ops return hold plain numpy columns (text as object,
  gaps as None / NaN); the booleans op still writes nullable `boolean`.

## 0.1.1 (2026-12-07)

Fixes for the pandas versions people actually have. The suite now runs on
pandas 1.5 to 3.1, with and without pyarrow, on Python 3.9 to 3.14.

- `sc.suggest` and `sc.clean` no longer fail with "boolean value of NA is
  ambiguous" on pandas 3 with pyarrow installed. The text parsers work in
  pandas' Python-backed string type whatever `mode.string_storage` says,
  so Arrow storage on pandas 2.x no longer sends their regexes to RE2.
- Printing a wide or long `Table` (`print(sc.reserve(claims))`, a notebook
  cell) no longer fails on pandas 2.x with "The truth value of a Table is
  ambiguous": tables render without the arrays and frames kept in `attrs`.
- pandas 1.5, the declared minimum, works again: ISO timestamps parse
  without `format="ISO8601"`, and `sc.credibility` no longer passes
  `include_groups`.
- `sc.recode` skips missing cells instead of failing on `pd.NA`.
- `sc.fairness_audit` names a text column it cannot use and says what to
  pass (a 0/1 indicator), instead of "need at least 10 complete rows".

## 0.1.0 (2026-08-23)

First release: the Scelo IDE brain layer as a Python library. 230+ public
names under `import scelo as sc`; numpy + pandas only; a `Table` DataFrame
that carries title, basis, notes and provenance; the `df.sc` accessor; the
`scelo` command line; parity with the IDE's typing, cleaning, actuarial
tables, reserving bridge and WMTR engine; a client for the bundled swarm.
