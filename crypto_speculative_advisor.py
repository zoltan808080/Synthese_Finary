#!/usr/bin/env python3
"""Moteur d'analyse et de recommandation spéculative Crypto v4.0.0 (Découverte Dynamique de Marché & Confluence IA SSOT)."""

import datetime
import json
import logging
import os
import re
import requests
from dotenv import load_dotenv

from db_manager import add_recommendation, get_open_positions, init_db, get_all_core_metadata
from exchange_connectors import (
    get_all_exchange_crypto_balances,
    get_total_verified_cash,
)
from gemini_manager import call_gemini_with_fallback
from prompt_loader import get_system_prompt

# 1. Contexte Macro SSOT & Boussole de Flux
try:
    from macro_market_engine import (
        get_complete_macro_context,
        fetch_fear_and_greed_index as macro_fng,
        check_circuit_breaker as macro_cb,
        format_macro_context_for_prompt as macro_format_prompt,
    )
    MACRO_ENGINE_AVAILABLE = True
except ImportError:
    MACRO_ENGINE_AVAILABLE = False

# 2. Moteur de Découverte Dynamique du Marché (v4.0.0)
try:
    from market_discovery_engine import get_dynamic_speculative_candidates
    DISCOVERY_ENGINE_AVAILABLE = True
except ImportError:
    DISCOVERY_ENGINE_AVAILABLE = False

# 3. Screener RSI Multi-TF
try:
    from rsi_engine import build_rsi_heatmap_dataframe
    RSI_ENGINE_AVAILABLE = True
except ImportError:
    RSI_ENGINE_AVAILABLE = False

# 4. Microstructure (Funding Rates & Open Interest)
try:
    from funding_oi_engine import get_funding_oi_summary
    FUNDING_ENGINE_AVAILABLE = True
except ImportError:
    FUNDING_ENGINE_AVAILABLE = False

load_dotenv()
init_db()

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = os.getenv("TELEGRAM_ALLOWED_USER_ID")

SPECULATIVE_PCT = float(os.getenv("CRYPTO_SPECULATIVE_PCT", "0.10"))


def check_circuit_breaker():
    """Vérifie si le marché est en mode crash via le moteur Macro SSOT ou fallback."""
    if MACRO_ENGINE_AVAILABLE:
        try:
            return macro_cb()
        except Exception as e:
            logging.warning(f"⚠️ Erreur macro_market_engine (circuit_breaker) : {e}")

    change_24h = 0.0
    try:
        res = requests.get(
            "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=eur&include_24hr_change=true",
            timeout=5,
        )
        if res.status_code == 200:
            val = res.json().get("bitcoin", {}).get("eur_24h_change")
            if val is not None and val != 0.0:
                change_24h = float(val)
                return (change_24h <= -5.0), change_24h
    except Exception as e:
        logging.warning(f"⚠️ Erreur BTC 24h CoinGecko fallback : {e}")

    return False, round(change_24h, 2)


def fetch_fear_and_greed_index():
    """Récupère l'indice Fear & Greed via le moteur Macro SSOT ou fallback."""
    if MACRO_ENGINE_AVAILABLE:
        try:
            return macro_fng()
        except Exception as e:
            logging.warning(f"⚠️ Erreur macro_market_engine (fng) : {e}")

    try:
        res = requests.get("https://api.alternative.me/fng/", timeout=5)
        if res.status_code == 200:
            data = res.json().get("data", [])[0]
            return {
                "value": int(data.get("value", 50)),
                "classification": data.get("value_classification", "Neutral"),
            }
    except Exception as e:
        logging.warning(f"⚠️ Erreur Fear & Greed API fallback : {e}")
    return {"value": 50, "classification": "Neutral"}


def fetch_live_price(sym, exch="OKX", eur_usd_rate=1.12):
    """Récupère le prix spot en direct converti en EUR avec isolation stricte des exchanges."""
    clean_sym = str(sym).upper().replace("USDT", "").replace("EUR", "").strip()
    clean_exch = str(exch).upper().strip() if exch else ""
    rate = eur_usd_rate if eur_usd_rate and eur_usd_rate > 0 else 1.12

    if clean_sym in ["EUR", "USD"]:
        return 1.0 if clean_sym == "EUR" else (1.0 / rate)

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"
    }

    # 1. Routage prioritaire Kraken
    if "KRAKEN" in clean_exch:
        for pair in [f"{clean_sym}EUR", f"X{clean_sym}ZEUR"]:
            try:
                res = requests.get(
                    f"https://api.kraken.com/0/public/Ticker?pair={pair}",
                    headers=headers,
                    timeout=3.0,
                )
                if res.status_code == 200:
                    result = res.json().get("result", {})
                    if result:
                        key = list(result.keys())[0]
                        price = float(result[key]["c"][0])
                        if price > 0:
                            return price
            except Exception:
                pass

        for pair in [f"{clean_sym}USD", f"{clean_sym}USDT"]:
            try:
                res = requests.get(
                    f"https://api.kraken.com/0/public/Ticker?pair={pair}",
                    headers=headers,
                    timeout=3.0,
                )
                if res.status_code == 200:
                    result = res.json().get("result", {})
                    if result:
                        key = list(result.keys())[0]
                        price = float(result[key]["c"][0])
                        if price > 0:
                            return price / rate
            except Exception:
                pass

        return None

    # 2. Routage OKX
    try:
        res = requests.get(
            f"https://www.okx.com/api/v5/market/ticker?instId={clean_sym}-EUR",
            headers=headers,
            timeout=2.0,
        )
        if res.status_code == 200:
            data = res.json().get("data", [])
            if data:
                price = float(data[0].get("last", 0))
                if price > 0:
                    return price
    except Exception:
        pass

    try:
        res = requests.get(
            f"https://www.okx.com/api/v5/market/ticker?instId={clean_sym}-USDT",
            headers=headers,
            timeout=2.0,
        )
        if res.status_code == 200:
            data = res.json().get("data", [])
            if data:
                price = float(data[0].get("last", 0))
                if price > 0:
                    return price / rate
    except Exception:
        pass

    # 3. Fallback Kraken générique
    try:
        res_k = requests.get(
            f"https://api.kraken.com/0/public/Ticker?pair={clean_sym}EUR",
            headers=headers,
            timeout=2.0,
        )
        if res_k.status_code == 200:
            result_k = res_k.json().get("result", {})
            if result_k:
                key = list(result_k.keys())[0]
                price = float(result_k[key]["c"][0])
                if price > 0:
                    return price
    except Exception:
        pass

    return 0.0


def send_telegram_with_inline_buttons(text, inline_keyboard=None):
    """
    Envoie un message formaté sur Telegram avec découpage intelligent <= 3900 caractères
    et fallback automatique en texte brut pour garantir une réception sans faille.
    """
    if not BOT_TOKEN or not ALLOWED_USER_ID:
        logging.warning("⚠️ Configuration Telegram manquante (BOT_TOKEN ou ALLOWED_USER_ID non configuré).")
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    max_len = 3900
    chunks = []
    if len(text) <= max_len:
        chunks = [text]
    else:
        current_chunk = ""
        for line in text.splitlines(keepends=True):
            while len(line) > max_len:
                if current_chunk:
                    chunks.append(current_chunk)
                    current_chunk = ""
                chunks.append(line[:max_len])
                line = line[max_len:]
            if len(current_chunk) + len(line) > max_len:
                chunks.append(current_chunk)
                current_chunk = line
            else:
                current_chunk += line
        if current_chunk.strip():
            chunks.append(current_chunk)

    success = True
    for i, chunk in enumerate(chunks):
        is_last = (i == len(chunks) - 1)
        kb = inline_keyboard if is_last else None

        payload = {
            "chat_id": ALLOWED_USER_ID,
            "text": chunk,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
        if kb:
            payload["reply_markup"] = {"inline_keyboard": kb}

        try:
            res = requests.post(url, json=payload, timeout=10)
            if res.status_code != 200:
                logging.warning(
                    f"⚠️ Échec Telegram Markdown (HTTP {res.status_code} - {res.text}) : "
                    "Nouvelle tentative immédiate en texte brut..."
                )
                payload.pop("parse_mode", None)
                res_fallback = requests.post(url, json=payload, timeout=10)
                if res_fallback.status_code != 200:
                    logging.error(f"❌ Échec envoi Telegram fallback (HTTP {res_fallback.status_code}) : {res_fallback.text}")
                    success = False
                else:
                    logging.info(f"✅ Message Telegram ({i+1}/{len(chunks)}) délivré avec succès (fallback texte brut).")
            else:
                logging.info(f"✅ Message Telegram ({i+1}/{len(chunks)}) délivré avec succès.")
        except Exception as e:
            logging.error(f"❌ Erreur réseau Telegram : {e}")
            success = False

    return success


def parse_llm_json(raw_text):
    """
    Extrait et décode proprement une structure JSON renvoyée par le LLM,
    même en présence de séquences d'échappement non conformes (\$, \*, \_, etc.).
    """
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)

    # 1. Tentative directe
    try:
        return json.loads(text, strict=False)
    except Exception:
        pass

    # 2. Nettoyage des antislashs d'échappement invalides dans les chaînes JSON
    # Répare les séquences comme \* ou \$ qui ne sont pas des échappements JSON valides
    cleaned = re.sub(r'\\([^"\\/bfnrtu])', r'\1', text)
    try:
        return json.loads(cleaned, strict=False)
    except Exception:
        pass

    # 3. Extraction par bloc regex si du texte parasite entoure le JSON
    match = re.search(r"(\{[\s\S]*\})", text)
    if match:
        candidate = match.group(1)
        try:
            return json.loads(candidate, strict=False)
        except Exception:
            candidate_cleaned = re.sub(r'\\([^"\\/bfnrtu])', r'\1', candidate)
            return json.loads(candidate_cleaned, strict=False)

    raise ValueError(f"Impossible de parser la réponse JSON du LLM : {text[:200]}...")


def calculate_unified_crypto_categories(eur_usd_rate=1.12):
    """Calcul 100% autonome et SSOT unifié avec le Dashboard v3.9.1 (Exchanges + Exodus + BDD SQLite)."""
    all_crypto_balances = get_all_exchange_crypto_balances()
    positions = get_open_positions()

    speculative_symbols = {
        str(p[1]).upper().replace("USDT", "").replace("EUR", "").strip()
        for p in positions
        if len(p) > 1 and p[1]
    }

    val_majors = 0.0
    val_core = 0.0
    val_speculative = 0.0
    val_real_fiat = 0.0
    val_stables_crypto = 0.0

    holdings_by_asset = {}

    # 1. Positions spéculatives actives BDD
    for p in positions:
        sym = str(p[1]).upper().replace("USDT", "").replace("EUR", "").strip()
        exch = p[2] if len(p) > 2 else ""
        entry_eur = float(p[3]) if p[3] is not None else 0.0
        amount_eur = float(p[4]) if p[4] is not None else 0.0
        lp = fetch_live_price(sym, exch, eur_usd_rate=eur_usd_rate) or entry_eur
        qty = (amount_eur / entry_eur) if entry_eur > 0 else 0.0
        current_val = qty * lp
        val_speculative += current_val

        holdings_by_asset[sym] = holdings_by_asset.get(sym, 0.0) + current_val

    # 2. Soldes réels Exchanges & Wallets
    if all_crypto_balances:
        for asset, info in all_crypto_balances.items():
            amt = info.get("amount", 0.0) if isinstance(info, dict) else float(info)
            exch = info.get("exchange", "") if isinstance(info, dict) else ""
            asset_u = str(asset).upper().strip()

            if asset_u in ["EUR", "USD"]:
                val_real_fiat += amt if asset_u == "EUR" else (amt / eur_usd_rate)
            elif asset_u in ["USDT", "USDC", "DAI", "FDUSD"]:
                val_v = amt / eur_usd_rate
                val_stables_crypto += val_v
                holdings_by_asset[asset_u] = holdings_by_asset.get(asset_u, 0.0) + val_v
            elif asset_u in ["BTC", "ETH"]:
                lp = fetch_live_price(asset_u, exch, eur_usd_rate=eur_usd_rate) or 0.0
                asset_val = amt * lp
                val_majors += asset_val
                holdings_by_asset[asset_u] = holdings_by_asset.get(asset_u, 0.0) + asset_val
            elif asset_u in speculative_symbols:
                pass
            else:
                lp = fetch_live_price(asset_u, exch, eur_usd_rate=eur_usd_rate) or 0.0
                asset_val = amt * lp
                val_core += asset_val
                holdings_by_asset[asset_u] = holdings_by_asset.get(asset_u, 0.0) + asset_val

    total_cash_stables = val_real_fiat + val_stables_crypto
    if total_cash_stables == 0:
        try:
            cash_data = get_total_verified_cash()
            total_cash_stables = cash_data.get("total_cash", 0.0)
            val_real_fiat = total_cash_stables
        except Exception:
            cash_data = {"total_cash": 0.0}
    else:
        cash_data = {
            "total_cash": round(total_cash_stables, 2),
            "fiat": round(val_real_fiat, 2),
            "stables": round(val_stables_crypto, 2),
        }

    total_crypto = val_majors + val_core + val_speculative + total_cash_stables

    if total_crypto > 0:
        pct_majors = (val_majors / total_crypto) * 100.0
        pct_core = (val_core / total_crypto) * 100.0
        pct_spec = (val_speculative / total_crypto) * 100.0
        pct_stables = (total_cash_stables / total_crypto) * 100.0
    else:
        pct_majors = pct_core = pct_spec = pct_stables = 0.0

    holdings_lines = []
    for asset, val_eur in sorted(holdings_by_asset.items(), key=lambda x: x[1], reverse=True):
        if val_eur >= 0.5:
            holdings_lines.append(f"• {asset} : {val_eur:.2f} €")

    return {
        "total_crypto": round(total_crypto, 2),
        "btc_eth": round(val_majors, 2),
        "btc_eth_pct": round(pct_majors, 1),
        "core": round(val_core, 2),
        "core_pct": round(pct_core, 1),
        "speculative": round(val_speculative, 2),
        "speculative_pct": round(pct_spec, 1),
        "stables_cash": round(total_cash_stables, 2),
        "stables_cash_pct": round(pct_stables, 1),
        "val_stables_crypto": round(val_stables_crypto, 2),
        "total_cash_fiat": round(val_real_fiat, 2),
        "holdings_text": "\n".join(holdings_lines) if holdings_lines else "Aucun actif significatif",
        "cash_data": cash_data,
    }


calculate_unfied_crypto_categories = calculate_unified_crypto_categories
calculate_exact_crypto_categories = calculate_unified_crypto_categories


def build_dynamic_market_context(open_pos_list, dynamic_candidates):
    """
    Construit le bloc technique (RSI Multi-TF & Microstructure Funding/OI)
    en réutilisant les métriques déjà calculées par market_discovery_engine pour les candidats
    (évite ~120-160 appels HTTP redondants sur la VM e2-micro).
    """
    cand_by_sym = {
        str(c["symbol"]).upper().strip(): c
        for c in (dynamic_candidates or [])
        if isinstance(c, dict) and c.get("symbol")
    }

    extra_symbols = {"BTC", "ETH", "SOL"}
    for p in open_pos_list:
        if isinstance(p, dict) and "symbole" in p:
            extra_symbols.add(str(p["symbole"]).upper().strip())
        elif isinstance(p, (list, tuple)) and len(p) > 1 and p[1]:
            extra_symbols.add(str(p[1]).upper().replace("USDT", "").replace("EUR", "").strip())

    # Ne requêter RSI/Funding que pour les symboles non déjà enrichis par la découverte
    syms_to_fetch = sorted(s for s in extra_symbols if s not in cand_by_sym)

    rsi_lines = []
    if RSI_ENGINE_AVAILABLE and syms_to_fetch:
        try:
            df_rsi = build_rsi_heatmap_dataframe(syms_to_fetch)
            if not df_rsi.empty:
                rsi_lines.append(df_rsi.to_string(index=False))
        except Exception as e:
            logging.warning(f"⚠️ Erreur RSI engine : {e}")

    if cand_by_sym:
        cand_rsi_rows = [
            f"• {sym}: 1h={c.get('rsi_1h', 50.0):.1f} | 4h={c.get('rsi_4h', 50.0):.1f} | 1D={c.get('rsi_1d', 50.0):.1f} | ATR14={c.get('atr_14d_pct', 0.0):.1f}%"
            for sym, c in sorted(cand_by_sym.items())
        ]
        rsi_lines.append("Candidats Découverte (pré-calculés OKX Wilder limit=100) :\n" + "\n".join(cand_rsi_rows))

    rsi_str = "\n\n".join(rsi_lines) if rsi_lines else "RSI Non disponible"

    foi_lines = []
    if FUNDING_ENGINE_AVAILABLE and syms_to_fetch:
        try:
            foi_data = get_funding_oi_summary(syms_to_fetch)
            if foi_data and "pairs" in foi_data and foi_data["pairs"]:
                foi_lines.append(
                    f"Positions & Benchmarks — FR Moyen (8h) : {foi_data.get('avg_funding_rate', 0):+.4f}% | "
                    f"OI Total : {foi_data.get('total_open_interest_usd', 0)/1e6:,.1f} M$"
                )
                for p_item in foi_data["pairs"][:10]:
                    foi_lines.append(
                        f"• {p_item.get('symbol')} ({p_item.get('exchange')}) : FR 8h={p_item.get('funding_rate_8h_pct', 0):+.4f}% | "
                        f"OI={p_item.get('open_interest_usd', 0)/1e6:,.1f}M$ | Biais={p_item.get('bias_status')}"
                    )
        except Exception as e:
            logging.warning(f"⚠️ Erreur Funding engine : {e}")

    if cand_by_sym:
        foi_lines.append("Candidats Découverte (Funding 8h OKX pré-calculé) :")
        for sym, c in sorted(cand_by_sym.items()):
            fr = float(c.get("funding_8h_pct", 0.0))
            foi_lines.append(f"• {sym} (OKX) : FR 8h={fr:+.4f}%")

    foi_str = "\n".join(foi_lines) if foi_lines else "Microstructure Non disponible"

    return f"""
---
📊 MATRICE TECHNIQUE & SCREENER RSI MULTI-TIMEFRAME (POSITIONS OUVERTES + DÉCOUVERTE DYNAMIQUE) :
{rsi_str}

🔥 MICROSTRUCTURE DE MARCHÉ & DÉRIVÉS (FUNDING RATES 8H & OPEN INTEREST) :
{foi_str}
"""


def generate_crypto_speculative_report():
    """Génère le rapport quotidien spéculatif de 19h via Gemini SSOT v4.0.0 avec découverte dynamique de marché."""
    logging.info("🚀 [v4.0.0] Démarrage du Rapport Spéculatif (Découverte Dynamique + Confluence IA)...")

    is_crash, crash_pct = check_circuit_breaker()
    fng = fetch_fear_and_greed_index()
    open_positions_db = get_open_positions()

    # Benchmark BTC Live pour calcul d'Alpha d'entrée
    btc_live_eur = fetch_live_price("BTC", "KRAKEN") or fetch_live_price("BTC", "OKX") or 1.0

    # 1. Enregistrement des positions ouvertes avec Alpha vs BTC en direct
    formatted_open_positions = []
    for p in open_positions_db:
        p_id = p[0]
        sym = str(p[1]).upper().replace("USDT", "").replace("EUR", "").strip()
        exch = p[2] if len(p) > 2 else "OKX"
        entry_p = float(p[3] or 0.0)
        amt_e = float(p[4] or 0.0)
        tp1_p = float(p[5] or 0.0) if len(p) > 5 else 0.0
        sl_p = float(p[7] or 0.0) if len(p) > 7 else 0.0
        step_val = p[9] if len(p) > 9 and p[9] else "ENTRY"
        btc_entry = float(p[12] or 0.0) if len(p) > 12 and p[12] else btc_live_eur

        lp = fetch_live_price(sym, exch) or entry_p
        qty = (amt_e / entry_p) if entry_p > 0 else 0.0
        val_cur = qty * lp
        pnl_pct = ((lp - entry_p) / entry_p * 100.0) if entry_p > 0 else 0.0
        btc_pnl = ((btc_live_eur - btc_entry) / btc_entry * 100.0) if btc_entry > 0 else 0.0
        alpha_btc = pnl_pct - btc_pnl

        days_open = 0
        if len(p) > 10 and p[10]:
            try:
                d_str = str(p[10]).strip()[:10]
                days_open = max(0, (datetime.date.today() - datetime.date.fromisoformat(d_str)).days)
            except Exception:
                pass
        is_fr = (step_val in ("TP1_DONE", "TP2_DONE")) or (sl_p >= entry_p and entry_p > 0)
        formatted_open_positions.append({
            "id": p_id,
            "symbole": sym,
            "exchange": exch,
            "jours_detention": days_open,
            "valeur_actuelle_eur": round(val_cur, 2),
            "prix_entree_eur": round(entry_p, 4),
            "prix_actuel_eur": round(lp, 4),
            "pnl_pct": round(pnl_pct, 2),
            "alpha_vs_btc_pct": round(alpha_btc, 2),
            "tp1_eur": round(tp1_p, 4),
            "sl_eur": round(sl_p, 4),
            "etape": "TP1_DONE (FREE RIDE ACTIF — NE PAS RECOMMANDER UNE NOUVELLE VENTE 50%)" if is_fr else "ENTRY",
        })

    # 2. Ingestion des catégories et liquidités globales
    cats = calculate_unified_crypto_categories()
    total_crypto = cats["total_crypto"]
    target_budget = total_crypto * SPECULATIVE_PCT

    # 3. Moteur de Découverte Dynamique du Marché (Top 15 pépites liquides filtrées)
    dynamic_candidates = []
    dynamic_symbols = []
    if DISCOVERY_ENGINE_AVAILABLE and not is_crash:
        try:
            dynamic_candidates, dynamic_symbols = get_dynamic_speculative_candidates(
                top_n=15, min_volume_usd=4_000_000, force_refresh=True
            )
            logging.info(f"🔍 Vivier dynamique injecté : {len(dynamic_candidates)} candidats ({', '.join(dynamic_symbols[:6])}...)")
        except Exception as e:
            logging.error(f"⚠️ Erreur lors de la découverte dynamique : {e}")

    # 4. Matrice Technique & Microstructure sur l'univers découvert
    tech_micro_block = build_dynamic_market_context(formatted_open_positions, dynamic_candidates)

    # 5. Contexte Macro SSOT & Boussole de Flux
    macro_prompt_block = (
        macro_format_prompt()
        if MACRO_ENGINE_AVAILABLE
        else f"DONNÉES DU MARCHÉ ET CONTEXTE MACRO :\n- Statut Circuit Breaker : {'🚨 DEFENSIVE MODE' if is_crash else '✅ NORMAL'} (Var BTC 24h : {crash_pct:+.2f}%)\n- Indice Fear & Greed : {fng['value']}/100 ({fng['classification']})"
    )

    # 6. Extraction des métadonnées CORE pour rappel anti-doublon formel
    core_meta_dict = {}
    try:
        core_meta_dict = get_all_core_metadata()
    except Exception:
        pass
    core_summary = ", ".join([f"{k} ({v.get('thesis_status')})" for k, v in core_meta_dict.items()]) if core_meta_dict else "SOL, BNB, LINK, SUI, XRP"

    system_instruction = get_system_prompt("advisor_speculative")

    # Calcul SSOT v4.3.1 du Budget Réellement Déployable
    fng_val = fng.get("value", 50) if isinstance(fng, dict) else 50
    target_cash_pct = 9.0 if fng_val < 25 else (13.0 if fng_val < 60 else 19.0)
    reserve_cash_dyn_eur = total_crypto * (target_cash_pct / 100.0)
    marge_avant_cible_10 = max(0.0, target_budget - cats["speculative"])
    deployable_budget_eur = max(
        0.0, min(marge_avant_cible_10, cats["stables_cash"] - reserve_cash_dyn_eur)
    )

    user_context = f"""DONNÉES CHIFFRÉES TEMPS RÉEL DU PORTEFEUILLE (EXCHANGES + EXODUS) :
- Valeur totale du portefeuille : {total_crypto:,.2f} €
- Enveloppe spéculative cible ({SPECULATIVE_PCT*100:.0f}%) : {target_budget:,.2f} €
- Réserve Cash Dynamique (F&G={fng_val} ➔ cible {target_cash_pct:.0f}%) : {reserve_cash_dyn_eur:,.2f} €
- BUDGET RÉELLEMENT DÉPLOYABLE IMMÉDIATEMENT (v4.3.1) : {deployable_budget_eur:,.2f} € (min(marge avant 10%={marge_avant_cible_10:,.2f} €, excédent cash={cats['stables_cash'] - reserve_cash_dyn_eur:,.2f} €))

VENTILATION EXACTE DU CAPITAL (SSOT DASHBOARD) :
• Majeures (BTC & ETH) : {cats['btc_eth']:,.2f} € ({cats['btc_eth_pct']:.1f}%) [Cible : 55%]
• Poche CORE (Long Terme) : {cats['core']:,.2f} € ({cats['core_pct']:.1f}%) [Cible : 22%]
• Spéculatif Actif (Moonbag BDD) : {cats['speculative']:,.2f} € ({cats['speculative_pct']:.1f}%) [Cible : 10% / Max : 12%]
• Liquidités Totales (Cash + Stables) : {cats['stables_cash']:,.2f} € ({cats['stables_cash_pct']:.1f}%) [Cible : 13%]

DÉTAIL DU CASH MOBILISABLE :
• Stablecoins (USDT/USDC/DAI/FDUSD) : {cats['val_stables_crypto']:,.2f} €
• Cash Fiat (EUR/USD) : {cats['total_cash_fiat']:,.2f} €

ACTIFS DÉTENUS EN POCHE CORE (INTERDICTION STRICTE ANTI-DOUBLON) :
{core_summary}

POSITIONS SPÉCULATIVES ACTIVES EN BDD (AVEC ALPHA VS BTC EN DIRECT) :
{json.dumps(formatted_open_positions, separators=(",", ":"), ensure_ascii=False)}

{macro_prompt_block}

VIVIER DYNAMIQUE DU MARCHÉ ISSU DU SCREENER (TOP 15 LIQUIDES FILTRÉS HORS PORTEFEUILLE) :
{json.dumps(dynamic_candidates, separators=(",", ":"), ensure_ascii=False)}

{tech_micro_block}

CONSIGNE FORMAT DE RÉPONSE JSON OBLIGATOIRE (v4.3.0 — TOUS LES PRIX EN EUR POUR LA BDD) :
Utilise impérativement les niveaux `trade_plan` (`entry_limit_eur`, `tp1_eur`, `tp2_eur`, `stop_loss_eur`, `allocation_eur`) dans le tableau `recommendations` (et affiche les équivalents USDT dans le texte Markdown pour les ordres OKX).
{{
  "report_markdown": "Texte Markdown riche rédigé selon le canevas strict (Synthèse Macro, Audit Positions, Screener Confluence v4.3.0 et Tickets d'Ordres copiables avec prix USDT et EUR)...",
  "recommendations": [
    {{
      "symbol": "SYMBOLE_DETECTE",
      "exchange": "OKX",
      "price": 0.1234,
      "amount_eur": 160.0,
      "sell_symbol": "USDC",
      "tp1_price": 0.1505,
      "tp2_price": 0.1851,
      "sl_price": 0.1049,
      "sl_type": "atr_14d_invalidation"
    }}
  ]
}}"""

    report_text = None
    recs = []
    used_model = "Inconnu"

    try:
        raw_response, used_model = call_gemini_with_fallback(
            prompt_text=user_context,
            system_instruction=system_instruction,
            json_mode=True,
        )
        if raw_response:
            data = parse_llm_json(raw_text=raw_response)
            report_text = data.get("report_markdown", "")
            recs = data.get("recommendations", [])
            logging.info(f"✅ Rapport généré avec succès via [{used_model}] avec {len(recs)} recommandation(s).")
    except Exception as e:
        logging.error(f"❌ Échec critique lors de la génération par Gemini : {e}")

    if report_text:
        inline_keyboard = []
        hard_blocked = is_crash or cats["speculative_pct"] >= 12.0 or deployable_budget_eur <= 0.0
        if hard_blocked and recs:
            logging.warning(
                f"🛡️ Verrou Doctrinal v4.3.1 actif (crash={is_crash}, spec={cats['speculative_pct']:.2f}%, "
                f"budget_déployable={deployable_budget_eur:.2f}€) : {len(recs)} recommandation(s) non persistée(s)."
            )
            recs = []
        for r in recs[:2]:
            sym_rec = r.get("symbol", "UNKNOWN").upper().strip()
            exch_rec = r.get("exchange", "OKX")
            price = float(r.get("price", 0.0))
            tp1_p = float(r.get("tp1_price") or (price * 1.22))
            tp2_p = float(r.get("tp2_price") or (price * 1.50))
            sl_p = float(r.get("sl_price") or (price * 0.85))
            amt_eur = float(r.get("amount_eur", 160.0))
            sell_info = f" (via {r.get('sell_symbol')})" if r.get("sell_symbol") else ""

            # Garde-fou anti-confusion USDT vs EUR : normalise en EUR si Gemini a fourni un prix USD sur OKX
            live_eur = fetch_live_price(sym_rec, exch_rec) or 0.0
            if live_eur > 0 and price > 0:
                ratio_vs_live = price / live_eur
                if 1.06 <= ratio_vs_live <= 1.22 and "OKX" in str(exch_rec).upper():
                    conv = live_eur / price
                    logging.info(f"💱 Normalisation USDT->EUR pour {sym_rec} (facteur {conv:.4f})")
                    price = round(price * conv, 6)
                    tp1_p = round(tp1_p * conv, 6)
                    tp2_p = round(tp2_p * conv, 6)
                    sl_p = round(sl_p * conv, 6)

            rec_id = add_recommendation(
                symbol=sym_rec,
                exchange=exch_rec,
                price=price,
                amount_eur=amt_eur,
                tp1_price=tp1_p,
                tp2_price=tp2_p,
                sl_price=sl_p,
                sl_type=r.get("sl_type", "atr_14d_invalidation"),
                btc_price_entry=btc_live_eur,
            )
            inline_keyboard.append([
                {
                    "text": f"🎯 Acheter {sym_rec} ({amt_eur:.0f}€){sell_info}",
                    "callback_data": f"trade_take_{rec_id}",
                },
                {
                    "text": f"❌ Ignorer {sym_rec}",
                    "callback_data": f"trade_ignore_{rec_id}",
                },
            ])

        header = (
            "🎯 *RAPPORT CRYPTO SPÉCULATIF (19H) — v4.3.0*\n"
            f"_Données du {datetime.date.today().strftime('%d/%m/%Y')} | Fear & Greed: {fng['value']}/100_\n"
            f"_🤖 Découverte Dynamique Marché ({len(dynamic_candidates)} actifs) | Modèle : `{used_model}`_\n\n"
        )

        send_telegram_with_inline_buttons(
            header + report_text, inline_keyboard=inline_keyboard
        )
    else:
        logging.error("❌ Échec critique : le rapport n'a pas pu être transmis sur Telegram.")


if __name__ == "__main__":
    generate_crypto_speculative_report()