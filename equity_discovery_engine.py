#!/usr/bin/env python3
"""
Moteur de Découverte Dynamique des Marchés Actions & ETF (equity_discovery_engine.py v2.0).
- Sépare strictement le Vivier Spéculatif ('Actions Chocs') et le Vivier CORE (ETF & Blue Chips MT/LT)
- Purge les tickers déjà présents dans asset_classification ET speculative_equities (anti-doublon SSOT)
- Équilibre les opportunités Euronext Paris (.PA) et Marchés US (NYSE/Nasdaq).
"""

import time
from equity_db_manager import get_all_classifications, get_open_speculative_equities
from equity_market_engine import fetch_bulk_equity_metrics

SPECULATIVE_UNIVERSE = {
    # --- Euronext Paris (.PA) : Swing / Catalyseurs / Rebond ---
    "SOI.PA": "Soitec (Semi-conducteurs FR)",
    "STMPA.PA": "STMicroelectronics (Semi-conducteurs)",
    "CAP.PA": "Capgemini (Services Numériques)",
    "WLN.PA": "Worldline (Fintech / Retournement)",
    "OVH.PA": "OVHcloud (Cloud Souverain)",
    "BVI.PA": "Bureau Veritas (Qualité/Inspection)",
    "HO.PA": "Thales (Défense / Cybersécurité)",
    "AM.PA": "Dassault Aviation (Défense / Aéronautique)",
    "RNO.PA": "Renault Group (Automobile / Value)",
    "FR.PA": "Valeo (Équipementier Auto / Rebond)",
    "ALO.PA": "Alstom (Ferroviaire / Retournement)",
    "VK.PA": "Vallourec (Énergie / Tubes)",
    "ERF.PA": "Eurofins Scientific (Bio-analyse)",
    "UBI.PA": "Ubisoft (Jeux Vidéo / Volatilité)",
    "SESG.PA": "SES SA (Satellites / Espace)",
    "ATE.PA": "Alten (Ingénierie & Conseil IT)",
    "FDJ.PA": "FDJ United (Jeux / Défensif)",
    "AF.PA": "Air France-KLM (Transport Aérien)",
    # --- Marchés US (NYSE / Nasdaq) : Croissance & Tech ---
    "PLTR": "Palantir Technologies (IA/Défense US)",
    "CRWD": "CrowdStrike (Cybersécurité US)",
    "PANW": "Palo Alto Networks (Cybersécurité US)",
    "ARM": "Arm Holdings (Semi-conducteurs IA)",
    "SMCI": "Super Micro Computer (Serveurs IA)",
    "TSLA": "Tesla Inc (Volatilité / Momentum)",
    "UBER": "Uber Technologies (Croissance US)",
    "NFLX": "Netflix Inc (Streaming / Momentum)",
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


def _get_all_owned_tickers() -> set:
    owned = {c["yahoo_ticker"].strip().upper() for c in get_all_classifications() if c.get("yahoo_ticker")}
    try:
        for row in get_open_speculative_equities():
            if len(row) > 2 and row[2]:
                owned.add(str(row[2]).strip().upper())
    except Exception:
        pass
    return owned


def get_dynamic_equity_candidates(top_spec=8, top_core=8, force_refresh=False):
    now = time.time()
    if not force_refresh and _CACHE["data"] and (now - _CACHE["ts"] < CACHE_TTL_SEC):
        return _CACHE["data"]

    owned_tickers = _get_all_owned_tickers()

    spec_pool = {t: name for t, name in SPECULATIVE_UNIVERSE.items() if t.upper() not in owned_tickers}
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
        is_eu = t.endswith((".PA", ".AS", ".DE", ".MI", ".MC"))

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

    # Mix équilibré : moitié Euronext (.PA), moitié US, complété si un vivier est plus court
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
    }
    _CACHE["ts"] = now
    _CACHE["data"] = res
    return res


if __name__ == "__main__":
    out = get_dynamic_equity_candidates(top_spec=8, top_core=5, force_refresh=True)
    print("Top Spéculatif (EU + US) :", [(x["ticker"], x["rsi_1d"], x["alpha_vs_cw8"], x["opportunity_type"]) for x in out["speculative"]])
    print("Top CORE                 :", [(x["ticker"], x["rsi_1d"], x["opportunity_type"]) for x in out["core"]])
