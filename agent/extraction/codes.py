"""Standard codes the extractor recognises, read from the verified code table (never typed by hand;
see CLAUDE.md). The table lists codes, not cases, so reading it tells the extractor nothing about
any scenario."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

TABLE = Path(__file__).resolve().parents[2] / "data" / "generators" / "config" / "verified_codes.json"

SPINE_SURGERY = ("lumbar_laminectomy", "lumbar_discectomy", "lumbar_fusion")
INJECTIONS = ("lumbar_epidural_injection", "lumbar_transforaminal_injection")
PT = ("pt_eval_low", "pt_eval_moderate", "pt_eval_high", "therapeutic_exercise")
CHIRO = ("chiropractic_manipulation",)
LABS = ("esr", "crp", "alkaline_phosphatase", "wbc")
# conditions that matter for back imaging, matched by code (a display such as "Osteitis deformans
# of vertebrae" for Paget's disease need not contain a recognisable word)
HISTORY = {"icd10cm": ("breast_cancer", "prostate_cancer", "lung_cancer", "multiple_myeloma",
                       "rheumatoid_arthritis", "lupus", "ankylosing_spondylitis", "hiv",
                       "multiple_sclerosis", "als", "pagets_disease"),
           "snomed": ("iv_drug_use",)}
INJURIES = {"icd10cm": ("lower_back_injury", "lumbar_fracture")}


@cache
def table() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def code(system: str, key: str) -> str:
    return table()[system][key]["code"]


def codes(system: str, keys: tuple[str, ...]) -> dict[str, str]:
    """code -> key for the given keys of one system."""
    return {code(system, k): k for k in keys}


def back_pain_codes() -> set[str]:
    t = table()
    return {t["icd10cm"]["low_back_pain"]["code"], t["icd10cm"]["lumbar_radiculopathy"]["code"],
            t["snomed"]["low_back_pain"]["code"]}


def keyed(groups: dict[str, tuple[str, ...]]) -> set[str]:
    """Every code of the given keys, per system; a key missing from the table is skipped."""
    t = table()
    return {t[system][k]["code"] for system, keys in groups.items() for k in keys
            if k in t.get(system, {})}


def history_codes() -> set[str]:
    return keyed(HISTORY)


def injury_codes() -> set[str]:
    return keyed(INJURIES)
