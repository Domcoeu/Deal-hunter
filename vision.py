from __future__ import annotations
import base64, io, json, logging, re
from urllib.parse import urlparse
import requests
from PIL import Image

LOG = logging.getLogger("deal_hunter.vision")
DEFAULT_ALLOWED_IMAGE_HOSTS = ("bazos.sk", "bazos.cz")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 12_000_000

PROMPT = """Inspect this second-hand marketplace product photo.
Return JSON only with these keys:
{"item_type":"short visible product type or unknown",
 "brand_model_guess":"brand/model only if visibly identifiable, otherwise unknown",
 "visible_condition":"good / worn / damaged / unclear",
 "visible_damage":["only damage clearly visible in this photo"],
 "visible_accessories":["accessories clearly visible in this photo"],
 "visual_confidence":"low / medium / high",
 "notes":"one short sentence"}
Rules: Describe only what is visible. Do not invent model numbers, age, functionality,
hidden defects, or included accessories. If exact model cannot be identified, write unknown.
A photo cannot prove that an item works. Never claim that it works. Be concise.
"""

def extract_image_url(raw_description: str, media_content=None) -> str | None:
    raw = str(raw_description or "")
    candidates = [
        m.group(1).strip()
        for m in re.finditer(r"""<img\b[^>]*(?:src|data-src)\s*=\s*['"]([^'"]+)['"]""", raw, re.I)
    ]
    if isinstance(media_content, list):
        candidates.extend(str(x.get("url")).strip() for x in media_content
                          if isinstance(x, dict) and x.get("url"))
    for url in candidates:
        parsed = urlparse(url)
        if parsed.scheme == "https" and parsed.netloc:
            return url
    return None

def _host_allowed(url: str, allowed_hosts=None) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    for domain in (allowed_hosts or DEFAULT_ALLOWED_IMAGE_HOSTS):
        domain = str(domain).lower().lstrip(".")
        if host == domain or host.endswith("." + domain):
            return True
    return False

def _prepare_image(url: str, allowed_hosts=None) -> bytes:
    if not _host_allowed(url, allowed_hosts):
        raise ValueError(f"Image host not allow-listed: {urlparse(url).hostname}")
    response = requests.get(url, timeout=(8, 20), stream=True,
                            headers={"User-Agent": "DealHunter/4.0 (public marketplace image)"})
    response.raise_for_status()
    if not response.headers.get("Content-Type", "").lower().startswith("image/"):
        raise ValueError("Photo URL did not return an image")
    raw = bytearray()
    for chunk in response.iter_content(64 * 1024):
        if chunk:
            raw.extend(chunk)
            if len(raw) > MAX_IMAGE_BYTES:
                raise ValueError("Image exceeds 8 MB size limit")
    image = Image.open(io.BytesIO(raw))
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("Image exceeds pixel safety limit")
    image = image.convert("RGB")
    image.thumbnail((1024, 1024))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=82, optimize=True)
    return output.getvalue()

def _parse_vision_json(raw: str) -> dict:
    raw = str(raw or "").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.S)
        try:
            data = json.loads(match.group(0)) if match else {}
        except json.JSONDecodeError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    def short(value, default="unknown", limit=300):
        return str(value).strip()[:limit] if isinstance(value, (str, int, float)) and str(value).strip() else default
    def list_value(value):
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return []
        return [str(x).strip()[:120] for x in value[:8] if str(x).strip()]
    confidence = str(data.get("visual_confidence", "low")).lower()
    if confidence not in {"low", "medium", "high"}:
        confidence = "low"
    return {
        "item_type": short(data.get("item_type")),
        "brand_model_guess": short(data.get("brand_model_guess")),
        "visible_condition": short(data.get("visible_condition"), "unclear"),
        "visible_damage": list_value(data.get("visible_damage")),
        "visible_accessories": list_value(data.get("visible_accessories")),
        "visual_confidence": confidence,
        "notes": short(data.get("notes"), "", 500),
    }

def analyze_image(image_url: str, title: str, description: str, *,
                  ollama_url="http://127.0.0.1:11434",
                  model="moondream:1.8b-v2-q2_K",
                  allowed_hosts=None, timeout_seconds=180) -> dict:
    image_bytes = _prepare_image(image_url, allowed_hosts)
    payload = {
        "model": model,
        "prompt": PROMPT + "\nListing title: " + str(title)[:400] +
                  "\nSeller description: " + str(description)[:700],
        "images": [base64.b64encode(image_bytes).decode("ascii")],
        "format": "json", "stream": False,
        "options": {"temperature": 0, "num_predict": 220},
    }
    response = requests.post(ollama_url.rstrip("/") + "/api/generate",
                             json=payload, timeout=timeout_seconds)
    response.raise_for_status()
    result = _parse_vision_json(response.json().get("response", ""))
    result["model"] = model
    return result
