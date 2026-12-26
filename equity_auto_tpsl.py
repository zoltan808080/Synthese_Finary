#!/usr/bin/env python3
"""
Moteur d'Auto-Ajustement TP/SL Actions par IA (equity_auto_tpsl.py).
- Recalibre automatiquement les paliers TP1 et Stop-Loss des positions marquées auto_tp_sl = 1
- Respecte l'étape du trade (ENTRY vs TP1_DONE Free Ride) et la règle du Ratchet
"""

import json
from datetime import datetime
import re
import logging
from equity_db_manager import (
    init_equity_db,
    get_open_speculative_equities,
    update_equity_levels,
)
from equity_market_engine import (
    fetch_bulk_equity_metrics,
    get_equity_macro_compass,
)
from gemini_manager import call_gemini_with_fallback

try:
    from prompt_loader import get_system_prompt
except ImportError:
    def get_system_prompt(name):
        return ""

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")


def run_equity_auto_tpsl_cycle(manual_trigger=False):
    init_equity_db()
    positions = get_open_speculative_equities()
    auto_positions = [p for p in positions if int(p[12] or 0) == 1]

    logs = []
    updated_count = 0

    if not auto_positions:
        logs.append("ℹ️ Aucune action spéculative en mode 'Auto IA'.")
        return {"updated_count": 0, "logs": logs}

    tickers = [p[2] for p in auto_positions if p[2]]
    metrics_map = fetch_bulk_equity_metrics(tickers, include_intraday=False)
    compass = get_equity_macro_compass()

    payload = []
    for row in auto_positions:
        t_id, sym, ytick, acc, isin, entry_p, qty, amt_eur, tp1, tp2, sl, step, auto_flag, cw8_e, hwm, taken_at = row
        m = metrics_map.get(ytick, {})
        if m.get("fx_error") or (ytick and m.get("currency") and m.get("currency") != "EUR"):
            logs.append(f"⚠️ **{sym}** (`{ytick}`) ignoré : conversion FX EUR indisponible.")
            continue
        live_p = m.get("price", 0.0) or entry_p
        pnl_pct = ((live_p - entry_p) / entry_p * 100.0) if entry_p > 0 else 0.0
        days_open = 0
        if taken_at:
            try:
                _dt_eq = datetime.fromisoformat(str(taken_at).replace("Z", "+00:00"))
                days_open = max(0, (datetime.now(_dt_eq.tzinfo) - _dt_eq).days)
            except Exception:
                days_open = 0
        payload.append({
            "days_open": days_open,
            "id": t_id,
            "symbol": sym,
            "ticker": ytick,
            "step": step or "ENTRY",
            "pru_eur": round(entry_p, 4),
            "live_price_eur": round(live_p, 4),
            "high_water_mark_eur": round(max(float(hwm or 0.0), live_p), 4),
            "pnl_pct": round(pnl_pct, 2),
            "current_tp1": round(tp1, 4),
            "current_tp2": round(tp2, 4),
            "current_sl": round(sl, 4),
            "rsi_1d": m.get("rsi_1d", 50.0),
            "dist_sma200_pct": m.get("dist_sma200_pct", 0.0),
        })

    sys_inst = get_system_prompt("equity_auto_tpsl") or (
        "Tu es un Risk Manager Actions Swing 1-30j. Recalibre TP1 (+15% a +25%) et SL (-8% a -12%) pour chaque position. "
        "RÈGLE RATCHET : new_sl >= current_sl. Si step == 'TP1_DONE', ne modifie pas TP1 et ajuste uniquement le trailing SL (minimum PRU). "
        "Réponds UNIQUEMENT en JSON valide : {\"adjustments\": [{\"id\": 1, \"new_tp1\": 10.5, \"new_sl\": 8.2, \"reason\": \"...\"}]}"
    )

    prompt = (
        f"CONTEXTE MACRO BOURSE : Régime={compass['regime']}, VIX={compass['vix']}, CW8 vs SMA200={compass['cw8_dist_sma200_pct']}%\n"
        f"POSITIONS À RECALIBRER :\n{json.dumps(payload, separators=(',', ':'), ensure_ascii=False)}"
    )

    try:
        raw_resp, used_model = call_gemini_with_fallback(prompt_text=prompt, system_instruction=sys_inst)
        match = re.search(r"\{[\s\S]*\}", raw_resp)
        if not match:
            logs.append("⚠️ Réponse IA non structurée en JSON.")
            return {"updated_count": 0, "logs": logs}

        data = json.loads(match.group(0))
        adjustments = data.get("adjustments", [])
        pos_by_id = {p[0]: p for p in auto_positions}
        pos_by_id_meta = {item["id"]: item for item in payload}

        for adj in adjustments:
            pid = int(adj.get("id", 0))
            if pid not in pos_by_id:
                continue
            orig = pos_by_id[pid]
            entry_p = float(orig[5] or 0.0)
            orig_tp1 = float(orig[8] or 0.0)
            orig_tp2 = float(orig[9] or 0.0)
            orig_sl = float(orig[10] or 0.0)
            step_curr = str(orig[11] or "ENTRY")
            sym = orig[1]

            proposed_tp1 = float(adj.get("new_tp1", orig_tp1))
            proposed_sl = float(adj.get("new_sl", orig_sl))
            reason = adj.get("reason", "Ajustement technique IA")

            meta_curr = pos_by_id_meta.get(pid, {})
            live_p_curr = float(meta_curr.get("live_price_eur", 0.0))
            hwm_curr = float(meta_curr.get("high_water_mark_eur", live_p_curr))

            if step_curr in ("TP1_DONE", "TP2_DONE"):
                # En Free Ride : conserver TP1 tel quel et laisser respirer le SL à -12% sous le HWM (jamais sous PRU)
                final_tp1 = orig_tp1
                max_safe_sl = round(live_p_curr * 0.90, 4) if live_p_curr > 0 else proposed_sl
                trailing_sl = round(hwm_curr * 0.88, 4)
                candidate_sl = min(max(orig_sl, proposed_sl, trailing_sl), max_safe_sl)
                final_sl = max(orig_sl, round(entry_p, 4), candidate_sl)
            else:
                tp_breached = (orig_tp1 > 0 and live_p_curr >= orig_tp1 * 0.99)
                if tp_breached:
                    # TP1 atteint en attente d'exécution : sécuriser le Break-Even (+1%) en gardant 10% de marge sous le live
                    final_tp1 = orig_tp1
                    be_lock = round(entry_p * 1.01, 4) if entry_p > 0 else orig_sl
                    max_safe_sl = round(live_p_curr * 0.90, 4) if live_p_curr > 0 else proposed_sl
                    final_sl = max(orig_sl, min(max(proposed_sl, be_lock), max_safe_sl))
                else:
                    max_safe_sl = round(live_p_curr * 0.92, 4) if live_p_curr > 0 else proposed_sl
                    final_sl = max(orig_sl, min(proposed_sl, max_safe_sl))
                    final_tp1 = proposed_tp1 if proposed_tp1 > 0 else orig_tp1

            if abs(final_sl - orig_sl) > 0.01 or abs(final_tp1 - orig_tp1) > 0.01:
                update_equity_levels(pid, final_tp1, orig_tp2, final_sl)
                updated_count += 1
                logs.append(f"✅ **{sym}** (ID {pid}) : SL {orig_sl:.2f}€ → **{final_sl:.2f}€** | TP1 {orig_tp1:.2f}€ → **{final_tp1:.2f}€** (*{reason}*)")

        if updated_count == 0:
            logs.append(f"🟢 Paliers déjà optimaux selon `{used_model}`.")
    except Exception as e:
        logs.append(f"❌ Erreur cycle Auto TP/SL : {e}")

    return {"updated_count": updated_count, "logs": logs}


if __name__ == "__main__":
    res = run_equity_auto_tpsl_cycle(manual_trigger=True)
    for l in res["logs"]:
        print(l)
