"""Remove everything that tells the agent which records were planted for a test case.

The built charts mark every injected resource, and HAPI keeps those marks. Returned as is, they would
let the agent find the answer key's evidence without reading the chart. Rules:

- `urn:pa-agent:` tags, identifiers and codings are dropped wherever they occur. This is the
  extractor's own sanitizer (`agent.extraction.chart.sanitize`), imported rather than copied so the
  two can never drift apart. A coded concept keeps its `text` (the "PT" / "DC" credential), because
  the extractor reads the text.
- `meta` is dropped whole (version, profile and anything else the loader left there). The service
  reports `lastUpdated` separately: it is the HAPI load time, the same for a case's injected and
  Synthea resources.
- References are written one way, `Type/id`, with no server base URL and no `/_history/n`.
- Ids stay real by default: facts cite real resource ids so the verifier and the nurse UI can open
  the record, and the LLM never sees ids (the extractor shows it N1, N2, ...). `OpaqueIds` is an
  option for a caller that hands records to a model directly: it replaces resource ids and the ids
  inside references with keyed opaque ids (injected ids are uuid5 and Synthea's are not), and drops
  identifiers whose value is a `urn:uuid:` restating a real id.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re

from agent.extraction.chart import LOCAL_PREFIX
from agent.extraction.chart import sanitize as strip_local

__all__ = ["LOCAL_PREFIX", "OpaqueIds", "parse_reference", "sanitize", "strip_local"]

# "Condition/abc", "http://host/fhir/Condition/abc", "Condition/abc/_history/2"
_REFERENCE = re.compile(r"^(?:.*/)?(?P<type>[A-Z][A-Za-z]+)/(?P<id>[A-Za-z0-9\-.]{1,64})"
                        r"(?:/_history/[^/]+)?$")
_OPAQUE = re.compile(r"x[0-9a-f]{20}")


def parse_reference(ref: str | None) -> tuple[str, str] | None:
    """(type, id) for a literal reference in any of HAPI's forms, else None (a contained '#x',
    a conditional 'Practitioner?identifier=...' or an identifier-only reference)."""
    m = _REFERENCE.match(ref or "")
    return (m["type"], m["id"]) if m else None


class OpaqueIds:
    """Real id <-> opaque id, stable for the life of one server.

    The opaque id is a keyed hash of the real one, so the same resource always gets the same id
    within a run (references line up across tool calls), every id has the same shape, and nothing
    about the real id can be read from it. The map back to real ids stays inside the server; no
    tool exposes it. A new secret per start means ids change on every restart.
    """

    def __init__(self, secret: bytes | None = None):
        self._secret = secret or os.urandom(32)
        self._real: dict[str, str] = {}

    def to_opaque(self, rtype: str, rid: str) -> str:
        digest = hmac.new(self._secret, f"{rtype}/{rid}".encode(), hashlib.sha256).hexdigest()
        oid = f"x{digest[:20]}"
        self._real[f"{rtype}/{oid}"] = rid
        return oid

    def to_real(self, rtype: str, oid: str) -> str | None:
        """The real id behind an opaque one handed out earlier, or None."""
        return self._real.get(f"{rtype}/{oid}")

    @staticmethod
    def looks_opaque(value: str) -> bool:
        return bool(_OPAQUE.fullmatch(value))


def _strip_uuid_identifiers(node) -> None:
    """Drop identifiers that just restate a real resource id ("urn:uuid:<id>")."""
    if isinstance(node, dict):
        if isinstance(node.get("identifier"), list):
            node["identifier"] = [x for x in node["identifier"] if not (
                isinstance(x, dict) and str(x.get("value", "")).startswith("urn:uuid:"))]
            if not node["identifier"]:
                node.pop("identifier")
        for value in node.values():
            _strip_uuid_identifiers(value)
    elif isinstance(node, list):
        for value in node:
            _strip_uuid_identifiers(value)


def _rewrite_references(node, ids: OpaqueIds | None) -> None:
    """Every literal reference becomes `Type/id` (the opaque id when `ids` is given)."""
    if isinstance(node, dict):
        parsed = parse_reference(node.get("reference")) if isinstance(
            node.get("reference"), str) else None
        if parsed:
            rtype, rid = parsed
            node["reference"] = f"{rtype}/{ids.to_opaque(rtype, rid) if ids else rid}"
        for value in node.values():
            _rewrite_references(value, ids)
    elif isinstance(node, list):
        for value in node:
            _rewrite_references(value, ids)


def sanitize(resource: dict, ids: OpaqueIds | None = None) -> dict:
    """A cleaned copy of one resource. Real ids unless `ids` is given; the input is never changed."""
    r = strip_local(resource)  # a deep copy
    r.pop("meta", None)
    if ids is not None:
        _strip_uuid_identifiers(r)
        if "id" in r:
            r["id"] = ids.to_opaque(r["resourceType"], r["id"])
    _rewrite_references(r, ids)
    return r
