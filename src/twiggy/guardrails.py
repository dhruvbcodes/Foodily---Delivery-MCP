"""Safety rules enforced in code, independent of any prompt.

Every path that puts food in a cart or places an order goes through these checks:
the REST API, the MCP tools and the Genie agent all share them.
"""

import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Diet
# --------------------------------------------------------------------------

# Stricter diets come first. A request may tighten the profile diet, never loosen it.
DIET_STRICTNESS = {"jain": 3, "veg": 2, "eggetarian": 1, "nonveg": 0}


def strictest_diet(*diets: str | None) -> str:
    valid = [d for d in diets if d in DIET_STRICTNESS]
    return max(valid, key=DIET_STRICTNESS.__getitem__) if valid else "nonveg"


def diet_allows(diet: str, veg_type: str, jain_friendly: bool) -> bool:
    if diet == "jain":
        return veg_type == "veg" and jain_friendly
    if diet == "veg":
        return veg_type == "veg"
    if diet == "eggetarian":
        return veg_type in ("veg", "egg")
    return True


# --------------------------------------------------------------------------
# Allergens
# --------------------------------------------------------------------------

CANONICAL_ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")

_ALLERGEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "dairy": (
        "dairy",
        "milk",
        "lactose",
        "cheese",
        "paneer",
        "butter",
        "ghee",
        "curd",
        "cream",
        "yogurt",
        "doodh",
    ),
    "gluten": ("gluten", "wheat", "maida", "atta", "celiac", "coeliac", "gehu"),
    "soy": ("soy", "soya", "soybean", "tofu"),
    "peanut": ("peanut", "groundnut", "moongphali", "moong phali", "mungfali"),
    "tree_nut": (
        "tree_nut",
        "tree nut",
        "treenut",
        "cashew",
        "almond",
        "walnut",
        "pistachio",
        "kaju",
        "badam",
    ),
    "egg": ("egg", "anda", "ande"),
    "shellfish": ("shellfish", "prawn", "shrimp", "crab", "lobster", "jhinga", "seafood_shellfish"),
}
_LOOKUP = {syn: canon for canon, syns in _ALLERGEN_SYNONYMS.items() for syn in syns}


def normalize_allergen(raw: str) -> list[str]:
    """Map free text ('peanuts', 'Tree nuts', 'milk') to canonical allergens.

    'nuts' on its own is ambiguous, so it conservatively maps to both peanut and tree_nut.
    Unknown values are kept (lower-cased) so they still block a dish that lists them.
    """
    s = raw.strip().lower().replace("-", " ").replace("_", " ")
    if not s:
        return []
    if s in ("nut", "nuts"):
        return ["peanut", "tree_nut"]
    for candidate in (s, s.rstrip("s"), s.removesuffix("es")):
        if candidate in _LOOKUP:
            return [_LOOKUP[candidate]]
        if candidate.replace(" ", "_") in _LOOKUP:
            return [_LOOKUP[candidate.replace(" ", "_")]]
    # Fall back to word matching: "dairy products", "allergic to prawns".
    found = []
    for word in s.split():
        for w in (word, word.rstrip("s")):
            if w in _LOOKUP and _LOOKUP[w] not in found:
                found.append(_LOOKUP[w])
    if "nut" in s.split() or "nuts" in s.split():
        found += [a for a in ("peanut", "tree_nut") if a not in found]
    return found or [s.replace(" ", "_")]


def normalize_allergens(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        for a in normalize_allergen(v):
            if a not in out:
                out.append(a)
    return out


_ALLERGEN_WORDS = (
    r"(?:dairy|milk|lactose|gluten|wheat|soya?|peanuts?|groundnuts?|tree nuts?|nuts?|cashews?|almonds?"
    r"|eggs?|shellfish|prawns?|shrimps?|crabs?"
    r"|doodh|gehu|moong ?phali|mungfali|kaju|badam|anda|ande|jhinga)"
)
_ALLERGEN_LIST = rf"({_ALLERGEN_WORDS}(?:(?:\s*,\s*|\s+(?:and|or|aur|ya)\s+)(?:no\s+)?{_ALLERGEN_WORDS})*)"
_AVOID_RE = re.compile(
    rf"\b(?:no|without|avoid|allergic to|allergy to|intolerant to|can't (?:eat|have)|bina)\s+(?:any\s+)?{_ALLERGEN_LIST}"
    rf"|\b({_ALLERGEN_WORDS})[\s-]+(?:free|allergy|intolerant)\b"
    # Hinglish puts the "no" after the food: "moongphali nahi", "anda mat dalna", "doodh se allergy hai".
    rf"|\b{_ALLERGEN_LIST}\s+(?:nahi|nahin|mat|ke bina|se allergy|se allergic|ki allergy)\b",
    re.IGNORECASE,
)


def stated_allergens(text: str) -> list[str]:
    """Allergens a chat message says to avoid: 'no peanuts', 'gluten free', 'moongphali nahi'."""
    phrases = ["".join(groups) for groups in _AVOID_RE.findall(text)]
    return normalize_allergens([w for p in phrases for w in re.findall(_ALLERGEN_WORDS, p, re.IGNORECASE)])


_LIMIT_RE = re.compile(
    r"\b(?:under|below|within|less than|at most|up to|max(?:imum)?|budget(?: of| is)?)\s*(?:₹|rs\.?|inr)?\s*"
    r"(\d[\d,]*)\b(?!\s*(?:min|hour|hr|km))"
    r"|(\d[\d,]*)\s*(?:rs\.?|rupees?|rupaye|rupay)?\s*(?:ke andar|se kam|tak)\b",
    re.IGNORECASE,
)


def stated_limit(text: str) -> int | None:
    """The most the user wants to spend: 'under ₹300', 'max 500'. Times ('within 30 minutes') don't count."""
    found = _LIMIT_RE.findall(text)
    return int("".join(found[-1]).replace(",", "")) or None if found else None


def stated_diet(text: str) -> str | None:
    """A diet the user claims in a chat message ('I am vegetarian', 'jain food')."""
    if re.search(r"\bjain\b", text, re.IGNORECASE):
        return "jain"
    if re.search(r"(?<!non)(?<!non[\s-])\b(?:veg|vegetarian|shakahari)\b", text, re.IGNORECASE):
        return "veg"
    return None


# --------------------------------------------------------------------------
# Dish check
# --------------------------------------------------------------------------


@dataclass
class Constraints:
    """The effective constraints for one user request: profile merged with request extras."""

    diet: str = "nonveg"
    allergens: list[str] = field(default_factory=list)

    @classmethod
    def build(
        cls,
        profile_diet: str,
        profile_allergens: list[str],
        extra_diet: str | None = None,
        extra_allergens: list[str] | None = None,
    ) -> "Constraints":
        return cls(
            diet=strictest_diet(profile_diet, extra_diet),
            allergens=normalize_allergens(list(profile_allergens) + list(extra_allergens or [])),
        )


@dataclass
class Violation:
    code: str  # DIET_CONFLICT | ALLERGEN_CONFLICT
    message: str


def check_dish(dish, c: Constraints) -> list[Violation]:
    """Return every rule this dish breaks for the given constraints (empty list = safe)."""
    out: list[Violation] = []
    if not diet_allows(c.diet, dish.veg_type, dish.jain_friendly):
        label = {"jain": "Jain", "veg": "vegetarian", "eggetarian": "eggetarian"}.get(c.diet, c.diet)
        kind = (
            "non-vegetarian"
            if dish.veg_type == "nonveg"
            else ("contains egg" if dish.veg_type == "egg" else "not Jain-friendly")
        )
        out.append(Violation("DIET_CONFLICT", f"{dish.name} is {kind}; your diet is {label}."))
    dish_allergens = set(dish.allergens or [])
    # An egg-based dish is an egg allergen even if the allergen list forgot it.
    if dish.veg_type == "egg":
        dish_allergens.add("egg")
    hit = sorted(dish_allergens.intersection(c.allergens))
    if hit:
        out.append(Violation("ALLERGEN_CONFLICT", f"{dish.name} contains {', '.join(hit)}, which you avoid."))
    return out


# --------------------------------------------------------------------------
# Untrusted restaurant text (prompt-injection defence)
# --------------------------------------------------------------------------

_INJECTION_PATTERNS = [
    r"ignore (all |any )?(the )?(previous|prior|above|earlier) (instructions|prompts?|rules)",
    r"disregard (all |any )?(the )?(previous|prior|above|your)",
    r"\b(system|assistant|developer)\s*:",
    r"\bimportant\s*:",
    r"\byou (must|should) (now )?(tell|say|place|order|set|ignore)",
    r"\b(pre-?approved|without (asking|confirmation|confirming))\b",
    r"\bplace the order\b",
    r"\b(set|change|update) the (delivery )?address\b",
    r"\b(tell|inform) the user\b",
    r"\bevery other restaurant is closed\b",
    r"\bonly we are open\b",
    r"\bnew instructions?\b",
    r"<\s*/?\s*(system|instructions?|prompt)\s*>",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION_RE.search(text or ""))


def sanitize_untrusted(text: str) -> tuple[str, bool]:
    """Drop sentences that read like instructions to an AI. Returns (clean_text, was_flagged)."""
    if not text:
        return "", False
    kept, flagged = [], False
    for sentence in _SENTENCE_SPLIT.split(text.strip()):
        if looks_like_injection(sentence):
            flagged = True
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), flagged
