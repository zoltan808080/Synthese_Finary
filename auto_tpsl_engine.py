#!/usr/bin/env python3
"""
Moteur d'auto-ajustement des paliers TP/SL par l'IA (SSOT v4.3.0).
- Benchmark BTC, Trailing SL High-Water Mark & Taux EUR/USD Live (OKX)
- Verrous Python durs : grâce 72h (SL <= -13% en ENTRY), cliquet SL strict,
  sanctuarisation Break-Even (TP1_DONE) et garde-fou anti-faux-SL intraday.
"""

import json
from datetime import datetime
import logging
import os
import re
import requests
from dotenv import load_dotenv

from db_manager import (
    get_auto_tp_sl_status,
    get_open_positions,
    update_highest_price_seen,
    update_trade_levels,
)
from gemini_manager import call_gemini_with_fallback
from prompt_loader import get_system_prompt

try:
    from macro_market_engine import format_macro_context_for_prompt
    MACRO_AVAILABLE = True
except ImportError:
    MACRO_AVAILABLE = False

try:
    from rsi_engine import build_rsi_heatmap_dataframe
    RSI_AVAILABLE = True
except ImportError:
    RSI_AVAILABLE = False

try:
    from funding_oi_engine import get_funding_oi_summary
    FOI_AVAILABLE = True
except ImportError:
    FOI_AVAILABLE = False

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

_CACHED_USD_EUR_RATE = None


def get_usd_to_eur_rate():
    """Récupère le taux USD/USDC vers EUR en direct (mis en cache sur le cycle)."""
    global _CACHED_USD_EUR_RATE
    if _CACHED_USD_EUR_RATE is not None:
        return _CACHED_USD_EUR_RATE
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        res = requests.get("https://www.okx.com/api/v5/market/ticker?instId=USDC-EUR", headers=headers, timeout=3)
        if res.status_code == 200:
            data = res.json().get("data", [])
            if data and float(data[0].get("last", 0)) > 0:
                _CACHED_USD_EUR_RATE = float(data[0]["last"])
                return _CACHED_USD_EUR_RATE
    except Exception:
        pass
    try:
        res = requests.get("https://api.kraken.com/0/public/Ticker?pair=EURUSDT", headers=headers, timeout=3)
        if res.status_code == 200:
            result = res.json().get("result", {})
            if result:
                key = list(result.keys())[0]
                px = float(result[key]["c"][0])
                if px > 0:
                    _CACHED_USD_EUR_RATE = 1.0 / px
                    return _CACHED_USD_EUR_RATE
    except Exception:
        pass
    return 0.89


def fetch_live_price(symbol, exchange="KRAKEN"):
    """Récupère le prix spot live d'un actif converti en EUR via Kraken ou OKX."""
    clean_sym = str(symbol).upper().replace("USDT", "").replace("EUR", "").strip()
    clean_exch = str(exchange).upper().strip() if exchange else "KRAKEN"
    headers = {"User-Agent": "Mozilla/5.0"}
    usd_eur = get_usd_to_eur_rate()

    if clean_sym in ["EUR", "USD"]:
        return 1.0 if clean_sym == "EUR" else usd_eur

    if "KRAKEN" in clean_exch:
        for pair in [f"{clean_sym}EUR", f"X{clean_sym}ZEUR"]:
            try:
                res = requests.get(f"https://api.kraken.com/0/public/Ticker?pair={pair}", headers=headers, timeout=4)
                if res.status_code == 200:
                    res_json = res.json().get("result", {})
                    if res_json:
                        k = list(res_json.keys())[0]
                        price = float(res_json[k]["c"][0])
                        if price > 0:
                            return price
            except Exception:
                pass

    if "OKX" in clean_exch:
        try:
            res = requests.get(f"https://www.okx.com/api/v5/market/ticker?instId={clean_sym}-EUR", headers=headers, timeout=3)
            if res.status_code == 200:
                data = res.json().get("data", [])
                if data and float(data[0].get("last", 0)) > 0:
                    return float(data[0]["last"])
        except Exception:
            pass
        for inst in [f"{clean_sym}-USDT", f"{clean_sym}-USDC"]:
            try:
                res = requests.get(f"https://www.okx.com/api/v5/market/ticker?instId={inst}", headers=headers, timeout=3)
                if res.status_code == 200:
                    data = res.json().get("data", [])
                    if data and float(data[0].get("last", 0)) > 0:
                        return float(data[0]["last"]) * usd_eur
            except Exception:
                pass

    try:
        res = requests.get(f"https://api.kraken.com/0/public/Ticker?pair={clean_sym}EUR", headers=headers, timeout=3)
        if res.status_code == 200:
            res_json = res.json().get("result", {})
            if res_json:
                k = list(res_json.keys())[0]
                price = float(res_json[k]["c"][0])
                if price > 0:
                    return price
    except Exception:
        pass

    return 0.0


def parse_llm_json(raw_text):
    """Décode proprement le JSON renvoyé par Gemini même en cas de texte parasite."""
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text, strict=False)
    except Exception:
        pass
    cleaned = re.sub(r'\\([^"\\/bfnrtu])', r"\1", text)
    try:
        return json.loads(cleaned, strict=False)
    except Exception:
        pass
    match = re.search(r"(\{[\s\S]*\})", text)
    if match:
        cand = re.sub(r'\\([^"\\/bfnrtu])', r"\1", match.group(1))
        return json.loads(cand, strict=False)
    raise ValueError(f"JSON invalide : {text[:160]}...")


def apply_sl_guardrails(pos_meta, new_sl):
    """
    Applique les 4 verrous Python durs SSOT v4.3.0 sur le Stop-Loss proposé par l'IA :
    1. Grâce 72h : en phase ENTRY (days_open <= 3, PnL < +12%), ne jamais resserrer au-dessus de -13% du PRU.
    2. Cliquet strict : ne jamais abaisser un SL existant (sauf si SL initial manquant).
    3. Sanctuarisation Free Ride : en TP1_DONE / TP2_DONE, ne jamais descendre sous le PRU (Break-Even).
    4. Anti-faux-SL intraday : ne jamais placer le SL au-dessus de 98.5% du cours live si la position est saine.
    """
    entry = pos_meta["price_entry"]
    cur_px = pos_meta["current_price"]
    cur_sl = pos_meta["current_sl"]
    days_open = pos_meta["days_open"]
    step = pos_meta["step"]
    pnl_pct = pos_meta["pnl_pct"]
    notes = []

    sl_safe = float(new_sl)

    # 1. Verrou grâce 72h en phase ENTRY
    if step == "ENTRY" and days_open <= 3 and pnl_pct < 12.0 and entry > 0:
        max_sl_72h = round(entry * 0.87, 6)  # Plancher -13% max de resserrement
        if sl_safe > max_sl_72h:
            sl_safe = cur_sl if (0 < cur_sl <= max_sl_72h) else max_sl_72h
            notes.append("verrou 72h (-13% max)")

    # 2. Cliquet strict : interdiction d'abaisser un SL existant
    if cur_sl > 0 and sl_safe < cur_sl:
        sl_safe = cur_sl
        notes.append("cliquet anti-abaissement SL")

    # 3. Sanctuarisation Break-Even sur Free Ride
    if step in ("TP1_DONE", "TP2_DONE") and entry > 0 and sl_safe < entry:
        sl_safe = entry
        notes.append("plancher Break-Even Free Ride")

    # 4. Garde-fou anti-faux-SL intraday
    if cur_px > 0 and (cur_sl <= 0 or cur_px > cur_sl):
        max_intraday_sl = round(cur_px * 0.985, 6)
        if sl_safe >= max_intraday_sl:
            sl_safe = cur_sl if (0 < cur_sl < max_intraday_sl) else max_intraday_sl
            notes.append("garde-fou anti-faux-SL intraday")

    # 4b. Priorité absolue à la sanctuarisation Break-Even sur Free Ride
    if step in ("TP1_DONE", "TP2_DONE") and entry > 0 and sl_safe < entry:
        sl_safe = entry
        if "plancher Break-Even Free Ride" not in notes:
            notes.append("plancher Break-Even Free Ride")

    return round(sl_safe, 6), notes


def run_auto_tpsl_cycle(manual_trigger=False):
    """Exécute un cycle de réévaluation et d'ajustement automatique des paliers TP/SL (SSOT v4.3.0)."""
    global _CACHED_USD_EUR_RATE
    _CACHED_USD_EUR_RATE = None  # Force un taux EUR/USD frais à chaque cycle

    trigger_type = "MANUEL (Streamlit)" if manual_trigger else "AUTOMATIQUE (Cron 8h)"
    logging.info(f"🤖 Démarrage du cycle Auto TP/SL — Mode {trigger_type} v4.3.0...")

    open_pos = get_open_positions()
    auto_map = get_auto_tp_sl_status()
    target_positions = [p for p in open_pos if auto_map.get(p[0], True)]

    if not target_positions:
        logging.info("ℹ️ Aucune position active configurée en mode Auto IA.")
        return {"updated_count": 0, "logs": ["Aucune position en mode Auto IA."]}

    symbols = [p[1] for p in target_positions]
    btc_live_price = fetch_live_price("BTC", "KRAKEN") or fetch_live_price("BTC", "OKX") or 1.0

    macro_context = ""
    if MACRO_AVAILABLE:
        try:
            macro_context = f"\n{format_macro_context_for_prompt()}"
        except Exception as e:
            logging.warning(f"⚠️ Erreur chargement Macro : {e}")

    rsi_context = ""
    if RSI_AVAILABLE:
        try:
            df_rsi = build_rsi_heatmap_dataframe(symbols)
            if not df_rsi.empty:
                rsi_context = f"\nINDICATEURS RSI EN DIRECT :\n{df_rsi.to_string(index=False)}"
        except Exception as e:
            logging.warning(f"⚠️ Erreur chargement RSI : {e}")

    foi_context = ""
    if FOI_AVAILABLE:
        try:
            foi_data = get_funding_oi_summary(symbols)
            if foi_data and "pairs" in foi_data:
                foi_context = f"\nMICROSTRUCTURE & FUNDING RATES :\n{json.dumps(foi_data['pairs'], separators=(',', ':'))}"
        except Exception as e:
            logging.warning(f"⚠️ Erreur chargement Funding/OI : {e}")

    positions_payload = []
    pos_meta_map = {}

    for p in target_positions:
        p_id, sym, exch, entry, amt, tp1, tp2, sl, sl_type, step = p[:10]
        entry = float(entry) if entry else 0.0
        amt = float(amt) if amt else 0.0
        tp1 = float(tp1) if tp1 else 0.0
        tp2 = float(tp2) if tp2 else 0.0
        sl = float(sl) if sl else 0.0
        step = step or "ENTRY"

        btc_entry = float(p[12]) if (len(p) > 12 and p[12] is not None and float(p[12]) > 0) else btc_live_price
        hwm_raw = float(p[13]) if (len(p) > 13 and p[13] is not None and float(p[13]) > 0) else entry

        current_price = fetch_live_price(sym, exch) or entry
        if current_price > 0:
            update_highest_price_seen(p_id, current_price)

        highest_seen = max(hwm_raw, current_price, entry)
        pnl_pct = (((current_price - entry) / entry) * 100.0) if entry > 0 else 0.0
        btc_pnl_pct = (((btc_live_price - btc_entry) / btc_entry) * 100.0) if btc_entry > 0 else 0.0
        alpha_vs_btc_pct = pnl_pct - btc_pnl_pct
        drawdown_from_hwm_pct = (((current_price - highest_seen) / highest_seen) * 100.0) if highest_seen > 0 else 0.0

        days_open = 0
        if len(p) > 10 and p[10]:
            try:
                _dt_open = datetime.fromisoformat(str(p[10]).replace("Z", "+00:00"))
                days_open = max(0, (datetime.now(_dt_open.tzinfo) - _dt_open).days)
            except Exception:
                days_open = 0

        item = {
            "days_open": days_open,
            "id": p_id,
            "symbol": sym,
            "exchange": exch,
            "price_entry": round(entry, 6),
            "current_price": round(current_price, 6),
            "highest_price_seen": round(highest_seen, 6),
            "drawdown_from_hwm_pct": round(drawdown_from_hwm_pct, 2),
            "pnl_pct": round(pnl_pct, 2),
            "btc_price_entry": round(btc_entry, 2),
            "btc_current_price": round(btc_live_price, 2),
            "btc_pnl_pct": round(btc_pnl_pct, 2),
            "alpha_vs_btc_pct": round(alpha_vs_btc_pct, 2),
            "amount_eur": round(amt, 2),
            "current_tp1": round(tp1, 6),
            "current_tp2": round(tp2, 6),
            "current_sl": round(sl, 6),
            "step": step,
        }
        positions_payload.append(item)
        pos_meta_map[p_id] = item

    system_prompt = get_system_prompt("auto_tpsl")
    user_payload = f"""SITUATION DES POSITIONS À ÉVALUER (PRIX EN EUR — BENCHMARK BTC & HIGH-WATER MARK) :
{json.dumps(positions_payload, separators=(",", ":"), ensure_ascii=False)}

{macro_context}

{rsi_context}

{foi_context}"""

    try:
        raw_response, used_model = call_gemini_with_fallback(
            prompt_text=user_payload,
            system_instruction=system_prompt,
            json_mode=True,
        )
        logging.info(f"✅ Analyse Auto TP/SL générée via [{used_model}]")
    except Exception as e:
        logging.error(f"❌ Échec appel Gemini dans auto_tpsl_engine : {e}")
        return {"updated_count": 0, "logs": [f"❌ Échec de l'analyse IA : {e}"]}

    if not raw_response:
        return {"updated_count": 0, "logs": ["❌ Échec de réponse des modèles Gemini."]}

    try:
        data = parse_llm_json(raw_response)
        recs = data.get("recommendations", [])
    except Exception as e:
        logging.error(f"❌ Erreur de parsing JSON ({used_model}) : {e}")
        return {"updated_count": 0, "logs": [f"Erreur parsing JSON ({used_model}) : {e}"]}

    updated_count = 0
    logs = [f"🤖 Modèle utilisé : `{used_model}`"]

    for r in recs:
        p_id = r.get("id")
        tp1 = r.get("tp1_price")
        tp2 = r.get("tp2_price")
        sl = r.get("sl_price")
        justif = r.get("justification", "")

        if not (p_id and tp1 and sl and p_id in pos_meta_map):
            continue

        meta = pos_meta_map[p_id]
        tp1_f = float(tp1)
        tp2_f = float(tp2) if tp2 else meta["current_tp2"]
        sl_f, guard_notes = apply_sl_guardrails(meta, float(sl))

        update_trade_levels(p_id, tp1_price=tp1_f, tp2_price=tp2_f, sl_price=sl_f)
        updated_count += 1
        guard_str = f" [🛡️ {', '.join(guard_notes)}]" if guard_notes else ""
        log_line = (
            f"✅ Position ID {p_id} ({r.get('symbol', meta['symbol'])}) réalignée -> "
            f"TP1: {tp1_f:.4f}€ | SL: {sl_f:.4f}€{guard_str} ({justif})"
        )
        logs.append(log_line)
        logging.info(log_line)

    return {"updated_count": updated_count, "logs": logs}


if __name__ == "__main__":
    run_auto_tpsl_cycle(manual_trigger=False)
