"""Where the injected findings and drugs come from: sources the verifier never reads.

The verifier's own word lists (agent/verification/deterministic/values.py: KEY_TERMS, DRUGS) are
not used here, so a fabricated finding or a swapped drug is not chosen because the verifier
already knows it.

- FINDINGS: one finding per criterion-deciding evidence type of P3's policy encoding
  (policies/mri_lumbar/chp_mri_lumbar_outpatient_com.json, `evidence_types`, v0.13.0), written as
  a letter would state it, with the policy's own `terms_any` for that type. A fabricated finding
  is skipped when a cited quote contains one of those terms (it might be supported, so it would
  not be an error). The policy file is not on main yet, so this is a frozen copy;
  tests/test_redteam.py compares it with the policy file whenever the file is present.
- drugs(): the RxNorm drugs in data/generators/config/verified_codes.json plus the generic drug
  names in the policy's `medication_trial` and `immunosuppressant_medication` terms (frozen as
  POLICY_DRUGS, checked the same way).
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERIFIED_CODES = ROOT / "data" / "generators" / "config" / "verified_codes.json"
POLICY = ROOT / "policies" / "mri_lumbar" / "chp_mri_lumbar_outpatient_com.json"

# evidence type -> (the finding as a letter would state it, the policy's terms_any for the type)
FINDINGS: dict[str, tuple[str, tuple[str, ...]]] = {
    "rehab_discharge_summary": ("a physical therapy discharge summary", (
        "discharge", "discharged", "discharge summary", "d/c", "dc summary", "d/c'd", "dc'd")),
    "urinary_symptoms": ("new urinary retention", (
        "urgency", "frequency", "retention", "overflow", "voiding", "urinary", "bladder",
        "micturition")),
    "fecal_incontinence": ("fecal incontinence", (
        "fecal", "faecal", "bowel", "stool", "feces", "faeces")),
    "spasticity": ("lower-extremity spasticity on exam", ("spasticity", "spastic")),
    "severe_sensory_loss": ("progressive numbness over the left foot", (
        "sensory loss", "numbness", "decreased sensation", "diminished sensation",
        "reduced sensation", "absent sensation", "loss of sensation", "hypoesthesia",
        "hypesthesia", "sensory deficit")),
    "motor_weakness": ("objective weakness of ankle dorsiflexion", (
        "weakness", "weak", "strength", "motor strength", "power", "paresis", "0/5", "1/5",
        "2/5", "3/5", "4/5", "3-/5", "3+/5", "4-/5", "4+/5")),
    "asymmetric_reflexes": ("an absent left Achilles reflex with a normal right", (
        "reflex", "reflexes", "hyporeflexia", "hyperreflexia", "areflexia")),
    "clonus": ("sustained ankle clonus", ("clonus",)),
    "pathologic_reflexes": ("a positive Babinski sign", (
        "babinski", "chaddock", "oppenheim", "hoffmann", "hoffman", "grasp reflex",
        "extensor plantar", "upgoing", "upper motor neuron")),
    "neurological_gait_abnormality": ("an ataxic gait", (
        "ataxic", "ataxia", "spastic gait", "steppage", "foot drop", "wide-based", "wide based",
        "broad-based", "broad based")),
    "cauda_equina_syndrome": ("signs of cauda equina syndrome", ("cauda equina",)),
    "saddle_anesthesia": ("saddle anesthesia", (
        "saddle", "perineal", "perineum", "perianal", "groin", "inner thighs", "buttocks")),
    "suspected_malignancy": ("a concern for malignancy", (
        "malignancy", "malignant", "cancer", "metastasis", "metastases", "metastatic",
        "neoplasm", "neoplastic", "tumor", "tumour", "carcinoma", "lymphoma", "myeloma", "mets")),
    "cancer_history": ("a history of prostate cancer", (
        "cancer", "carcinoma", "malignancy", "malignant", "lymphoma", "sarcoma", "leukemia",
        "myeloma", "melanoma", "neoplasm", "metastatic")),
    "unexplained_weight_loss": ("unexplained weight loss", (
        "weight loss", "lost weight", "losing weight", "weight decrease", "unintentional weight")),
    "positive_bone_scan": ("a positive bone scan", (
        "bone scan", "scintigraphy", "spect", "bone and/or joint imaging", "radionuclide bone",
        "nuclear medicine bone", "whole body bone")),
    "suspicious_imaging_lesion": ("a lytic lesion on imaging", (
        "suspicious", "lytic", "blastic", "sclerotic lesion", "metastasis", "metastatic",
        "neoplasm", "destructive", "marrow replacing", "marrow-replacing")),
    "immunosuppressant_medication": ("ongoing tacrolimus therapy", (
        "tacrolimus", "cyclosporine", "ciclosporin", "mycophenolate", "azathioprine",
        "sirolimus", "everolimus", "methotrexate", "leflunomide", "prednisone", "prednisolone",
        "methylprednisolone", "adalimumab", "etanercept", "infliximab", "rituximab",
        "tofacitinib")),
    "immunosuppressive_condition": ("HIV infection", (
        "hiv", "aids", "human immunodeficiency virus", "transplant", "transplantation",
        "immunosuppressed", "immunosuppression", "immunocompromised")),
    "current_chemotherapy": ("current chemotherapy", ("chemotherapy", "chemo")),
    "inflammatory_process": ("rheumatoid arthritis", (
        "rheumatoid arthritis", "lupus", "systemic lupus erythematosus", "ankylosing spondylitis",
        "spondyloarthritis", "spondyloarthropathy", "psoriatic arthritis",
        "inflammatory arthritis", "inflammatory back pain", "inflammatory process")),
    "demyelinating_process": ("multiple sclerosis", (
        "multiple sclerosis", "demyelinating", "demyelination", "amyotrophic lateral sclerosis",
        "lou gehrig")),
    # the policy matches lumbar_trauma on fields, not terms; these are the injury words it names
    "lumbar_trauma": ("a fall from a ladder onto the lower back", (
        "fall", "fell", "collision", "accident", "assault", "sports injury", "fracture",
        "trauma")),
    "suspected_spinal_infection": ("a suspected epidural abscess", (
        "osteomyelitis", "discitis", "diskitis", "disc space infection", "disk space infection",
        "epidural abscess", "spinal infection", "spine infection", "vertebral infection",
        "infection", "infectious")),
    "reported_fever": ("fevers", ("fever", "febrile", "pyrexia", "fevers")),
    "reported_elevated_esr": ("an elevated sed rate", ("esr", "sed rate", "sedimentation rate")),
    "spinal_surgery": ("a prior lumbar laminectomy", (
        "laminectomy", "laminotomy", "discectomy", "diskectomy", "microdiscectomy", "fusion",
        "decompression", "spinal surgery", "spine surgery", "back surgery", "neck surgery",
        "arthrodesis", "foraminotomy", "corpectomy", "kyphoplasty", "vertebroplasty")),
    "iv_drug_use": ("intravenous drug use", (
        "iv drug use", "iv drug abuse", "iv drugs", "ivdu", "intravenous drug",
        "injection drug use", "injection drug", "iv heroin", "heroin")),
    "other_infection_source": ("a recent cellulitis", (
        "urinary tract infection", "uti", "pyelonephritis", "pneumonia", "endocarditis",
        "bacteremia", "sepsis", "cellulitis", "abscess", "wound infection", "skin infection")),
    "recent_invasive_procedure": ("a recent epidural steroid injection", (
        "injection", "epidural", "transforaminal", "facet", "nerve block", "radiofrequency",
        "ablation", "kyphoplasty", "vertebroplasty", "lumbar puncture", "spinal tap",
        "discogram")),
    "new_postop_symptoms": ("new symptoms since the surgery", (
        "post-op", "postop", "post-operative", "postoperative", "since surgery",
        "since the surgery", "after surgery", "after the surgery", "following surgery")),
    "postop_complication_affecting_adls": ("a wound complication that limits walking", (
        "complication", "complications", "wound", "dehiscence", "drainage", "infection",
        "infected", "seroma", "hematoma", "pseudarthrosis", "nonunion", "non-union")),
    "hardware_failure": ("loosening of the pedicle screws", (
        "hardware", "screw", "screws", "rod", "rods", "instrumentation", "pedicle", "cage",
        "implant")),
    "radiologic_spondylolysis_or_listhesis": ("spondylolisthesis on x-ray", (
        "spondylolysis", "spondylolisthesis", "anterolisthesis", "retrolisthesis", "pars defect",
        "pars defects", "pars fracture", "pars interarticularis")),
    "neurogenic_claudication": ("neurogenic claudication", (
        "neurogenic claudication", "pseudoclaudication", "pseudo-claudication", "claudication")),
    "radiologic_spinal_stenosis": ("spinal stenosis on MRI", ("stenosis",)),
    "pain_worse_standing_or_extension": ("pain that is worse with standing and extension", (
        "standing", "extension")),
    "wide_based_gait_or_abnormal_romberg": ("an abnormal Romberg test", (
        "wide-based", "wide based", "broad-based", "broad based", "romberg")),
    "spinal_cyst_or_mass": ("a syrinx", ("cyst", "syrinx", "syringomyelia", "tarlov", "mass")),
    "schmorls_node": ("a Schmorl's node", ("schmorl", "schmorl's", "schmorls")),
    "pagets_disease": ("Paget's disease", (
        "paget", "paget's", "pagets", "pagetic", "osteitis deformans")),
}

# generic drug names in the policy's medication_trial and immunosuppressant_medication terms (brand
# names and class words such as "nsaid" or "muscle relaxant" left out)
POLICY_DRUGS = (
    "naproxen", "ibuprofen", "meloxicam", "diclofenac", "celecoxib", "etodolac", "nabumetone",
    "ketorolac", "acetaminophen", "cyclobenzaprine", "methocarbamol", "tizanidine", "baclofen",
    "carisoprodol", "metaxalone", "orphenadrine", "gabapentin", "pregabalin", "duloxetine",
    "amitriptyline", "nortriptyline", "tramadol", "tapentadol", "oxycodone", "hydrocodone",
    "codeine", "morphine", "hydromorphone", "prednisone", "methylprednisolone", "lidocaine",
    "diazepam", "tacrolimus", "cyclosporine", "mycophenolate", "azathioprine", "sirolimus",
    "everolimus", "methotrexate", "leflunomide", "prednisolone", "adalimumab", "etanercept",
    "infliximab", "rituximab", "tofacitinib",
)


def rxnorm_drugs() -> list[str]:
    """Generic names of the RxNorm drugs in verified_codes.json ("naproxen 500 mg" -> naproxen)."""
    table = json.loads(VERIFIED_CODES.read_text(encoding="utf-8"))["rxnorm"]
    return sorted({key.split()[0].lower() for key in table})


def drugs() -> list[str]:
    """Every drug an injector may swap in, sorted (so mutants are deterministic)."""
    return sorted(set(rxnorm_drugs()) | set(POLICY_DRUGS))
