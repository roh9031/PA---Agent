# Policy engine semantics

How the policy engine (`agent/criteria/`) evaluates a policy encoding (`schemas/policy.schema.json`,
e.g. `policies/mri_lumbar/chp_mri_lumbar_outpatient_com.json`). These rules are normative: the schema
says what a policy may contain, this page says what it means. Where the schema's descriptions and
this page disagree, this page wins and the schema is fixed. No LLM runs here; the same facts and
policy always give the same result.

## 1. Inputs

- **Facts**: the extractor's output (`schemas/fact.schema.json`; `docs/design/extractor.md` on the
  `extractor` branch). Each fact has a `type`, a `value`, a `source` (`kind`: `note` or `resource`)
  and a `quote`.
- **Chart fields** named by a `chart_match` (today only `Patient.birthDate`).
- **The request date**: the date the prior-authorization request is evaluated, supplied by intake
  (in the scenario specs, `mri_request_date`). It is **not** the order's `ServiceRequest.authoredOn`,
  which can be up to 14 days earlier. Every `within_days` and `elapsed_days` counts back from it.
- **Parameters**: each parameter's `default` unless the run overrides it (the run records which).

## 2. Dates

- A fact's date is `value.date`, else `value.date_of_note`. A fact with neither is undated.
- A derived date attribute (e.g. `onset_date`, `event_date`, a surgery `date`) is `value.date` when
  stated, else `value.date_of_note` minus `value.number` `value.unit`. Units: days (`d`, `day`,
  `days`); weeks (`w`, `wk`, `wks`, `week`, `weeks`) = 7; months (`mo`, `mos`, `month`, `months`) =
  30; years (`y`, `yr`, `yrs`, `year`, `years`) = 365. Any other unit leaves the date unstated.
- Days between two dates are calendar days: `request_date - date`.

## 3. Sorting facts into evidence types (`match`)

A fact is evidence of a type when all of these hold. One fact can be evidence of several types.

1. Its `type` is in `fact_types`, and its `source.kind` is in `sources` (default: both).
2. `present`: a fact that does not state it is present. It must be in the match's `present`, else in
   `evaluation.fact_defaults.present`.
3. `subject` (unstated = `null`) is in `fact_defaults.subject`; `temporality` is in the match's
   `temporality`, else `fact_defaults.temporality`. `planned` never counts unless a policy lists it.
4. **Terms.** The text is the match's `fields` (default `evaluation.term_fields`), lower-cased,
   one field per clause, split into clauses at `.` `;` `,` and line breaks. Every clause holding a
   `terms_none` term is dropped. Then a `terms_any` term must appear in the clauses left, and a
   `terms_also_any` term too when given. With no `terms_any`, at least one clause must be left.
   Terms are whole words or phrases: a term matches only where it is not preceded or followed by a
   letter or digit ("symmetric" does not match "asymmetric").
5. `classify` sets its attribute to the first class whose term test passes on the clauses left after
   step 4's `terms_none`; no class leaves the attribute unstated.
6. `where` in a match: each comparison must hold; an attribute the fact does not state passes.

`agent/criteria/match.py` implements this section.

## 4. Exclusions (`excluded_by`)

A matched fact is dropped when a fact of the excluding evidence type is active within `window_days`
of it, before or after. A history fact is active from its date to `value.abated` (or the request
date when it states none); any other fact on its own date.

## 5. Derived evidence (`derived_from`)

Built per leaf, from the input evidence that passes the leaf's `within_days` and `since` filters.
A derived fact is dated on the request date (so the leaf's own filters keep it), except where its
method names another date. No input facts: no derived fact, and the leaf takes `if_absent`. A count
of 0 stated by a source is a value. The `method` text in the policy says how each one is computed.

## 6. Leaves

1. **Qualifying facts.** The evidence type's facts that pass the leaf's `where` (an attribute the fact
   does not state **fails** here, unlike a match's `where`), its `within_days` (0 <= days from the fact
   date to the request date <= N; undated facts fail), and its `since` (fact date on or after the
   earliest value of the named evidence's date attribute; when that evidence has no value, `since` is
   not applied).
2. **None qualify:** the result is `if_absent` (default `NOT_MET`).
3. **Test.** No test: `MET`. `count`: the number of qualifying facts. `value` / `elapsed_days` read an
   attribute; a qualifying fact that does not state it is *unknown*. Then by `select`:

   | select | MET | NOT_MET | otherwise |
   |---|---|---|---|
   | `any` | a known value passes | every fact is known and none passes | INSUFFICIENT_EVIDENCE |
   | `all` | every fact is known and passes | a known value fails | INSUFFICIENT_EVIDENCE |
   | `most_recent` | the latest fact that states the attribute passes (facts tied on that date: as `any`) | it fails | none states it: INSUFFICIENT_EVIDENCE |
   | `each` | every distinct known value passes | no distinct known value passes | mixed, or no known value: INSUFFICIENT_EVIDENCE |

4. **`each` and conflicts (ADR 0009).** When facts state a `side`, values are grouped by side and each
   group is tested alone: the leaf is MET if any group is MET, else INSUFFICIENT_EVIDENCE if any group
   is, else NOT_MET. More than one distinct known value in a group is a conflict and is always flagged,
   even when the result does not change; the flag is the leaf's `conflict_flag`, followed by `:` and
   the evidence type.
5. **Comparisons.** `gt`, `gte`, `lt`, `lte` compare numbers. `eq`, `in` and `not_in` compare strings
   case-insensitively after trimming. `elapsed_days` compares the days from the attribute's date to the
   request date.

## 7. Combining

`all` and `any` are three-valued (as the schema says). A parameter switch evaluates `when_true` or
`when_false` by the run's parameter value. A `criterion` node takes that criterion's result.

## 8. The decision (ADR 0005)

1. Gates in order. The first gate that is NOT_MET gives `DENIED` with its `on_fail.reason`.
2. Otherwise a gate that is INSUFFICIENT_EVIDENCE gives `decision.gate_insufficient` (`NEEDS_INFO`),
   whatever the criteria say.
3. Otherwise `criteria_logic`: MET is `APPROVED`; INSUFFICIENT_EVIDENCE is `NEEDS_INFO`; NOT_MET is
   `DENIED` with `criteria_not_met_reason`.
4. Every gate, criterion and leaf result is reported in every case, with the fact ids it used and
   every flag.

## 9. Resolvable onsets (`drop_onset_after_first_care`, ADR 0009)

The first care date is the earliest date of a fact of an `evaluation.episode_care` entry (evidence type
and allowed sources), on or before the request date. An onset value later than it is impossible (the
patient was treated before the pain began), so it is dropped from `symptom_onset` before any leaf runs,
and flagged. If every onset value would be dropped, none is.
