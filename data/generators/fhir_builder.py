"""Inject a scenario spec's lumbar-spine resources into its Synthea base bundle.

For each assigned spec, reads data/synthea/pool/<patient_file> and writes data/synthea/built/<case_id>.json
with these resources appended to the base transaction bundle:

- Practitioners (with PractitionerRoles) for the orderer, evaluating specialists, PT/chiropractor and
  nurses, taken from the fixed fictional roster (config/practitioner_roster.json; each person has one
  credential and specialty and is reused across cases), as conditional creates. An evaluation by the
  orderer's specialty, or chiropractic care by a chiropractor orderer, is done by the orderer.
- Capital Health Plan (payor Organization, conditional) and a commercial Coverage from
  payers.coverage_start. Base Claims/EOBs inside that window must all name one private insurer; their
  payer is relabelled to Capital Health Plan (tagged payer-relabelled), nothing else in them changes.
- Condition: low back pain (ICD-10-CM M54.50 + SNOMED 279039007); radicular cases also M54.16.
- An Encounter per evaluation; Encounter + Procedure per PT/chiropractic visit (PT: 97162 evaluation on
  the first visit, then 97110; chiropractic: 98940). An Organization for a named rehab facility.
- A MedicationRequest per medication trial, requested by the clinician of the latest evaluation on or
  before its start (linked to that encounter only if on the same day). A trial that starts before any
  evaluation is patient-reported (reportedBoolean, requester = the patient).
- Observations for pain scores (LOINC 72514-3, shaped like Synthea's) and exam Observations for exam
  findings documented in FHIR. Every pain score belongs to an encounter: a score on a day with no
  visit gets a short PCP telephone follow-up encounter that day. A FHIR-recorded exam finding needs an
  in-person visit (evaluation, rehab or ED) that day. Exam Observations use clinical wording and a
  verified SNOMED code where one fits (chart_data.EXAM_RECORD), never the spec's finding names;
  validate() fails a bundle whose display text carries one (chart_data.finding_name_leaks).
- chart_data (see chart_data.py for the link rule, checked first; any disagreement fails the build):
  labs (laboratory Observation with reference range and H/L/N interpretation) and vitals
  (temperature; body weight as a percent change from the base patient's last Synthea weight), taken
  at that day's evaluation / ED visit or else a nurse visit; imaging (radiology Encounter +
  ImagingStudy + DiagnosticReport with the impression); procedures (surgical or pain-management
  Encounter + Procedure; inpatient for surgery with a stay); injuries (ED Encounter, or that day's ED
  evaluation, + injury Condition); history (problem-list Condition with onset and abatement, asserted
  by the right specialist, may be years before the request but not before birth); background_meds
  (ongoing immunosuppressant MedicationRequest). Encounters before the episode's onset have no
  low-back-pain reason.
- A ServiceRequest for the MRI, authored at the orderer's latest in-person visit and linked to it
  (mri_request_date remains the PA submission date). That visit must be at most ORDER_MAX_DAYS (14)
  days before mri_request_date, or the build fails. order.diagnosis_codes, if given, become its
  reasonCode (verified codes only; the retired M54.5 is allowed for the retired_code trap).
- documentation.notes_count empty DocumentReference slots, each with a planned note type (verified
  LOINC), date, author and encounter for the note writer (see NOTE PLAN below); radiology reports and
  operative / procedure notes point at their DiagnosticReport / Procedure (context.related). A discharge-summary slot
  exists only when the spec's rehab course has discharge_summary: true. Bundles with empty slots must
  not be loaded into HAPI (empty_note_slots).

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
import copy
import json
import re
import sys
import uuid
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from data.generators import chart_data as cdm
from data.generators import curate_patients, payers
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
    "outpatient_nursing": "Outpatient nursing", "radiology": "Radiology",
    "spine_surgery": "Spine surgery", "oncology": "Oncology",
}
CLINICAL_KINDS = ("eval", "rehab", "telephone", "ed")  # visits pain scores can belong to
EXAM_KINDS = ("eval", "rehab", "ed")  # in-person visits where the patient is examined
FACILITY_NAMES = {
    "cospt_back_neck": "Center for Orthopedic & Sports Physical Therapy (COSPT) Back and Neck Program",
    "tmh_outpatient_rehab": "Tallahassee Memorial Hospital Outpatient Rehab",
    "other_pt_clinic": "Harborview Physical Therapy",
}
PAYOR = {"id": "capital-health-plan", "name": payers.CHP}
ROSTER = Path(__file__).resolve().parent / "config" / "practitioner_roster.json"
ORDER_MAX_DAYS = 14  # the MRI-ordering visit must be at most this many days before mri_request_date
CONDITIONAL_REF = re.compile(r"^[A-Z][A-Za-z]+\?identifier=[^|\s]+\|\S+$")
MED_NAME = re.compile(r"^(?P<drug>[a-z][a-z ]*?) (?P<strength>\d+(?:\.\d+)? mg)\b\s*(?P<sig>.*)$")


class BuildError(Exception):
    """A spec, base bundle or built bundle that must not be used."""


# Note plan (documentation.notes_count slots), filled in priority order:
#   1 the orderer's visit (the MRI order)   2 rehab discharge summaries (only if discharge_summary),
#                                             radiology reports, operative / procedure notes and
#                                             ED notes for injuries (chart_data)
#   3 rehab initial evaluations             4 every evaluation visit
#   5 telephone follow-ups                  6 rehab progress notes, spread across the course
#   7 ED triage / ED nursing / outpatient nursing intake notes at evaluation visits
EVAL_NOTES = {"pcp": ("note_pcp_progress", "PCP progress note"),
              "orthopedics": ("note_ortho_consult", "Orthopedic consult note"),
              "emergency_medicine": ("note_ed", "ED provider note")}
REHAB_NOTES = {  # (physical therapy?, role) -> note
    (True, "initial"): ("note_pt_initial", "PT initial evaluation"),
    (True, "progress"): ("note_pt_progress", "PT progress note"),
    (True, "discharge"): ("note_pt_discharge", "PT discharge summary"),
    (False, "initial"): ("note_chiro_initial", "Chiropractic initial evaluation"),
    (False, "progress"): ("note_chiro_progress", "Chiropractic progress note"),
    (False, "discharge"): ("note_chiro_discharge", "Chiropractic discharge summary"),
}


def _note_type(visit: dict, role: str) -> tuple[str, str] | None:
    """(verified LOINC key, label) for a note written at `visit` in `role`, or None if n/a."""
    kind, specialty = visit["kind"], visit["specialty"]
    if kind == "telephone":
        return ("note_telephone", "PCP telephone follow-up note") if role == "main" else None
    if kind in ("imaging", "procedure", "nurse"):
        if role != "main" or kind == "nurse":
            return None
        if kind == "imaging":
            return ("note_radiology", "Radiology report")
        return ("note_operative", "Operative note") if visit["surgery"] else (
            "note_procedure", "Procedure note")
    if kind == "rehab":
        if role == "main":
            role = "initial" if visit["index"] == 0 else "progress"
        return REHAB_NOTES.get((visit["pt"], role))
    if role == "main":
        return EVAL_NOTES.get(specialty, ("note_consult", f"{SPECIALTY_TEXT[specialty]} consult note"))
    if specialty == "emergency_medicine":
        return {"triage": ("note_ed_triage", "ED triage note"),
                "nurse": ("note_ed_nurse", "ED nursing note")}[role]
    return ("note_nurse_outpatient", "Nursing intake note") if role == "nurse" else None


def _spread(items: list) -> list:
    """Items reordered so any prefix is spread out: the middle first, then repeatedly the item
    farthest from those already chosen (ties go to the later item)."""
    if not items:
        return []
    chosen = [(len(items) - 1) // 2]
    while len(chosen) < len(items):
        rest = [i for i in range(len(items)) if i not in chosen]
        chosen.append(max(rest, key=lambda i: (min(abs(i - c) for c in chosen), i)))
    return [items[i] for i in chosen]


def load_codes(path: Path = CODES) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_roster(path: Path = ROSTER) -> list[dict]:
    """The practitioner roster, checked: unique ids and names, known credentials and specialties."""
    people = json.loads(path.read_text(encoding="utf-8"))["people"]
    known_credentials = set(LOCAL_CREDENTIALS) | set(load_codes()["v2-0360"])
    for key in ("id", "name"):
        values = [p["id"] if key == "id" else (p["given"], p["family"]) for p in people]
        dupes = [v for v, n in Counter(values).items() if n > 1]
        if dupes:
            raise BuildError(f"roster has duplicate {key}s: {dupes}")
    for p in people:
        if p["credential"] not in known_credentials or p["specialty"] not in SPECIALTY_TEXT:
            raise BuildError(f"roster {p['id']}: unknown credential or specialty")
    return people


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
    def __init__(self, spec: dict, base: dict, codes: dict, roster: list[dict] | None = None):
        bp = spec["base_patient"]
        if not (bp["patient_file"] and spec["mri_request_date"]):
            raise BuildError(f"{spec['case_id']}: not assigned; run select_base_patients first")
        self.spec, self.codes, self.case = spec, codes, spec["case_id"]
        self.roster = roster if roster is not None else load_roster()
        self.request = date.fromisoformat(spec["mri_request_date"])
        self.base = copy.deepcopy(base)  # payer relabelling edits base claims; never touch the input
        patient = next(e for e in base["entry"] if e["resource"]["resourceType"] == "Patient")
        self.patient = {"reference": patient["fullUrl"]}
        self.sex = patient["resource"].get("gender")
        self.birth = date.fromisoformat(patient["resource"]["birthDate"])
        self.entries: list[dict] = []
        self.practitioners: dict[str, str] = {}  # role -> reference
        self.people: dict[str, str] = {}  # roster id -> reference
        self.org_ids: dict[str, str] = {}  # injected Organization uuid -> local identifier
        self.relabelled = 0
        self.on_date: dict[date, str] = {}  # first injected encounter on each date
        self.visits: list[dict] = []
        self.order_visit: dict | None = None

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

    def order_diagnosis(self, code: str) -> dict:
        """A reasonCode for an ICD-10-CM code written on the MRI order; it must be in the verified table
        (which records whether it is billable, e.g. the retired M54.5 is not)."""
        key = next((k for k, v in self.codes["icd10cm"].items() if v["code"] == code), None)
        if key is None:
            raise BuildError(f"{self.case}: order diagnosis code {code} is not in "
                             "config/verified_codes.json; verify it and add it first")
        c = self.coding("icd10cm", key)
        return {"coding": [c], "text": c["display"]}

    def encounter_ref(self, d: date) -> dict:
        return {"encounter": {"reference": self.on_date[d]}} if d in self.on_date else {}

    def visits_on(self, d: date) -> list[dict]:
        return [v for v in self.visits if v["date"] == d]

    # --- resources -------------------------------------------------------------------------------

    def organization(self, ident: str, name: str) -> dict:
        system = LOCAL["organization"]
        ref = self.add(f"org-{ident}", {"resourceType": "Organization",
                                        "identifier": [{"system": system, "value": ident}],
                                        "active": True, "name": name},
                       if_none_exist=f"identifier={system}|{ident}")
        self.org_ids[ref["reference"].rsplit(":", 1)[-1]] = ident
        return ref

    def practitioner(self, role: str, credentials: set[str], specialty: str,
                     organization: dict | None = None) -> dict:
        """The roster person playing `role` in this case (chosen deterministically from the people
        with that specialty and one of `credentials`), added once per bundle."""
        if role in self.practitioners:
            return {"reference": self.practitioners[role]}
        pool = sorted((p for p in self.roster if p["specialty"] == specialty
                       and p["credential"] in credentials), key=lambda p: p["id"])
        if not pool:
            raise BuildError(f"{self.case}: no roster practitioner for {role} "
                             f"({'/'.join(sorted(credentials))}, {specialty}); add one to "
                             "config/practitioner_roster.json")
        person = pool[uuid.UUID(self.uid(f"pick/{role}")).int % len(pool)]
        pid, credential = person["id"], person["credential"]
        if pid in self.people:
            self.practitioners[role] = self.people[pid]
            return {"reference": self.people[pid]}
        if credential in LOCAL_CREDENTIALS:
            qual = {"coding": [{"system": LOCAL["credential"], "code": credential,
                                "display": LOCAL_CREDENTIALS[credential]}], "text": credential}
        else:
            qual = self.concept("v2-0360", credential) | {"text": credential}
        ref = self.add(f"practitioner-{pid}", {
            "resourceType": "Practitioner",
            "identifier": [{"system": LOCAL["practitioner"], "value": pid}],
            "active": True,
            "name": [{"family": person["family"], "given": [person["given"]],
                      **({"prefix": ["Dr."]} if credential in PHYSICIAN_CREDENTIALS else {})}],
            "qualification": [{"code": qual}],
        }, if_none_exist=f"identifier={LOCAL['practitioner']}|{pid}")
        org_id = organization["reference"].rsplit(":", 1)[-1] if organization else None
        role_value = f"{pid}@{self.org_ids[org_id]}" if org_id else pid
        self.add(f"practitioner-{pid}-role", {
            "resourceType": "PractitionerRole",
            "identifier": [{"system": LOCAL["practitioner-role"], "value": role_value}],
            "active": True,
            "practitioner": ref,
            **({"organization": organization} if organization else {}),
            "specialty": [{"text": SPECIALTY_TEXT[specialty]}],
        }, if_none_exist=f"identifier={LOCAL['practitioner-role']}|{role_value}")
        self.people[pid] = self.practitioners[role] = ref["reference"]
        return ref

    def orderer(self) -> dict:
        o = self.spec["order"]
        return self.practitioner("orderer", {o["orderer_credential"]}, o["orderer_specialty"])

    def evaluator(self, specialty: str) -> dict:
        if specialty == self.spec["order"]["orderer_specialty"]:
            return self.orderer()
        return self.practitioner(f"eval-{specialty}", {"MD", "DO"}, specialty)

    def nurse(self, specialty: str) -> dict:
        setting = "emergency_medicine" if specialty == "emergency_medicine" else "outpatient_nursing"
        return self.practitioner(f"nurse-{setting}", {"RN"}, setting)

    def encounter(self, key: str, d: date, practitioner: dict, service: str, *, kind: str,
                  specialty: str, provider: dict | None = None, cls: str | None = None,
                  hours: tuple[str, str] | None = None, end: date | None = None,
                  reason: str | None = "condition-lbp", **visit) -> dict:
        """Add an Encounter and record it as a visit (kind: eval / rehab / telephone, or for
        chart_data: ed / imaging / procedure / nurse). `reason` is the local key of the Condition
        it is for (None for none)."""
        phone = kind == "telephone"
        start_time, end_time = hours or (("14:00:00", "14:10:00") if phone
                                         else ("09:00:00", "09:30:00"))
        ref = self.add(key, {
            "resourceType": "Encounter",
            "status": "finished",
            "class": self.coding("v3-ActCode", cls or ("VR" if phone else "AMB")),
            "type": [self.concept("snomed", "telephone_encounter" if phone
                                  else "encounter_for_problem")],
            "serviceType": {"text": service},
            "subject": self.patient,
            "participant": [{"individual": practitioner}],
            "period": {"start": self.at(d, start_time), "end": self.at(end or d, end_time)},
            **({"reasonReference": [self.ref(reason)]} if reason else {}),
            **({"serviceProvider": provider} if provider else {}),
        })
        if kind in CLINICAL_KINDS:
            self.on_date.setdefault(d, ref["reference"])
        self.visits.append({"date": d, "kind": kind, "specialty": specialty,
                            "practitioner": practitioner["reference"], "encounter": ref,
                            "hours": (start_time, end_time), **visit})
        return ref

    def telephone(self, d: date) -> dict:
        """A short PCP telephone follow-up, for a pain score reported on a day with no visit."""
        return self.encounter(f"telephone-{d.isoformat()}", d, self.evaluator("pcp"),
                              "Primary care (telephone follow-up)", kind="telephone",
                              specialty="pcp")

    def plan_notes(self, count: int) -> list[dict]:
        """Choose `count` notes from the visits, most evidence-bearing first (see NOTE_PLAN)."""
        visits = sorted(self.visits, key=lambda v: (v["date"], v["kind"]))
        candidates: list[dict] = []

        def offer(v: dict, role: str, priority: int) -> None:
            note = _note_type(v, role)
            if note and not any(c["visit"] is v and c["type"] == note[0] for c in candidates):
                candidates.append({"visit": v, "role": role, "type": note[0], "label": note[1],
                                   "priority": priority})

        offer(self.order_visit, "main", 1)
        rehab = [v for v in visits if v["kind"] == "rehab"]
        courses = sorted({v["course"] for v in rehab})
        for c in courses:
            last = [v for v in rehab if v["course"] == c][-1]
            if last["discharge_summary"]:
                offer(last, "discharge", 2)
        for v in visits:
            if v["kind"] in ("imaging", "procedure", "ed"):
                offer(v, "main", 2)
        for c in courses:
            offer(next(v for v in rehab if v["course"] == c), "main", 3)
        for v in visits:
            if v["kind"] == "eval":
                offer(v, "main", 4)
        for v in visits:
            if v["kind"] == "telephone":
                offer(v, "main", 5)
        for c in courses:
            course = [v for v in rehab if v["course"] == c]
            middle = course[1:-1] if course[-1]["discharge_summary"] else course[1:]
            for v in _spread(middle):
                offer(v, "main", 6)
        for v in visits:
            if v["kind"] in ("eval", "ed"):
                for role in ("triage", "nurse"):
                    offer(v, role, 7)
        if len(candidates) < count:
            raise BuildError(f"{self.case}: notes_count is {count} but only {len(candidates)} "
                             "notes can be planned from its visits")
        chosen = candidates[:count]
        return sorted(chosen, key=lambda c: (c["visit"]["date"], c["priority"]))

    # --- chart_data (data/generators/chart_data.py) ----------------------------------------------

    def quantity(self, value: float, unit: str) -> dict:
        return {"value": value, "unit": unit, "system": "http://unitsofmeasure.org", "code": unit}

    @staticmethod
    def later(time: str, minutes: int) -> str:
        h, m, _ = map(int, time.split(":"))
        total = min(h * 60 + m + minutes, 23 * 60 + 59)
        return f"{total // 60:02d}:{total % 60:02d}:00"

    def clinic_visit(self, d: date) -> dict:
        """The visit where vitals / labs on `d` are taken: that day's evaluation or ED visit, else a
        short outpatient nurse visit (one per day)."""
        visit = next((v for v in self.visits_on(d) if v["kind"] in ("eval", "ed", "nurse")), None)
        if visit is None:
            self.encounter(f"nurse-{d.isoformat()}", d, self.nurse("outpatient"),
                           "Nurse visit (vitals and labs)", kind="nurse",
                           specialty="outpatient_nursing", hours=("08:00:00", "08:15:00"),
                           reason=None)
            visit = self.visits[-1]
        return visit

    def base_weights(self) -> list[tuple[date, float]]:
        out = []
        for e in self.base["entry"]:
            r = e["resource"]
            if (r["resourceType"] == "Observation" and r.get("effectiveDateTime")
                    and any(c.get("code") == self.codes["loinc"]["body_weight"]["code"]
                            for c in r.get("code", {}).get("coding", []))):
                q = r.get("valueQuantity", {})
                if q.get("unit") != "kg":
                    raise BuildError(f"{self.case}: base body weight in {q.get('unit')!r}, not kg")
                out.append((date.fromisoformat(r["effectiveDateTime"][:10]), q["value"]))
        return sorted(out)

    def base_history(self) -> dict[str, int]:
        """history.from_base category -> days before request of the earliest base Condition that
        matches the category's condition patterns in config/confounders.yaml. Fails if none does."""
        wanted = {h["from_base"] for h in (self.spec.get("chart_data") or {}).get("history", [])
                  if "from_base" in h}
        if not wanted:
            return {}
        groups, _ = curate_patients.load_config()
        onsets = {}
        for category in sorted(wanted):
            g, found = groups[category], []
            for e in self.base["entry"]:
                r = e["resource"]
                if r["resourceType"] != "Condition":
                    continue
                code = r.get("code", {})
                text = " ".join([code.get("text", "")]
                                + [c.get("display", "") for c in code.get("coding", [])])
                when = r.get("onsetDateTime") or r.get("recordedDate")
                if (when and any(p.search(text) for p in g["conditions"])
                        and not any(p.search(text) for p in g["exclude"])):
                    found.append(date.fromisoformat(when[:10]))
            if not found:
                raise BuildError(f"{self.case}: chart_data history from_base {category}: the base "
                                 f"bundle {self.spec['base_patient']['patient_file']} has no "
                                 f"{category} Condition")
            onsets[category] = (self.request - min(found)).days
        return onsets

    def chart(self, onset: date) -> None:
        """Inject spec.chart_data. The link rule was checked before (chart_data.link_problems)."""
        cd = self.spec.get("chart_data") or {}
        all_days = [x[k] for items in cd.values() for x in items for k in x
                    if k.endswith("days_before_request") and x[k] is not None]
        if all_days and self.day(max(all_days)) < self.birth:
            raise BuildError(f"{self.case}: chart_data dated {self.day(max(all_days))}, before the "
                             f"patient's birth ({self.birth})")

        def reason(d: date) -> str | None:
            return "condition-lbp" if d >= onset else None

        for i, inj in enumerate(cd.get("injuries", [])):
            d = self.day(inj["days_before_request"])
            key = f"injury-{i}"
            ed = next((v for v in self.visits_on(d) if v["kind"] == "eval"
                       and v["specialty"] == "emergency_medicine"), None)
            if ed:
                enc, prac = ed["encounter"], {"reference": ed["practitioner"]}
            else:
                prac = self.evaluator("emergency_medicine")
                enc = self.encounter(f"{key}-ed", d, prac, "Emergency medicine", kind="ed",
                                     specialty="emergency_medicine", cls="EMER",
                                     hours=("18:00:00", "21:00:00"), reason=key)
            recent = inj["days_before_request"] <= 90
            self.add(key, {
                "resourceType": "Condition",
                "clinicalStatus": self.concept("condition-clinical",
                                               "active" if recent else "resolved"),
                "verificationStatus": self.concept("condition-ver-status", "confirmed"),
                "category": [self.concept("condition-category", "encounter-diagnosis")],
                "code": self.concept("icd10cm", cdm.INJURIES[inj["injury"]]),
                "subject": self.patient,
                "encounter": enc,
                "onsetDateTime": self.at(d, "17:00:00"),
                "recordedDate": self.at(d, "18:30:00"),
                "asserter": prac,
                "note": [{"text": f"Mechanism: {cdm.MECHANISMS[inj['mechanism']]}"}],
            })

        for i, im in enumerate(cd.get("imaging", [])):
            d = self.day(im["days_before_request"])
            cpt, modality, label = cdm.IMAGING[im["study"]]
            rad = self.practitioner("radiologist", {"MD"}, "radiology")
            enc = self.encounter(f"imaging-{i}", d, rad, f"Radiology ({label})", kind="imaging",
                                 specialty="radiology", hours=("11:00:00", "11:30:00"),
                                 reason=reason(d))
            study = self.add(f"imaging-{i}-study", {
                "resourceType": "ImagingStudy",
                "status": "available",
                "modality": [self.coding("dicom-dcm", modality)],
                "subject": self.patient,
                "encounter": enc,
                "started": self.at(d, "11:05:00"),
                "procedureCode": [self.concept("cpt", cpt)],
                "interpreter": [rad],
                "description": label,
            })
            self.visits[-1]["related"] = self.add(f"imaging-{i}-report", {
                "resourceType": "DiagnosticReport",
                "status": "final",
                "category": [self.concept("v2-0074", "RAD")],
                "code": self.concept("cpt", cpt),
                "subject": self.patient,
                "encounter": enc,
                "effectiveDateTime": self.at(d, "11:05:00"),
                "issued": self.at(d, "15:00:00"),
                "performer": [rad],
                "resultsInterpreter": [rad],
                "imagingStudy": [study],
                "conclusion": im["impression"],
            })

        for i, pr in enumerate(cd.get("procedures", [])):
            d = self.day(pr["days_before_request"])
            cpt, _, specialty, stay, surgery = cdm.PROCEDURES[pr["procedure"]]
            end = d + timedelta(days=stay)
            if end > self.request:
                raise BuildError(f"{self.case}: {pr['procedure']} on {d} needs a {stay}-day stay, "
                                 "which ends after mri_request_date")
            prac = (self.practitioner("spine-surgeon", {"MD", "DO"}, specialty) if surgery
                    else self.evaluator(specialty))
            enc = self.encounter(f"procedure-{i}", d, prac, SPECIALTY_TEXT[specialty]
                                 + ("" if surgery else " (procedure)"), kind="procedure",
                                 specialty=specialty, cls="IMP" if stay else "AMB",
                                 hours=("07:30:00", "15:00:00"), end=end, reason=reason(d),
                                 surgery=surgery)
            self.visits[-1]["related"] = self.add(f"procedure-{i}-procedure", {
                "resourceType": "Procedure",
                "status": "completed",
                "code": self.concept("cpt", cpt),
                "subject": self.patient,
                "encounter": enc,
                "performedPeriod": {"start": self.at(d, "08:00:00"),
                                    "end": self.at(d, "10:30:00")},
                "performer": [{"actor": prac}],
                **({"note": [{"text": f"Level: {pr['level']}"}]} if pr.get("level") else {}),
            })

        asserters = {}
        for h in cd.get("history", []):
            if "from_base" in h:  # already in the base record (base_history)
                continue
            (system, code_key), finding, specialty, _, _ = cdm.HISTORY[h["condition"]]
            asserters[h["condition"]] = prac = self.evaluator(specialty)
            onset_d = self.day(h["onset_days_before_request"])
            resolved = h.get("resolved_days_before_request")
            status = ("active" if resolved is None
                      else "remission" if finding == "cancer_history" else "resolved")
            c = self.coding(system, code_key)
            self.add(f"history-{h['condition']}", {
                "resourceType": "Condition",
                "clinicalStatus": self.concept("condition-clinical", status),
                "verificationStatus": self.concept("condition-ver-status", "confirmed"),
                "category": [self.concept("condition-category", "problem-list-item")],
                "code": {"coding": [c], "text": c["display"]},
                "subject": self.patient,
                "onsetDateTime": self.at(onset_d),
                **({"abatementDateTime": self.at(self.day(resolved))}
                   if resolved is not None else {}),
                "recordedDate": self.at(onset_d),
                "asserter": prac,
            })

        for i, med in enumerate(cd.get("background_meds", [])):
            m = MED_NAME.match(med["name"])
            key = f"{m['drug']} {m['strength']}" if m else None
            if key not in self.codes["rxnorm"]:
                raise BuildError(f"{self.case}: no verified RxNorm code for {med['name']!r}; add it "
                                 "to config/verified_codes.json after checking it with RxNav")
            rx = self.coding("rxnorm", key)
            start = self.day(med["start_days_before_request"])
            end_days = med.get("end_days_before_request")
            treats = med.get("for_condition")
            prescriber = (asserters[treats] if treats
                          else self.evaluator(cdm.BACKGROUND_DRUGS[m["drug"]]))
            self.add(f"background-med-{i}", {
                "resourceType": "MedicationRequest",
                "status": "active" if end_days is None else "completed",
                "intent": "order",
                "medicationCodeableConcept": {"coding": [rx], "text": rx["display"]},
                "subject": self.patient,
                "authoredOn": self.at(start),
                "requester": prescriber,
                **({"reasonReference": [self.ref(f"history-{treats}")]} if treats else {}),
                "dosageInstruction": [{"text": m["sig"] or med["name"]}],
                "dispenseRequest": {"validityPeriod": {
                    "start": self.at(start),
                    **({"end": self.at(self.day(end_days))} if end_days is not None else {})}},
            })

        for i, lab in enumerate(cd.get("labs", [])):
            d = self.day(lab["days_before_request"])
            unit = cdm.LABS[lab["test"]]["unit"]
            lo, hi = cdm.lab_range(lab["test"], self.sex)
            flag = "H" if lab["value"] > hi else "L" if lab["value"] < lo else "N"
            visit = self.clinic_visit(d)
            self.add(f"lab-{i}", {
                "resourceType": "Observation",
                "status": "final",
                "category": [self.concept("observation-category", "laboratory")],
                "code": self.concept("loinc", lab["test"]),
                "subject": self.patient,
                "encounter": visit["encounter"],
                "effectiveDateTime": self.at(d, self.later(visit["hours"][0], 10)),
                "issued": self.at(d, self.later(visit["hours"][0], 240)),
                "valueQuantity": self.quantity(lab["value"], unit),
                "interpretation": [self.concept("v3-ObservationInterpretation", flag)],
                "referenceRange": [{"low": self.quantity(lo, unit),
                                    "high": self.quantity(hi, unit)}],
            })

        weights = sorted((v for v in cd.get("vitals", []) if v["vital"] == "body_weight"),
                         key=lambda v: -v["days_before_request"])
        baseline = None
        if weights:
            first = self.day(weights[0]["days_before_request"])
            base = self.base_weights()
            before = [w for w in base if w[0] < first]
            inside = [w for w in base if w[0] >= first]
            if not before:
                raise BuildError(f"{self.case}: no base body weight before {first} to use as the "
                                 "baseline for chart_data body_weight")
            if inside:
                raise BuildError(f"{self.case}: base body weight(s) on {[str(w[0]) for w in inside]}"
                                 f" fall inside the injected weight series (from {first}); start "
                                 "the series after them")
            baseline = before[-1][1]
        for i, v in enumerate(cd.get("vitals", [])):
            d = self.day(v["days_before_request"])
            visit = self.clinic_visit(d)
            if v["vital"] == "body_weight":
                value = round(baseline * (1 + v["change_percent"] / 100), 1)
            else:
                value = v["value"]
            self.add(f"vital-{i}", {
                "resourceType": "Observation",
                "status": "final",
                "category": [self.concept("observation-category", "vital-signs")],
                "code": self.concept("loinc", v["vital"]),
                "subject": self.patient,
                "encounter": visit["encounter"],
                "effectiveDateTime": self.at(d, self.later(visit["hours"][0], 5)),
                "issued": self.at(d, self.later(visit["hours"][0], 5)),
                "valueQuantity": self.quantity(value, cdm.VITALS[v["vital"]]["unit"]),
            })

    def relabel_payers(self) -> None:
        """Relabel the payer on base Claims/EOBs inside the CHP coverage window to CHP and tag them
        payer-relabelled. Nothing else in those resources changes."""
        problem = payers.window_problem(payers.timeline(self.base), self.request)
        if problem:
            raise BuildError(f"{self.case}: cannot relabel payers: {problem}")
        lo, hi = payers.coverage_start(self.request).isoformat(), self.request.isoformat()
        for e in self.base["entry"]:
            r = e["resource"]
            if r["resourceType"] in payers.CLAIM_TYPES and lo <= payers.claim_date(r) <= hi:
                payers.relabel(r)
                r.setdefault("meta", {}).setdefault("tag", []).append(
                    {"system": TAG_SYSTEM, "code": "payer-relabelled"})
                self.relabelled += 1

    def build(self) -> dict:
        spec, ep = self.spec, self.spec["episode"]
        late = base_dates_after(self.base, self.request)
        if late:
            raise BuildError(f"{self.case}: {len(late)} base resource date(s) after "
                             f"mri_request_date {self.request}, e.g. {late[:3]}")
        link = cdm.link_problems(spec, self.base_history())
        if link:
            raise BuildError(f"{self.case}: findings and chart_data disagree: {'; '.join(link)}")
        if spec["base_patient"]["sex"] not in ("any", self.sex):
            raise BuildError(f"{self.case}: spec sex {spec['base_patient']['sex']} but base "
                             f"patient is {self.sex}")
        self.relabel_payers()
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
            "period": {"start": payers.coverage_start(self.request).isoformat()},
            "payor": [payor],
            "class": [{"type": self.concept("coverage-class", "plan"), "value": "COMMERCIAL",
                       "name": "Capital Health Plan Commercial"}],
        })

        evaluations = sorted(spec["evaluations"], key=lambda e: -e["days_before_request"])
        eval_encounters = []
        for i, ev in enumerate(evaluations):
            d = self.day(ev["days_before_request"])
            prac = self.evaluator(ev["specialty"])
            eval_encounters.append((d, prac, self.encounter(
                f"eval-{i}", d, prac, SPECIALTY_TEXT[ev["specialty"]], kind="eval",
                specialty=ev["specialty"])))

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
                prac = self.practitioner(f"rehab-{i}", {"PT"} if pt else {"DC"},
                                         "physical_therapy" if pt else "chiropractic", provider)
            service = "Physical therapy" if pt else "Chiropractic"
            offsets = sorted(course["visits_days_before_request"], reverse=True)
            for j, offset in enumerate(offsets):
                d = self.day(offset)
                enc = self.encounter(
                    f"rehab-{i}-visit-{j}", d, prac, service, kind="rehab",
                    specialty="physical_therapy" if pt else "chiropractic", provider=provider,
                    course=i, index=j, pt=pt,
                    discharge_summary=course["discharge_summary"] and j == len(offsets) - 1)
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

        self.chart(onset)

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
                # phone prescription with no visit). A trial started before any evaluation is the
                # patient's own (e.g. OTC) use, recorded as patient-reported.
                **({"encounter": prescriber[2]} if prescriber and prescriber[0] == start else {}),
                **({} if prescriber else {"reportedBoolean": True}),
                "authoredOn": self.at(start),
                "requester": prescriber[1] if prescriber else self.patient,
                "reasonReference": [self.ref("condition-lbp")],
                "dosageInstruction": [{"text": m["sig"] or med["name"]}],
                "dispenseRequest": {"validityPeriod": {"start": self.at(start),
                                                       "end": self.at(end)}},
            })

        for i, score in enumerate(sorted(ep["pain_scores"], key=lambda s: -s["days_before_request"])):
            d = self.day(score["days_before_request"])
            if d not in self.on_date:  # every pain score belongs to an encounter
                self.telephone(d)
            visit = next(v for v in self.visits_on(d) if v["kind"] in CLINICAL_KINDS)
            when = {"telephone": "14:05:00", "ed": "18:10:00"}.get(visit["kind"], "09:10:00")
            self.add(f"pain-score-{i}", {
                "resourceType": "Observation",
                "status": "final",
                "category": [self.concept("observation-category", "vital-signs")],
                "code": self.concept("loinc", "pain_score"),
                "subject": self.patient,
                **self.encounter_ref(d),
                "effectiveDateTime": self.at(d, when),
                "issued": self.at(d, when),
                "valueQuantity": {"value": score["score"], "unit": "{score}",
                                  "system": "http://unitsofmeasure.org", "code": "{score}"},
            })

        for i, f in enumerate(spec["findings"]):
            # chart-backed findings are recorded by their chart_data resources
            if "fhir" not in f.get("documented_in", []) or f["finding"] not in cdm.EXAM:
                continue
            d = self.day(f["days_before_request"])
            if not any(v["kind"] in EXAM_KINDS for v in self.visits_on(d)):
                raise BuildError(f"{self.case}: finding {f['finding']} recorded in FHIR on {d}, "
                                 "but there is no in-person visit that day to examine the patient")
            # clinical wording a real exam record uses, never the spec's finding names (the
            # answer key's categories); a verified SNOMED code where one fits, else text only
            sct, text = cdm.exam_record(f["finding"], f.get("detail"))
            value = ({"valueInteger": f["value"]} if f["finding"] == "muscle_weakness"
                     else {"valueBoolean": True})
            self.add(f"finding-{i}", {
                "resourceType": "Observation",
                "status": "final",
                "category": [self.concept("observation-category", "exam")],
                "code": {**({"coding": [self.coding("snomed", sct)]} if sct else {}),
                         "text": text},
                "subject": self.patient,
                **self.encounter_ref(d),
                "effectiveDateTime": self.at(d, "09:20:00"),
                **value,
            })

        # The MRI is ordered at the orderer's latest in-person visit; mri_request_date stays the PA
        # submission date.
        ordering = [v for v in self.visits if v["practitioner"] == orderer["reference"]
                    and v["kind"] in EXAM_KINDS]
        if not ordering:
            raise BuildError(f"{self.case}: the orderer has no visit at which to order the MRI")
        self.order_visit = max(ordering, key=lambda v: v["date"])
        gap = (self.request - self.order_visit["date"]).days
        if gap > ORDER_MAX_DAYS:
            raise BuildError(f"{self.case}: the MRI-ordering visit ({self.order_visit['date']}) is "
                             f"{gap} days before mri_request_date; it must be within "
                             f"{ORDER_MAX_DAYS} days")
        self.add("mri-order", {
            "resourceType": "ServiceRequest",
            "status": "active",
            "intent": "order",
            "code": self.concept("cpt", spec["cpt"]),
            "subject": self.patient,
            "encounter": self.order_visit["encounter"],
            "authoredOn": self.at(self.order_visit["date"], "09:25:00"),
            "requester": orderer,
            **({"reasonCode": [self.order_diagnosis(c) for c in spec["order"]["diagnosis_codes"]]}
               if spec["order"].get("diagnosis_codes") else {}),
            "reasonReference": conditions,
            "insurance": [coverage],
        })

        for i, slot in enumerate(self.plan_notes(spec["documentation"]["notes_count"])):
            v = slot["visit"]
            author = ({"reference": v["practitioner"]} if slot["role"] in ("main", "discharge")
                      else self.nurse(v["specialty"]))
            value = f"{self.case}:note-{i}"
            self.add(f"note-{i}", {
                "resourceType": "DocumentReference",
                "identifier": [{"system": LOCAL["note-slot"], "value": value}],
                "status": "current",
                "docStatus": "preliminary",
                "type": self.concept("loinc", slot["type"]),
                "category": [self.concept("us-core-docref-category", "clinical-note")],
                "subject": self.patient,
                "date": self.at(v["date"], max("12:00:00", v["hours"][1])),
                "author": [author],
                "description": slot["label"],
                "content": [{"attachment": {"contentType": "text/plain"}}],
                "context": {"encounter": [v["encounter"]],
                            "period": {"start": self.at(v["date"], v["hours"][0]),
                                       "end": self.at(v["date"], v["hours"][1])},
                            **({"related": [v["related"]]} if v.get("related") else {})},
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
    # the agent must never see the answer key's finding categories as display text
    problems += [f"spec finding name in display text: {x}"
                 for x in cdm.finding_name_leaks(bundle, load_codes()["snomed"])]
    lo, hi = payers.coverage_start(request).isoformat(), request.isoformat()
    for e in bundle["entry"]:
        r = e["resource"]
        if r["resourceType"] in payers.CLAIM_TYPES and lo <= payers.claim_date(r) <= hi:
            names = payers.claim_payers(r)
            if names and names != {payers.CHP}:
                problems.append(f"{r['resourceType']}/{r.get('id')} in the coverage window names "
                                f"{sorted(names)}, not {payers.CHP}")
    return problems


def empty_note_slots(bundle: dict) -> list[str]:
    """Ids of DocumentReferences with no note text (attachment without data or url).

    The HAPI loader must refuse any bundle for which this is non-empty: note slots are filled by the
    note writer before loading.
    """
    return [e["resource"]["id"] for e in bundle["entry"]
            if e["resource"]["resourceType"] == "DocumentReference"
            and not any(c.get("attachment", {}).get("data") or c.get("attachment", {}).get("url")
                        for c in e["resource"].get("content", []))]


def injected(bundle: dict) -> list[dict]:
    return [e for e in bundle["entry"]
            if {"system": TAG_SYSTEM, "code": "injected"} in e["resource"].get("meta", {}).get("tag", [])]


def _person(r: dict) -> str:
    n = r["name"][0]
    return f"{' '.join([*n.get('prefix', []), n['given'][0], n['family']])}, " \
           f"{r['qualification'][0]['code']['text']}"


def _describe(r: dict, by_url: dict[str, dict]) -> str:
    t = r["resourceType"]
    if t == "DocumentReference":
        author = _person(by_url[r["author"][0]["reference"]])
        enc = by_url[r["context"]["encounter"][0]["reference"]]
        return (f"slot {r['identifier'][0]['value'].split(':')[1]}: {r['description']} "
                f"(LOINC {r['type']['coding'][0]['code']}) by {author} @ {enc['serviceType']['text']}")
    if t == "ServiceRequest":
        enc = by_url[r["encounter"]["reference"]]
        return (f"CPT {r['code']['coding'][0]['code']} (MRI) ordered at "
                f"{enc['serviceType']['text']} visit, insurance -> Coverage")
    if t == "Practitioner":
        return _person(r)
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
    if t == "Procedure":
        return f"CPT {r['code']['coding'][0]['code']}"
    if t == "MedicationRequest":
        med = r["medicationCodeableConcept"]
        end = r["dispenseRequest"]["validityPeriod"].get("end")
        return (f"RxNorm {med['coding'][0]['code']} {med['text']}, "
                f"{r['dosageInstruction'][0]['text']}, "
                + (f"until {end[:10]}" if end else "ongoing")
                + (" (patient-reported)" if r.get("reportedBoolean") else ""))
    if t == "Observation":
        q = r.get("valueQuantity", {})
        value = q.get("value", r.get("valueInteger", r.get("valueBoolean")))
        unit = f" {q['unit']}" if q.get("unit") not in (None, "{score}") else ""
        flag = f" ({r['interpretation'][0]['text']})" if r.get("interpretation") else ""
        return f"{r['code']['text']} = {value}{unit}{flag}"
    if t == "ImagingStudy":
        return f"{r['modality'][0]['code']} {r['description']}"
    if t == "DiagnosticReport":
        return f"CPT {r['code']['coding'][0]['code']} report: {r['conclusion']}"
    return ""


def summarize(bundle: dict) -> list[str]:
    """One line per injected resource: date, type, what it is (undated resources first)."""
    by_url = {e["fullUrl"]: e["resource"] for e in bundle["entry"]}
    rows = []
    for e in injected(bundle):
        r = e["resource"]
        when = (r.get("period", {}).get("start") or r.get("performedPeriod", {}).get("start")
                or r.get("started")
                or r.get("authoredOn") or r.get("effectiveDateTime") or r.get("onsetDateTime")
                or r.get("date") or "")[:10]
        rows.append((when, r["resourceType"], _describe(r, by_url)))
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
        relabelled = sum({"system": TAG_SYSTEM, "code": "payer-relabelled"}
                         in e["resource"].get("meta", {}).get("tag", []) for e in built["entry"])
        print(f"{cid}: {len(built['entry'])} entries ({sum(counts.values())} injected: "
              f"{', '.join(f'{t} {n}' for t, n in sorted(counts.items()))}; "
              f"{relabelled} base claims relabelled to {payers.CHP}) -> {out}")
        if args.summary:
            for line in summarize(built):
                print(f"    {line}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
