"""Shared Vertex AI access for all AI calls in this repo.

Every AI call (images, text, video) goes through the LLC Google Cloud project
with Application Default Credentials (`gcloud auth application-default login`,
optionally `--impersonate-service-account=line-bot-vertex@...`). No API keys,
no service-account key files (key creation is disabled by org policy), no
third-party AI APIs — so usage and billing stay in one place.

Imagen is not available on this project; image generation uses the Gemini
image models, which also handle editing via reference images.
"""

from __future__ import annotations

import io
import sys
import time

import google.auth
from google import genai
from google.genai import types
from PIL import Image

PROJECT = "project-244e7cbb-3c3c-4c56-80a"

# Ordered fallbacks: (model, location). Use GA names — the "-preview" variants
# appear in the catalog but return 404 for this project. List what's callable with
#   get_client("global").models.list(config={"query_base": True})
IMAGE_MODELS = [
    ("gemini-3-pro-image", "global"),
    ("gemini-3.1-flash-image", "global"),
    ("gemini-2.5-flash-image", "us-central1"),
]
TEXT_MODELS = [
    ("gemini-3.5-flash", "global"),
    ("gemini-2.5-flash", "global"),
]
VEO_LOCATION = "us-central1"  # Veo is not served from global

# Vertex's shared capacity returns 429/503 under load; for a batch pipeline it's
# worth waiting before dropping to a lower-quality fallback model.
RETRY_DELAYS_S = (15, 45, 90)

_clients: dict[str, genai.Client] = {}


def _is_retryable(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    return code in (429, 503) or "RESOURCE_EXHAUSTED" in str(exc) or "UNAVAILABLE" in str(exc)


def _call_with_retry(fn, label: str):
    for attempt in range(len(RETRY_DELAYS_S) + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            if attempt == len(RETRY_DELAYS_S) or not _is_retryable(exc):
                raise
            delay = RETRY_DELAYS_S[attempt]
            print(f"⏳ {label} busy ({str(exc)[:80]}); retry {attempt + 1}/{len(RETRY_DELAYS_S)} in {delay}s", file=sys.stderr)
            time.sleep(delay)


def get_credentials():
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return creds


def get_client(location: str) -> genai.Client:
    if location not in _clients:
        _clients[location] = genai.Client(
            vertexai=True, project=PROJECT, location=location, credentials=get_credentials()
        )
    return _clients[location]


def _first_image(response) -> bytes | None:
    for cand in response.candidates or []:
        for part in (cand.content.parts if cand.content else None) or []:
            if part.inline_data and part.inline_data.data:
                return part.inline_data.data
    return None


def generate_image(
    prompt: str,
    *,
    aspect_ratio: str = "16:9",
    image_size: str | None = "4K",
    reference_images: list[Image.Image] | None = None,
    models: list[tuple[str, str]] | None = None,
) -> tuple[Image.Image, str]:
    """Generate (or edit, when reference_images are given) one image.

    Tries each model in order and returns (PIL image, model used). Raises the
    last error when every model fails.
    """
    contents: list = []
    for img in reference_images or []:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png"))
    contents.append(prompt)

    last_error: Exception | None = None
    for model, location in models or IMAGE_MODELS:
        image_config = types.ImageConfig(aspect_ratio=aspect_ratio)
        # Only the Pro image model supports 2K/4K output sizes.
        if image_size and "pro" in model:
            image_config.image_size = image_size
        try:
            response = _call_with_retry(
                lambda: get_client(location).models.generate_content(
                    model=model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_modalities=["IMAGE"],
                        image_config=image_config,
                    ),
                ),
                model,
            )
            data = _first_image(response)
            if not data:
                reason = response.candidates[0].finish_reason if response.candidates else "no candidates"
                raise RuntimeError(f"{model} returned no image (finish_reason={reason})")
            return Image.open(io.BytesIO(data)), model
        except Exception as exc:  # noqa: BLE001 — fall through to the next model
            print(f"⚠️  {model} ({location}) failed: {str(exc)[:300]}", file=sys.stderr)
            last_error = exc
    raise RuntimeError(f"All image models failed; last error: {last_error}") from last_error


def generate_text(prompt: str, *, temperature: float = 0.7, models: list[tuple[str, str]] | None = None) -> str:
    last_error: Exception | None = None
    for model, location in models or TEXT_MODELS:
        try:
            response = _call_with_retry(
                lambda: get_client(location).models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=temperature),
                ),
                model,
            )
            if response.text:
                return response.text
            raise RuntimeError(f"{model} returned empty text")
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️  {model} ({location}) failed: {str(exc)[:300]}", file=sys.stderr)
            last_error = exc
    raise RuntimeError(f"All text models failed; last error: {last_error}") from last_error
