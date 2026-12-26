#!/usr/bin/env python3
"""
Moteur de Découverte Dynamique du Marché & Screener Spéculatif (SSOT v4.3.2).

Scanne en temps réel les marchés liquides (OKX), filtre automatiquement
les Majeures, la poche CORE, les positions déjà ouvertes en BDD, les xStocks,
les commodités et les tokens CEX, puis sélectionne les 15 meilleures opportunités
selon la doctrine SSOT v4.3.2 :
- Filtres Anti-Krach 24h, Anti-Hyper-Volatilité (ATR 14j > 25%), Anti-Listing récent (< 25j)
- Anti-Chasing RSI 1H, Anti-Capitulation Funding et contrôle d'Alpha 7j vs BTC
- Calibration Risk-Parity (perte max <= 25 €) avec niveaux USDT & EUR
"""

import os
import time
import logging
import sqlite3
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from concurrent.futures import ThreadPoolExecutor, as_completed

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

DB_PATH = os.path.expanduser("~/Synthese_finary/crypto_trading.db")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like"
        " Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

STABLECOINS_AND_WRAPPED = {
    "EUR", "USD", "USDT", "USDC", "DAI", "FDUSD", "USDE", "PYUSD", "TUSD",
    "BUSD", "USDD", "GUSD", "EURC", "EURL", "FRAX", "LUSD", "USDG", "RLUSD",
    "WBTC", "WETH", "STETH", "WSTETH", "CBETH", "RETH", "WEETH", "EZETH",
    "BTCB", "TBTC",
}

COMMODITIES_AND_SYNTHETICS = {"XAUT", "PAXG"}

TOKENIZED_STOCKS_BLACKLIST = {
    "XNVDA", "XMSTR", "XCRCL", "XTSLA", "XAAPL", "XAMZN", "XGOOGL", "XMETA",
    "XMSFT", "XCOIN", "XAMD", "XNFLX", "XPLTR", "XSPY", "XQQQ",
    "XSOXL", "XSOXS", "XSNDK", "XSPCX", "XSKHY",
}

CEX_PLATFORM_TOKENS = {"OKB", "MX", "KCS", "HT", "GT", "BGB"}
MAJORS = {"BTC", "ETH"}

CACHE_TTL_SECONDS = 900  # 15 minutes
_DISCOVERY_CACHE = {"timestamp": 0, "candidates": [], "symbols": []}


def get_http_session():
    """Crée une session HTTP persistante avec pooling et retries automatiques."""
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    retries = Retry(total=2, backoff_factor=0.3, status_forcelist=[500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retries, pool_connections=10, pool_maxsize=10)
    session.mount("https://", adapter)
    return session


def get_usd_to_eur_rate(session):
    """Récupère le taux USDC -> EUR en direct sur OKX (fallback 0.89)."""
    try:
        res = session.get("https://www.okx.com/api/v5/market/ticker?instId=USDC-EUR", timeout=3.0)
        if res.status_code == 200:
            data = res.json().get("data", [])
            if data and float(data[0].get("last", 0)) > 0:
                return float(data[0]["last"])
    except Exception:
        pass
    return 0.89


def calculate_wilder_rsi(prices, period=14):
    """Calcul standard du RSI de Wilder sur série chronologique de clôtures."""
    if not prices or len(prices) < period + 1:
        return 50.0
    deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def calculate_atr_pct(chrono_candles, period=14):
    """Calcule l'ATR(14) en % du dernier cours de clôture (bougies OKX chronologiques)."""
    if not chrono_candles or len(chrono_candles) < period + 1:
        return 8.0
    true_ranges = []
    for i in range(1, len(chrono_candles)):
        high = float(chrono_candles[i][2])
        low = float(chrono_candles[i][3])
        prev_close = float(chrono_candles[i - 1][4])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        true_ranges.append(tr)
    atr = sum(true_ranges[-period:]) / period
    last_close = float(chrono_candles[-1][4])
    return round((atr / last_close) * 100.0, 2) if last_close > 0 else 8.0


def fetch_btc_7d_pnl(session):
    """Récupère la performance 7 jours du BTC sur OKX pour le calcul d'Alpha 7j."""
    try:
        res = session.get("https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar=1D&limit=10", timeout=3.5)
        if res.status_code == 200:
            candles = res.json().get("data", [])
            if len(candles) >= 8:
                closes = [float(c[4]) for c in reversed(candles)]
                if closes[-8] > 0:
                    return round(((closes[-1] - closes[-8]) / closes[-8]) * 100.0, 2)
    except Exception:
        pass
    return 0.0


def get_portfolio_exclusions():
    """Extrait l'ensemble des symboles à exclure du radar spéculatif."""
    exclusions = set(MAJORS)
    exclusions.update(STABLECOINS_AND_WRAPPED)
    exclusions.update(COMMODITIES_AND_SYNTHETICS)
    exclusions.update(TOKENIZED_STOCKS_BLACKLIST)
    exclusions.update(CEX_PLATFORM_TOKENS)

    if os.path.exists(DB_PATH):
        try:
            conn = sqlite3.connect(DB_PATH, timeout=30.0)
            cur = conn.cursor()

            cur.execute("SELECT symbol FROM speculative_trades WHERE status = 'OPEN'")
            for row in cur.fetchall():
                if row[0]:
                    s = str(row[0]).upper().replace("USDT", "").replace("EUR", "").strip()
                    exclusions.add(s)

            try:
                cur.execute("SELECT symbol, thesis_status FROM core_assets_metadata")
                for row in cur.fetchall():
                    if row[0] and row[1] in ["ACTIVE", "WATCHLIST_TRIM"]:
                        exclusions.add(str(row[0]).upper().strip())
            except sqlite3.OperationalError:
                pass

            try:
                cur.execute("SELECT symbol FROM ignored_manual_trades")
                for row in cur.fetchall():
                    if row[0]:
                        exclusions.add(str(row[0]).upper().strip())
            except sqlite3.OperationalError:
                pass

            conn.close()
        except Exception as e:
            logging.warning(f"⚠️ Erreur lecture exclusions BDD : {e}")

    try:
        from exchange_connectors import get_all_exchange_crypto_balances
        balances = get_all_exchange_crypto_balances()
        if balances:
            for asset in balances.keys():
                s = str(asset).upper().strip()
                if s not in STABLECOINS_AND_WRAPPED:
                    exclusions.add(s)
    except Exception:
        pass

    return exclusions


def fetch_okx_europe_tradable_pairs(session):
    """
    Récupère les actifs réellement négociables en Spot sur OKX Europe (MiCA : USDC ou EUR uniquement).
    Retourne un dict {baseCcy: "SYM-USDC" ou "SYM-EUR"}.
    """
    tradable = {}
    for host in ("https://eea.okx.com", "https://www.okx.com"):
        try:
            url = f"{host}/api/v5/public/instruments?instType=SPOT"
            res = session.get(url, timeout=5.0)
            if res.status_code == 200:
                data = res.json().get("data", [])
                for item in data:
                    if item.get("state") != "live":
                        continue
                    base = str(item.get("baseCcy", "")).upper().strip()
                    quote = str(item.get("quoteCcy", "")).upper().strip()
                    inst_id = str(item.get("instId", "")).upper().strip()
                    if quote == "USDC":
                        tradable[base] = inst_id
                    elif quote == "EUR" and base not in tradable:
                        tradable[base] = inst_id
                if tradable:
                    logging.info(f"🇪🇺 Catalogue OKX Europe (MiCA USDC/EUR) : {len(tradable)} actifs négociables détectés.")
                    return tradable
        except Exception as e:
            logging.warning(f"⚠️ Erreur récupération instruments {host} : {e}")
    return tradable


def fetch_okx_liquid_spot_tickers(session, min_volume_usd=1_500_000):
    """
    Récupère les paires Spot liquides sur OKX en les filtrant strictement sur les actifs
    réellement négociables en France / EEE (OKX Europe MiCA : cotation USDC ou EUR).
    """
    eu_tradable_map = fetch_okx_europe_tradable_pairs(session)
    url = "https://www.okx.com/api/v5/market/tickers?instType=SPOT"
    candidates = []
    try:
        res = session.get(url, timeout=5.0)
        if res.status_code == 200:
            for item in res.json().get("data", []):
                inst_id = str(item.get("instId", ""))
                if not inst_id.endswith("-USDT"):
                    continue
                base_sym = inst_id.replace("-USDT", "").upper().strip()
                if base_sym in TOKENIZED_STOCKS_BLACKLIST:
                    continue
                # Verrou géographique MiCA : ignorer tout actif non listé en USDC ou EUR sur OKX Europe
                if eu_tradable_map and base_sym != "BTC" and base_sym not in eu_tradable_map:
                    continue
                vol_usd = float(item.get("volCcy24h", 0.0) or 0.0)
                if vol_usd < min_volume_usd:
                    continue
                last_px = float(item.get("last", 0.0) or 0.0)
                open_24h = float(item.get("open24h", 0.0) or 0.0)
                pnl_24h = ((last_px - open_24h) / open_24h * 100.0) if open_24h > 0 else 0.0
                candidates.append({
                    "symbol": base_sym,
                    "inst_id": inst_id,
                    "tradable_pair": eu_tradable_map.get(base_sym, f"{base_sym}-USDC"),
                    "exchange": "OKX (EU)",
                    "last_price": last_px,
                    "volume_24h_usd": vol_usd,
                    "pnl_24h_pct": pnl_24h,
                })
    except Exception as e:
        logging.error(f"❌ Erreur tickers OKX : {e}")

    if not candidates:
        candidates = fetch_coingecko_fallback_tickers(session)
    return candidates


def fetch_coingecko_fallback_tickers(session):
    """Fallback public CoinGecko : Top 100 par volume."""
    candidates = []
    url = "https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=volume_desc&per_page=100&page=1"
    try:
        res = session.get(url, timeout=5.0)
        if res.status_code == 200:
            for item in res.json():
                sym = str(item.get("symbol", "")).upper().strip()
                candidates.append({
                    "symbol": sym,
                    "inst_id": f"{sym}-USDT",
                    "exchange": "OKX",
                    "last_price": float(item.get("current_price", 0.0) or 0.0),
                    "volume_24h_usd": float(item.get("total_volume", 0.0) or 0.0),
                    "pnl_24h_pct": float(item.get("price_change_percentage_24h", 0.0) or 0.0),
                })
    except Exception as e:
        logging.error(f"❌ Erreur fallback CoinGecko : {e}")
    return candidates


def fetch_token_tech_micro_metrics(
    session, candidate, btc_pnl_24h=0.0, btc_pnl_7d=0.0, usd_eur_rate=0.89, max_risk_eur=25.0
):
    """Calcule RSI (1H, 4H, 1D), ATR 14j, maturité listing, Alpha 24h/7j, Funding 8h et plan Risk-Parity v4.3.2."""
    sym = candidate["symbol"]
    inst_id = candidate["inst_id"]
    last_px = candidate["last_price"]
    vol_usd = candidate["volume_24h_usd"]
    pnl_24h = candidate["pnl_24h_pct"]
    alpha_24h = pnl_24h - btc_pnl_24h

    rsi_1h = 50.0
    rsi_4h = 50.0
    rsi_1d = 50.0
    atr_14d_pct = 8.0
    pnl_7d_pct = 0.0
    funding_8h = 0.01
    listing_days_observed = 30

    # 1. Bougies 1H (Anti-Chasing)
    try:
        r_1h = session.get(f"https://www.okx.com/api/v5/market/candles?instId={inst_id}&bar=1H&limit=100", timeout=3.5)
        if r_1h.status_code == 200:
            c1h = r_1h.json().get("data", [])
            if len(c1h) >= 15:
                rsi_1h = calculate_wilder_rsi([float(c[4]) for c in reversed(c1h)])
    except Exception:
        pass

    # 2. Bougies 4H
    try:
        r_4h = session.get(f"https://www.okx.com/api/v5/market/candles?instId={inst_id}&bar=4H&limit=100", timeout=3.5)
        if r_4h.status_code == 200:
            c4h = r_4h.json().get("data", [])
            if len(c4h) >= 15:
                rsi_4h = calculate_wilder_rsi([float(c[4]) for c in reversed(c4h)])
    except Exception:
        pass

    # 3. Bougies 1D (RSI 1D + ATR 14j + Perf 7j + Maturité cotation)
    try:
        r_1d = session.get(f"https://www.okx.com/api/v5/market/candles?instId={inst_id}&bar=1D&limit=100", timeout=3.5)
        if r_1d.status_code == 200:
            c1d = r_1d.json().get("data", [])
            listing_days_observed = len(c1d)
            if len(c1d) >= 15:
                chrono_1d = list(reversed(c1d))
                closes_1d = [float(c[4]) for c in chrono_1d]
                rsi_1d = calculate_wilder_rsi(closes_1d)
                atr_14d_pct = calculate_atr_pct(chrono_1d, period=14)
                if len(closes_1d) >= 8 and closes_1d[-8] > 0:
                    pnl_7d_pct = ((closes_1d[-1] - closes_1d[-8]) / closes_1d[-8]) * 100.0
    except Exception:
        pass

    alpha_7d = pnl_7d_pct - btc_pnl_7d

    # 4. Funding Rate 8h (OKX Swap)
    try:
        r_fr = session.get(f"https://www.okx.com/api/v5/public/funding-rate?instId={sym}-USDT-SWAP", timeout=2.5)
        if r_fr.status_code == 200:
            fr_data = r_fr.json().get("data", [])
            if fr_data:
                funding_8h = float(fr_data[0].get("fundingRate", 0.0)) * 100.0
    except Exception:
        pass

    # --- SCORING DOCTRINAL SSOT v4.3.2 (0 à 100) ---
    trade_plan = None
    if listing_days_observed < 25:
        opportunity_type = f"🆕 LISTING RÉCENT (<25j : {listing_days_observed}j)"
        score = 20.0
    elif pnl_24h <= -12.0:
        opportunity_type = "⛔ VERROU ANTI-KRACH 24H"
        score = 15.0
    elif atr_14d_pct > 25.0:
        opportunity_type = f"🌪️ HYPER-VOLATILITÉ (ATR {atr_14d_pct:.0f}% > 25%)"
        score = 22.0
    elif rsi_4h >= 65.0:
        opportunity_type = "⚠️ SURCHAUFFE RSI 4H"
        score = 25.0
    else:
        confirmed_reversal = (rsi_1d <= 35.0) and (alpha_24h >= 3.0) and (alpha_7d >= -18.0)
        is_dip_setup = (35.0 <= rsi_4h <= 52.0) and (rsi_1d <= 48.0) and (alpha_7d >= -8.0 or confirmed_reversal)
        is_momentum_setup = (50.0 <= rsi_4h < 65.0) and (alpha_24h >= 1.5) and (alpha_7d >= -2.0)

        if is_dip_setup and rsi_1h > 68.0:
            opportunity_type = "⏳ SURCHAUFFE 1H (>68 — Attendre Pullback)"
            rsi_score = 48.0
        elif is_dip_setup and rsi_1h >= 55.0:
            opportunity_type = "🎯 REBOND SUPPORT (Buy Limit Pullback -2.5%)"
            rsi_score = 74.0
        elif is_dip_setup:
            opportunity_type = "🎯 REBOND SUR SUPPORT (Dip Buyer)"
            rsi_score = 88.0 - abs(rsi_4h - 42.0) * 1.2
        elif is_momentum_setup:
            opportunity_type = "🚀 MOMENTUM ALPHA"
            rsi_score = 84.0 - abs(rsi_4h - 56.0) * 1.0
        elif (35.0 <= rsi_4h <= 52.0) and (alpha_7d < -8.0):
            opportunity_type = f"📉 SOUS-PERF. 7J (α 7j: {alpha_7d:+.1f}%)"
            rsi_score = 42.0
        else:
            opportunity_type = "📉 CHUTE LIBRE (RSI 4H < 35)" if rsi_4h < 35.0 else "NEUTRE"
            rsi_score = 38.0

        # Pilier Microstructure / Funding (25%)
        if funding_8h > 0.03:
            funding_score = 20.0
        elif funding_8h < -0.04 and rsi_4h < 40.0:
            funding_score = 35.0  # Verrou Anti-Capitulation
        elif -0.025 <= funding_8h <= 0.015:
            funding_score = 85.0 + (10.0 if funding_8h < -0.005 else 0.0)
        else:
            funding_score = 60.0

        # Pilier Alpha Relatif 24h & 7j (30%)
        alpha_score = max(10.0, min(95.0, 55.0 + (alpha_24h * 3.0) + (alpha_7d * 0.9)))

        # Bonus / Malus profondeur de liquidité (carnet OKX)
        liq_adj = 3.0 if vol_usd >= 25_000_000 else (-5.0 if vol_usd < 4_000_000 else 0.0)

        raw_score = (0.45 * rsi_score) + (0.25 * funding_score) + (0.30 * alpha_score) + liq_adj
        score = round(max(0.0, min(98.0, raw_score)), 1)

        # Calibration Risk-Parity (SL = 1.8x ATR 14j borné entre 14% et 17%)
        if last_px > 0 and score >= 68.0:
            sl_pct = round(max(14.0, min(17.0, atr_14d_pct * 1.8)), 1)
            alloc_eur = round(max_risk_eur / (sl_pct / 100.0), 2)
            discount_pct = 0.025 if rsi_1h >= 55.0 else (0.015 if rsi_1h > 48.0 else 0.005)
            entry_usdt = round(last_px * (1.0 - discount_pct), 6)
            sl_usdt = round(entry_usdt * (1.0 - sl_pct / 100.0), 6)
            tp1_usdt = round(entry_usdt * 1.22, 6)
            tp2_usdt = round(entry_usdt * 1.50, 6)
            trade_plan = {
                "allocation_eur": alloc_eur,
                "max_risk_eur": max_risk_eur,
                "sl_pct": sl_pct,
                "entry_limit_usdc": entry_usdt,
                "stop_loss_usdc": sl_usdt,
                "tp1_usdc": tp1_usdt,
                "tp2_usdc": tp2_usdt,
                "entry_limit_eur": round(entry_usdt * usd_eur_rate, 6),
                "stop_loss_eur": round(sl_usdt * usd_eur_rate, 6),
                "tp1_eur": round(tp1_usdt * usd_eur_rate, 6),
                "tp2_eur": round(tp2_usdt * usd_eur_rate, 6),
            }

    enriched = dict(candidate)
    enriched.update({
        "last_price_eur": round(last_px * usd_eur_rate, 6),
        "pnl_7d_pct": round(pnl_7d_pct, 2),
        "alpha_24h_pct": round(alpha_24h, 2),
        "alpha_7d_pct": round(alpha_7d, 2),
        "rsi_1h": rsi_1h,
        "rsi_4h": rsi_4h,
        "rsi_1d": rsi_1d,
        "atr_14d_pct": atr_14d_pct,
        "funding_8h_pct": round(funding_8h, 4),
        "opportunity_type": opportunity_type,
        "speculative_score": score,
        "trade_plan": trade_plan,
    })
    return enriched


def get_dynamic_speculative_candidates(top_n=15, min_volume_usd=1_500_000, force_refresh=False):
    """Génère le Top 15 dynamique selon la doctrine SSOT v4.3.2 (cache 15 min)."""
    global _DISCOVERY_CACHE
    now = time.time()
    if not force_refresh and (now - _DISCOVERY_CACHE["timestamp"]) < CACHE_TTL_SECONDS:
        if _DISCOVERY_CACHE["candidates"]:
            return _DISCOVERY_CACHE["candidates"], _DISCOVERY_CACHE["symbols"]

    logging.info("🔍 Démarrage du Moteur de Découverte Dynamique (SSOT v4.3.2)...")
    session = get_http_session()
    try:
        exclusions = get_portfolio_exclusions()
        usd_eur_rate = get_usd_to_eur_rate(session)
        btc_pnl_7d = fetch_btc_7d_pnl(session)

        raw_tickers = fetch_okx_liquid_spot_tickers(session, min_volume_usd=min_volume_usd)
        btc_pnl_24h = 0.0
        for t in raw_tickers:
            if t["symbol"] == "BTC":
                btc_pnl_24h = t["pnl_24h_pct"]
                break

        eligible_pool = [t for t in raw_tickers if t["symbol"] not in exclusions]
        logging.info(
            f"📊 {len(raw_tickers)} paires liquides (BTC 24h: {btc_pnl_24h:+.2f}%, 7j: {btc_pnl_7d:+.2f}%) "
            f"➔ {len(eligible_pool)} éligibles."
        )

        if not eligible_pool:
            fallback_syms = ["APT", "SEI", "TIA", "AAVE", "INJ", "ENA", "JUP", "KAS"]
            eligible_pool = [
                {"symbol": s, "inst_id": f"{s}-USDT", "exchange": "OKX", "last_price": 0.0, "volume_24h_usd": 25e6, "pnl_24h_pct": 0.0}
                for s in fallback_syms if s not in exclusions
            ]

        pool_to_scan = sorted(eligible_pool, key=lambda x: x["volume_24h_usd"], reverse=True)[:45]
        enriched_candidates = []
        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = {
                executor.submit(
                    fetch_token_tech_micro_metrics, session, cand, btc_pnl_24h, btc_pnl_7d, usd_eur_rate
                ): cand
                for cand in pool_to_scan
            }
            for future in as_completed(futures):
                try:
                    enriched_candidates.append(future.result())
                except Exception:
                    pass
    finally:
        session.close()

    enriched_candidates.sort(key=lambda x: x["speculative_score"], reverse=True)
    final_candidates = enriched_candidates[:top_n]
    final_symbols = [c["symbol"] for c in final_candidates]

    _DISCOVERY_CACHE["timestamp"] = now
    _DISCOVERY_CACHE["candidates"] = final_candidates
    _DISCOVERY_CACHE["symbols"] = final_symbols
    logging.info(f"✅ Découverte terminée : {len(final_candidates)} pépites ({', '.join(final_symbols[:6])}...)")
    return final_candidates, final_symbols


if __name__ == "__main__":
    print("=" * 130)
    print("🚀 TEST MOTEUR DE DÉCOUVERTE DYNAMIQUE (SSOT v4.3.2 — ANTI-VOLATILITÉ, ALPHA 7J & MATURITÉ)")
    print("=" * 130)
    candidates, symbols = get_dynamic_speculative_candidates(top_n=15, min_volume_usd=1_500_000, force_refresh=True)
    print(f"\n🎯 TOP {len(candidates)} CANDIDATS : {', '.join(symbols)}\n")
    print(
        f"{'SYM':<7} | {'SCORE':<5} | {'PRIX ($)':<10} | {'24H':<7} | {'7J':<7} | "
        f"{'α 7J':<7} | {'RSI 1H/4H/1D':<13} | {'ATR14':<6} | {'FUNDING':<9} | {'PROFIL'}"
    )
    print("-" * 130)
    for c in candidates:
        px_s = f"{c['last_price']:.4f}" if c['last_price'] < 10 else f"{c['last_price']:.2f}"
        rsi_s = f"{c['rsi_1h']:.0f}/{c['rsi_4h']:.0f}/{c['rsi_1d']:.0f}"
        print(
            f"{c['symbol']:<7} | {c['speculative_score']:<5.1f} | {px_s:<10} | {c['pnl_24h_pct']:+6.1f}% | "
            f"{c['pnl_7d_pct']:+6.1f}% | {c['alpha_7d_pct']:+6.1f}% | {rsi_s:<13} | {c['atr_14d_pct']:>4.1f}% | "
            f"{c['funding_8h_pct']:+7.4f}% | {c['opportunity_type']}"
        )
    print("=" * 130)
