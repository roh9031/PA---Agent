"""Payer policy service: the reviewed rulebooks behind the Policy MCP tools (server.py). The
contract is mcp_servers/payer_policy/README.md.

**It serves, it never decides**: check_pa_required says whether a service needs prior
authorization under a policy, get_policy_criteria hands out the policy encoding for the policy
engine (agent/criteria/engine.py, which the orchestrator calls), and get_required_attachments lists
the documents that support each gate and criterion. A CPT code no policy names is "no policy found"
(unknown), never "not required".

Pure logic: the policies come in already loaded (server.py reads them with
integrity.load_policy, so a policy failing its schema or integrity checks never gets here), so tests
need no files. A refusal is a normal result, never an exception, and every result names its source:
the policy id and version, its effective date and its review status (a policy not yet reviewed
carries a warning).
"""

from __future__ import annotations

import copy
import re

CPT_SYSTEM = "http://www.ama-assn.org/go/cpt"
CPT_SHAPE = re.compile(r"^[0-9]{4}[0-9A-Z]$")


def _text(value) -> str | None:
    """A stripped, non-empty string, else None."""
    return value.strip() if isinstance(value, str) and value.strip() else None


def _warning(policy: dict) -> str | None:
    """The warning every answer from a policy that is not yet reviewed carries (draft, in_review)."""
    status = policy["review"]["status"]
    if status == "reviewed":
        return None
    return (f"{status}: not yet signed off against the payer's source document; for development "
            "only")


class PolicyService:
    def __init__(self, policies: list[dict], require_reviewed: bool = False):
        """policies: loaded policy encodings. require_reviewed: serve only policies whose review
        status is "reviewed" (outside development); the others are reported, not served."""
        self.policies: dict[str, dict] = {}
        for policy in policies:
            if policy["policy_id"] in self.policies:
                raise ValueError(f"policy {policy['policy_id']} is loaded twice")
            self.policies[policy["policy_id"]] = policy
        self.require_reviewed = require_reviewed

    # --- provenance -----------------------------------------------------------------------------

    @staticmethod
    def _source(policy: dict) -> dict:
        status = policy["review"]["status"]
        return {"policy_id": policy["policy_id"], "policy_version": policy["version"],
                "effective_date": policy["source"]["effective_date"], "review_status": status,
                "source_system": f"{policy['policy_id']} {policy['version']} ({status})",
                "last_updated": policy["source"]["effective_date"]}

    def _servable(self, policy: dict) -> bool:
        return not self.require_reviewed or policy["review"]["status"] == "reviewed"

    def _not_served(self, policy: dict) -> dict:
        return {"found": False, **self._source(policy),
                "message": f"{policy['policy_id']} is {policy['review']['status']}; this server "
                           "serves reviewed policies only"}

    def _unknown_policy(self, raw) -> dict:
        return {"found": False, "input": raw, "known_policies": sorted(self.policies),
                "message": f"no policy {raw!r}"}

    def _policies_naming(self, code: str) -> list[dict]:
        """The policies whose services include this CPT code (CPT system only)."""
        return [p for p in self.policies.values()
                if any(s["system"] == CPT_SYSTEM and s["code"] == code
                       for s in p["applies_to"]["services"])]

    @staticmethod
    def _with_warning(out: dict, policy: dict) -> dict:
        warning = _warning(policy)
        if warning:
            out["warning"] = warning
        return out

    # --- tools ----------------------------------------------------------------------------------

    def check_pa_required(self, cpt, product: str = "Commercial", setting: str = "outpatient",
                          payer: str | None = None) -> dict:
        """Whether a service needs prior authorization, from each matching policy's applies_to:
        the CPT among its services, the product among its products, the setting (a policy for "any"
        setting matches every one) and, when given, the payer. required is None when no policy
        matches: unknown, never "not required"."""
        code = _text(cpt)
        query = {"cpt": cpt, "product": product, "setting": setting, "payer": payer}
        if code is None or not CPT_SHAPE.match(code.upper()):
            return {"required": None, "status": "invalid_input", "query": query, "policies": [],
                    "message": "cpt must be a five-character CPT code such as 72148"}
        if _text(product) is None or _text(setting) is None:
            return {"required": None, "status": "invalid_input", "query": query, "policies": [],
                    "message": "product (e.g. Commercial) and setting (e.g. outpatient) are "
                               "required"}
        code = code.upper()
        naming = self._policies_naming(code)
        if not naming:
            return {"required": None, "status": "no_policy", "query": query, "policies": [],
                    "message": f"no policy names CPT {code}: whether prior authorization is "
                               "required is unknown here; ask the payer"}
        matches = []
        for p in naming:
            a = p["applies_to"]
            if _text(product).lower() not in {x.lower() for x in a["products"]}:
                continue
            if a["setting"] != "any" and _text(setting).lower() != a["setting"]:
                continue
            if _text(payer) and _text(payer).lower() != p["source"]["payer"].lower():
                continue
            matches.append(p)
        if not matches:
            covered = [{**self._source(p), "payer": p["source"]["payer"],
                        "products": list(p["applies_to"]["products"]),
                        "setting": p["applies_to"]["setting"]}
                       for p in naming]
            return {"required": None, "status": "no_policy_for_plan", "query": query,
                    "policies": [], "named_by": covered,
                    "message": f"CPT {code} is named only by policies for another payer, product or "
                               "setting: unknown for this plan"}
        served = [p for p in matches if self._servable(p)]
        if not served:
            return {"required": None, "status": "not_reviewed", "query": query, "policies": [],
                    "message": "no matching policy is reviewed yet; this server serves reviewed "
                               "policies only"}
        policies = []
        for p in served:
            service = next(s for s in p["applies_to"]["services"]
                           if s["system"] == CPT_SYSTEM and s["code"] == code)
            entry = {**self._source(p), "title": p["title"], "payer": p["source"]["payer"],
                     "prior_auth_required": p["applies_to"]["prior_auth_required"],
                     "service": {"system": service["system"], "code": code,
                                 "display": service["display"]}}
            policies.append(self._with_warning(entry, p))
        return {"required": any(e["prior_auth_required"] for e in policies), "status": "found",
                "query": query, "policies": policies}

    def get_policy_criteria(self, policy_id=None, cpt=None) -> dict:
        """The whole policy encoding (gates, criteria, evidence types, parameters, evaluation
        settings and decision block) for the policy engine, found by its id or by a CPT code it
        names. A copy: a caller can never change the served policy."""
        pid, code = _text(policy_id), _text(cpt)
        if (pid is None) == (code is None):
            return {"found": False, "input": {"policy_id": policy_id, "cpt": cpt},
                    "message": "give exactly one of policy_id or cpt"}
        if code is not None:
            naming = self._policies_naming(code.upper())
            if not naming:
                return {"found": False, "input": {"cpt": cpt},
                        "message": f"no policy names CPT {code.upper()}"}
            if len(naming) > 1:
                return {"found": False, "input": {"cpt": cpt},
                        "candidates": [self._source(p) for p in naming],
                        "message": f"several policies name CPT {code.upper()}; pass a policy_id"}
            policy = naming[0]
        else:
            policy = self.policies.get(pid)
            if policy is None:
                return self._unknown_policy(policy_id)
        if not self._servable(policy):
            return self._not_served(policy)
        out = {"found": True, **self._source(policy), "title": policy["title"],
               "gates": [g["id"] for g in policy["gates"]],
               "criteria": [{"id": c["id"], "title": c["title"]} for c in policy["criteria"]],
               "policy": copy.deepcopy(policy)}
        return self._with_warning(out, policy)

    def get_required_attachments(self, policy_id, criteria=None) -> dict:
        """The documents that support the chosen gates and criteria (all of them when criteria is
        None; else one id or a list, e.g. "C1" or ["G2_orderer", "C1"]), in the policy's document
        order, each with the ids it supports. Unknown ids are problems, not exceptions."""
        policy = self.policies.get(_text(policy_id) or "")
        if policy is None:
            return self._unknown_policy(policy_id)
        if not self._servable(policy):
            return self._not_served(policy)
        items = {item["id"]: item for item in [*policy["gates"], *policy["criteria"]]}
        if criteria is None:
            wanted = list(items)
        elif isinstance(criteria, str):
            wanted = [criteria]
        elif isinstance(criteria, list):
            wanted = criteria
        else:
            wanted = []
        if criteria is not None and not isinstance(criteria, (str, list)):
            problems = ["criteria must be an id or a list of ids"]
        elif criteria == []:
            problems = ["criteria is an empty list; leave it out to get every gate and criterion"]
        else:
            problems = []
        chosen = []
        for raw in wanted:
            iid = _text(raw)
            if iid in items and iid not in chosen:
                chosen.append(iid)
            elif iid not in items:
                problems.append(f"no gate or criterion {raw!r} in {policy['policy_id']}")
        supports: dict[str, list[str]] = {}
        for iid in chosen:
            for doc in items[iid].get("supporting_documents", []):
                supports.setdefault(doc, []).append(iid)
        attachments = [{"document": doc, "description": spec["description"],
                        "supports": supports[doc]}
                       for doc, spec in policy["documents"].items() if doc in supports]
        out = {"found": True, **self._source(policy), "requested": chosen,
               "attachments": attachments, "problems": problems}
        return self._with_warning(out, policy)
