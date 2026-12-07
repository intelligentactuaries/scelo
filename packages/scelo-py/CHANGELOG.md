# Changelog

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
