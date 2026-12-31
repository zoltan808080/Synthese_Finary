#!/usr/bin/env python3
"""
Cockpit Patrimonial Actions, ETF & Épargne Salariale — Streamlit App v2.2.0
Évolutions v2.2.0 :
- Alignement doctrine Swing Trading 1-30j (TP1 +22%, TP2 +50%, SL -8%/-15%, Time-Stop 21j)
- Correction édition TP2, affichage Jours de détention & statut TP1_DONE / Free Ride
- Invalidation immédiate des caches lors de l'onboarding ou du reclassement (Onglet 4)
- Synchronisation automatique des tickers Yahoo vers speculative_equities (Onglet 6)
- Clarification du Flux d'Épargne Projeté fin de mois vs Poudre Sèche disponible
"""

import json
import os
import re
import subprocess
from datetime import datetime
import requests
import streamlit as st
from dotenv import load_dotenv

_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
load_dotenv(_ENV_PATH, override=True)

st.set_page_config(
    page_title="Cockpit Actions, ETF & Patrimoine (v2.2)",
    page_icon="🏛️",
    layout="wide",
)


def _early_check_password():
    expected_password = os.getenv("STREAMLIT_PASSWORD", "").strip().strip('"').strip("'")
    if not expected_password:
        st.error("🔒 STREAMLIT_PASSWORD non configuré dans `.env`. Accès bloqué par sécurité.")
        st.stop()

    def password_entered():
        if "eq_password" in st.session_state:
            if st.session_state["eq_password"].strip() == expected_password:
                st.session_state["eq_password_correct"] = True
                del st.session_state["eq_password"]
            else:
                st.session_state["eq_password_correct"] = False

    if "eq_password_correct" not in st.session_state:
        st.text_input(
            "🔒 Veuillez saisir le mot de passe pour accéder au Cockpit Actions :",
            type="password",
            on_change=password_entered,
            key="eq_password",
        )
        return False
    elif not st.session_state["eq_password_correct"]:
        st.text_input(
            "🔒 Veuillez saisir le mot de passe pour accéder au Cockpit Actions :",
            type="password",
            on_change=password_entered,
            key="eq_password",
        )
        st.error("😕 Mot de passe incorrect.")
        return False
    return True


if not _early_check_password():
    st.stop()

import pandas as pd
import plotly.express as px

from equity_db_manager import (
    init_equity_db,
    get_connection,
    get_all_classifications,
    upsert_asset_classification,
    get_open_speculative_equities,
    add_speculative_equity,
    update_equity_levels,
    set_equity_break_even,
    toggle_equity_auto_tpsl,
    close_equity_trade,
    get_closed_equity_history,
    get_all_core_etf_metadata,
    update_core_etf_metadata,
    get_all_geo_allocations,
    upsert_geo_allocation,
    delete_geo_allocation,
)
from equity_geo_engine import (
    GEO_REGIONS,
    GEO_REGION_KEYS,
    compute_portfolio_geo_breakdown,
    format_geo_prompt_summary,
    resolve_asset_geo,
)
from ticket_parser import (
    parse_equity_ticket,
    compute_sl_tp1_progress,
)
from equity_market_engine import (
    get_equity_macro_compass,
    fetch_bulk_equity_metrics,
)
from daily_digest_engine import (
    init_finary_session,
    fetch_finary_portfolio_section,
    extract_finary_cash_and_savings,
    extract_real_estate_and_loans,
    fetch_dividends_and_yield_metrics,
    compute_current_month_salary_breakdown,
)
from finary_uapi.user_holdings_accounts import get_holdings_accounts

try:
    from equity_reconciliation import audit_equity_database_vs_finary
    RECON_AVAILABLE = True
except ImportError:
    RECON_AVAILABLE = False

try:
    from equity_discovery_engine import get_dynamic_equity_candidates
    DISCOVERY_AVAILABLE = True
except ImportError:
    DISCOVERY_AVAILABLE = False

try:
    from equity_auto_tpsl import run_equity_auto_tpsl_cycle
    AUTO_TPSL_AVAILABLE = True
except ImportError:
    AUTO_TPSL_AVAILABLE = False

from gemini_manager import call_gemini_with_fallback

try:
    from prompt_loader import (
        get_system_prompt,
        get_raw_prompt,
        save_system_prompt,
        restore_backup_prompt,
        list_available_prompts,
    )
    PROMPT_LOADER_AVAILABLE = True
except ImportError:
    PROMPT_LOADER_AVAILABLE = False


st.markdown(
    """
    <style>
    pre, code {
        font-family: 'JetBrains Mono', 'Fira Code', 'Courier New', monospace !important;
        letter-spacing: -0.2px;
    }
    div[data-testid="stChatMessage"] pre {
        background-color: #121820 !important;
        border: 1px solid #1f3a52 !important;
        border-left: 4px solid #38bdf8 !important;
        border-radius: 6px !important;
        padding: 12px !important;
        box-shadow: 0 4px 12px rgba(0, 0, 0, 0.3) !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def send_telegram_notify(text):
    """Envoie une notification Telegram immédiate lors d'une opération sur le cockpit."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    user_id = os.getenv("TELEGRAM_ALLOWED_USER_ID")
    if not bot_token or not user_id:
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        requests.post(
            url,
            json={"chat_id": user_id, "text": text, "parse_mode": "Markdown"},
            timeout=4,
        )
    except Exception:
        pass


def compute_holding_days(taken_at_val) -> int:
    """Calcule le nombre de jours écoulés depuis l'ouverture de la position."""
    if not taken_at_val:
        return 0
    try:
        s = str(taken_at_val).strip().split(".")[0]
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(s, fmt)
                return max(0, (datetime.now() - dt).days)
            except ValueError:
                continue
    except Exception:
        pass
    return 0


@st.cache_resource
def _ensure_equity_db_initialized():
    init_equity_db()
    return True


_ensure_equity_db_initialized()


def color_rsi(val):
    if isinstance(val, (int, float)):
        if val <= 30:
            return "background-color: #1e4620; color: #00ff66; font-weight: bold"
        elif val >= 70:
            return "background-color: #4a1c1c; color: #ff4d4d; font-weight: bold"
        elif val <= 40:
            return "background-color: #1a3322; color: #88ffaa"
        elif val >= 60:
            return "background-color: #331a1a; color: #ffaaaa"
    return ""


@st.cache_data(ttl=600, max_entries=4, show_spinner="Synchronisation Finary & Patrimoine en cours...")
def get_cached_finary_wealth_state():
    session = init_finary_session()
    try:
        invest_data = fetch_finary_portfolio_section(session, "investments")
        try:
            holdings_data = get_holdings_accounts(session)
        except Exception:
            holdings_data = {}

        cash_info = extract_finary_cash_and_savings(invest_data, holdings_data)
        re_data = extract_real_estate_and_loans(session, holdings_data)
        livret_bal = cash_info.get("total_savings", 16921.10)
        div_metrics = fetch_dividends_and_yield_metrics(session, livret_bal, re_data.get("monthly_rent_lmnp", 791.0))
        sal_data = compute_current_month_salary_breakdown(div_metrics, re_data)
    finally:
        try:
            session.close()
        except Exception:
            pass

    res_inv = invest_data.get("result", invest_data) if isinstance(invest_data, dict) else {}
    raw_lines = []
    for acc in res_inv.get("accounts", []):
        acc_name = str(acc.get("name") or "Inconnu").strip()
        securities = acc.get("bank_account_securities") or acc.get("securities") or acc.get("holdings") or []
        for item in securities:
            sec = item.get("security", {}) if isinstance(item.get("security"), dict) else {}
            name = str(sec.get("name") or item.get("name") or "Titre inconnu").strip()
            isin = str(sec.get("isin") or item.get("isin") or "").strip()
            qty = float(item.get("quantity") or 0.0)
            pru = float(item.get("buying_price") or item.get("average_buying_price") or 0.0)
            val = float(item.get("current_value") or item.get("balance") or 0.0)
            if name.strip().upper() in ("CASH", "ESPÈCES", "ESPECES") or val <= 0.5:
                continue
            asset_key = f"{isin}_{acc_name}" if isin and isin != "N/A" else f"{name}_{acc_name}"
            raw_lines.append({
                "asset_key": asset_key,
                "name": name,
                "account": acc_name,
                "isin": isin if isin != "N/A" else "",
                "quantity": qty,
                "pru_eur": pru,
                "value_eur": val,
            })

    return {
        "lines": raw_lines,
        "cash_info": cash_info,
        "re_data": re_data,
        "div_metrics": div_metrics,
        "sal_data": sal_data,
    }


@st.cache_data(ttl=15, max_entries=4, show_spinner=False)
def get_cached_open_speculative_equities():
    return get_open_speculative_equities()


@st.cache_data(ttl=60, max_entries=4, show_spinner=False)
def get_cached_all_classifications():
    return get_all_classifications()


@st.cache_data(ttl=60, max_entries=4, show_spinner=False)
def get_cached_geo_allocations():
    return get_all_geo_allocations()


@st.cache_data(ttl=900, max_entries=4, show_spinner=False)
def get_cached_dynamic_equity_candidates(top_spec=8, top_core=8):
    if DISCOVERY_AVAILABLE:
        try:
            return get_dynamic_equity_candidates(top_spec=top_spec, top_core=top_core, force_refresh=False)
        except Exception:
            pass
    return {"speculative": [], "core": []}


@st.cache_data(ttl=120, max_entries=4, show_spinner=False)
def get_cached_equity_reconciliation(finary_lines_json, yahoo_metrics_json):
    if RECON_AVAILABLE:
        try:
            return audit_equity_database_vs_finary(
                json.loads(finary_lines_json),
                json.loads(yahoo_metrics_json),
            )
        except Exception:
            pass
    return []


@st.cache_data(ttl=300, max_entries=4, show_spinner=False)
def get_cached_macro_compass():
    return get_equity_macro_compass()


@st.cache_data(ttl=180, max_entries=8, show_spinner=False)
def get_cached_yahoo_metrics(tickers_tuple):
    return fetch_bulk_equity_metrics(list(tickers_tuple))


def extract_equity_proposals_from_text(text: str):
    if not text or "equity_proposals" not in text:
        return None
    match = re.search(r'```(?:json)?\s*(\{[\s\S]*?"equity_proposals"[\s\S]*?\})\s*```', text, re.IGNORECASE)
    if match:
        try:
            return json.loads(match.group(1)).get("equity_proposals")
        except Exception:
            pass
    match2 = re.search(r'(\{[\s\S]*?"equity_proposals"[\s\S]*?\})', text)
    if match2:
        try:
            return json.loads(match2.group(1)).get("equity_proposals")
        except Exception:
            pass
    return None


# ==============================================================================
# HEADER & SIDEBAR (TOUR DE CONTRÔLE)
# ==============================================================================
st.markdown(
    f"<div style='display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;'>"
    f"<h2 style='margin:0;'>🏛️ Cockpit Actions, ETF &amp; Patrimoine <span style='font-size:14px;color:#38bdf8;'>v2.3</span></h2>"
    f"<span style='font-size:12px;color:#94a3b8;'>MAJ Live : {datetime.now().strftime('%d/%m/%Y %H:%M')} • PEA BoursoBank &amp; CTO</span>"
    f"</div>",
    unsafe_allow_html=True,
)
st.markdown("---")

with st.sidebar:
    st.header("🧭 Tour de Contrôle")
    buffer_livret = float(os.getenv("EMERGENCY_FUND_BUFFER_EUR", "13500.0"))
    st.metric("🛡️ Matelas Livret A", f"{buffer_livret:,.0f} €", delta="Sanctuarisé")

    if st.button("⚡ Rafraîchir les données Live", type="primary", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

    st.markdown("##### 🔗 Accès Rapides")
    _cr_url = os.getenv("COCKPIT_CRYPTO_URL", "").strip()
    _gem_eq_url = os.getenv("GEMINI_EQUITY_CHAT_URL", "https://gemini.google.com/app").strip() or "https://gemini.google.com/app"
    if _cr_url and hasattr(st, "link_button"):
        st.link_button("🚀 Ouvrir Cockpit Crypto", _cr_url, use_container_width=True)
    if hasattr(st, "link_button"):
        st.link_button("✨ Gemini Actions SSOT", _gem_eq_url, use_container_width=True)
        st.link_button("📊 Ouvrir Finary", "https://app.finary.com", use_container_width=True)

    st.markdown("---")
    show_eq_guides = st.toggle("📖 Afficher les guides d'aide", value=False, key="eq_show_guides")
    st.caption("🏛️ **Périmètre :** Zéro Assurance-Vie. Priorité **PEA BoursoBank** (ETF Cœur), **CTO** (US/Or/Play).")

# ==============================================================================
# CONSOLIDATION DES DONNÉES LIVE & CLASSIFICATION SSOT
# ==============================================================================
wealth_state = get_cached_finary_wealth_state()
finary_lines = wealth_state["lines"]
cash_info = wealth_state["cash_info"]
re_data = wealth_state["re_data"]
div_metrics = wealth_state["div_metrics"]
sal_data = wealth_state["sal_data"]

classifications = get_cached_all_classifications()
class_map = {c["asset_key"]: c for c in classifications}

salarial_kw = ["PEE", "PEG", "PERCO", "PERO", "EGEPARGNE", "EGÉPARGNE", "PROFIL EQUILIBRE", "PROFIL 90", "PROFIL 50", "ECUREUIL", "ÉCUREUIL", "NATIXIS", "LBPAM", "EDF"]
etf_core_kw = ["ETF", "WORLD", "CW8", "WPEA", "S&P", "500", "STOXX", "MSCI", "LYXOR", "AMUNDI", "ISHARES", "GOLD", "ETC", "PETIT PLACEMENT", "IAM ", "21SHARES", "R-CO", "ROUVIER", "THEMATICS", "BNP", "EASY"]

new_finary_lines = []
for line in finary_lines:
    ak = line["asset_key"]
    if ak not in class_map:
        upper_ctx = f"{line['account']} {line['name']}".upper()
        if any(k in upper_ctx for k in salarial_kw):
            auto_bucket = "LT_SALARIAL"
        elif any(k in upper_ctx for k in etf_core_kw):
            auto_bucket = "MT_CORE_ETF"
        else:
            auto_bucket = "CT_SPECULATIVE"

        upsert_asset_classification(
            asset_key=ak,
            name=line["name"],
            account=line["account"],
            isin=line["isin"],
            yahoo_ticker="",
            bucket=auto_bucket,
        )
        new_finary_lines.append({**line, "auto_bucket": auto_bucket})

if new_finary_lines:
    get_cached_all_classifications.clear()
    classifications = get_cached_all_classifications()
    class_map = {c["asset_key"]: c for c in classifications}

_open_spec_pre = get_cached_open_speculative_equities()
all_tickers = [c["yahoo_ticker"] for c in classifications if c["yahoo_ticker"]]
all_tickers.extend([r[2] for r in _open_spec_pre if len(r) > 2 and r[2]])
all_tickers.append("CW8.PA")
yahoo_metrics_map = get_cached_yahoo_metrics(tuple(sorted(set(all_tickers))))

cw8_info = yahoo_metrics_map.get("CW8.PA", {})
cw8_live_price = cw8_info.get("price", 708.8) or 708.8
cw8_24h_pct = cw8_info.get("change_24h_pct", 0.0)

val_lt_salarial = 0.0
val_mt_core = 0.0
val_ct_speculative = 0.0

dict_lt_salarial = {}
dict_mt_core = {}
dict_ct_speculative = {}
enriched_all_lines = []

_play_isins_ssot = {str(r[4]).strip().upper() for r in _open_spec_pre if len(r) > 4 and r[4]}
_play_names_ssot = {str(r[1]).strip().upper() for r in _open_spec_pre if r[1]}
_play_names_ssot.update({"UBER TECH", "DASSAULT SYSTEMES", "DASSAULT SYSTÈMES", "PALANTIR"})

for line in finary_lines:
    ak = line["asset_key"]
    meta = class_map.get(ak, {"bucket": "MT_CORE_ETF", "yahoo_ticker": "", "is_excluded": False})
    if meta.get("is_excluded"):
        continue

    bucket = meta["bucket"]
    _isin_u = str(line.get("isin") or "").strip().upper()
    _name_u = str(line.get("name") or "").strip().upper()
    if (_isin_u and _isin_u in _play_isins_ssot) or (_name_u in _play_names_ssot):
        if bucket != "CT_SPECULATIVE":
            bucket = "CT_SPECULATIVE"
            upsert_asset_classification(
                asset_key=ak,
                name=line["name"],
                account=line["account"],
                isin=line.get("isin") or "",
                yahoo_ticker=meta.get("yahoo_ticker", ""),
                bucket="CT_SPECULATIVE",
            )
    yticker = meta["yahoo_ticker"]
    ym = yahoo_metrics_map.get(yticker, {})
    val = line["value_eur"]
    pru = line["pru_eur"]
    qty = line["quantity"]

    cost_basis = (qty * pru) if (qty > 0 and pru > 0) else val
    pnl_eur = val - cost_basis
    pnl_pct = ((val - cost_basis) / cost_basis * 100.0) if cost_basis > 0 else 0.0
    alpha_vs_cw8 = pnl_pct - cw8_24h_pct

    item_enriched = {
        **line,
        "bucket": bucket,
        "yahoo_ticker": yticker,
        "cost_basis_eur": round(cost_basis, 2),
        "pnl_eur": round(pnl_eur, 2),
        "pnl_pct": round(pnl_pct, 2),
        "alpha_vs_cw8": round(alpha_vs_cw8, 2),
        "change_24h_pct": ym.get("change_24h_pct", 0.0),
        "rsi_1h": ym.get("rsi_1h", 50.0),
        "rsi_4h": ym.get("rsi_4h", 50.0),
        "rsi_1d": ym.get("rsi_1d", 50.0),
        "dist_sma200_pct": ym.get("dist_sma200_pct", 0.0),
    }
    enriched_all_lines.append(item_enriched)

    if bucket == "LT_SALARIAL":
        val_lt_salarial += val
        dict_lt_salarial[line["name"]] = dict_lt_salarial.get(line["name"], 0.0) + val
    elif bucket == "MT_CORE_ETF":
        val_mt_core += val
        dict_mt_core[line["name"]] = dict_mt_core.get(line["name"], 0.0) + val
    else:
        val_ct_speculative += val
        dict_ct_speculative[line["name"]] = dict_ct_speculative.get(line["name"], 0.0) + val

# Compléter val_ct_speculative avec les positions OPEN de speculative_equities absentes du flux Finary (latence sync LCL)
_finary_seen_isins = {str(l.get("isin") or "").strip().upper() for l in finary_lines if l.get("isin")}
_finary_seen_names = {str(l.get("name") or "").strip().upper() for l in finary_lines if l.get("name")}
for _sr in _open_spec_pre:
    _s_name = str(_sr[1] or "").strip()
    _s_tick = str(_sr[2] or "").strip()
    _s_isin = str(_sr[4] or "").strip().upper()
    _s_entry = float(_sr[5] or 0.0)
    _s_qty = float(_sr[6] or 0.0)
    _s_amt = float(_sr[7] or 0.0)
    if (_s_isin and _s_isin in _finary_seen_isins) or (_s_name.upper() in _finary_seen_names):
        continue
    _live_px = yahoo_metrics_map.get(_s_tick, {}).get("price", 0.0)
    _fallback_val = (_s_qty * _live_px) if (_live_px > 0 and _s_qty > 0) else _s_amt
    if _fallback_val > 0:
        val_ct_speculative += _fallback_val
        dict_ct_speculative[_s_name] = dict_ct_speculative.get(_s_name, 0.0) + _fallback_val

brokerage_cash = cash_info.get("brokerage_cash", 656.14)
arbitrable_savings = cash_info.get("arbitrable_savings", 3421.10)
poudre_seche_bourse = brokerage_cash + arbitrable_savings

total_equity_portfolio = val_lt_salarial + val_mt_core + val_ct_speculative + poudre_seche_bourse

pct_lt = (val_lt_salarial / total_equity_portfolio * 100.0) if total_equity_portfolio > 0 else 0.0
pct_mt = (val_mt_core / total_equity_portfolio * 100.0) if total_equity_portfolio > 0 else 0.0
pct_ct = (val_ct_speculative / total_equity_portfolio * 100.0) if total_equity_portfolio > 0 else 0.0
pct_cash = (poudre_seche_bourse / total_equity_portfolio * 100.0) if total_equity_portfolio > 0 else 0.0

macro_compass = get_cached_macro_compass()

discrepancies = (
    get_cached_equity_reconciliation(
        json.dumps(finary_lines, sort_keys=True),
        json.dumps(yahoo_metrics_map, sort_keys=True),
    )
    if RECON_AVAILABLE else []
)
alert_badge = f" ({len(discrepancies)})" if discrepancies else ""

# ==============================================================================
# ONGLETS DU DASHBOARD (6 ONGLETS STRUCTURÉS)
# ==============================================================================
_EQ_NAV_LABELS = [
    "📊 Vue Globale & 4 Poches",
    "🚀 Poche Spéculative ('Actions Chocs')",
    "🔥 Screener RSI & Découverte Marché",
    f"🔔 Centre d'Alertes & Réconciliation{alert_badge}",
    "🤖 Assistant IA Pro & Tickets",
    "🛠️ Administration, Mapping & SSOT",
]
if hasattr(st, "segmented_control"):
    _eq_selected = st.segmented_control(
        "Navigation Cockpit Actions",
        options=_EQ_NAV_LABELS,
        default=_EQ_NAV_LABELS[0],
        label_visibility="collapsed",
        key="eq_main_nav",
    ) or _EQ_NAV_LABELS[0]
else:
    _eq_selected = st.radio(
        "Navigation Cockpit Actions",
        options=_EQ_NAV_LABELS,
        horizontal=True,
        label_visibility="collapsed",
        key="eq_main_nav",
    )

# ==============================================================================
# ONGLET 1 : VUE GLOBALE & GOUVERNANCE DES 4 POCHES
# ==============================================================================
if _eq_selected == _EQ_NAV_LABELS[0]:
    with st.expander("📖 Guide de lecture — Vue Globale & Gouvernance des 4 Poches"):
        st.markdown("""
            Synthèse patrimoniale et allocation stratégique de vos actifs boursiers et salariaux :
            * **Boussole Macro Bourse :** Croisement en direct de l'indice de volatilité **VIX**, du **Taux 10 ans US (`^TNX`)** et de la tendance du **MSCI World (`CW8.PA`)** par rapport à sa moyenne mobile 200 jours (SMA 200).
            * **1. Socle Salarial & Retraite (`LT_SALARIAL`) :** PEG EDF, PERCO et PERO. Enveloppe sanctuarisée dédiée à la capture de l'abondement employeur et à l'horizon retraite.
            * **2. Cœur Indiciel & Fonds (`MT_CORE_ETF`) :** ETF mondiaux/régionaux (PEA BoursoBank prioritaire, CTO BoursoBank & LCL), ETC Or Physique et fonds Mon Petit Placement. Soumis à une **Vigie de surconcentration à 35 % max** par ligne.
            * **3. Poche Spéculative 'Actions Chocs' (`CT_SPECULATIVE`) :** Titres vifs tactiques Swing 1–30j plafonnés à **6 % max** du portefeuille global, suivis avec PRU, TP1 (+22%), TP2 (+50%) et Stop-Loss.
            * **4. Poudre Sèche Bourse :** Espèces courtage (CTO LCL `0985W` + BoursoBank) + surplus du Livret A au-delà du matelas de sécurité sanctuarisé (**13 500 €**).
        """)

    regime = macro_compass["regime"]
    vix = macro_compass["vix"]
    tnx = macro_compass["us_10y_yield"]
    cw8_sma = macro_compass["cw8_dist_sma200_pct"]

    if regime == "RISK_OFF_VOLATILITY":
        st.markdown(
            f"""
            <div style="padding: 12px 18px; border-radius: 8px; border-left: 6px solid #ff4d4d; background-color: #2b1111; margin-bottom: 16px;">
                <div style="font-size: 15px; font-weight: bold; color: #ff6666;">
                    🚨 BOUSSOLE MACRO BOURSE : RÉGIME RISK-OFF / VOLATILITÉ — VIX : {vix:.1f} | MSCI World vs SMA200 : {cw8_sma:+.2f}%
                </div>
                <div style="font-size: 13px; color: #e0e0e0; margin-top: 4px;">
                    <b>Posture :</b> Gel des achats spéculatifs sur actions vives. Priorité à la préservation du cash et aux ordres limites bas sur ETF Monde.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    elif regime == "CAUTIOUS_CONSOLIDATION":
        st.markdown(
            f"""
            <div style="padding: 12px 18px; border-radius: 8px; border-left: 6px solid #ffa500; background-color: #2b220f; margin-bottom: 16px;">
                <div style="font-size: 15px; font-weight: bold; color: #ffa500;">
                    ⚠️ BOUSSOLE MACRO BOURSE : CONSOLIDATION / PRUDENCE — VIX : {vix:.1f} | Taux 10Y US : {tnx:.2f}%
                </div>
                <div style="font-size: 13px; color: #e0e0e0; margin-top: 4px;">
                    <b>Posture :</b> Sélectivité stricte sur les actions vives. Déploiement progressif de la Poudre Sèche sur replis RSI des ETF cœur.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f"""
            <div style="padding: 12px 18px; border-radius: 8px; border-left: 6px solid #00ff66; background-color: #0f2b18; margin-bottom: 16px;">
                <div style="font-size: 15px; font-weight: bold; color: #00ff66;">
                    🟢 BOUSSOLE MACRO BOURSE : TENDANCE PORTEUSE ({regime}) — VIX : {vix:.1f} | MSCI World vs SMA200 : {cw8_sma:+.2f}%
                </div>
                <div style="font-size: 13px; color: #e0e0e0; margin-top: 4px;">
                    <b>Posture :</b> Conditions nominales (4/5 ⭐). Maintien des tendances ETF, surveillance des prises de profits (TP1) sur les actions chocs.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.markdown("#### 🌐 Indicateurs Macro & Flux Patrimoniaux")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Indice VIX (Volatilité)", f"{vix:.2f}", delta="Calme < 20" if vix < 20 else "Tension > 20", delta_color="normal" if vix < 20 else "inverse")
    m2.metric("Taux 10 Ans US (^TNX)", f"{tnx:.2f} %", delta="Référence Taux", delta_color="off")
    m3.metric("MSCI World (CW8.PA)", f"{cw8_live_price:.2f} €", delta=f"{cw8_24h_pct:+.2f}% (24h) | {macro_compass.get('cw8_dist_sma200_pct', 0.0):+.1f}% vs SMA200")
    m4.metric("Flux Épargne Projeté (Fin Mois)", f"{sal_data['net_free_cash_flow_month']:+,.2f} €", delta="Prévisionnel après paie/loyer", delta_color="off")
    m5.metric("Taux d'Indépendance", f"{sal_data['independence_ratio']:.1f} %", delta=f"Rente : {div_metrics['monthly_passive_income']:,.0f} €/mois")

    st.markdown("")
    st.markdown("#### 💼 Ventilation des 4 Poches Actions & Liquidités Bourse")
    p1, p2, p3, p4, p5 = st.columns(5)
    p1.metric("Total Actions & Cash Bourse", f"{total_equity_portfolio:,.2f} €", delta="Hors Crypto & Matelas 13.5k€")
    p2.metric("1. Socle Salarial (LT)", f"{val_lt_salarial:,.2f} €", delta=f"{pct_lt:.1f}% (PEE / PERCO / PERO)")
    p3.metric("2. Cœur Indiciel & Fonds (MT)", f"{val_mt_core:,.2f} €", delta=f"{pct_mt:.1f}% (ETF + MPP + Gold)")
    p4.metric("3. Spéculatif 'Chocs' (CT)", f"{val_ct_speculative:,.2f} €", delta=f"{pct_ct:.1f}% (Cap strict ≤ 6%)", delta_color="normal" if pct_ct <= 6.0 else "inverse")
    p5.metric("4. Poudre Sèche Bourse", f"{poudre_seche_bourse:,.2f} €", delta=f"{pct_cash:.1f}% (Courtage {brokerage_cash:.0f}€ + Surplus LA {arbitrable_savings:.0f}€)", delta_color="off")

    st.markdown("---")
    r1_c1, r1_c2 = st.columns([1, 1])
    with r1_c1:
        fig_global = px.pie(
            names=["1. Socle Salarial (LT)", "2. Cœur Indiciel & Fonds (MT)", "3. Spéculatif 'Chocs' (CT)", "4. Poudre Sèche Bourse"],
            values=[val_lt_salarial, val_mt_core, val_ct_speculative, poudre_seche_bourse],
            title="🌐 Répartition Stratégique du Portefeuille Actions",
            color_discrete_sequence=["#36a2eb", "#4bc0c0", "#ff6384", "#ffce56"],
            hole=0.4,
        )
        fig_global.update_traces(textposition="inside", textinfo="percent+label")
        fig_global.update_layout(margin=dict(t=35, b=10, l=10, r=10), showlegend=False, height=280)
        st.plotly_chart(fig_global, use_container_width=True)

    with r1_c2:
        st.markdown("##### 📌 Gouvernance & Équilibre Doctrinal")
        st.write(f"• **Socle Retraite & Salarial (LT) :** **{val_lt_salarial:,.2f} €** ({pct_lt:.1f}%) — *Intouchable, captation abondement EDF.*")
        st.write(f"• **Cœur Indiciel & Fonds (MT/LT) :** **{val_mt_core:,.2f} €** ({pct_mt:.1f}%) — *Moteur de capitalisation diversifié.*")
        st.write(f"• **Poche Spéculative 'Play' (CT) :** **{val_ct_speculative:,.2f} €** ({pct_ct:.1f}%) — *Enveloppe Swing 1–30j sous TP/SL.*")
        st.write(f"• **Poudre Sèche Bourse :** **{poudre_seche_bourse:,.2f} €** ({pct_cash:.1f}%) — *Matelas Livret A de {buffer_livret:,.0f} € strictement isolé.*")
        st.info("💡 Les trois graphiques ci-dessous détaillent chaque poche et appliquent la **Vigie 35% Max** sur le Cœur Indiciel.")

    st.markdown("---")
    st.subheader("🔍 Zooms Détaillés par Poche Stratégique")
    z1, z2, z3 = st.columns(3)

    with z1:
        if dict_lt_salarial:
            df_lt = pd.DataFrame(list(dict_lt_salarial.items()), columns=["Fonds", "Valeur"])
            fig_lt = px.pie(df_lt, names="Fonds", values="Valeur", title="🏛️ 1. Socle Salarial & Retraite (LT)", hole=0.4)
            fig_lt.update_traces(textposition="inside", textinfo="percent+label")
            fig_lt.update_layout(margin=dict(t=35, b=10, l=10, r=10), showlegend=False, height=260)
            st.plotly_chart(fig_lt, use_container_width=True)

    with z2:
        if dict_mt_core and val_mt_core > 0:
            df_mt = pd.DataFrame(list(dict_mt_core.items()), columns=["Support", "Valeur"])
            fig_mt = px.pie(df_mt, names="Support", values="Valeur", title="💎 2. Cœur Indiciel & Fonds (MT)", hole=0.4)
            fig_mt.update_traces(textposition="inside", textinfo="percent+label")
            fig_mt.update_layout(margin=dict(t=35, b=10, l=10, r=10), showlegend=False, height=240)
            st.plotly_chart(fig_mt, use_container_width=True)

            plafond_35 = val_mt_core * 0.35
            core_meta_map = get_all_core_etf_metadata()
            st.markdown(f"##### ⚖️ Vigie 35% Max Intra-Cœur (Cap: {plafond_35:,.0f} €)")
            for asset_n, v_eur in sorted(dict_mt_core.items(), key=lambda x: x[1], reverse=True)[:5]:
                intra_p = (v_eur / val_mt_core * 100.0) if val_mt_core > 0 else 0.0
                color_b = "#ff4d4d" if intra_p >= 35.0 else ("#ffa500" if intra_p >= 30.0 else "#00ffcc")
                st.markdown(
                    f"<div style='font-size:12px; margin-top:4px;'><b>{asset_n[:28]}</b> : {v_eur:,.0f} € (<b>{intra_p:.1f}%</b>) <span style='color:{color_b};'>●</span></div>",
                    unsafe_allow_html=True,
                )
                st.progress(min(1.0, intra_p / 35.0))

            with st.expander("🏷️ Qualification & Thèses Cœur MT/LT"):
                sel_core = st.selectbox("Support à qualifier", options=sorted(list(dict_mt_core.keys())), key="sel_eq_core")
                c_meta = core_meta_map.get(sel_core, {"thesis_status": "ACTIVE", "notes": ""})
                st_opts = {"ACTIVE": "🟢 Thèse Intacte", "WATCHLIST_TRIM": "🟡 À écrémer", "EXIT_RECOMMENDED": "🔴 Sortie recommandée"}
                idx_s = list(st_opts.keys()).index(c_meta["thesis_status"]) if c_meta["thesis_status"] in st_opts else 0
                new_st = st.selectbox("Statut", options=list(st_opts.keys()), format_func=lambda x: st_opts[x], index=idx_s, key="eq_core_st")
                new_nt = st.text_input("Note stratégique", value=c_meta["notes"], key="eq_core_nt")
                if st.button("💾 Enregistrer Thèse", key="btn_save_eq_core"):
                    update_core_etf_metadata(sel_core, new_st, new_nt)
                    send_telegram_notify(f"🏷️ *THÈSE CŒUR MT/LT MISE À JOUR*\n• **{sel_core}** : `{new_st}`\n• Note : _{new_nt}_")
                    st.success(f"Thèse mise à jour pour {sel_core} !")
                    st.rerun()

    with z3:
        if dict_ct_speculative:
            df_ct = pd.DataFrame(list(dict_ct_speculative.items()), columns=["Action", "Valeur"])
            fig_ct = px.pie(df_ct, names="Action", values="Valeur", title="🚀 3. Spéculatif 'Actions Chocs' (CT)", hole=0.4)
            fig_ct.update_traces(textposition="inside", textinfo="percent+label")
            fig_ct.update_layout(margin=dict(t=35, b=10, l=10, r=10), showlegend=False, height=260)
            st.plotly_chart(fig_ct, use_container_width=True)

    # --- SECTION EXPOSITION GÉOGRAPHIQUE PAR TRANSPARENCE (LOOK-THROUGH) ---
    st.markdown("---")
    st.subheader("🌍 Exposition Géographique par Transparence (Look-Through)")
    geo_scope_map = {
        "Portefeuille Actions Global (LT + MT + CT)": None,
        "Hors Épargne Salariale (Cœur MT + Play CT)": ["MT_CORE_ETF", "CT_SPECULATIVE"],
        "Cœur Indiciel & Fonds uniquement (MT)": ["MT_CORE_ETF"],
        "Poche Spéculative uniquement (CT)": ["CT_SPECULATIVE"],
    }
    sel_geo_scope = st.radio(
        "Périmètre d'analyse géographique",
        options=list(geo_scope_map.keys()),
        horizontal=True,
        key="eq_geo_scope_radio",
    )
    custom_geo_map = get_cached_geo_allocations()
    geo_res = compute_portfolio_geo_breakdown(
        enriched_all_lines,
        custom_geo_map=custom_geo_map,
        buckets_filter=geo_scope_map[sel_geo_scope],
    )

    if geo_res["total_geo_eur"] > 0:
        regs = geo_res["regions"]
        top_reg = max(regs.values(), key=lambda r: r["pct"])
        fr_eu_pct = regs["FRANCE"]["pct"] + regs["EUROPE_EX_FR"]["pct"]
        fr_eu_acwi = regs["FRANCE"]["acwi_pct"] + regs["EUROPE_EX_FR"]["acwi_pct"]
        fr_eu_delta = round(fr_eu_pct - fr_eu_acwi, 1)

        gk1, gk2, gk3, gk4 = st.columns(4)
        gk1.metric("Base Localisée (100 % Géo)", f"{geo_res['total_geo_eur']:,.0f} €", delta=f"{len([l for l in geo_res['detailed_lines'] if l['status'] == 'Localisé'])} ligne(s)")
        gk2.metric("Hors Périmètre Géo", f"{geo_res['total_non_geo_eur']:,.0f} €", delta="Or, Bitcoin ETP, Cash…", delta_color="off")
        gk3.metric("Zone Dominante", top_reg["label"], delta=f"{top_reg['pct']:.1f}% ({top_reg['delta_vs_acwi']:+.1f} pts vs ACWI)")
        gk4.metric("Exposition France + Europe", f"{fr_eu_pct:.1f} %", delta=f"FR {regs['FRANCE']['pct']:.1f}% | {fr_eu_delta:+.1f} pts vs ACWI", delta_color="off")

        if geo_res["unclassified_lines"]:
            st.warning(
                f"⚠️ **{len(geo_res['unclassified_lines'])} ligne(s) non qualifiée(s)** ({geo_res['total_unclassified_eur']:,.0f} €) : "
                + ", ".join(x["name"] for x in geo_res["unclassified_lines"][:5])
                + " — *qualifiables dans l'onglet Administration.*"
            )

        g_c1, g_c2 = st.columns([1, 1.2])
        with g_c1:
            df_geo_pie = pd.DataFrame([
                {"Zone": regs[k]["label"], "Valeur (€)": regs[k]["val_eur"], "Poids (%)": regs[k]["pct"], "Couleur": regs[k]["color"]}
                for k in GEO_REGION_KEYS if regs[k]["val_eur"] > 0
            ])
            fig_geo_pie = px.pie(
                df_geo_pie,
                names="Zone",
                values="Valeur (€)",
                color="Zone",
                color_discrete_map={r["Zone"]: r["Couleur"] for _, r in df_geo_pie.iterrows()},
                hole=0.45,
                title="Répartition Géographique Réelle (Hors Or/Crypto)",
            )
            fig_geo_pie.update_traces(textposition="inside", textinfo="percent+label")
            fig_geo_pie.update_layout(margin=dict(t=40, b=10, l=10, r=10), showlegend=False, height=300)
            st.plotly_chart(fig_geo_pie, use_container_width=True)

        with g_c2:
            df_geo_cmp = pd.DataFrame([
                {"Zone": regs[k]["short"], "Portefeuille (%)": regs[k]["pct"], "MSCI ACWI (%)": regs[k]["acwi_pct"]}
                for k in GEO_REGION_KEYS
            ])
            df_geo_melt = df_geo_cmp.melt(id_vars="Zone", var_name="Série", value_name="Poids (%)")
            fig_geo_bar = px.bar(
                df_geo_melt,
                x="Zone",
                y="Poids (%)",
                color="Série",
                barmode="group",
                color_discrete_map={"Portefeuille (%)": "#2563eb", "MSCI ACWI (%)": "#94a3b8"},
                title="Exposition Réelle vs Benchmark Mondial (MSCI ACWI)",
                text_auto=".1f",
            )
            fig_geo_bar.update_layout(margin=dict(t=40, b=10, l=10, r=10), height=300, legend=dict(orientation="h", y=-0.2))
            st.plotly_chart(fig_geo_bar, use_container_width=True)

        ge1, ge2 = st.columns([1.4, 1])
        with ge1:
            with st.expander("📋 Détail Look-Through par ligne"):
                df_det_geo = pd.DataFrame(geo_res["detailed_lines"])
                if not df_det_geo.empty:
                    df_det_geo = df_det_geo.rename(columns={
                        "name": "Titre / Fonds", "account": "Compte", "bucket": "Poche",
                        "value_eur": "Valeur (€)", "status": "Statut", "summary": "Ventilation appliquée", "source": "Source",
                    })
                    st.dataframe(df_det_geo, use_container_width=True, hide_index=True)
        with ge2:
            with st.expander(f"🪙 Actifs exclus du calcul géographique ({len(geo_res['excluded_assets'])})"):
                if geo_res["excluded_assets"]:
                    df_excl = pd.DataFrame(geo_res["excluded_assets"])[["name", "account", "value_eur", "reason"]]
                    df_excl.columns = ["Actif", "Compte", "Valeur (€)", "Motif d'exclusion"]
                    st.dataframe(df_excl, use_container_width=True, hide_index=True)
                else:
                    st.info("Aucun actif exclu sur ce périmètre.")
    else:
        st.info("Aucune ligne géographiquement localisable sur ce périmètre.")

# ==============================================================================
# ONGLET 2 : ZOOM POCHE SPÉCULATIVE ('ACTIONS CHOCS / PLAY')
# ==============================================================================
elif _eq_selected == _EQ_NAV_LABELS[1]:
    with st.expander("📖 Guide de lecture — Pilotage de la Poche Spéculative ('Actions Chocs' Swing 1–30j)"):
        st.markdown("""
            Suivi opérationnel des actions vives logées sur votre **CTO LCL (`ORD DE SENANT`)** ou **CTO BoursoBank** :
            * **PRU & Cours Live :** Comparaison entre votre Prix de Revient Unitaire Finary et le cours temps réel Yahoo Finance.
            * **Alpha vs CW8 :** Mesure la surperformance ou sous-performance relative de chaque titre face à l'indice **MSCI World (`CW8.PA`)**.
            * **Doctrine Swing 1–30j :** Objectifs calibrés sur **TP1 (+22 %)** (allègement 50 % + Break-Even), **TP2 (+50 %)** (trailing stop High-Water Mark) et **Time-Stop à 21–30 jours** si stagnation.
            * **Mode `🤖 Auto IA` vs `👤 Manuel` :** Les positions en mode *Auto IA* ont leurs paliers TP1 et Stop-Loss recalibrés automatiquement par la sentinelle `equity_auto_tpsl.py` (mi-séance Paris 12h30 & ouverture US 18h00) avec **Verrou Ratchet** (le SL ne baisse jamais).
        """)

    st.subheader("🚀 Pilotage de la Poche Spéculative ('Actions Chocs / Play')")

    spec_db_rows = get_cached_open_speculative_equities()
    finary_lookup = {(l["name"], l["account"]): l for l in finary_lines}

    enriched_spec = []
    tot_spec_invested = 0.0
    tot_spec_current = 0.0

    for row in spec_db_rows:
        t_id, sym, ytick, acc, isin, entry_p, qty, amt_eur, tp1, tp2, sl, step, auto_flag, cw8_entry, hwm, taken_at = row
        f_item = finary_lookup.get((sym, acc), {})
        ym = yahoo_metrics_map.get(ytick, {})

        live_p = ym.get("price", 0.0)
        if live_p > 0 and qty > 0:
            curr_val = qty * live_p
        elif f_item:
            curr_val = f_item.get("value_eur", amt_eur)
            live_p = (curr_val / qty) if qty > 0 else entry_p
        else:
            curr_val = amt_eur
            live_p = entry_p

        tot_spec_invested += amt_eur
        tot_spec_current += curr_val

        pnl_eur = curr_val - amt_eur
        pnl_pct = ((curr_val - amt_eur) / amt_eur * 100.0) if amt_eur > 0 else 0.0
        cw8_pnl_pct = ((cw8_live_price - cw8_entry) / cw8_entry * 100.0) if (cw8_entry and cw8_entry > 0) else cw8_24h_pct
        alpha_cw8 = pnl_pct - cw8_pnl_pct
        marge_sl = ((live_p - sl) / live_p * 100.0) if (live_p > 0 and sl > 0) else 0.0
        risque_sl_eur = -(curr_val * (marge_sl / 100.0)) if marge_sl > 0 else 0.0
        hold_days = compute_holding_days(taken_at)

        if sl > 0 and (live_p < sl or (live_p == sl and step not in ("TP1_DONE", "TP2_DONE"))):
            statut = "🔴 SL TOUCHÉ"
        elif sl > 0 and live_p <= sl * 1.05:
            statut = "🛑 SL FRÔLÉ"
        elif step in ("TP1_DONE", "TP2_DONE"):
            statut = "🛡️ FREE RIDE (TP1 Validé)"
        elif tp1 > 0 and live_p >= tp1:
            statut = "🎯 TP1 ATTEINT"
        elif sl >= entry_p and entry_p > 0:
            statut = "🛡️ FREE RIDE"
        elif hold_days >= 21 and step == "ENTRY":
            statut = "⏰ TIME-STOP (≥21j)"
        else:
            statut = "🟢 ACTIF"

        enriched_spec.append({
            "ID": t_id,
            "Mode": "🤖 Auto IA" if auto_flag else "👤 Manuel",
            "Action": sym,
            "Ticker": ytick,
            "Compte": acc,
            "Jours": hold_days,
            "PRU": entry_p,
            "Cours Live": live_p,
            "Investi (€)": amt_eur,
            "Valeur (€)": curr_val,
            "PnL (€)": pnl_eur,
            "PnL (%)": pnl_pct,
            "Alpha vs CW8": alpha_cw8,
            "RSI 1D": ym.get("rsi_1d", 50.0),
            "TP1": tp1,
            "TP2": tp2 if tp2 > 0 else round(entry_p * 1.50, 2),
            "Stop-Loss": sl,
            "SL ↔ TP1": compute_sl_tp1_progress(live_p, sl, tp1),
            "Marge SL": marge_sl,
            "Risque SL (€)": risque_sl_eur,
            "Chart": f"https://finance.yahoo.com/quote/{ytick}" if ytick else "",
            "Statut": statut,
        })

    if enriched_spec:
        spec_pnl_eur = tot_spec_current - tot_spec_invested
        spec_pnl_pct = (spec_pnl_eur / tot_spec_invested * 100.0) if tot_spec_invested > 0 else 0.0

        sc1, sc2, sc3, sc4 = st.columns(4)
        sc1.metric("Capital Engagé (PRU)", f"{tot_spec_invested:,.2f} €")
        sc2.metric("Valorisation Live Poche Play", f"{tot_spec_current:,.2f} €", delta=f"{spec_pnl_eur:+,.2f} € ({spec_pnl_pct:+.2f}%)")
        _play_weight_pct = (tot_spec_current / total_equity_portfolio * 100.0) if total_equity_portfolio > 0 else pct_ct
        sc3.metric("Poids dans Portefeuille Actions", f"{_play_weight_pct:.2f} %", delta="Conforme (≤ 6%)" if _play_weight_pct <= 6.0 else "Dépassement Cap 6%", delta_color="normal" if _play_weight_pct <= 6.0 else "inverse")
        sc4.metric("Lignes Actives Play", f"{len(enriched_spec)} actions")

        df_spec = pd.DataFrame(enriched_spec)

        def style_spec_pnl(val):
            if pd.isna(val) or not isinstance(val, (int, float)):
                return ""
            if val > 0:
                return "color: #00ff66; font-weight: bold; background-color: rgba(0, 255, 102, 0.10);"
            elif val < 0:
                return "color: #ff4d4d; font-weight: bold; background-color: rgba(255, 77, 77, 0.10);"
            return ""

        styler_spec = df_spec.style.map(style_spec_pnl, subset=["PnL (€)", "PnL (%)", "Alpha vs CW8"]).map(color_rsi, subset=["RSI 1D"]).format({
            "Jours": "{:d}j",
            "PRU": "{:.2f} €",
            "Cours Live": "{:.2f} €",
            "Investi (€)": "{:,.2f} €",
            "Valeur (€)": "{:,.2f} €",
            "PnL (€)": "{:+,.2f} €",
            "PnL (%)": "{:+.2f}%",
            "Alpha vs CW8": "{:+.2f}%",
            "RSI 1D": "{:.1f}",
            "TP1": "{:.2f} €",
            "TP2": "{:.2f} €",
            "Stop-Loss": "{:.2f} €",
            "Marge SL": "{:+.1f}%",
            "Risque SL (€)": "{:+,.2f} €",
        })
        st.dataframe(
            styler_spec,
            use_container_width=True,
            hide_index=True,
            column_config={
                "SL ↔ TP1": st.column_config.ProgressColumn(
                    "SL ↔ TP1",
                    help="Position du cours live entre Stop-Loss (0%) et TP1 (100%)",
                    min_value=0,
                    max_value=100,
                    format="%.0f%%",
                ),
                "Chart": st.column_config.LinkColumn("Chart", display_text="📈 Yahoo"),
            },
        )

        st.markdown("---")
        st.subheader("⚡ Actions & Gestion Dynamique des Lignes Spéculatives")
        sp_t1, sp_t2, sp_t3, sp_t4, sp_t5 = st.tabs([
            "🛡️ Break-Even (1-Click)",
            "✏️ Édition SL/TP",
            "🤖 Mode Auto IA",
            "🔒 Clôture FIFO",
            "📋 Importer Ticket Gemini",
        ])

        with sp_t1:
            be_id = st.selectbox(
                "Sélectionner une action pour caler le SL sur le PRU",
                options=df_spec["ID"].tolist(),
                format_func=lambda x: f"ID {x} — {df_spec[df_spec['ID']==x]['Action'].values[0]} (PnL: {df_spec[df_spec['ID']==x]['PnL (%)'].values[0]:+.2f}%)",
                key="eq_be_sel",
            )
            if st.button("🛡️ Passer en Break-Even (SL = PRU)", type="primary", key="btn_eq_be"):
                be_row = df_spec[df_spec["ID"] == be_id].iloc[0]
                set_equity_break_even(be_id)
                get_cached_open_speculative_equities.clear()
                send_telegram_notify(
                    f"🛡️ *ACTION SÉCURISÉE (BREAK-EVEN)*\n• **{be_row['Action']}** (`{be_row['Ticker']}`)\n• Nouveau Stop-Loss calé sur PRU : **{be_row['PRU']:.2f} €**"
                )
                st.success(f"✅ Stop-Loss aligné sur le PRU pour {be_row['Action']} !")
                st.rerun()

        with sp_t2:
            ed_id = st.selectbox(
                "Position à ajuster",
                options=df_spec["ID"].tolist(),
                format_func=lambda x: f"ID {x} — {df_spec[df_spec['ID']==x]['Action'].values[0]}",
                key="eq_ed_sel",
            )
            r_ed = df_spec[df_spec["ID"] == ed_id].iloc[0]
            base_pru = float(r_ed["PRU"])
            sk = f"eq_sl_preset_{ed_id}"
            if sk not in st.session_state:
                st.session_state[sk] = float(r_ed["Stop-Loss"])

            rc1, rc2, rc3, rc4 = st.columns(4)
            if rc1.button("-8% (Serré)", key="eq_sl_8"):
                st.session_state[sk] = round(base_pru * 0.92, 4)
                st.rerun()
            if rc2.button("-10% (Swing Std)", key="eq_sl_10"):
                st.session_state[sk] = round(base_pru * 0.90, 4)
                st.rerun()
            if rc3.button("-12% (Tactique)", key="eq_sl_12"):
                st.session_state[sk] = round(base_pru * 0.88, 4)
                st.rerun()
            if rc4.button("-15% (Max)", key="eq_sl_15"):
                st.session_state[sk] = round(base_pru * 0.85, 4)
                st.rerun()

            ec1, ec2, ec3 = st.columns(3)
            n_tp1 = ec1.number_input("Nouveau TP1 (+22% Swing) (€)", value=float(r_ed["TP1"]), format="%.2f", key=f"in_eq_tp1_{ed_id}")
            n_tp2 = ec2.number_input("Nouveau TP2 (+50% Ext.) (€)", value=float(r_ed["TP2"]), format="%.2f", key=f"in_eq_tp2_{ed_id}")
            n_sl = ec3.number_input("Nouveau Stop-Loss (€)", value=st.session_state[sk], format="%.2f", key=f"in_eq_sl_{ed_id}")
            if st.button("💾 Enregistrer Paliers", key="btn_save_eq_lvls"):
                update_equity_levels(ed_id, n_tp1, n_tp2, n_sl)
                get_cached_open_speculative_equities.clear()
                if sk in st.session_state:
                    del st.session_state[sk]
                send_telegram_notify(
                    f"✏️ *PALIERS ACTIONS MIS À JOUR*\n• **{r_ed['Action']}** (`{r_ed['Ticker']}`)\n• TP1 : **{n_tp1:.2f} €** | TP2 : **{n_tp2:.2f} €** | SL : **{n_sl:.2f} €**"
                )
                st.success("✅ Paliers mis à jour en base !")
                st.rerun()

        with sp_t3:
            au_id = st.selectbox(
                "Position à basculer",
                options=df_spec["ID"].tolist(),
                format_func=lambda x: f"ID {x} — {df_spec[df_spec['ID']==x]['Action'].values[0]} ({df_spec[df_spec['ID']==x]['Mode'].values[0]})",
                key="eq_au_sel",
            )
            au_row = df_spec[df_spec["ID"] == au_id].iloc[0]
            ac1, ac2 = st.columns(2)
            if ac1.button("🤖 Activer Auto IA", type="primary", key="btn_eq_auto_on"):
                toggle_equity_auto_tpsl(au_id, True)
                get_cached_open_speculative_equities.clear()
                send_telegram_notify(f"🤖 *MODE AUTO TP/SL ACTIVÉ (ACTIONS)*\n• **{au_row['Action']}** est désormais piloté par l'IA.")
                st.rerun()
            if ac2.button("👤 Passer en Manuel", key="btn_eq_auto_off"):
                toggle_equity_auto_tpsl(au_id, False)
                get_cached_open_speculative_equities.clear()
                send_telegram_notify(f"👤 *MODE AUTO TP/SL DÉSACTIVÉ (ACTIONS)*\n• **{au_row['Action']}** repasse en gestion manuelle.")
                st.rerun()

        with sp_t4:
            cl_id = st.selectbox(
                "Position vendue à archiver (FIFO)",
                options=df_spec["ID"].tolist(),
                format_func=lambda x: f"ID {x} — {df_spec[df_spec['ID']==x]['Action'].values[0]}",
                key="eq_cl_sel",
            )
            r_cl = df_spec[df_spec["ID"] == cl_id].iloc[0]
            ex_p = st.number_input("Prix de vente exécuté (€)", value=float(r_cl["Cours Live"]), format="%.2f", key="in_eq_exit")
            if st.button("🔒 Archiver la clôture", key="btn_eq_close"):
                close_equity_trade(cl_id, exit_price=ex_p, reason="MANUAL_CLOSE")
                get_cached_open_speculative_equities.clear()
                get_cached_equity_reconciliation.clear()
                send_telegram_notify(
                    f"🔒 *POSITION ACTION CLÔTURÉE (FIFO)*\n• **{r_cl['Action']}** (`{r_cl['Compte']}`)\n• Prix sortie : **{ex_p:.2f} €** (PRU : {r_cl['PRU']:.2f} €)"
                )
                st.success("✅ Opération archivée dans le journal FIFO !")
                st.rerun()
    else:
        st.info("Aucune ligne spéculative active en BDD.")

    if enriched_spec:
        with sp_t5:
            st.caption("Collez un ticket d'ordre généré par votre Compétence Gemini Actions pour pré-remplir automatiquement l'ajout de position.")
            raw_eq_tkt = st.text_area("Ticket d'ordre Gemini Bourse", height=140, key="ta_import_eq_tkt")
            if st.button("🔍 Pré-remplir depuis le ticket", key="btn_parse_eq_tkt"):
                st.session_state["parsed_eq_tkt"] = parse_equity_ticket(raw_eq_tkt)
            _pt = st.session_state.get("parsed_eq_tkt", {})
            if _pt:
                ic1, ic2, ic3 = st.columns(3)
                _in_sym = ic1.text_input("Nom du Titre", value=_pt.get("symbol", ""), key="imp_eq_sym")
                _in_tkr = ic2.text_input("Ticker Yahoo", value=_pt.get("yahoo_ticker", ""), key="imp_eq_tkr")
                _in_isin = ic3.text_input("Code ISIN", value=_pt.get("isin", ""), key="imp_eq_isin")
                ic4, ic5, ic6 = st.columns(3)
                _in_acc = ic4.selectbox("Compte", ["ORD DE SENANT", "CT DEPOT Bourse"], index=1 if "BOURSO" in str(_pt.get("account", "")).upper() else 0, key="imp_eq_acc")
                _in_pru = ic5.number_input("PRU Exécuté (€)", min_value=0.0, value=float(_pt.get("price_entry", 0.0)), format="%.4f", key="imp_eq_pru")
                _in_qty = ic6.number_input("Quantité", min_value=0.0, value=float(_pt.get("quantity", 0.0)), format="%.4f", key="imp_eq_qty")
                ic7, ic8, ic9 = st.columns(3)
                _in_amt = ic7.number_input("Montant Investi (€)", min_value=0.0, value=float(_pt.get("amount_eur", 0.0)), format="%.2f", key="imp_eq_amt")
                _in_tp1 = ic8.number_input("TP1 (€)", min_value=0.0, value=float(_pt.get("tp1_price", 0.0)), format="%.4f", key="imp_eq_tp1")
                _in_sl = ic9.number_input("Stop-Loss (€)", min_value=0.0, value=float(_pt.get("sl_price", 0.0)), format="%.4f", key="imp_eq_sl")
                if st.button("✅ Enregistrer la position en BDD", type="primary", key="btn_save_imp_eq"):
                    if _in_sym and _in_pru > 0:
                        add_speculative_equity(
                            symbol=_in_sym,
                            account=_in_acc,
                            price_entry=_in_pru,
                            quantity=_in_qty if _in_qty > 0 else (_in_amt / _in_pru),
                            amount_eur=_in_amt if _in_amt > 0 else (_in_qty * _in_pru),
                            yahoo_ticker=_in_tkr,
                            isin=_in_isin,
                            tp1_price=_in_tp1 if _in_tp1 > 0 else round(_in_pru * 1.22, 4),
                            sl_price=_in_sl if _in_sl > 0 else round(_in_pru * 0.88, 4),
                            cw8_price_entry=cw8_live_price,
                        )
                        get_cached_open_speculative_equities.clear()
                        del st.session_state["parsed_eq_tkt"]
                        st.success(f"✅ Position {_in_sym} ({_in_tkr}) ajoutée au suivi Play !")
                        st.rerun()
                    else:
                        st.warning("Veuillez renseigner au minimum le nom du titre et le PRU (€).")

    with st.expander("📋 Journal FIFO des Opérations Clôturées", expanded=False):
        hist_rows = get_closed_equity_history()
        if hist_rows:
            df_h = pd.DataFrame(hist_rows, columns=["ID", "Action", "Compte", "PRU (€)", "Sortie (€)", "Investi (€)", "PnL (€)", "PnL (%)", "Ouverture", "Clôture", "Raison"])
            st.dataframe(df_h, use_container_width=True, hide_index=True)
        else:
            st.info("Aucune opération clôturée enregistrée.")

# ==============================================================================
# ONGLET 3 : SCREENER RSI MULTI-TF & DÉCOUVERTE DYNAMIQUE DU MARCHÉ
# ==============================================================================
elif _eq_selected == _EQ_NAV_LABELS[2]:
    with st.expander("📖 Guide de lecture — Screener RSI & Découverte Dynamique du Marché"):
        st.markdown("""
            Outil de détection des points d'entrée techniques et d'exploration d'opportunités hors portefeuille :
            * **Heatmap RSI Multi-Timeframe :** Calcule le RSI (1h, 4h, 1D) et l'écart à la SMA 200 sur l'ensemble de vos ETF et actions vives. Un **RSI 1D ≤ 30** (vert vif) signale une zone de survente propice au déploiement progressif de votre Poudre Sèche.
            * **Découverte Dynamique Séparée :** Scanne un vivier liquide Euronext Paris & US éligible à vos CTO (en filtrant automatiquement vos titres déjà détenus) et sépare :
              1. **Opportunités Spéculatives ('Actions Chocs') :** Rebonds techniques RSI ou momentum supérieur au MSCI World.
              2. **Opportunités CORE / MT-LT (ETF & Blue Chips) :** Points d'accumulation DCA sur replis de marché.
        """)

    st.subheader("🔥 Heatmap RSI Multi-Timeframe (Portefeuille Actuel : ETF & Actions Vives)")

    screener_rows = []
    for item in enriched_all_lines:
        if item["yahoo_ticker"]:
            screener_rows.append({
                "Poche": "🚀 Spéculatif" if item["bucket"] == "CT_SPECULATIVE" else "💎 Cœur MT/LT",
                "Titre": item["name"],
                "Ticker": item["yahoo_ticker"],
                "Compte": item["account"],
                "Valeur (€)": item["value_eur"],
                "PnL Latent (%)": item["pnl_pct"],
                "Var 24h (%)": item["change_24h_pct"],
                "RSI 1h": item["rsi_1h"],
                "RSI 4h": item["rsi_4h"],
                "RSI 1D": item["rsi_1d"],
                "Dist SMA200": item["dist_sma200_pct"],
            })

    if screener_rows:
        df_scr = pd.DataFrame(screener_rows).sort_values(by="RSI 1D", ascending=True)
        styler_scr = df_scr.style.map(color_rsi, subset=["RSI 1h", "RSI 4h", "RSI 1D"]).format({
            "Valeur (€)": "{:,.2f} €",
            "PnL Latent (%)": "{:+.2f}%",
            "Var 24h (%)": "{:+.2f}%",
            "RSI 1h": "{:.1f}",
            "RSI 4h": "{:.1f}",
            "RSI 1D": "{:.1f}",
            "Dist SMA200": "{:+.1f}%",
        })
        st.dataframe(styler_scr, use_container_width=True, hide_index=True)

        oversold = df_scr[df_scr["RSI 1D"] <= 35]["Titre"].tolist()
        if oversold:
            st.success(f"💡 **Zone d'accumulation technique en portefeuille (RSI 1D ≤ 35) :** {', '.join(oversold)}")

    st.markdown("---")
    st.subheader("🔭 Découverte Dynamique du Marché (Hors Portefeuille — Spéculatif vs CORE)")

    if DISCOVERY_AVAILABLE:
        d_c1, d_c2 = st.columns([1, 4])
        with d_c1:
            force_disc = st.button("🔄 Forcer Re-scan Marché", type="primary", key="btn_eq_force_disc")
        with d_c2:
            st.caption("Scan multi-threadé Euronext & US filtrant automatiquement les titres déjà détenus en portefeuille (Cache TTL 15 min).")

        if force_disc:
            get_cached_dynamic_equity_candidates.clear()
            disc_data = get_dynamic_equity_candidates(top_spec=8, top_core=8, force_refresh=True)
        else:
            disc_data = get_cached_dynamic_equity_candidates(top_spec=8, top_core=8)
        col_d_spec, col_d_core = st.columns(2)

        with col_d_spec:
            st.markdown("##### 🚀 Vivier Spéculatif ('Actions Chocs / Play')")
            if disc_data.get("speculative"):
                df_d_spec = pd.DataFrame(disc_data["speculative"])[
                    ["ticker", "name", "price", "alpha_vs_cw8", "rsi_1d", "opportunity_type"]
                ]
                df_d_spec.columns = ["Ticker", "Valeur", "Cours", "Alpha CW8", "RSI 1D", "Signal"]
                st.dataframe(
                    df_d_spec.style.map(color_rsi, subset=["RSI 1D"]).format({
                        "Cours": "{:.2f}",
                        "Alpha CW8": "{:+.2f}%",
                        "RSI 1D": "{:.1f}",
                    }),
                    use_container_width=True,
                    hide_index=True,
                )

        with col_d_core:
            st.markdown("##### 💎 Vivier CORE / MT-LT (ETF & Blue Chips)")
            if disc_data.get("core"):
                df_d_core = pd.DataFrame(disc_data["core"])[
                    ["ticker", "name", "price", "dist_sma200_pct", "rsi_1d", "opportunity_type"]
                ]
                df_d_core.columns = ["Ticker", "Support", "Cours", "vs SMA200", "RSI 1D", "Signal"]
                st.dataframe(
                    df_d_core.style.map(color_rsi, subset=["RSI 1D"]).format({
                        "Cours": "{:.2f}",
                        "vs SMA200": "{:+.1f}%",
                        "RSI 1D": "{:.1f}",
                    }),
                    use_container_width=True,
                    hide_index=True,
                )
    else:
        st.info("Module `equity_discovery_engine.py` non disponible.")

# ==============================================================================
# ONGLET 4 : CENTRE D'ALERTES, RÉCONCILIATION & ZOMBIES CTO
# ==============================================================================
elif _eq_selected == _EQ_NAV_LABELS[3]:
    with st.expander("📖 Guide de lecture — Centre d'Alertes, Réconciliation & Fiscalité CTO"):
        st.markdown("""
            Vigie automatisée de cohérence comptable et de gestion des risques Bourse :
            * **Détection Auto des Nouveaux Achats Finary :** Dès qu'un nouvel ordre d'achat exécuté sur votre CTO LCL ou BoursoBank remonte via Finary, le système le détecte ici et vous permet de l'**intégrer en 1 clic** dans votre cockpit Play (avec PRU exact, auto-résolution du ticker Yahoo et alerte Telegram).
            * **Synchronisation des Volumes & Lignes Fantômes :** Détecte les renforts partiels (>= 15 %) et les positions vendues à archiver dans le journal FIFO.
            * **Sentinelle Zombies & Tax-Loss Harvesting (PFU 30 %) :** Identifie les actions vives sur CTO accusant une moins-value latente sévère (`≤ -15 %`) et chiffre l'économie d'impôt réalisable en fin d'année fiscale.
        """)

    st.subheader("🕵️ Rapprochement Finary vs Base de Données (`equity_wealth.db`)")

    if discrepancies:
        st.warning(f"🔔 **{len(discrepancies)} événement(s) ou écart(s) détecté(s) entre Finary et votre cockpit :**")
        for idx_d, disc in enumerate(discrepancies):
            d_type = disc["type"]
            d_sym = disc["symbol"]
            d_acc = disc["account"]
            d_id = disc.get("id")

            if d_type == "NEW_SPECULATIVE_DETECTED":
                border_c, bg_c, badge = "#00ffcc", "#152a26", "💡 NOUVEL ACHAT SPÉCULATIF DÉTECTÉ"
            elif d_type == "GHOST_POSITION":
                border_c, bg_c, badge = "#ff4d4d", "#2a1515", "🔴 POSITION VENDUE / FANTÔME"
            else:
                border_c, bg_c, badge = "#ffa500", "#2a2215", "🟡 ÉCART DE QUANTITÉ (RENFORT / ALLÈGEMENT)"

            st.markdown(
                f"""
                <div style="padding: 12px 16px; border-radius: 8px; border: 1px solid {border_c}; margin-bottom: 10px; background-color: {bg_c};">
                    <h4 style="margin: 0; color: {border_c};">{badge} — {d_sym} ({d_acc})</h4>
                    <p style="margin: 4px 0 0 0; font-size: 13px; color: #eee;">{disc['desc']}</p>
                </div>
                """,
                unsafe_allow_html=True,
            )

            if d_type == "NEW_SPECULATIVE_DETECTED":
                c_b1, c_b2 = st.columns(2)
                with c_b1:
                    if st.button(
                        f"🚀 Ajouter au Cockpit Play ({d_sym} — {disc['current_val']:,.2f} €)",
                        type="primary",
                        key=f"onboard_spec_{idx_d}_{d_sym}",
                    ):
                        add_speculative_equity(
                            symbol=d_sym,
                            account=d_acc,
                            price_entry=disc["price_entry"],
                            quantity=disc["quantity"],
                            amount_eur=disc["amount_eur"],
                            yahoo_ticker=disc.get("yahoo_ticker", ""),
                            isin=disc.get("isin", ""),
                            cw8_price_entry=cw8_live_price,
                        )
                        get_cached_open_speculative_equities.clear()
                        get_cached_all_classifications.clear()
                        get_cached_equity_reconciliation.clear()
                        send_telegram_notify(
                            f"🚀 *NOUVELLE ACTION INTÉGRÉE AU COCKPIT PLAY*\n• **{d_sym}** sur _{d_acc}_\n• Montant : **{disc['amount_eur']:,.2f} €** (PRU : {disc['price_entry']:.2f} €)\n• Suivi Swing 1–30j TP/SL activé."
                        )
                        st.success(f"✅ {d_sym} ajouté à votre Poche Spéculative !")
                        st.rerun()
                with c_b2:
                    if st.button(
                        f"💎 Reclasser en Cœur MT/LT ({d_sym})",
                        key=f"reclass_core_{idx_d}_{d_sym}",
                    ):
                        ak_reclass = f"{disc['isin']}_{d_acc}" if disc.get("isin") else f"{d_sym}_{d_acc}"
                        upsert_asset_classification(
                            asset_key=ak_reclass,
                            name=d_sym,
                            account=d_acc,
                            isin=disc.get("isin", ""),
                            yahoo_ticker=disc.get("yahoo_ticker", ""),
                            bucket="MT_CORE_ETF",
                        )
                        get_cached_all_classifications.clear()
                        get_cached_open_speculative_equities.clear()
                        get_cached_equity_reconciliation.clear()
                        send_telegram_notify(f"💎 *ACTION RECLASSÉE EN CŒUR MT/LT*\n• **{d_sym}** transféré hors poche spéculative.")
                        st.success(f"✅ {d_sym} reclassé en Cœur MT/LT !")
                        st.rerun()

            elif d_type == "VOLUME_MISMATCH":
                if st.button(
                    f"🔄 Synchroniser quantité & PRU ID {d_id} ({d_sym} -> {disc['finary_qty']:.2f} titres)",
                    key=f"sync_vol_eq_{d_id}",
                ):
                    conn = get_connection()
                    try:
                        c = conn.cursor()
                        c.execute("SELECT quantity, price_entry, amount_eur, step FROM speculative_equities WHERE id = ?", (d_id,))
                        prev_row = c.fetchone()
                        new_step = prev_row[3] if prev_row else "ENTRY"

                        if prev_row and disc["adjusted_qty"] < (prev_row[0] * 0.95):
                            new_step = "TP1_DONE"
                            sold_q = prev_row[0] - disc["adjusted_qty"]
                            sold_inv = round(sold_q * prev_row[1], 2)
                            f_val = float(disc.get("finary_val") or disc.get("current_val") or disc.get("adjusted_amount_eur") or 0.0)
                            curr_p_est = (f_val / disc["adjusted_qty"]) if (disc["adjusted_qty"] > 0 and f_val > 0) else prev_row[1]
                            realized_pnl = round((sold_q * curr_p_est) - sold_inv, 2)
                            realized_pct = round(((curr_p_est - prev_row[1]) / prev_row[1] * 100.0), 2) if prev_row[1] > 0 else 0.0
                            c.execute("PRAGMA table_info(closed_equity_trades)")
                            t_cols = [r[1] for r in c.fetchall()]
                            c_map = {
                                "symbol": f"{d_sym} (Allègement)", "account": d_acc,
                                "entry_price": prev_row[1], "price_entry": prev_row[1],
                                "exit_price": round(curr_p_est, 4), "price_exit": round(curr_p_est, 4),
                                "amount_eur": sold_inv, "invested_eur": sold_inv,
                                "pnl_eur": realized_pnl, "pnl_pct": realized_pct,
                                "reason": "PARTIAL_TP1_FREE_RIDE", "close_reason": "PARTIAL_TP1_FREE_RIDE",
                            }
                            i_cols = [col for col in t_cols if col in c_map]
                            i_vals = [c_map[col] for col in i_cols]
                            c.execute(f"INSERT INTO closed_equity_trades ({', '.join(i_cols)}) VALUES ({', '.join(['?']*len(i_vals))})", i_vals)

                        if new_step == "TP1_DONE":
                            c.execute(
                                "UPDATE speculative_equities SET quantity = ?, price_entry = ?, amount_eur = ?, step = ?, sl_price = MAX(sl_price, ?) WHERE id = ?",
                                (disc["adjusted_qty"], disc["adjusted_pru"], disc["adjusted_amount_eur"], new_step, disc["adjusted_pru"], d_id),
                            )
                        else:
                            c.execute(
                                "UPDATE speculative_equities SET quantity = ?, price_entry = ?, amount_eur = ?, step = ? WHERE id = ?",
                                (disc["adjusted_qty"], disc["adjusted_pru"], disc["adjusted_amount_eur"], new_step, d_id),
                            )
                        conn.commit()
                    finally:
                        conn.close()
                    get_cached_open_speculative_equities.clear()
                    get_cached_equity_reconciliation.clear()
                    send_telegram_notify(
                        f"🔄 *VOLUME ACTION RESYNCHRONISÉ*\n• **{d_sym}** : {disc['finary_qty']:.2f} titres | PRU : {disc['adjusted_pru']:.2f} €"
                    )
                    st.success(f"✅ Ligne {d_sym} resynchronisée avec Finary !")
                    st.rerun()

            elif d_type == "GHOST_POSITION":
                if st.button(
                    f"🔒 Archiver la vente en FIFO ID {d_id} ({d_sym})",
                    key=f"close_ghost_eq_{d_id}",
                ):
                    close_equity_trade(d_id, exit_price=disc["exit_price"], reason="FINARY_SOLD_SYNC")
                    get_cached_open_speculative_equities.clear()
                    get_cached_equity_reconciliation.clear()
                    send_telegram_notify(f"🧹 *VENTE SYNCHRONISÉE & ARCHIVÉE (FIFO)*\n• **{d_sym}** clôturé en base de données.")
                    st.success(f"✅ Position {d_sym} archivée dans le journal FIFO !")
                    st.rerun()
    else:
        st.success("✅ Parfaite synchronisation : toutes vos lignes Finary sont alignées avec la base de données.")

    st.markdown("---")
    st.subheader("🧟 Sentinelle des Actifs Zombies & Tax-Loss Harvesting (CTO)")

    zombies = [
        item for item in enriched_all_lines
        if item["bucket"] == "CT_SPECULATIVE" and item["pnl_pct"] <= -15.0 and item["value_eur"] >= 50.0
    ]

    if zombies:
        for z in sorted(zombies, key=lambda x: x["pnl_eur"]):
            tax_saving_pfu = abs(z["pnl_eur"]) * 0.30
            veto_rsi = z["rsi_1d"] <= 30.0
            veto_msg = " | ⏸️ **VETO SURVENTE (RSI 1D ≤ 30 : attendre rebond technique)**" if veto_rsi else ""
            st.markdown(
                f"""
                <div style="padding: 12px 16px; border-radius: 8px; border: 1px solid #ff4d4d; margin-bottom: 10px; background-color: #2a1515;">
                    <h4 style="margin: 0; color: #ff6666;">🧟 ZOMBIE CTO — {z['name']} ({z['account']}){veto_msg}</h4>
                    <p style="margin: 4px 0 0 0; font-size: 13px; color: #eee;">
                        <b>Valeur actuelle :</b> {z['value_eur']:,.2f} € | <b>Moins-value latente :</b> <span style="color:#ff6666; font-weight:bold;">{z['pnl_eur']:+,.2f} € ({z['pnl_pct']:+.2f}%)</span> | <b>RSI 1D :</b> {z['rsi_1d']:.1f}<br>
                        <b>Économie d'impôt PFU (30%) récupérable :</b> <span style="color:#00ffcc; font-weight:bold;">+{tax_saving_pfu:,.2f} €</span> sur vos plus-values CTO de l'année.
                    </p>
                </div>
                """,
                unsafe_allow_html=True,
            )
    else:
        st.success("🟢 Aucune action zombie en attrition critique détectée.")

# ==============================================================================
# ONGLET 5 : ASSISTANT IA PRO & TICKETS D'ORDRES BOURSE (SSOT)
# ==============================================================================
elif _eq_selected == _EQ_NAV_LABELS[4]:
    with st.expander("📖 Guide de lecture — Assistant IA Stratège Bourse & Tickets d'Ordres"):
        st.markdown("""
            Votre comité d'investissement IA piloté par vos règles patrimoniales SSOT :
            * **Recalibrage Auto TP/SL (IA) :** Exécute à la demande le moteur `equity_auto_tpsl.py` pour remonter les Stop-Loss (Verrou Ratchet) et sécuriser les lignes en gain ≥ +22 %.
            * **Audits Spécialisés en 1 Clic :**
              1. *Audit Poche Spéculative :* Identifie les prises de profit Swing 1–30j sur vos actions chocs et les opportunités d'achat du vivier dynamique.
              2. *Audit Protection & Tax-Loss CTO :* Vérifie vos Stop-Loss et propose des arbitrages fiscaux (purge de moins-values latentes CTO).
              3. *Arbitrages Macro MT/LT :* Oriente votre flux d'épargne mensuel (salaire + 13e mois + loyer LMNP) vers vos ETF cœur de portefeuille, avec **application 1-Click des thèses en BDD**.
        """)

    st.subheader("🤖 Stratège Actions & Patrimoine IA (Prompts SSOT & Tickets Bourse)")

    if AUTO_TPSL_AVAILABLE:
        st.markdown("##### ⚡ Gestion Automatique des Paliers TP/SL Actions (IA)")
        col_a1, col_a2 = st.columns([2, 3])
        with col_a1:
            if st.button("🤖 Lancer le Recalibrage Auto TP/SL (IA)", type="primary", use_container_width=True):
                with st.spinner("Analyse des cours live, RSI et recalibrage Ratchet..."):
                    res_tpsl = run_equity_auto_tpsl_cycle(manual_trigger=True)
                    for lg in res_tpsl["logs"]:
                        st.write(lg)
                    if res_tpsl["updated_count"] > 0:
                        send_telegram_notify(
                            f"🤖 *RECALIBRAGE AUTO TP/SL ACTIONS (IA)*\n• {res_tpsl['updated_count']} ligne(s) ajustée(s) via le dashboard."
                        )
                        st.cache_data.clear()
        with col_a2:
            st.caption("💡 S'exécute automatiquement via Cron à 12h30 et 18h00 (Lun–Ven), ou à la demande ci-contre.")
        st.markdown("---")

    ai_c1, ai_c2, ai_c3 = st.columns(3)
    preset_prompt = None
    preset_context = None

    _ai_spec_rows = get_cached_open_speculative_equities()
    spec_db_lookup = {(r[1], r[3]): r for r in _ai_spec_rows}
    closed_recent = get_closed_equity_history()[:8]
    closed_summary_str = (
        "\n".join([f"- {c[1]} ({c[2]}) : clôturé le {c[9]} | PnL: {c[6]:+.2f} € ({c[7]:+.1f}%) | Motif: {c[10]}" for c in closed_recent])
        if closed_recent else "Aucune clôture récente."
    )

    spec_summary_items = []
    for x in enriched_all_lines:
        if x["bucket"] == "CT_SPECULATIVE":
            db_r = spec_db_lookup.get((x["name"], x["account"]))
            step_val = db_r[11] if db_r else "ENTRY"
            sl_val = (db_r[10] or 0.0) if db_r else 0.0
            tp1_val = (db_r[8] or 0.0) if db_r else 0.0
            tp2_val = (db_r[9] or 0.0) if db_r else 0.0
            days_open = compute_holding_days(db_r[15]) if db_r else 0
            cw8_e_val = float(db_r[13] or 0.0) if (db_r and len(db_r) > 13) else 0.0
            if cw8_e_val > 0 and cw8_live_price > 0:
                cw8_cumul_pct = ((cw8_live_price - cw8_e_val) / cw8_e_val) * 100.0
                alpha_cw8_real = round(x["pnl_pct"] - cw8_cumul_pct, 2)
            else:
                alpha_cw8_real = x["alpha_vs_cw8"]
            is_free_ride = (step_val in ["TP1_DONE", "TP2_DONE"]) or (sl_val >= (x["pru_eur"] or 999999))
            spec_summary_items.append({
                "Action": x["name"],
                "Ticker": x["yahoo_ticker"],
                "Compte": x["account"],
                "ISIN": x["isin"],
                "PRU": x["pru_eur"],
                "Valeur_EUR": x["value_eur"],
                "PnL_Pct": x["pnl_pct"],
                "Alpha_vs_CW8_Pct": alpha_cw8_real,
                "RSI_1D": x["rsi_1d"],
                "Jours_Detention": days_open,
                "Etape_Suivi_BDD": (
                    "TP1_DONE (FREE RIDE ACTIF — NE PAS RECOMMANDER UNE NOUVELLE VENTE DE 50%)"
                    if is_free_ride else "ENTRY"
                ),
                "TP1_EUR": tp1_val,
                "TP2_EUR": tp2_val,
                "SL_EUR": sl_val,
            })

    spec_summary_json = json.dumps(
        spec_summary_items,
        indent=2,
        ensure_ascii=False,
    ) + f"\n\nHISTORIQUE DES PRISES DE PROFITS DÉJÀ EXÉCUTÉES (NE PAS RECOMMANDER UNE NOUVELLE VENTE PARTIELLE TP1 SI DÉJÀ EN 'TP1_DONE' / FREE RIDE) :\n{closed_summary_str}"

    core_summary_json = json.dumps(
        [
            {
                "Support": x["name"],
                "Ticker": x["yahoo_ticker"],
                "Compte": x["account"],
                "ISIN": x["isin"],
                "Valeur_EUR": x["value_eur"],
                "PnL_Pct": x["pnl_pct"],
                "RSI_1D": x["rsi_1d"],
            }
            for x in enriched_all_lines if x["bucket"] == "MT_CORE_ETF"
        ],
        indent=2,
        ensure_ascii=False,
    )

    dyn_discovery_block = ""
    if DISCOVERY_AVAILABLE:
        try:
            _d_raw = get_cached_dynamic_equity_candidates(top_spec=8, top_core=8)
            d_ai = {
                "speculative": (_d_raw.get("speculative") or [])[:6],
                "core": (_d_raw.get("core") or [])[:6],
            }
            dyn_discovery_block = f"\nVIVIER DYNAMIQUE DU MARCHÉ (HORS PORTEFEUILLE) :\n{json.dumps(d_ai, indent=2, ensure_ascii=False)}"
        except Exception:
            pass

    _marge_cap_6 = max(0.0, (total_equity_portfolio * 0.06) - val_ct_speculative)
    _budget_play_deployable = max(0.0, min(_marge_cap_6, poudre_seche_bourse))
    _custom_geo_ai = get_cached_geo_allocations()
    _geo_global_ai = compute_portfolio_geo_breakdown(enriched_all_lines, custom_geo_map=_custom_geo_ai)
    _geo_ex_sal_ai = compute_portfolio_geo_breakdown(
        enriched_all_lines, custom_geo_map=_custom_geo_ai, buckets_filter=["MT_CORE_ETF", "CT_SPECULATIVE"]
    )
    _geo_summary_block = (
        f"- Exposition Géographique par Transparence (Look-Through, hors Or/Crypto ETP/Cash) :\n"
        f"  • {format_geo_prompt_summary(_geo_global_ai, 'Global (LT+MT+CT)')}\n"
        f"  • {format_geo_prompt_summary(_geo_ex_sal_ai, 'Hors Salarial (MT+CT)')}"
    )

    common_wealth_header = f"""
DONNÉES PATRIMONIALES & MACRO EN TEMPS RÉEL :
- Boussole Macro Bourse : Régime {macro_compass['regime']} ({macro_compass['macro_stars']}/5 ⭐) | VIX : {macro_compass['vix']} | Taux 10Y US : {macro_compass['us_10y_yield']}% | MSCI World (CW8.PA) : {cw8_live_price} € ({cw8_24h_pct:+.2f}% 24h, {macro_compass.get('cw8_dist_sma200_pct', 0.0):+.1f}% vs SMA200)
- Ventilation des 4 Poches Actions & Cash Bourse ({total_equity_portfolio:,.2f} €) :
  1. Socle Salarial & Retraite (LT_SALARIAL) : {val_lt_salarial:,.2f} € ({pct_lt:.1f}%)
  2. Cœur Indiciel & Fonds (MT_CORE_ETF) : {val_mt_core:,.2f} € ({pct_mt:.1f}%)
  3. Poche Spéculative 'Actions Chocs' Swing 1–30j (CT_SPECULATIVE) : {val_ct_speculative:,.2f} € ({pct_ct:.1f}%) [Cap Strict ≤ 6% | Budget Play Déployable Immédiatement : {_budget_play_deployable:,.2f} €]
  4. Poudre Sèche Bourse Immédiatement Disponible : {poudre_seche_bourse:,.2f} € (Espèces Courtage : {brokerage_cash:,.2f} € | Surplus Livret A > {buffer_livret:,.0f} € : {arbitrable_savings:,.2f} €)
{_geo_summary_block}
- Matelas de Sécurité Sanctuarisé (Livret A LCL) : {buffer_livret:,.2f} € (Intouchable)
- Capacité d'Épargne & Flux Mensuel Projeté (Fin de Mois — après encaissement salaire/prime/loyer, non encore sur compte courant en début de mois) :
  • Salaire Net du Mois : {sal_data['current_month_salary']:,.2f} € {sal_data['detail_label']}
  • Revenus Passifs (LMNP 791 € + Dividendes + Intérêts) : {div_metrics['monthly_passive_income']:,.2f} €/mois (Taux Indépendance : {sal_data['independence_ratio']:.1f}%)
  • Flux Épargne Net Projeté Fin de Mois (après mensualité crédit RP -{re_data['monthly_loan_payment']:,.2f} €) : {sal_data['net_free_cash_flow_month']:+,.2f} €/mois (Tout ticket financé par ce flux doit mentionner : Exécution différée en fin de mois à réception des fonds)
{dyn_discovery_block}
"""

    _q1 = "Audite ma Poche Spéculative ('Actions Chocs' Swing 1-30j), identifie les lignes à écrémer ou renforcer sur repli RSI et génère les tickets d'ordres Bourse correspondants."
    _q2 = "Exécute un audit de protection Stop-Loss sur mes actions vives et identifie les opportunités de Tax-Loss Harvesting avant fin d'année."
    _q3 = "Audite ma Poche Cœur MT/LT (ETF, Mon Petit Placement, Or), évalue l'allocation globale et propose le fléchage optimal de mon flux d'épargne projeté."

    with ai_c1:
        if st.button("🚀 Audit Spéculatif (API)", use_container_width=True):
            sys_p = get_system_prompt("equity_advisor_speculative") if PROMPT_LOADER_AVAILABLE else ""
            preset_prompt = _q1
            preset_context = f"{sys_p}\n\n{common_wealth_header}\n\nDÉTAIL POCHE SPÉCULATIVE :\n{spec_summary_json}"
        if st.button("📋 Prompt Web : Spéculatif (0 $)", use_container_width=True, key="eq_web_p1"):
            sys_p = get_system_prompt("equity_advisor_speculative") if PROMPT_LOADER_AVAILABLE else ""
            st.session_state["eq_web_prompt_title"] = "Audit Poche Spéculative ('Actions Chocs' Swing 1-30j)"
            st.session_state["eq_web_prompt_body"] = f"{sys_p}\n\n{common_wealth_header}\n\nDÉTAIL POCHE SPÉCULATIVE :\n{spec_summary_json}\n\n---\n### 🎯 CONSIGNE D'ANALYSE :\n{_q1}"

    with ai_c2:
        if st.button("🛡️ Audit Protection SL (API)", use_container_width=True):
            sys_p = get_system_prompt("equity_risk_manager") if PROMPT_LOADER_AVAILABLE else ""
            preset_prompt = _q2
            preset_context = f"{sys_p}\n\n{common_wealth_header}\n\nDÉTAIL POCHE SPÉCULATIVE :\n{spec_summary_json}"
        if st.button("📋 Prompt Web : Protection SL (0 $)", use_container_width=True, key="eq_web_p2"):
            sys_p = get_system_prompt("equity_risk_manager") if PROMPT_LOADER_AVAILABLE else ""
            st.session_state["eq_web_prompt_title"] = "Audit Protection SL & Tax-Loss CTO"
            st.session_state["eq_web_prompt_body"] = f"{sys_p}\n\n{common_wealth_header}\n\nDÉTAIL POCHE SPÉCULATIVE :\n{spec_summary_json}\n\n---\n### 🎯 CONSIGNE D'ANALYSE :\n{_q2}"

    with ai_c3:
        if st.button("⚖️ Arbitrages Macro MT/LT (API)", use_container_width=True):
            sys_p = get_system_prompt("equity_macro_arbitrage") if PROMPT_LOADER_AVAILABLE else ""
            preset_prompt = _q3
            preset_context = f"{sys_p}\n\n{common_wealth_header}\n\nDÉTAIL POCHE CŒUR MT/LT :\n{core_summary_json}"
        if st.button("📋 Prompt Web : Macro MT/LT (0 $)", use_container_width=True, key="eq_web_p3"):
            sys_p = get_system_prompt("equity_macro_arbitrage") if PROMPT_LOADER_AVAILABLE else ""
            st.session_state["eq_web_prompt_title"] = "Arbitrages Macro MT/LT & Fléchage Flux"
            st.session_state["eq_web_prompt_body"] = f"{sys_p}\n\n{common_wealth_header}\n\nDÉTAIL POCHE CŒUR MT/LT :\n{core_summary_json}\n\n---\n### 🎯 CONSIGNE D'ANALYSE :\n{_q3}"

    if st.session_state.get("eq_web_prompt_body"):
        from prompt_transfer import render_prompt_transfer_panel
        render_prompt_transfer_panel(
            st_mod=st,
            prompt_title=st.session_state.get("eq_web_prompt_title", "Prompt Gemini Web"),
            full_prompt=st.session_state["eq_web_prompt_body"],
            cockpit_kind="Actions",
            session_body_key="eq_web_prompt_body",
            key_prefix="eq_wp",
        )
        with st.expander("📥 Optionnel : Coller le JSON de retour Gemini Web (`equity_proposals`) pour mise à jour BDD"):
            _pasted_eq_json = st.text_area("Collez ici la réponse ou le bloc JSON généré par Gemini Web :", height=120, key="ta_paste_eq_json")
            if st.button("✨ Appliquer les qualifications en BDD", key="btn_apply_pasted_eq"):
                _props = extract_equity_proposals_from_text(_pasted_eq_json)
                if not _props:
                    try:
                        _raw_j = json.loads(_pasted_eq_json.strip())
                        _props = _raw_j.get("equity_proposals", _raw_j)
                    except Exception:
                        _props = None
                if _props and isinstance(_props, dict):
                    for p_name, p_d in _props.items():
                        update_core_etf_metadata(p_name, p_d.get("status", "ACTIVE"), p_d.get("notes", ""))
                    send_telegram_notify(f"✨ *QUALIFICATIONS THÈSES BOURSE APPLIQUÉES (IMPORT WEB)*\n• {len(_props)} support(s) mis à jour en BDD.")
                    st.success(f"✅ {len(_props)} qualification(s) enregistrée(s) en BDD !")
                else:
                    st.error("Format JSON `equity_proposals` non reconnu.")

    st.markdown("---")
    if "eq_messages" not in st.session_state:
        st.session_state.eq_messages = [{
            "role": "assistant",
            "content": "Bonjour ! Je suis ton stratège patrimonial & actions. Sélectionne une analyse rapide ci-dessus ou pose-moi ta question sur tes CTO, ETF ou ton épargne salariale.",
        }]

    for idx_m, msg in enumerate(st.session_state.eq_messages):
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg["role"] == "assistant":
                if msg.get("model"):
                    st.caption(f"🤖 *Analyse générée avec succès via `{msg['model']}`*")
                props = extract_equity_proposals_from_text(msg["content"])
                if props and isinstance(props, dict):
                    st.markdown("---")
                    st.markdown("##### ✨ Qualifications de Thèses suggérées par l'IA :")
                    p_cols = st.columns(min(4, len(props)))
                    for i_p, (p_name, p_d) in enumerate(props.items()):
                        c_p = p_cols[i_p % len(p_cols)]
                        st_v = p_d.get("status", "ACTIVE")
                        nt_v = p_d.get("notes", "")
                        b_ico = "🟢" if st_v == "ACTIVE" else ("🟡" if st_v == "WATCHLIST_TRIM" else "🔴")
                        c_p.caption(f"{b_ico} **{p_name}** : `{st_v}`\n*{nt_v}*")
                    if st.button("✨ Appliquer ces qualifications en BDD (1-Click)", type="primary", key=f"apply_eq_prop_h_{idx_m}"):
                        for p_name, p_d in props.items():
                            update_core_etf_metadata(p_name, p_d.get("status", "ACTIVE"), p_d.get("notes", ""))
                        send_telegram_notify(f"✨ *QUALIFICATIONS THÈSES BOURSE APPLIQUÉES (1-CLICK IA)*\n• {len(props)} support(s) mis à jour en BDD.")
                        st.success("✅ Qualifications enregistrées en base de données !")
                        st.rerun()

    u_in = st.chat_input("Ex: Quelle part de ma poudre sèche déployer sur l'ETF S&P 500 ou NVIDIA cette semaine ?")
    to_run = u_in or preset_prompt

    if to_run:
        st.session_state.eq_messages.append({"role": "user", "content": to_run})
        with st.chat_message("user"):
            st.markdown(to_run)

        if not preset_context:
            sys_default = get_system_prompt("equity_macro_arbitrage") if PROMPT_LOADER_AVAILABLE else ""
            preset_context = f"{sys_default}\n\n{common_wealth_header}\n\nPOCHE SPÉCULATIVE :\n{spec_summary_json}\n\nPOCHE CŒUR MT/LT :\n{core_summary_json}"

        with st.chat_message("assistant"):
            with st.spinner("Analyse des marchés et génération des recommandations..."):
                try:
                    ans, used_m = call_gemini_with_fallback(
                        prompt_text=to_run,
                        system_instruction=preset_context,
                    )
                    st.markdown(ans)
                    st.caption(f"🤖 *Analyse générée avec succès via `{used_m}`*")
                    st.session_state.eq_messages.append({"role": "assistant", "content": ans, "model": used_m})
                    if extract_equity_proposals_from_text(ans):
                        st.rerun()
                except Exception as e:
                    st.error(f"⚠️ Erreur Gemini : {e}")

# ==============================================================================
# ONGLET 6 : ADMINISTRATION, MAPPING DES POCHES & SSOT CONTROL PANEL
# ==============================================================================
elif _eq_selected == _EQ_NAV_LABELS[5]:
    if show_eq_guides:
        with st.expander("📖 Guide de lecture — Administration & Gouvernance SSOT"):
            st.markdown("""
                Panneau de contrôle centralisé de votre infrastructure Bourse & Patrimoine :
                * **Référentiel des Lignes Finary :** Reclassez à tout moment un titre entre **`LT_SALARIAL`**, **`MT_CORE_ETF`** et **`CT_SPECULATIVE`**, ou ajustez son ticker Yahoo Finance (`.PA`, `.DE`, US). Toute sortie de `CT_SPECULATIVE` clôture automatiquement le suivi TP/SL associé.
                * **Géographie Look-Through :** Surchargez manuellement les % par zone ou excluez un actif (Or, Crypto ETP…).
                * **Paramètres Financiers (`.env`) & Prompts SSOT (`.md`) :** Éditez votre matelas Livret A, vos prompts et consultez les logs systemd.
            """)

    adm_t1, adm_t2, adm_t3, adm_t4, adm_t5 = st.tabs([
        "🗂️ Mapping Poches",
        "🌍 Géographie",
        "⚙️ Paramètres (.env)",
        "📜 Prompts SSOT",
        "📜 Logs Systemd",
    ])

    with adm_t1:
        st.subheader("🗂️ Référentiel & Classification des Lignes Finary (Mapping SSOT)")
        df_class = pd.DataFrame(classifications)
        if not df_class.empty:
            edited_df = st.data_editor(
                df_class[["asset_key", "account", "name", "isin", "yahoo_ticker", "bucket"]],
                column_config={
                    "asset_key": st.column_config.TextColumn("Clé SSOT", disabled=True),
                    "account": st.column_config.TextColumn("Compte Finary", disabled=True),
                    "name": st.column_config.TextColumn("Libellé Titre", disabled=True),
                    "isin": st.column_config.TextColumn("Code ISIN"),
                    "yahoo_ticker": st.column_config.TextColumn("Ticker Yahoo (.PA / US)"),
                    "bucket": st.column_config.SelectboxColumn(
                        "Poche Stratégique",
                        options=["LT_SALARIAL", "MT_CORE_ETF", "CT_SPECULATIVE"],
                        required=True,
                    ),
                },
                hide_index=True,
                use_container_width=True,
                key="editor_equity_mapping",
            )

            if st.button("💾 Sauvegarder le Mapping des Poches & Tickers", type="primary"):
                rows_snapshot = edited_df.to_dict(orient="records")
                orig_map = {c["asset_key"]: c for c in classifications}
                for r in rows_snapshot:
                    o = orig_map.get(r["asset_key"], {})
                    if (
                        str(r["isin"] or "").strip() != str(o.get("isin") or "").strip()
                        or str(r["yahoo_ticker"] or "").strip() != str(o.get("yahoo_ticker") or "").strip()
                        or r["bucket"] != o.get("bucket")
                    ):
                        upsert_asset_classification(
                            asset_key=r["asset_key"],
                            name=r["name"],
                            account=r["account"],
                            isin=str(r["isin"] or "").strip(),
                            yahoo_ticker=str(r["yahoo_ticker"] or "").strip(),
                            bucket=r["bucket"],
                        )

                conn_sync = get_connection()
                closed_reclass = []
                try:
                    cur_sync = conn_sync.cursor()
                    for r in rows_snapshot:
                        ytkr_clean = str(r["yahoo_ticker"] or "").strip()
                        isin_clean = str(r["isin"] or "").strip()
                        if ytkr_clean:
                            cur_sync.execute(
                                "UPDATE speculative_equities SET yahoo_ticker = ? WHERE symbol = ? AND account = ? AND status = 'OPEN'",
                                (ytkr_clean, r["name"], r["account"]),
                            )
                        if r["bucket"] != "CT_SPECULATIVE":
                            if isin_clean:
                                cur_sync.execute(
                                    "SELECT id FROM speculative_equities WHERE status = 'OPEN' AND ((symbol = ? AND account = ?) OR (isin = ? AND account = ?))",
                                    (r["name"], r["account"], isin_clean, r["account"]),
                                )
                            else:
                                cur_sync.execute(
                                    "SELECT id FROM speculative_equities WHERE status = 'OPEN' AND symbol = ? AND account = ?",
                                    (r["name"], r["account"]),
                                )
                            for (tid_c,) in cur_sync.fetchall():
                                cur_sync.execute(
                                    "UPDATE speculative_equities SET status = 'RECLASSIFIED_CORE', step = 'CLOSED', closed_at = datetime('now') WHERE id = ?",
                                    (tid_c,),
                                )
                                closed_reclass.append(r["name"])
                    conn_sync.commit()
                finally:
                    conn_sync.close()
                get_cached_all_classifications.clear()
                get_cached_open_speculative_equities.clear()
                get_cached_equity_reconciliation.clear()
                reclass_note = f"\n• Clôturé(s) du suivi Play : {', '.join(closed_reclass)}" if closed_reclass else ""
                send_telegram_notify(f"🗂️ *MAPPING DES POCHES BOURSE MIS À JOUR VIA WEB*{reclass_note}")
                st.success("✅ Classification et tickers Yahoo mis à jour en base de données !")
                st.rerun()

    with adm_t2:
        st.subheader("🌍 Mapping Géographique Personnalisé (Surcharges Look-Through)")
        st.caption("Ajustez manuellement la répartition géographique d'un fonds (ex. PERCO / PEG / Mon Petit Placement) ou excluez un actif du calcul géographique (Or, Crypto ETP, Monétaire).")

        _geo_admin_map = get_cached_geo_allocations()
        _geo_line_opts = {
            f"{x['name']} ({x['account']}) — {x['value_eur']:,.0f} €": x
            for x in sorted(enriched_all_lines, key=lambda l: l["value_eur"], reverse=True)
        }
        if _geo_line_opts:
            _sel_geo_lbl = st.selectbox("Ligne à configurer", options=list(_geo_line_opts.keys()), key="sel_geo_admin_line")
            _sel_line = _geo_line_opts[_sel_geo_lbl]
            _cur_geo = resolve_asset_geo(_sel_line, custom_geo_map=_geo_admin_map)
            st.caption(f"Détection actuelle : **{_cur_geo['source']}**")

            _is_ng = st.checkbox(
                "🪙 Exclure cet actif du calcul géographique (Or, Crypto ETP, Cash, Matières premières…)",
                value=bool(_cur_geo.get("is_non_geo")),
                key=f"chk_ng_{_sel_line['asset_key']}",
            )
            _ng_reason = ""
            _new_weights = {}
            if _is_ng:
                _ng_reason = st.text_input(
                    "Motif d'exclusion",
                    value=_cur_geo.get("non_geo_reason") or "Hors périmètre géographique",
                    key=f"txt_ng_{_sel_line['asset_key']}",
                )
            else:
                _w_cols = st.columns(3)
                _cur_w = _cur_geo.get("weights") or {}
                for idx_r, reg in enumerate(GEO_REGIONS):
                    with _w_cols[idx_r % 3]:
                        _new_weights[reg["key"]] = st.number_input(
                            f"{reg['label']} (%)",
                            min_value=0.0,
                            max_value=100.0,
                            value=float(_cur_w.get(reg["key"], 0.0)),
                            step=1.0,
                            key=f"geo_w_{_sel_line['asset_key']}_{reg['key']}",
                        )
                _w_sum = sum(_new_weights.values())
                st.caption(f"Somme saisie : **{_w_sum:.1f} %** (normalisée automatiquement à 100 % lors du calcul).")

            gb1, gb2 = st.columns(2)
            with gb1:
                if st.button("💾 Enregistrer la répartition géographique", type="primary", use_container_width=True, key="btn_save_geo_ov"):
                    upsert_geo_allocation(
                        _sel_line["asset_key"],
                        is_non_geo=_is_ng,
                        non_geo_reason=_ng_reason,
                        weights={} if _is_ng else _new_weights,
                    )
                    get_cached_geo_allocations.clear()
                    st.success(f"✅ Répartition géographique enregistrée pour {_sel_line['name']} !")
                    st.rerun()
            with gb2:
                if _sel_line["asset_key"] in _geo_admin_map:
                    if st.button("🔄 Réinitialiser (retour détection auto)", use_container_width=True, key="btn_del_geo_ov"):
                        delete_geo_allocation(_sel_line["asset_key"])
                        get_cached_geo_allocations.clear()
                        st.success("🔄 Surcharge supprimée : retour à la détection automatique.")
                        st.rerun()

    with adm_t3:
        st.subheader("⚙️ Paramètres Financiers & Matelas de Sécurité (`.env`)")
        env_c1, env_c2, env_c3 = st.columns(3)
        new_buffer = env_c1.number_input("🛡️ Matelas Livret A Sanctuarisé (€)", value=float(os.getenv("EMERGENCY_FUND_BUFFER_EUR", "13500.0")), step=500.0)
        new_sal = env_c2.number_input("💼 Salaire Net Socle Mensuel (€)", value=float(os.getenv("SALARY_BASE_NET_MONTHLY_EUR", "5500.0")), step=100.0)
        new_bonus = env_c3.number_input("🎯 Prime Annuelle Nette (€)", value=float(os.getenv("ANNUAL_BONUS_NET_EUR", "8000.0")), step=500.0)

        if st.button("💾 Mettre à jour les paramètres dans .env"):
            if os.path.exists(_ENV_PATH):
                with open(_ENV_PATH, "r", encoding="utf-8") as f:
                    env_lines = f.readlines()
                updates = {
                    "EMERGENCY_FUND_BUFFER_EUR": f"{new_buffer:.2f}",
                    "SALARY_BASE_NET_MONTHLY_EUR": f"{new_sal:.2f}",
                    "ANNUAL_BONUS_NET_EUR": f"{new_bonus:.2f}",
                }
                new_env_lines = []
                seen_keys = set()
                for line in env_lines:
                    k = line.split("=")[0].strip() if "=" in line else ""
                    if k in updates:
                        new_env_lines.append(f"{k}={updates[k]}\n")
                        seen_keys.add(k)
                    else:
                        new_env_lines.append(line)
                for k, v in updates.items():
                    if k not in seen_keys:
                        new_env_lines.append(f"{k}={v}\n")
                with open(_ENV_PATH, "w", encoding="utf-8") as f:
                    f.writelines(new_env_lines)
                st.cache_data.clear()
                send_telegram_notify(f"⚙️ *PARAMÈTRES PATRIMONIAUX MIS À JOUR*\n• Buffer Livret A : **{new_buffer:,.0f} €**")
                st.success("✅ Paramètres enregistrés dans `.env` !")
                st.rerun()

    with adm_t4:
        st.subheader("📜 Administration des Prompts System SSOT (`.md`)")
        if PROMPT_LOADER_AVAILABLE:
            all_p = sorted(list(set(list_available_prompts() + ["equity_advisor_speculative", "equity_risk_manager", "equity_macro_arbitrage", "equity_auto_tpsl", "wealth_advisory"])))
            sel_p = st.selectbox("Fichier Prompt à éditer", options=all_p, format_func=lambda x: f"prompts/{x}.md", key="sel_eq_prompt_admin")
            raw_p_txt = get_raw_prompt(sel_p)
            edited_p_txt = st.text_area(f"Contenu — prompts/{sel_p}.md", value=raw_p_txt, height=280, key=f"ta_eq_{sel_p}")
            pc1, pc2 = st.columns(2)
            if pc1.button("💾 Enregistrer le Prompt", type="primary", key=f"sv_eq_{sel_p}"):
                if save_system_prompt(sel_p, edited_p_txt):
                    st.cache_data.clear()
                    send_telegram_notify(f"📜 *PROMPT SSOT BOURSE MODIFIÉ*\n• `prompts/{sel_p}.md` sauvegardé (backup `.bak` créé).")
                    st.success(f"✅ Prompt `prompts/{sel_p}.md` sauvegardé (backup `.bak` créé) !")
                    st.rerun()
            if pc2.button("🔄 Restaurer Backup (.bak)", key=f"rs_eq_{sel_p}"):
                if restore_backup_prompt(sel_p):
                    st.cache_data.clear()
                    send_telegram_notify(f"🔄 *PROMPT SSOT BOURSE RESTAURÉ*\n• `prompts/{sel_p}.md` restauré depuis `.bak`.")
                    st.success(f"✅ Prompt `prompts/{sel_p}.md` restauré !")
                    st.rerun()

    with adm_t5:
        st.subheader("📜 Journaux Système en Direct (Systemd Logs)")
        log_srv = st.selectbox("Service à inspecter", ["equity-streamlit.service", "equity-cloudflare.service", "finary-bot.service"])
        if st.button("🔄 Rafraîchir les logs", key="btn_eq_logs"):
            st.rerun()
        try:
            res_log = subprocess.run(f"journalctl -u {log_srv} -n 25 --no-pager", shell=True, capture_output=True, text=True, timeout=3)
            out_log = res_log.stdout if res_log.returncode == 0 and res_log.stdout.strip() else f"Astuce SSH : sudo journalctl -u {log_srv} -n 25"
        except Exception as e:
            out_log = str(e)
        st.text_area(f"Logs pour {log_srv}", out_log, height=220)