"""Turn an RxNorm-style description into a generic (ingredient-level) name.

"24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet" -> "metformin"
"Amoxicillin 250 MG / Clavulanate 125 MG Oral Tablet" -> "amoxicillin / clavulanate"
"Insulin Lispro 100 UNT/ML Injectable Solution [Humalog]" -> "insulin lispro"

Rules: drop [Brand], drop leading volume/duration/NDA/qualifier prefixes, cut each
ingredient at its first strength token, drop trailing salt/noise words, lower-case.
Combination products keep every ingredient joined by " / ".

The data has no ingredient list, so brand names and pill packs ("Yaz 28 Day Pack")
cannot be mapped to ingredients. They are flagged by drug_name_type() instead of being
passed off as generic names.
"""
import re

from .config import CATION_FIRST, NOISE_WORDS

_BRAND = re.compile(r"\[[^\]]*\]")
_LEAD = re.compile(
    r"^(?:NDA\w+\s+|Abuse-Deterrent\s+)?"
    r"(?:\d+(?:\.\d+)?\s*(?:ML|HR|MG|MCG|G|L|ACTUAT|UNT|MEQ|IU)\s+)*", re.I)
_STRENGTH = re.compile(r"\s+\d[\d.,/]*\s*[A-Za-z%]+")
_PAREN = re.compile(r"^.*?\(([^)]+)\)\s*$")
_DOSE_FORM_TAIL = re.compile(r"\s+(?:transdermal patch|oral tablet|oral capsule|injection|"
                             r"injectable solution|metered dose inhaler)$", re.I)
_BRAND_OR_PACK = re.compile(r"\bDay Pack\b|Intrauterine System|Vaginal Ring", re.I)


def drug_name_type(description: str) -> str:
    """'brand_or_pack' for pill packs, IUDs and rings: products named by brand with no ingredient
    in the text. (A bracketed [Brand] after an ingredient is fine: the ingredient is known.)
    Brand-only tablets such as "Verzenio 100 MG Oral Tablet" cannot be detected without an
    external drug dictionary and are NOT flagged - a documented limit."""
    return "brand_or_pack" if description and _BRAND_OR_PACK.search(description) else "ingredient"


def generic_name(description: str) -> str:
    if description is None:
        return ""
    text = _BRAND.sub("", description).strip()
    m = _PAREN.match(text)                       # "Pulmozyme (Dornase Alfa)" -> inside the brackets
    if m:
        text = m.group(1)
    ingredients = []
    for i, part in enumerate(re.split(r"\s+/\s+", text)):
        part = part.strip()
        if i == 0:
            part = _LEAD.sub("", part)
        found = _STRENGTH.search(" " + part)
        if found:
            part = (" " + part)[: found.start()]
        else:
            part = _DOSE_FORM_TAIL.sub("", part)
        for piece in re.split(r"(?<=[A-Za-z])/(?=[A-Za-z])", part):   # "acetaminophen/hydrocodone"
            words = piece.strip().lower().split()
            if not (len(words) == 2 and words[0] in CATION_FIRST):    # keep "ferrous sulfate" whole
                while len(words) > 1 and words[-1] in NOISE_WORDS:
                    words.pop()
            name = " ".join(words)
            if name:
                ingredients.append(name)
    return " / ".join(ingredients)
