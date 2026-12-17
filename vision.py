from __future__ import annotations
import base64, io, json, logging, re, time
from urllib.parse import urlparse
import requests
from PIL import Image

LOG = logging.getLogger("deal_hunter.vision")
DEFAULT_ALLOWED_IMAGE_HOSTS = ("bazos.sk", "bazos.cz")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 12_000_000

PROMPT = """You are inspecting one photo from a second-hand marketplace listing.
Use the listing title and seller text as context, but do not assume they are correct.
First identify what object is actually visible. Read visible logos, labels and model numbers if possible.
If the exact model is not legible, say so; you may give a title-based candidate but must mark its basis.
Look carefully for obvious cracks, dents, deep scratches, missing parts, corrosion or signs of heavy wear.
Do not infer internal faults, battery health, authenticity, ownership, age, or whether the item works.
An image cannot prove functionality. Do not treat unseen accessories as included.

Return valid JSON only, with exactly these keys:
{
  "item_type": "specific visible product type, e.g. mirrorless camera body, laptop, cordless drill, or unknown",
  "brand_model_guess": "brand and exact model only if supported; otherwise unknown",
  "identification_basis": "visible_label / visible_logo_and_design / title_hint_only / unknown",
  "title_consistency": "consistent / inconsistent / unclear",
  "visible_condition": "good / worn / damaged / unclear",
  "visible_damage": ["only clearly visible issues"],
  "visible_accessories": ["only items clearly visible in this photo"],
  "visual_confidence": "low / medium / high",
  "notes": "one concise sentence"
}
Confidence must be low if the exact model is guessed from the listing title rather than read or clearly recognized from the photo.
Do not output markdown fences or any prose outside the JSON.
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
    response = requests.get(url, timeout=(8, 20), stream=True, allow_redirects=False,
                            headers={"User-Agent": "DealHunter/4.1 (public marketplace image)"})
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
        "identification_basis": short(data.get("identification_basis"), "unknown"),
        "title_consistency": short(data.get("title_consistency"), "unclear"),
        "visible_condition": short(data.get("visible_condition"), "unclear"),
        "visible_damage": list_value(data.get("visible_damage")),
        "visible_accessories": list_value(data.get("visible_accessories")),
        "visual_confidence": confidence,
        "notes": short(data.get("notes"), "", 500),
    }

def analyze_image(image_url: str, title: str, description: str, *,
                  ollama_url="http://127.0.0.1:11434",
                  model="qwen3.5:4b",
                  allowed_hosts=None, timeout_seconds=300,
                  max_retries=2) -> dict:
    image_bytes = _prepare_image(image_url, allowed_hosts)
    payload = {
        "model": model,
        "prompt": (
            PROMPT + "\nListing title: " + str(title)[:400] +
            "\nSeller description: " + str(description)[:700]
        ),
        "images": [base64.b64encode(image_bytes).decode("ascii")],
        "format": "json",
        "stream": False,
        "keep_alive": "10m",
        "options": {
            "temperature": 0,
            "top_p": 0.1,
            "num_predict": 350,
            "num_ctx": 4096,
            "num_thread": 4,
            "num_batch": 64,
        },
    }
    endpoint = ollama_url.rstrip("/") + "/api/generate"
    last_error = None
    for attempt in range(max_retries + 1):
        try:
            response = requests.post(endpoint, json=payload, timeout=timeout_seconds)
            if response.status_code in (408, 429, 500, 502, 503, 504):
                response.raise_for_status()
            response.raise_for_status()
            body = response.json()
            result = _parse_vision_json(body.get("response", ""))
            result["model"] = model
            if result.get("visual_confidence") == "low":
                LOG.info("Vision returned low-confidence result for %s", title[:100])
            return result
        except requests.RequestException as error:
            last_error = error
            retryable = (
                not isinstance(error, requests.HTTPError)
                or (error.response is not None and error.response.status_code in (408, 429, 500, 502, 503, 504))
            )
            if attempt >= max_retries or not retryable:
                raise
            delay = min(20, 3 * (2 ** attempt))
            LOG.warning("Vision request failed (attempt %d/%d): %s; retrying in %ds",
                        attempt + 1, max_retries + 1, error, delay)
            time.sleep(delay)
    raise RuntimeError(f"Vision request failed: {last_error}")

