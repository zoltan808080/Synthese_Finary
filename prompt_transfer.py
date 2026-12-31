#!/usr/bin/env python3
"""
Module partagé de transfert 1-Clic des prompts IA (prompt_transfer.py v1.0.0).
Permet de transférer un prompt généré dans dashboard.py ou equity_dashboard.py
sans copier-coller manuel vers :
1. Telegram en pièce jointe .txt (import direct dans l'app Gemini mobile)
2. Gmail via SMTP existant (pièce jointe .txt + corps texte)
3. Google Drive (fichier fixe Dernier_Prompt_Crypto.txt / Dernier_Prompt_Actions.txt pour + -> Drive dans Gemini)
4. Mode Gem compact (supprime les règles statiques déjà enregistrées dans un Gem Gemini)
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import smtplib
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email import encoders
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent

# Marqueurs délimitant le début des données live (après les règles statiques SSOT)
_LIVE_DATA_MARKERS = [
    "VENTILATION GLOBALE DU PORTEFEUILLE",
    "DONNÉES PATRIMONIALES & MACRO EN TEMPS RÉEL",
    "DONNÉES CHIFFRÉES TEMPS RÉEL",
    "AUDIT DE SÉCURITÉ & RISQUE EN TEMPS RÉEL",
    "SITUATION DES POSITIONS",
]


def _resolve_active_role_label(prompt_title: str, is_crypto: bool) -> str:
    """Identifie de façon déterministe le RÔLE exact à activer dans Doctrine_*_SSOT.txt."""
    t = (prompt_title or "").lower()
    if is_crypto:
        if any(k in t for k in ("sl", "stop-loss", "protection", "risque", "sécurité")):
            return "SOCLE DOCTRINAL IMMUABLE (project_rules.md) + RÔLE 3 : AUDIT RISK MANAGEMENT & SL (risk_manager.md)"
        if any(k in t for k in ("macro", "core", "rééquilibrage", "arbitrage")):
            return "SOCLE DOCTRINAL IMMUABLE (project_rules.md) + RÔLE 2 : ARBITRAGE MACRO & CORE (macro_arbitrage.md)"
        return "SOCLE DOCTRINAL IMMUABLE (project_rules.md) + RÔLE 1 : SPÉCULATIF SWING 1–30J (advisor_speculative.md)"
    else:
        if any(k in t for k in ("sl", "stop-loss", "protection", "tax-loss", "risque")):
            return "RÔLE 3 : AUDIT RISQUE SL & TAX-LOSS CTO (equity_risk_manager.md)"
        if any(k in t for k in ("macro", "mt/lt", "fléchage", "arbitrage")):
            return "RÔLE 2 : ALLOCATION MACRO & CŒUR MT/LT (equity_macro_arbitrage.md)"
        return "RÔLE 1 : POCHE SPÉCULATIVE ACTIONS CHOCS (equity_advisor_speculative.md)"


def strip_static_rules_for_gem(
    full_prompt: str,
    skill_name: str = "",
    doctrine_file: str = "",
    active_role_label: str = "",
) -> str:
    """
    Extrait uniquement la partie données live + consigne finale pour une Compétence Gemini
    qui dispose déjà des règles statiques dans Google Drive (`Doctrine_*_SSOT.txt`),
    en précisant explicitement en en-tête le RÔLE exact à activer.
    """
    if not full_prompt:
        return ""
    best_idx = None
    for marker in _LIVE_DATA_MARKERS:
        idx = full_prompt.find(marker)
        if idx != -1 and (best_idx is None or idx < best_idx):
            best_idx = idx
    if best_idx is not None and best_idx > 200:
        skill_hint = (
            f"Utilise la compétence `{skill_name}` (référentiel `{doctrine_file}`)."
            if skill_name else "Applique la doctrine SSOT configurée dans la compétence."
        )
        role_directive = (
            f"\n🎯 **RÔLE ACTIF IMPÉRATIF :** Applique **EXCLUSIVEMENT** la section **`{active_role_label}`** "
            f"de `{doctrine_file}` (ignore les deux autres rôles pour cette réponse)."
            if active_role_label else ""
        )
        header = (
            f"# ⚡ DONNÉES LIVE DU {datetime.datetime.now().strftime('%d/%m/%Y %H:%M')}\n"
            f"{skill_hint}{role_directive}\n\n"
        )
        return header + full_prompt[best_idx:].lstrip()
    return full_prompt


def send_prompt_telegram_file(
    prompt_text: str,
    filename: str,
    caption: str = "",
) -> tuple[bool, str]:
    """Envoie le prompt en pièce jointe .txt sur Telegram (0 copier-coller sur mobile)."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_ALLOWED_USER_ID", "").strip()
    if not token or not chat_id:
        return False, "TELEGRAM_BOT_TOKEN ou TELEGRAM_ALLOWED_USER_ID manquant dans `.env`."

    url = f"https://api.telegram.org/bot{token}/sendDocument"
    try:
        files = {
            "document": (filename, prompt_text.encode("utf-8"), "text/plain; charset=utf-8")
        }
        data = {
            "chat_id": chat_id,
            "caption": (caption or f"📋 Prompt prêt : {filename}")[:1024],
        }
        res = requests.post(url, data=data, files=files, timeout=15)
        if res.status_code == 200 and res.json().get("ok"):
            return True, f"Envoyé sur Telegram (`{filename}`)."
        return False, f"Erreur Telegram HTTP {res.status_code} : {res.text[:200]}"
    except Exception as e:
        return False, f"Erreur réseau Telegram : {e}"


def send_prompt_email(
    prompt_text: str,
    subject: str,
    filename: str,
) -> tuple[bool, str]:
    """Envoie le prompt par email SMTP (pièce jointe .txt + corps texte)."""
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_email = os.getenv("SMTP_EMAIL", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "").strip()
    recipient = os.getenv("RECIPIENT_EMAIL", smtp_email).strip()

    if not smtp_email or not smtp_password:
        return False, "Identifiants SMTP (`SMTP_EMAIL` / `SMTP_PASSWORD`) manquants dans `.env`."

    msg = MIMEMultipart()
    msg["From"] = smtp_email
    msg["To"] = recipient
    msg["Subject"] = subject

    intro = (
        "Votre prompt est prêt en pièce jointe (.txt — importable directement dans l'application Gemini mobile) "
        "ainsi que ci-dessous en texte brut :\n\n"
        + "=" * 60
        + "\n\n"
        + prompt_text
    )
    msg.attach(MIMEText(intro, "plain", "utf-8"))

    part = MIMEBase("text", "plain", charset="utf-8")
    part.set_payload(prompt_text.encode("utf-8"))
    encoders.encode_base64(part)
    part.add_header("Content-Disposition", f'attachment; filename="{filename}"')
    msg.attach(part)

    try:
        with smtplib.SMTP(smtp_server, smtp_port, timeout=15) as server:
            server.starttls()
            server.login(smtp_email, smtp_password)
            server.send_message(msg)
        return True, f"Email envoyé à `{recipient}` (pièce jointe `{filename}`)."
    except Exception as e:
        return False, f"Erreur SMTP : {e}"


def _get_gdrive_access_token(sa_path: Path) -> str:
    """Obtient un access token OAuth2 Google Drive via google-auth (déjà installé avec google-genai)."""
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request

    scopes = ["https://www.googleapis.com/auth/drive.file", "https://www.googleapis.com/auth/drive"]
    creds = service_account.Credentials.from_service_account_file(str(sa_path), scopes=scopes)
    creds.refresh(Request())
    return creds.token


def upload_prompt_to_gdrive(
    prompt_text: str,
    fixed_filename: str,
) -> tuple[bool, str]:
    """
    Dépose ou met à jour `fixed_filename` dans le dossier Google Drive `GDRIVE_FOLDER_ID`.
    Permet ensuite d'utiliser '+ -> Google Drive' ou '@Google Drive' directement dans Gemini.
    """
    folder_id = os.getenv("GDRIVE_FOLDER_ID", "").strip()
    sa_rel = os.getenv("GDRIVE_SERVICE_ACCOUNT_JSON", "config/gdrive_service_account.json").strip()
    sa_path = Path(sa_rel) if os.path.isabs(sa_rel) else (BASE_DIR / sa_rel)

    if not folder_id:
        return False, "Variable `GDRIVE_FOLDER_ID` non configurée dans `.env`."
    if not sa_path.exists():
        return False, f"Fichier Service Account introuvable (`{sa_rel}`)."

    try:
        token = _get_gdrive_access_token(sa_path)
    except Exception as e:
        return False, f"Erreur auth Google Drive (`google-auth`) : {e}"

    headers = {"Authorization": f"Bearer {token}"}
    try:
        # 1. Vérifier si le fichier fixe existe déjà dans le dossier
        q = f"name = '{fixed_filename}' and '{folder_id}' in parents and trashed = false"
        r_search = requests.get(
            "https://www.googleapis.com/drive/v3/files",
            headers=headers,
            params={"q": q, "fields": "files(id, name)", "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"},
            timeout=10,
        )
        existing_id = None
        if r_search.status_code == 200:
            files_list = r_search.json().get("files", [])
            if files_list:
                existing_id = files_list[0]["id"]

        payload_bytes = prompt_text.encode("utf-8")

        if existing_id:
            # Mise à jour en place (même fichier, même nom pour Gemini)
            r_up = requests.patch(
                f"https://www.googleapis.com/upload/drive/v3/files/{existing_id}?uploadType=media&supportsAllDrives=true",
                headers={**headers, "Content-Type": "text/plain; charset=utf-8"},
                data=payload_bytes,
                timeout=15,
            )
            if r_up.status_code in (200, 201):
                return True, f"Mis à jour dans Google Drive (`{fixed_filename}`)."
            return False, f"Erreur MAJ Google Drive HTTP {r_up.status_code} : {r_up.text[:200]}"
        else:
            # Création multipart dans le dossier cible
            metadata = json.dumps({"name": fixed_filename, "parents": [folder_id]})
            boundary = "agy_prompt_boundary_9f8e7d"
            body = (
                f"--{boundary}\r\n"
                "Content-Type: application/json; charset=UTF-8\r\n\r\n"
                f"{metadata}\r\n"
                f"--{boundary}\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n\r\n"
            ).encode("utf-8") + payload_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

            r_cr = requests.post(
                "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&supportsAllDrives=true",
                headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
                data=body,
                timeout=15,
            )
            if r_cr.status_code in (200, 201):
                return True, f"Créé dans Google Drive (`{fixed_filename}`)."
            return False, f"Erreur création Google Drive HTTP {r_cr.status_code} : {r_cr.text[:200]}"
    except Exception as e:
        return False, f"Erreur réseau Google Drive : {e}"


def render_prompt_transfer_panel(
    st_mod,
    prompt_title: str,
    full_prompt: str,
    cockpit_kind: str,
    session_body_key: str,
    key_prefix: str,
):
    """
    Affiche le panneau complet de prévisualisation et transfert 1-Clic dans Streamlit :
    - Case à cocher Mode Gem (données live uniquement)
    - Boutons : Telegram (.txt) | Gmail (1-clic) | Google Drive | Télécharger (.txt) | Ouvrir Gemini | Fermer
    """
    ts_tag = datetime.datetime.now().strftime("%d-%m_%Hh%M")
    safe_slug = re.sub(r"[^a-zA-Z0-9]+", "_", cockpit_kind).strip("_")
    dated_filename = f"Prompt_{safe_slug}_{ts_tag}.txt"
    drive_fixed_name = f"Dernier_Prompt_{safe_slug}.txt"

    is_crypto = "crypto" in cockpit_kind.lower()
    skill_name = "stratege-crypto-ssot" if is_crypto else "stratege-actions-ssot"
    doctrine_file = "Doctrine_Crypto_SSOT.txt" if is_crypto else "Doctrine_Actions_SSOT.txt"
    active_role_label = _resolve_active_role_label(prompt_title, is_crypto)

    gem_mode = st_mod.checkbox(
        f"⚡ Mode Compétence Gemini (`{skill_name}` — données live uniquement, sans ré-injecter les règles statiques)",
        value=True,
        key=f"{key_prefix}_gem_mode",
    )
    active_prompt = (
        strip_static_rules_for_gem(
            full_prompt,
            skill_name=skill_name,
            doctrine_file=doctrine_file,
            active_role_label=active_role_label,
        )
        if gem_mode else full_prompt
    )
    est_tok = int(len(active_prompt) / 3.8)
    full_tok = int(len(full_prompt) / 3.8)
    saved_note = f" (gain : -{full_tok - est_tok:,} tokens)" if gem_mode and est_tok < full_tok else ""

    st_mod.info(
        f"📋 **Prompt prêt pour Gemini (0 $ API) : {prompt_title}** — "
        f"`{len(active_prompt):,} car.` (~{est_tok:,} tokens){saved_note}"
    )

    gdrive_ready = bool(os.getenv("GDRIVE_FOLDER_ID", "").strip())
    gemini_url_env = "GEMINI_CRYPTO_CHAT_URL" if "crypto" in cockpit_kind.lower() else "GEMINI_EQUITY_CHAT_URL"
    gemini_url = os.getenv(gemini_url_env, "https://gemini.google.com/app").strip() or "https://gemini.google.com/app"

    b1, b2, b3, b4, b5 = st_mod.columns([1.1, 1.0, 1.1, 1.0, 1.0])

    with b1:
        if st_mod.button("📲 Telegram (.txt)", use_container_width=True, type="primary", key=f"{key_prefix}_tg"):
            caption = f"📋 {prompt_title} ({skill_name if gem_mode else 'Complet'}) — Importer ce .txt dans Gemini mobile."
            ok, msg = send_prompt_telegram_file(active_prompt, dated_filename, caption=caption)
            if ok:
                st_mod.success(f"✅ {msg}")
            else:
                st_mod.error(f"❌ {msg}")

    with b2:
        if st_mod.button("📧 Gmail (1-clic)", use_container_width=True, key=f"{key_prefix}_mail"):
            subj = f"📋 Prompt Gemini ({safe_slug}) — {prompt_title} [{ts_tag}]"
            ok, msg = send_prompt_email(active_prompt, subj, dated_filename)
            if ok:
                st_mod.success(f"✅ {msg}")
            else:
                st_mod.error(f"❌ {msg}")

    with b3:
        if st_mod.button("☁️ Google Drive", use_container_width=True, disabled=not gdrive_ready, key=f"{key_prefix}_gd"):
            ok, msg = upload_prompt_to_gdrive(active_prompt, drive_fixed_name)
            if ok:
                st_mod.success(f"✅ {msg}")
            else:
                st_mod.error(f"❌ {msg}")

    with b4:
        st_mod.download_button(
            "💾 Télécharger",
            data=active_prompt,
            file_name=dated_filename,
            mime="text/plain",
            use_container_width=True,
            key=f"{key_prefix}_dl",
        )

    with b5:
        if hasattr(st_mod, "link_button"):
            st_mod.link_button("✨ Ouvrir Gemini", gemini_url, use_container_width=True)
        else:
            st_mod.markdown(f"[✨ Ouvrir Gemini]({gemini_url})")

    if not gdrive_ready:
        st_mod.caption(
            f"💡 *Option Google Drive inactive : ajoutez `GDRIVE_FOLDER_ID` dans `.env` + `config/gdrive_service_account.json` "
            f"pour pousser `{drive_fixed_name}` en 1 clic dans votre Drive (utilisable via `+ ➔ Google Drive` dans Gemini).*"
        )

    if st_mod.button("❌ Fermer l'aperçu du prompt", key=f"{key_prefix}_close"):
        del st_mod.session_state[session_body_key]
        st_mod.rerun()

    st_mod.code(active_prompt, language="markdown")
