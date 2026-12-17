from __future__ import annotations

import re
import unicodedata

STOPWORDS = {
    "predam", "predaj", "predavam", "kupim", "ponukam", "ponuka",
    "lacno", "dohoda", "dohodou", "cena", "stav", "super", "top",
    "novy", "nova", "nove", "pouzity", "pouzita", "funkcny", "funkcna",
    "original", "zachovaly", "bez", "osobne", "poslem", "poslat",
    "doprava", "vymena", "set", "fotoaparat", "foto", "camera", "body",
    "telo", "telefon", "mobil", "smartphone", "notebook", "laptop",
    "tablet", "monitor", "objektiv", "lens", "reproduktor", "sluchadla",
    "headphones", "bicykel", "kolo", "drill", "vrtacka", "vrtacka",
}
BRAND_ALIASES = {
    "apple": {"apple", "iphone"},
    "fujifilm": {"fujifilm", "fuji"},
    "google": {"google", "pixel"},
}
KNOWN_BRANDS = {
    "sony", "canon", "nikon", "fujifilm", "fuji", "apple", "iphone",
    "samsung", "xiaomi", "oneplus", "google", "pixel", "gopro", "garmin",
    "dji", "lenovo", "thinkpad", "dell", "hp", "asus", "acer", "msi",
    "nintendo", "playstation", "xbox", "makita", "dewalt", "bosch",
    "milwaukee", "dyson", "karcher", "philips", "lg", "logitech", "bose",
    "jbl", "huawei", "motorola", "oppo", "realme", "nothing", "razer",
    "corsair", "hyperx", "sennheiser", "beyerdynamic", "marshall",
}
VARIANT_WORDS = {
    "pro", "max", "ultra", "plus", "mini", "lite", "fe", "se", "mark",
    "mk", "ii", "iii", "iv", "v", "gen", "kit", "zoom", "body", "classic",
    "fold", "flip", "edge", "air", "studio", "super", "ti", "xt", "x",
    "detect", "absolute", "complete", "extra", "pet",
    "g", "s", "r",
}

def normalize_product_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", str(value or "").lower())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", value).strip()

def product_key_from_title(value: str) -> str:
    """Return a cautious canonical product key including model and variant tokens."""
    tokens = re.findall(r"[a-z0-9]+", normalize_product_text(value))
    tokens = [token for token in tokens if token not in STOPWORDS and (len(token) > 1 or token.isdigit())]
    if not tokens:
        return ""
    # Normalize compact PlayStation names (PS5/PS4) to the same keys as "PlayStation 5/4".
    for index, token in enumerate(tokens):
        if re.fullmatch(r"ps[345]", token):
            tokens[index] = "playstation"
            if index + 1 >= len(tokens) or not tokens[index + 1].isdigit():
                tokens.insert(index + 1, token[2:])
            break

    brand_index = -1
    brand = ""
    alias_prefix = ""

    # Canonicalize aliases: iPhone => Apple; Pixel => Google; Fuji => Fujifilm.
    for index, token in enumerate(tokens):
        if token in KNOWN_BRANDS:
            brand_index = index
            for canonical, aliases in BRAND_ALIASES.items():
                if token in aliases:
                    brand = canonical
                    # Keep retail product-line aliases (iPhone, Pixel); don't duplicate brand aliases like Fuji.
                    if token in {"iphone", "pixel"}:
                        alias_prefix = token
                    break
            if not brand:
                brand = token
            break

    if brand_index < 0:
        return "_".join(tokens[:5]) if len(tokens) >= 2 else ""

    tail = tokens[brand_index + 1:]
    if alias_prefix and alias_prefix not in tail:
        tail = [alias_prefix] + tail

    # A model code normally contains a digit (A6400, S24, R6, V15, 3S).
    code_index = next(
        (i for i, token in enumerate(tail) if any(char.isdigit() for char in token)),
        -1,
    )
    if code_index < 0:
        # Keep a short product-line name for families without an obvious model number.
        useful = [token for token in tail if token not in STOPWORDS][:4]
        return "_".join([brand] + useful) if useful else brand

    prefix = [
        token for token in tail[max(0, code_index - 2):code_index]
        if token not in {"alpha", "eos", "galaxy"}
    ]
    code = tail[code_index]
    suffix = []
    for token in tail[code_index + 1:]:
        if token in VARIANT_WORDS:
            suffix.append(token)
            if len(suffix) >= 3:
                break
        elif any(char.isdigit() for char in token):
            suffix.append(token)
            if len(suffix) >= 3:
                break
        else:
            # Stop at descriptive words: colours, accessories and seller prose.
            break

    key_tokens = [brand] + prefix + [code] + suffix
    # Keep order and remove duplicates.
    result = []
    for token in key_tokens:
        if token and token not in result:
            result.append(token)
    return "_".join(result[:7])
