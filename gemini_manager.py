#!/usr/bin/env python3
"""Gestionnaire centralisé et résilient des appels API Gemini (SSOT Engine v3.6.0 - Thinking Cap & Dual-Key)."""

import concurrent.futures
import json
import logging
import os
import time
from pathlib import Path
from dotenv import load_dotenv
from google import genai

load_dotenv()

CONFIG_FILE = Path(__file__).parent / "config" / "gemini_config.json"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")


def load_gemini_config() -> dict:
    """Charge la configuration dynamique des modèles, timeouts et retries."""
    default_config = {
        "models_priority": [
            "gemini-helium",
            "gemini-4-hydrogen",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
        ],
        "timeout_seconds": 45,
        "max_retries_per_model": 1,
        "hydrogen_thinking_budget": 1024,
    }
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if "models" in data and "models_priority" not in data:
                data["models_priority"] = data["models"]
            return {**default_config, **data}
        except Exception as e:
            logging.warning(f"⚠️ Erreur de lecture de {CONFIG_FILE}, utilisation du fallback : {e}")
    else:
        save_gemini_config(default_config)
    return default_config


def save_gemini_config(config_data: dict) -> bool:
    """Sauvegarde la configuration modifiée depuis le Dashboard Streamlit."""
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        # Préserve hydrogen_thinking_budget si absent du payload Streamlit
        if CONFIG_FILE.exists() and "hydrogen_thinking_budget" not in config_data:
            existing = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if "hydrogen_thinking_budget" in existing:
                config_data["hydrogen_thinking_budget"] = existing["hydrogen_thinking_budget"]
        CONFIG_FILE.write_text(json.dumps(config_data, indent=2, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception as e:
        logging.error(f"❌ Erreur lors de la sauvegarde de {CONFIG_FILE} : {e}")
        return False



def _budget_to_thinking_level(budget: int) -> str | None:
    if budget < 0:
        return None
    if budget <= 1024:
        return "LOW"
    if budget <= 4096:
        return "MEDIUM"
    return "HIGH"

def call_gemini_with_fallback(
    prompt_text: str,
    system_instruction: str = None,
    json_mode: bool = False,
    custom_timeout: int = None,
    model_override: str | list[str] | None = None,
) -> tuple[str, str]:
    """Exécute un appel Gemini avec bridage de réflexion sur Hydrogen et bascule sur les modèles Flash."""
    load_dotenv(override=False)
    config = load_gemini_config()

    if model_override:
        models = [model_override] if isinstance(model_override, str) else list(model_override)
    else:
        models = config.get("models_priority") or config.get("models", ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"])

    timeout_val = custom_timeout or config.get("timeout_seconds", 45)
    max_retries = config.get("max_retries_per_model", 1)
    thinking_budget = int(config.get("hydrogen_thinking_budget", 1024))

    paid_key = os.getenv("GEMINI_API_KEY", "").strip()
    free_key = os.getenv("GEMINI_API_KEY_FREE", "").strip()

    paid_client = genai.Client(api_key=paid_key) if paid_key else None
    free_client = genai.Client(api_key=free_key) if free_key else None
    active_client = paid_client or free_client

    if not active_client:
        raise RuntimeError("❌ Aucune clé GEMINI_API_KEY configurée dans .env")

    full_content = (
        f"{system_instruction}\n\n---\n\nDemande utilisateur :\n{prompt_text}"
        if system_instruction
        else prompt_text
    )

    last_error = None

    for model_name in models:
        # Configuration spécifique par modèle : bridage de la réflexion uniquement sur Hydrogen
        gen_config = {}
        if json_mode:
            gen_config["response_mime_type"] = "application/json"
        if any(k in model_name.lower() for k in ("hydrogen", "helium")) and thinking_budget >= 0:
            gen_config["thinking_config"] = {"thinking_level": _budget_to_thinking_level(thinking_budget)}

        for attempt in range(1, max_retries + 1):
            try:
                logging.info(f"🔄 Tentative d'appel Gemini [{model_name}] (Essai {attempt}/{max_retries})...")

                def _execute_call():
                    res = active_client.models.generate_content(
                        model=model_name,
                        contents=full_content,
                        config=gen_config if gen_config else None,
                    )
                    return res.text if res else None

                executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                try:
                    future = executor.submit(_execute_call)
                    response_text = future.result(timeout=timeout_val)
                finally:
                    executor.shutdown(wait=False, cancel_futures=True)

                if response_text:
                    logging.info(f"✅ Réponse obtenue avec succès via [{model_name}]")
                    return response_text, model_name

            except concurrent.futures.TimeoutError:
                last_error = f"Timeout ({timeout_val}s) dépassé"
                logging.warning(f"⏱️ {last_error} sur [{model_name}] (Essai {attempt}/{max_retries}).")
                if attempt < max_retries:
                    time.sleep(2.0)

            except Exception as e:
                last_error = str(e)
                logging.warning(f"⚠️ Erreur sur [{model_name}] (Essai {attempt}/{max_retries}) : {last_error}")

                # Si erreur 402 (crédit prépayé épuisé) et clé Free Tier disponible -> bascule immédiate sur la clé gratuite
                if "402" in last_error and free_client and active_client is not free_client:
                    logging.warning("🔀 Crédit Paid épuisé (402) : bascule automatique sur GEMINI_API_KEY_FREE pour la suite.")
                    active_client = free_client
                    break

                if (
                    "429" in last_error
                    or "503" in last_error
                    or "UNAVAILABLE" in last_error
                    or "RESOURCE_EXHAUSTED" in last_error
                ) and attempt < max_retries:
                    time.sleep(2.5)
                    continue
                else:
                    break

        logging.warning(f"❌ Échec sur [{model_name}], passage au modèle suivant...")
        time.sleep(1.0)

    raise RuntimeError(f"❌ Tous les modèles Gemini ont échoué. Dernière erreur : {last_error}")


if __name__ == "__main__":
    cfg = load_gemini_config()
    print("✅ Gemini Manager v3.6.0 initialisé :", cfg)
