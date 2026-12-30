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
    # --- Euronext Paris : CAC Next 20 & CAC Mid 60 (SBF 120) ---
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
    "AC.PA": "Accor (SBF 120)",
    "AKE.PA": "Arkema (SBF 120)",
    "BIM.PA": "bioMérieux (SBF 120)",
    "BOL.PA": "Bolloré (SBF 120)",
    "EN.PA": "Bouygues (SBF 120)",
    "EDEN.PA": "Edenred (SBF 120)",
    "EL.PA": "EssilorLuxottica (SBF 120)",
    "ENGI.PA": "Engie (SBF 120)",
    "ERA.PA": "Eramet (SBF 120)",
    "FGR.PA": "Eiffage (SBF 120)",
    "GFC.PA": "Gecina (SBF 120)",
    "GET.PA": "Getlink (SBF 120)",
    "GTT.PA": "GTT (SBF 120)",
    "IPN.PA": "Ipsen (SBF 120)",
    "DEC.PA": "JCDecaux (SBF 120)",
    "LI.PA": "Klépierre (SBF 120)",
    "LR.PA": "Legrand (SBF 120)",
    "OR.PA": "L'Oréal (SBF 120)",
    "MC.PA": "LVMH (SBF 120)",
    "ML.PA": "Michelin (SBF 120)",
    "NEX.PA": "Nexans (SBF 120)",
    "NK.PA": "Imerys (SBF 120)",
    "RI.PA": "Pernod Ricard (SBF 120)",
    "PUB.PA": "Publicis Groupe (SBF 120)",
    "RCO.PA": "Rémy Cointreau (SBF 120)",
    "RMS.PA": "Hermès International (SBF 120)",
    "RUI.PA": "Rubis (SBF 120)",
    "SGO.PA": "Saint-Gobain (SBF 120)",
    "SK.PA": "SEB (SBF 120)",
    "GLE.PA": "Société Générale (SBF 120)",
    "BNP.PA": "BNP Paribas (SBF 120)",
    "ACA.PA": "Crédit Agricole (SBF 120)",
    "SW.PA": "Sodexo (SBF 120)",
    "SOLB.BR": "Solvay (SBF 120)",
    "TE.PA": "Technip Energies (SBF 120)",
    "TFI.PA": "TF1 (SBF 120)",
    "URW.PA": "Unibail-Rodamco-Westfield (SBF 120)",
    "VIE.PA": "Veolia Environnement (SBF 120)",
    "VIRP.PA": "Virbac (SBF 120)",
    "VIV.PA": "Vivendi (SBF 120)",
    # --- Socle Nasdaq-100 (complété/actualisé dynamiquement via Wikidata) ---
    "AAPL": "Apple Inc (Nasdaq-100)", "NVDA": "NVIDIA Corp (Nasdaq-100)", "AMZN": "Amazon.com Inc (Nasdaq-100)",
    "META": "Meta Platforms (Nasdaq-100)", "AVGO": "Broadcom Inc (Nasdaq-100)", "GOOGL": "Alphabet Inc (Nasdaq-100)",
    "TSLA": "Tesla Inc (Nasdaq-100)", "COST": "Costco Wholesale (Nasdaq-100)", "NFLX": "Netflix Inc (Nasdaq-100)",
    "AMD": "Advanced Micro Devices (Nasdaq-100)", "ADBE": "Adobe Inc (Nasdaq-100)", "PEP": "PepsiCo Inc (Nasdaq-100)",
    "LIN": "Linde plc (Nasdaq-100)", "CSCO": "Cisco Systems (Nasdaq-100)", "TMUS": "T-Mobile US (Nasdaq-100)",
    "QCOM": "Qualcomm Inc (Nasdaq-100)", "INTU": "Intuit Inc (Nasdaq-100)", "TXN": "Texas Instruments (Nasdaq-100)",
    "AMGN": "Amgen Inc (Nasdaq-100)", "ISRG": "Intuitive Surgical (Nasdaq-100)", "AMAT": "Applied Materials (Nasdaq-100)",
    "BKNG": "Booking Holdings (Nasdaq-100)", "HON": "Honeywell International (Nasdaq-100)", "VRTX": "Vertex Pharmaceuticals (Nasdaq-100)",
    "PANW": "Palo Alto Networks (Nasdaq-100)", "ADI": "Analog Devices (Nasdaq-100)", "MU": "Micron Technology (Nasdaq-100)",
    "LRCX": "Lam Research (Nasdaq-100)", "KLAC": "KLA Corp (Nasdaq-100)", "MELI": "MercadoLibre (Nasdaq-100)",
    "CRWD": "CrowdStrike (Nasdaq-100)", "SNPS": "Synopsys Inc (Nasdaq-100)", "CDNS": "Cadence Design Systems (Nasdaq-100)",
    "MAR": "Marriott International (Nasdaq-100)", "PYPL": "PayPal Holdings (Nasdaq-100)", "ORLY": "O'Reilly Automotive (Nasdaq-100)",
    "CTAS": "Cintas Corp (Nasdaq-100)", "CSX": "CSX Corp (Nasdaq-100)", "ADSK": "Autodesk Inc (Nasdaq-100)",
    "ABNB": "Airbnb Inc (Nasdaq-100)", "FTNT": "Fortinet Inc (Nasdaq-100)", "DASH": "DoorDash Inc (Nasdaq-100)",
    "WDAY": "Workday Inc (Nasdaq-100)", "ROP": "Roper Technologies (Nasdaq-100)", "NXPI": "NXP Semiconductors (Nasdaq-100)",
    "PCAR": "PACCAR Inc (Nasdaq-100)", "FANG": "Diamondback Energy (Nasdaq-100)", "CPRT": "Copart Inc (Nasdaq-100)",
    "PAYX": "Paychex Inc (Nasdaq-100)", "ROST": "Ross Stores (Nasdaq-100)", "AEP": "American Electric Power (Nasdaq-100)",
    "FAST": "Fastenal Co (Nasdaq-100)", "DDOG": "Datadog Inc (Nasdaq-100)", "TEAM": "Atlassian Corp (Nasdaq-100)",
    "ODFL": "Old Dominion Freight Line (Nasdaq-100)", "EA": "Electronic Arts (Nasdaq-100)", "VRSK": "Verisk Analytics (Nasdaq-100)",
    "CTSH": "Cognizant Technology (Nasdaq-100)", "GEHC": "GE HealthCare (Nasdaq-100)", "BKR": "Baker Hughes (Nasdaq-100)",
    "EXC": "Exelon Corp (Nasdaq-100)", "XEL": "Xcel Energy (Nasdaq-100)", "IDXX": "IDEXX Laboratories (Nasdaq-100)",
    "CCEP": "Coca-Cola Europacific (Nasdaq-100)", "MCHP": "Microchip Technology (Nasdaq-100)", "CSGP": "CoStar Group (Nasdaq-100)",
    "ON": "ON Semiconductor (Nasdaq-100)", "TTWO": "Take-Two Interactive (Nasdaq-100)", "ANSS": "ANSYS Inc (Nasdaq-100)",
    "CDW": "CDW Corp (Nasdaq-100)", "GFS": "GlobalFoundries (Nasdaq-100)", "BIIB": "Biogen Inc (Nasdaq-100)",
    "MDB": "MongoDB Inc (Nasdaq-100)", "ZS": "Zscaler Inc (Nasdaq-100)", "ARM": "Arm Holdings (Nasdaq-100)",
    "PLTR": "Palantir Technologies (Nasdaq-100)", "APP": "AppLovin Corp (Nasdaq-100)", "AXON": "Axon Enterprise (Nasdaq-100)",
    "MSTR": "Strategy / MicroStrategy (Nasdaq-100)", "SMCI": "Super Micro Computer (Nasdaq-100)", "UBER": "Uber Technologies (US)",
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


def _clean_ticker(raw_val: str, is_eu: bool) -> str:
    s = re.sub(r"\[.*?\]", "", str(raw_val)).strip().upper()
    s = re.sub(r"^(EURONEXT|EPA|NASDAQ|NYSE|XPAR)\s*:\s*", "", s)
    s = re.sub(r"\s+", "", s)
    if not s or s in ("NAN", "NONE", "-") or len(s) > 12:
        return ""
    if is_eu:
        return s if "." in s else f"{s}.PA"
    return s.replace(".", "-")


def _fetch_wiki_tables_via_api(lang: str, page_title: str, headers: dict) -> list:
    api_url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {"action": "parse", "page": page_title, "prop": "text", "redirects": 1, "format": "json"}
    resp = requests.get(api_url, params=params, headers=headers, timeout=15)
    resp.raise_for_status()
    html_content = resp.json().get("parse", {}).get("text", {}).get("*", "")
    if not html_content:
        return []
    tables = pd.read_html(io.StringIO(html_content))
    for df in tables:
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [" ".join(str(x) for x in col if "Unnamed" not in str(x)).strip() for col in df.columns]
    return tables


def _fetch_sbf120_and_nasdaq100() -> dict:
    """Récupère les composants SBF 120 (via CAC 40/Next 20/Mid 60 FR) et Nasdaq-100 (EN) via l'API Wikipedia."""
    headers = {"User-Agent": "SyntheseFinaryDashboard/2.1 (Python/requests; personal-portfolio-tracker)"}
    eu_universe = {}
    us_universe = {}

    # 1. Composants SBF 120 sur Wikipedia FR (SBF_120 + sous-indices CAC 40 / Next 20 / Mid 60)
    for page_fr in ("SBF_120", "CAC_40", "CAC_Next_20", "CAC_Mid_60"):
        try:
            for df in _fetch_wiki_tables_via_api("fr", page_fr, headers):
                if len(df) < 15:
                    continue
                t_col = next((c for c in df.columns if any(k in str(c).lower() for k in ("ticker", "symbol", "symbole", "code", "mnémo", "mnemo"))), None)
                n_col = next((c for c in df.columns if any(k in str(c).lower() for k in ("company", "name", "entreprise", "société", "societe", "nom", "valeur"))), None)
                if t_col is not None and n_col is not None:
                    for _, row in df.iterrows():
                        ytk = _clean_ticker(row[t_col], is_eu=True)
                        if ytk and re.match(r"^[A-Z0-9]{1,8}\.[A-Z]{2}$", ytk):
                            comp = re.sub(r"\[.*?\]", "", str(row[n_col])).strip()
                            eu_universe[ytk] = f"{comp} (SBF 120)"
        except Exception as e:
            print(f"⚠️ API Wikipedia FR ({page_fr}) : {e}")

    # 2. Nasdaq-100 via API SPARQL Wikidata (entité Q507306)
    try:
        sparql = """
        SELECT DISTINCT ?ticker ?companyLabel WHERE {
          ?company wdt:P361 wd:Q507306 .
          ?company p:P414 ?exchangeStmt .
          ?exchangeStmt pq:P249 ?ticker .
          SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
        }
        """
        r_wd = requests.get(
            "https://query.wikidata.org/sparql",
            params={"query": sparql, "format": "json"},
            headers={"User-Agent": headers["User-Agent"], "Accept": "application/sparql-results+json"},
            timeout=15,
        )
        r_wd.raise_for_status()
        for b in r_wd.json().get("results", {}).get("bindings", []):
            ytk = _clean_ticker(b.get("ticker", {}).get("value", ""), is_eu=False)
            comp = b.get("companyLabel", {}).get("value", ytk).strip()
            if ytk and re.match(r"^[A-Z0-9-]{1,6}$", ytk):
                us_universe[ytk] = f"{comp} (Nasdaq-100)"
    except Exception as e:
        print(f"⚠️ API Wikidata Nasdaq-100 (repli sur socle intégré) : {e}")

    print(f"📡 Extraction dynamique (Wikipedia FR + Wikidata) : {len(eu_universe)} valeurs SBF 120 | {len(us_universe)} valeurs Nasdaq-100")

    merged = dict(FALLBACK_SPECULATIVE_UNIVERSE)
    merged.update(eu_universe)
    merged.update(us_universe)
    return merged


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


def get_dynamic_equity_candidates(top_spec=8, top_core=8, force_refresh=False, force_refresh_index=False):
    now = time.time()
    if not force_refresh and _CACHE["data"] and (now - _CACHE["ts"] < CACHE_TTL_SEC):
        return _CACHE["data"]

    owned_tickers = _get_all_owned_tickers()
    core_keys_upper = {k.upper() for k in CORE_ETF_UNIVERSE}

    full_spec_universe = load_speculative_universe(force_refresh_index=force_refresh_index)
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
        if price <= 0 or m.get("fx_error"):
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
            "price_eur": price,
            "price_native": round(float(m.get("price_native", price)), 4),
            "native_currency": str(m.get("native_currency", "EUR")),
            "fx_rate_eur": m.get("fx_rate_eur", 1.0),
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
        if price <= 0 or m.get("fx_error"):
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
            "price_eur": price,
            "price_native": round(float(m.get("price_native", price)), 4),
            "native_currency": str(m.get("native_currency", "EUR")),
            "fx_rate_eur": m.get("fx_rate_eur", 1.0),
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
