# AGENTS.md — Synthese_Finary

Avant toute modification, consulter `ARCHITECTURE.md` (cartographie technique) et `prompts/project_rules.md` (doctrine crypto SSOT).

## Environnement & Déploiement
- Dépôt : `zoltan808080/Synthese_Finary` (`main`)
- Prod : VM GCP `e2-micro` (`finary-digest-server`), Python `./venv/bin/python3`
- Services systemd à redémarrer selon les fichiers touchés :
  - `dashboard.py`, `rsi_engine.py`, `market_discovery_engine.py` -> `streamlit.service`
  - `equity_dashboard.py`, `equity_market_engine.py`, `equity_monitor.py` -> `equity-streamlit.service`

## Invariants Techniques (ne pas casser)
1. **FX Actions/ETF** : les PRU et seuils TP/SL Finary sont en **EUR** ; toute cotation USD/GBP/GBp/CHF doit être convertie en EUR.
2. **RSI Crypto** : utiliser uniquement le **RSI de Wilder** (`ewm(alpha=1/14)`) avec **`limit=100`** dans `rsi_engine.py` et `market_discovery_engine.py`.
3. **Gemini API** : priorité `gemini-helium` puis `gemini-4-hydrogen`. Utiliser `thinking_level` via `_budget_to_thinking_level()` (`1024 -> LOW`) pour **helium ET hydrogen** (jamais `thinking_budget` en brut).
4. **Doctrine Crypto (`v4.3.1`)** : seuil unique `>= 4.2/5 ⭐`, distinction *Momentum* vs *Dip Buyer*, et calcul du budget déployable réel `min(marge_10%, liquidités - réserve_cash_dynamique)`.
5. **Sécurité Git** : ne jamais commiter `.env`, `jwt.json`, `localCookiesMozilla.txt`, `*.db`, `*.log`, `*.bak`.

## Vérifications avant commit
- Lancer `python -m py_compile` sur chaque fichier `.py` modifié.
- Indiquer explicitement quel service systemd redémarrer sur la VM.