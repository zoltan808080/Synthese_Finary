#!/usr/bin/env python3
"""
Moteur d'Exposition Géographique par Transparence (Look-Through — equity_geo_engine.py v1.0.0).
- Distingue 6 zones normalisées : Amérique du Nord, France, Europe (hors France), Japon, Asie-Pacifique & Émergents, Autres.
- Exclut automatiquement du dénominateur géographique les actifs sans localisation pertinente (Or physique, ETP Crypto/Bitcoin, Cash/Monétaire).
- Architecture hybride 3 couches (0 appel API bloquant sur VM e2-micro) :
  1. Surcharges manuelles SQLite (asset_geo_allocation dans equity_wealth.db)
  2. Référentiel Look-Through SSOT intégré (ETF, ETC, fonds épargne salariale)
  3. Inférence automatique par ticker Yahoo / préfixe ISIN pour les actions individuelles
"""

from __future__ import annotations

# 6 zones géographiques normalisées (ordre d'affichage et benchmark MSCI ACWI indicatif)
GEO_REGIONS = [
    {"key": "US_NA", "label": "🇺🇸 Amérique du Nord", "short": "Amér. Nord", "color": "#2563eb", "acwi_pct": 64.0},
    {"key": "FRANCE", "label": "🇫🇷 France", "short": "France", "color": "#0284c7", "acwi_pct": 3.0},
    {"key": "EUROPE_EX_FR", "label": "🇪🇺 Europe (hors France)", "short": "Europe ex-FR", "color": "#0d9488", "acwi_pct": 12.0},
    {"key": "JAPAN", "label": "🇯🇵 Japon", "short": "Japon", "color": "#d97706", "acwi_pct": 5.5},
    {"key": "APAC_EM", "label": "🌏 Asie-Pacifique & Émergents", "short": "Asie & Ém.", "color": "#e11d48", "acwi_pct": 12.5},
    {"key": "OTHER", "label": "🌍 Autres / Monde", "short": "Autres", "color": "#64748b", "acwi_pct": 3.0},
]

GEO_REGION_KEYS = [r["key"] for r in GEO_REGIONS]
GEO_REGION_META = {r["key"]: r for r in GEO_REGIONS}

# Pondérations Look-Through par ISIN exact
ISIN_NON_GEO = {
    "IE00B579F325": "Matière première (Or physique — Invesco Gold ETC)",
    "FR0013416716": "Matière première (Or physique — Amundi Gold ETC)",
    "CH0454664001": "Crypto-actif (21Shares Bitcoin ETP)",
}

TICKER_NON_GEO = {
    "8PSG.DE": "Matière première (Or physique)",
    "GOLD.PA": "Matière première (Or physique)",
    "21BC.DE": "Crypto-actif (Bitcoin ETP)",
    "SGLD.L": "Matière première (Or physique)",
    "IGLN.L": "Matière première (Or physique)",
}

NON_GEO_KEYWORDS = [
    ("GOLD", "Matière première (Or)"),
    ("OR PHYSIQUE", "Matière première (Or)"),
    ("PHYSICAL GOLD", "Matière première (Or)"),
    ("SILVER", "Matière première (Argent)"),
    ("BITCOIN", "Crypto-actif (ETP/ETF)"),
    ("ETHEREUM", "Crypto-actif (ETP/ETF)"),
    ("21SHARES", "Crypto-actif (ETP/ETF)"),
    ("COINSHARES", "Crypto-actif (ETP/ETF)"),
    ("CRYPTO", "Crypto-actif"),
    ("CASH", "Liquidités / Espèces"),
    ("ESPÈCES", "Liquidités / Espèces"),
    ("ESPECES", "Liquidités / Espèces"),
    ("MONÉTAIRE", "Fonds monétaire"),
    ("MONETAIRE", "Fonds monétaire"),
    ("ESTER", "Fonds monétaire"),
    ("€STR", "Fonds monétaire"),
]

# Pondérations Look-Through par ISIN exact (ETF / Fonds)
ISIN_LOOKTHROUGH = {
    # MSCI World (CW8, WPEA, etc.)
    "FR0010315770": {"US_NA": 72.0, "FRANCE": 3.0, "EUROPE_EX_FR": 13.0, "JAPAN": 6.0, "APAC_EM": 4.0, "OTHER": 2.0},
    "IE0002XZSH01": {"US_NA": 72.0, "FRANCE": 3.0, "EUROPE_EX_FR": 13.0, "JAPAN": 6.0, "APAC_EM": 4.0, "OTHER": 2.0},
    "LU1681043599": {"US_NA": 72.0, "FRANCE": 3.0, "EUROPE_EX_FR": 13.0, "JAPAN": 6.0, "APAC_EM": 4.0, "OTHER": 2.0},
    # USA (S&P 500, Russell 2000, US Treasury)
    "LU0496786574": {"US_NA": 100.0},
    "FR0011550185": {"US_NA": 100.0},
    "LU1681038672": {"US_NA": 100.0},
    "IE00B44CND37": {"US_NA": 100.0},
    # Europe / Zone Euro
    "LU1598689153": {"FRANCE": 32.0, "EUROPE_EX_FR": 68.0},  # MSCI EMU Small Cap
    "LU1900066462": {"EUROPE_EX_FR": 100.0},                  # MSCI Eastern Europe ex Russia
    "LU0908500753": {"FRANCE": 18.0, "EUROPE_EX_FR": 82.0},   # STOXX Europe 600 (MEUD)
    # Japon
    "LU2233156749": {"JAPAN": 100.0},                         # MSCI Japan SRI
    # Émergents / Asie-Pacifique
    "LU1681045370": {"APAC_EM": 80.0, "OTHER": 20.0},         # MSCI Emerging Markets
    "LU1681044480": {"APAC_EM": 100.0},                       # MSCI EM Asia
    "LU1900068328": {"APAC_EM": 100.0},                       # MSCI AC Asia Pacific ex Japan
    # Thématiques
    "IE000M7V94E1": {"US_NA": 60.0, "FRANCE": 3.0, "EUROPE_EX_FR": 12.0, "JAPAN": 5.0, "APAC_EM": 15.0, "OTHER": 5.0},  # VanEck Uranium
}

TICKER_LOOKTHROUGH = {
    "CW8.PA": {"US_NA": 72.0, "FRANCE": 3.0, "EUROPE_EX_FR": 13.0, "JAPAN": 6.0, "APAC_EM": 4.0, "OTHER": 2.0},
    "WPEA.PA": {"US_NA": 72.0, "FRANCE": 3.0, "EUROPE_EX_FR": 13.0, "JAPAN": 6.0, "APAC_EM": 4.0, "OTHER": 2.0},
    "500.PA": {"US_NA": 100.0},
    "ESE.PA": {"US_NA": 100.0},
    "RS2K.PA": {"US_NA": 100.0},
    "TRSY.L": {"US_NA": 100.0},
    "MMS.PA": {"FRANCE": 32.0, "EUROPE_EX_FR": 68.0},
    "MEUD.PA": {"FRANCE": 18.0, "EUROPE_EX_FR": 82.0},
    "CEU2.PA": {"EUROPE_EX_FR": 100.0},
    "JARI.PA": {"JAPAN": 100.0},
    "AEEM.PA": {"APAC_EM": 80.0, "OTHER": 20.0},
    "AASI.PA": {"APAC_EM": 100.0},
    "AEJ.PA": {"APAC_EM": 100.0},
    "NUKL.DE": {"US_NA": 60.0, "FRANCE": 3.0, "EUROPE_EX_FR": 12.0, "JAPAN": 5.0, "APAC_EM": 15.0, "OTHER": 5.0},
}

# ADR chinois / asiatiques cotés aux USA (localisation économique réelle : Asie & Émergents)
CHINESE_APAC_ADRS = {"BIDU", "BABA", "JD", "PDD", "NIO", "LI", "XPEV", "TCEHY", "TSM", "SE", "GRAB", "INFY"}

# Actions européennes à ISIN non-FR mais ancrage franco-européen ou spécifique
SPECIAL_STOCK_GEO = {
    "AIR.PA": {"FRANCE": 50.0, "EUROPE_EX_FR": 50.0},  # Airbus SE (NL ISIN, siège Toulouse)
    "SLB": {"US_NA": 100.0},                           # Schlumberger (AN ISIN, siège Houston)
}

EUROPE_EX_FR_SUFFIXES = (".DE", ".AS", ".MI", ".MC", ".BR", ".L", ".SW", ".ST", ".CO", ".HE", ".OL", ".VI")
EUROPE_EX_FR_ISIN_PREFIXES = ("DE", "NL", "IT", "ES", "BE", "GB", "CH", "SE", "DK", "FI", "NO", "AT", "PT")


def _normalize_weights(raw_weights: dict) -> dict[str, float]:
    """Normalise un dictionnaire de pondérations pour sommer exactement à 100.0 %."""
    cleaned = {}
    for k in GEO_REGION_KEYS:
        v = float(raw_weights.get(k, 0.0) or 0.0)
        if v > 0:
            cleaned[k] = v
    tot = sum(cleaned.values())
    if tot <= 0:
        return {}
    return {k: round((v / tot) * 100.0, 2) for k, v in cleaned.items()}


def resolve_asset_geo(line: dict, custom_geo_map: dict | None = None) -> dict:
    """
    Résout l'exposition géographique d'une ligne patrimoniale en 3 couches :
    1. Surcharge manuelle SQLite
    2. Référentiel Look-Through ETF/ETC/Fonds
    3. Inférence automatique action individuelle (ticker / ISIN)
    """
    asset_key = str(line.get("asset_key") or "").strip()
    name = str(line.get("name") or "").strip()
    account = str(line.get("account") or "").strip()
    isin = str(line.get("isin") or "").strip().upper()
    ticker = str(line.get("yahoo_ticker") or "").strip().upper()
    name_u = name.upper()
    ctx_u = f"{name_u} {account.upper()}"

    # --- COUCHE 1 : Surcharge manuelle SQLite ---
    if custom_geo_map and asset_key in custom_geo_map:
        ov = custom_geo_map[asset_key]
        if ov.get("is_non_geo"):
            return {
                "is_non_geo": True,
                "non_geo_reason": ov.get("non_geo_reason") or "Exclu manuellement (Admin)",
                "weights": {},
                "source": "Manuel (SQLite)",
            }
        norm = _normalize_weights(ov.get("weights") or {})
        if norm:
            return {
                "is_non_geo": False,
                "non_geo_reason": "",
                "weights": norm,
                "source": "Manuel (SQLite)",
            }

    # --- COUCHE 2A : Exclusions automatiques NON-GÉO (Or, Crypto ETP, Cash/Monétaire) ---
    if isin in ISIN_NON_GEO:
        return {"is_non_geo": True, "non_geo_reason": ISIN_NON_GEO[isin], "weights": {}, "source": "Exclusion Auto (ISIN)"}
    if ticker in TICKER_NON_GEO:
        return {"is_non_geo": True, "non_geo_reason": TICKER_NON_GEO[ticker], "weights": {}, "source": "Exclusion Auto (Ticker)"}
    for kw, reason in NON_GEO_KEYWORDS:
        if kw in name_u:
            return {"is_non_geo": True, "non_geo_reason": reason, "weights": {}, "source": "Exclusion Auto (Mot-clé)"}

    # --- COUCHE 2B : Look-Through ISIN / Ticker exact ---
    if isin in ISIN_LOOKTHROUGH:
        return {"is_non_geo": False, "non_geo_reason": "", "weights": _normalize_weights(ISIN_LOOKTHROUGH[isin]), "source": "Look-Through ETF (ISIN)"}
    if ticker in TICKER_LOOKTHROUGH:
        return {"is_non_geo": False, "non_geo_reason": "", "weights": _normalize_weights(TICKER_LOOKTHROUGH[ticker]), "source": "Look-Through ETF (Ticker)"}
    if ticker in SPECIAL_STOCK_GEO:
        return {"is_non_geo": False, "non_geo_reason": "", "weights": _normalize_weights(SPECIAL_STOCK_GEO[ticker]), "source": "Référentiel Action"}

    # --- COUCHE 2C : Mots-clés ETF & Fonds diversifiés (Épargne Salariale, MPP, etc.) ---
    if any(k in name_u for k in ("MSCI WORLD", "ACTIONS MONDE", "WORLD SWAP", "ALL COUNTRY")):
        return {
            "is_non_geo": False, "non_geo_reason": "",
            "weights": _normalize_weights({"US_NA": 72.0, "FRANCE": 3.0, "EUROPE_EX_FR": 13.0, "JAPAN": 6.0, "APAC_EM": 4.0, "OTHER": 2.0}),
            "source": "Look-Through (Monde)",
        }
    if any(k in name_u for k in ("S&P 500", "S&P500", "NASDAQ", "RUSSELL 2000", "US TREASURY", "NORTH AMERICA", "USA")):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"US_NA": 100.0}, "source": "Look-Through (USA)"}
    if any(k in name_u for k in ("EMERGING", "EMERGENTS", "EM ASIA", "ASIA PACIFIC", "ASIE")):
        w = {"APAC_EM": 80.0, "OTHER": 20.0} if ("EMERGING" in name_u or "EMERGENTS" in name_u) and "ASIA" not in name_u else {"APAC_EM": 100.0}
        return {"is_non_geo": False, "non_geo_reason": "", "weights": w, "source": "Look-Through (Asie/Ém.)"}
    if "JAPAN" in name_u or "JAPON" in name_u:
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"JAPAN": 100.0}, "source": "Look-Through (Japon)"}
    if "EASTERN EUROPE" in name_u:
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"EUROPE_EX_FR": 100.0}, "source": "Look-Through (Europe)"}
    if any(k in name_u for k in ("MSCI EMU", "EURO STOXX", "ZONE EURO")):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"FRANCE": 32.0, "EUROPE_EX_FR": 68.0}, "source": "Look-Through (Zone Euro)"}
    if any(k in name_u for k in ("STOXX EUROPE", "MSCI EUROPE", "EUROPE")):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"FRANCE": 18.0, "EUROPE_EX_FR": 82.0}, "source": "Look-Through (Europe)"}
    if "CAC 40" in name_u or "CAC40" in name_u:
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"FRANCE": 100.0}, "source": "Look-Through (France)"}
    if any(k in name_u for k in ("URANIUM", "NUCLEAR")):
        return {
            "is_non_geo": False, "non_geo_reason": "",
            "weights": _normalize_weights({"US_NA": 60.0, "FRANCE": 3.0, "EUROPE_EX_FR": 12.0, "JAPAN": 5.0, "APAC_EM": 15.0, "OTHER": 5.0}),
            "source": "Look-Through (Thématique)",
        }

    # Fonds diversifiés Épargne Salariale / PERCO / MPP (estimation modifiable dans Admin)
    if any(k in ctx_u for k in ("ECUREUIL PROFIL", "ÉCUREUIL PROFIL", "LBPAM PROFIL", "PROFIL EQUILIBRE", "PROFIL DYNAMIQUE", "MON PETIT PLACEMENT", "R-CO", "ROUVIER", "THEMATICS")):
        return {
            "is_non_geo": False, "non_geo_reason": "",
            "weights": _normalize_weights({"US_NA": 45.0, "FRANCE": 15.0, "EUROPE_EX_FR": 25.0, "JAPAN": 5.0, "APAC_EM": 7.0, "OTHER": 3.0}),
            "source": "Estimation Fonds Diversifié (éditable)",
        }
    if "EDF" in name_u and not any(k in name_u for k in ("MONDE", "WORLD", "PROFIL")):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"FRANCE": 100.0}, "source": "Inférence Actionnariat FR"}

    # --- COUCHE 3 : Inférence Action Individuelle (Ticker Yahoo / ISIN) ---
    if ticker in CHINESE_APAC_ADRS:
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"APAC_EM": 100.0}, "source": "Inférence ADR Asie"}
    if ticker.endswith(".PA"):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"FRANCE": 100.0}, "source": "Inférence Ticker (.PA)"}
    if ticker.endswith(EUROPE_EX_FR_SUFFIXES):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"EUROPE_EX_FR": 100.0}, "source": "Inférence Ticker (EU)"}
    if ticker and "." not in ticker and not ticker.startswith("^"):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"US_NA": 100.0}, "source": "Inférence Ticker (US)"}

    if isin.startswith("FR"):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"FRANCE": 100.0}, "source": "Inférence ISIN (FR)"}
    if isin.startswith(("US", "CA", "AN")):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"US_NA": 100.0}, "source": "Inférence ISIN (US/NA)"}
    if isin.startswith(EUROPE_EX_FR_ISIN_PREFIXES):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"EUROPE_EX_FR": 100.0}, "source": "Inférence ISIN (EU)"}
    if isin.startswith("JP"):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"JAPAN": 100.0}, "source": "Inférence ISIN (JP)"}
    if isin.startswith(("CN", "HK", "KR", "TW", "IN", "SG", "AU", "KY")):
        return {"is_non_geo": False, "non_geo_reason": "", "weights": {"APAC_EM": 100.0}, "source": "Inférence ISIN (APAC)"}

    # Non classifiable automatiquement -> remonter dans "À qualifier"
    return {"is_non_geo": False, "non_geo_reason": "", "weights": {}, "source": "À qualifier"}


def compute_portfolio_geo_breakdown(
    lines: list[dict],
    custom_geo_map: dict | None = None,
    buckets_filter: set[str] | list[str] | None = None,
) -> dict:
    """
    Calcule l'exposition géographique consolidée par transparence (Look-Through)
    sur une liste de lignes patrimoniales (`name`, `account`, `isin`, `yahoo_ticker`, `bucket`, `value_eur`, `asset_key`).
    """
    allowed_buckets = set(buckets_filter) if buckets_filter else None
    region_eur = {k: 0.0 for k in GEO_REGION_KEYS}
    total_geo_eur = 0.0
    total_non_geo_eur = 0.0
    total_unclassified_eur = 0.0
    excluded_assets = []
    unclassified_lines = []
    detailed_lines = []

    for line in (lines or []):
        val = float(line.get("value_eur") or 0.0)
        if val <= 0.5:
            continue
        bucket = str(line.get("bucket") or "MT_CORE_ETF")
        if allowed_buckets is not None and bucket not in allowed_buckets:
            continue

        geo = resolve_asset_geo(line, custom_geo_map=custom_geo_map)
        if geo["is_non_geo"]:
            total_non_geo_eur += val
            excluded_assets.append({
                "asset_key": line.get("asset_key", ""),
                "name": line.get("name", ""),
                "account": line.get("account", ""),
                "bucket": bucket,
                "value_eur": round(val, 2),
                "reason": geo["non_geo_reason"],
                "source": geo["source"],
            })
            detailed_lines.append({
                "name": line.get("name", ""),
                "account": line.get("account", ""),
                "bucket": bucket,
                "value_eur": round(val, 2),
                "status": "Hors périmètre géo",
                "summary": geo["non_geo_reason"],
                "source": geo["source"],
            })
        elif geo["weights"]:
            total_geo_eur += val
            parts = []
            for r_key, pct in geo["weights"].items():
                if r_key in region_eur:
                    region_eur[r_key] += val * (pct / 100.0)
                    parts.append(f"{GEO_REGION_META[r_key]['short']} {pct:.0f}%")
            detailed_lines.append({
                "name": line.get("name", ""),
                "account": line.get("account", ""),
                "bucket": bucket,
                "value_eur": round(val, 2),
                "status": "Localisé",
                "summary": " / ".join(parts),
                "source": geo["source"],
            })
        else:
            total_unclassified_eur += val
            unclassified_lines.append({
                "asset_key": line.get("asset_key", ""),
                "name": line.get("name", ""),
                "account": line.get("account", ""),
                "bucket": bucket,
                "value_eur": round(val, 2),
            })
            detailed_lines.append({
                "name": line.get("name", ""),
                "account": line.get("account", ""),
                "bucket": bucket,
                "value_eur": round(val, 2),
                "status": "À qualifier",
                "summary": "Non mappé (à renseigner dans Admin)",
                "source": geo["source"],
            })

    regions_out = {}
    for r in GEO_REGIONS:
        k = r["key"]
        v_eur = round(region_eur[k], 2)
        pct = round((v_eur / total_geo_eur * 100.0), 1) if total_geo_eur > 0 else 0.0
        acwi = r["acwi_pct"]
        regions_out[k] = {
            "key": k,
            "label": r["label"],
            "short": r["short"],
            "color": r["color"],
            "val_eur": v_eur,
            "pct": pct,
            "acwi_pct": acwi,
            "delta_vs_acwi": round(pct - acwi, 1),
        }

    excluded_assets.sort(key=lambda x: x["value_eur"], reverse=True)
    detailed_lines.sort(key=lambda x: x["value_eur"], reverse=True)
    unclassified_lines.sort(key=lambda x: x["value_eur"], reverse=True)

    return {
        "total_geo_eur": round(total_geo_eur, 2),
        "total_non_geo_eur": round(total_non_geo_eur, 2),
        "total_unclassified_eur": round(total_unclassified_eur, 2),
        "regions": regions_out,
        "excluded_assets": excluded_assets,
        "unclassified_lines": unclassified_lines,
        "detailed_lines": detailed_lines,
    }


def format_geo_prompt_summary(geo_res: dict, scope_label: str = "Portefeuille Actions") -> str:
    """Formate un résumé concis de l'exposition géographique pour injection dans les prompts IA."""
    if not geo_res or geo_res.get("total_geo_eur", 0.0) <= 0:
        return f"{scope_label} : exposition géographique indisponible."

    regs = geo_res["regions"]
    parts = [
        f"{regs[k]['short']}: {regs[k]['pct']:.1f}% ({regs[k]['delta_vs_acwi']:+.1f} pts vs ACWI)"
        for k in GEO_REGION_KEYS
        if regs[k]["pct"] >= 0.5
    ]
    non_geo = geo_res.get("total_non_geo_eur", 0.0)
    non_geo_txt = f" | Hors périmètre géo (Or/Crypto ETP/Cash): {non_geo:,.0f} €" if non_geo > 0 else ""
    return (
        f"{scope_label} (Base localisée: {geo_res['total_geo_eur']:,.0f} €) : "
        + " | ".join(parts)
        + non_geo_txt
    )
