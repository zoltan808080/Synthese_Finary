#!/usr/bin/env python3
"""Sentinelle 24/7 et Moteur d'Alertes Telegram Intelligentes v3.6.0 (Conseil Flash IA Gemini SSOT Flash-Lite, Vigie CORE 35%, Alpha vs BTC & High-Water Mark)."""

import datetime
import logging
import os
import sqlite3
import requests
from dotenv import load_dotenv

from db_manager import (
    _connect,
    get_open_positions,
    init_db,
    update_alert_status,
    update_highest_price_seen,
    update_trade_step,
)
from prompt_loader import get_system_prompt

load_dotenv()
init_db()

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = os.getenv("TELEGRAM_ALLOWED_USER_ID")
DB_PATH = os.path.expanduser("~/Synthese_finary/crypto_trading.db")

# Table de correspondance Symbol -> ID CoinGecko
COINGECKO_MAP = {
    "kas": "kaspa",
    "hype": "hyperliquid",
    "ath": "aethir",
    "fet": "artificial-superintelligence-alliance",
    "ondo": "ondo-finance",
    "ray": "raydium",
}


_HTTP_SESSION = requests.Session()
_HTTP_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
})
_CACHED_USD_EUR_RATE = None


def get_usd_to_eur_rate():
    """Récupère le taux USD/USDC vers EUR en temps réel (mis en cache sur le cycle)."""
    global _CACHED_USD_EUR_RATE
    if _CACHED_USD_EUR_RATE is not None:
        return _CACHED_USD_EUR_RATE
    try:
        res = _HTTP_SESSION.get(
            "https://www.okx.com/api/v5/market/ticker?instId=USDC-EUR", timeout=3
        )
        if res.status_code == 200:
            data = res.json().get("data", [])
            if data:
                _CACHED_USD_EUR_RATE = float(data[0]["last"])
                return _CACHED_USD_EUR_RATE
    except Exception:
        pass

    try:
        res = _HTTP_SESSION.get(
            "https://api.kraken.com/0/public/Ticker?pair=EURUSDT", timeout=3
        )
        if res.status_code == 200:
            result = res.json().get("result", {})
            if result:
                key = list(result.keys())[0]
                price = float(result[key]["c"][0])
                if price > 0:
                    _CACHED_USD_EUR_RATE = 1.0 / price
                    return _CACHED_USD_EUR_RATE
    except Exception:
        pass

    return 0.883


def get_live_price(symbol, exchange):
    """Récupère le prix actuel du token converti en Euros."""
    symbol_upper = symbol.upper()
    symbol_lower = symbol.lower()
    exchange_upper = exchange.upper() if exchange else ""
    usd_eur_rate = get_usd_to_eur_rate()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like"
            " Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }

    # 1. Kraken
    if "KRAKEN" in exchange_upper:
        for pair in [f"{symbol_upper}EUR", f"X{symbol_upper}ZEUR"]:
            try:
                res = _HTTP_SESSION.get(
                    f"https://api.kraken.com/0/public/Ticker?pair={pair}",
                    headers=headers,
                    timeout=3,
                )
                if res.status_code == 200:
                    result = res.json().get("result", {})
                    if result:
                        key = list(result.keys())[0]
                        return float(result[key]["c"][0])
            except Exception:
                pass

        for pair in [f"{symbol_upper}USDT", f"{symbol_upper}USD"]:
            try:
                res = _HTTP_SESSION.get(
                    f"https://api.kraken.com/0/public/Ticker?pair={pair}",
                    headers=headers,
                    timeout=3,
                )
                if res.status_code == 200:
                    result = res.json().get("result", {})
                    if result:
                        key = list(result.keys())[0]
                        return float(result[key]["c"][0]) * usd_eur_rate
            except Exception:
                pass

    # 2. OKX
    if "OKX" in exchange_upper:
        try:
            res = _HTTP_SESSION.get(
                f"https://www.okx.com/api/v5/market/ticker?instId={symbol_upper}-EUR",
                headers=headers,
                timeout=3,
            )
            if res.status_code == 200:
                data = res.json().get("data", [])
                if data:
                    return float(data[0]["last"])
        except Exception:
            pass

        for inst_id in [f"{symbol_upper}-USDC", f"{symbol_upper}-USDT"]:
            try:
                res = _HTTP_SESSION.get(
                    f"https://www.okx.com/api/v5/market/ticker?instId={inst_id}",
                    headers=headers,
                    timeout=3,
                )
                if res.status_code == 200:
                    data = res.json().get("data", [])
                    if data:
                        return float(data[0]["last"]) * usd_eur_rate
            except Exception:
                pass

    # 3. Fallback CoinGecko (avec mapping ID)
    cg_ids = [COINGECKO_MAP.get(symbol_lower, symbol_lower), symbol_lower]
    for cg_id in dict.fromkeys(cg_ids):
        try:
            url = f"https://api.coingecko.com/api/v3/simple/price?ids={cg_id}&vs_currencies=eur"
            res = _HTTP_SESSION.get(url, headers=headers, timeout=4)
            if res.status_code == 200:
                data = res.json()
                if cg_id in data and "eur" in data[cg_id]:
                    return float(data[cg_id]["eur"])
        except Exception:
            pass

    return None


def get_flash_ai_advice(
    symbol,
    exchange,
    price_entry,
    current_price,
    pnl_pct,
    alpha_vs_btc_pct,
    event_type,
    sl_price=0.0,
    hours_open=None,
    step="ENTRY",
):
    """Sollicite Gemini en mode Flash rapide avec contexte complet du trade."""
    system_prompt = get_system_prompt("flash_advice")
    age_str = f"{hours_open:.1f} heures ({hours_open/24:.1f} jours)" if hours_open is not None else "Inconnue"

    user_payload = f"""SITUATION DE L'ALERTE :
- Actif : {symbol} ({exchange}) | Étape : {step}
- Ancienneté de la position : {age_str}
- Prix d'entrée : {price_entry:.4f} € | Prix actuel : {current_price:.4f} €
- PnL latent : {pnl_pct:+.2f}% | Alpha vs BTC : {alpha_vs_btc_pct:+.2f}%
- Stop-Loss actif : {sl_price:.4f} €
- Événement déclencheur : {event_type}"""

    try:
        from gemini_manager import call_gemini_with_fallback
        response_text, used_model = call_gemini_with_fallback(
            prompt_text=user_payload,
            system_instruction=system_prompt,
            json_mode=False,
            custom_timeout=20,
        )
        logging.info(
            f"⚡ Conseil flash généré avec succès via le modèle léger [{used_model}]"
        )
        return response_text.strip()
    except Exception as e:
        logging.warning(
            f"⚠️ Erreur lors de la génération du conseil flash IA : {e}"
        )
        return "Consulter le dashboard Streamlit pour arbitrer la position."


def send_alert_telegram(text, rec_id=None):
    """Envoie une alerte Telegram urgente (avec bouton de clôture BDD optionnel)."""
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": ALLOWED_USER_ID,
        "text": text,
        "parse_mode": "Markdown",
    }

    if rec_id is not None:
        inline_keyboard = [[{
            "text": "🔒 Clôturer la position en BDD",
            "callback_data": f"trade_close_{rec_id}",
        }]]
        payload["reply_markup"] = {"inline_keyboard": inline_keyboard}

    try:
        res = _HTTP_SESSION.post(url, json=payload, timeout=10)
        if res.status_code != 200:
            payload_plain = {
                "chat_id": ALLOWED_USER_ID,
                "text": text,
            }
            if rec_id is not None:
                payload_plain["reply_markup"] = {"inline_keyboard": inline_keyboard}
            _HTTP_SESSION.post(url, json=payload_plain, timeout=10)
    except Exception as e:
        logging.error(f"❌ Erreur envoi alerte Telegram : {e}")


# ==========================================
# GESTION DES ALERTES CONCENTRATION CORE (v3.6.0)
# ==========================================

def init_core_alerts_db():
    """Initialise la table locale de suivi anti-spam des alertes CORE."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS core_concentration_alerts (
                symbol TEXT PRIMARY KEY,
                level TEXT,
                last_alerted TIMESTAMP
            )
        """)
        conn.commit()
    finally:
        conn.close()


def should_send_core_alert(symbol: str, level: str) -> bool:
    """Détermine si l'alerte de concentration doit être émise (Anti-spam 24h & escalade)."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT level, last_alerted FROM core_concentration_alerts WHERE symbol = ?",
            (symbol.upper(),),
        )
        row = cursor.fetchone()
    finally:
        conn.close()

    if not row:
        return True

    last_level, last_alerted = row[0], row[1]

    # Escalade immédiate (ex: passage de 30% à 35%+)
    if last_level == "APPROACHING_CAP" and level == "CAP_EXCEEDED":
        return True

    # Si même niveau, on n'alerte qu'une fois toutes les 24h
    try:
        last_dt = datetime.datetime.fromisoformat(str(last_alerted))
        if (datetime.datetime.now() - last_dt).total_seconds() > 86400:
            return True
    except Exception:
        return True

    return False


def record_core_alert(symbol: str, level: str):
    """Enregistre le niveau et l'horodatage de l'alerte CORE émise."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO core_concentration_alerts (symbol, level, last_alerted)
            VALUES (?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET level = excluded.level, last_alerted = excluded.last_alerted
        """,
            (symbol.upper(), level, datetime.datetime.now().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def reset_core_alert_if_needed(symbol: str):
    """Réinitialise l'alerte uniquement si une alerte existait pour cet actif."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM core_concentration_alerts WHERE symbol = ?",
            (symbol.upper(),),
        )
        if cursor.fetchone():
            cursor.execute(
                "DELETE FROM core_concentration_alerts WHERE symbol = ?",
                (symbol.upper(),),
            )
            conn.commit()
    finally:
        conn.close()


def monitor_core_concentration():
    """Vigie 35% Max Intra-CORE : Alerte si un actif dépasse 35% ou approche le cap (>30%) [v3.6.0]."""
    logging.info("⚖️ Vérification de la concentration intra-CORE (Cap 35% Max)...")
    init_core_alerts_db()
    try:
        from exchange_connectors import get_all_exchange_crypto_balances
        balances = get_all_exchange_crypto_balances()
    except Exception as e:
        logging.warning(f"⚠️ Impossible de récupérer les balances pour la vigie CORE : {e}")
        return

    open_trades = get_open_positions()
    speculative_symbols = {
        str(t[1]).upper().replace("USDT", "").replace("EUR", "").strip()
        for t in open_trades
        if len(t) > 1 and t[1]
    }

    dict_core = {}
    val_core = 0.0

    for asset, info in balances.items():
        asset_u = str(asset).upper().strip()
        if asset_u in ["EUR", "USD", "USDT", "USDC", "DAI", "FDUSD", "USDE"]:
            continue
        if asset_u in ["BTC", "ETH"]:
            continue
        if asset_u in speculative_symbols:
            continue

        amt = float(info.get("amount", 0.0)) if isinstance(info, dict) else float(info)
        exch = info.get("exchange", "") if isinstance(info, dict) else ""
        lp = get_live_price(asset_u, exch) or 0.0
        asset_val = amt * lp

        if asset_val >= 5.0:
            dict_core[asset_u] = dict_core.get(asset_u, 0.0) + asset_val
            val_core += asset_val

    if val_core <= 0:
        return

    plafond_35_eur = val_core * 0.35

    for asset, val_eur in dict_core.items():
        intra_pct = (val_eur / val_core) * 100.0

        if intra_pct >= 35.0:
            level = "CAP_EXCEEDED"
            if should_send_core_alert(asset, level):
                delta_eur = val_eur - plafond_35_eur
                msg = (
                    "🚨 *ALERTE CONCENTRATION CORE : PLAFOND DÉPASSÉ (35% MAX)*\n\n"
                    f"L'actif *{asset}* dépasse la limite doctrinale au sein de la poche CORE !\n"
                    f"• Valeur actuelle : *{val_eur:,.2f} €* (CORE Total : {val_core:,.2f} €)\n"
                    f"• Poids dans la poche : *{intra_pct:.1f}%* (Plafond strict : 35.0%)\n"
                    f"• Seuil max toléré : {plafond_35_eur:,.2f} €\n"
                    f"• ✂️ *Écrêtage requis* : **{delta_eur:,.2f} €** à réallouer vers BTC/Cash.\n\n"
                    f"💡 _Consultez le Cockpit Streamlit pour enregistrer un ordre d'arbitrage._"
                )
                send_alert_telegram(msg)
                record_core_alert(asset, level)
                logging.warning(
                    f"🚨 Alerte Telegram envoyée : {asset} dépasse le plafond CORE ({intra_pct:.1f}%)"
                )

        elif intra_pct >= 30.0:
            level = "APPROACHING_CAP"
            if should_send_core_alert(asset, level):
                marge_eur = plafond_35_eur - val_eur
                msg = (
                    "⚠️ *VIGIE CONCENTRATION CORE : SEUIL 30% ATTEINT*\n\n"
                    f"L'actif *{asset}* s'approche du plafond maximal de 35% de la poche CORE.\n"
                    f"• Valeur actuelle : *{val_eur:,.2f} €* (CORE Total : {val_core:,.2f} €)\n"
                    f"• Poids dans la poche : *{intra_pct:.1f}%* (Zone de surveillance : 30-35%)\n"
                    f"• Marge avant plafond : *{marge_eur:,.2f} €*\n\n"
                    f"ℹ️ _Prévoyez des prises de profits ou un ordre d'écrêtage défensif vers BTC._"
                )
                send_alert_telegram(msg)
                record_core_alert(asset, level)
                logging.info(
                    f"⚠️ Alerte Telegram envoyée : {asset} approche du plafond CORE ({intra_pct:.1f}%)"
                )
        else:
            reset_core_alert_if_needed(asset)


def monitor_positions():
    """Surveillance 24/7 v3.6.0 : Positions spéculatives (TP1, TP2, SL, Alpha vs BTC, Time-Stop 21j) & Vigie CORE 35%."""
    logging.info("🔍 Surveillance 24/7 des positions ouvertes (v3.6.0 SSOT)...")
    open_trades = get_open_positions()

    btc_live_price = (
        get_live_price("BTC", "KRAKEN") or get_live_price("BTC", "OKX") or 1.0
    )
    now = datetime.datetime.now()

    if open_trades:
        for trade in open_trades:
            # Dépaquetage sécurisé des 14 champs (v3.5+)
            rec_id = trade[0]
            symbol = trade[1]
            exchange = trade[2]
            price_entry = float(trade[3]) if trade[3] is not None else 0.0
            amount_eur = float(trade[4]) if trade[4] is not None else 0.0
            tp1_price = float(trade[5]) if trade[5] is not None else 0.0
            tp2_price = float(trade[6]) if trade[6] is not None else 0.0
            sl_price = float(trade[7]) if trade[7] is not None else 0.0
            sl_type = trade[8] if trade[8] else "invalidation"
            step = trade[9] if trade[9] else "ENTRY"
            taken_at = trade[10]
            alert_status = trade[11] if trade[11] else "NONE"
            btc_entry = (
                float(trade[12])
                if (len(trade) > 12 and trade[12] and float(trade[12]) > 0)
                else btc_live_price
            )

            current_price = get_live_price(symbol, exchange)
            if not current_price or price_entry <= 0:
                logging.warning(
                    f"⚠️ Impossible d'obtenir le cours en direct pour {symbol}"
                    f" ({exchange})"
                )
                continue

            highest_seen = float(trade[13]) if (len(trade) > 13 and trade[13] is not None) else 0.0
            new_hwm = max(highest_seen, current_price)
            if current_price > highest_seen:
                update_highest_price_seen(rec_id, current_price)

            trade_date = None
            hours_open = None
            if taken_at:
                try:
                    trade_date = datetime.datetime.fromisoformat(str(taken_at))
                except Exception:
                    try:
                        trade_date = datetime.datetime.strptime(str(taken_at), "%Y-%m-%d %H:%M:%S")
                    except Exception:
                        pass
            if trade_date:
                hours_open = max(0.0, (now - trade_date).total_seconds() / 3600.0)

            pnl_pct = ((current_price - price_entry) / price_entry) * 100.0
            btc_pnl_pct = (
                ((btc_live_price - btc_entry) / btc_entry) * 100.0
                if btc_entry > 0
                else 0.0
            )
            alpha_vs_btc_pct = pnl_pct - btc_pnl_pct

            logging.info(
                f"📈 {symbol} ({exchange}) : Entrée = {price_entry:.4f} € | Actuel ="
                f" {current_price:.4f} € | PnL = {pnl_pct:+.2f}% | Alpha vs BTC ="
                f" {alpha_vs_btc_pct:+.2f}% | Étape = {step}"
            )

            # 1. Take-Profit 1 (+100% / x2) -> Free Ride
            if step == "ENTRY" and tp1_price > 0 and current_price >= tp1_price:
                ai_advice = get_flash_ai_advice(
                    symbol,
                    exchange,
                    price_entry,
                    current_price,
                    pnl_pct,
                    alpha_vs_btc_pct,
                    "ATTEINTE DE TP1 (+22% Swing)",
                    sl_price,
                    hours_open=hours_open,
                    step=step,
                )
                msg = (
                    "🚀 *🎯 ALERTE SWING : TP1 ATTEINT !*\n\n"
                    f"Le token *{symbol}* ({exchange}) a atteint son premier objectif Swing (+22 %) !\n"
                    f"• Prix d'entrée : {price_entry:.4f} €\n"
                    f"• Prix actuel : *{current_price:.4f} €* ({pnl_pct:+.2f}%)\n"
                    f"• Alpha vs BTC : {alpha_vs_btc_pct:+.2f}%\n"
                    f"• Objectif TP1 (Swing) : {tp1_price:.4f} €\n\n"
                    f"🤖 *CONSEIL TACTIQUE IA* :\n{ai_advice}"
                )
                send_alert_telegram(msg, rec_id)
                update_trade_step(rec_id, "TP1_DONE")
                logging.info(f"✅ Alerte TP1 envoyée pour {symbol}")

            # 2. Take-Profit 2 (+300% / x4) -> Verrouillage gains
            elif step == "TP1_DONE" and tp2_price > 0 and current_price >= tp2_price:
                ai_advice = get_flash_ai_advice(
                    symbol,
                    exchange,
                    price_entry,
                    current_price,
                    pnl_pct,
                    alpha_vs_btc_pct,
                    "ATTEINTE DE TP2 (+50% Extension)",
                    sl_price,
                    hours_open=hours_open,
                    step=step,
                )
                msg = (
                    "🎯 *🚀 ALERTE SWING : TP2 ATTEINT !*\n\n"
                    f"Le token *{symbol}* ({exchange}) a atteint son objectif TP2 (+50 %) !\n"
                    f"• Prix d'entrée : {price_entry:.4f} €\n"
                    f"• Prix actuel : *{current_price:.4f} €* ({pnl_pct:+.2f}%)\n"
                    f"• Alpha vs BTC : {alpha_vs_btc_pct:+.2f}%\n"
                    f"• Objectif TP2 (Extension) : {tp2_price:.4f} €\n\n"
                    f"🤖 *CONSEIL TACTIQUE IA* :\n{ai_advice}"
                )
                send_alert_telegram(msg, rec_id)
                update_trade_step(rec_id, "TP2_DONE")
                logging.info(f"✅ Alerte TP2 envoyée pour {symbol}")

            # 3. Stop-Loss / Invalidation
            elif (
                sl_price > 0
                and current_price <= sl_price
                and alert_status != "SL_ALERTED"
            ):
                ai_advice = get_flash_ai_advice(
                    symbol,
                    exchange,
                    price_entry,
                    current_price,
                    pnl_pct,
                    alpha_vs_btc_pct,
                    "RUPTURE STOP-LOSS",
                    sl_price,
                    hours_open=hours_open,
                    step=step,
                )
                pnl_eur_est = amount_eur * (pnl_pct / 100.0)
                usd_rate = get_usd_to_eur_rate() or 0.89
                okx_usd = f" (~{current_price / usd_rate:.4f} $)" if "OKX" in str(exchange).upper() else ""
                sl_usd = f" (~{sl_price / usd_rate:.4f} $)" if "OKX" in str(exchange).upper() else ""
                msg = (
                    "🛑 *ALERTE STOP-LOSS / INVALIDATION (SSOT v4.3.0)*\n\n"
                    f"Le token *{symbol}* ({exchange}) a franchi son niveau"
                    f" d'invalidation ({sl_type}) !\n"
                    f"• Prix d'entrée : {price_entry:.4f} €\n"
                    f"• Prix actuel : *{current_price:.4f} €*{okx_usd} ({pnl_pct:+.2f}% | {pnl_eur_est:+.2f} €)\n"
                    f"• Alpha vs BTC : {alpha_vs_btc_pct:+.2f}%\n"
                    f"• Seuil Invalidation : {sl_price:.4f} €{sl_usd}\n\n"
                    f"🤖 *CONSEIL TACTIQUE IA* :\n{ai_advice}"
                )
                send_alert_telegram(msg, rec_id)
                update_alert_status(rec_id, "SL_ALERTED")
                logging.info(f"🚨 Alerte SL envoyée pour {symbol}")

            # 4. Protection High-Water Mark en phase Free Ride (v4.3.1 Swing : pic >= +25% puis repli >= 12%)
            elif (
                step == "TP1_DONE"
                and new_hwm >= (price_entry * 1.25)
                and current_price <= (new_hwm * 0.88)
                and alert_status not in ["HWM_DRAWDOWN_ALERTED", "SL_ALERTED"]
            ):
                dd_from_peak = ((current_price - new_hwm) / new_hwm) * 100.0
                ai_advice = get_flash_ai_advice(
                    symbol, exchange, price_entry, current_price, pnl_pct, alpha_vs_btc_pct,
                    f"REPLI DE {dd_from_peak:.1f}% DEPUIS LE SOMMET FREE RIDE ({new_hwm:.4f} €)",
                    sl_price, hours_open=hours_open, step=step,
                )
                msg = (
                    "📉 *VIGIE SWING FREE RIDE : REPLI DEPUIS SOMMET (HWM)*\n\n"
                    f"Le reliquat Free Ride *{symbol}* ({exchange}) rend du terrain depuis son plus haut :\n"
                    f"• Sommet atteint : {new_hwm:.4f} € | Actuel : *{current_price:.4f} €* ({dd_from_peak:+.1f}%)\n"
                    f"• PnL global vs entrée : *{pnl_pct:+.2f}%*\n\n"
                    f"🤖 *CONSEIL TACTIQUE IA* :\n{ai_advice}"
                )
                send_alert_telegram(msg, rec_id)
                update_alert_status(rec_id, "HWM_DRAWDOWN_ALERTED")
                logging.info(f"📉 Alerte HWM Drawdown envoyée pour {symbol}")

            # 4b. Discipline Time-Stop Swing 1-30j (v4.3.1 : >= 21 jours en ENTRY sans TP1)
            elif (
                step == "ENTRY"
                and hours_open is not None
                and hours_open >= (21 * 24.0)
                and alert_status not in ["TIMESTOP_ALERTED", "SL_ALERTED"]
            ):
                days_open_int = int(hours_open // 24)
                ai_advice = get_flash_ai_advice(
                    symbol, exchange, price_entry, current_price, pnl_pct, alpha_vs_btc_pct,
                    f"TIME-STOP SWING ATTEINT ({days_open_int} JOURS EN ENTRY SANS TP1)",
                    sl_price, hours_open=hours_open, step=step,
                )
                msg = (
                    f"⏳ *ALERTE TIME-STOP SWING ({days_open_int} JOURS — SSOT v4.3.1)*\n\n"
                    f"La position *{symbol}* ({exchange}) est ouverte depuis *{days_open_int} jours* sans avoir atteint TP1 :\n"
                    f"• Entrée : {price_entry:.4f} € | Actuel : *{current_price:.4f} €* ({pnl_pct:+.2f}%)\n"
                    f"• Alpha vs BTC : {alpha_vs_btc_pct:+.2f}%\n\n"
                    f"🤖 *CONSEIL TACTIQUE IA* :\n{ai_advice}"
                )
                send_alert_telegram(msg, rec_id)
                update_alert_status(rec_id, "TIMESTOP_ALERTED")
                logging.info(f"⏳ Alerte Time-Stop ({days_open_int}j) envoyée pour {symbol}")

            # 5. Alerte Décrochage d'Alpha vs BTC (après grâce de 24h et seuil <= -12.0%)
            elif (
                (hours_open is None or hours_open >= 24.0)
                and alpha_vs_btc_pct <= -12.0
                and alert_status not in ["ALPHA_ALERTED", "SL_ALERTED"]
            ):
                ai_advice = get_flash_ai_advice(
                    symbol, exchange, price_entry, current_price, pnl_pct, alpha_vs_btc_pct,
                    "DÉCROCHAGE D'ALPHA VS BTC (<= -12%)",
                    sl_price, hours_open=hours_open, step=step,
                )
                msg = (
                    "⚠️ *ALERTE DÉCROCHAGE D'ALPHA VS BTC*\n\n"
                    f"Le token *{symbol}* ({exchange}) accuse un coût d'opportunité sévère face au Bitcoin :\n"
                    f"• Alpha vs BTC : *{alpha_vs_btc_pct:+.2f}%* (Seuil : -12.0% après 24h)\n"
                    f"• Prix d'entrée : {price_entry:.4f} € | Actuel : *{current_price:.4f} €* ({pnl_pct:+.2f}%)\n"
                    f"• Stop-Loss Actuel : {sl_price:.4f} €\n\n"
                    f"🤖 *CONSEIL TACTIQUE IA* :\n{ai_advice}"
                )
                send_alert_telegram(msg, rec_id)
                update_alert_status(rec_id, "ALPHA_ALERTED")
                logging.info(f"⚠️ Alerte Décrochage Alpha envoyée pour {symbol}")

            # 6. Time-Stop Automatique (Stagnation >= 21 jours entre -5% et +5%)
            elif trade_date and alert_status not in ["TIMESTOP_ALERTED", "SL_ALERTED"]:
                if True:
                    days_open = (now - trade_date).days
                    if days_open >= 21 and abs(pnl_pct) <= 5.0:
                        ai_advice = get_flash_ai_advice(
                            symbol, exchange, price_entry, current_price, pnl_pct, alpha_vs_btc_pct,
                            "TIME-STOP 21 JOURS",
                            sl_price, hours_open=hours_open, step=step,
                        )
                        msg = (
                            "⏱️ *ALERTE TIME-STOP (21 JOURS)*\n\n"
                            f"Le token *{symbol}* ({exchange}) stagne depuis"
                            f" **{days_open} jours**.\n"
                            f"• Prix d'entrée : {price_entry:.4f} €\n"
                            f"• Prix actuel : *{current_price:.4f} €*"
                            f" ({pnl_pct:+.2f}%)\n"
                            f"• Alpha vs BTC : {alpha_vs_btc_pct:+.2f}%\n\n"
                            f"🤖 *CONSEIL TACTIQUE IA* :\n{ai_advice}"
                        )
                        send_alert_telegram(msg, rec_id)
                        update_alert_status(rec_id, "TIMESTOP_ALERTED")
                        logging.info(f"⏱️ Alerte Time-Stop envoyée pour {symbol}")
    else:
        logging.info("Aucune position spéculative ouverte à surveiller.")

    # Surveillance de la concentration de la poche CORE (v3.6.0)
    monitor_core_concentration()


if __name__ == "__main__":
    monitor_positions()