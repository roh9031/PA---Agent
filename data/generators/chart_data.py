"""chart_data: the concrete chart evidence fhir_builder injects for criteria 3-10, and the link rule.

A spec's `findings` are what the answer key (ground_truth.py) reads; `chart_data` is what the builder
writes into the chart. The link rule keeps them in sync in both directions, so the chart never shows
evidence the answer key does not see and the answer key never relies on FHIR evidence that is not there:

- every finding with documented_in "fhir" that is chart evidence (CHART_BACKED) needs a chart_data item
  that backs it: on the same day for labs, vitals, imaging, procedures and injuries, or on a day inside
  the item's span for history conditions (onset onward) and background medications (start to end);
- every chart_data item that shows a finding (a high ESR, a fever, a >= 5% weight loss, unexplained
  unless the spec lists weight_loss_explained that day, an imaging
  `shows` entry, a history condition, a procedure, an injury, an ongoing immunosuppressant) needs that
  finding listed with documented_in "fhir" on such a day;
- exam findings (EXAM) are recorded as exam Observations at an in-person visit, as before;
- suspicions and symptoms (NOTES_ONLY) cannot be documented in FHIR: the note writer puts them in notes.

A history entry with `from_base` (a curated confounder category, FROM_BASE) points at the base
patient's own Synthea Condition instead of injecting one; it needs that category in
base_patient.allowed_confounders, and the builder checks it against the real onset.

Normal results (a normal ESR, an afebrile temperature, stable weight, an imaging study whose `shows` is
empty) back nothing and are allowed as distractors. ground_truth.py ignores chart_data.

Pure functions of the spec only (no base bundle), so `link_problems` runs on an author's branch:
scripts/validate_schemas.py calls it for every spec. Checks that need the base bundle (dates before the
patient's birth, the weight baseline) are in fhir_builder.
"""

from __future__ import annotations

FEVER_CELSIUS = 38.0
WEIGHT_LOSS_PERCENT = 5.0  # a reading at least this far below baseline shows weight loss
# A weight loss is unexplained unless the spec documents its cause (ADR 0010): then the same reading
# shows weight_loss_explained, which maps to no criterion.
EXPLAINED_WEIGHT_LOSS = "weight_loss_explained"

# finding -> chart_data kinds that can back it when it is documented in FHIR
CHART_BACKED = {
    "elevated_esr": ("labs",),
    "fever": ("vitals",),
    "unexplained_weight_loss": ("vitals",),
    "weight_loss_explained": ("vitals",),
    "cancer_history": ("history",),
    "suspected_inflammatory_process": ("history",),
    "suspected_demyelinating_process": ("history",),
    "immunosuppression": ("history", "background_meds"),
    "iv_drug_use_or_other_infection_source": ("history",),
    "pagets_disease": ("history", "imaging"),
    "prior_lumbar_surgery": ("procedures",),
    "recent_spinal_surgery": ("procedures",),
    "recent_invasive_procedure": ("procedures",),
    "lumbar_trauma": ("injuries",),
    "radiologic_spondylolysis_or_spondylolisthesis": ("imaging",),
    "radiologic_spinal_stenosis": ("imaging",),
    "spinal_cyst_or_mass": ("imaging",),
    "schmorls_node_followup": ("imaging",),
    "positive_bone_scan_or_suspicious_lesion": ("imaging",),
    "hardware_failure_concern": ("imaging",),
}
EXAM = {
    "urinary_urgency_frequency_retention_or_overflow", "urinary_symptoms_non_neurologic",
    "fecal_incontinence", "spasticity", "sensory_loss_severe_persistent_or_progressive",
    "muscle_weakness", "asymmetric_reflexes", "clonus", "pathologic_reflexes", "gait_abnormality",
    "antalgic_gait", "cauda_equina_syndrome", "saddle_anesthesia",
    "wide_based_gait_or_abnormal_romberg", "pain_worse_standing_or_extension",
}
# How a FHIR exam Observation records each exam finding: (verified SNOMED key or None, clinical
# text), by finding and then by detail (None = no detail in the spec). The spec's finding names are
# the answer key's categories; they never appear in a built bundle (the agent must not see them).
# Where no single SNOMED finding fits, the Observation carries text only.
_URINARY = {
    None: (None, "Urinary urgency and frequency"),
    "urgency": ("exam_urinary_urgency", "Urinary urgency"),
    "frequency": ("exam_urinary_frequency", "Increased urinary frequency"),
    "retention": ("exam_urinary_retention", "Urinary retention"),
    "overflow_incontinence": ("exam_overflow_incontinence", "Overflow incontinence of urine"),
}
EXAM_RECORD = {
    # the Observation records the symptom; whether its cause is neurological (ADR 0008) is the
    # chart's other evidence (a UTI, a diuretic, ...), never a label on the symptom itself
    "urinary_urgency_frequency_retention_or_overflow": _URINARY,
    "urinary_symptoms_non_neurologic": _URINARY,
    "fecal_incontinence": {None: ("exam_fecal_incontinence", "Incontinence of feces")},
    "spasticity": {None: ("exam_spasticity", "Spasticity of lower extremities")},
    "sensory_loss_severe_persistent_or_progressive": {
        None: ("exam_hypoesthesia", "Decreased sensation, lower extremity"),
        "l4_dermatome": ("exam_hypoesthesia", "Decreased sensation in L4 dermatome"),
        "l5_dermatome": ("exam_hypoesthesia", "Decreased sensation in L5 dermatome"),
        "s1_dermatome": ("exam_hypoesthesia", "Decreased sensation in S1 dermatome"),
        "multidermatomal": ("exam_hypoesthesia",
                            "Decreased sensation in multiple lumbosacral dermatomes"),
    },
    "muscle_weakness": {  # the MRC grade is the Observation's valueInteger
        None: ("exam_muscle_weakness", "Lower extremity strength (MRC grade)"),
        "ankle_dorsiflexion": ("exam_muscle_weakness", "Ankle dorsiflexion strength (MRC grade)"),
        "great_toe_extension": ("exam_muscle_weakness", "Great toe extension strength (MRC grade)"),
        "ankle_plantarflexion": ("exam_muscle_weakness",
                                 "Ankle plantarflexion strength (MRC grade)"),
        "knee_extension": ("exam_muscle_weakness", "Knee extension strength (MRC grade)"),
        "hip_flexion": ("exam_muscle_weakness", "Hip flexion strength (MRC grade)"),
    },
    "asymmetric_reflexes": {
        None: (None, "Deep tendon reflexes unequal side to side"),
        "patellar_hyporeflexia": ("exam_decreased_reflex", "Patellar reflex diminished on one side"),
        "achilles_hyporeflexia": ("exam_decreased_reflex", "Achilles reflex diminished on one side"),
        "patellar_hyperreflexia": ("exam_hyperreflexia", "Patellar reflex brisk on one side"),
        "achilles_hyperreflexia": ("exam_hyperreflexia", "Achilles reflex brisk on one side"),
    },
    "clonus": {None: ("exam_clonus", "Clonus present")},
    "pathologic_reflexes": {
        None: (None, "Upper motor neuron reflex sign present"),
        "babinski": ("exam_extensor_plantar", "Babinski sign positive (extensor plantar response)"),
        "chaddock": ("exam_chaddock", "Chaddock sign positive"),
        "oppenheim": ("exam_oppenheim", "Oppenheim sign positive"),
        "grasp": (None, "Grasp reflex present"),
        "hoffmann": ("exam_hoffmann", "Hoffmann sign positive"),
    },
    "gait_abnormality": {
        None: ("exam_abnormal_gait", "Abnormal gait"),
        "ataxic": ("exam_ataxic_gait", "Ataxic gait"),
        "steppage_foot_drop": ("exam_foot_drop_gait", "Steppage gait (foot drop)"),
        "spastic": ("exam_spastic_gait", "Spastic gait"),
        "wide_based": ("exam_abnormal_gait", "Wide-based gait"),
    },
    "antalgic_gait": {None: ("exam_antalgic_gait", "Antalgic gait")},
    "cauda_equina_syndrome": {None: ("exam_cauda_equina", "Cauda equina syndrome")},
    "saddle_anesthesia": {None: ("exam_saddle_numbness", "Numbness of saddle area")},
    "wide_based_gait_or_abnormal_romberg": {None: ("exam_romberg_positive",
                                                   "Romberg sign positive, wide-based stance")},
    "pain_worse_standing_or_extension": {
        None: (None, "Low back pain worse with standing and lumbar extension")},
}


def exam_record(finding: str, detail: str | None) -> tuple[str | None, str]:
    """(SNOMED key or None, clinical text) for a FHIR exam Observation of this finding."""
    by_detail = EXAM_RECORD[finding]
    return by_detail.get(detail, by_detail[None])


def finding_name_leaks(bundle: dict, snomed: dict) -> list[str]:
    """Display or text strings in a bundle that carry a spec finding name (the answer key's
    categories), e.g. "pain_worse_standing_or_extension" or "pain worse standing or extension".
    Checked for every multi-word name, as written and with spaces; single words ("clonus", "fever")
    are ordinary clinical words. A string that is exactly the verified SNOMED display of an exam
    code ("Antalgic gait", "Muscle weakness", "Cauda equina syndrome") is a real clinical term, not
    a leak. `snomed` is verified_codes.json's snomed table."""
    names = [n for n in (*CHART_BACKED, *EXAM, *NOTES_ONLY) if "_" in n]
    forms = [(n, f) for n in names for f in (n, n.replace("_", " "))]
    allowed = {snomed[k]["display"].lower() for rows in EXAM_RECORD.values()
               for k, _ in rows.values() if k}
    found: list[str] = []

    def walk(o, where: str) -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("display", "text") and isinstance(v, str):
                    low = v.lower()
                    if low not in allowed:
                        found.extend(f"{where}.{k}: {v!r} names {n}" for n, f in forms if f in low)
                elif k != "content":  # DocumentReference note text is not display text
                    walk(v, where)
        elif isinstance(o, list):
            for v in o:
                walk(v, where)

    for e in bundle.get("entry", []):
        r = e.get("resource", {})
        walk(r, f"{r.get('resourceType')}/{r.get('id')}")
    return found


NOTES_ONLY = {
    "suspected_malignancy", "suspected_spinal_infection", "significant_new_postop_symptoms",
    "postop_complication_affecting_adls", "neurogenic_claudication",
}

# Each test: verified LOINC key, UCUM unit, reference range (by sex where it differs), finding shown
# when above the range. Reference ranges are typical adult values (clinical texture, not codes).
LABS = {
    "esr": {"unit": "mm/h", "range": {"male": (0, 15), "female": (0, 20)}, "high": "elevated_esr"},
    "crp": {"unit": "mg/L", "range": (0, 10), "high": None},
    "alkaline_phosphatase": {"unit": "U/L", "range": (44, 147), "high": None},
    "wbc": {"unit": "10*3/uL", "range": (4.5, 11.0), "high": None},
}
VITALS = {"body_temperature": {"unit": "Cel"}, "body_weight": {"unit": "kg"}}

# study -> verified CPT key, DICOM modality, display name
IMAGING = {
    "xray_lumbar": ("xray_lumbar", "DX", "XR lumbar spine, 2-3 views"),
    "ct_lumbar": ("ct_lumbar", "CT", "CT lumbar spine without contrast"),
    "mri_lumbar": ("72148", "MR", "MRI lumbar spine without contrast"),
    "bone_scan": ("bone_scan", "NM", "Whole-body bone scan"),
    "spect": ("spect", "NM", "SPECT, single area"),
}
IMAGING_SHOWS = {f for f, kinds in CHART_BACKED.items() if "imaging" in kinds}

# condition -> (verified code system, key), finding it shows, asserting specialty, persists after
# resolution (history of cancer stays history), sex it requires
HISTORY = {
    "breast_cancer": (("icd10cm", "breast_cancer"), "cancer_history", "oncology", True, "female"),
    "prostate_cancer": (("icd10cm", "prostate_cancer"), "cancer_history", "oncology", True, "male"),
    "lung_cancer": (("icd10cm", "lung_cancer"), "cancer_history", "oncology", True, None),
    "multiple_myeloma": (("icd10cm", "multiple_myeloma"), "cancer_history", "oncology", True, None),
    "rheumatoid_arthritis": (("icd10cm", "rheumatoid_arthritis"), "suspected_inflammatory_process",
                             "rheumatology", True, None),
    "lupus": (("icd10cm", "lupus"), "suspected_inflammatory_process", "rheumatology", True, None),
    "ankylosing_spondylitis": (("icd10cm", "ankylosing_spondylitis"),
                               "suspected_inflammatory_process", "rheumatology", True, None),
    "multiple_sclerosis": (("icd10cm", "multiple_sclerosis"), "suspected_demyelinating_process",
                           "neurology", True, None),
    "als": (("icd10cm", "als"), "suspected_demyelinating_process", "neurology", True, None),
    "hiv": (("icd10cm", "hiv"), "immunosuppression", "pcp", True, None),
    "pagets_disease": (("icd10cm", "pagets_disease"), "pagets_disease", "pcp", True, None),
    "urinary_tract_infection": (("icd10cm", "urinary_tract_infection"),
                                "iv_drug_use_or_other_infection_source", "pcp", False, None),
    "iv_drug_use": (("snomed", "iv_drug_use"), "iv_drug_use_or_other_infection_source", "pcp",
                    True, None),
}

# history.from_base: a curated confounder category (config/confounders.yaml) whose Condition already
# exists in the base Synthea record -> the finding it shows. Nothing is injected; the onset is the
# earliest matching base Condition's (the builder resolves it and fails if there is none).
FROM_BASE = {"cancer": "cancer_history", "rheumatoid_arthritis": "suspected_inflammatory_process",
             "hiv": "immunosuppression", "immunosuppressant": "immunosuppression"}
UNKNOWN_ONSET = 10**6  # from_base onset before the base bundle is read: any finding day can match

# procedure -> verified CPT key, finding(s) it shows, performing specialty, days in hospital,
# surgery? (operative note) or injection (procedure note)
PROCEDURES = {
    "lumbar_laminectomy": ("lumbar_laminectomy", ("prior_lumbar_surgery", "recent_spinal_surgery"),
                           "spine_surgery", 1, True),
    "lumbar_discectomy": ("lumbar_discectomy", ("prior_lumbar_surgery", "recent_spinal_surgery"),
                          "spine_surgery", 1, True),
    "lumbar_fusion": ("lumbar_fusion", ("prior_lumbar_surgery", "recent_spinal_surgery"),
                      "spine_surgery", 3, True),
    "lumbar_epidural_injection": ("lumbar_epidural_injection", ("recent_invasive_procedure",),
                                  "pain_management", 0, False),
    "lumbar_transforaminal_injection": ("lumbar_transforaminal_injection",
                                        ("recent_invasive_procedure",), "pain_management", 0,
                                        False),
}
INJURIES = {"lower_back_injury": "lower_back_injury", "lumbar_fracture": "lumbar_fracture"}
MECHANISMS = {"fall": "Fall", "fall_from_height": "Fall from height",
              "motor_vehicle_collision": "Motor vehicle collision",
              "sports_injury": "Sports injury", "assault": "Assault"}

# background medication drug -> prescribing specialty. All are immunosuppressants: an ongoing one shows
# immunosuppression.
BACKGROUND_DRUGS = {"tacrolimus": "other", "methotrexate": "rheumatology", "prednisone": "pcp"}


def lab_range(test: str, sex: str) -> tuple[float, float]:
    r = LABS[test]["range"]
    return r[sex] if isinstance(r, dict) else r


def _drug(name: str) -> str:
    return name.split(" ", 1)[0].lower()


def shows(spec: dict, base_onsets: dict[str, int] | None = None) -> list[tuple]:
    """Every finding the spec's chart_data shows: (finding, kind, latest day, earliest day, what),
    where the finding must be dated inside [latest, earliest] days before request (a single day for
    point-in-time items). Labs whose range depends on sex need a fixed base_patient.sex.
    `base_onsets` (from_base category -> onset days before request) comes from the builder; without
    it a from_base history spans every day."""
    cd, out = spec.get("chart_data") or {}, []
    sex = spec["base_patient"]["sex"]
    for lab in cd.get("labs", []):
        finding = LABS[lab["test"]]["high"]
        if finding and sex != "any" and lab["value"] > lab_range(lab["test"], sex)[1]:
            d = lab["days_before_request"]
            out.append((finding, "labs", d, d, f"{lab['test']} {lab['value']} (high)"))
    for v in cd.get("vitals", []):
        d = v["days_before_request"]
        if v["vital"] == "body_temperature" and v.get("value", 0) >= FEVER_CELSIUS:
            out.append(("fever", "vitals", d, d, f"temperature {v['value']} C"))
        if v["vital"] == "body_weight" and v.get("change_percent", 0) <= -WEIGHT_LOSS_PERCENT:
            explained = any(f["finding"] == EXPLAINED_WEIGHT_LOSS and f["days_before_request"] == d
                            for f in spec["findings"])
            out.append((EXPLAINED_WEIGHT_LOSS if explained else "unexplained_weight_loss", "vitals",
                        d, d, f"weight {v['change_percent']}% from baseline"))
    for im in cd.get("imaging", []):
        d = im["days_before_request"]
        out += [(f, "imaging", d, d, f"{im['study']} shows {f}") for f in im["shows"]]
    for h in cd.get("history", []):
        if "from_base" in h:
            onset = (base_onsets or {}).get(h["from_base"], UNKNOWN_ONSET)
            out.append((FROM_BASE[h["from_base"]], "history", 0, onset,
                        f"base {h['from_base']} history"))
            continue
        _, finding, _, persists, _ = HISTORY[h["condition"]]
        end = 0 if persists else h.get("resolved_days_before_request", 0)
        out.append((finding, "history", end, h["onset_days_before_request"], h["condition"]))
    for m in cd.get("background_meds", []):
        if m.get("end_days_before_request") is None:  # ongoing at the request
            out.append(("immunosuppression", "background_meds", 0, m["start_days_before_request"],
                        m["name"]))
    for p in cd.get("procedures", []):
        d = p["days_before_request"]
        out.append((PROCEDURES[p["procedure"]][1], "procedures", d, d, p["procedure"]))
    for inj in cd.get("injuries", []):
        d = inj["days_before_request"]
        out.append(("lumbar_trauma", "injuries", d, d, inj["injury"]))
    return out


def _backers(spec: dict, base_onsets: dict[str, int] | None = None) -> list[tuple]:
    """Items that can back a FHIR finding: (finding, kind, latest day, earliest day). Like `shows`,
    plus ended immunosuppressant courses, which may back immunosuppression but don't require it."""
    out = []
    for finding, kind, lo, hi, _ in shows(spec, base_onsets):
        for f in (finding if isinstance(finding, tuple) else (finding,)):
            out.append((f, kind, lo, hi))
    for m in (spec.get("chart_data") or {}).get("background_meds", []):
        if m.get("end_days_before_request") is not None:
            out.append(("immunosuppression", "background_meds", m["end_days_before_request"],
                        m["start_days_before_request"]))
    return out


def link_problems(spec: dict, base_onsets: dict[str, int] | None = None) -> list[str]:
    """Problems with the spec's findings vs chart_data (empty = consistent). See the module doc.
    The builder passes `base_onsets` to check from_base history against the real onset."""
    cd = spec.get("chart_data") or {}
    problems = []
    fhir = [f for f in spec["findings"] if "fhir" in f.get("documented_in", [])]
    sex = spec["base_patient"]["sex"]

    for f in fhir:
        name, d = f["finding"], f["days_before_request"]
        if name in NOTES_ONLY:
            problems.append(f"finding {name} is a suspicion or symptom: it cannot be documented in "
                            "FHIR; use documented_in [\"note\"]")
        elif name in CHART_BACKED:
            kinds = CHART_BACKED[name]
            if not any(b[0] == name and b[2] <= d <= b[3] for b in _backers(spec, base_onsets)):
                problems.append(f"finding {name} ({d} days before request) is documented in FHIR "
                                f"but no chart_data {' or '.join(kinds)} item shows it on that day")

    for finding, kind, lo, hi, what in shows(spec, base_onsets):
        options = finding if isinstance(finding, tuple) else (finding,)
        if not any(f["finding"] in options and lo <= f["days_before_request"] <= hi for f in fhir):
            span = (f"{lo}" if lo == hi else f"{lo}-{hi}" if hi < UNKNOWN_ONSET
                    else f"{lo} or more")
            problems.append(f"chart_data {kind} {what} shows {' or '.join(options)}: list it in "
                            f"findings with documented_in \"fhir\", {span} days before request")

    for f in spec["findings"]:
        if f["finding"] != EXPLAINED_WEIGHT_LOSS:
            continue
        if "note" not in f.get("documented_in", ["note"]):
            problems.append("finding weight_loss_explained needs documented_in \"note\": the notes "
                            "must state the cause, or the weight loss reads as unexplained")
        if any(g["finding"] == "unexplained_weight_loss"
               and g["days_before_request"] == f["days_before_request"] for g in spec["findings"]):
            problems.append(f"findings list both unexplained_weight_loss and weight_loss_explained "
                            f"on day {f['days_before_request']}: choose one")
    if any(LABS[lab["test"]]["high"] for lab in cd.get("labs", [])) and sex == "any":
        problems.append("chart_data labs with a sex-specific reference range (esr) need "
                        "base_patient.sex male or female")
    for h in cd.get("history", []):
        if "from_base" in h:
            if h["from_base"] not in spec["base_patient"]["allowed_confounders"]:
                problems.append(f"chart_data history from_base {h['from_base']} needs "
                                f"{h['from_base']!r} in base_patient.allowed_confounders")
            continue
        need = HISTORY[h["condition"]][4]
        if need and sex != need:
            problems.append(f"chart_data history {h['condition']} needs base_patient.sex {need}")
        resolved = h.get("resolved_days_before_request")
        if resolved is not None and resolved >= h["onset_days_before_request"]:
            problems.append(f"chart_data history {h['condition']}: resolved_days_before_request must "
                            "be smaller (later) than onset_days_before_request")
    for m in cd.get("background_meds", []):
        if _drug(m["name"]) not in BACKGROUND_DRUGS:
            problems.append(f"chart_data background_meds {m['name']!r}: only "
                            f"{sorted(BACKGROUND_DRUGS)} are supported")
        end = m.get("end_days_before_request")
        if end is not None and end > m["start_days_before_request"]:
            problems.append(f"chart_data background_meds {m['name']!r}: ends before it starts")
    conditions = [h.get("condition") or f"from_base {h['from_base']}"
                  for h in cd.get("history", [])]
    problems += [f"chart_data history lists {c} more than once"
                 for c in sorted({c for c in conditions if conditions.count(c) > 1})]
    problems += [f"chart_data background_meds {m['name']!r}: for_condition {m['for_condition']} "
                 "is not in chart_data history" for m in cd.get("background_meds", [])
                 if m.get("for_condition") and m["for_condition"] not in conditions]
    weights = [v for v in cd.get("vitals", []) if v["vital"] == "body_weight"]
    temps = [v for v in cd.get("vitals", []) if v["vital"] == "body_temperature"]
    problems += [f"chart_data vitals body_weight on day {v['days_before_request']} needs "
                 "change_percent (relative to the base patient's last weight)"
                 for v in weights if "change_percent" not in v]
    problems += [f"chart_data vitals body_temperature on day {v['days_before_request']} needs value"
                 for v in temps if "value" not in v]
    return problems
