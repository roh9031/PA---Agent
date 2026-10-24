"""Inject a scenario spec's lumbar-spine resources into its Synthea base bundle.

For each assigned spec, reads data/synthea/pool/<patient_file> and writes data/synthea/built/<case_id>.json
with these resources appended to the base transaction bundle:

- Practitioners (with PractitionerRoles) for the orderer, evaluating specialists and PT/chiropractor,
  with explicit credentials, as conditional creates. An evaluation by the orderer's specialty, or
  chiropractic care by a chiropractor orderer, is done by the orderer.
- Capital Health Plan (payor Organization, conditional) and a commercial Coverage.
- Condition: low back pain (ICD-10-CM M54.50 + SNOMED 279039007); radicular cases also M54.16.
- An Encounter per evaluation; Encounter + Procedure per PT/chiropractic visit (PT: 97162 evaluation on
  the first visit, then 97110; chiropractic: 98940). An Organization for a named rehab facility.
- A MedicationRequest per medication trial, requested by the clinician of the latest evaluation on or
  before its start (linked to that encounter only if on the same day; otherwise by the orderer).
- Observations for pain scores (LOINC 72514-3, shaped like Synthea's) and for findings documented in FHIR.
- A ServiceRequest for the MRI, requested by the orderer.
- Empty DocumentReference slots (documentation.notes_count) for the note writer to fill.

Rules: ids are uuid5(case_id/local key), so rebuilds are identical; every entry has a request block;
every injected resource carries meta.tag urn:pa-agent:tag|injected and urn:pa-agent:case-id|<case_id>;
all dates are computed from mri_request_date. Standard codes come only from config/verified_codes.json
(checked online; see verify_codes.py). The build fails if any non-administrative base resource is
dated after mri_request_date, and every built bundle is validated offline before it is written.

Usage:
    python -m data.generators.fhir_builder [CASE_ID ...]   # default: every assigned spec
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from data.generators.build_patient_index import ADMIN_TYPES, walk_dates

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "data" / "scenarios"
POOL_DIR = ROOT / "data" / "synthea" / "pool"
OUT_DIR = ROOT / "data" / "synthea" / "built"
CODES = Path(__file__).resolve().parent / "config" / "verified_codes.json"

NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/roh9031/PA---Agent/fhir_builder")
TAG_SYSTEM = "urn:pa-agent:tag"
CASE_SYSTEM = "urn:pa-agent:case-id"
LOCAL = {  # local code / identifier systems, used where no standard code was verifiable
    "credential": "urn:pa-agent:credential",
    "finding": "urn:pa-agent:finding",
    "practitioner": "urn:pa-agent:practitioner",
    "practitioner-role": "urn:pa-agent:practitioner-role",
    "organization": "urn:pa-agent:organization",
    "coverage": "urn:pa-agent:coverage",
    "note-slot": "urn:pa-agent:note-slot",
}
LOCAL_CREDENTIALS = {"DC": "Doctor of Chiropractic", "PT": "Physical Therapist"}  # not in v2-0360
PHYSICIAN_CREDENTIALS = {"MD", "DO", "DC"}
SPECIALTY_TEXT = {
    "pcp": "Primary care", "rheumatology": "Rheumatology", "orthopedics": "Orthopedics",
    "pain_management": "Pain management", "neurology": "Neurology", "neurosurgery": "Neurosurgery",
    "physiatry": "Physical medicine and rehabilitation", "emergency_medicine": "Emergency medicine",
    "chiropractic": "Chiropractic", "physical_therapy": "Physical therapy", "other": "Other",
}
FACILITY_NAMES = {
    "cospt_back_neck": "Center for Orthopedic & Sports Physical Therapy (COSPT) Back and Neck Program",
    "tmh_outpatient_rehab": "Tallahassee Memorial Hospital Outpatient Rehab",
    "other_pt_clinic": "Harborview Physical Therapy",
}
PAYOR = {"id": "capital-health-plan", "name": "Capital Health Plan"}
NAMES = [("Alicia", "Moreno"), ("Daniel", "Okafor"), ("Priya", "Raman"), ("Thomas", "Bergstrom"),
         ("Grace", "Whitfield"), ("Marcus", "Delgado"), ("Hannah", "Kowalski"), ("Samuel", "Achebe"),
         ("Laura", "Fitzgerald"), ("Kenji", "Watanabe"), ("Rosa", "Iglesias"), ("Owen", "Lindqvist")]
CONDITIONAL_REF = re.compile(r"^[A-Z][A-Za-z]+\?identifier=[^|\s]+\|\S+$")
MED_NAME = re.compile(r"^(?P<drug>[a-z][a-z ]*?) (?P<strength>\d+(?:\.\d+)? mg)\b\s*(?P<sig>.*)$")


class BuildError(Exception):
    """A spec, base bundle or built bundle that must not be used."""


def load_codes(path: Path = CODES) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def base_dates_after(bundle: dict, request: date) -> list[tuple[str, str]]:
    """(resourceType, date) for non-administrative base resources dated after the request date."""
    late = []
    for e in bundle["entry"]:
        r = e["resource"]
        if r["resourceType"] in ADMIN_TYPES:
            continue
        dates: list[str] = []
        walk_dates(r, None, dates, {})
        late += [(r["resourceType"], d) for d in dates if d > request.isoformat()]
    return late


class Builder:
    def __init__(self, spec: dict, base: dict, codes: dict):
        bp = spec["base_patient"]
        if not (bp["patient_file"] and spec["mri_request_date"]):
            raise BuildError(f"{spec['case_id']}: not assigned; run select_base_patients first")
        self.spec, self.codes, self.case = spec, codes, spec["case_id"]
        self.request = date.fromisoformat(spec["mri_request_date"])
        self.base = base
        patient = next(e for e in base["entry"] if e["resource"]["resourceType"] == "Patient")
        self.patient = {"reference": patient["fullUrl"]}
        self.entries: list[dict] = []
        self.practitioners: dict[str, str] = {}
        self.on_date: dict[date, str] = {}  # first injected encounter on each date

    # --- helpers ---------------------------------------------------------------------------------

    def uid(self, key: str) -> str:
        return str(uuid.uuid5(NAMESPACE, f"{self.case}/{key}"))

    def ref(self, key: str) -> dict:
        return {"reference": f"urn:uuid:{self.uid(key)}"}

    def day(self, days_before: int) -> date:
        return self.request - timedelta(days=days_before)

    @staticmethod
    def at(d: date, time: str = "09:00:00") -> str:
        return f"{d.isoformat()}T{time}+00:00"

    def coding(self, system: str, key: str) -> dict:
        entry = self.codes[system][key]
        return {"system": self.codes["systems"][system], "code": entry["code"],
                "display": entry["display"]}

    def concept(self, system: str, key: str) -> dict:
        c = self.coding(system, key)
        return {"coding": [c], "text": c["display"]}

    def add(self, key: str, resource: dict, *, if_none_exist: str | None = None,
            extra_tags: tuple[dict, ...] = ()) -> dict:
        rid = self.uid(key)
        resource = {"resourceType": resource.pop("resourceType"), "id": rid,
                    "meta": {"tag": [{"system": TAG_SYSTEM, "code": "injected"},
                                     {"system": CASE_SYSTEM, "code": self.case}, *extra_tags]},
                    **resource}
        request = {"method": "POST", "url": resource["resourceType"]}
        if if_none_exist:
            request["ifNoneExist"] = if_none_exist
        self.entries.append({"fullUrl": f"urn:uuid:{rid}", "resource": resource, "request": request})
        return {"reference": f"urn:uuid:{rid}"}

    def encounter_ref(self, d: date) -> dict:
        return {"encounter": {"reference": self.on_date[d]}} if d in self.on_date else {}

    # --- resources -------------------------------------------------------------------------------

    def organization(self, ident: str, name: str) -> dict:
        system = LOCAL["organization"]
        return self.add(f"org-{ident}", {"resourceType": "Organization",
                                         "identifier": [{"system": system, "value": ident}],
                                         "active": True, "name": name},
                        if_none_exist=f"identifier={system}|{ident}")

    def practitioner(self, role: str, credential: str, specialty: str,
                     organization: dict | None = None) -> dict:
        if role in self.practitioners:
            return {"reference": self.practitioners[role]}
        value = f"{self.case}:{role}"
        given, family = NAMES[uuid.UUID(self.uid(role)).int % len(NAMES)]
        if credential in LOCAL_CREDENTIALS:
            qual = {"coding": [{"system": LOCAL["credential"], "code": credential,
                                "display": LOCAL_CREDENTIALS[credential]}], "text": credential}
        else:
            qual = self.concept("v2-0360", credential) | {"text": credential}
        ref = self.add(role, {
            "resourceType": "Practitioner",
            "identifier": [{"system": LOCAL["practitioner"], "value": value}],
            "active": True,
            "name": [{"family": family, "given": [given],
                      **({"prefix": ["Dr."]} if credential in PHYSICIAN_CREDENTIALS else {})}],
            "qualification": [{"code": qual}],
        }, if_none_exist=f"identifier={LOCAL['practitioner']}|{value}")
        self.add(f"{role}-role", {
            "resourceType": "PractitionerRole",
            "identifier": [{"system": LOCAL["practitioner-role"], "value": value}],
            "active": True,
            "practitioner": ref,
            **({"organization": organization} if organization else {}),
            "specialty": [{"text": SPECIALTY_TEXT[specialty]}],
        }, if_none_exist=f"identifier={LOCAL['practitioner-role']}|{value}")
        self.practitioners[role] = ref["reference"]
        return ref

    def orderer(self) -> dict:
        o = self.spec["order"]
        return self.practitioner("orderer", o["orderer_credential"], o["orderer_specialty"])

    def evaluator(self, specialty: str) -> dict:
        if specialty == self.spec["order"]["orderer_specialty"]:
            return self.orderer()
        return self.practitioner(f"eval-{specialty}", "MD", specialty)

    def encounter(self, key: str, d: date, practitioner: dict, service: str,
                  provider: dict | None = None) -> dict:
        ref = self.add(key, {
            "resourceType": "Encounter",
            "status": "finished",
            "class": self.coding("v3-ActCode", "AMB"),
            "type": [self.concept("snomed", "encounter_for_problem")],
            "serviceType": {"text": service},
            "subject": self.patient,
            "participant": [{"individual": practitioner}],
            "period": {"start": self.at(d), "end": self.at(d, "09:30:00")},
            "reasonReference": [self.ref("condition-lbp")],
            **({"serviceProvider": provider} if provider else {}),
        })
        self.on_date.setdefault(d, ref["reference"])
        return ref

    def build(self) -> dict:
        spec, ep = self.spec, self.spec["episode"]
        late = base_dates_after(self.base, self.request)
        if late:
            raise BuildError(f"{self.case}: {len(late)} base resource date(s) after "
                             f"mri_request_date {self.request}, e.g. {late[:3]}")
        onset = self.day(ep["onset_days_before_request"])
        orderer = self.orderer()

        payor = self.organization(PAYOR["id"], PAYOR["name"])
        coverage = self.add("coverage", {
            "resourceType": "Coverage",
            "identifier": [{"system": LOCAL["coverage"], "value": f"{self.case}:chp"}],
            "status": "active",
            "type": self.concept("v3-ActCode", "HIP"),
            "subscriber": self.patient,
            "subscriberId": f"CHP{uuid.UUID(self.uid('coverage')).int % 10**9:09d}",
            "beneficiary": self.patient,
            "relationship": self.concept("subscriber-relationship", "self"),
            "period": {"start": date(self.request.year - 1, 1, 1).isoformat()},
            "payor": [payor],
            "class": [{"type": self.concept("coverage-class", "plan"), "value": "COMMERCIAL",
                       "name": "Capital Health Plan Commercial"}],
        })

        evaluations = sorted(spec["evaluations"], key=lambda e: -e["days_before_request"])
        eval_encounters = []
        for i, ev in enumerate(evaluations):
            d = self.day(ev["days_before_request"])
            prac = self.evaluator(ev["specialty"])
            eval_encounters.append((d, prac, self.encounter(f"eval-{i}", d, prac,
                                                            SPECIALTY_TEXT[ev["specialty"]])))

        first = eval_encounters[0] if eval_encounters else None
        recorded = max(onset, first[0]) if first else onset
        conditions = [self.add("condition-lbp", {
            "resourceType": "Condition",
            "clinicalStatus": self.concept("condition-clinical", "active"),
            "verificationStatus": self.concept("condition-ver-status", "confirmed"),
            "category": [self.concept("condition-category", "encounter-diagnosis")],
            "code": {"coding": [self.coding("icd10cm", "low_back_pain"),
                                self.coding("snomed", "low_back_pain")], "text": "Low back pain"},
            "subject": self.patient,
            **({"encounter": first[2]} if first else {}),
            "onsetDateTime": self.at(onset),
            "recordedDate": self.at(recorded),
        })]
        if ep["pain_type"] in ("radicular", "axial_and_radicular"):
            side = "" if ep["laterality"] == "none" else f", {ep['laterality']}"
            conditions.append(self.add("condition-radiculopathy", {
                "resourceType": "Condition",
                "clinicalStatus": self.concept("condition-clinical", "active"),
                "verificationStatus": self.concept("condition-ver-status", "confirmed"),
                "category": [self.concept("condition-category", "encounter-diagnosis")],
                "code": {"coding": [self.coding("icd10cm", "lumbar_radiculopathy")],
                         "text": f"Lumbar radiculopathy{side}"},
                "subject": self.patient,
                **({"encounter": first[2]} if first else {}),
                "onsetDateTime": self.at(onset),
                "recordedDate": self.at(recorded),
            }))

        for i, course in enumerate(spec["rehab_courses"]):
            pt = course["kind"] == "physical_therapy"
            facility = course.get("facility")
            provider = self.organization(facility, FACILITY_NAMES[facility]) if facility else None
            if not pt and spec["order"]["orderer_specialty"] == "chiropractic":
                prac = orderer
            else:
                prac = self.practitioner(f"rehab-{i}", "PT" if pt else "DC",
                                         "physical_therapy" if pt else "chiropractic", provider)
            service = "Physical therapy" if pt else "Chiropractic"
            for j, offset in enumerate(sorted(course["visits_days_before_request"], reverse=True)):
                d = self.day(offset)
                enc = self.encounter(f"rehab-{i}-visit-{j}", d, prac, service, provider)
                code = (("pt_eval_moderate" if j == 0 else "therapeutic_exercise") if pt
                        else "chiropractic_manipulation")
                self.add(f"rehab-{i}-procedure-{j}", {
                    "resourceType": "Procedure",
                    "status": "completed",
                    "code": self.concept("cpt", code),
                    "subject": self.patient,
                    "encounter": enc,
                    "performedPeriod": {"start": self.at(d), "end": self.at(d, "09:30:00")},
                    "performer": [{"actor": prac}],
                    "reasonReference": [self.ref("condition-lbp")],
                })

        for i, med in enumerate(spec["medication_trials"]):
            m = MED_NAME.match(med["name"])
            key = f"{m['drug']} {m['strength']}" if m else None
            if key not in self.codes["rxnorm"]:
                raise BuildError(f"{self.case}: no verified RxNorm code for {med['name']!r}; add it "
                                 "to config/verified_codes.json after checking it with RxNav")
            rx = self.coding("rxnorm", key)
            if med.get("rxnorm") and med["rxnorm"] != rx["code"]:
                raise BuildError(f"{self.case}: spec rxnorm {med['rxnorm']} for {med['name']!r} "
                                 f"does not match verified {rx['code']}")
            start, end = self.day(med["start_days_before_request"]), self.day(
                med["end_days_before_request"])
            prescriber = max((e for e in eval_encounters if e[0] <= start),
                             key=lambda e: e[0], default=None)
            self.add(f"medication-{i}", {
                "resourceType": "MedicationRequest",
                "status": "completed" if end < self.request else "active",
                "intent": "order",
                "medicationCodeableConcept": {"coding": [rx], "text": rx["display"]},
                "subject": self.patient,
                # Linked to the prescriber's encounter only when written that day (else a refill /
                # phone prescription with no visit).
                **({"encounter": prescriber[2]} if prescriber and prescriber[0] == start else {}),
                "authoredOn": self.at(start),
                "requester": prescriber[1] if prescriber else orderer,
                "reasonReference": [self.ref("condition-lbp")],
                "dosageInstruction": [{"text": m["sig"] or med["name"]}],
                "dispenseRequest": {"validityPeriod": {"start": self.at(start),
                                                       "end": self.at(end)}},
            })

        for i, score in enumerate(sorted(ep["pain_scores"], key=lambda s: -s["days_before_request"])):
            d = self.day(score["days_before_request"])
            self.add(f"pain-score-{i}", {
                "resourceType": "Observation",
                "status": "final",
                "category": [self.concept("observation-category", "vital-signs")],
                "code": self.concept("loinc", "pain_score"),
                "subject": self.patient,
                **self.encounter_ref(d),
                "effectiveDateTime": self.at(d, "09:10:00"),
                "issued": self.at(d, "09:10:00"),
                "valueQuantity": {"value": score["score"], "unit": "{score}",
                                  "system": "http://unitsofmeasure.org", "code": "{score}"},
            })

        for i, f in enumerate(spec["findings"]):
            if "fhir" not in f.get("documented_in", []):
                continue
            d = self.day(f["days_before_request"])
            text = f["finding"].replace("_", " ")
            value = ({"valueInteger": f["value"]} if f["finding"] == "muscle_weakness"
                     else {"valueBoolean": True})
            self.add(f"finding-{i}", {
                "resourceType": "Observation",
                "status": "final",
                "category": [self.concept("observation-category", "exam")],
                "code": {"coding": [{"system": LOCAL["finding"], "code": f["finding"],
                                     "display": text}], "text": text},
                "subject": self.patient,
                **self.encounter_ref(d),
                "effectiveDateTime": self.at(d, "09:20:00"),
                **value,
                **({"note": [{"text": f"detail: {f['detail']}"}]} if f.get("detail") else {}),
            })

        self.add("mri-order", {
            "resourceType": "ServiceRequest",
            "status": "active",
            "intent": "order",
            "code": self.concept("cpt", spec["cpt"]),
            "subject": self.patient,
            "authoredOn": self.at(self.request),
            "requester": orderer,
            "reasonReference": conditions,
            "insurance": [coverage],
        })

        for i in range(spec["documentation"]["notes_count"]):
            value = f"{self.case}:note-{i}"
            self.add(f"note-{i}", {
                "resourceType": "DocumentReference",
                "identifier": [{"system": LOCAL["note-slot"], "value": value}],
                "status": "current",
                "docStatus": "preliminary",
                "subject": self.patient,
                "content": [{"attachment": {"contentType": "text/plain"}}],
            }, extra_tags=({"system": TAG_SYSTEM, "code": "note-slot"},))

        built = dict(self.base)
        built["entry"] = [*self.base["entry"], *self.entries]
        return built


def _references(node) -> list[str]:
    found = []
    if isinstance(node, dict):
        if isinstance(node.get("reference"), str):
            found.append(node["reference"])
        for v in node.values():
            found += _references(v)
    elif isinstance(node, list):
        for v in node:
            found += _references(v)
    return found


def validate(bundle: dict, case_id: str, request: date) -> list[str]:
    """Offline checks on a built bundle. Returns a list of problems (empty = valid)."""
    problems = []
    if bundle.get("type") != "transaction":
        problems.append(f"bundle type is {bundle.get('type')!r}, not transaction")
    urls = [e.get("fullUrl") for e in bundle["entry"]]
    dupes = [u for u, n in Counter(urls).items() if n > 1]
    if dupes:
        problems.append(f"duplicate fullUrls: {dupes[:3]}")
    known = set(urls)
    for e in bundle["entry"]:
        r, req = e["resource"], e.get("request") or {}
        where = f"{r['resourceType']}/{r.get('id')}"
        if not (req.get("method") and req.get("url")):
            problems.append(f"{where}: missing request method/url")
        contained = {f"#{c.get('id')}" for c in r.get("contained", [])}
        for ref in _references(r):
            if ref not in known and ref not in contained and not CONDITIONAL_REF.match(ref):
                problems.append(f"{where}: unresolved reference {ref}")
        tags = {(t.get("system"), t.get("code")) for t in r.get("meta", {}).get("tag", [])}
        if (TAG_SYSTEM, "injected") in tags:
            if (CASE_SYSTEM, case_id) not in tags:
                problems.append(f"{where}: injected without case-id tag {case_id}")
            if e["fullUrl"] != f"urn:uuid:{r['id']}":
                problems.append(f"{where}: fullUrl does not match id")
            dates: list[str] = []
            walk_dates(r, None, dates, {})
            late = [d for d in dates if d > request.isoformat()]
            if late:
                problems.append(f"{where}: injected date(s) after request date: {late}")
    problems += [f"base {t} dated {d} after request date"
                 for t, d in base_dates_after(bundle, request)]
    return problems


def injected(bundle: dict) -> list[dict]:
    return [e for e in bundle["entry"]
            if {"system": TAG_SYSTEM, "code": "injected"} in e["resource"].get("meta", {}).get("tag", [])]


def _describe(r: dict) -> str:
    t = r["resourceType"]
    if t == "Practitioner":
        n = r["name"][0]
        name = " ".join([*n.get("prefix", []), n["given"][0], n["family"]])
        return f"{name}, {r['qualification'][0]['code']['text']}"
    if t == "PractitionerRole":
        return r["specialty"][0]["text"]
    if t == "Organization":
        return r["name"]
    if t == "Coverage":
        return f"{r['class'][0]['name']} ({r['subscriberId']})"
    if t == "Condition":
        codes = " + ".join(c["code"] for c in r["code"]["coding"])
        return f"{codes} ({r['code']['text']}), recorded {r['recordedDate'][:10]}"
    if t == "Encounter":
        return r["serviceType"]["text"]
    if t in ("Procedure", "ServiceRequest"):
        return f"CPT {r['code']['coding'][0]['code']}" + (" (MRI)" if t == "ServiceRequest" else "")
    if t == "MedicationRequest":
        med = r["medicationCodeableConcept"]
        return (f"RxNorm {med['coding'][0]['code']} {med['text']}, "
                f"{r['dosageInstruction'][0]['text']}, "
                f"until {r['dispenseRequest']['validityPeriod']['end'][:10]}")
    if t == "Observation":
        value = r.get("valueQuantity", {}).get("value", r.get("valueInteger", r.get("valueBoolean")))
        return f"{r['code']['text']} = {value}"
    if t == "DocumentReference":
        return f"empty note slot {r['identifier'][0]['value']}"
    return ""


def summarize(bundle: dict) -> list[str]:
    """One line per injected resource: date, type, what it is (undated resources first)."""
    rows = []
    for e in injected(bundle):
        r = e["resource"]
        when = (r.get("period", {}).get("start") or r.get("performedPeriod", {}).get("start")
                or r.get("authoredOn") or r.get("effectiveDateTime") or r.get("onsetDateTime")
                or "")[:10]
        rows.append((when, r["resourceType"], _describe(r)))
    return [f"{w or '-':10s}  {t:18s}  {x}" for w, t, x in sorted(rows)]


def build_case(spec: dict, pool_dir: Path, codes: dict) -> dict:
    base = json.loads((pool_dir / spec["base_patient"]["patient_file"]).read_text(encoding="utf-8"))
    built = Builder(spec, base, codes).build()
    problems = validate(built, spec["case_id"], date.fromisoformat(spec["mri_request_date"]))
    if problems:
        raise BuildError(f"{spec['case_id']}: {len(problems)} validation problem(s): {problems[:5]}")
    return built


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="*", help="case IDs (default: every assigned spec)")
    ap.add_argument("--scenarios-dir", type=Path, default=SCENARIOS)
    ap.add_argument("--pool-dir", type=Path, default=POOL_DIR)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--summary", action="store_true", help="print every injected resource")
    args = ap.parse_args(argv)

    specs = {s["case_id"]: s for s in (json.loads(p.read_text(encoding="utf-8"))
                                       for p in sorted(args.scenarios_dir.glob("mri-*.json")))}
    cases = args.cases or [c for c, s in specs.items() if s["base_patient"]["patient_file"]]
    unknown = set(cases) - set(specs)
    if unknown:
        print(f"unknown case IDs {sorted(unknown)}", file=sys.stderr)
        return 2
    codes = load_codes()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    failed = 0
    for cid in cases:
        try:
            built = build_case(specs[cid], args.pool_dir, codes)
        except BuildError as exc:
            print(f"FAILED {exc}", file=sys.stderr)
            failed += 1
            continue
        out = args.out_dir / f"{cid}.json"
        out.write_text(json.dumps(built, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        counts = Counter(e["resource"]["resourceType"] for e in injected(built))
        print(f"{cid}: {len(built['entry'])} entries ({sum(counts.values())} injected: "
              f"{', '.join(f'{t} {n}' for t, n in sorted(counts.items()))}) -> {out}")
        if args.summary:
            for line in summarize(built):
                print(f"    {line}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
