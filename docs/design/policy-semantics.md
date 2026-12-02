# Policy engine semantics

How the policy engine (`agent/criteria/`) evaluates a policy encoding (`schemas/policy.schema.json`,
e.g. `policies/mri_lumbar/chp_mri_lumbar_outpatient_com.json`). These rules are normative: the schema
says what a policy may contain, this page says what it means. Where the schema's descriptions and
this page disagree, this page wins and the schema is fixed. No LLM runs here; the same facts, in any
order, and the same policy always give the same result.

## 1. Inputs

- **Facts**: the extractor's output (`schemas/fact.schema.json`; `docs/design/extractor.md` on the
  `extractor` branch). Each fact has a `type`, a `value`, a `source` (`kind`: `note` or `resource`)
  and a `quote`. Something without a `type` or a `value` object is not a fact: it is set aside and
  listed in the result's `ignored_facts`, never a crash. A `source` that is not an object counts as
  none, fact ids compare as text, a list or object where a word is expected is read as its text,
  `present` written as text ("false", "no") is a denial, and a request date given with a time is
  its date.
- **Chart fields** named by a `chart_match` (today only `Patient.birthDate`).
- **The request date**: the date the prior-authorization request is evaluated, supplied by intake
  (in the scenario specs, `mri_request_date`). It is **not** the order's `ServiceRequest.authoredOn`,
  which can be up to 14 days earlier. Every `within_days` and `elapsed_days` counts back from it.
- **Parameters**: each parameter's `default` unless the run overrides it (the run records which). An
  override must have the declared type (a boolean is `true` / `false`, never the string `"false"`).
- **The order under review** (optional): its resource id or fact id. When given, every other `order`
  fact is left out, so a chart with several MRI orders is judged on this one. The id may be written
  any way ("ServiceRequest/abc", "abc", "urn:uuid:abc", a server URL); the result's `request_order`
  says whether it matched an order fact (an unmatched id leaves the orderer gate with no fact).
- **An extraction result as it comes** (`evaluate_extraction(policy, extraction, request_date,
  chart, parameters, request_order)`): its `facts`, its `coverage` and its `as_of` (the day the
  extractor's evidence window ended, reported back as `evidence_as_of`). The extraction result
  carries no birth date: the chart field comes from the chart. The caller should pass the
  submission date to the extractor, so its window ends on the request date.
- **Extraction coverage** (optional): the extraction result's `coverage` list. A fact kind marked
  `incomplete` (some in-window note was not read) is not searched fully, so finding nothing proves
  nothing (6.2); the result lists those kinds as `coverage_incomplete`.

## 2. Dates

- A fact's date is `value.date`, else `value.date_of_note`. A fact with neither is undated.
- **A historical fact** (`temporality: historical`) is placed only by a date it states: `value.date`,
  else a date derived from a stated duration, else the latest of `value.quote_dates` (the dates its
  quote states, read by the extractor); never its note's date ("PT for a prior episode" in today's
  note is undated, so it falls outside every window), except for the evidence types the policy
  lists in `evaluation.historical_at_note_date`: an undated historical fact of those types is
  placed on its note's date, the latest it can have happened (the extractor's rule: on or before
  `value.date_of_note`). For the MRI policy these are medication trials and responses, so "tried
  meloxicam, no relief, stopped" in a note inside the window counts for C1(c). Such a fact never
  extends a treatment span (section 5): its real dates are unknown.
- A derived date attribute (e.g. `onset_date`, `event_date`, a surgery `date`) is `value.date` when
  stated (exact), else `value.date_of_note` minus `value.number` `value.unit`, with a precision of
  half a unit. Units: days (`d`, `day`, `days`; exact); weeks (`w`, `wk`, `wks`, `week`, `weeks`) = 7
  (+/- 3); months (`mo`, `mos`, `month`, `months`) = 30 (+/- 15); years (`y`, `yr`, `yrs`, `year`,
  `years`) = 365 (+/- 182). Any other unit, or a span over 150 years, leaves the date unstated.
- **Facts dated after the request date** cannot be evidence at the request: they are set aside and
  listed in `ignored_facts`; a derived date after the request date is unstated. The fact's own date
  is the one it states, read before any derived attribute (one may be named `date`, e.g. a
  surgery's), so a surgery dated after the request is set aside too.
- Days between two dates are calendar days: `request_date - date`.

## 3. Sorting facts into evidence types (`match`)

A fact is evidence of a type when all of these hold. One fact can be evidence of several types.

1. Its `type` is in `fact_types`, and its `source.kind` is in `sources` (default: both).
2. A value field holding an empty string is unstated. `present`: a fact that does not state it is
   present. It must be in the match's `present`, else in `evaluation.fact_defaults.present`.
3. `subject` (unstated = `null`) is in `fact_defaults.subject`; `temporality` is in the match's
   `temporality`, else `fact_defaults.temporality`. `planned` never counts unless a policy lists it.
4. **Terms.** The text is the match's `fields` (default `evaluation.term_fields`), lower-cased, with
   dotted abbreviations joined ("M.D." is "md"), one field per clause, split into clauses at `.` `;`
   `,` and line breaks. Terms are whole words or phrases: a term matches only where it is not preceded
   or followed by a letter or digit ("symmetric" does not match "asymmetric").
   - **Negation.** A term preceded, within 4 words of its clause, by a negation (no, not, without,
     denies, denied, negative, never, none, nor, neither, hasn't, isn't, wasn't, doesn't, didn't…)
     does not occur: "no significant improvement" has no "improvement", "denies saddle anesthesia" no
     "saddle". "negative" reaches only 2 words ("negative Babinski", "negative for clonus"; in "SLR
     negative bilaterally with ataxic gait" the gait is not negated), and no negation reaches past
     but, however, although, though, yet, except, whereas, aside or apart ("no fever but sustained
     clonus" has clonus; "than" and "besides" end it too: "no symptoms other than retention"). Words
     that limit rather than deny ("cannot", "unable", "little") are not negations. "neg" and
     "absence" reach 2 words, like "negative".
   - **Negated lists.** "or" and "nor" pass a negation on to the next item ("no spondylolysis or
     spondylolisthesis"). In a sentence "No A, B, or C" (a negation in the first comma part, short
     items after it with no affirming word such as present, positive, noted, with, is, and the last
     joined by or / nor / and) every item is negated; "No acute distress, ataxic gait" keeps the gait.
   - **Negatives after the term**, within 2 words: none, negative, neg, normal, unremarkable, intact,
     "not seen / identified / present / elicited / detected / appreciated / found / noted /
     demonstrated", "ruled out" ("Spondylolisthesis: none", "Romberg test normal", "clonus not
     elicited"). "absent" is not one ("reflex absent" is a finding).
   - **Shorthand** is written out first: "w/o" is "without", "(-)" negative, "(+)" positive, "L>R" left
     greater than right.
     A fact the extractor already marked as a denial (`present: false`) is read without this rule, so
     its words still match and the leaf sees the denial.
   - Every clause holding a `terms_none` term is dropped. Then a `terms_any` term must occur in the
     clauses left, and a `terms_also_any` term too when given (with `terms_together`, in the same
     clause, or one of them alone in the next comma item of the same sentence: "malignancy,
     suspected" and "decreased sensation, perineum" pair, but "pain into buttocks, numbness of L
     foot" does not, since that neighbour says more than its word; a bare item may also hold filler
     and side words: a, the, and, of, with, left, right, bilateral...). A fact whose
     every clause is dropped fails; a fact with no words at all (a structured order has no text)
     passes a match that names no terms.
   - **Denials.** A denial (`present: false`) whose words hold "otherwise", "elsewhere", "except" or
     "remainder" denies only part of an exam ("reflexes otherwise symmetric") and lands nowhere. A
     denial also lands in a type when its `denial_terms_any` word (with a `denial_terms_also_any` word
     in the same clause, when given) occurs, without negation and without the `terms_none` words those
     lists name: "sensation intact" reaches sensory loss, "DTRs 2+ and symmetric" asymmetric reflexes,
     so a naturally worded normal exam competes with the finding it denies (6.4).
   - `terms_apply_to` limits the term tests to some fact types; a fact of another listed type matches
     on its type alone (a `rehab_discharge_summary` fact needs no word, a `rehab_course` fact must say
     discharged).
5. `classify` sets its attribute to the first class that passes on the clauses left after step 4's
   `terms_none`: a class's own `terms_none` drops more clauses, then one of its `terms_any` must occur
   (not negated), or one of its `terms_negated_any` must occur negated ("not improving" is
   unchanged). No class leaves the attribute unstated.
6. `where` in a match: each comparison must hold; an attribute the fact does not state passes.

`agent/criteria/match.py` implements this section.

## 4. Exclusions (`excluded_by`)

A matched fact is dropped when a fact of the excluding evidence type is active within `window_days`
of it, before or after. A current (or unstated) history fact is active from its date to
`value.abated`, or to the request date when it states none; a historical fact only over the dates it
states (a past UTI with no dates explains nothing); any other fact on its own date. Each dropped fact
is listed on its leaves' `excluded` with the facts that excluded it.

`corroborated_by` (`evidence`, `attribute`): a structured (resource) fact of the type counts only
when a note fact of one of those evidence types states the same attribute value, compared by first
word ("Naproxen sodium 220 MG" and "naproxen 500 mg PO BID" are one drug). The structured chart lists
every prescription; the notes tie the episode's own. A dropped fact is listed on `excluded` with
"no note names it".

## 5. Derived evidence (`derived_from`)

Built per leaf, from the input evidence that passes the leaf's `within_days` and `since` filters,
by the function the policy names (`derived_match.function`; `method` says the same in words). A
derived fact is dated on the request date (so the leaf's own filters keep it) unless the function
says otherwise. No input facts: no derived fact, and the leaf takes `if_absent`. A derived fact can
itself be dropped by its evidence type's `excluded_by`. Ties are broken by value, never by the order
of the facts.

| function | inputs | value |
|---|---|---|
| `treatment_span` | any | days from the earliest dated input (no earlier than the leaf's `within_days` window start) to the latest end of treatment: an input's stated `end` (never before its date or after the request date), else its own date; an open prescription (`active`, no end) is not taken to run on. A note-sourced `rehab_course` with no date of its own ("PT x5, completed" in a later office note) places no treatment, nor does a fact placed on its note's date (section 2). A course that stopped weeks before the request counts only its own length |
| `visit_count_by_source` | visits, courses, discharge summaries | one value per source. **Structured**: distinct days with a resource-sourced visit. **Notes**: the count stated in the latest note that is a discharge summary (a counted course, visit or summary fact from the same note as a discharge-summary fact; a tie on date: the larger count), else the largest count any note-sourced fact states; else, when there is no structured value, the number of distinct days with a note-sourced visit; else, when a note-sourced course states no count ("did some PT"), a value that is *not stated*. When no visit (structured or note) is dated inside the window, a note-sourced `rehab_course` with no date of its own is left out: it sits on its note's date, not the treatment's. A whole-number count (6 or 6.0) is a value, 0 included; a source with no facts gives no value. |
| `percent_change` | one | (latest - earliest) / earliest x 100 over the inputs that state a number, in the unit with most values (at least two; a tie: the unit name); dated on the latest |

## 6. Leaves

1. **Qualifying facts.** The evidence type's facts that pass the leaf's `where` (an attribute the fact
   does not state **fails** here, unlike a match's `where`), its `within_days` (dated on or before the
   request date, and its last day, a stated `end` for a medication taken until then, else its date,
   at most N days before it; undated facts fail), and its `since` (fact date on or after the
   earliest reading of the named evidence's date attribute: its value minus its precision, so "3
   months" reaches back 105 days; undated facts fail; when that evidence has no value, `since` is not
   applied).
2. **None qualify:** the result is `if_absent` (default `NOT_MET`), unless the evidence reads a
   fact kind the extraction coverage marks `incomplete` (section 1; for derived evidence, a kind
   of its inputs): then INSUFFICIENT_EVIDENCE, reason "not every note was read (extraction
   coverage incomplete)". A fact that is found decides as usual.
3. **Test.** No test: `MET`. `count`: the number of qualifying facts. `value` / `elapsed_days` read an
   attribute; a qualifying fact that does not state it is *unknown*. Then by `select`:

   | select | MET | NOT_MET | otherwise |
   |---|---|---|---|
   | `any` | a known value passes | every fact is known and none passes | INSUFFICIENT_EVIDENCE |
   | `all` | every fact is known and passes | a known value fails | INSUFFICIENT_EVIDENCE |
   | `most_recent` | the latest fact that states the attribute passes (facts tied on that date: as `any`) | it fails | none states it: INSUFFICIENT_EVIDENCE |
   | `each` | every distinct known value passes | no distinct known value passes | mixed, or no known value: INSUFFICIENT_EVIDENCE |

   **Rounded values.** A value with a precision (an `elapsed_days` duration, section 2) passes or
   fails only if its whole range, value +/- precision, does: "6 weeks" (42 +/- 3 days) neither
   passes nor fails "more than 42 days", and "3 months ago" (90 +/- 15) neither passes nor fails
   "at most 90 days". Such a value takes the result of the exact values (precision 0) within its
   precision when they agree, since they are the same value (6.4); otherwise it is undecided, and
   the select treats it like an unknown value (`any`: INSUFFICIENT_EVIDENCE unless another value
   passes; reason "a value is too imprecise to decide").

4. **`each` and conflicts (ADR 0009).** Values are grouped by the leaf's `group_by` attributes
   (default: no grouping; a text attribute by its first word, so "naproxen 500 mg" and "naproxen" are
   one drug). A value that does not state a group attribute (or a bilateral side: bilateral,
   bilaterally, both, b/l, bilat) belongs to every group, so a sideless denial competes with a sided
   finding; for an attribute the leaf lists in `group_unstated_apart`, the values that do not state
   it form a group of their own instead (a medication response naming no drug competes with no
   named drug's response, but still documents a response). With several group attributes, each
   group is one combination of stated values (left +
   urgency) holding every value that agrees with it wherever both state an attribute; a group whose
   values all sit in another adds nothing. Each group is tested alone: the leaf is
   MET if any group is MET, else INSUFFICIENT_EVIDENCE if any group is, else NOT_MET. Facts that do
   not state the tested attribute are ignored when others do; a derived value that is *not stated*
   (section 5) makes its group INSUFFICIENT_EVIDENCE and raises the leaf's `unstated_flag` when it
   names one (a rehab course the notes never count, ADR 0009). Numbers within either one's precision
   (section 2: "3 months" and 98 days) are one value, not a conflict: each distinct exact number is one
   value, a rounded number joins the nearest exact value within its precision, else rounded values
   within each other's precision form one, the same in any input order; an exact value in it decides
   (6.3), and if no exact value settles it and it straddles the test ("6 weeks" alone against "more
   than 42 days") the group is INSUFFICIENT_EVIDENCE. More than one distinct
   value in a group is a conflict and is always flagged, even when the result does not change. The
   flag is the leaf's `conflict_flag` (else `conflicting_evidence:<evidence type>`); the result's
   `conflicts` list gives each one's evidence type, group, values and facts.
5. **Comparisons.** `gt`, `gte`, `lt`, `lte` compare numbers (a number written as a string, "7",
   counts; any other value fails). `eq`, `in` and `not_in` compare strings case-insensitively after
   trimming. `elapsed_days` compares the days from the attribute's date to the request date.
6. **What a leaf reports.** `evidence`, `result`, `reason` (no qualifying fact, a fact does not state
   the value, conflicting values, every value passes, the most recent value fails…), `facts` (every
   qualifying fact), `deciding_facts` (the ones that decided it: the passing values under `any`, the
   latest under `most_recent`, the failing ones under `all`), `values` (the values tested: days,
   counts, grades, classes) and `excluded` (section 4).

## 7. Combining

`all` and `any` are three-valued (as the schema says). A parameter switch evaluates `when_true` or
`when_false` by the run's parameter value; the named nodes of the branch not taken are reported with
`result: null` and the reason "parameter branch not taken". A `criterion` node takes that criterion's
result. A `constant` node is its fixed result (a parameter branch that adds no requirement). A group
node reports as its facts those of its children whose result equals its own.

## 8. The decision (ADR 0005)

1. Gates in order (for the MRI policy: age, orderer, and the back-pain frame). The first gate that
   is NOT_MET gives `DENIED` with its `on_fail.reason`.
2. Otherwise a gate that is INSUFFICIENT_EVIDENCE gives `decision.gate_insufficient` (`NEEDS_INFO`),
   whatever the criteria say.
3. Otherwise `criteria_logic`: MET is `APPROVED`; INSUFFICIENT_EVIDENCE is `NEEDS_INFO`; NOT_MET is
   `DENIED` with `criteria_not_met_reason`.
4. Every gate, criterion and node result is reported in every case, with every flag, the conflicts and
   the facts set aside.

## 9. Resolvable onsets (`drop_onset_after_first_care`, ADR 0009)

The first care date is the earliest date of a fact of an `evaluation.episode_care` entry (evidence type
and allowed sources), on or before the request date. An onset value later than it is impossible (the
patient was treated before the pain began), so it is dropped from `symptom_onset` before any leaf runs,
but only when it is later even at its earliest reading: a duration-derived onset is compared minus its
precision (section 2: "1 month" before a note is that date +/- 15 days),
and flagged with the `conflict_flag` of each leaf on `symptom_onset` (ADR 0009 flags a resolvable
conflict too; its `conflicts` entry has `resolved: true`). If every onset value would be dropped, none
is.

## 10. Denials before the first report (`drop_denials_before_first_report`)

For an evidence type that keeps denials (`present` includes false), a denial dated before the
earliest documented (present) fact covering its side is the finding's onset, not a conflict: it is
dropped before any leaf runs. Sides compare as section 6.4 groups them (by first word, so "left leg"
is "left"); a present fact with no side or a bilateral one covers every side, and a denial with no
side or a bilateral one is covered only by such a fact. Undated denials are kept.

## Implementation

`agent/criteria/engine.py` (`evaluate(policy, facts, request_date, chart, parameters, request_order)`)
implements this page, `agent/criteria/derive.py` section 5 and `agent/criteria/match.py` section 3;
`tests/test_policy_engine.py` checks each rule on hand-made charts (including every finding of the
engine review), and `tests/test_engine_oracle.py` checks the engine against the answer key on the 16
dev cases (local fixtures in `data/engine_oracle/`, built with `scripts/build_engine_oracle.py`;
the test skips without them).
