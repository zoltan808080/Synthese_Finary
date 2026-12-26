# 📐 Dossier d'Architecture Technique — Synthese_Finary (Crypto & Actions/ETF)

**Version du système :** `v4.3.1` (Risk-Parity Swing 1–30j, Découverte Dynamique, Boussole Macro, Module Actions/ETF Multi-Devises & Workflow Antigravity/GitHub)  
**Dernière mise à jour :** 26 décembre 2026  
**Dépôt Git :** `origin/main` (`zoltan808080/Synthese_Finary`)  
**Production :** VM Linux Debian `e2-micro` (`finary-digest-server`, GCP `us-central1-a`)  
**Développement :** Local Windows (Antigravity) ➔ GitHub (`main`) ➔ Déploiement VM (`deploy.sh`)

---

## 1. Vue d'ensemble & Philosophie Système

**Synthese_Finary** est une infrastructure autonome de suivi patrimonial (~25 k€), de réconciliation temps réel, d'analyse quantitative multi-actifs (Crypto + Actions/ETF) et d'aide à la décision assistée par IA (Gemini).

### Principes Fondamentaux (v4.3.1)
* **Isolation des 4 Poches Crypto :** Majeures (`55 %`), CORE (`22 %`), Spéculatif Swing 1–30j (`10 %` cible / `12 %` plafond strict), Cash & Stablecoins (`13 %` nominal, dynamique `8–20 %` selon Fear & Greed).
* **Budget Réellement Déployable :** Toute ouverture spéculative respecte strictement `min(marge_avant_cible_10%, liquidités_totales - réserve_cash_dynamique)` afin de ne jamais entamer le matelas de sécurité.
* **Risk-Parity & Confluence (`>= 4.2/5 ⭐`) :** Stop-Loss calibré entre `-14 %` et `-17 %`, allocation `150–180 €` pour une perte maximale stricte de **`25 €` par trade**. Seuls les setups `>= 4.2/5 ⭐` (max 2 tickets/cycle) génèrent un ticket d'ordre.
* **Moteur de Découverte Dynamique :** Scanner spot temps réel OKX/Kraken (`>= 4 M$` vol. 24h) distinguant profils **Momentum** (`Alpha 24h >= +1.5 %`) et **Dip Buyer** (`Alpha 7j >= -8.0 %`, tolérance `Alpha 24h >= -1.5 %`), avec exclusions automatiques (Majeures, CORE, xStocks, commodités, CEX tokens).
* **Boussole de Flux Macro (*Market Compass*) :** Lecture croisée `BTC.D × ΔBTC_24h` en 4 régimes (`RISK_OFF_BLEED`, `BTC_LED_MARKET`, `BALANCED_ROTATION`, `ALT_EXPANSION`).
* **Suivi Actions / ETF Multi-Devises :** Monitoring des positions PEA/CTO Finary avec conversion systématique des cotations étrangères (`USD`, `GBP`, `GBp`, `CHF`) en **EUR** pour garantir la cohérence avec les PRU et seuils TP/SL.
* **Gouvernance & Garde-fous :** Cap intra-CORE `35 %` max (alerte `30 %`), Sentinelle Actifs Zombies hebdomadaire (`Alpha <= -15 %`), Trailing Stop-Loss High-Water Mark et gouvernance CORE 1-Click en SQLite.

---

## 2. Cartographie des Fichiers & Composants

### A. Moteur Crypto & Cockpit Moonbag
| Fichier | Rôle & Responsabilité |
| :--- | :--- |
| **`market_discovery_engine.py`** | Scanner spot multi-threadé OKX/Kraken, filtrage anti-doublon BDD, RSI Wilder (`limit=100`), ATR 14j, Funding 8h, Alpha 24h/7j et calcul du plan Risk-Parity. |
| **`dashboard.py`** | Interface Web Streamlit Crypto (`streamlit.service`) : allocations, Boussole Macro, vivier dynamique, jauges intra-CORE 35 %, Sentinelle Zombies, génération de prompts et gestion modèles Gemini. |
| **`crypto_speculative_advisor.py`** | Rapport spéculatif quotidien (19h) : Confluence IA (`>= 4.2/5 ⭐`), tickets d'ordres monospace et envoi Telegram. |
| **`macro_market_engine.py`** | SSOT Macro : `BTC.D`, `TOTAL3`, Stablecoins globales, Fear & Greed, Circuit Breaker BTC (`-5.0 %`) et note du Pilier Macro. |
| **`rsi_engine.py`** | Calcul RSI Multi-TF (`15m`, `1h`, `4h`, `1d`) unifié sur **Wilder (`ewm(alpha=1/14)`)** avec `limit=100` bougies OKX. |
| **`funding_oi_engine.py`** | Microstructure dérivés : Funding Rates 8h et Open Interest (OKX/Kraken). |
| **`crypto_monitor.py`** | Sentinelle 24/7 (Cron `/15 min`) : surveillance TP1/TP2/SL, Alpha vs BTC, Time-Stop et vigie intra-CORE 35 %. |
| **`auto_tpsl_engine.py`** & **`run_auto_tpsl.py`** | Recalibrage automatique IA des Stop-Loss / Trailing toutes les 8h pour les lignes `auto_tp_sl = 1`. |
| **`zombie_sentinel.py`** | Sentinelle hebdomadaire (dim. 20h) : détection d'attrition d'Alpha 30j (`<= -15 %`) avec garde-fous (`< 21j`, immunité CORE, veto `RSI 1D <= 30`). |
| **`reconciliation_engine.py`** | Rapprochement BDD SQLite vs Exchanges (Kraken/OKX) : détection `GHOST_POSITION`, `VOLUME_MISMATCH`, `MANUAL_TRADE_DETECTED`. |
| **`exchange_connectors.py`** | Connecteurs directs API (Kraken Spot + Staking, OKX V5, Exodus). |
| **`db_manager.py`** | Couche CRUD SQLite (`crypto_trading.db`) : Moonbags, FIFO, HWM, métadonnées CORE et suivi zombies. |

### B. Moteur Actions & ETF
| Fichier | Rôle & Responsabilité |
| :--- | :--- |
| **`equity_market_engine.py`** (`v2.2.0`) | Récupération des métriques Actions/ETF (Yahoo Finance) avec **conversion FX systématique vers EUR** (`EURUSD=X`, `EURGBP=X`, `EURCHF=X`, gestion `GBp/100`). |
| **`equity_monitor.py`** | Surveillance des positions Actions/ETF, déclenchement des alertes TP/SL en EUR et gestion d'état anti-spam (`equity_alerts_state.json`). |
| **`equity_dashboard.py`** | Interface Web Streamlit Actions/ETF (`equity-streamlit.service`). |

### C. Orchestration, IA, Prompts & Infrastructure
| Fichier / Dossier | Rôle & Responsabilité |
| :--- | :--- |
| **`daily_digest_engine.py`** | Moteur de synthèse matinale globale (Crypto + Actions/ETF 4 poches) et envoi des digests quotidiens. |
| **`gemini_manager.py`** & **`gemini_resilient.py`** | Connecteurs Gemini centralisés avec fallback multi-modèles et mapping `thinking_level` (`_budget_to_thinking_level`). |
| **`prompts/`** & **`prompt_loader.py`** | Templates SSOT Markdown (`project_rules.md`, `advisor_speculative.md`, `auto_tpsl.md`, `risk_manager.md`, `flash_advice.md`, `macro_arbitrage.md`). |
| **`telegram_finary_bot.py`** | Bot Telegram interactif (`/status`, `/positions`, `/pnl`, `/funding`, `/rsi`, `/audit`) et callbacks 1-Click. |
| **`send_cloudflare_url.py`** | Notification automatique de l'URL de tunnel Cloudflare au redémarrage. |
| **`AGENTS.md`** & **`deploy.sh`** | Contexte permanent pour Antigravity et script de déploiement automatisé sur la VM. |

---

## 3. Invariants Techniques Critiques

1. **Conversion FX Actions/ETF (`equity_market_engine.py`) :** Tous les PRU et seuils TP/SL Finary sont stockés en **EUR**. Ne jamais comparer un prix brut USD/GBP/CHF à un seuil EUR.
2. **Unification RSI Crypto (`rsi_engine.py` & `market_discovery_engine.py`) :** Utiliser exclusivement le **RSI de Wilder** (`ewm(alpha=1/14, adjust=False)`) sur **`limit=100`** bougies pour garantir la convergence entre le screener et la matrice multi-TF.
3. **Configuration Gemini (`gemini_manager.py` & `daily_digest_engine.py`) :**
   * Ordre prioritaire : `gemini-helium` (1er), `gemini-4-hydrogen` (2e), puis fallbacks Flash.
   * Appliquer `thinking_config: {"thinking_level": _budget_to_thinking_level(budget)}` (`1024 -> LOW`) aux modèles **`helium` ET `hydrogen`** (ne jamais transmettre `thinking_budget` en brut).
4. **Hygiène Git (`.gitignore`) :** Ne jamais versionner `.env`, `jwt.json`, `localCookiesMozilla.txt`, `*.db`, `*.sqlite`, `*.log`, `*.bak`, `portfolio_history.json`, `equity_alerts_state.json`, ni `cloudflare`.

---

## 4. Déploiement & Maintenance VM

### Services Systemd
* **`streamlit.service`** : Dashboard Crypto (`dashboard.py`) — à redémarrer après toute modif sur `dashboard.py`, `rsi_engine.py` ou `market_discovery_engine.py`.
* **`equity-streamlit.service`** : Dashboard Actions/ETF (`equity_dashboard.py`) — à redémarrer après toute modif sur `equity_*.py` ou `gemini_manager.py`.

### Tâches Cron Principales
```bash
# Sentinelle crypto 24/7 et vigie intra-CORE 35 %
*/15 * * * * cd /home/gregoire_senant/Synthese_finary && nice -n 19 ./venv/bin/python3 crypto_monitor.py >> crypto_monitor.log 2>&1

# Recalibrage IA des Stop-Loss et Trailing (clôtures Funding 8h)
0 */8 * * * cd /home/gregoire_senant/Synthese_finary && nice -n 19 ./venv/bin/python3 auto_tpsl_engine.py >> auto_tpsl.log 2>&1

# Briefing spéculatif quotidien (19h)
0 19 * * * cd /home/gregoire_senant/Synthese_finary && nice -n 19 ./venv/bin/python3 crypto_speculative_advisor.py >> cron_crypto.log 2>&1

# Sentinelle hebdomadaire Actifs Zombies (Dimanche 20h)
0 20 * * 0 cd /home/gregoire_senant/Synthese_finary && nice -n 19 ./venv/bin/python3 zombie_sentinel.py >> zombie_sentinel.log 2>&1
```

### Validation & Déploiement Rapide
```bash
# Déploiement complet depuis GitHub (pull + py_compile + restart services)
~/Synthese_finary/deploy.sh

# Vérification manuelle des services
sudo systemctl status streamlit.service equity-streamlit.service --no-pager
```