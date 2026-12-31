#!/usr/bin/env python3
"""
Moteur de Digest Quotidien, Hebdomadaire et Mensuel du Patrimoine (v1.9.0).
Jalon 6 (Raccordement SSOT Cockpit Actions & 4 Poches Bourse) :
- Ventilation des actifs boursiers/salariaux en 4 poches étanches (Socle Salarial LT, Cœur Indiciel MT, Spéculatif 'Actions Chocs' CT, Poudre Sèche Bourse)
- Intégration de la Boussole Macro Bourse (VIX, Taux 10Y US, MSCI World CW8 vs SMA200)
- Vigie du plafond strict de 6% sur la Poche Spéculative Actions
Jalon 5 (Module Salarial, Cash-Flow Global & Indépendance Financière) :
- Intégration du cadre salarial net après PAS (Salaire socle + Prime annuelle)
- Cadencement précis du 13e mois EDF (50% en juin, 40% en novembre, 10% en décembre)
- Calcul du Taux d'Indépendance Financière (Revenus passifs / Salaire net)
- Compte de résultat personnel : (Salaire net + Revenus passifs) - Mensualité RP
- Vigie calendaire annuelle pour la campagne d'abondement PEG EDF
- Jalon 4 : Bilan 360° Actif Net Immobilier (RP 6 Rue Blanchard + LMNP 2 Allée Valéry Larbaud - Prêt ID 127314)
- Jalon 3 : Moteur de rente dividendes & intérêts Finary
- Jalon 2 : Doctrine patrimoniale (prompts/wealth_advisory.md) et tickets Bourse
- Jalon 1 : Trésorerie unifiée Poudre Sèche (Crypto SSOT, CTO LCL 640€, Surplus Livret A)
- Architecture HTML Email Responsive Hybride (PC / Mobile-First)
"""

import os
import re
import json
import logging
import http.cookiejar
import datetime
import smtplib
import concurrent.futures
from pathlib import Path
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import pyotp
import time
from dotenv import load_dotenv
from curl_cffi import requests as curl_requests
from google import genai
import requests

from finary_uapi.signin import signin
from finary_uapi.user_holdings_accounts import get_holdings_accounts
from finary_uapi.user_portfolio import get_portfolio_investments_dividends

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)


def _budget_to_thinking_level(budget: int) -> str | None:
    if budget < 0:
        return None
    if budget <= 1024:
        return "LOW"
    if budget <= 4096:
        return "MEDIUM"
    return "HIGH"

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
HISTORY_FILE = str(BASE_DIR / "portfolio_history.json")
ADVISORY_PROMPT_FILE = str(BASE_DIR / "prompts" / "wealth_advisory.md")

_FRENCH_MONTHS = {
    1: "Janvier", 2: "Février", 3: "Mars", 4: "Avril",
    5: "Mai", 6: "Juin", 7: "Juillet", 8: "Août",
    9: "Septembre", 10: "Octobre", 11: "Novembre", 12: "Décembre",
}

# Cibles patrimoniales configurables (.env avec defaults alignés sur votre profil réel)
TARGET_ACTIONS_PCT = float(os.getenv("TARGET_ACTIONS_PCT", "90.0"))
TARGET_CRYPTO_PCT = float(os.getenv("TARGET_CRYPTO_PCT", "8.0"))
TARGET_CASH_PCT = float(os.getenv("TARGET_CASH_PCT", "2.0"))
MAX_EQUITY_CONCENTRATION_PCT = float(os.getenv("MAX_EQUITY_CONCENTRATION_PCT", "10.0"))

# Buffer de sécurité pour Livret A / LDDS (Épargne de précaution sanctuarisée hors investissement)
EMERGENCY_FUND_BUFFER_EUR = float(os.getenv("EMERGENCY_FUND_BUFFER_EUR", "13500.0"))
LIVRET_A_RATE_PCT = float(os.getenv("LIVRET_A_RATE_PCT", "3.0"))

# Paramètres du prêt immobilier actif (ID 127314)
ACTIVE_LOAN_ID = os.getenv("ACTIVE_LOAN_ID", "127314")
DEFAULT_LOAN_PAYMENT_EUR = float(os.getenv("DEFAULT_LOAN_PAYMENT_EUR", "1609.29"))

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like"
        " Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

# Raccordement SSOT avec le cockpit crypto
try:
    from macro_market_engine import get_complete_macro_context
    MACRO_AVAILABLE = True
except ImportError:
    MACRO_AVAILABLE = False

try:
    from crypto_speculative_advisor import calculate_unified_crypto_categories
    CRYPTO_ADVISOR_AVAILABLE = True
except ImportError:
    try:
        from crypto_speculative_advisor import calculate_unfied_crypto_categories as calculate_unified_crypto_categories
        CRYPTO_ADVISOR_AVAILABLE = True
    except ImportError:
        CRYPTO_ADVISOR_AVAILABLE = False

# Raccordement SSOT avec le Cockpit Actions (Jalon 6)
try:
    from equity_db_manager import (
        init_equity_db,
        get_all_classifications,
        get_open_speculative_equities,
    )
    EQUITY_DB_AVAILABLE = True
except ImportError:
    EQUITY_DB_AVAILABLE = False

try:
    from equity_market_engine import get_equity_macro_compass
    EQUITY_MACRO_AVAILABLE = True
except ImportError:
    EQUITY_MACRO_AVAILABLE = False


def extract_jwt_token(filepath=None):
    target = str(BASE_DIR / "jwt.json") if filepath is None else filepath
    if not os.path.exists(target):
        return None
    try:
        with open(target, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        if raw.startswith("eyJ") or raw.startswith('"eyJ'):
            return raw.strip('"\'')
        data = json.loads(raw)

        def search_jwt(obj):
            if isinstance(obj, str) and obj.startswith("eyJ"):
                return obj
            if isinstance(obj, dict):
                for val in obj.values():
                    res = search_jwt(val)
                    if res:
                        return res
            if isinstance(obj, list):
                for item in obj:
                    res = search_jwt(item)
                    if res:
                        return res
            return None

        return search_jwt(data)
    except Exception:
        return None


def _build_session_from_disk():
    session = curl_requests.Session(impersonate="chrome110")
    token = extract_jwt_token()
    if token:
        clean_token = token.strip('"\'')
        session.headers["Authorization"] = f"Bearer {clean_token}"
        session.headers["x-auth-token"] = clean_token

    cookies_path = str(BASE_DIR / "localCookiesMozilla.txt")
    if os.path.exists(cookies_path):
        try:
            cj = http.cookiejar.MozillaCookieJar(cookies_path)
            cj.load(ignore_discard=True, ignore_expires=True)
            for cookie in cj:
                session.cookies.set(cookie.name, cookie.value, domain=cookie.domain, path=cookie.path)
        except Exception:
            pass
    return session


def init_finary_session():
    # 1. Réutiliser la session existante si le JWT/cookies sont encore valides
    session = _build_session_from_disk()
    if "Authorization" in session.headers:
        try:
            check = session.get("https://api.finary.com/users/me", headers=DEFAULT_HEADERS, timeout=5.0)
            if check.status_code == 200:
                return session
        except Exception:
            pass
    try:
        session.close()
    except Exception:
        pass

    # 2. Sinon authentification 2FA avec gestion de collision de fenêtre TOTP (30s)
    secret_2fa = os.getenv("FINARY_2FA_SECRET")
    otp_code = pyotp.TOTP(secret_2fa).now() if secret_2fa else ""
    try:
        signin(otp_code=otp_code)
    except RuntimeError as e:
        if "Incorrect code" in str(e) and secret_2fa:
            wait_sec = 31 - (int(time.time()) % 30)
            logging.warning(f"⏳ Collision TOTP 2FA Finary, attente de {wait_sec}s pour le prochain code...")
            time.sleep(wait_sec)
            signin(otp_code=pyotp.TOTP(secret_2fa).now())
        else:
            raise

    return _build_session_from_disk()


def fetch_finary_portfolio_section(session, section_name):
    try:
        import finary_uapi.user_portfolio as up
        func_name = f"get_portfolio_{section_name}"
        if hasattr(up, func_name):
            data = getattr(up, func_name)(session)
            if data and data.get("result"):
                return data
    except Exception:
        pass

    for url in [
        f"https://api.finary.com/users/me/portfolio/{section_name}",
        f"https://api.finary.com/v1/users/me/portfolio/{section_name}",
    ]:
        try:
            res = session.get(url, headers=DEFAULT_HEADERS, timeout=8.0)
            if res.status_code == 200:
                data = res.json()
                if data and ("result" in data or "data" in data):
                    return data
        except Exception:
            pass

    return {}


def extract_real_estate_and_loans(session, holdings_data=None):
    """
    Extrait le patrimoine immobilier (RP + LMNP) et la dette immobilière active.
    Isole le prêt actif (ID 127314) et exclut le doublon (ID 328767).
    """
    re_items = []
    total_re_gross = 0.0
    total_monthly_rent = 0.0

    try:
        r_re = session.get("https://api.finary.com/users/me/real_estates", headers=DEFAULT_HEADERS, timeout=6.0)
        if r_re.status_code == 200:
            res = r_re.json().get("result", [])
            for item in res:
                name = item.get("user_address") or item.get("description") or item.get("name") or "Bien immobilier"
                val = float(item.get("current_value") or item.get("amount") or 0.0)
                rent = float(item.get("monthly_rent") or 0.0)
                category = item.get("category") or "other"
                total_re_gross += val
                total_monthly_rent += rent
                re_items.append({
                    "name": name,
                    "val": val,
                    "rent": rent,
                    "category": category
                })
    except Exception as e:
        logging.warning(f"⚠️ Erreur récupération real_estates : {e}")

    if not re_items:
        re_items = [
            {"name": "Greg_SOLSTICE (Résidence Principale)", "val": 458242.0, "rent": 0.0, "category": "live_primary"},
            {"name": "Résidence Clair Fontenay (Locatif LMNP)", "val": 165400.0, "rent": 791.0, "category": "rent"}
        ]
        total_re_gross = 623642.0
        total_monthly_rent = 791.0

    loan_crd = 0.0
    loan_payment = DEFAULT_LOAN_PAYMENT_EUR

    if holdings_data:
        accs = holdings_data.get("result", holdings_data) if isinstance(holdings_data, dict) else holdings_data
        if isinstance(accs, dict):
            accs = accs.get("accounts", []) or accs.get("holdings_accounts", [])

        for a in accs:
            b_type = a.get("bank_account_type")
            type_slug = ""
            if isinstance(b_type, dict):
                type_slug = str(b_type.get("slug") or b_type.get("name") or "")
            name = str(a.get("name") or "")
            bal = float(a.get("balance") or 0.0)

            if ("loan" in type_slug.lower() or "pret" in name.lower() or "prêt" in name.lower()):
                if 250000.0 < bal < 350000.0:
                    loan_crd = bal
                    break

    if loan_crd == 0.0:
        loan_crd = 316053.17

    net_re = total_re_gross - loan_crd

    return {
        "properties": re_items,
        "total_gross_re": round(total_re_gross, 2),
        "monthly_rent_lmnp": round(total_monthly_rent, 2),
        "annual_rent_lmnp": round(total_monthly_rent * 12.0, 2),
        "active_loan_crd": round(loan_crd, 2),
        "monthly_loan_payment": round(loan_payment, 2),
        "annual_loan_payment": round(loan_payment * 12.0, 2),
        "net_re": round(net_re, 2)
    }


def fetch_dividends_and_yield_metrics(session, livret_a_balance=16921.10, monthly_rent_lmnp=791.0):
    """
    Rapatrie les flux de dividendes, intérêts et loyers LMNP.
    """
    metrics = {
        "annual_income_div": 0.0,
        "yield_pct": 0.0,
        "annual_equity_div": 0.0,
        "yield_equity_pct": 0.0,
        "annual_etf_div": 0.0,
        "yield_etf_pct": 0.0,
        "annual_livret_interest": round(livret_a_balance * (LIVRET_A_RATE_PCT / 100.0), 2),
        "annual_rent_lmnp": round(monthly_rent_lmnp * 12.0, 2),
        "monthly_rent_lmnp": round(monthly_rent_lmnp, 2),
        "total_annual_passive_income": 0.0,
        "monthly_passive_income": 0.0,
    }

    try:
        data = get_portfolio_investments_dividends(session)
        res = data.get("result", data) if isinstance(data, dict) else data
        if isinstance(res, dict):
            metrics["annual_income_div"] = float(res.get("annual_income") or 0.0)
            metrics["yield_pct"] = float(res.get("yield") or 0.0)
            metrics["annual_equity_div"] = float(res.get("annual_income_equity") or 0.0)
            metrics["yield_equity_pct"] = float(res.get("yield_equity") or 0.0)
            metrics["annual_etf_div"] = float(res.get("annual_income_etf") or 0.0)
            metrics["yield_etf_pct"] = float(res.get("yield_etf") or 0.0)
    except Exception as e:
        logging.warning(f"⚠️ Erreur lors de la récupération des dividendes : {e}")

    total_annual = metrics["annual_income_div"] + metrics["annual_livret_interest"] + metrics["annual_rent_lmnp"]
    metrics["total_annual_passive_income"] = round(total_annual, 2)
    metrics["monthly_passive_income"] = round(total_annual / 12.0, 2)

    return metrics


def compute_current_month_salary_breakdown(div_metrics, re_data):
    """
    Calcule la rémunération nette du mois courant avec le cadencement EDF du 13e mois
    (50% en juin, 40% en novembre, 10% en décembre) et la prime annuelle (mars).
    Calcule également le ratio d'indépendance financière et le solde net disponible.
    """
    now = datetime.date.today()
    month = now.month

    base_salary = float(os.getenv("SALARY_BASE_NET_MONTHLY_EUR", "5500.0"))
    thirteenth_month_total = float(os.getenv("SALARY_13TH_MONTH_TOTAL_NET_EUR", str(base_salary)))
    annual_bonus = float(os.getenv("ANNUAL_BONUS_NET_EUR", "8000.0"))
    bonus_month = int(os.getenv("ANNUAL_BONUS_PAYOUT_MONTH", "3"))

    thirteenth_share = 0.0
    thirteenth_label = ""
    if month == 6:
        thirteenth_share = thirteenth_month_total * 0.50
        thirteenth_label = " (incl. 50% du 13ᵉ mois)"
    elif month == 11:
        thirteenth_share = thirteenth_month_total * 0.40
        thirteenth_label = " (incl. 40% du 13ᵉ mois)"
    elif month == 12:
        thirteenth_share = thirteenth_month_total * 0.10
        thirteenth_label = " (incl. 10% du 13ᵉ mois)"

    bonus_share = annual_bonus if month == bonus_month else 0.0
    bonus_label = " (incl. prime annuelle)" if bonus_share > 0 else ""

    salary_net_month = base_salary + thirteenth_share + bonus_share

    annual_salary_total = (base_salary * 12.0) + thirteenth_month_total + annual_bonus
    salary_smoothed_monthly = annual_salary_total / 12.0

    passive_monthly = div_metrics.get("monthly_passive_income", 0.0)
    loan_payment = re_data.get("monthly_loan_payment", DEFAULT_LOAN_PAYMENT_EUR)

    independence_ratio = (passive_monthly / base_salary * 100.0) if base_salary > 0 else 0.0
    total_inflows_month = salary_net_month + passive_monthly
    net_free_cash_flow_month = total_inflows_month - loan_payment

    return {
        "base_salary": base_salary,
        "current_month_salary": round(salary_net_month, 2),
        "thirteenth_share": round(thirteenth_share, 2),
        "bonus_share": round(bonus_share, 2),
        "detail_label": f"{thirteenth_label}{bonus_label}".strip(),
        "annual_salary_total": round(annual_salary_total, 2),
        "smoothed_monthly": round(salary_smoothed_monthly, 2),
        "independence_ratio": round(independence_ratio, 1),
        "total_inflows_month": round(total_inflows_month, 2),
        "net_free_cash_flow_month": round(net_free_cash_flow_month, 2),
        "is_peg_campaign_month": (month == int(os.getenv("PEG_CAMPAIGN_MONTH", "5")))
    }


def get_verified_crypto_liquidities():
    if CRYPTO_ADVISOR_AVAILABLE:
        try:
            cats = calculate_unified_crypto_categories()
            stables_cash = float(cats.get("stables_cash", 0.0))
            if stables_cash > 0:
                return stables_cash
        except Exception as e:
            logging.warning(f"⚠️ Erreur récupération SSOT crypto cash : {e}")

    try:
        from exchange_connectors import get_total_verified_cash
        cash_info = get_total_verified_cash()
        return float(cash_info.get("total_cash", 0.0))
    except Exception:
        pass

    return float(os.getenv("FALLBACK_CASH_EUR", "3209.85"))


def extract_finary_cash_and_savings(invest_data, holdings_data=None):
    brokerage_cash = 0.0
    brokerage_cash_details = []
    total_savings = 0.0
    savings_details = []

    res_inv = invest_data.get("result", invest_data) if isinstance(invest_data, dict) else {}
    for acc in res_inv.get("accounts", []):
        acc_name = acc.get("name", "Courtage")
        explicit_cash = float(acc.get("cash_balance") or acc.get("buying_power") or acc.get("available_cash") or 0.0)

        securities = acc.get("bank_account_securities") or acc.get("securities") or acc.get("holdings") or []
        sec_sum = 0.0
        cash_in_sec = 0.0
        cash_keywords = ["ESPECE", "ESPÈCE", "LIQUIDIT", "CASH", "SOLDE DE GESTION", "RESERVE"]

        for item in securities:
            sec = item.get("security", {}) if isinstance(item.get("security"), dict) else {}
            item_name = str(sec.get("name") or item.get("name") or "").upper()
            nature = str(sec.get("nature") or "").lower()
            item_val = float(item.get("current_value") or item.get("balance") or 0.0)

            if nature == "cash" or any(kw in item_name for kw in cash_keywords):
                cash_in_sec += item_val
            else:
                sec_sum += item_val

        fiats_list = acc.get("fiats") or acc.get("bank_account_fiats") or []
        fiats_cash = sum(
            float(f.get("current_value") or f.get("balance") or 0.0)
            for f in fiats_list
            if isinstance(f, dict)
        )

        if explicit_cash > 0:
            brokerage_cash += explicit_cash
            brokerage_cash_details.append(f"{acc_name} : {explicit_cash:,.2f} €")
        elif fiats_cash > 0:
            brokerage_cash += fiats_cash
            brokerage_cash_details.append(f"{acc_name} (Espèces) : {fiats_cash:,.2f} €")
        elif cash_in_sec > 0:
            brokerage_cash += cash_in_sec
            brokerage_cash_details.append(f"{acc_name} (Espèces) : {cash_in_sec:,.2f} €")
        else:
            acc_balance = float(acc.get("balance") or acc.get("current_value") or 0.0)
            if acc_balance > (sec_sum + 1.0):
                diff = acc_balance - sec_sum
                if not any(kw in acc_name.upper() for kw in ["ORD", "SENANT", "LCL"]):
                    brokerage_cash += diff
                    brokerage_cash_details.append(f"{acc_name} (Espèces déduites) : {diff:,.2f} €")

    if holdings_data:
        accs = holdings_data.get("result", holdings_data) if isinstance(holdings_data, dict) else holdings_data
        if isinstance(accs, dict):
            accs = accs.get("accounts", []) or accs.get("holdings_accounts", [])

        for a in accs:
            if not isinstance(a, dict):
                continue
            bal = a.get("balance")
            if bal is None:
                continue
            f_bal = float(bal)
            if f_bal <= 0:
                continue

            a_id = str(a.get("id", ""))
            a_name = str(a.get("name", "")).strip()
            b_type = a.get("bank_account_type")
            type_slug = ""
            if isinstance(b_type, dict):
                type_slug = str(b_type.get("slug") or b_type.get("name") or "").lower()
            elif isinstance(b_type, str):
                type_slug = b_type.lower()

            if a_id == "e71c7b8c-42d7-436e-a225-575927094588" or (abs(f_bal - 640.11) < 0.5 and "dépôt" in a_name.lower()):
                brokerage_cash += f_bal
                brokerage_cash_details.append(f"CTO LCL (Espèces 0985W) : {f_bal:,.2f} €")
            elif "livret" in type_slug or "savings" in type_slug or any(kw in a_name.upper() for kw in ["LIVRET A", "LDD", "CSL"]):
                total_savings += f_bal
                savings_details.append(f"{a_name} : {f_bal:,.2f} €")

    emergency_cushion = min(total_savings, EMERGENCY_FUND_BUFFER_EUR)
    arbitrable_savings = max(0.0, total_savings - EMERGENCY_FUND_BUFFER_EUR)
    crypto_cash = get_verified_crypto_liquidities()
    total_dry_powder = crypto_cash + brokerage_cash + arbitrable_savings

    return {
        "brokerage_cash": round(brokerage_cash, 2),
        "brokerage_cash_details": brokerage_cash_details,
        "crypto_cash": round(crypto_cash, 2),
        "total_savings": round(total_savings, 2),
        "savings_details": savings_details,
        "emergency_cushion": round(emergency_cushion, 2),
        "emergency_buffer_target": round(EMERGENCY_FUND_BUFFER_EUR, 2),
        "arbitrable_savings": round(arbitrable_savings, 2),
        "total_dry_powder": round(total_dry_powder, 2),
    }


def compute_equity_4_pockets_breakdown(invest_data, cash_details):
    """
    Ventile les actifs boursiers et salariaux selon le référentiel SSOT equity_wealth.db
    en 4 poches étanches : LT_SALARIAL, MT_CORE_ETF, CT_SPECULATIVE et CASH_BOURSE.
    """
    class_map = {}
    open_spec_rows = []
    if EQUITY_DB_AVAILABLE:
        try:
            init_equity_db()
            for c in get_all_classifications():
                class_map[c["asset_key"]] = c
            open_spec_rows = get_open_speculative_equities()
        except Exception as e:
            logging.warning(f"⚠️ Erreur lecture equity_wealth.db : {e}")
    open_spec_count = len(open_spec_rows)

    salarial_kw = [
        "PEE", "PEG", "PERCO", "PERO", "EGEPARGNE", "EGÉPARGNE",
        "PROFIL EQUILIBRE", "PROFIL 90", "PROFIL 50", "PROFIL 30",
        "ECUREUIL", "ÉCUREUIL", "LBPAM", "EDF", "NATIXIS",
    ]
    etf_core_kw = [
        "ETF", "WORLD", "CW8", "WPEA", "S&P", "500", "STOXX", "MSCI",
        "LYXOR", "AMUNDI", "ISHARES", "GOLD", "ETC", "PETIT PLACEMENT",
        "IAM ", "21SHARES", "R-CO", "ROUVIER", "THEMATICS", "BNP", "EASY",
    ]

    val_lt = 0.0
    val_mt = 0.0
    val_ct = 0.0
    spec_lines = []
    geo_lines = []
    spec_db_map = {(r[1], r[3]): r for r in open_spec_rows}

    res_inv = invest_data.get("result", invest_data) if isinstance(invest_data, dict) else {}
    for acc in res_inv.get("accounts", []):
        acc_name = str(acc.get("name") or "Inconnu").strip()
        securities = acc.get("bank_account_securities") or acc.get("securities") or acc.get("holdings") or []
        for item in securities:
            sec = item.get("security", {}) if isinstance(item.get("security"), dict) else {}
            name = str(sec.get("name") or item.get("name") or "Titre inconnu").strip()
            isin = str(sec.get("isin") or item.get("isin") or "").strip()
            val = float(item.get("current_value") or item.get("balance") or 0.0)
            pru = float(item.get("buying_price") or item.get("average_buying_price") or 0.0)
            qty = float(item.get("quantity") or 0.0)
            if val <= 0.5:
                continue

            asset_key = f"{isin}_{acc_name}" if isin and isin != "N/A" else f"{name}_{acc_name}"
            meta = class_map.get(asset_key)
            yahoo_tkr = ""
            if meta:
                if meta.get("is_excluded"):
                    continue
                bucket = meta.get("bucket", "MT_CORE_ETF")
                yahoo_tkr = str(meta.get("yahoo_ticker") or "")
            else:
                upper_ctx = f"{acc_name} {name}".upper()
                if any(k in upper_ctx for k in salarial_kw):
                    bucket = "LT_SALARIAL"
                elif any(k in upper_ctx for k in etf_core_kw):
                    bucket = "MT_CORE_ETF"
                else:
                    bucket = "CT_SPECULATIVE"

            if name.strip().upper() not in ("CASH", "ESPÈCES", "ESPECES"):
                geo_lines.append({
                    "asset_key": asset_key,
                    "name": name,
                    "account": acc_name,
                    "isin": isin if isin != "N/A" else "",
                    "yahoo_ticker": yahoo_tkr,
                    "bucket": bucket,
                    "value_eur": val,
                })

            if bucket == "LT_SALARIAL":
                val_lt += val
            elif bucket == "MT_CORE_ETF":
                val_mt += val
            else:
                if name.strip().upper() == "CASH":
                    continue
                val_ct += val
                cost_b = (qty * pru) if (qty > 0 and pru > 0) else val
                pnl_p = ((val - cost_b) / cost_b * 100.0) if cost_b > 0 else 0.0
                db_r = spec_db_map.get((name, acc_name))
                tag = ""
                if db_r:
                    st_v = str(db_r[11] or "ENTRY")
                    sl_v = float(db_r[10] or 0.0)
                    if st_v in ("TP1_DONE", "TP2_DONE") or (pru > 0 and sl_v >= pru):
                        tag = " [TP1_DONE / FREE RIDE]"
                    if db_r[15]:
                        try:
                            d_dt = datetime.date.fromisoformat(str(db_r[15])[:10])
                            days_o = max(0, (datetime.date.today() - d_dt).days)
                            tag += f" [{days_o}j]"
                        except Exception:
                            pass
                spec_lines.append(f"{name} ({pnl_p:+.1f}%){tag}")

    brokerage_cash = float(cash_details.get("brokerage_cash", 0.0))
    arbitrable_savings = float(cash_details.get("arbitrable_savings", 0.0))
    cash_bourse = brokerage_cash + arbitrable_savings

    total_eq = val_lt + val_mt + val_ct + cash_bourse
    pct_lt = (val_lt / total_eq * 100.0) if total_eq > 0 else 0.0
    pct_mt = (val_mt / total_eq * 100.0) if total_eq > 0 else 0.0
    pct_ct = (val_ct / total_eq * 100.0) if total_eq > 0 else 0.0
    pct_cash = (cash_bourse / total_eq * 100.0) if total_eq > 0 else 0.0

    macro_eq = {"regime": "BALANCED_EQUITY_TREND", "macro_stars": 4, "vix": 19.0, "us_10y_yield": 4.3, "cw8_dist_sma200_pct": 5.0}
    if EQUITY_MACRO_AVAILABLE:
        try:
            macro_eq = get_equity_macro_compass()
        except Exception as e:
            logging.warning(f"⚠️ Erreur Boussole Macro Bourse : {e}")

    geo_breakdown = None
    try:
        from equity_geo_engine import compute_portfolio_geo_breakdown
        custom_geo_map = {}
        if EQUITY_DB_AVAILABLE:
            try:
                from equity_db_manager import get_all_geo_allocations
                custom_geo_map = get_all_geo_allocations()
            except Exception:
                pass
        geo_breakdown = compute_portfolio_geo_breakdown(geo_lines, custom_geo_map=custom_geo_map)
    except Exception as e:
        logging.warning(f"⚠️ Erreur calcul exposition géographique : {e}")

    return {
        "total_equity_scope": round(total_eq, 2),
        "lt_salarial": {"val": round(val_lt, 2), "pct": round(pct_lt, 1)},
        "mt_core_etf": {"val": round(val_mt, 2), "pct": round(pct_mt, 1)},
        "ct_speculative": {"val": round(val_ct, 2), "pct": round(pct_ct, 1), "cap_pct": 6.0, "is_over_cap": pct_ct > 6.0},
        "cash_bourse": {"val": round(cash_bourse, 2), "pct": round(pct_cash, 1)},
        "open_spec_count": open_spec_count,
        "spec_lines_preview": spec_lines[:6],
        "macro_compass": macro_eq,
        "geo_breakdown": geo_breakdown,
    }


def build_current_snapshot(invest_data, crypto_data, holdings_data=None):
    snapshot = {"total_invest": 0.0, "total_crypto": 0.0, "total_cash": 0.0, "holdings": {}, "quantities": {}, "cash_details": {}}

    res_inv = invest_data.get("result", invest_data) if isinstance(invest_data, dict) else {}
    tot_inv = res_inv.get("total", {}) if isinstance(res_inv, dict) else {}
    snapshot["total_invest"] = float(tot_inv.get("amount", 0) or 0)

    for acc in res_inv.get("accounts", []):
        acc_name = acc.get("name", "Inconnu")
        securities = acc.get("bank_account_securities") or acc.get("securities") or acc.get("holdings") or []
        for item in securities:
            sec = item.get("security", {}) if isinstance(item.get("security"), dict) else {}
            item_name = sec.get("name") or item.get("name") or "Titre inconnu"
            item_val = float(item.get("current_value") or item.get("balance") or 0)
            item_qty = float(item.get("quantity") or 0.0)
            key_h = f"{item_name} ({acc_name})"
            snapshot["holdings"][key_h] = item_val
            snapshot["quantities"][key_h] = item_qty

    res_cry = crypto_data.get("result", crypto_data) if isinstance(crypto_data, dict) else {}
    tot_cry = res_cry.get("total", {}) if isinstance(res_cry, dict) else {}
    raw_total_crypto = float(tot_cry.get("amount", 0) or 0)
    finary_crypto_stables = 0.0
    _stable_tokens = {"USDT", "USDC", "USD COIN", "TETHER", "DAI", "FDUSD", "EURC", "USDE", "PYUSD", "BUSD", "TUSD", "EUR", "USD"}

    for acc in res_cry.get("accounts", []):
        acc_name = acc.get("name", "Inconnu")
        cryptos = acc.get("crypto_balances") or acc.get("securities") or acc.get("holdings") or []
        for item in cryptos:
            cry = item.get("crypto", {}) if isinstance(item.get("crypto"), dict) else {}
            item_name = cry.get("name") or item.get("name") or "Crypto inconnue"
            item_code = str(cry.get("code") or cry.get("symbol") or "").upper().strip()
            item_val = float(item.get("current_value") or item.get("balance") or 0)
            item_qty = float(item.get("quantity") or 0.0)
            key_h = f"{item_name} ({acc_name})"
            snapshot["holdings"][key_h] = item_val
            snapshot["quantities"][key_h] = item_qty
            if item_code in _stable_tokens or str(item_name).upper().strip() in _stable_tokens:
                finary_crypto_stables += item_val

    cash_info = extract_finary_cash_and_savings(invest_data, holdings_data)
    # Évite le double comptage des stablecoins crypto (déjà inclus dans total_dry_powder / cash_info["crypto_cash"])
    deduct_stables = finary_crypto_stables if finary_crypto_stables > 0 else min(raw_total_crypto, cash_info.get("crypto_cash", 0.0))
    snapshot["total_crypto"] = round(max(0.0, raw_total_crypto - deduct_stables), 2)
    snapshot["total_cash"] = cash_info["total_dry_powder"]
    snapshot["cash_details"] = cash_info

    return snapshot


def get_closest_past_snapshot(history, target_days_ago):
    today = datetime.date.today()
    target_date = today - datetime.timedelta(days=target_days_ago)

    past_dates = [datetime.date.fromisoformat(d) for d in history.keys() if datetime.date.fromisoformat(d) < today]
    if not past_dates:
        return None, None

    closest_date = min(past_dates, key=lambda d: abs((d - target_date).days))
    if target_days_ago > 1 and abs((target_date - closest_date).days) > 7:
        return None, None

    return closest_date.isoformat(), history[closest_date.isoformat()]


def compute_multi_horizon_kpis(current_snap, history):
    total_today = current_snap["total_invest"] + current_snap["total_crypto"] + current_snap.get("total_cash", 0.0)
    kpis = {
        "total_today": total_today,
        "total_invest": current_snap.get("total_invest", 0.0),
        "total_crypto": current_snap.get("total_crypto", 0.0),
        "total_cash": current_snap.get("total_cash", 0.0),
        "cash_details": current_snap.get("cash_details", {}),
    }

    for days, key in [(1, "24h"), (7, "7d"), (30, "30d")]:
        past_date_str, prev_snap = get_closest_past_snapshot(history, days)
        if prev_snap:
            tot_prev = prev_snap.get("total_invest", 0) + prev_snap.get("total_crypto", 0) + prev_snap.get("total_cash", 0.0)
            diff = total_today - tot_prev
            pct = (diff / tot_prev * 100) if tot_prev > 0 else 0
            kpis[key] = {
                "diff": diff,
                "pct": pct,
                "ref_date": past_date_str,
                "text": f"{diff:+,.2f} € ({pct:+.2f}%)"
            }
        else:
            kpis[key] = {
                "diff": 0.0,
                "pct": 0.0,
                "ref_date": "N/A",
                "text": "N/A"
            }

    # ATH (Plus-Haut Historique) & YTD (Depuis début d'année)
    today = datetime.date.today()
    all_totals = [total_today]
    ytd_candidates = []
    jan1 = datetime.date(today.year, 1, 1)
    for d_str, snap in (history or {}).items():
        try:
            d_obj = datetime.date.fromisoformat(d_str)
            tot = float(snap.get("total_invest", 0) or 0) + float(snap.get("total_crypto", 0) or 0) + float(snap.get("total_cash", 0) or 0)
            if tot > 0:
                all_totals.append(tot)
                if d_obj >= jan1 and d_obj < today:
                    ytd_candidates.append((d_obj, tot))
        except Exception:
            continue

    ath_val = max(all_totals) if all_totals else total_today
    ath_dd_pct = ((total_today - ath_val) / ath_val * 100.0) if ath_val > 0 else 0.0
    kpis["ath"] = {
        "val": round(ath_val, 2),
        "drawdown_pct": round(ath_dd_pct, 2),
        "is_new_ath": (total_today >= ath_val - 0.01 and len(all_totals) > 1),
    }

    # Chercher la référence YTD (dernier snapshot de l'année précédente sinon plus ancien de l'année en cours)
    prev_year_snaps = []
    for d_str, snap in (history or {}).items():
        try:
            d_obj = datetime.date.fromisoformat(d_str)
            if d_obj < jan1:
                tot = float(snap.get("total_invest", 0) or 0) + float(snap.get("total_crypto", 0) or 0) + float(snap.get("total_cash", 0) or 0)
                if tot > 0:
                    prev_year_snaps.append((d_obj, tot))
        except Exception:
            continue

    ytd_ref = max(prev_year_snaps, key=lambda x: x[0]) if prev_year_snaps else (min(ytd_candidates, key=lambda x: x[0]) if ytd_candidates else None)
    if ytd_ref:
        ytd_diff = total_today - ytd_ref[1]
        ytd_pct = (ytd_diff / ytd_ref[1] * 100.0) if ytd_ref[1] > 0 else 0.0
        kpis["ytd"] = {"diff": round(ytd_diff, 2), "pct": round(ytd_pct, 2), "ref_date": ytd_ref[0].isoformat()}
    else:
        kpis["ytd"] = {"diff": 0.0, "pct": 0.0, "ref_date": "N/A"}

    return kpis


def compact_old_history(history: dict, keep_full_days: int = 90) -> dict:
    """Compacte les snapshots > keep_full_days (conserve uniquement les totaux pour ATH/YTD)."""
    cutoff = datetime.date.today() - datetime.timedelta(days=keep_full_days)
    compacted = {}
    for d_str, snap in (history or {}).items():
        try:
            d_obj = datetime.date.fromisoformat(d_str)
            if d_obj < cutoff and isinstance(snap, dict) and ("holdings" in snap or "quantities" in snap):
                compacted[d_str] = {
                    "total_invest": snap.get("total_invest", 0.0),
                    "total_crypto": snap.get("total_crypto", 0.0),
                    "total_cash": snap.get("total_cash", 0.0),
                }
            else:
                compacted[d_str] = snap
        except Exception:
            compacted[d_str] = snap
    return compacted


def compute_asset_allocation(kpis):
    total = kpis["total_today"]
    cash_details = kpis.get("cash_details", {})
    if total <= 0:
        return {
            "actions": {"val": 0, "pct": 0, "target": TARGET_ACTIONS_PCT, "delta": 0},
            "crypto": {"val": 0, "pct": 0, "target": TARGET_CRYPTO_PCT, "delta": 0},
            "cash": {"val": 0, "pct": 0, "target": TARGET_CASH_PCT, "delta": 0},
            "cash_details": cash_details,
        }

    val_inv = kpis["total_invest"]
    val_cry = kpis["total_crypto"]
    val_csh = kpis["total_cash"]

    pct_inv = (val_inv / total) * 100.0
    pct_cry = (val_cry / total) * 100.0
    pct_csh = (val_csh / total) * 100.0

    return {
        "actions": {
            "val": val_inv,
            "pct": pct_inv,
            "target": TARGET_ACTIONS_PCT,
            "delta": pct_inv - TARGET_ACTIONS_PCT,
        },
        "crypto": {
            "val": val_cry,
            "pct": pct_cry,
            "target": TARGET_CRYPTO_PCT,
            "delta": pct_cry - TARGET_CRYPTO_PCT,
        },
        "cash": {
            "val": val_csh,
            "pct": pct_csh,
            "target": TARGET_CASH_PCT,
            "delta": pct_csh - TARGET_CASH_PCT,
        },
        "cash_details": cash_details,
    }


def audit_equity_concentration(current_snap):
    total_invest = current_snap.get("total_invest", 0.0)
    if total_invest <= 0:
        return []

    etf_keywords = [
        "ETF", "WORLD", "CW8", "WPEA", "S&P", "500", "STOXX", "MSCI",
        "LYXOR", "AMUNDI", "ISHARES", "PEA 0%", "EGEPARGNE", "EGÉPARGNE",
        "PROFIL EQUILIBRE", "PROFIL 90", "PROFIL 50", "PROFIL 30", "PROFIL DYNAMIQUE",
        "ECUREUIL", "ÉCUREUIL", "PERCO", "PERO", "PEE", "LBPAM", "EDF",
    ]
    alerts = []

    for item_name, item_val in current_snap.get("holdings", {}).items():
        if any(cry in item_name.upper() for cry in ["BITCOIN", "ETHEREUM", "SOLANA", "KRAKEN", "OKX", "EXODUS"]):
            continue

        clean_name = item_name.upper()
        is_etf = any(kw in clean_name for kw in etf_keywords)

        if not is_etf:
            weight_pct = (item_val / total_invest) * 100.0
            if weight_pct >= MAX_EQUITY_CONCENTRATION_PCT:
                alerts.append({
                    "name": item_name.split("(")[0].strip(),
                    "val": item_val,
                    "weight_pct": weight_pct,
                    "cap_pct": MAX_EQUITY_CONCENTRATION_PCT,
                    "delta_eur": item_val - (total_invest * (MAX_EQUITY_CONCENTRATION_PCT / 100.0)),
                })

    return sorted(alerts, key=lambda x: x["weight_pct"], reverse=True)


def fetch_benchmark_returns():
    benchmarks = {
        "CAC 40": {"ticker": "^FCHI", "24h": 0.0, "7d": 0.0, "30d": 0.0},
        "S&P 500": {"ticker": "^GSPC", "24h": 0.0, "7d": 0.0, "30d": 0.0},
        "MSCI World": {"ticker": "CW8.PA", "24h": 0.0, "7d": 0.0, "30d": 0.0},
        "Bitcoin": {"ticker": "BTC", "24h": 0.0, "7d": 0.0, "30d": 0.0},
    }

    try:
        url_btc = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart?vs_currency=eur&days=32&interval=daily"
        r_btc = curl_requests.get(url_btc, headers=DEFAULT_HEADERS, timeout=4.0)
        if r_btc.status_code == 200:
            prices = [p[1] for p in r_btc.json().get("prices", []) if p[1] > 0]
            if len(prices) >= 2:
                last_p = prices[-1]
                p_1d = prices[-2]
                p_7d = prices[-8] if len(prices) >= 8 else prices[0]
                p_30d = prices[0]
                benchmarks["Bitcoin"]["24h"] = round(((last_p - p_1d) / p_1d) * 100.0, 2)
                benchmarks["Bitcoin"]["7d"] = round(((last_p - p_7d) / p_7d) * 100.0, 2)
                benchmarks["Bitcoin"]["30d"] = round(((last_p - p_30d) / p_30d) * 100.0, 2)
    except Exception as e:
        logging.warning(f"⚠️ Erreur benchmark BTC CoinGecko : {e}")

    with curl_requests.Session(impersonate="chrome110") as session_y:
        for name in ["CAC 40", "S&P 500", "MSCI World"]:
            sym = benchmarks[name]["ticker"]
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1mo&interval=1d"
                res = session_y.get(url, headers=DEFAULT_HEADERS, timeout=5.0)
                if res.status_code == 200:
                    chart = res.json().get("chart", {}).get("result", [])
                    if chart:
                        closes = chart[0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
                        valid_closes = [c for c in closes if c is not None and c > 0]
                        if len(valid_closes) >= 2:
                            last = valid_closes[-1]
                            prev_1d = valid_closes[-2]
                            prev_7d = valid_closes[-6] if len(valid_closes) >= 6 else valid_closes[0]
                            prev_30d = valid_closes[0]

                            benchmarks[name]["24h"] = round(((last - prev_1d) / prev_1d) * 100.0, 2)
                            benchmarks[name]["7d"] = round(((last - prev_7d) / prev_7d) * 100.0, 2)
                            benchmarks[name]["30d"] = round(((last - prev_30d) / prev_30d) * 100.0, 2)
                else:
                    logging.warning(f"⚠️ Échec Yahoo Finance pour {name} (HTTP {res.status_code})")
            except Exception as e:
                logging.warning(f"⚠️ Erreur récupération indice {name} : {e}")

    return benchmarks


def extract_top_positions(current_snap, top_k=6):
    sorted_holdings = sorted(current_snap["holdings"].items(), key=lambda x: x[1], reverse=True)
    return [name for name, val in sorted_holdings[:top_k]]


def compute_movers_for_period(current_snap, history, target_days_ago):
    past_date_str, prev_snap = get_closest_past_snapshot(history, target_days_ago)
    if not prev_snap:
        return None, f"Historique insuffisant pour calculer la période {target_days_ago} jours."

    total_today = current_snap["total_invest"] + current_snap["total_crypto"] + current_snap.get("total_cash", 0.0)
    total_prev = prev_snap.get("total_invest", 0) + prev_snap.get("total_crypto", 0) + prev_snap.get("total_cash", 0.0)
    delta_total = total_today - total_prev
    pct_total = (delta_total / total_prev * 100) if total_prev > 0 else 0

    holding_diffs = []
    trade_flows = []
    prev_quantities = prev_snap.get("quantities", {})
    curr_quantities = current_snap.get("quantities", {})
    prev_cash_b = float(prev_snap.get("cash_details", {}).get("brokerage_cash", 0.0))
    curr_cash_b = float(current_snap.get("cash_details", {}).get("brokerage_cash", 0.0))
    cash_inflow_broker = curr_cash_b - prev_cash_b

    for h_name, val_today in current_snap["holdings"].items():
        val_prev = prev_snap.get("holdings", {}).get(h_name, val_today)
        diff = val_today - val_prev
        pct = (diff / val_prev * 100) if val_prev > 0 else 0
        if abs(diff) <= 0.05:
            continue

        q_today = float(curr_quantities.get(h_name, 0.0))
        q_prev = float(prev_quantities.get(h_name, 0.0))

        # Cas 1 : Quantités historiques connues -> comparaison directe
        if q_prev > 0 and q_today > 0 and abs(q_today - q_prev) / q_prev > 0.01:
            unit_p_prev = val_prev / q_prev
            unit_p_today = val_today / q_today
            price_pct = ((unit_p_today - unit_p_prev) / unit_p_prev * 100.0) if unit_p_prev > 0 else 0.0
            op_type = "VENTE PARTIELLE / PRISE DE PROFIT" if q_today < q_prev else "RENFORT / ACHAT"
            trade_flows.append({
                "name": h_name, "op": op_type, "val": val_today,
                "diff": diff, "price_pct": price_pct, "q_prev": q_prev, "q_today": q_today
            })
        # Cas 2 : Historique sans quantités (transition) mais baisse > 30% compensée par hausse des espèces courtage
        elif q_prev == 0 and diff < -200.0 and cash_inflow_broker > (abs(diff) * 0.65):
            trade_flows.append({
                "name": h_name, "op": "VENTE PARTIELLE / PRISE DE PROFIT (Cash crédité sur CTO)",
                "val": val_today, "diff": diff, "price_pct": 0.0, "q_prev": 0, "q_today": q_today
            })
        else:
            holding_diffs.append({"name": h_name, "val": val_today, "diff": diff, "pct": pct})

    top_n = int(os.getenv("TOP_N_ASSETS", "3"))

    top_pct_up = sorted([x for x in holding_diffs if x["pct"] > 0], key=lambda x: x["pct"], reverse=True)[:top_n]
    top_pct_down = sorted([x for x in holding_diffs if x["pct"] < 0], key=lambda x: x["pct"])[:top_n]
    top_eur_up = sorted([x for x in holding_diffs if x["diff"] > 0], key=lambda x: x["diff"], reverse=True)[:top_n]
    top_eur_down = sorted([x for x in holding_diffs if x["diff"] < 0], key=lambda x: x["diff"])[:top_n]

    lines = [
        f"PÉRIODE ANALYSÉE : Rapprochement vs {past_date_str}",
        f"VALEUR PATRIMOINE : {total_today:,.2f} € | Évolution : {delta_total:+,.2f} € ({pct_total:+.2f}%)",
        "",
        f"--- TOP {top_n} HAUSSES (%) ---"
    ]
    for item in top_pct_up:
        lines.append(f"• {item['name']} : {item['val']:,.2f} € | {item['diff']:+,.2f} € ({item['pct']:+.2f}%)")

    lines.append("")
    lines.append(f"--- TOP {top_n} BAISSES (%) ---")
    for item in top_pct_down:
        lines.append(f"• {item['name']} : {item['val']:,.2f} € | {item['diff']:+,.2f} € ({item['pct']:+.2f}%)")

    lines.append("")
    lines.append(f"--- TOP {top_n} VARIATIONS EN MONTANT (€) ---")
    for item in top_eur_up:
        lines.append(f"• [+] {item['name']} : {item['diff']:+,.2f} € ({item['pct']:+.2f}%)")
    for item in top_eur_down:
        lines.append(f"• [-] {item['name']} : {item['diff']:+,.2f} € ({item['pct']:+.2f}%)")

    if trade_flows:
        lines.append("")
        lines.append("--- MOUVEMENTS D'ORDRES EXÉCUTÉS (ACHATS / VENTES PARTIELLES — NE PAS CLASSER EN FLOP BOURSIER) ---")
        for tf in trade_flows:
            lines.append(
                f"• [{tf['op']}] {tf['name']} : Variation encours {tf['diff']:+,.2f} € | Solde résiduel : {tf['val']:,.2f} € | Perf unitaire cours : {tf['price_pct']:+.2f}%"
            )

    return "\n".join(lines), None


def render_kpi_card_html(label, kpi_obj):
    diff = kpi_obj.get("diff", 0.0)
    pct = kpi_obj.get("pct", 0.0)
    ref_date = kpi_obj.get("ref_date", "")

    if diff > 0:
        badge_bg = "#ecfdf5"
        text_color = "#059669"
        arrow = "▲"
    elif diff < 0:
        badge_bg = "#fef2f2"
        text_color = "#dc2626"
        arrow = "▼"
    else:
        badge_bg = "#f3f4f6"
        text_color = "#4b5563"
        arrow = "—"

    return f"""
    <td class="kpi-column" style="padding: 6px; width: 33.33%; vertical-align: top;">
        <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px; text-align: center;">
            <tr>
                <td style="font-size: 11px; font-weight: 700; color: #6b7280; text-transform: uppercase; letter-spacing: 0.5px; padding-bottom: 4px;">
                    {label}
                </td>
            </tr>
            <tr>
                <td style="font-size: 17px; font-weight: 800; color: {text_color}; padding-bottom: 4px;">
                    {arrow} {diff:+,.2f} €
                </td>
            </tr>
            <tr>
                <td>
                    <span style="display: inline-block; background-color: {badge_bg}; color: {text_color}; font-size: 11px; font-weight: 700; padding: 2px 6px; border-radius: 4px;">
                        {pct:+.2f}%
                    </span>
                </td>
            </tr>
            <tr>
                <td style="font-size: 9px; color: #9ca3af; padding-top: 4px;">
                    Réf : {ref_date}
                </td>
            </tr>
        </table>
    </td>
    """


def render_equity_pockets_card_html(eq_pockets):
    """Génère la carte de Gouvernance des 4 Poches Actions & Boussole Macro Bourse (Jalon 6)."""
    lt = eq_pockets["lt_salarial"]
    mt = eq_pockets["mt_core_etf"]
    ct = eq_pockets["ct_speculative"]
    cb = eq_pockets["cash_bourse"]
    mc = eq_pockets.get("macro_compass", {})

    vix = mc.get("vix", 19.0)
    cw8_sma = mc.get("cw8_dist_sma200_pct", 0.0)
    regime = mc.get("regime", "BALANCED_EQUITY_TREND")
    stars = mc.get("macro_stars", 4)

    ct_badge = (
        '<span style="color: #dc2626; font-weight: 700;">⚠️ Cap &gt; 6%</span>'
        if ct.get("is_over_cap")
        else '<span style="color: #059669; font-weight: 700;">✓ Cap ≤ 6%</span>'
    )

    return f"""
    <!-- CARTE GOUVERNANCE DES 4 POCHES ACTIONS & BOUSSOLE BOURSE (SSOT) -->
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; margin-bottom: 16px; overflow: hidden;">
        <tr>
            <td style="padding: 12px 16px; border-bottom: 1px solid #f1f5f9; background: linear-gradient(135deg, #f8fafc 0%, #f1f5f9 100%);">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td style="font-size: 12px; font-weight: 700; text-transform: uppercase; color: #1e293b; letter-spacing: 0.5px;">
                            🏛️ Cockpit Actions : 4 Poches Stratégiques (SSOT)
                        </td>
                        <td align="right" style="font-size: 11px; color: #0284c7; font-weight: 700;">
                            Boussole : {stars}/5 ⭐ (VIX {vix:.1f})
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="padding: 12px 16px;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td class="alloc-col" style="width: 25%; padding: 4px; vertical-align: top;">
                            <div style="font-size: 10px; color: #64748b; font-weight: 700;">1. SOCLE SALARIAL LT</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0f172a; margin-top: 2px;">{lt['val']:,.0f} €</div>
                            <div style="font-size: 11px; color: #2563eb; font-weight: 700;">{lt['pct']:.1f}%</div>
                            <div style="font-size: 9px; color: #64748b;">PEE / PERCO / PERO</div>
                        </td>
                        <td class="alloc-col" style="width: 25%; padding: 4px; vertical-align: top; border-left: 1px solid #f1f5f9;">
                            <div style="font-size: 10px; color: #64748b; font-weight: 700;">2. CŒUR INDIC. MT</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0f172a; margin-top: 2px;">{mt['val']:,.0f} €</div>
                            <div style="font-size: 11px; color: #0d9488; font-weight: 700;">{mt['pct']:.1f}%</div>
                            <div style="font-size: 9px; color: #64748b;">ETF + MPP + Gold</div>
                        </td>
                        <td class="alloc-col" style="width: 25%; padding: 4px; vertical-align: top; border-left: 1px solid #f1f5f9;">
                            <div style="font-size: 10px; color: #64748b; font-weight: 700;">3. SPÉCULATIF PLAY</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0f172a; margin-top: 2px;">{ct['val']:,.0f} €</div>
                            <div style="font-size: 11px; color: #e11d48; font-weight: 700;">{ct['pct']:.1f}%</div>
                            <div style="font-size: 9px;">{ct_badge}</div>
                        </td>
                        <td class="alloc-col" style="width: 25%; padding: 4px; vertical-align: top; border-left: 1px solid #f1f5f9;">
                            <div style="font-size: 10px; color: #64748b; font-weight: 700;">4. CASH BOURSE</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0f172a; margin-top: 2px;">{cb['val']:,.0f} €</div>
                            <div style="font-size: 11px; color: #d97706; font-weight: 700;">{cb['pct']:.1f}%</div>
                            <div style="font-size: 9px; color: #64748b;">Courtage + Surplus LA</div>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="padding: 8px 16px; background-color: #f8fafc; border-top: 1px dashed #e2e8f0; font-size: 11px; color: #475569;">
                <b>Régime Bourse :</b> <code>{regime}</code> • <b>MSCI World (CW8) vs SMA200 :</b> <b>{cw8_sma:+.1f}%</b>
            </td>
        </tr>
    </table>
    """


def render_salary_cashflow_card_html(sal_data, div_metrics, re_data):
    """Génère la carte Flux d'Activité, Rente & Indépendance Financière (Jalon 5)."""
    cur_sal = sal_data["current_month_salary"]
    sal_detail = sal_data["detail_label"]
    pass_inc = div_metrics.get("monthly_passive_income", 0.0)
    tot_inflow = sal_data["total_inflows_month"]
    loan_pay = re_data.get("monthly_loan_payment", DEFAULT_LOAN_PAYMENT_EUR)
    free_cf = sal_data["net_free_cash_flow_month"]
    indep_ratio = sal_data["independence_ratio"]

    peg_badge = ""
    if sal_data.get("is_peg_campaign_month"):
        peg_badge = """
        <tr>
            <td style="padding: 0 16px 12px 16px;">
                <div style="background-color: #fefce8; border: 1px solid #fef08a; border-left: 4px solid #ca8a04; border-radius: 6px; padding: 8px 12px; font-size: 11px; color: #854d0e;">
                    🎯 <b>CAMPAGNE PEG EDF EN COURS :</b> Pensez à flécher en priorité vos primes/intéressement vers le PEE pour sécuriser l'abondement employeur maximal à 100%.
                </div>
            </td>
        </tr>
        """

    detail_txt = f"<br><span style='font-size: 10px; color: #2563eb; font-weight: 600;'>{sal_detail}</span>" if sal_detail else ""

    return f"""
    <!-- CARTE FLUX D'ACTIVITÉ, CASH-FLOW GLOBAL & INDÉPENDANCE -->
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; margin-bottom: 16px; overflow: hidden;">
        <tr>
            <td style="padding: 12px 16px; border-bottom: 1px solid #f1f5f9; background: linear-gradient(135deg, #f8fafc 0%, #f1f5f9 100%);">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td style="font-size: 12px; font-weight: 700; text-transform: uppercase; color: #1e293b; letter-spacing: 0.5px;">
                            💼 Flux d'Activité, Cash-Flow Global & Indépendance
                        </td>
                        <td align="right" style="font-size: 11px; color: #2563eb; font-weight: 700;">
                            Indépendance : {indep_ratio:.1f}%
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="padding: 14px 16px 12px 16px;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td class="alloc-col" style="width: 50%; padding-right: 8px; vertical-align: top;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">Entrées Nettes du Mois (Activité + Passif)</div>
                            <div style="font-size: 20px; font-weight: 800; color: #0f172a; margin-top: 2px;">
                                {tot_inflow:,.2f} € <span style="font-size: 12px; font-weight: 600; color: #64748b;">/ mois</span>
                            </div>
                            <div style="font-size: 11px; color: #475569; margin-top: 4px; line-height: 1.4;">
                                • Salaire Net d'Activité : <b>{cur_sal:,.2f} €</b>{detail_txt}<br>
                                • Revenus Passifs (LMNP + Bourse + Livret) : <b>+{pass_inc:,.2f} €</b>
                            </div>
                        </td>
                        <td class="alloc-col" style="width: 50%; padding-left: 8px; vertical-align: top; border-left: 1px dashed #e2e8f0;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">Flux Épargne Projeté Fin de Mois</div>
                            <div style="font-size: 20px; font-weight: 800; color: #059669; margin-top: 2px;">
                                {free_cf:+,.2f} € <span style="font-size: 12px; font-weight: 600; color: #059669;">/ mois</span>
                            </div>
                            <div style="font-size: 11px; color: #166534; margin-top: 4px; line-height: 1.4;">
                                ✓ Mensualité crédit RP (-{loan_pay:,.2f} €) déduite. Flux prévisionnel encaissé en fin de mois (paie + loyer LMNP).
                            </div>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        {peg_badge}
    </table>
    """


def render_passive_income_card_html(div_metrics, re_data):
    """Génère la carte du Moteur de Rente & Cash-Flow Passif Global."""
    total_annuel = div_metrics.get("total_annual_passive_income", 0.0)
    mensuel = div_metrics.get("monthly_passive_income", 0.0)
    div_annuel = div_metrics.get("annual_income_div", 0.0)
    livret_interet = div_metrics.get("annual_livret_interest", 0.0)
    loyer_mensuel = re_data.get("monthly_rent_lmnp", 791.0)
    loyer_annuel = re_data.get("annual_rent_lmnp", 9492.0)
    mensualite_pret = re_data.get("monthly_loan_payment", DEFAULT_LOAN_PAYMENT_EUR)
    cash_flow_net_mensuel = mensuel - mensualite_pret
    autofin_pct = (mensuel / mensualite_pret * 100.0) if mensualite_pret > 0 else 0.0

    return f"""
    <!-- CARTE MOTEUR DE RENTE & CASH-FLOW PASSIF -->
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; margin-bottom: 16px; overflow: hidden;">
        <tr>
            <td style="padding: 12px 16px; border-bottom: 1px solid #f1f5f9; background: linear-gradient(135deg, #f8fafc 0%, #f1f5f9 100%);">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td style="font-size: 12px; font-weight: 700; text-transform: uppercase; color: #1e293b; letter-spacing: 0.5px;">
                            🌱 Moteur de Rente & Cash-Flow Passif Global
                        </td>
                        <td align="right" style="font-size: 11px; color: #059669; font-weight: 700;">
                            Flux Passif Brut : {mensuel:,.2f} € / mois
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="padding: 14px 16px;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td class="alloc-col" style="width: 50%; padding-right: 8px; vertical-align: top;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">Revenus Passifs Générés</div>
                            <div style="font-size: 20px; font-weight: 800; color: #0f172a; margin-top: 2px;">
                                {total_annuel:,.2f} € <span style="font-size: 12px; font-weight: 600; color: #64748b;">/ an</span>
                            </div>
                            <div style="font-size: 11px; color: #475569; margin-top: 4px; line-height: 1.4;">
                                • Loyers LMNP (Clair Fontenay) : <b>{loyer_annuel:,.2f} €</b> ({loyer_mensuel:,.2f} €/m)<br>
                                • Dividendes Portefeuille Titres : <b>{div_annuel:,.2f} €</b><br>
                                • Intérêts Livret A LCL ({LIVRET_A_RATE_PCT:.1f}%) : <b>{livret_interet:,.2f} €</b>
                            </div>
                        </td>
                        <td class="alloc-col" style="width: 50%; padding-left: 8px; vertical-align: top; border-left: 1px dashed #e2e8f0;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">Autofinancement & Solde Net</div>
                            <div style="font-size: 16px; font-weight: 800; color: #1e293b; margin-top: 2px;">
                                Mensualité Crédit RP : <b>-{mensualite_pret:,.2f} €</b>
                            </div>
                            <div style="font-size: 12px; font-weight: 700; color: #b45309; margin-top: 2px;">
                                Effort Net d'Épargne : {cash_flow_net_mensuel:,.2f} € / mois
                            </div>
                            <div style="font-size: 11px; color: #166534; margin-top: 4px; line-height: 1.3;">
                                ✓ Vos revenus passifs autofinancent <b>{autofin_pct:.0f}%</b> de la charge de crédit de la RP.
                            </div>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
    """


def render_real_estate_360_card_html(kpis, re_data):
    """Génère le Bilan Patrimonial Global 360° pour le rapport Mensuel."""
    fin_val = kpis["total_today"]
    immo_brut = re_data.get("total_gross_re", 623642.0)
    dette_crd = re_data.get("active_loan_crd", 316053.17)
    immo_net = re_data.get("net_re", 307588.83)

    actif_brut_total = fin_val + immo_brut
    patrimoine_net_total = actif_brut_total - dette_crd

    pct_fin = (fin_val / actif_brut_total) * 100.0 if actif_brut_total > 0 else 0
    pct_immo = (immo_brut / actif_brut_total) * 100.0 if actif_brut_total > 0 else 0

    return f"""
    <!-- BILAN PATRIMONIAL GLOBAL 360° (ÉDITION MENSUELLE) -->
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #cbd5e1; border-radius: 10px; margin-bottom: 16px; overflow: hidden; box-shadow: 0 2px 6px rgba(0,0,0,0.03);">
        <tr>
            <td style="padding: 14px 16px; border-bottom: 1px solid #e2e8f0; background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); color: #ffffff;">
                <div style="font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 1px; color: #38bdf8;">
                    🏛️ BILAN PATRIMONIAL GLOBAL 360° & ACTIF NET
                </div>
                <div style="font-size: 24px; font-weight: 800; color: #ffffff; margin-top: 4px;">
                    {patrimoine_net_total:,.2f} € <span style="font-size: 13px; font-weight: 500; color: #94a3b8;">(Patrimoine Net Consolidé)</span>
                </div>
            </td>
        </tr>
        <tr>
            <td style="padding: 14px 16px;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td class="alloc-col" style="width: 33.33%; padding: 4px; vertical-align: top;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">💼 Actif Financier</div>
                            <div style="font-size: 15px; font-weight: 800; color: #0f172a; margin-top: 2px;">
                                {fin_val:,.2f} €
                            </div>
                            <div style="font-size: 11px; color: #64748b;">{pct_fin:.1f}% de l'actif brut</div>
                        </td>
                        <td class="alloc-col" style="width: 33.33%; padding: 4px; vertical-align: top; border-left: 1px solid #f1f5f9;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">🏠 Immobilier Brut</div>
                            <div style="font-size: 15px; font-weight: 800; color: #0f172a; margin-top: 2px;">
                                {immo_brut:,.2f} €
                            </div>
                            <div style="font-size: 11px; color: #64748b;">{pct_immo:.1f}% (RP + LMNP)</div>
                        </td>
                        <td class="alloc-col" style="width: 33.33%; padding: 4px; vertical-align: top; border-left: 1px solid #f1f5f9;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">📉 Dette Restante (RP)</div>
                            <div style="font-size: 15px; font-weight: 800; color: #dc2626; margin-top: 2px;">
                                -{dette_crd:,.2f} €
                            </div>
                            <div style="font-size: 11px; color: #059669; font-weight: 600;">Net Immo : {immo_net:,.2f} €</div>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
    """


def render_allocation_thermometer_html(alloc):
    pct_act = max(1.0, alloc["actions"]["pct"])
    pct_cry = max(1.0, alloc["crypto"]["pct"])
    pct_csh = max(1.0, alloc["cash"]["pct"])

    def status_badge(delta):
        if delta > 2.0:
            return '<span style="color: #f59e0b; font-weight: 700;">▲ Surpondéré</span>'
        elif delta < -2.0:
            return '<span style="color: #3b82f6; font-weight: 700;">▼ Sous-pondéré</span>'
        return '<span style="color: #10b981; font-weight: 700;">✓ Aligné</span>'

    badge_act = status_badge(alloc["actions"]["delta"])
    badge_cry = status_badge(alloc["crypto"]["delta"])
    badge_csh = status_badge(alloc["cash"]["delta"])

    cd = alloc.get("cash_details", {})
    brokerage_cash = cd.get("brokerage_cash", 0.0)
    crypto_cash = cd.get("crypto_cash", 0.0)
    arbitrable_savings = cd.get("arbitrable_savings", 0.0)
    total_savings = cd.get("total_savings", 0.0)
    emergency_cushion = cd.get("emergency_cushion", 0.0)
    emergency_target = cd.get("emergency_buffer_target", 13500.0)

    emergency_box = ""
    if total_savings > 0 or emergency_cushion > 0:
        emergency_box = f"""
        <tr>
            <td style="padding: 0 16px 14px 16px;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #f0fdf4; border: 1px solid #bbf7d0; border-left: 4px solid #16a34a; border-radius: 8px;">
                    <tr>
                        <td style="padding: 10px 14px;">
                            <div style="font-size: 11px; font-weight: 700; color: #166534; text-transform: uppercase; letter-spacing: 0.5px;">
                                🛡️ Matelas de Sécurité Sanctuarisé (Livret A LCL)
                            </div>
                            <div style="font-size: 12px; color: #15803d; margin-top: 3px; line-height: 1.4;">
                                Solde Livret A : <b>{total_savings:,.2f} €</b> | Matelas Protégé : <b>{emergency_cushion:,.2f} €</b> (Buffer d'urgence : {emergency_target:,.0f} €)
                                <br><span style="font-size: 11px; color: #166534;">✓ Ce capital est sanctuarisé pour imprévus et exclu de l'allocation d'investissement active.</span>
                            </div>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        """

    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; margin-bottom: 16px; overflow: hidden;">
        <tr>
            <td style="padding: 14px 16px; border-bottom: 1px solid #f1f5f9;">
                <div style="font-size: 12px; font-weight: 700; text-transform: uppercase; color: #1e293b; letter-spacing: 0.5px;">
                    ⚖️ Thermomètre d'Allocation Patrimoniale & Poudre Sèche
                </div>
            </td>
        </tr>
        <tr>
            <td style="padding: 16px 16px 10px 16px;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="border-radius: 6px; overflow: hidden; height: 12px; table-layout: fixed;">
                    <tr>
                        <td width="{pct_act:.1f}%" style="background-color: #2563eb; height: 12px;" title="Actions: {pct_act:.1f}%"></td>
                        <td width="{pct_cry:.1f}%" style="background-color: #f59e0b; height: 12px;" title="Crypto: {pct_cry:.1f}%"></td>
                        <td width="{pct_csh:.1f}%" style="background-color: #10b981; height: 12px;" title="Poudre Sèche: {pct_csh:.1f}%"></td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="padding: 0 16px 12px 16px;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td class="alloc-col" style="width: 33.33%; padding: 6px; vertical-align: top;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">
                                <span style="display: inline-block; width: 8px; height: 8px; background-color: #2563eb; border-radius: 2px; margin-right: 4px;"></span>🏛️ Actions / Titres
                            </div>
                            <div style="font-size: 14px; font-weight: 800; color: #1e293b; margin-top: 2px;">
                                {alloc['actions']['val']:,.2f} €
                            </div>
                            <div style="font-size: 11px; color: #475569; margin-top: 1px;">
                                <b>{alloc['actions']['pct']:.1f}%</b> (Cible: {alloc['actions']['target']:.0f}%)
                            </div>
                            <div style="font-size: 10px; margin-top: 2px;">
                                {badge_act}
                            </div>
                        </td>
                        <td class="alloc-col" style="width: 33.33%; padding: 6px; vertical-align: top;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">
                                <span style="display: inline-block; width: 8px; height: 8px; background-color: #f59e0b; border-radius: 2px; margin-right: 4px;"></span>🚀 Crypto-Actifs
                            </div>
                            <div style="font-size: 14px; font-weight: 800; color: #1e293b; margin-top: 2px;">
                                {alloc['crypto']['val']:,.2f} €
                            </div>
                            <div style="font-size: 11px; color: #475569; margin-top: 1px;">
                                <b>{alloc['crypto']['pct']:.1f}%</b> (Cible: {alloc['crypto']['target']:.0f}%)
                            </div>
                            <div style="font-size: 10px; margin-top: 2px;">
                                {badge_cry}
                            </div>
                        </td>
                        <td class="alloc-col" style="width: 33.33%; padding: 6px; vertical-align: top;">
                            <div style="font-size: 11px; color: #64748b; font-weight: 600;">
                                <span style="display: inline-block; width: 8px; height: 8px; background-color: #10b981; border-radius: 2px; margin-right: 4px;"></span>💶 Poudre Sèche
                            </div>
                            <div style="font-size: 14px; font-weight: 800; color: #1e293b; margin-top: 2px;">
                                {alloc['cash']['val']:,.2f} €
                            </div>
                            <div style="font-size: 11px; color: #475569; margin-top: 1px;">
                                <b>{alloc['cash']['pct']:.1f}%</b> (Cible: {alloc['cash']['target']:.0f}%)
                            </div>
                            <div style="font-size: 10px; margin-top: 2px;">
                                {badge_csh}
                            </div>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="padding: 0 16px 12px 16px; font-size: 11px; color: #64748b; border-top: 1px dashed #f1f5f9; padding-top: 8px;">
                <b>Détail Poudre Sèche :</b> Stables & Cash Crypto : <b>{crypto_cash:,.2f} €</b> | Espèces Courtage : <b>{brokerage_cash:,.2f} €</b> | Surplus Livret A : <b>{arbitrable_savings:,.2f} €</b>
            </td>
        </tr>
        {emergency_box}
    </table>
    """


def render_benchmark_alpha_table_html(kpis, benchmarks, horizon_key="24h"):
    port_ret = kpis.get(horizon_key, {}).get("pct", 0.0)

    rows = []
    for name, data in benchmarks.items():
        bench_ret = data.get(horizon_key, 0.0)
        alpha = port_ret - bench_ret

        color_alpha = "#059669" if alpha >= 0 else "#dc2626"
        badge_alpha = f"{alpha:+.2f}%"

        rows.append(f"""
        <tr>
            <td style="padding: 8px 10px; font-size: 12px; font-weight: 600; color: #334155; border-bottom: 1px solid #f1f5f9;">
                {name}
            </td>
            <td style="padding: 8px 10px; font-size: 12px; text-align: center; color: #64748b; border-bottom: 1px solid #f1f5f9;">
                {bench_ret:+.2f}%
            </td>
            <td style="padding: 8px 10px; font-size: 12px; font-weight: 700; text-align: right; color: {color_alpha}; border-bottom: 1px solid #f1f5f9;">
                {badge_alpha}
            </td>
        </tr>
        """)

    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; margin-bottom: 16px; overflow: hidden;">
        <tr>
            <td colspan="3" style="padding: 12px 16px; border-bottom: 1px solid #f1f5f9; background-color: #f8fafc;">
                <div style="font-size: 12px; font-weight: 700; text-transform: uppercase; color: #1e293b; letter-spacing: 0.5px;">
                    🎯 Performance Réelle vs Marché & Alpha ({horizon_key.upper()})
                </div>
            </td>
        </tr>
        <tr>
            <th style="padding: 6px 10px; font-size: 11px; text-align: left; color: #94a3b8; font-weight: 600;">INDICE / ACTIF</th>
            <th style="padding: 6px 10px; font-size: 11px; text-align: center; color: #94a3b8; font-weight: 600;">PERF {horizon_key.upper()}</th>
            <th style="padding: 6px 10px; font-size: 11px; text-align: right; color: #94a3b8; font-weight: 600;">ALPHA PATRIMOINE</th>
        </tr>
        {''.join(rows)}
    </table>
    """


def render_equity_concentration_vigie_html(alerts):
    if not alerts:
        return ""

    items_html = []
    for a in alerts:
        items_html.append(
            f"• <b>{a['name']}</b> : <b>{a['weight_pct']:.1f}%</b> de la poche actions ({a['val']:,.2f} €) — Excédent cap 10% : <b>+{a['delta_eur']:,.2f} €</b>"
        )

    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #fffbeb; border: 1px solid #fef3c7; border-left: 4px solid #f59e0b; border-radius: 8px; margin-bottom: 16px;">
        <tr>
            <td style="padding: 12px 16px;">
                <div style="font-size: 12px; font-weight: 700; color: #b45309; text-transform: uppercase; letter-spacing: 0.5px;">
                    ⚠️ Vigie Surconcentration Actions (&gt; {MAX_EQUITY_CONCENTRATION_PCT:.0f}% du portefeuille)
                </div>
                <div style="font-size: 12px; color: #78350f; margin-top: 6px; line-height: 1.5;">
                    {'<br>'.join(items_html)}
                </div>
            </td>
        </tr>
    </table>
    """


def render_crypto_cockpit_pill():
    if not MACRO_AVAILABLE:
        return ""
    try:
        macro = get_complete_macro_context()
        fng = macro.get("fear_and_greed", {}).get("value", 50)
        fng_class = macro.get("fear_and_greed", {}).get("classification", "Neutral")
        regime = macro.get("regime", {}).get("regime", "BALANCED_ROTATION")
        btc_d = macro.get("metrics", {}).get("btc_dominance", 59.0)

        regime_labels = {
            "RISK_OFF_BLEED": "🚨 RISK-OFF DÉFENSIF",
            "BTC_LED_MARKET": "🧭 MARCHÉ MENÉ PAR BTC",
            "BALANCED_ROTATION": "⚖️ CANAL D'ÉQUILIBRE",
            "ALT_EXPANSION": "🟢 ALTSEASON ACTIVE",
        }
        regime_txt = regime_labels.get(regime, regime)

        return f"""
        <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #0f172a; border-radius: 8px; margin-bottom: 16px; border-left: 4px solid #38bdf8;">
            <tr>
                <td style="padding: 10px 14px; font-size: 11px; color: #cbd5e1;">
                    <b style="color: #38bdf8;">⚡ VIGIE COCKPIT CRYPTO (SSOT) :</b> {regime_txt} (BTC.D : <b>{btc_d:.1f}%</b>) | Sentiment : <b>{fng}/100</b> ({fng_class})
                </td>
            </tr>
        </table>
        """
    except Exception:
        return ""


def collect_closed_trades_summary(days: int) -> dict:
    """Agrège les trades clôturés (Actions + Crypto) sur les `days` derniers jours."""
    cut = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    items = []
    if EQUITY_DB_AVAILABLE:
        try:
            from equity_db_manager import get_closed_equity_history
            for c in get_closed_equity_history():
                c_date = str(c[9] or "")[:10]
                pnl_e = float(c[6] or 0.0)
                pnl_p = float(c[7] or 0.0)
                reason_s = str(c[10] or "")
                if c_date >= cut and not (abs(pnl_e) < 0.01 and abs(pnl_p) < 0.01) and not any(k in reason_s.upper() for k in ("GHOST", "RECLASSIFIED")):
                    items.append({
                        "source": "Actions",
                        "symbol": str(c[1]),
                        "pnl_eur": pnl_e,
                        "pnl_pct": pnl_p,
                        "reason": reason_s,
                        "closed_at": c_date,
                    })
        except Exception:
            pass
    try:
        from db_manager import get_closed_trades_history
        for c in get_closed_trades_history():
            c_date = str(c[9] or "")[:10]
            pnl_e = float(c[6] or 0.0)
            pnl_p = float(c[7] or 0.0)
            reason_s = str(c[10] or "")
            if c_date >= cut and not (abs(pnl_e) < 0.01 and abs(pnl_p) < 0.01) and not any(k in reason_s.upper() for k in ("GHOST", "RECLASSIFIED")):
                items.append({
                    "source": "Crypto",
                    "symbol": str(c[1]),
                    "pnl_eur": pnl_e,
                    "pnl_pct": pnl_p,
                    "reason": reason_s,
                    "closed_at": c_date,
                })
    except Exception:
        pass

    items.sort(key=lambda x: x["closed_at"], reverse=True)
    total_pnl = sum(i["pnl_eur"] for i in items)
    wins = sum(1 for i in items if i["pnl_eur"] > 0)
    losses = sum(1 for i in items if i["pnl_eur"] < 0)
    win_rate = (wins / len(items) * 100.0) if items else 0.0
    prompt_lines = [f"• [{i['source']}] {i['symbol']}: {i['pnl_eur']:+.2f}€ ({i['pnl_pct']:+.1f}%, {i['reason']})" for i in items]
    prompt_block = f"\nBILAN DES CLÔTURES ({days} DERNIERS JOURS — PnL net {total_pnl:+.2f} €, Win Rate {win_rate:.0f}%) :\n" + "\n".join(prompt_lines) + "\n" if items else ""
    return {
        "days": days,
        "items": items,
        "total_pnl_eur": round(total_pnl, 2),
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(win_rate, 1),
        "prompt_block": prompt_block,
    }


def render_closed_trades_card_html(closed_summary: dict) -> str:
    """Rend une carte récapitulative des trades clôturés (éditions Hebdo/Mensuelle)."""
    if not closed_summary or not closed_summary.get("items"):
        return ""
    items = closed_summary["items"]
    tot_pnl = closed_summary["total_pnl_eur"]
    wr = closed_summary["win_rate_pct"]
    days = closed_summary["days"]
    tot_color = "#059669" if tot_pnl >= 0 else "#dc2626"

    rows_html = []
    for it in items[:8]:
        c_col = "#059669" if it["pnl_eur"] >= 0 else "#dc2626"
        rows_html.append(f"""
        <tr>
            <td style="padding: 6px 10px; font-size: 11px; color: #334155; border-bottom: 1px solid #f1f5f9;">
                <b>{it['symbol']}</b> <span style="color:#64748b;">({it['source']})</span>
            </td>
            <td style="padding: 6px 10px; font-size: 11px; color: #64748b; text-align: center; border-bottom: 1px solid #f1f5f9;">
                {it['closed_at']}
            </td>
            <td style="padding: 6px 10px; font-size: 11px; font-weight: 700; color: {c_col}; text-align: right; border-bottom: 1px solid #f1f5f9;">
                {it['pnl_eur']:+.2f} € ({it['pnl_pct']:+.1f}%)
            </td>
        </tr>
        """)

    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; margin-bottom: 16px; overflow: hidden;">
        <tr>
            <td colspan="3" style="padding: 12px 16px; border-bottom: 1px solid #f1f5f9; background-color: #f8fafc;">
                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                        <td style="font-size: 12px; font-weight: 700; text-transform: uppercase; color: #1e293b; letter-spacing: 0.5px;">
                            🏁 Trades Clôturés ({days}j) — {len(items)} opération(s)
                        </td>
                        <td align="right" style="font-size: 11px; font-weight: 700; color: {tot_color};">
                            Net : {tot_pnl:+.2f} € | WR {wr:.0f}%
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        {''.join(rows_html)}
    </table>
    """


def build_action_required_items(equity_alerts, eq_pockets, sal_data) -> list[str]:
    """Synthèse déterministe des actions urgentes à traiter aujourd'hui (cap, SL manquant, Time-Stop, calendrier)."""
    actions = []
    ct = eq_pockets.get("ct_speculative", {})
    if ct.get("is_over_cap"):
        actions.append(
            f"🛑 <b>Poche Spéculative Actions au-dessus du cap ({ct['pct']:.1f}% &gt; 6%)</b> : geler toute nouvelle ouverture Play et recycler les profits vers le Cœur ETF."
        )
    for a in (equity_alerts or [])[:3]:
        actions.append(
            f"⚠️ <b>Surconcentration {a['name']} ({a['weight_pct']:.1f}%)</b> : excédent de +{a['delta_eur']:,.0f} € au-dessus du cap {a['cap_pct']:.0f}%."
        )

    today = datetime.date.today()
    # Vérification Time-Stop (>= 21j en ENTRY) et SL manquant sur Actions
    if EQUITY_DB_AVAILABLE:
        try:
            for r in get_open_speculative_equities():
                sym_e, sl_e, step_e, taken_e = r[1], float(r[10] or 0.0), str(r[11] or "ENTRY"), r[15]
                if sl_e <= 0:
                    actions.append(f"🚨 <b>[Actions] {sym_e}</b> : aucun Stop-Loss configuré en BDD.")
                if step_e == "ENTRY" and taken_e:
                    try:
                        d_open = (today - datetime.date.fromisoformat(str(taken_e)[:10])).days
                        if d_open >= 21:
                            actions.append(f"⏳ <b>[Actions] {sym_e} ({d_open}j en ENTRY)</b> : seuil Time-Stop atteint (21–30j), réévaluer clôture.")
                    except Exception:
                        pass
        except Exception:
            pass

    # Vérification Time-Stop (>= 21j en ENTRY) et SL manquant sur Crypto
    try:
        from db_manager import get_open_positions
        for t in get_open_positions():
            sym_c = t[1]
            sl_c = float(t[7] or 0.0) if len(t) > 7 else 0.0
            step_c = str(t[9] or "ENTRY") if len(t) > 9 else "ENTRY"
            taken_c = t[10] if len(t) > 10 else None
            if sl_c <= 0:
                actions.append(f"🚨 <b>[Crypto] {sym_c}</b> : aucun Stop-Loss configuré en BDD.")
            if step_c == "ENTRY" and taken_c:
                try:
                    d_open = (today - datetime.date.fromisoformat(str(taken_c)[:10])).days
                    if d_open >= 21:
                        actions.append(f"⏳ <b>[Crypto] {sym_c} ({d_open}j en ENTRY)</b> : seuil Time-Stop atteint (21–30j), arbitrer.")
                except Exception:
                    pass
    except Exception:
        pass

    if sal_data.get("is_peg_campaign_month"):
        actions.append("🎯 <b>Campagne Abondement PEG EDF active ce mois</b> : flécher en priorité vos primes vers le PEE.")
    elif sal_data.get("detail_label"):
        actions.append(f"💶 <b>Échéance salariale du mois</b> : {sal_data['detail_label'].strip('() ')} — planifier l'allocation vers le PEA BoursoBank.")

    return actions


def render_action_required_card_html(actions: list[str]) -> str:
    if not actions:
        return ""
    body = "<br>".join(f"• {a}" for a in actions)
    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #fef2f2; border: 1px solid #fecaca; border-left: 4px solid #dc2626; border-radius: 8px; margin-bottom: 14px;">
        <tr>
            <td style="padding: 12px 16px;">
                <div style="font-size: 12px; font-weight: 800; color: #991b1b; text-transform: uppercase; letter-spacing: 0.5px;">
                    🚨 Actions &amp; Vigies Prioritaires ({len(actions)})
                </div>
                <div style="font-size: 12px; color: #7f1d1d; margin-top: 6px; line-height: 1.55;">
                    {body}
                </div>
            </td>
        </tr>
    </table>
    """


def render_ath_ytd_strip_html(kpi_data: dict) -> str:
    ath = kpi_data.get("ath", {})
    ytd = kpi_data.get("ytd", {})
    ath_val = ath.get("val", kpi_data.get("total_today", 0.0))
    ath_dd = ath.get("drawdown_pct", 0.0)
    if ath.get("is_new_ath"):
        ath_txt = f'<span style="color:#059669;font-weight:700;">🏆 Nouveau ATH ({ath_val:,.0f} €)</span>'
    else:
        ath_txt = f'<b>ATH :</b> {ath_val:,.0f} € (<span style="color:#dc2626;font-weight:700;">{ath_dd:+.2f}%</span>)'

    if ytd.get("ref_date") and ytd["ref_date"] != "N/A":
        y_col = "#059669" if ytd["pct"] >= 0 else "#dc2626"
        ytd_txt = f'<b>YTD :</b> <span style="color:{y_col};font-weight:700;">{ytd["pct"]:+.2f}% ({ytd["diff"]:+,.0f} €)</span>'
    else:
        ytd_txt = "<b>YTD :</b> N/A"

    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; margin-top: 6px;">
        <tr>
            <td style="padding: 8px 12px; font-size: 11px; color: #475569; text-align: center;">
                {ath_txt} &nbsp;•&nbsp; {ytd_txt}
            </td>
        </tr>
    </table>
    """


def render_compact_macro_strip_html(eq_pockets: dict) -> str:
    """Bandeau macro synthétique Bourse + Crypto pour l'édition quotidienne."""
    mc = eq_pockets.get("macro_compass", {})
    vix = mc.get("vix", 19.0)
    cw8_sma = mc.get("cw8_dist_sma200_pct", 0.0)
    stars = mc.get("macro_stars", 4)
    eq_line = f"🏛️ <b>Bourse :</b> {stars}/5 ⭐ | VIX <b>{vix:.1f}</b> | CW8/SMA200 <b>{cw8_sma:+.1f}%</b>"

    cry_line = ""
    if MACRO_AVAILABLE:
        try:
            macro = get_complete_macro_context()
            fng = macro.get("fear_and_greed", {}).get("value", 50)
            regime = macro.get("regime", {}).get("regime", "BALANCED_ROTATION")
            btc_d = macro.get("metrics", {}).get("btc_dominance", 59.0)
            cry_line = f"<br>🚀 <b>Crypto :</b> <code>{regime}</code> | BTC.D <b>{btc_d:.1f}%</b> | F&amp;G <b>{fng}/100</b>"
        except Exception:
            pass

    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #0f172a; border-radius: 8px; margin-bottom: 14px; border-left: 4px solid #38bdf8;">
        <tr>
            <td style="padding: 10px 14px; font-size: 11px; color: #cbd5e1; line-height: 1.6;">
                {eq_line}{cry_line}
            </td>
        </tr>
    </table>
    """


def render_geo_breakdown_card_html(geo_res: dict) -> str:
    """Rend la carte HTML d'Exposition Géographique par Transparence (Édition Mensuelle)."""
    if not geo_res or geo_res.get("total_geo_eur", 0.0) <= 0:
        return ""
    regs = geo_res.get("regions", {})
    rows_html = []
    for k in ("US_NA", "FRANCE", "EUROPE_EX_FR", "JAPAN", "APAC_EM", "OTHER"):
        r = regs.get(k)
        if not r:
            continue
        pct = r["pct"]
        bar_w = max(2, min(100, int(round(pct))))
        d_acwi = r["delta_vs_acwi"]
        d_col = "#059669" if abs(d_acwi) <= 5.0 else ("#d97706" if d_acwi > 5.0 else "#2563eb")
        rows_html.append(f"""
        <tr>
            <td style="padding: 5px 10px; font-size: 11px; color: #334155; width: 38%;">{r['label']}</td>
            <td style="padding: 5px 6px; width: 32%;">
                <div style="background-color: #f1f5f9; border-radius: 4px; height: 8px; width: 100%;">
                    <div style="background-color: {r['color']}; border-radius: 4px; height: 8px; width: {bar_w}%;"></div>
                </div>
            </td>
            <td style="padding: 5px 10px; font-size: 11px; text-align: right; color: #0f172a; font-weight: 700; width: 30%;">
                {pct:.1f}% <span style="font-size:10px;font-weight:600;color:{d_col};">({d_acwi:+.1f} vs ACWI)</span>
            </td>
        </tr>
        """)

    non_geo = geo_res.get("total_non_geo_eur", 0.0)
    non_geo_note = (
        f" • Actifs hors périmètre géo (Or, Crypto ETP…) : <b>{non_geo:,.0f} €</b>"
        if non_geo > 0 else ""
    )

    return f"""
    <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; margin-bottom: 16px; overflow: hidden;">
        <tr>
            <td colspan="3" style="padding: 12px 16px; border-bottom: 1px solid #f1f5f9; background: linear-gradient(135deg, #f8fafc 0%, #f1f5f9 100%);">
                <div style="font-size: 12px; font-weight: 700; text-transform: uppercase; color: #1e293b; letter-spacing: 0.5px;">
                    🌍 Exposition Géographique (Look-Through • Base {geo_res['total_geo_eur']:,.0f} €)
                </div>
            </td>
        </tr>
        {''.join(rows_html)}
        <tr>
            <td colspan="3" style="padding: 8px 14px; background-color: #f8fafc; border-top: 1px dashed #e2e8f0; font-size: 10px; color: #64748b;">
                Benchmark de référence : MSCI ACWI (64% US • 3% FR • 12% EU ex-FR • 5.5% JP • 12.5% Ém.){non_geo_note}
            </td>
        </tr>
    </table>
    """


def build_responsive_email_wrapper(title, total_today, kpi_data, benchmarks, equity_alerts, div_metrics, re_data, sal_data, eq_pockets, ai_body_html, used_model, period_type="daily", horizon_key="24h", closed_summary=None):
    date_str = datetime.date.today().strftime("%d/%m/%Y")
    alloc = compute_asset_allocation(kpi_data)

    kpi_24h_html = render_kpi_card_html("Variation 24h", kpi_data["24h"])
    kpi_7d_html = render_kpi_card_html("Variation 7 Jours", kpi_data["7d"])
    kpi_30d_html = render_kpi_card_html("Variation 30 Jours", kpi_data["30d"])
    ath_ytd_html = render_ath_ytd_strip_html(kpi_data)

    action_items = build_action_required_items(equity_alerts, eq_pockets, sal_data)
    action_required_html = render_action_required_card_html(action_items)

    show_all_daily = os.getenv("DIGEST_SHOW_ALL_CARDS_DAILY", "false").lower() == "true"

    # Densité adaptative par cadence : Daily = brief 60s ; Weekly = +4 Poches & Clôtures ; Monthly = +360° Immo/Salaire/Rente/Géo
    thermometer_html = render_allocation_thermometer_html(alloc)
    benchmark_table_html = render_benchmark_alpha_table_html(kpi_data, benchmarks, horizon_key)
    closed_trades_html = render_closed_trades_card_html(closed_summary) if period_type in ("weekly", "monthly") else ""
    geo_card_html = render_geo_breakdown_card_html(eq_pockets.get("geo_breakdown")) if period_type == "monthly" else ""

    if period_type == "daily" and not show_all_daily:
        immo_360_html = ""
        equity_pockets_html = ""
        salary_cashflow_html = ""
        passive_income_html = ""
        vigie_equity_html = ""  # Déjà synthétisée dans Actions Requises en tête
        cockpit_pill_html = render_compact_macro_strip_html(eq_pockets)
    elif period_type == "weekly":
        immo_360_html = ""
        equity_pockets_html = render_equity_pockets_card_html(eq_pockets)
        salary_cashflow_html = ""
        passive_income_html = ""
        vigie_equity_html = render_equity_concentration_vigie_html(equity_alerts)
        cockpit_pill_html = render_crypto_cockpit_pill()
    else:
        immo_360_html = render_real_estate_360_card_html(kpi_data, re_data) if period_type == "monthly" else ""
        equity_pockets_html = render_equity_pockets_card_html(eq_pockets)
        salary_cashflow_html = render_salary_cashflow_card_html(sal_data, div_metrics, re_data)
        passive_income_html = render_passive_income_card_html(div_metrics, re_data)
        vigie_equity_html = render_equity_concentration_vigie_html(equity_alerts)
        cockpit_pill_html = render_crypto_cockpit_pill()

    cta_links = []
    if os.getenv("COCKPIT_CRYPTO_URL"):
        cta_links.append(f'<a href="{os.getenv("COCKPIT_CRYPTO_URL")}" style="color:#0284c7;text-decoration:none;font-weight:700;">🚀 Cockpit Crypto</a>')
    if os.getenv("COCKPIT_EQUITY_URL"):
        cta_links.append(f'<a href="{os.getenv("COCKPIT_EQUITY_URL")}" style="color:#0284c7;text-decoration:none;font-weight:700;">🏛️ Cockpit Actions</a>')
    cta_links.append('<a href="https://app.finary.com" style="color:#0284c7;text-decoration:none;font-weight:700;">📊 Ouvrir Finary</a>')
    footer_cta_html = f'<div style="padding-top: 8px;">{" &nbsp;•&nbsp; ".join(cta_links)}</div>'

    h_kpi = kpi_data.get(horizon_key, {})
    h_pct = h_kpi.get("pct", 0.0)
    h_diff = h_kpi.get("diff", 0.0)
    cw8_ret = benchmarks.get("MSCI World", {}).get(horizon_key, 0.0)
    alpha_cw8 = h_pct - cw8_ret
    dry_p = alloc.get("cash_details", {}).get("total_dry_powder", 0.0)
    vix_val = eq_pockets.get("macro_compass", {}).get("vix", 0.0)
    preheader_txt = (
        f"Patrimoine {total_today:,.0f} € ({h_diff:+,.0f} € / {h_pct:+.2f}%) • "
        f"Alpha CW8 {alpha_cw8:+.2f}% • Poudre sèche {dry_p:,.0f} € • VIX {vix_val:.1f}"
    )

    return f"""<!DOCTYPE html>
<html lang="fr" xmlns="http://www.w3.org/1999/xhtml">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="X-UA-Compatible" content="IE=edge">
    <meta name="color-scheme" content="light dark">
    <meta name="supported-color-schemes" content="light dark">
    <title>{title}</title>
    <style type="text/css">
        body, table, td, a {{ -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%; }}
        table, td {{ mso-table-lspace: 0pt; mso-table-rspace: 0pt; }}
        img {{ -ms-interpolation-mode: bicubic; border: 0; outline: none; text-decoration: none; }}
        body {{ margin: 0; padding: 20px 0; background-color: #f3f4f6; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
        pre {{ white-space: pre-wrap; word-wrap: break-word; font-size: 11px; line-height: 1.45; background-color: #0f172a; color: #e2e8f0; padding: 12px 14px; border-radius: 8px; border-left: 4px solid #38bdf8; overflow-x: auto; }}
        
        @media only screen and (max-width: 580px) {{
            .main-container {{ width: 100% !important; border-radius: 0 !important; }}
            .kpi-column {{ display: block !important; width: 100% !important; padding: 4px 0 !important; }}
            .alloc-col {{ display: block !important; width: 100% !important; padding: 8px 4px !important; border-bottom: 1px solid #f1f5f9; }}
            .mobile-padding {{ padding: 16px 12px !important; }}
            .hero-amount {{ font-size: 28px !important; }}
        }}
        @media (prefers-color-scheme: dark) {{
            body {{ background-color: #0f172a !important; color: #f8fafc !important; }}
            .main-container {{ background-color: #1e293b !important; border-color: #334155 !important; }}
            .card-box {{ background-color: #0f172a !important; border-color: #334155 !important; color: #f8fafc !important; }}
        }}
    </style>
</head>
<body style="margin: 0; padding: 20px 0; background-color: #f3f4f6;">
    <div style="display:none;font-size:1px;color:#f3f4f6;line-height:1px;max-height:0px;max-width:0px;opacity:0;overflow:hidden;">
        {preheader_txt}
    </div>
    <center>
        <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%" style="table-layout: fixed;">
            <tr>
                <td align="center">
                    <table role="presentation" class="main-container" width="600" border="0" cellpadding="0" cellspacing="0" style="max-width: 600px; width: 100%; background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.05);">
                        
                        <!-- HEADER & VALEUR GLOBALE -->
                        <tr>
                            <td class="mobile-padding" style="background: linear-gradient(135deg, #1e293b 0%, #0f172a 100%); padding: 28px 24px; text-align: center; color: #ffffff;">
                                <div style="font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 1.2px; color: #38bdf8; padding-bottom: 6px;">
                                    {title}
                                </div>
                                <div style="font-size: 12px; color: #94a3b8; padding-bottom: 12px;">
                                    Édition du {date_str} • Consolidation Patrimoniale Globale
                                </div>
                                <div class="hero-amount" style="font-size: 34px; font-weight: 800; color: #ffffff; letter-spacing: -0.5px;">
                                    {total_today:,.2f} €
                                </div>
                                <div style="font-size: 12px; color: #cbd5e1; padding-top: 4px;">
                                    Patrimoine Actif Consolidé (Titres + Crypto + Poudre Sèche)
                                </div>
                            </td>
                        </tr>

                        <!-- TABLEAU DE BORD KPI RESPONSIVE -->
                        <tr>
                            <td style="padding: 16px 18px 8px 18px; background-color: #f8fafc;">
                                <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                                    <tr>
                                        {kpi_24h_html}
                                        {kpi_7d_html}
                                        {kpi_30d_html}
                                    </tr>
                                </table>
                                {ath_ytd_html}
                            </td>
                        </tr>

                        <!-- ACTIONS PRIORITAIRES, THERMOMÈTRE, POCHES & BENCHMARKS (DENSITÉ ADAPTATIVE) -->
                        <tr>
                            <td style="padding: 8px 18px 0 18px; background-color: #f8fafc;">
                                {action_required_html}
                                {immo_360_html}
                                {thermometer_html}
                                {equity_pockets_html}
                                {geo_card_html}
                                {closed_trades_html}
                                {salary_cashflow_html}
                                {passive_income_html}
                                {vigie_equity_html}
                                {cockpit_pill_html}
                                {benchmark_table_html}
                            </td>
                        </tr>

                        <!-- CORPS DU RAPPORT (ANALYSE & CONSEIL GEMINI) -->
                        <tr>
                            <td class="mobile-padding card-box" style="padding: 20px; font-size: 14px; line-height: 1.6; color: #334155;">
                                {ai_body_html}
                            </td>
                        </tr>

                        <!-- FOOTER INSTITUTIONNEL -->
                        <tr>
                            <td style="background-color: #f8fafc; border-top: 1px solid #e2e8f0; padding: 18px 20px; text-align: center; font-size: 11px; color: #94a3b8;">
                                <div>Digest Automatisé • Serveur GCP <code>finary-digest-server</code></div>
                                <div style="padding-top: 4px;">Modèle d'analyse IA : <b>{used_model}</b></div>
                                {footer_cta_html}
                            </td>
                        </tr>

                    </table>
                </td>
            </tr>
        </table>
    </center>
</body>
</html>
"""


def load_wealth_advisory_instructions():
    if os.path.exists(ADVISORY_PROMPT_FILE):
        try:
            with open(ADVISORY_PROMPT_FILE, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    return "Consulte exclusivement les comptes existants (CTO BoursoBank, CTO LCL, PEE EDF, Mon Petit Placement, Crypto, Livret A). Priorité PEA BoursoBank pour ETF Cœur ; zéro Assurance-Vie."


def generate_enhanced_analysis_html(kpi_data, movers_data, top_positions, benchmarks, equity_alerts, div_metrics, re_data, sal_data, eq_pockets, period_type):
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return None

    client = genai.Client(api_key=api_key)

    titles = {
        "daily": "📊 Synthèse Quotidienne du Portefeuille",
        "weekly": "🗓️ Bilan Hebdomadaire du Portefeuille (7 jours)",
        "monthly": "📈 Synthèse Mensuelle du Portefeuille (30 jours)"
    }
    horizon_map = {"daily": "24h", "weekly": "7d", "monthly": "30d"}
    current_horizon = horizon_map[period_type]

    alloc = compute_asset_allocation(kpi_data)
    cd = alloc.get("cash_details", {})
    advisory_doctrine = load_wealth_advisory_instructions()

    benchmarks_summary = []
    port_ret = kpi_data[current_horizon]["pct"]
    for b_name, b_val in benchmarks.items():
        b_ret = b_val.get(current_horizon, 0.0)
        alpha = port_ret - b_ret
        benchmarks_summary.append(f"• {b_name} : {b_ret:+.2f}% (Alpha Portefeuille : {alpha:+.2f}%)")

    vigie_summary = (
        "\n".join([f"• {a['name']}: {a['weight_pct']:.1f}% (> cap {a['cap_pct']:.0f}%)" for a in equity_alerts])
        if equity_alerts else "Aucun actif en surconcentration critique."
    )

    spec_list = eq_pockets.get("spec_lines_preview") or []
    spec_detail_str = ", ".join(spec_list) if spec_list else "Aucune"
    b_det = cd.get("brokerage_cash_details") or []
    brokerage_details_str = " | ".join(b_det) if b_det else "N/A"

    # Ventilation SSOT des 4 poches internes Crypto (évite toute contradiction avec le Cockpit Crypto)
    crypto_4p_block = "Non disponible (déléguer toute décision intra-crypto au Cockpit Crypto SSOT)."
    if CRYPTO_ADVISOR_AVAILABLE:
        try:
            c4 = calculate_unified_crypto_categories()
            crypto_4p_block = (
                f"Majeures (BTC/ETH): {c4.get('btc_eth', 0):,.2f} € ({c4.get('btc_eth_pct', 0):.1f}% vs cible 55%) | "
                f"CORE: {c4.get('core', 0):,.2f} € ({c4.get('core_pct', 0):.1f}% vs cible 22%) | "
                f"Spéculatif Swing: {c4.get('speculative', 0):,.2f} € ({c4.get('speculative_pct', 0):.1f}% vs cible 10% / max 12%) | "
                f"Cash & Stables internes: {c4.get('stables_cash', 0):,.2f} € ({c4.get('stables_cash_pct', 0):.1f}% vs cible 13% nom. / 9% dyn.)"
            )
        except Exception:
            pass

    # Statuts qualitatifs MT_CORE_ETF issus de equity_wealth.db (cohérence avec le Cockpit Actions)
    core_etf_meta_str = "Aucun statut spécifique enregistré."
    if EQUITY_DB_AVAILABLE:
        try:
            from equity_db_manager import get_all_core_etf_metadata
            _eq_meta = get_all_core_etf_metadata()
            if _eq_meta:
                core_etf_meta_str = " | ".join(
                    f"{k}: {v.get('thesis_status', 'ACTIVE')}" for k, v in list(_eq_meta.items())[:12]
                )
        except Exception:
            pass

    closed_summary = None
    closed_summary_block = ""
    if period_type in ("weekly", "monthly"):
        lb_days = 7 if period_type == "weekly" else 30
        closed_summary = collect_closed_trades_summary(lb_days)
        closed_summary_block = closed_summary["prompt_block"]

    geo_prompt_line = ""
    if eq_pockets.get("geo_breakdown"):
        try:
            from equity_geo_engine import format_geo_prompt_summary
            geo_prompt_line = f"\n  • Exposition Géographique Look-Through (hors Or/Crypto ETP) : {format_geo_prompt_summary(eq_pockets['geo_breakdown'], 'Actions Global')}"
        except Exception:
            pass

    nl = "\n"
    prompt = f"""{advisory_doctrine}

---

### DONNÉES DU PORTEFEUILLE ACTIF & PATRIMOINE 360° :
- Type de Rapport : {titles[period_type]} (Horizon: {period_type.upper()})
- Valeur Financière Investissable : {kpi_data['total_today']:,.2f} €
- Ventilation Réelle vs Cibles :
  • Actions & Titres : {alloc['actions']['val']:,.2f} € ({alloc['actions']['pct']:.1f}% vs cible {alloc['actions']['target']:.0f}%)
  • Crypto-actifs   : {alloc['crypto']['val']:,.2f} € ({alloc['crypto']['pct']:.1f}% vs cible {alloc['crypto']['target']:.0f}%)
  • Poudre Sèche    : {alloc['cash']['val']:,.2f} € ({alloc['cash']['pct']:.1f}% vs cible {alloc['cash']['target']:.0f}%)
- Détail Trésorerie :
  • Poudre Sèche active : {cd.get('total_dry_powder', 0):,.2f} € (Stables crypto: {cd.get('crypto_cash', 0):,.2f} € | Espèces courtage: {cd.get('brokerage_cash', 0):,.2f} € [{brokerage_details_str}] | Surplus Livret A: {cd.get('arbitrable_savings', 0):,.2f} €)
  • Matelas de Sécurité Sanctuarisé (Livret A LCL) : {cd.get('emergency_cushion', 0):,.2f} € (Exclu des investissements)
- Métriques Immobilières & Bilan 360° :
  • Immobilier Brut : {re_data['total_gross_re']:,.2f} € (RP 6 Rue Blanchard: 458 k€ | Locatif LMNP 2 Allée Valéry Larbaud: 165,4 k€)
  • Dette Immobilière Active (Prêt n°127314) : -{re_data['active_loan_crd']:,.2f} € (Échéance: {re_data['monthly_loan_payment']:,.2f} €/mois)
  • Actif Net Immobilier : {re_data['net_re']:,.2f} €
  • Patrimoine Net Global Consolidé (Financier + Immobilier Net) : {kpi_data['total_today'] + re_data['net_re']:,.2f} €
- Gouvernance des 4 Poches Actions & Boussole Macro Bourse (SSOT equity_wealth.db) :
  • Boussole Macro Bourse : Régime {eq_pockets['macro_compass'].get('regime')} ({eq_pockets['macro_compass'].get('macro_stars')}/5 ⭐) | VIX : {eq_pockets['macro_compass'].get('vix')} | MSCI World vs SMA200 : {eq_pockets['macro_compass'].get('cw8_dist_sma200_pct'):+.1f}%
  • 1. Socle Salarial & Retraite (LT_SALARIAL) : {eq_pockets['lt_salarial']['val']:,.2f} € ({eq_pockets['lt_salarial']['pct']:.1f}%) [Intouchable]
  • 2. Cœur Indiciel & Fonds (MT_CORE_ETF) : {eq_pockets['mt_core_etf']['val']:,.2f} € ({eq_pockets['mt_core_etf']['pct']:.1f}%) — Thèses BDD : {core_etf_meta_str}
  • 3. Poche Spéculative 'Actions Chocs' (CT_SPECULATIVE) : {eq_pockets['ct_speculative']['val']:,.2f} € ({eq_pockets['ct_speculative']['pct']:.1f}% vs cap strict ≤ 6.0%) — Lignes : {spec_detail_str}
  • 4. Poudre Sèche Bourse : {eq_pockets['cash_bourse']['val']:,.2f} € ({eq_pockets['cash_bourse']['pct']:.1f}%){geo_prompt_line}
- Gouvernance Interne des 4 Poches Crypto (SSOT Cockpit Crypto — LECTURE SEULE POUR COHÉRENCE) :
  • {crypto_4p_block}
- Flux Financiers Globaux (Activité + Passif) :
  • Salaire Net du Mois en cours : {sal_data['current_month_salary']:,.2f} € {sal_data['detail_label']} (Socle mensuel: {sal_data['base_salary']:,.2f} €)
  • Revenus Passifs Mensuels : {div_metrics['monthly_passive_income']:,.2f} € / mois (Loyers LMNP 791 € + Dividendes titres + Intérêts Livret A)
  • Total Entrées Nettes du Mois : {sal_data['total_inflows_month']:,.2f} €
  • Solde Net Après Mensualité RP : {sal_data['net_free_cash_flow_month']:,.2f} € / mois
  • Taux d'Indépendance Financière : {sal_data['independence_ratio']:.1f}% (Revenus passifs / Salaire socle)
  • Vigie Campagne Abondement PEG EDF : {'ACTIVE CE MOIS (Sécuriser abondement PEE en priorité)' if sal_data['is_peg_campaign_month'] else 'Inactive ce mois'}
- Performance du Portefeuille ({current_horizon}) : {kpi_data[current_horizon]['pct']:+.2f}% ({kpi_data[current_horizon]['diff']:+,.2f} €)

BENCHMARKS RÉELS & ALPHA MESURÉS EN DIRECT ({current_horizon}) :
{nl.join(benchmarks_summary)}

VIGIE SURCONCENTRATION ACTIONS (SEUIL > 10%) :
{vigie_summary}

MOUVEMENTS DE LA PÉRIODE ({period_type.upper()}) :
{movers_data}
{closed_summary_block}
PRINCIPALES POSITIONS EN PORTEFEUILLE :
{", ".join(top_positions)}

CONSIGNES DE RÉDACTION :

1. **Commentaire Macro & Analyse de l'Alpha** :
   - Explique la performance du portefeuille face aux indices de référence.
2. **Moteurs de Performance (Top / Flops) & Mouvements d'Ordres** :
   - Cartes stylisées pour les principaux mouvements de marché.
   - RÈGLE ABSOLUE : Toute ligne listée dans `MOUVEMENTS D'ORDRES EXÉCUTÉS` correspond à un arbitrage volontaire (vente partielle / prise de profit ou achat) et NON à un krach du titre. Présente-la comme une prise de profit / rotation réussie et ne génère JAMAIS d'alerte de chute boursière sur ces lignes.
3. **🎯 CONSEILS TACTIQUES & ARBITRAGES PATRIMONIAUX (HORIZON : {period_type.upper()})** :
   - Applique strictement la doctrine de l'horizon {period_type.upper()}.
   - Rappel formel : interdiction de suggérer une Assurance-Vie. Le **PEA BoursoBank** est ouvert et prioritaire pour les ETF Cœur (`WPEA`, `CW8`, `ESE`, `MEUD`). Travaille uniquement avec le CTO BoursoBank, le CTO LCL, le PEE avec abondement, Mon Petit Placement, la Crypto ou le surplus Livret A.
   - Respecte le cloisonnement des 4 poches Actions (Poche Spéculative plafonnée à 6 % max, profits recyclés vers le Cœur ETF MT/LT), les statuts qualitatifs `MT_CORE_ETF` ci-dessus, et ne recommande JAMAIS de vendre 50% sur une ligne `[TP1_DONE / FREE RIDE]` (les ajustements tactiques SL/TP1/entrées des lignes Play relèvent du Cockpit Actions). Distingue la Poudre Sèche immédiate ({cd.get('total_dry_powder', 0):,.2f} €) du Flux projeté fin de mois ({sal_data['net_free_cash_flow_month']:,.2f} €).
   - PRINCIPE DE SUBSIDIARITÉ CRYPTO (STRICT) : Ne génère JAMAIS de ticket d'achat ou de vente sur un actif crypto spécifique (BTC, ETH, altcoins) et ne propose JAMAIS de dépenser les stablecoins internes OKX/Kraken (qui relèvent exclusivement du Cockpit Crypto SSOT et de sa réserve cash dynamique). Si la poche Crypto globale est sous-pondérée (< cible 8 %), tu peux uniquement suggérer un virement fiat externe vers la poche Crypto en renvoyant l'allocation interne (Majeures vs CORE vs Spéculatif) au Cockpit Crypto.
   - Si une opportunité nette se dégage, produis impérativement le ticket d'arbitrage normé dans un bloc <pre> stylisé.
4. **📅 Agenda Financier & Catalyseurs Clés** :
   - Événements clés des 7 à 14 prochains jours pour les principales positions.

RÈGLES STRICTES DE FORMATAGE & FIABILITÉ :
- N'utilise JAMAIS de syntaxe LaTeX ($...$) dans le texte ou dans les balises <pre> (écris '> 10 k€' en texte brut).
- Utilise les codes ISIN exacts : IE0002XZSH01 (WPEA) et FR0011550185 (ESE).
- Ne cite une décision passée ou future de banque centrale (Fed, BCE) que si elle est formellement confirmée par tes résultats de recherche Web du jour ; n'extrapole jamais une réunion FOMC/BCE non vérifiée.
- Ne génère PAS les balises <html>, <head>, <body>, le conteneur principal ni le tableau des indices. Rends uniquement des blocs HTML propres."""

    free_key = os.getenv("GEMINI_API_KEY_FREE", "").strip()
    free_client = genai.Client(api_key=free_key) if free_key else None
    active_client = client

    try:
        _cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "gemini_config.json")
        with open(_cfg_path, "r", encoding="utf-8") as _cf:
            _gcfg = json.load(_cf)
        modeles = _gcfg.get("models_priority", ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"])
        _t_budget = int(_gcfg.get("hydrogen_thinking_budget", 1024))
    except Exception:
        modeles = ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
        _t_budget = 1024

    def _call_with_timeout(cli, m_name, cfg_obj, timeout_sec=60):
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            fut = ex.submit(
                cli.models.generate_content,
                model=m_name,
                contents=prompt,
                config=cfg_obj,
            )
            return fut.result(timeout=timeout_sec)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

    for modele in modeles:
        is_hydrogen = any(k in modele.lower() for k in ("hydrogen", "helium"))
        cfg_search = {"tools": [{"google_search": {}}]}
        cfg_std = {}
        if is_hydrogen and _t_budget >= 0:
            cfg_search["thinking_config"] = {"thinking_level": _budget_to_thinking_level(_t_budget)}
            cfg_std["thinking_config"] = {"thinking_level": _budget_to_thinking_level(_t_budget)}

        try:
            logging.info(f"🤖 Tentative d'analyse avec {modele} (avec recherche Web)...")
            response = _call_with_timeout(active_client, modele, cfg_search, timeout_sec=60)
            if response and response.text:
                clean_ai_html = response.text.replace("```html", "").replace("```", "").strip()
                return build_responsive_email_wrapper(
                    titles[period_type], kpi_data["total_today"], kpi_data, benchmarks,
                    equity_alerts, div_metrics, re_data, sal_data, eq_pockets, clean_ai_html, modele, period_type, current_horizon, closed_summary=closed_summary
                )
        except Exception as e:
            err_s = str(e)
            if "402" in err_s and free_client and active_client is not free_client:
                logging.warning("🔀 Crédit Paid épuisé (402) dans digest : bascule sur GEMINI_API_KEY_FREE.")
                active_client = free_client
            logging.warning(f"⚠️ Recherche Web ou modèle {modele} indisponible ({e}). Bascule en mode standard...")

        try:
            response = _call_with_timeout(active_client, modele, cfg_std if cfg_std else None, timeout_sec=60)
            if response and response.text:
                clean_ai_html = response.text.replace("```html", "").replace("```", "").strip()
                return build_responsive_email_wrapper(
                    titles[period_type], kpi_data["total_today"], kpi_data, benchmarks,
                    equity_alerts, div_metrics, re_data, sal_data, eq_pockets, clean_ai_html, f"{modele} (Standard)", period_type, current_horizon, closed_summary=closed_summary
                )
        except Exception as e:
            err_s = str(e)
            if "402" in err_s and free_client and active_client is not free_client:
                logging.warning("🔀 Crédit Paid épuisé (402) en mode standard : bascule sur GEMINI_API_KEY_FREE.")
                active_client = free_client
            logging.error(f"❌ Échec du modèle {modele} en mode standard : {e}")

        time.sleep(2)

    logging.error("⚠️ Tous les modèles Gemini ont échoué : envoi du digest en mode dégradé quantitatif.")
    degraded_html = (
        '<div style="background-color:#fef2f2;border:1px solid #fecaca;border-left:4px solid #dc2626;'
        'border-radius:8px;padding:12px 14px;font-size:13px;color:#991b1b;">'
        '<b>⚠️ Analyse IA temporairement indisponible :</b> les modèles Gemini n\'ont pas répondu dans le délai imparti. '
        'Toutes les métriques quantitatives ci-dessus sont à jour.</div>'
    )
    return build_responsive_email_wrapper(
        titles[period_type], kpi_data["total_today"], kpi_data, benchmarks,
        equity_alerts, div_metrics, re_data, sal_data, eq_pockets, degraded_html, "Mode Dégradé Quantitatif", period_type, current_horizon, closed_summary=closed_summary
    )


def send_email_html(subject, html_content, plain_text=None):
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_email = os.getenv("SMTP_EMAIL")
    smtp_password = os.getenv("SMTP_PASSWORD")
    recipient = os.getenv("RECIPIENT_EMAIL", smtp_email)

    if not smtp_email or not smtp_password:
        logging.warning("⚠️ Identifiants SMTP non configurés. E-mail non envoyé.")
        return

    msg = MIMEMultipart("alternative")
    msg['From'] = smtp_email
    msg['To'] = recipient
    msg['Subject'] = subject

    if not plain_text:
        plain_text = re.sub(r"<style[\s\S]*?</style>", "", html_content, flags=re.IGNORECASE)
        plain_text = re.sub(r"<[^>]+>", " ", plain_text)
        plain_text = re.sub(r"\s+", " ", plain_text).strip()[:2000]
    msg.attach(MIMEText(plain_text, 'plain', 'utf-8'))
    msg.attach(MIMEText(html_content, 'html', 'utf-8'))

    try:
        with smtplib.SMTP(smtp_server, smtp_port, timeout=15) as server:
            server.starttls()
            server.login(smtp_email, smtp_password)
            server.send_message(msg)
        logging.info(f"📧 E-mail '{subject}' envoyé avec succès !")
    except Exception as e:
        logging.error(f"❌ Échec envoi e-mail '{subject}' : {e}")


def run_digest():
    session = init_finary_session()
    try:
        invest_data = fetch_finary_portfolio_section(session, "investments")
        crypto_data = fetch_finary_portfolio_section(session, "cryptos")

        try:
            holdings_data = get_holdings_accounts(session)
        except Exception as e:
            logging.warning(f"⚠️ Erreur lors de get_holdings_accounts : {e}")
            holdings_data = {}

        current_snap = build_current_snapshot(invest_data, crypto_data, holdings_data)
        today = datetime.date.today()
        today_str = today.isoformat()

        # Extraction immobilière et passif (Jalon 4)
        re_data = extract_real_estate_and_loans(session, holdings_data)

        # Flux de rente, dividendes et loyers LMNP (Jalon 3)
        livret_balance = current_snap.get("cash_details", {}).get("total_savings", 16921.10)
        div_metrics = fetch_dividends_and_yield_metrics(session, livret_balance, re_data.get("monthly_rent_lmnp", 791.0))
    finally:
        try:
            session.close()
        except Exception:
            pass

    # Calcul de la rémunération salariale, du cash-flow global et de l'indépendance financière (Jalon 5)
    sal_data = compute_current_month_salary_breakdown(div_metrics, re_data)

    # Ventilation SSOT des 4 Poches Actions & Boussole Macro Bourse (Jalon 6)
    eq_pockets = compute_equity_4_pockets_breakdown(invest_data, current_snap.get("cash_details", {}))

    history = {}
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                history = json.load(f)
        except Exception:
            history = {}

    kpi_data = compute_multi_horizon_kpis(current_snap, history)
    top_positions = extract_top_positions(current_snap)
    equity_alerts = audit_equity_concentration(current_snap)

    logging.info("📈 Récupération des cours des indices de référence (CAC 40, S&P 500, MSCI World, BTC)...")
    benchmarks = fetch_benchmark_returns()

    # Sauvegarde atomique + compaction (>90j) AVANT Gemini/SMTP pour ne jamais perdre l'historique du jour
    history_to_save = compact_old_history(dict(history), keep_full_days=90)
    history_to_save[today_str] = current_snap
    tmp_hist = f"{HISTORY_FILE}.tmp"
    with open(tmp_hist, "w", encoding="utf-8") as f:
        json.dump(history_to_save, f, indent=2)
    os.replace(tmp_hist, HISTORY_FILE)

    tot_k = kpi_data["total_today"] / 1000.0

    # 1. RAPPORT QUOTIDIEN
    daily_data_text, err = compute_movers_for_period(current_snap, history, target_days_ago=1)
    if daily_data_text:
        logging.info("🔍 Génération du digest QUOTIDIEN (v1.9.0 - Cockpit 4 Poches Actions & Indépendance)...")
        daily_html = generate_enhanced_analysis_html(
            kpi_data, daily_data_text, top_positions, benchmarks, equity_alerts, div_metrics, re_data, sal_data, eq_pockets, "daily"
        )
        if daily_html:
            d_kpi = kpi_data["24h"]
            send_email_html(
                f"📊 Digest {today.strftime('%d/%m')} : {d_kpi['pct']:+.2f}% ({d_kpi['diff']:+,.0f} €) • {tot_k:.1f} k€",
                daily_html,
            )

    # 2. RAPPORT HEBDOMADAIRE (Dimanche)
    if today.weekday() == 6:
        weekly_data_text, err_w = compute_movers_for_period(current_snap, history, target_days_ago=7)
        if weekly_data_text:
            logging.info("🗓️ Génération du digest HEBDOMADAIRE...")
            weekly_html = generate_enhanced_analysis_html(
                kpi_data, weekly_data_text, top_positions, benchmarks, equity_alerts, div_metrics, re_data, sal_data, eq_pockets, "weekly"
            )
            if weekly_html:
                w_kpi = kpi_data["7d"]
                send_email_html(
                    f"🗓️ Bilan Hebdo {today.strftime('%d/%m')} : {w_kpi['pct']:+.2f}% ({w_kpi['diff']:+,.0f} €) • {tot_k:.1f} k€",
                    weekly_html,
                )

    # 3. RAPPORT MENSUEL (1er du mois)
    if today.day == 1:
        monthly_data_text, err_m = compute_movers_for_period(current_snap, history, target_days_ago=30)
        if monthly_data_text:
            logging.info("📈 Génération du digest MENSUEL (Bilan 360° Actif Net)...")
            monthly_html = generate_enhanced_analysis_html(
                kpi_data, monthly_data_text, top_positions, benchmarks, equity_alerts, div_metrics, re_data, sal_data, eq_pockets, "monthly"
            )
            if monthly_html:
                m_kpi = kpi_data["30d"]
                fr_month = _FRENCH_MONTHS.get(today.month, today.strftime("%B"))
                send_email_html(
                    f"📈 Bilan Mensuel — {fr_month} {today.year} ({m_kpi['pct']:+.2f}% • {tot_k:.1f} k€)",
                    monthly_html,
                )


if __name__ == "__main__":
    run_digest()
