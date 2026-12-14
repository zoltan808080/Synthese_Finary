#!/usr/bin/env python3
"""
Moteur de Découverte Dynamique des Marchés Actions & ETF (equity_discovery_engine.py v2.1).
- Alimente dynamiquement le vivier Spéculatif depuis le SBF 120 (Euronext Paris) et le Nasdaq-100 (US)
- Cache disque hebdomadaire (config/equity_universe.json, TTL 7 jours) + fallback sécurisé
- Sépare strictement le Vivier Spéculatif ('Actions Chocs') et le Vivier CORE (ETF & Blue Chips MT/LT)
- Purge les tickers déjà présents dans asset_classification ET speculative_equities (anti-doublon SSOT).
"""

import hashlib
import io
import json
import os
import re
import time
from datetime import datetime
import pandas as pd
import requests

from equity_db_manager import get_all_classifications, get_open_speculative_equities
from equity_market_engine import fetch_bulk_equity_metrics

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_UNIVERSE_CACHE_FILE = os.path.join(_BASE_DIR, "config", "equity_universe.json")
UNIVERSE_TTL_SEC = 7 * 86400  # Rafraîchissement de la composition SBF 120 / Nasdaq-100 tous les 7 jours

FALLBACK_SPECULATIVE_UNIVERSE = {
    "SOI.PA": "Soitec (SBF 120)",
    "STMPA.PA": "STMicroelectronics (SBF 120)",
    "CAP.PA": "Capgemini (SBF 120)",
    "WLN.PA": "Worldline (SBF 120)",
    "OVH.PA": "OVHcloud (SBF 120)",
    "BVI.PA": "Bureau Veritas (SBF 120)",
    "HO.PA": "Thales (SBF 120)",
    "AM.PA": "Dassault Aviation (SBF 120)",
    "RNO.PA": "Renault Group (SBF 120)",
    "FR.PA": "Valeo (SBF 120)",
    "ALO.PA": "Alstom (SBF 120)",
    "VK.PA": "Vallourec (SBF 120)",
    "ERF.PA": "Eurofins Scientific (SBF 120)",
    "UBI.PA": "Ubisoft (SBF 120)",
    "ATE.PA": "Alten (SBF 120)",
    "AF.PA": "Air France-KLM (SBF 120)",
    "PLTR": "Palantir Technologies (Nasdaq-100)",
    "CRWD": "CrowdStrike (Nasdaq-100)",
    "PANW": "Palo Alto Networks (Nasdaq-100)",
    "ARM": "Arm Holdings (Nasdaq-100)",
    "SMCI": "Super Micro Computer (Nasdaq-100)",
    "TSLA": "Tesla Inc (Nasdaq-100)",
    "UBER": "Uber Technologies (US)",
    "NFLX": "Netflix Inc (Nasdaq-100)",
}

CORE_ETF_UNIVERSE = {
    "WPEA.PA": "iShares MSCI World Swap (PEA)",
    "ESE.PA": "BNP Paribas Easy S&P 500 (PEA)",
    "PUST.PA": "Amundi Nasdaq-100 UCITS ETF (PEA)",
    "MEUD.PA": "Amundi Stoxx Europe 600 (PEA)",
    "PAEEM.PA": "Amundi MSCI Emerging Markets (PEA)",
    "LQQ.PA": "Amundi Nasdaq-100 Daily 2x (Tactique)",
    "AI.PA": "Air Liquide (Blue Chip Croissance LT)",
    "MC.PA": "LVMH (Blue Chip Luxe LT)",
    "SU.PA": "Schneider Electric (Électrification LT)",
    "SAF.PA": "Safran (Aéronautique/Défense LT)",
    "ASML.AS": "ASML Holding (Monopole Lithographie)",
    "MSFT": "Microsoft Corp (Cloud & IA CORE)",
}

_CACHE = {"ts": 0.0, "data": None}
CACHE_TTL_SEC = 900  # 15 minutes


def _fetch_sbf120_and_nasdaq100() -> dict:
    """Récupère les composants SBF 120 et Nasdaq-100 via Wikipedia et normalise les tickers Yahoo."""
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) EquityDiscoveryBot/2.1"}
    universe = {}

    # 1. SBF 120 (Euronext Paris)
    try:
        resp_fr = requests.get("https://en.wikipedia.org/wiki/SBF_120", headers=headers, timeout=12)
        resp_fr.raise_for_status()
        tables_fr = pd.read_html(io.StringIO(resp_fr.text))
        for df in tables_fr:
            cols = [str(c).strip().lower() for c in df.columns]
            t_col = next((c for c in df.columns if str(c).strip().lower() in ("ticker", "symbol", "code", "mnémo")), None)
            n_col = next((c for c in df.columns if str(c).strip().lower() in ("company", "name", "entreprise", "société")), None)
            if t_col is not None and len(df) >= 80:
                for _, row in df.iterrows():
                    raw_t = str(row[t_col]).strip().upper()
                    raw_t = re.sub(r"\s+", "", raw_t)
                    if not raw_t or raw_t == "NAN" or len(raw_t) > 12:
                        continue
                    yticker = raw_t if "." in raw_t else f"{raw_t}.PA"
                    comp_name = str(row[n_col]).strip() if n_col is not None else yticker
                    universe[yticker] = f"{comp_name} (SBF 120)"
                break
    except Exception as e:
        print(f"⚠️ Fallback SBF 120 ({e})")

    # 2. Nasdaq-100 (US)
    try:
        resp_us = requests.get("https://en.wikipedia.org/wiki/Nasdaq-100", headers=headers, timeout=12)
        resp_us.raise_for_status()
        tables_us = pd.read_html(io.StringIO(resp_us.text))
        for df in tables_us:
            t_col = next((c for c in df.columns if str(c).strip().lower() in ("ticker", "symbol")), None)
            n_col = next((c for c in df.columns if str(c).strip().lower() in ("company", "security", "name")), None)
            if t_col is not None and len(df) >= 80:
                for _, row in df.iterrows():
                    raw_t = str(row[t_col]).strip().upper().replace(".", "-")
                    if not raw_t or raw_t == "NAN" or len(raw_t) > 8:
                        continue
                    comp_name = str(row[n_col]).strip() if n_col is not None else raw_t
                    universe[raw_t] = f"{comp_name} (Nasdaq-100)"
                break
    except Exception as e:
        print(f"⚠️ Fallback Nasdaq-100 ({e})")

    # Fusion avec le socle de secours pour garantir une couverture minimale
    if len(universe) < 100:
        merged = dict(FALLBACK_SPECULATIVE_UNIVERSE)
        merged.update(universe)
        return merged
    return universe


def load_speculative_universe(force_refresh_index: bool = False) -> dict:
    """Charge l'univers SBF 120 + Nasdaq-100 depuis le cache disque (TTL 7j) ou le régénère."""
    now = time.time()
    if not force_refresh_index and os.path.exists(_UNIVERSE_CACHE_FILE):
        try:
            with open(_UNIVERSE_CACHE_FILE, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if (now - float(payload.get("ts", 0))) < UNIVERSE_TTL_SEC and len(payload.get("tickers", {})) >= 50:
                return payload["tickers"]
        except Exception:
            pass

    tickers_map = _fetch_sbf120_and_nasdaq100()
    try:
        os.makedirs(os.path.dirname(_UNIVERSE_CACHE_FILE), exist_ok=True)
        with open(_UNIVERSE_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "ts": now,
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "count": len(tickers_map),
                    "tickers": tickers_map,
                },
                f,
                indent=2,
                ensure_ascii=False,
            )
    except Exception:
        pass
    return tickers_map


def _get_all_owned_tickers() -> set:
    owned = {c["yahoo_ticker"].strip().upper() for c in get_all_classifications() if c.get("yahoo_ticker")}
    try:
        for row in get_open_speculative_equities():
            if len(row) > 2 and row[2]:
                owned.add(str(row[2]).strip().upper())
    except Exception:
        pass
    return owned


def _select_rotating_batch(pool: dict, max_per_region: int = 30) -> dict:
    """Sélectionne un lot équilibré (30 EU + 30 US) par rotation horaire pour protéger les quotas Yahoo."""
    eu_keys = sorted([t for t in pool if t.endswith((".PA", ".AS", ".DE", ".MI", ".MC", ".BR"))])
    us_keys = sorted([t for t in pool if t not in eu_keys])

    # Fenêtre glissante basée sur l'heure courante pour balayer tout le SBF 120 et Nasdaq-100 sur la journée
    slot = int(time.time() // 3600)

    def _slice_ring(keys, k):
        if len(keys) <= k:
            return keys
        start = (slot * k) % len(keys)
        end = start + k
        if end <= len(keys):
            return keys[start:end]
        return keys[start:] + keys[: (end - len(keys))]

    chosen = _slice_ring(eu_keys, max_per_region) + _slice_ring(us_keys, max_per_region)
    return {t: pool[t] for t in chosen}


def get_dynamic_equity_candidates(top_spec=8, top_core=8, force_refresh=False):
    now = time.time()
    if not force_refresh and _CACHE["data"] and (now - _CACHE["ts"] < CACHE_TTL_SEC):
        return _CACHE["data"]

    owned_tickers = _get_all_owned_tickers()
    core_keys_upper = {k.upper() for k in CORE_ETF_UNIVERSE}

    full_spec_universe = load_speculative_universe(force_refresh_index=force_refresh)
    # Exclure les titres déjà détenus ET les Blue Chips réservées à la poche CORE
    eligible_spec = {
        t: name
        for t, name in full_spec_universe.items()
        if t.upper() not in owned_tickers and t.upper() not in core_keys_upper
    }
    spec_pool = _select_rotating_batch(eligible_spec, max_per_region=30)
    core_pool = {t: name for t, name in CORE_ETF_UNIVERSE.items() if t.upper() not in owned_tickers}

    all_t = list(spec_pool.keys()) + list(core_pool.keys()) + ["CW8.PA"]
    metrics = fetch_bulk_equity_metrics(all_t)
    cw8_24h = metrics.get("CW8.PA", {}).get("change_24h_pct", 0.0)

    eu_candidates = []
    us_candidates = []

    for t, label in spec_pool.items():
        m = metrics.get(t, {})
        price = m.get("price", 0.0)
        if price <= 0:
            continue
        rsi_1d = m.get("rsi_1d", 50.0)
        rsi_4h = m.get("rsi_4h", 50.0)
        chg_24h = m.get("change_24h_pct", 0.0)
        dist_sma200 = m.get("dist_sma200_pct", 0.0)
        alpha_cw8 = round(chg_24h - cw8_24h, 2)
        is_eu = t.endswith((".PA", ".AS", ".DE", ".MI", ".MC", ".BR"))

        if rsi_1d <= 35.0 or (rsi_1d <= 40.0 and rsi_4h <= 35.0):
            opp_type = "🟢 Rebond Technique (RSI Survendu)"
            score = (42.0 - rsi_1d) * 2.2 + max(0.0, 40.0 - rsi_4h) * 0.6
        elif alpha_cw8 >= 1.5 and 40.0 <= rsi_1d <= 65.0 and dist_sma200 > -5.0:
            opp_type = "🚀 Momentum Alpha vs CW8"
            score = min(alpha_cw8, 6.0) * 3.0 + (10.0 if dist_sma200 > 0 else 0.0)
        else:
            opp_type = "⚖️ Surveillance Tactique"
            score = max(0.0, 52.0 - rsi_1d) * 0.6

        item = {
            "ticker": t,
            "region": "EU" if is_eu else "US",
            "name": label,
            "price": price,
            "change_24h_pct": chg_24h,
            "alpha_vs_cw8": alpha_cw8,
            "rsi_4h": rsi_4h,
            "rsi_1d": rsi_1d,
            "dist_sma200_pct": dist_sma200,
            "opportunity_type": opp_type,
            "score": round(score, 1),
        }
        if is_eu:
            eu_candidates.append(item)
        else:
            us_candidates.append(item)

    eu_candidates.sort(key=lambda x: x["score"], reverse=True)
    us_candidates.sort(key=lambda x: x["score"], reverse=True)

    half = max(1, top_spec // 2)
    selected_spec = eu_candidates[:half] + us_candidates[: (top_spec - half)]
    if len(selected_spec) < top_spec:
        rem = eu_candidates[half:] + us_candidates[(top_spec - half) :]
        rem.sort(key=lambda x: x["score"], reverse=True)
        selected_spec.extend(rem[: (top_spec - len(selected_spec))])
    selected_spec.sort(key=lambda x: x["score"], reverse=True)

    core_candidates = []
    for t, label in core_pool.items():
        m = metrics.get(t, {})
        price = m.get("price", 0.0)
        if price <= 0:
            continue
        rsi_1d = m.get("rsi_1d", 50.0)
        dist_sma200 = m.get("dist_sma200_pct", 0.0)
        chg_24h = m.get("change_24h_pct", 0.0)

        if rsi_1d <= 40.0:
            opp_type = "💎 Point d'Entrée DCA / Repli"
            score = (45.0 - rsi_1d) * 2.0
        elif dist_sma200 > 0 and rsi_1d < 60.0:
            opp_type = "📈 Tendance Haussière Saine"
            score = 20.0 + dist_sma200
        else:
            opp_type = "⏳ Attendre Respiration"
            score = 5.0

        core_candidates.append({
            "ticker": t,
            "name": label,
            "price": price,
            "change_24h_pct": chg_24h,
            "rsi_1d": rsi_1d,
            "dist_sma200_pct": dist_sma200,
            "opportunity_type": opp_type,
            "score": round(score, 1),
        })

    res = {
        "speculative": selected_spec[:top_spec],
        "core": sorted(core_candidates, key=lambda x: x["score"], reverse=True)[:top_core],
        "universe_size": len(full_spec_universe),
    }
    _CACHE["ts"] = now
    _CACHE["data"] = res
    return res


if __name__ == "__main__":
    out = get_dynamic_equity_candidates(top_spec=8, top_core=5, force_refresh=True)
    print(f"Univers chargé (SBF 120 + Nasdaq-100) : {out.get('universe_size')} valeurs")
    print("Top Spéculatif (EU + US) :", [(x["ticker"], x["rsi_1d"], x["alpha_vs_cw8"], x["opportunity_type"]) for x in out["speculative"]])
    print("Top CORE                 :", [(x["ticker"], x["rsi_1d"], x["opportunity_type"]) for x in out["core"]])
