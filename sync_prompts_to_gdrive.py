#!/usr/bin/env python3
"""
Synchronise automatiquement les fichiers de doctrine SSOT (prompts/*.md)
vers Google Drive en mettant à jour EN PLACE (même file_id) :
- Doctrine_Crypto_SSOT.txt  (lié à la compétence Gemini `stratege-crypto-ssot`)
- Doctrine_Actions_SSOT.txt (lié à la compétence Gemini `stratege-actions-ssot`)

Usage :
  ./venv/bin/python3 sync_prompts_to_gdrive.py
  ./venv/bin/python3 sync_prompts_to_gdrive.py --soft-fail   # pour deploy.sh (ne bloque pas le déploiement si Drive indispo)
"""

import argparse
import datetime
import sys
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = BASE_DIR / "prompts"

load_dotenv(BASE_DIR / ".env")

from prompt_transfer import upload_prompt_to_gdrive

BUNDLES = [
    {
        "drive_filename": "Doctrine_Crypto_SSOT.txt",
        "skill_name": "stratege-crypto-ssot",
        "title": "DOCTRINE & PROMPTS SSOT — COCKPIT CRYPTO (SYNCHRONISÉ AUTOMATIQUEMENT)",
        "files": [
            ("SOCLE DOCTRINAL IMMUABLE (project_rules.md)", "project_rules.md"),
            ("RÔLE 1 : SPÉCULATIF SWING 1–30J (advisor_speculative.md)", "advisor_speculative.md"),
            ("RÔLE 2 : ARBITRAGE MACRO & CORE (macro_arbitrage.md)", "macro_arbitrage.md"),
            ("RÔLE 3 : AUDIT RISK MANAGEMENT & SL (risk_manager.md)", "risk_manager.md"),
        ],
    },
    {
        "drive_filename": "Doctrine_Actions_SSOT.txt",
        "skill_name": "stratege-actions-ssot",
        "title": "DOCTRINE & PROMPTS SSOT — COCKPIT ACTIONS, ETF & PATRIMOINE (SYNCHRONISÉ AUTOMATIQUEMENT)",
        "files": [
            ("RÔLE 1 : POCHE SPÉCULATIVE ACTIONS CHOCS (equity_advisor_speculative.md)", "equity_advisor_speculative.md"),
            ("RÔLE 2 : ALLOCATION MACRO & CŒUR MT/LT (equity_macro_arbitrage.md)", "equity_macro_arbitrage.md"),
            ("RÔLE 3 : AUDIT RISQUE SL & TAX-LOSS CTO (equity_risk_manager.md)", "equity_risk_manager.md"),
        ],
    },
]


def build_bundle_content(bundle: dict) -> str:
    now_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
    sections = [
        f"# {bundle['title']}\n"
        f"- Compétence Gemini associée : `{bundle['skill_name']}`\n"
        f"- Dernière synchronisation Git ➔ VM ➔ Google Drive : {now_str}\n"
        f"- Consigne : Lorsque l'utilisateur transmet des données live (texte ou fichier `.txt`), "
        f"identifie le rôle demandé et applique strictement les règles, seuils et formats ci-dessous."
    ]
    for label, fname in bundle["files"]:
        fpath = PROMPTS_DIR / fname
        if fpath.exists():
            txt = fpath.read_text(encoding="utf-8").strip()
            sections.append(f"\n{'=' * 72}\n## {label}\n{'=' * 72}\n\n{txt}")
        else:
            sections.append(f"\n## {label}\n⚠️ Fichier introuvable : {fname}")
    return "\n\n".join(sections) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Synchronise prompts/*.md vers Google Drive pour les Compétences Gemini.")
    parser.add_argument("--soft-fail", action="store_true", help="Retourne exit code 0 même en cas d'erreur Drive (utile dans deploy.sh).")
    args = parser.parse_args()

    all_ok = True
    for bundle in BUNDLES:
        content = build_bundle_content(bundle)
        ok, msg = upload_prompt_to_gdrive(content, bundle["drive_filename"])
        if ok:
            print(f"✅ [{bundle['skill_name']}] {msg} ({len(content):,} car.)")
        else:
            all_ok = False
            print(f"⚠️ [{bundle['skill_name']}] Échec synchro Drive : {msg}")

    if not all_ok and not args.soft_fail:
        sys.exit(1)


if __name__ == "__main__":
    main()
