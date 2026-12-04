"""Deterministic facts from structured FHIR resources (docs/design/extractor.md, s3 path 1).

No LLM: exact by construction, free, and the only path for FHIR-only evidence (a lab nobody wrote
about). Each fact cites its resource (`source.kind = "resource"`) and quotes a canonical rendering of
the value, which `verify_resource_fact` re-renders to check.

The extractor reports what the chart records; which of these count for a criterion is the policy
engine's call (decision 3).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from agent.extraction import codes
from agent.extraction.chart import Chart, _ref_id, day, practitioner, resolve, text_of

WEIGHT_WINDOW_DAYS = 730  # a weight trend needs a baseline from before the episode
ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"
SNOMED = "http://snomed.info/sct"
# Conditions worth reporting from the base record, by name (Synthea's own codes are not in the
# verified table): cancers, immune and inflammatory disease, demyelinating disease, infection
# sources, drug use, bone disease, injuries, transplant.
HISTORY_WORDS = re.compile(
    r"cancer|carcinoma|neoplasm|malignan|lymphoma|leukemia|myeloma|sarcoma|metasta|rheumatoid|"
    r"lupus|ankylosing|multiple sclerosis|amyotrophic|\bHIV\b|immunodeficiency|transplant|paget|"
    r"osteomyelitis|infection|sepsis|abscess|drug|opioid|substance|fracture|injury|"
    r"spondyl|stenosis|herniat|radiculopathy", re.IGNORECASE)
IMMUNOSUPPRESSANTS = re.compile(r"tacrolimus|methotrexate|prednisone|prednisolone|cyclosporine|"
                                r"mycophenolate|azathioprine|sirolimus", re.IGNORECASE)


def _coding(r: dict, field: str = "code") -> list[dict]:
    return (r.get(field) or {}).get("coding", [])


def _codes_of(r: dict, field: str = "code") -> set[str]:
    return {c.get("code") for c in _coding(r, field)}


def _fact(kind: str, value: dict, resource: dict, path: str, quote: str) -> dict:
    return {"type": kind, "value": value,
            "source": {"kind": "resource", "resource_id": f"{resource['resourceType']}/{resource['id']}",
                       "path": path},
            "quote": quote}


def _when(r: dict) -> date | None:
    for key in ("effectiveDateTime", "performedDateTime", "authoredOn", "onsetDateTime",
                "recordedDate", "date", "issued"):
        if r.get(key):
            return day(r[key])
    for key in ("period", "performedPeriod", "effectivePeriod"):
        if r.get(key, {}).get("start"):
            return day(r[key]["start"])
    return None


def render(fact_type: str, value: dict) -> str:
    """The canonical quote for a resource fact (also used to verify it)."""
    v = value
    if fact_type in ("lab", "vital", "pain_score"):
        flag = f" ({v['flag']})" if v.get("flag") else ""
        number = f"{v['number']:g}" if v.get("number") is not None else "no value"
        return f"{v['test']} {number} {v.get('unit') or ''}".rstrip() + f"{flag} on {v['date']}"
    if fact_type == "red_flag":
        detail = f", {v['detail']}" if v.get("detail") else ""
        grade = f" {v['number']:g}" if v.get("number") is not None else ""
        state = "present" if v.get("present") else "absent"
        return f"exam: {v['text']}{grade}{detail} ({state}) on {v['date']}"
    if fact_type in ("evaluation", "rehab_visit"):
        who = ", ".join(x for x in (v.get("credential"), v.get("specialty")) if x)
        return f"{v['text']} on {v['date']}" + (f" ({who})" if who else "")
    if fact_type == "medication_trial":
        end = f" to {v['end']}" if v.get("end") else ""
        return f"{v['drug']} {v.get('sig') or ''}".rstrip() + f", {v['status']}, from {v['date']}{end}"
    if fact_type in ("history", "symptom_onset", "injury"):
        until = f", abated {v['abated']}" if v.get("abated") else ""
        return f"{v['text']} ({v.get('status') or 'unknown status'}), onset {v['date']}{until}"
    if fact_type == "procedure":
        return f"{v['text']} on {v['date']}"
    if fact_type == "imaging":
        return f"{v['text']} on {v['date']}: {v['conclusion']}"
    if fact_type == "order":
        dx = f"; reason codes {', '.join(v['reason_codes'])}" if v.get("reason_codes") else ""
        dx += (f"; diagnoses {', '.join(v['diagnosis_codes'])}" if v.get("diagnosis_codes")
               else "")
        dx += (f"; SNOMED {', '.join(v['diagnosis_snomed'])}" if v.get("diagnosis_snomed")
               else "")
        who = ", ".join(x for x in (v.get("credential"), v.get("specialty")) if x)
        # every value field is in the canonical quote, so verify_resource_fact checks it
        name = v.get("practitioner") or ""
        ref = f" [{v['practitioner_id']}]" if v.get("practitioner_id") else ""
        by = (f"{name} ({who})" if name and who else name or who) or "unknown orderer"
        return f"order CPT {v['cpt']} on {v['date']} by {by}{ref}{dx}"
    return v.get("text") or ""


def verify_resource_fact(chart: Chart, fact: dict) -> bool:
    """A resource fact is valid if its resource exists in the chart and re-renders to its quote."""
    return (fact["source"]["resource_id"] in chart.resources
            and render(fact["type"], fact["value"]) == fact["quote"])


def extract(chart: Chart) -> list[dict]:
    facts: list[dict] = []
    order_date, end = chart.order_date, chart.window_end
    since = (order_date - timedelta(days=365)) if order_date else None
    recent = (lambda d: since is None or (d is not None and since <= d <= end))

    loinc = codes.table()["loinc"]
    lab_codes = codes.codes("loinc", codes.LABS)
    temp, weight, pain = (loinc[k]["code"] for k in ("body_temperature", "body_weight", "pain_score"))
    cpt = codes.table()["cpt"]
    surgery = codes.codes("cpt", codes.SPINE_SURGERY + codes.INJECTIONS)
    rehab = {**{c: "physical therapy" for c in codes.codes("cpt", codes.PT)},
             **{c: "chiropractic" for c in codes.codes("cpt", codes.CHIRO)}}
    back_pain = codes.back_pain_codes()
    history_codes, injury_codes = codes.history_codes(), codes.injury_codes()

    def add(kind, value, resource, path):
        facts.append(_fact(kind, value, resource, path, render(kind, value)))

    for r in chart.of_type("Observation"):
        d, obs = _when(r), _codes_of(r)
        q = r.get("valueQuantity") or {}
        cats = {c.get("code") for cat in r.get("category", []) for c in cat.get("coding", [])}
        base = {"date": d.isoformat() if d else None, "number": q.get("value"), "unit": q.get("unit")}
        if obs & set(lab_codes) and recent(d):
            flag = text_of((r.get("interpretation") or [None])[0]) or None
            rng = (r.get("referenceRange") or [{}])[0]
            add("lab", {**base, "test": lab_codes[next(iter(obs & set(lab_codes)))].upper()
                        .replace("ALKALINE_PHOSPHATASE", "ALP"), "flag": flag,
                        "low": rng.get("low", {}).get("value"), "high": rng.get("high", {}).get("value")},
                r, "valueQuantity")
        elif temp in obs and recent(d) and q:
            add("vital", {**base, "test": "temperature"}, r, "valueQuantity")
        elif weight in obs and q and d and order_date and \
                order_date - timedelta(days=WEIGHT_WINDOW_DAYS) <= d <= end:
            add("vital", {**base, "test": "body weight"}, r, "valueQuantity")
        elif pain in obs and recent(d) and q:
            add("pain_score", {**base, "test": "pain score", "unit": "/10"}, r, "valueQuantity")
        elif "exam" in cats:
            note = " ".join(n.get("text", "") for n in r.get("note", []))
            detail = note.split("detail:", 1)[1].strip() if "detail:" in note else None
            present = r.get("valueBoolean", True) if "valueInteger" not in r else True
            add("red_flag", {"date": d.isoformat() if d else None, "text": text_of(r.get("code")),
                             "number": r.get("valueInteger"), "detail": detail, "present": present,
                             "subject": "patient", "temporality": "current"},
                r, "valueInteger" if "valueInteger" in r else "valueBoolean")

    rehab_encounters = set()
    for r in chart.of_type("Procedure"):
        d, pc = _when(r), _codes_of(r)
        iso = d.isoformat() if d else None
        if pc & set(rehab) and recent(d):
            enc = resolve(chart, r.get("encounter"))
            if enc:
                rehab_encounters.add(enc["id"])
            name, cred, spec = practitioner(chart, ((enc or {}).get("participant") or [{}])[0]
                                            .get("individual"))
            add("rehab_visit", {"date": iso, "text": f"{rehab[next(iter(pc & set(rehab)))]} visit "
                                f"({text_of(r.get('code'))[:60]})", "therapy":
                                rehab[next(iter(pc & set(rehab)))], "credential": cred,
                                "specialty": spec}, r, "code")
        elif pc & set(surgery):
            level = text_of((r.get("bodySite") or [None])[0]) or None
            add("procedure", {"date": iso, "text": text_of(r.get("code")), "level": level,
                              "procedure": surgery[next(iter(pc & set(surgery)))],
                              "temporality": "historical" if d and order_date and
                              (order_date - d).days > 365 else "current"}, r, "code")

    for r in chart.of_type("Encounter"):
        d = _when(r)
        if r["id"] in rehab_encounters or not recent(d):
            continue
        name, cred, spec = practitioner(chart, (r.get("participant") or [{}])[0].get("individual"))
        cls = (r.get("class") or {}).get("code")
        service = (r.get("serviceType") or {}).get("text") or text_of((r.get("type") or [None])[0])
        add("evaluation", {"date": d.isoformat() if d else None, "text": service or "encounter",
                           "encounter_class": cls, "credential": cred, "specialty": spec,
                           "practitioner": name}, r, "serviceType")

    for r in chart.of_type("Condition"):
        d, cc = _when(r), _codes_of(r)
        label = text_of(r.get("code"))
        status = text_of(r.get("clinicalStatus")) or None
        value = {"date": d.isoformat() if d else None, "text": label, "status": status,
                 "abated": (r.get("abatementDateTime") or "")[:10] or None,
                 "codes": sorted(c for c in cc if c), "subject": "patient",
                 "temporality": "current" if (status or "").lower() == "active" else "historical"}
        if cc & back_pain:
            add("symptom_onset", value, r, "onsetDateTime")
        elif recent(d) and (cc & injury_codes
                            or re.search(r"injury|fracture", label, re.IGNORECASE)):
            add("injury", value, r, "code")
        elif cc & history_codes or HISTORY_WORDS.search(label):
            add("history", value, r, "code")

    for r in chart.of_type("MedicationRequest"):
        d = _when(r)
        med = r.get("medicationCodeableConcept")
        if med is None:  # Synthea sometimes links a Medication resource instead
            med = (resolve(chart, r.get("medicationReference")) or {}).get("code")
        drug = text_of(med)
        immuno = bool(IMMUNOSUPPRESSANTS.search(drug))
        if not (recent(d) or r.get("status") == "active" or immuno):
            continue
        period = (r.get("dispenseRequest") or {}).get("validityPeriod") or {}
        _, cred, spec = practitioner(chart, r.get("requester"))
        add("medication_trial", {
            "date": d.isoformat() if d else None, "drug": drug,
            "sig": " ".join(x.get("text", "") for x in r.get("dosageInstruction", [])) or None,
            "status": r.get("status"), "end": (period.get("end") or "")[:10] or None,
            "patient_reported": bool(r.get("reportedBoolean")), "credential": cred,
            "specialty": spec, "immunosuppressant": immuno}, r,
            "medicationCodeableConcept" if "medicationCodeableConcept" in r else "medicationReference")

    for r in chart.of_type("DiagnosticReport"):
        cats = {c.get("code") for cat in r.get("category", []) for c in cat.get("coding", [])}
        if "RAD" not in cats or not r.get("conclusion"):
            continue
        d = _when(r)
        add("imaging", {"date": d.isoformat() if d else None, "text": text_of(r.get("code")),
                        "conclusion": r["conclusion"]}, r, "conclusion")

    mri_cpt = {code for code in ("72148", "72149", "72158") if code in cpt}
    for r in chart.of_type("ServiceRequest"):
        if not _codes_of(r) & mri_cpt:
            continue
        name, cred, spec = practitioner(chart, r.get("requester"))
        reason = sorted(c.get("code") for rc in r.get("reasonCode", []) for c in rc.get("coding", []))
        # the order's diagnoses: Conditions it links (reasonReference), e.g. low back pain M54.50.
        # diagnosis_codes holds ICD-10-CM only (what a PA request carries); SNOMED goes apart.
        linked = [resolve(chart, ref) for ref in r.get("reasonReference", [])]
        codings = [c for cond in linked if cond for c in _coding(cond) if c.get("code")]
        icd = sorted({c["code"] for c in codings if c.get("system") == ICD10CM})
        snomed = sorted({c["code"] for c in codings if c.get("system") == SNOMED})
        # only a reference that resolves to a Practitioner in this chart (not a conditional
        # Practitioner?identifier=... or a PractitionerRole requester)
        ref = (r.get("requester") or {}).get("reference", "")
        requester = _ref_id(ref) if ref.startswith(("Practitioner/", "urn:uuid:")) else ""
        if requester and f"Practitioner/{requester}" not in chart.resources:
            requester = ""
        add("order", {"date": (_when(r) or date.min).isoformat(), "cpt": next(iter(_codes_of(r) & mri_cpt)),
                      "reason_codes": reason, "diagnosis_codes": icd, "diagnosis_snomed": snomed,
                      "credential": cred, "specialty": spec, "practitioner": name or None,
                      "practitioner_id": f"Practitioner/{requester}" if requester else None},
            r, "code")
    return facts
