import re

# category -> tag name -> keywords that trigger it (matched against combined
# ingredient text + title, case-insensitive, word-boundary aware)
KEYWORD_MAP = {
    # English and French (Quebec usage). Matching ignores accents, case and
    # oe/œ, so "boeuf" and "bœuf", "poele" and "poêle" are the same word.
    "main_ingredient": {
        "Chicken": ["chicken", "poultry", "hen",
                    "poulet", "volaille", "poule", "chapon", "pilons", "haut de cuisse", "hauts de cuisse"],
        "Pork": ["pork", "bacon", "ham", "prosciutto", "sausage", "chorizo", "pancetta",
                 "porc", "jambon", "lardons", "saucisse", "saucisses", "cotelettes de porc", "filet de porc"],
        "Beef": ["beef", "steak", "brisket", "ground beef", "short rib", "oxtail", "chuck", "blade roast",
                 "pot roast", "prime rib", "ribeye", "rib eye", "sirloin", "flank steak",
                 "boeuf", "bavette", "surlonge", "contre-filet", "faux-filet", "rosbif", "queue de boeuf",
                 "pointe de poitrine"],
        # Fish and Seafood apart (owner, 2026-12-04): shellfish, crustaceans
        # and cephalopods are Seafood.
        "Fish": ["salmon", "tuna", "cod", "halibut", "tilapia", "fish",
                 "trout", "mackerel", "sardine", "sardines", "anchovy", "anchovies",
                 "haddock", "sea bass", "snapper",
                 "poisson", "poissons", "saumon", "thon", "morue", "fletan",
                 "truite", "maquereau", "anchois", "aiglefin", "vivaneau"],
                 # not "dore" (walleye): "until golden" is "jusqu'a ce que dore"
        "Seafood": ["seafood", "shrimp", "shellfish", "crab", "lobster", "prawn", "prawns",
                    "mussel", "mussels", "moules", "clam", "clams", "oyster", "oysters", "scallop", "scallops",
                    "squid", "calamari", "octopus",
                    "fruits de mer", "crevette", "crevettes", "crabe", "homard", "palourde", "palourdes",
                    "huitre", "huitres", "petoncle", "petoncles", "calmar", "calmars", "pieuvre"],
        "Game": ["venison", "elk", "rabbit", "duck", "pheasant", "boar", "bison",
                 "gibier", "chevreuil", "cerf", "wapiti", "orignal", "lapin", "canard", "faisan", "sanglier"],
        "Vegetarian": [],  # handled specially: assigned when no meat/fish keyword matches
    },
    "cooking_style": {
        "Oven": ["oven", "bake", "baked", "baking", "roast", "roasted", "broil",
                 # Not bare "four": "four eggs". French needs the article.
                 "au four", "le four", "du four", "enfourner", "rotir", "gratiner", "gratin"],
        "Stovetop": ["saut\u00e9", "saute", "simmer", "stovetop", "skillet", "pan-fry", "pan fry",
                     "poele", "poelon", "mijoter", "faire revenir", "faire sauter", "a feu moyen",
                     "a feu vif", "a feu doux", "chaudron", "cuisiniere"],
        "Grill": ["grill", "grilled", "grilling", "gril", "griller", "grille"],
        "Barbecue/Smoker": ["smoker", "smoked", "barbecue", "bbq", "low and slow", "fumoir", "fume", "fumee"],
        "Deep Fryer": ["deep fry", "deep-fry", "deep fried", "fryer", "friteuse", "grande friture"],
        "Pressure Cooker": ["pressure cook", "instant pot", "instapot", "autocuiseur", "cocotte-minute", "presto"],
        "Griddle": ["griddle", "flat top", "plaque chauffante", "plancha"],
        "Shaken": ["shake well", "shaken", "cocktail shaker", "agiter", "bien agiter", "au shaker"],
        "Stirred": ["stir well", "stirred", "stir with ice", "bar spoon", "remuer avec de la glace",
                    "cuillere a melange"],
        "Built": ["build in glass", "build the drink", "straight into the glass", "directement dans le verre"],
        "Blended": ["blender", "blended", "frozen drink", "melangeur", "boisson glacee"],
    },
    "meal_type": {
        # Quebec: dejeuner = breakfast, diner = lunch, souper = supper.
        # Plain "diner" isn't used for Dinner: in English it's a restaurant,
        # and in Quebec French it's lunch.
        "Breakfast": ["breakfast", "pancake", "omelette", "omelet", "waffle",
                      "dejeuner", "petit-dejeuner", "petit dejeuner", "crepes", "gaufres"],
        "Brunch": ["brunch"],
        "Lunch": ["lunch", "diner du midi", "boite a lunch"],
        "Dinner": ["dinner", "entree", "entr\u00e9e", "main course", "souper", "plat principal"],
        "Snack": ["snack", "appetizer", "finger food", "collation", "grignotines", "bouchees", "amuse-gueule"],
        "Cocktails": ["cocktail", "gin", "vodka", "whiskey", "whisky", "rum", "tequila", "bitters", "vermouth",
                      "liqueur", "rhum"],
    },
}

MEAT_FISH_TAGS = {"Chicken", "Pork", "Beef", "Fish", "Seafood", "Game"}

# Meat with no main-ingredient tag of its own. Matching one assigns no tag,
# but does stop the Vegetarian suggestion: "Roast Leg of Lamb" and
# "Thanksgiving Turkey" were tagged Vegetarian, and batch and email imports
# save tags without review.
NOT_VEGETARIAN = ["lamb", "mutton", "veal", "goat", "turkey", "quail", "goose", "venison",
                  "gelatin", "gelatine", "lard", "suet", "fish sauce", "oyster sauce", "bone broth",
                  # "bone marrow", not "marrow": vegetable marrow is a squash.
                  "bone marrow",
                  # French. Not plain "chevre": goat cheese is "fromage de chevre".
                  "agneau", "mouton", "veau", "cabri", "dinde", "caille", "oie", "saindoux",
                  "sauce de poisson", "sauce aux huitres", "bouillon d'os", "moelle"]


# Stocks, broths and sauces made from an animal flavour a dish; they aren't
# its main ingredient. Found in real recipes: "chicken stock" tagged an
# Irish beef stew and a pork noodle dish Chicken, and "oyster sauce" tagged
# a pork stir-fry Fish (Seafood now). These phrases are taken out before the main
# ingredient is looked for -- but still rule out Vegetarian.
# 0279 (owner, with review-0278 #1): also gravy, seasoning, powder and salt,
# "chicken-style broth" and "chicken-flavoured stock", and condensed "cream
# of chicken soup" (plain "chicken soup" is a dish: in a title it is one).
_FLAVOURING = re.compile(
    r"\b(chicken|beef|pork|veal|turkey|ham|bone|fish|oyster|clam|shrimp|prawn|anchovy|crab|lobster"
    # Seafood words too (review-0280 #7: "seafood stock" tagged Seafood).
    r"|seafood|shellfish|mussel|scallop|squid)"
    r"(?:\s+|-)(?:(?:style|flavou?red)\s+)?"
    r"(stock|broth|bouillon|base|sauce|paste|cubes?|consomme|fat|drippings|juice|gravy|seasoning|powder|salt)\b"
    r"|\bcream\s+of\s+(chicken|beef)(?:\s+soup)?\b"
    # French, in its own word order: "bouillon de poulet", "fond de veau",
    # "sauce aux huitres", "graisse de canard" (text is accent-folded first).
    r"|\b(bouillon|fond|fumet|consomme|sauce|graisse|gras|jus|cube|cubes)\s+(?:de\s+|d'|aux\s+|au\s+|a\s+la\s+)?"
    r"(poulet|volaille|boeuf|veau|porc|jambon|poisson|huitres?|crevettes?|homard|palourdes?|canard|bacon|os"
    r"|fruits de mer|moules)\b"
)

# "un moule a gateau", "deux moules a muffins": in French a moule is also a
# baking tin. Removed before looking for Seafood, only when what follows names
# a tin: "moules de bouchot", "moules en sauce", "moules a la creme" are
# mussels (DeepSeek and GPT reviews of 0132/0134: any "moules a/de/en ..."
# was taken for a tin). Text is accent-folded first.
_TIN_KIND = (r"gateaux?|tartes?|tartelettes?|cakes?|manques?|savarins?|kouglofs?|kugelhopfs?|bundts?|"
             r"cheesecakes?|muffins?|madeleines?|financiers?|canneles?|brioches?|pains?|quiches?|"
             r"charlottes?|soufflees?|souffles?|flans?|silicone|charniere|fond amovible|"
             r"rond|ronde|carre|carree|rectangulaire|beurres?|chemises?|\d+(?:[.,]\d+)?\s*cm")
_BAKING_TIN = re.compile(rf"\bmoules?\s+(?:(?:a|de|en|pour)\s+)?(?:{_TIN_KIND})\b")


def _fold(text: str) -> str:
    """Lowercase, accents removed, oe/ae ligatures spelled out, curly
    apostrophes straightened -- so French matches however it was typed or
    OCR'd ("Bœuf", "boeuf", "BOEUF"; "poêle", "poele")."""
    import unicodedata
    text = (text or "").lower().replace("\u0153", "oe").replace("\u00e6", "ae")
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def _text_contains(haystack: str, keyword: str) -> bool:
    """Whole-word match on folded text. Multi-word keywords used to be a
    plain substring test; "au four" would then match inside "beau four..."."""
    kw = _fold(keyword)
    return re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", haystack) is not None


# Keywords added in Settings -> Tag groups: (name, category, subgroup,
# [keywords], rules_out_vegetarian). Loaded from the tags table by
# main.refresh_user_keywords() at startup and after every change there;
# replaced as a whole, so readers never see a half-built list.
_user_keywords: list[tuple[str, str, str | None, list[str], bool]] = []


def set_user_keywords(entries):
    global _user_keywords
    _user_keywords = list(entries)


def meat_tag_names() -> set[str]:
    """Main-ingredient tags that rule out Vegetarian: the built-in meats
    and fish plus any tag marked that way in Settings."""
    # Never Vegetarian itself (review-0280 #6: the flag set on it by hand
    # stripped Vegetarian from every recipe).
    return (set(MEAT_FISH_TAGS) | {n for n, c, _, _, rov in _user_keywords if rov and c == "main_ingredient"}) \
        - {"Vegetarian"}


# Settings -> Learning: tags learned from the user's own tagged recipes
# (app/ml/tags.py). Set by app/ml/service.py when a model is in use; called
# with (title, ingredient_names, step_text), returns (name, category,
# subgroup) suggestions.
_learned_tagger = None


def set_learned_tagger(fn):
    global _learned_tagger
    _learned_tagger = fn


def suggest_tags(title: str, ingredient_names: list[str], step_text: str = "") -> list[tuple[str, str, str | None]]:
    """The keyword suggestions, plus any the learned model adds. A learned
    meat or fish tag also withdraws the keywords' Vegetarian (that one only
    means "no meat word found"); a learned Vegetarian is dropped when meat
    or fish was found."""
    return [(n, c, s) for n, c, s, _ in _suggest(title, ingredient_names, step_text)]


def explain_tags(title: str, ingredient_names: list[str], step_text: str = "") -> list[dict]:
    """suggest_tags(), each with where it came from, for the review screen:
    {"name", "category", "subgroup", "source": "keyword" | "learned" |
    "no_meat", "keyword": the word that matched (source "keyword" only)}.
    "no_meat" is the keywords' Vegetarian: no meat or fish word found."""
    out = []
    for name, category, subgroup, why in _suggest(title, ingredient_names, step_text):
        if why == _LEARNED:
            source, keyword = "learned", None
        elif why is None:
            source, keyword = "no_meat", None
        else:
            source, keyword = "keyword", why
        out.append({"name": name, "category": category, "subgroup": subgroup, "source": source, "keyword": keyword})
    return out


_LEARNED = object()


def _suggest(title, ingredient_names, step_text):
    """(name, category, subgroup, why): why is the matched keyword, None for
    the keywords' Vegetarian, or _LEARNED."""
    suggestions = _keyword_matches(title, ingredient_names, step_text)
    learned = _learned_tagger
    if learned is None:
        return suggestions
    try:
        extra = learned(title, ingredient_names, step_text)
    except Exception:
        from ..logging_setup import get_logger
        _log = get_logger("tags")
        _log.exception("Learned tagger failed; keyword suggestions only")
        return suggestions
    meat = meat_tag_names()
    have = {(n, c) for n, c, _, _ in suggestions}
    keyword_meat = any(n in meat for n, _, _, _ in suggestions) or ("Vegetarian", "main_ingredient") not in have
    for name, category, subgroup in extra:
        if (name, category) in have:
            continue
        if name == "Vegetarian" and keyword_meat:
            continue
        suggestions.append((name, category, subgroup, _LEARNED))
        have.add((name, category))
    if any(n in meat for n, _, _, _ in suggestions):
        suggestions = [t for t in suggestions if t[0] != "Vegetarian"]
    return suggestions


def keyword_suggestions(title: str, ingredient_names: list[str], step_text: str = "") -> list[tuple[str, str, str | None]]:
    """
    Returns a list of (tag_name, category, subgroup) suggestions based on simple
    keyword matching. No LLM. Intended as a starting point the user can accept,
    remove, or add to via the manual-review step -- not treated as authoritative.
    """
    return [(n, c, s) for n, c, s, _ in _keyword_matches(title, ingredient_names, step_text)]


def _keyword_matches(title, ingredient_names, step_text):
    """keyword_suggestions() with the keyword that matched each one (None
    for Vegetarian, which is the absence of a match)."""
    haystack = _fold(" ".join([title or "", " ".join(ingredient_names), step_text or ""]))

    suggestions: list[tuple] = []
    matched_meat_or_fish = False
    animal_flavouring = _FLAVOURING.search(haystack) is not None
    main_haystack = _BAKING_TIN.sub(" ", _FLAVOURING.sub(" ", haystack))

    for category, tag_map in KEYWORD_MAP.items():
        text = main_haystack if category == "main_ingredient" else haystack
        for tag_name, keywords in tag_map.items():
            if tag_name == "Vegetarian":
                continue  # decided below, after checking meat/fish matches
            for kw in keywords:
                if _text_contains(text, kw):
                    subgroup = "cocktail" if tag_name in {"Shaken", "Stirred", "Built", "Blended"} else None
                    suggestions.append((tag_name, category, subgroup, kw))
                    if tag_name in MEAT_FISH_TAGS:
                        matched_meat_or_fish = True
                    break

    # Keywords added in Settings. A built-in tag can get extra words too, so
    # skip any tag already suggested above.
    have = {(n, c) for n, c, _, _ in suggestions}
    for name, category, subgroup, keywords, rules_out_veg in _user_keywords:
        if (name, category) in have:
            continue
        text = main_haystack if category == "main_ingredient" else haystack
        hit = next((kw for kw in keywords if _text_contains(text, kw)), None)
        if hit is not None:
            suggestions.append((name, category, subgroup, hit))
            have.add((name, category))
            if rules_out_veg or name in MEAT_FISH_TAGS:
                matched_meat_or_fish = True

    if not matched_meat_or_fish and (animal_flavouring or any(_text_contains(haystack, kw) for kw in NOT_VEGETARIAN)):
        matched_meat_or_fish = True

    if not matched_meat_or_fish:
        # No meat/fish keyword found anywhere in the recipe text -- suggest
        # Vegetarian as a starting point. Still user-editable; not authoritative
        # (doesn't know about e.g. fish sauce, gelatin, lard as an ingredient name
        # unless those specific words appear).
        suggestions.append(("Vegetarian", "main_ingredient", None, None))

    return suggestions
