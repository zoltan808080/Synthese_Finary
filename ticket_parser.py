#!/usr/bin/env python3
"""
Parseur déterministe des Tickets d'Ordres générés par Gemini (ticket_parser.py v1.0.0).
Permet de coller un ticket texte (Crypto ou Actions) pour pré-remplir automatiquement
les formulaires d'ajout de position dans dashboard.py et equity_dashboard.py.
"""

from __future__ import annotations

import re


def _extract_first_float(text: str) -> float | None:
    if not text:
        return None
    m = re.search(r"(\d[\d\s\u00a0]*[.,]?\d*)", text)
    if not m:
        return None
    raw = m.group(1).replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        return float(raw)
    except ValueError:
        return None


def _extract_eur_price(line: str) -> float | None:
    """Extrait prioritairement le prix en EUR d'une ligne contenant potentiellement $ et €."""
    if not line:
        return None
    # Chercher d'abord un nombre suivi de € (ex: "2.3575 €" ou "52,50 €")
    m_eur = re.search(r"(\d[\d\s\u00a0]*[.,]?\d*)\s*€", line)
    if m_eur:
        raw = m_eur.group(1).replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            return float(raw)
        except ValueError:
            pass
    return _extract_first_float(line)


def parse_crypto_ticket(raw_text: str) -> dict:
    """
    Parse un ticket d'ordre Crypto (format advisor_speculative.md) :
    - Token & Exchange : SYMBOLE (OKX | KRAKEN)
    - Allocation Cible : 155,00 €
    - Prix Entrée Max  : X.XXXX $ (OKX) / X.XXXX € (BDD)
    - Stop-Loss (SL)   : X.XXXX $ / X.XXXX €
    - Objectif TP1     : X.XXXX $ / X.XXXX €
    - Objectif TP2     : X.XXXX $ / X.XXXX €
    """
    res = {
        "symbol": "",
        "exchange": "OKX",
        "amount_eur": 160.0,
        "price_entry": 0.0,
        "sl_price": 0.0,
        "tp1_price": 0.0,
        "tp2_price": 0.0,
    }
    if not raw_text:
        return res

    for line in raw_text.splitlines():
        clean = line.replace("│", "").replace("|", "").strip()
        low = clean.lower()

        if "token" in low and ":" in clean:
            val = clean.split(":", 1)[1].strip()
            m_sym = re.match(r"([A-Za-z0-9]+)", val)
            if m_sym:
                res["symbol"] = m_sym.group(1).upper()
            if "KRAKEN" in val.upper():
                res["exchange"] = "KRAKEN"
            elif "OKX" in val.upper():
                res["exchange"] = "OKX"

        elif "allocation" in low and ":" in clean:
            v = _extract_eur_price(clean.split(":", 1)[1])
            if v and v > 0:
                res["amount_eur"] = round(v, 2)

        elif ("prix entr" in low or "prix limite" in low) and ":" in clean:
            v = _extract_eur_price(clean.split(":", 1)[1])
            if v and v > 0:
                res["price_entry"] = round(v, 6)

        elif "stop-loss" in low and ":" in clean:
            v = _extract_eur_price(clean.split(":", 1)[1])
            if v and v > 0:
                res["sl_price"] = round(v, 6)

        elif "tp1" in low and ":" in clean:
            v = _extract_eur_price(clean.split(":", 1)[1])
            if v and v > 0:
                res["tp1_price"] = round(v, 6)

        elif "tp2" in low and ":" in clean:
            v = _extract_eur_price(clean.split(":", 1)[1])
            if v and v > 0:
                res["tp2_price"] = round(v, 6)

    if res["price_entry"] > 0:
        if res["tp1_price"] <= 0:
            res["tp1_price"] = round(res["price_entry"] * 1.22, 6)
        if res["tp2_price"] <= 0:
            res["tp2_price"] = round(res["price_entry"] * 1.50, 6)
        if res["sl_price"] <= 0:
            res["sl_price"] = round(res["price_entry"] * 0.85, 6)

    return res


def parse_equity_ticket(raw_text: str) -> dict:
    """
    Parse un ticket d'ordre Bourse (format equity_advisor_speculative.md) :
    - Établissement : CTO BOURSOBANK | CTO LCL (0985W)
    - Titre / Ticker: Baidu Inc. (BIDU)
    - Code ISIN     : US0567521085
    - Quantité/Mont.: 16 titres (~840 €)
    - Prix Limite   : ~52,50 € / 59,39 $
    - TP1 / SL Cible: TP1: 64,05 € (+22%) | SL: 46,20 € (-12%)
    """
    res = {
        "symbol": "",
        "yahoo_ticker": "",
        "isin": "",
        "account": "ORD DE SENANT",
        "quantity": 0.0,
        "amount_eur": 0.0,
        "price_entry": 0.0,
        "tp1_price": 0.0,
        "sl_price": 0.0,
    }
    if not raw_text:
        return res

    for line in raw_text.splitlines():
        clean = line.replace("│", "").strip()
        low = clean.lower()

        if "établissement" in low or "etablissement" in low:
            val = clean.split(":", 1)[1].strip() if ":" in clean else ""
            if "BOURSO" in val.upper():
                res["account"] = "CT DEPOT Bourse"
            elif "LCL" in val.upper():
                res["account"] = "ORD DE SENANT"

        elif ("titre" in low or "ticker" in low) and ":" in clean:
            val = clean.split(":", 1)[1].strip().strip("|").strip()
            m_tkr = re.search(r"\(([A-Za-z0-9.\-^]+)\)", val)
            if m_tkr:
                res["yahoo_ticker"] = m_tkr.group(1).upper()
                res["symbol"] = val[:m_tkr.start()].strip()
            else:
                res["symbol"] = val

        elif "isin" in low and ":" in clean:
            val = clean.split(":", 1)[1].strip()
            m_isin = re.search(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\b", val.upper())
            if m_isin:
                res["isin"] = m_isin.group(1)

        elif ("quantit" in low or "montant" in low) and ":" in clean:
            val = clean.split(":", 1)[1]
            m_qty = re.search(r"(\d+[.,]?\d*)\s*(?:titres?|actions?|parts?)", val, re.IGNORECASE)
            if m_qty:
                res["quantity"] = float(m_qty.group(1).replace(",", "."))
            amt = _extract_eur_price(val)
            if amt and amt > 0:
                res["amount_eur"] = round(amt, 2)

        elif "prix limite" in low and ":" in clean:
            val = clean.split(":", 1)[1]
            v = _extract_eur_price(val)
            if v and v > 0:
                res["price_entry"] = round(v, 4)

        elif "tp1" in low and "sl" in low and ":" in clean:
            m_tp1 = re.search(r"TP1\s*:\s*([^|]+)", clean, re.IGNORECASE)
            m_sl = re.search(r"SL\s*:\s*([^|]+)", clean, re.IGNORECASE)
            if m_tp1:
                v_tp1 = _extract_eur_price(m_tp1.group(1))
                if v_tp1 and v_tp1 > 0:
                    res["tp1_price"] = round(v_tp1, 4)
            if m_sl:
                v_sl = _extract_eur_price(m_sl.group(1))
                if v_sl and v_sl > 0:
                    res["sl_price"] = round(v_sl, 4)

    if res["price_entry"] > 0:
        if res["quantity"] <= 0 and res["amount_eur"] > 0:
            res["quantity"] = round(res["amount_eur"] / res["price_entry"], 4)
        if res["amount_eur"] <= 0 and res["quantity"] > 0:
            res["amount_eur"] = round(res["quantity"] * res["price_entry"], 2)
        if res["tp1_price"] <= 0:
            res["tp1_price"] = round(res["price_entry"] * 1.22, 4)
        if res["sl_price"] <= 0:
            res["sl_price"] = round(res["price_entry"] * 0.88, 4)

    return res


def compute_sl_tp1_progress(live_price: float, sl_price: float, tp1_price: float) -> float:
    """Retourne la position normalisée [0.0 .. 100.0] du cours live entre SL (0%) et TP1 (100%)."""
    if live_price <= 0 or sl_price <= 0 or tp1_price <= sl_price:
        return 50.0
    ratio = (live_price - sl_price) / (tp1_price - sl_price)
    return round(max(0.0, min(100.0, ratio * 100.0)), 1)
