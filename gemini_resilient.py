import os
import time
from google import genai
from google.genai import types

# Ordre strict des modèles gratuits en secours
FREE_FALLBACK_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
]


def _build_clients():
    paid_key = os.getenv("GEMINI_API_KEY", "").strip()
    free_key = os.getenv("GEMINI_API_KEY_FREE", "").strip()

    paid_client = genai.Client(api_key=paid_key) if paid_key else None
    free_client = genai.Client(api_key=free_key) if free_key else None
    return paid_client, free_client


def generate_content_resilient(
    contents,
    primary_model: str = "gemini-4-hydrogen",
    config: types.GenerateContentConfig | None = None,
):
    """
    1. Tente le modèle principal avec la clé Paid Tier (GEMINI_API_KEY).
    2. En cas d'échec (402 crédit épuisé, 429, 503, etc.), bascule sur la clé
       Free Tier (GEMINI_API_KEY_FREE) en testant dans l'ordre :
       gemini-3.8-flash -> gemini-3.6-flash -> gemini-3.5-flash-lite.
    """
    paid_client, free_client = _build_clients()
    last_error = None

    # Étape 1 : tentative sur le compte principal (Paid Tier)
    if paid_client:
        try:
            resp = paid_client.models.generate_content(
                model=primary_model,
                contents=contents,
                config=config,
            )
            if resp and resp.text:
                return resp
        except Exception as e:
            last_error = e
            print(f"[⚠️ Gemini Paid ({primary_model})] Échec -> bascule Free Tier : {e}")

    # Étape 2 : cascade sur le compte gratuit (Free Tier)
    target_client = free_client or paid_client
    if not target_client:
        raise RuntimeError("Aucune clé GEMINI_API_KEY ou GEMINI_API_KEY_FREE configurée.")

    for fallback_model in FREE_FALLBACK_MODELS:
        try:
            print(f"[🔄 Gemini Fallback Free] Tentative avec {fallback_model}...")
            resp = target_client.models.generate_content(
                model=fallback_model,
                contents=contents,
                config=config,
            )
            if resp and resp.text:
                print(f"[✅ Gemini Fallback] Succès avec {fallback_model}")
                return resp
        except Exception as e:
            last_error = e
            print(f"[⚠️ Gemini Fallback ({fallback_model})] Échec : {e}")
            time.sleep(1)

    raise RuntimeError(f"Tous les modèles Gemini (Paid + Free) ont échoué. Dernière erreur : {last_error}")
