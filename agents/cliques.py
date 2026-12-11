"""AGENTE 12 — Robô dos cliques (sem IA, grátis).

Lê no painel do app quantas vezes cada produto foi clicado de verdade nos últimos 30 dias (os cliques de robôs já
ficam de fora no app) e grava em data/cliques.json. O Caçador soma um bônus na pontuação de quem é clicado, então
esses produtos sobem na home, nos nichos, no Telegram e no app do ChatGPT; quem não é clicado não ganha nada.

Segredo: PAINEL_SENHA.  Uso: python agents/cliques.py
"""
import hashlib
import math
import os

import requests

from comum import DADOS, config, ler_json, salvar_json

CLIQUES = DADOS / "cliques.json"


def bonus(cliques):
    """0 clique → 0 · 1 → 2,4 · 3 → 4,8 · 10 → 8,3 · 30+ → 12 (teto, para não esmagar nota e vendas)."""
    return round(min(12.0, 8 * math.log10(1 + cliques)), 2) if cliques > 0 else 0.0


def carregar():
    return ler_json(CLIQUES, {}).get("itens", {})


def rodar():
    senha = os.environ.get("PAINEL_SENHA", "").strip()
    app = (config()["site"].get("app_url") or "").rstrip("/")
    if not senha or not app:
        print("Sem PAINEL_SENHA: robô dos cliques em espera.")
        return
    ck = hashlib.sha256(("painel:" + senha).encode()).hexdigest()
    try:
        r = requests.get(f"{app}/painel/dados", cookies={"painel": ck}, timeout=30)
        r.raise_for_status()
        top = r.json().get("topCliques") or []
    except Exception as e:  # noqa: BLE001
        print(f"::warning::painel não lido ({str(e)[:120]}); mantendo os cliques da última leitura")
        return
    itens = {}
    for c in top:
        item = str(c.get("item") or "")
        if item.isdigit():
            itens[item] = itens.get(item, 0) + int(c.get("n") or 0)
    salvar_json(CLIQUES, {"itens": itens})
    print(f"Cliques: {sum(itens.values())} cliques em {len(itens)} produtos (últimos 30 dias)")


if __name__ == "__main__":
    rodar()
