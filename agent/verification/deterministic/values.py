"""The checkable values in a piece of text: dates, numbers and drug names.

The same functions read a letter sentence and the quotes it cites, so "a value in the letter must
appear in a cited quote" compares like with like. Codes (CPT, ICD-10-CM), [F#] tags and criterion
numbers ("criterion 9", "C9") are not clinical values and are removed before numbers are read.
"""

from __future__ import annotations

import re
from datetime import date

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_US = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b")
_NAMED = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?"
                    r"\s+(\d{4})\b", re.IGNORECASE)

_TAG = re.compile(r"\[\s*F\d+(?:\s*,\s*F\d+)*\s*\]")  # [F#] tags only, not other brackets
_ICD = re.compile(r"\b[A-Z]\d{2}(?:\.[0-9A-Z]{1,4})?\b")
_CPT = re.compile(r"\b\d{5}\b")
_CRITERION = re.compile(r"\b(?:criteri(?:on|a)\s+\d+(?:\s*(?:,\s*(?:and|or)?|and|or)\s*\d+)*|"
                        r"C\d{1,2})\b", re.IGNORECASE)
# a score on a fixed scale: only the score is a value ("7/10" -> 7; "3/5" -> 3)
_SCALE = re.compile(r"\b(\d+(?:\.\d+)?)\s*/\s*(?:10|5)\b")
# "x6" and "6wk" are numbers; spine levels ("L4", "S1", "T12") are not
_NUMBER = re.compile(r"(?<![A-WYZa-wyz0-9_.])\d+(?:\.\d+)?")
WORD_NUMBERS = {w: n for n, w in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
     "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
     "nineteen", "twenty"])}
WORD_NUMBERS |= {w: 10 * n for n, w in enumerate(
    ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2)}
_TENS = r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
_ONES = r"one|two|three|four|five|six|seven|eight|nine"
# a number word counts only as a count or amount ("five visits", "two weeks"), never in ordinary
# prose ("one of her symptoms")
_UNIT = (r"(?:mg|mcg|milligrams?|visits?|sessions?|weeks?|wks?|days?|months?|mos?|years?|"
         r"yrs?|times|tablets?|"
         r"doses?|blocks?|minutes?|mins?|hours?|hrs?|levels?|trials?|courses?|episodes?)\b")
_WORD_NUMBER = re.compile(r"\b(?:(" + _TENS + r")[- ](" + _ONES + r")|("
                          + "|".join(WORD_NUMBERS) + r"))\s+(?:\w+\s+)?" + _UNIT, re.IGNORECASE)
# dosing frequency: "TID" in a note and "three times daily" in a letter are the same number;
# "once" / "twice" only as a frequency ("twice daily"), not "once again"
FREQUENCIES = {"qd": 1, "once": 1, "bid": 2, "twice": 2, "tid": 3, "thrice": 3, "qid": 4}
_FREQUENCY = re.compile(r"\b(qd|bid|tid|qid)\b|\b(once|twice|thrice)\s+(?:a\s+|per\s+)?"
                        r"(?:daily|day|weekly|week|nightly)\b", re.IGNORECASE)

# generic and brand names a back-pain letter might name -> generic
DRUGS = {
    "ibuprofen": "ibuprofen", "advil": "ibuprofen", "motrin": "ibuprofen",
    "naproxen": "naproxen", "aleve": "naproxen", "naprosyn": "naproxen",
    "meloxicam": "meloxicam", "mobic": "meloxicam", "diclofenac": "diclofenac",
    "voltaren": "diclofenac", "celecoxib": "celecoxib", "celebrex": "celecoxib",
    "ketorolac": "ketorolac", "toradol": "ketorolac", "etodolac": "etodolac",
    "nabumetone": "nabumetone", "acetaminophen": "acetaminophen", "tylenol": "acetaminophen",
    "paracetamol": "acetaminophen", "cyclobenzaprine": "cyclobenzaprine",
    "flexeril": "cyclobenzaprine", "methocarbamol": "methocarbamol", "robaxin": "methocarbamol",
    "tizanidine": "tizanidine", "zanaflex": "tizanidine", "baclofen": "baclofen",
    "carisoprodol": "carisoprodol", "soma": "carisoprodol", "metaxalone": "metaxalone",
    "skelaxin": "metaxalone", "gabapentin": "gabapentin", "neurontin": "gabapentin",
    "pregabalin": "pregabalin", "lyrica": "pregabalin", "duloxetine": "duloxetine",
    "cymbalta": "duloxetine", "amitriptyline": "amitriptyline", "nortriptyline": "nortriptyline",
    "tramadol": "tramadol", "ultram": "tramadol", "oxycodone": "oxycodone",
    "hydrocodone": "hydrocodone", "norco": "hydrocodone", "prednisone": "prednisone",
    "methylprednisolone": "methylprednisolone", "medrol": "methylprednisolone",
    "methotrexate": "methotrexate", "tacrolimus": "tacrolimus",
    # more analgesics and adjuncts a back-pain chart may name; a drug missing from this list is
    # still caught when it carries a dose ("X 15 mg", verify._DOSE)
    "hydromorphone": "hydromorphone", "dilaudid": "hydromorphone", "morphine": "morphine",
    "codeine": "codeine", "fentanyl": "fentanyl", "tapentadol": "tapentadol",
    "nucynta": "tapentadol", "oxycontin": "oxycodone", "percocet": "oxycodone",
    "vicodin": "hydrocodone", "buprenorphine": "buprenorphine", "methadone": "methadone",
    "aspirin": "aspirin", "indomethacin": "indomethacin", "ketoprofen": "ketoprofen",
    "diazepam": "diazepam", "valium": "diazepam", "lidocaine": "lidocaine",
    "dexamethasone": "dexamethasone", "triamcinolone": "triamcinolone",
    "venlafaxine": "venlafaxine",
}
_DRUG = re.compile(r"\b(" + "|".join(sorted(DRUGS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
# a drug the list lacks is still a drug when its name ends in a pharmacological naming stem
# ("rituximab", "tofacitinib", "sirolimus", "azathioprine", "lisinopril", "omeprazole")
_DRUG_STEM = re.compile(
    r"\b[a-z]{2,}(?:mab|tinib|limus|sporine|phenolate|thioprine|flunomide|[ae]rcept|acept|profen|"
    r"oxicam|codone|morphone|azepam|azolam|triptyline|oxetine|gabalin|pentin|prazole|sartan|"
    r"[a-z]{2}pril|olol|dipine|tidine|floxacin|mycin|cillin|cycline|statin|azole|olone|isone|"
    r"asone|adrine|edrine|caine|barbital|setron|lukast|gliptin|glitazone|formin|vudine|navir)\b",
    re.IGNORECASE)


def _year(y: str) -> int:
    return int(y) + 2000 if len(y) == 2 else int(y)


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def dates(text: str) -> set[date]:
    out = set()
    for m in _ISO.finditer(text):
        out.add(_safe(int(m[1]), int(m[2]), int(m[3])))
    for m in _US.finditer(text):
        out.add(_safe(_year(m[3]), int(m[1]), int(m[2])))
    for m in _NAMED.finditer(text):
        out.add(_safe(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2])))
    out.discard(None)
    return out


# a date with no year ("01/05", "1/12"): not a score on a 10- or 5-point scale ("7/10", "3/5")
_MONTH_DAY = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])")


# words that put a date next; not "to", "of", "by" or "from", which also lead a score
# ("increased to 7/10", "a score of 7/10")
_DATE_CUE = re.compile(r"\b(?:on|since|until|through|dated)\s*$", re.IGNORECASE)


def _is_month_day(m: re.Match) -> bool:
    """A date without a year. "7/10" and "3/5" are scores (the score is at most the scale) unless a
    date word comes first ("on 7/10"); "12/10" can only be a date."""
    month, day = int(m[1]), int(m[2])
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return False
    looks_like_score = m[2] in ("10", "5") and not m[1].startswith("0") and month <= int(m[2])
    if not looks_like_score:
        return True
    return bool(_DATE_CUE.search(m.string[max(0, m.start() - 12):m.start()]))


def month_days(text: str) -> set[tuple[int, int]]:
    """(month, day) of dates written without a year, after full dates are removed."""
    for rx in (_TAG, _ISO, _US, _NAMED):
        text = rx.sub(" ", text)
    return {(int(m[1]), int(m[2])) for m in _MONTH_DAY.finditer(text) if _is_month_day(m)}


def _without_dates_and_codes(text: str) -> str:
    for rx in (_TAG, _ISO, _US, _NAMED, _CRITERION, _ICD, _CPT, _LEVEL):
        text = rx.sub(" ", text)
    return _MONTH_DAY.sub(lambda m: " " if _is_month_day(m) else m[0], text)


def numbers(text: str) -> set[float]:
    """Clinical numbers: doses, scores (the score of "7/10"), grades, counts, lab values."""
    text = _without_dates_and_codes(text)
    out = {float(m[1]) for m in _SCALE.finditer(text)}
    text = _SCALE.sub(" ", text)
    out |= {float(m[0]) for m in _NUMBER.finditer(text)}
    for m in _WORD_NUMBER.finditer(text):
        out.add(float(WORD_NUMBERS[m[1].lower()] + WORD_NUMBERS[m[2].lower()] if m[1]
                      else WORD_NUMBERS[m[3].lower()]))
    out |= {float(FREQUENCIES[(m[1] or m[2]).lower()]) for m in _FREQUENCY.finditer(text)}
    return out


def drugs(text: str) -> set[str]:
    """Generic names of the drugs named in `text`."""
    named = {DRUGS[m[1].lower()] for m in _DRUG.finditer(text)}
    return named | {m[0].lower() for m in _DRUG_STEM.finditer(text)
                    if m[0].lower() not in DRUGS}


# spine levels ("L4", "L4-L5", "L4-5", "L5-S1", "T12-L1"); not MRI sequences ("T1", "T2")
_LEVEL = re.compile(r"\b(T1[0-2]|L[1-5]|S[1-5])(?:\s*-\s*(T1[0-2]|L[1-5]|S[1-5]|[1-5])\b)?\b")


def levels(text: str) -> set[str]:
    """Spine levels named in `text`, one per vertebra: "L4-5" -> {"L4", "L5"}."""
    out = set()
    for m in _LEVEL.finditer(text):
        out.add(m[1])
        if m[2]:
            out.add(m[2] if not m[2].isdigit() else m[1][0] + m[2])
    return out


# Findings that decide a criterion. A sentence that names one must cite a quote that names it too
# (the left pattern is read in the letter, the right one in the cited quotes): "a PT discharge
# summary was received [F93]" fails when F93 only says "Done w/ PT, 5 visits".
KEY_TERMS = {
    "discharge summary": (r"discharge\w*\s+summar\w*|discharged\s+from", r"discharg"),
    "fracture": (r"fractur\w*", r"fractur|compression\s+(?:fracture|deformit)"),
    "stenosis": (r"stenos[ie]s|stenotic", r"stenos|stenotic"),
    "spondylolysis/listhesis": (r"spondylol\w+|listhesis|pars\s+defect",
                                r"spondylol|listhesis|pars"),
    "cancer": (r"cancer|malignan\w*|metasta\w*|carcinoma|tumou?r|neoplasm",
               r"cancer|malignan|metasta|carcinoma|tumou?r|neoplasm|lesion|\bmass(?:es)?\b"),
    "fever": (r"fever|febrile",
              r"fever|febrile|\btemp(?:erature)?\b|\b3[89]\.\d|\b10[0-4](?:\.\d)?\b"),
    "infection": ((r"infect\w*|abscess|osteomyelitis|discitis|cellulitis|pneumonia|endocarditis|"
                  r"bacteremia|sepsis|pyelonephritis"),
                  (r"infect|abscess|osteomyel|discitis|\bUTI\b|urinary tract|cellulitis|pneumonia|"
                  r"endocarditis|bacteremia|sepsis|pyelonephritis")),
    "IV drug use": (r"(?:\bIV|intravenous|injection)\s+drug|heroin|\bIVDU\b",
                    (r"\bIV\b|intravenous|heroin|\bIVDU\b|inject\w*\s+(?:drug|heroin)|"
                     r"\bdrug\s+(?:use|abuse)")),
    "incontinence/retention": (r"incontinen\w*|retention",
                               r"incontinen|retention|bladder|bowel|\bvoid"),
    "saddle anesthesia": (r"saddle", r"saddle|perineal|perianal"),
    "spasticity": (r"spastic\w*", r"spastic|tone|hypertoni"),
    "sensory loss": ((r"numb\w*|sensory\s+(?:loss|deficit)|"
                      r"(?:decreased|diminished|reduced|absent)\s+sensation|loss\s+of\s+sensation|"
                      r"hyp(?:o)?esthesi\w*|paresthesi\w*"),
                     (r"numb|sensory|sensation|hypoesth|hypesth|paresthes|tingl|light touch|"
                      r"pinprick")),
    "reflexes": (r"reflex\w*|areflexi\w*", r"reflex|\bDTRs?\b|achilles|patellar|\d\s*\+"),
    # a quote about walking distance is not a gait finding ("legs ache when she walks")
    "gait": (r"ataxi\w*|steppage|foot\s*drop|(?:wide|broad)[- ]based|\bgait\b",
             r"ataxi|steppage|foot ?drop|wide|broad|gait|limp|antalgic|unsteady|shuffl"),
    "Romberg": (r"romberg", r"romberg"),
    "weight loss": (r"weight\s+loss|lost\s+(?:\S+\s+){0,3}?weight|losing\s+weight",
                    r"weight|\blbs?\b|\bkg\b|pounds"),
    "imaging lesion": (r"bone\s+scan|scintigra\w*|\blytic\b|\bblastic\b|lesion",
                       (r"bone scan|scintigra|uptake|lytic|blastic|lesion|metasta|suspicious|"
                       r"\bmass(?:es)?\b")),
    "chemotherapy": (r"chemo\w*", r"chemo"),
    "trauma": ((r"\bfell\b|\bfall\s+(?:from|onto|on|off|down)\b|\bMV[AC]\b|motor\s+vehicle|"
               r"collision|accident|assault\w*|trauma\w*"),
               (r"\bfell\b|\bfall|\bMV[AC]\b|motor vehicle|collision|accident|assault|trauma|"
               r"injur|struck")),
    "ESR": (r"\bESR\b|sed(?:imentation)?\s+rate", r"\bESR\b|sed(?:imentation)? rate"),
    "spinal procedure": ((r"injection|epidural|facet\s+(?:block|joint\s+injection)|nerve\s+block|"
                         r"ablation|lumbar\s+puncture|spinal\s+tap|discogram"),
                         (r"inject|epidural|facet|block|ablat|lumbar puncture|spinal tap|"
                         r"discogram|\bESI\b|\bLP\b")),
    "post-op complication": ((r"complication\w*|\bwound\b|dehiscen\w*|seroma|hematoma|"
                             r"pseudarthros\w*|non-?union"),
                             (r"complicat|wound|dehisc|drainage|seroma|hematoma|pseudarthros|"
                             r"union|infect")),
    "claudication": (r"claudicat\w*",
                     r"claudicat|walk|block|distance|lean|shopping cart|stand"),
    "worse with standing/extension": (
        (r"(?:worse|aggravat\w*|exacerbat\w*|increase\w*)\s+(?:with|by|on)\s+(?:prolonged\s+)?"
        r"(?:standing|extension)"),
        r"stand|extension|extend"),
    "cauda equina": (r"cauda\s+equina", r"cauda equina|\bCES\b"),
    "weakness": (r"weakness|paresis", r"weak|paresis|/\s*5\b|strength"),
    "pathologic reflexes": (r"babinski|clonus|hyperreflexi\w*",
                            r"babinski|clonus|hyperreflex|upgoing|reflex"),
    "Paget's disease": (r"paget|osteitis\s+deformans", r"paget|osteitis deformans"),
    "Schmorl's node": (r"schmorl", r"schmorl"),
    "syrinx/cyst": (r"syrinx|syringomyelia|cyst", r"syrinx|syring|cyst"),
    "surgery": (r"laminectomy|discectomy|fusion|surgery",
                r"laminectomy|discectomy|diskectomy|fusion|surg|post-?op|operat"),
    "hardware": (r"hardware|screw|loosening", r"hardware|screw|loosen|lucen"),
    "immune disease": (
        (r"rheumatoid|lupus|ankylosing|multiple\s+sclerosis|\bHIV\b|immunosuppress\w*"),
        (r"rheumatoid|\bRA\b|lupus|\bSLE\b|ankylosing|multiple sclerosis|\bMS\b|\bHIV\b|"
         r"immunosuppress|methotrexate|tacrolimus|prednisone|transplant")),
}
_KEY_TERMS = {name: (re.compile(a, re.IGNORECASE), re.compile(b, re.IGNORECASE))
              for name, (a, b) in KEY_TERMS.items()}


def unsupported_terms(sentence: str, cited_text: str) -> list[str]:
    """Key findings the sentence names that no cited quote names."""
    return [name for name, (said, quoted) in _KEY_TERMS.items()
            if said.search(sentence) and not quoted.search(cited_text)]
