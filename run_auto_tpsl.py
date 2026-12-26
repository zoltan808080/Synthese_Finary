#!/usr/bin/env python3
import sys
import os

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from auto_tpsl_engine import run_auto_tpsl_cycle

if __name__ == "__main__":
    print("🚀 Lancement du cycle d'ajustement automatique TP/SL (Funding 8h)...")
    res = run_auto_tpsl_cycle(manual_trigger=False)
    print(f"Fin du cycle. Positions modifiées : {res['updated_count']}")
    for l in res["logs"]:
        print(f" - {l}")
