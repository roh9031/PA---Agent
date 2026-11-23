"""Remove everything that tells the agent which records were planted for a test case.

The built charts mark every injected resource, and HAPI keeps those marks. Returned as is, they would
let the agent find the answer key's evidence without reading the chart. Rules (the same ones as the
extractor's chart reader, docs/design/extractor.md section 2):

- `meta` is dropped whole: its tags carry `urn:pa-agent:` injected / case-id / note-slot /
  payer-relabelled marks. The service reports `lastUpdated` separately (it is the HAPI load time,
  the same for a case's injected and Synthea resources).
- Every `tag` and `identifier` entry with a `urn:pa-agent:` system is dropped, wherever it occurs
  (note-slot identifiers "mri-0001:note-0", practitioner roster ids).
- Resource ids, and the ids inside references, are replaced with opaque ids. Injected ids are uuid5
  and Synthea's are not, so the real ids alone would show which resources were planted.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import os
import re

LOCAL_PREFIX = "urn:pa-agent:"
# "Condition/abc", "http://host/fhir/Condition/abc", "Condition/abc/_history/2"
_REFERENCE = re.compile(r"^(?:.*/)?(?P<type>[A-Z][A-Za-z]+)/(?P<id>[A-Za-z0-9\-.]{1,64})"
                        r"(?:/_history/[^/]+)?$")


class OpaqueIds:
    """Real id <-> opaque id, stable for the life of one server.

    The opaque id is a keyed hash of the real one, so the same resource always gets the same id
    within a run (references line up across tool calls), every id has the same shape, and nothing
    about the real id can be read from it. The map back to real ids stays inside the server; no
    tool exposes it.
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


def strip_local(node) -> None:
    """Drop `urn:pa-agent:` tags and identifiers anywhere in a resource (in place)."""
    if isinstance(node, dict):
        for key in ("tag", "identifier"):
            if isinstance(node.get(key), list):
                node[key] = [x for x in node[key] if not (
                    isinstance(x, dict) and str(x.get("system", "")).startswith(LOCAL_PREFIX))]
                if not node[key]:
                    node.pop(key)
        for value in node.values():
            strip_local(value)
    elif isinstance(node, list):
        for value in node:
            strip_local(value)


def _rewrite_references(node, ids: OpaqueIds) -> None:
    if isinstance(node, dict):
        ref = node.get("reference")
        if isinstance(ref, str):
            m = _REFERENCE.match(ref)
            if m:
                node["reference"] = f"{m['type']}/{ids.to_opaque(m['type'], m['id'])}"
        for value in node.values():
            _rewrite_references(value, ids)
    elif isinstance(node, list):
        for value in node:
            _rewrite_references(value, ids)


def sanitize(resource: dict, ids: OpaqueIds | None) -> dict:
    """A cleaned copy of one resource. With `ids=None`, real ids are kept (tags still stripped)."""
    r = copy.deepcopy(resource)
    r.pop("meta", None)
    strip_local(r)
    if ids is not None:
        if "id" in r:
            r["id"] = ids.to_opaque(r["resourceType"], r["id"])
        _rewrite_references(r, ids)
    return r
