"""Read-only HAPI FHIR client for the EHR MCP (standard library only).

Every search follows the bundle's `next` links: HAPI pages its results (20 per page by default), and a
case's chart can hold hundreds of resources (mri-0108: 860), so one request would silently truncate.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "http://localhost:8080/fhir"
PAGE_SIZE = 200


class HapiError(RuntimeError):
    """HAPI could not be reached or answered with an error."""


class HapiClient:
    def __init__(self, base: str = DEFAULT_BASE, timeout: float = 30.0):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _get(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={"Accept": "application/fhir+json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise HapiError(f"HAPI answered {e.code} for {url}") from e
        except urllib.error.URLError as e:
            raise HapiError(f"cannot reach HAPI at {self.base}: {e.reason}") from e

    def read(self, rtype: str, rid: str) -> dict:
        """One resource by type and id."""
        return self._get(f"{self.base}/{rtype}/{urllib.parse.quote(rid, safe='')}")

    def search(self, rtype: str, params: dict[str, str]) -> list[dict]:
        """Every resource matching the search, across all pages."""
        query = urllib.parse.urlencode({**params, "_count": PAGE_SIZE})
        url: str | None = f"{self.base}/{rtype}?{query}"
        out: list[dict] = []
        while url:
            bundle = self._get(url)
            out += [e["resource"] for e in bundle.get("entry", []) if "resource" in e]
            url = next((link["url"] for link in bundle.get("link", [])
                        if link.get("relation") == "next"), None)
        return out
