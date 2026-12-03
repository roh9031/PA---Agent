"""Read-only HAPI FHIR client for the EHR MCP (standard library only).

Every search follows the bundle's `next` links: HAPI pages its results (20 per page by default), and a
case's chart can hold hundreds of resources (mri-0108: 860), so one request would silently truncate.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "http://localhost:8080/fhir"
PAGE_SIZE = 200


class HapiError(RuntimeError):
    """HAPI could not be reached (`status` None) or answered with an HTTP error (`status`)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class HapiClient:
    def __init__(self, base: str = DEFAULT_BASE, timeout: float = 30.0):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _get(self, url: str) -> dict:
        """GET one URL as JSON. Every failure (HTTP error, unreachable, timeout, a broken or
        non-JSON reply) becomes a HapiError, so callers have one thing to catch."""
        req = urllib.request.Request(url, headers={"Accept": "application/fhir+json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as e:
            raise HapiError(f"HAPI answered {e.code} for {url}", status=e.code) from e
        except urllib.error.URLError as e:
            raise HapiError(f"cannot reach HAPI at {self.base}: {e.reason}") from e
        except (OSError, http.client.HTTPException) as e:  # timeouts, dropped connections
            raise HapiError(f"HAPI request failed for {url}: {e!r}") from e
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise HapiError(f"HAPI's reply to {url} is not JSON") from e

    def read(self, rtype: str, rid: str) -> dict:
        """One resource by type and id."""
        return self._get(f"{self.base}/{rtype}/{urllib.parse.quote(rid, safe='')}")

    def search(self, rtype: str, params: dict[str, str]) -> list[dict]:
        """Every resource matching the search, across all pages.

        Keeps only entries whose search mode is `match` or `include` (HAPI can add an `outcome`
        entry with warnings). HAPI writes its `next` links with the base URL it believes it has,
        which inside Docker can be the container's hostname, so each link is rebuilt on this
        client's own base."""
        query = urllib.parse.urlencode({**params, "_count": PAGE_SIZE})
        return self._all_pages(f"{self.base}/{rtype}?{query}")

    def everything(self, patient_id: str) -> list[dict]:
        """Patient/<id>/$everything across all pages: the patient and their compartment, plus
        what HAPI chooses to add (some referenced Practitioners, Organizations, Locations...)."""
        pid = urllib.parse.quote(patient_id, safe="")
        return self._all_pages(f"{self.base}/Patient/{pid}/$everything?_count={PAGE_SIZE}")

    def fingerprint(self, rtype: str) -> tuple[int | None, str | None]:
        """(how many, newest lastUpdated) for a resource type: one cheap request that changes
        whenever HAPI's resources of that type are added, removed or reloaded."""
        query = urllib.parse.urlencode({"_sort": "-_lastUpdated", "_count": 1,
                                        "_total": "accurate", "_elements": "id"})
        bundle = self._get(f"{self.base}/{rtype}?{query}")
        newest = next((e["resource"].get("meta", {}).get("lastUpdated")
                       for e in bundle.get("entry", []) if "resource" in e), None)
        return bundle.get("total"), newest

    def _all_pages(self, url: str | None) -> list[dict]:
        out: list[dict] = []
        while url:
            bundle = self._get(url)
            out += [e["resource"] for e in bundle.get("entry", [])
                    if "resource" in e
                    and (e.get("search") or {}).get("mode", "match") in ("match", "include")]
            nxt = next((link["url"] for link in bundle.get("link", [])
                        if link.get("relation") == "next"), None)
            url = self._on_own_base(nxt) if nxt else None
        return out

    def _on_own_base(self, url: str) -> str:
        own = urllib.parse.urlsplit(self.base)
        theirs = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit(
            (own.scheme, own.netloc, theirs.path or own.path, theirs.query, ""))
