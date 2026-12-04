"""The extractor's view of one patient's chart, read from a FHIR bundle (docs/design/extractor.md, s2).

A stand-in for P2's EHR MCP: it takes a bundle dict (today a built bundle from data/synthea/built/;
later the MCP's output) and never reads anything else. It never opens data/scenarios/ or data/notes/:
the spec and the gold evidence maps are the answer key, and a test scans this package for them.

Sanitizing, because the built bundle leaks the answer:
- every meta.tag and identifier with a `urn:pa-agent:` system is dropped (the injected / case-id /
  note-slot tags, note-slot identifiers "mri-0001:note-0", roster and coverage identifiers);
- the model only ever sees opaque ids (N1, N2, ... for notes, in date order), because injected ids
  are uuid5 and Synthea's are not. Facts carry the real resource id, so citations point at the chart.

Note text is the attachment decoded exactly (UTF-8); character offsets index that string as is.
"""

from __future__ import annotations

import base64
import copy
import hashlib
from dataclasses import dataclass, field
from datetime import date, timedelta

LOCAL_PREFIX = "urn:pa-agent:"
NOTE_WINDOW_DAYS = 365  # decision 4: notes the LLM reads, counted back from the MRI order
MRI_CPT = {"72148", "72149", "72158"}


@dataclass
class Note:
    id: str            # opaque id shown to the model (N1, N2, ...)
    ref: str           # the real reference, DocumentReference/<id>
    date: date | None
    type: str
    title: str
    author: str
    credential: str
    specialty: str
    service: str
    text: str


@dataclass
class Chart:
    patient_id: str
    birth_date: date | None
    sex: str
    order_date: date | None
    notes: list[Note]
    resources: dict[str, dict] = field(default_factory=dict)  # "Type/id" -> sanitized resource
    # the end of the evidence window: the PA submission date when the caller knows it, else the
    # latest clinical date in the chart (never before the order). Evidence recorded between the
    # order and the submission (a follow-up pain score) counts.
    as_of: date | None = None

    def of_type(self, rtype: str) -> list[dict]:
        return [r for ref, r in self.resources.items() if ref.split("/", 1)[0] == rtype]

    @property
    def window_end(self) -> date | None:
        return self.as_of or self.order_date

    def in_window(self, d: date | None) -> bool:
        """Inside the evidence window: 365 days before the order up to window_end."""
        if d is None or self.order_date is None:
            return True
        return self.order_date - timedelta(days=NOTE_WINDOW_DAYS) <= d <= self.window_end


def sanitize(resource: dict) -> dict:
    """A copy without urn:pa-agent tags or identifiers (anywhere they occur in the resource)."""
    r = copy.deepcopy(resource)
    _strip(r)
    meta = r.get("meta")
    if isinstance(meta, dict) and not meta:
        r.pop("meta")
    return r


def _local(x) -> bool:
    return isinstance(x, dict) and str(x.get("system", "")).startswith(LOCAL_PREFIX)


def _strip(node) -> None:
    """Drop urn:pa-agent tags, identifiers and codings (a coded concept keeps its text, e.g. the
    "PT" / "DC" credential), in list form and in the single-object Reference.identifier form."""
    if isinstance(node, dict):
        for key in ("tag", "identifier", "coding"):
            if isinstance(node.get(key), list):
                node[key] = [x for x in node[key] if not _local(x)]
                if not node[key]:
                    node.pop(key)
            elif _local(node.get(key)):
                node.pop(key)
        for v in node.values():
            _strip(v)
    elif isinstance(node, list):
        for v in node:
            _strip(v)


def day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value[:10]) if value else None
    except ValueError:
        return None


def _ref_id(ref: str) -> str:
    """urn:uuid:<id>, Type/<id>, an absolute URL or a versioned ref (.../Type/<id>/_history/n) ->
    <id>. A reference by identifier only has no id: ""."""
    ref = (ref or "").split("/_history/", 1)[0]
    return ref.rsplit(":", 1)[-1].rsplit("/", 1)[-1]


def text_of(concept: dict | None) -> str:
    if not concept:
        return ""
    return concept.get("text") or next((c.get("display", "") for c in concept.get("coding", [])), "")


# resource types whose dates are clinical events (Claim / EOB / Provenance / Coverage are not)
CLINICAL_TYPES = {"Observation", "Encounter", "Procedure", "Condition", "MedicationRequest",
                  "DiagnosticReport", "ImagingStudy", "DocumentReference", "ServiceRequest",
                  "Immunization", "CarePlan"}
DATE_KEYS = ("effectiveDateTime", "performedDateTime", "authoredOn", "onsetDateTime",
             "recordedDate", "date", "issued", "started", "occurrenceDateTime")


def latest_clinical_date(resources: dict[str, dict]) -> date | None:
    days = []
    for r in resources.values():
        if r.get("resourceType") not in CLINICAL_TYPES:
            continue
        for key in DATE_KEYS:
            if isinstance(r.get(key), str):
                days.append(day(r[key]))
        for key in ("period", "performedPeriod", "effectivePeriod"):
            if isinstance(r.get(key), dict) and r[key].get("start"):
                days.append(day(r[key]["start"]))
    return max((d for d in days if d), default=None)


def load_chart(bundle: dict, as_of: date | None = None) -> Chart:
    """as_of: the PA submission date if known; else the latest clinical date in the chart."""
    resources: dict[str, dict] = {}
    by_id: dict[str, dict] = {}
    for e in bundle.get("entry", []):
        r = sanitize(e["resource"])
        ref = f"{r['resourceType']}/{r.get('id', '')}"
        resources[ref] = r
        by_id[r.get("id", "")] = r

    patient = next((r for r in resources.values() if r["resourceType"] == "Patient"), {})
    orders = [r for r in resources.values() if r["resourceType"] == "ServiceRequest"
              and any(c.get("code") in MRI_CPT for c in r.get("code", {}).get("coding", []))]
    order = max(orders, key=lambda r: r.get("authoredOn", ""), default=None)
    chart = Chart(patient_id=f"Patient/{patient.get('id', '')}",
                  birth_date=day(patient.get("birthDate")), sex=patient.get("gender", ""),
                  order_date=day((order or {}).get("authoredOn")), notes=[], resources=resources)
    latest = latest_clinical_date(resources)
    chart.as_of = as_of or (max(latest, chart.order_date) if latest and chart.order_date
                            else latest or chart.order_date)

    notes = []
    for ref, r in resources.items():
        if r["resourceType"] != "DocumentReference":
            continue
        att = next((c.get("attachment", {}) for c in r.get("content", [])
                    if c.get("attachment", {}).get("data")), None)
        if not att:
            continue
        text = base64.b64decode(att["data"]).decode("utf-8")
        name, cred, spec = practitioner(chart, (r.get("author") or [None])[0])
        enc = by_id.get(_ref_id(((r.get("context") or {}).get("encounter") or [{}])[0]
                                .get("reference", "")))
        service = (enc or {}).get("serviceType", {}).get("text") or text_of(
            ((enc or {}).get("type") or [None])[0])
        notes.append(Note("", ref, day(r.get("date")), text_of(r.get("type")),
                          r.get("description", ""), name, cred, spec, service or "", text))
    # opaque ids in date order; ties broken by a hash so bundle order (injected last) never shows
    notes.sort(key=lambda n: (n.date or date.min, hashlib.sha256(n.ref.encode()).hexdigest()))
    for i, n in enumerate(notes, 1):
        n.id = f"N{i}"
    chart.notes = notes
    return chart


def practitioner(chart: Chart, ref: dict | None) -> tuple[str, str, str]:
    """(name, credential, specialty) for a reference, using the chart's resources."""
    if not ref or "reference" not in ref:
        return "", "", ""
    pid = _ref_id(ref["reference"])
    p = chart.resources.get(f"Practitioner/{pid}") if pid else None
    if not p:
        return "", "", ""
    n = (p.get("name") or [{}])[0]
    name = " ".join([*n.get("prefix", []), *n.get("given", []), n.get("family", "")]).strip()
    cred = text_of((p.get("qualification") or [{}])[0].get("code"))
    spec = next((text_of((r.get("specialty") or [{}])[0]) for r in chart.of_type("PractitionerRole")
                 # Synthea roles name their practitioner by identifier only (no reference)
                 if _ref_id((r.get("practitioner") or {}).get("reference", "")) == pid), "")
    return name, cred, spec


def resolve(chart: Chart, ref: dict | None) -> dict | None:
    if not ref or "reference" not in ref:
        return None
    rid = _ref_id(ref["reference"])
    return next((r for k, r in chart.resources.items() if k.endswith(f"/{rid}")), None)
