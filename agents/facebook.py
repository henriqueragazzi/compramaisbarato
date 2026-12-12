"""AGENTE 15 — Ofertas na página do Facebook (sem IA, grátis).

Posta 1 oferta a cada ~2h50 (9h às 22h de Brasília: ~5 por dia), com a foto do produto e o link na legenda
(no Facebook o link da legenda é clicável). Não repete produto em 7 dias. Cada clique passa pelo contador do app
com origem "facebook".

Segredos:
  FB_TOKEN    token da Meta com a permissão pages_manage_posts. Pode ser o token do usuário do sistema do app
              "Compra Mais Barato Robo" (EAA..., não expira) com a página atribuída a ele, ou um token da própria
              página. Se for token de usuário, o robô pega o token da página na hora.
  FB_PAGE_ID  id da página (opcional; padrão: a página Compra Mais Barato).
Uso: python agents/facebook.py --fila
"""
import argparse
import os
import re
import time
from datetime import datetime

import requests

from comum import DADOS, PRODUTOS, config, ler_json, salvar_json
from telegram import BRASILIA, brl

POSTADOS = DADOS / "facebook_postados.json"
API = "https://graph.facebook.com/v22.0"
PAGINA_PADRAO = "1404432166097667"
INTERVALO_MIN = 170
HORAS = (9, 22)


def _segredo(nome):
    m = re.search(r"[A-Za-z0-9_\-|.]{8,}", os.environ.get(nome, ""))
    return m.group(0) if m else ""


def token_da_pagina(token, pagina):
    """Com token de usuário (ou de usuário do sistema), troca pelo token da página; senão usa o próprio token."""
    try:
        r = requests.get(f"{API}/{pagina}", params={"fields": "access_token", "access_token": token}, timeout=30)
        if r.ok and r.json().get("access_token"):
            return r.json()["access_token"]
    except requests.RequestException:
        pass
    return token


def legenda(p, link, pagina_site):
    selo = "📉 MENOR PREÇO EM 30 DIAS\n" if p.get("menor_30d") else ("🔥 OFERTA\n" if p.get("desconto", 0) >= 30 else "")
    antigo = f"De {brl(p['preco_antigo'])} " if p.get("preco_antigo") else ""
    desc = f" (-{p['desconto']}%)" if p.get("desconto") else ""
    vendas = f" · {p['vendas']:,} vendidos".replace(",", ".") if p.get("vendas") else ""
    return (f"{selo}{p['nome'][:200]}\n\n{antigo}por {brl(p['preco'])}{desc}\n⭐ {p['nota']}{vendas}\n\n"
            f"🛒 Comprar na Shopee: {link}\n📊 Histórico de preço: {pagina_site}\n\n"
            "Preço conferido agora há pouco; pode mudar. Link de afiliado: você paga o mesmo e ajuda o site.")


def rodar(fila=True, maximo=1):
    token = _segredo("FB_TOKEN")
    if not token:
        print("Sem FB_TOKEN: robô do Facebook em espera.")
        return
    pagina = _segredo("FB_PAGE_ID") or PAGINA_PADRAO
    agora = time.time()
    postados = {k: v for k, v in ler_json(POSTADOS, {}).items() if agora - v < 7 * 86400}
    if fila:
        hora = datetime.fromtimestamp(agora, BRASILIA).hour
        ultimo = max(postados.values(), default=0)
        if not HORAS[0] <= hora < HORAS[1] or agora - ultimo < INTERVALO_MIN * 60:
            print("Facebook: sem post agora (fora do horário ou post recente).")
            return
    site = config()["site"]
    app = (site.get("app_url") or "").rstrip("/")
    produtos = ler_json(PRODUTOS, {})
    cands = [p for p in produtos.values() if p["id"] not in postados and p.get("imagem")
             and (p.get("menor_30d") or p.get("queda", 0) >= 15 or p.get("desconto", 0) >= 40)]
    # prefere o que ainda não saiu no Bluesky/Telegram nas últimas 24h, para os canais não ficarem iguais
    outros = {k for arq in ("bluesky_postados.json", "telegram_postados.json")
              for k, v in ler_json(DADOS / arq, {}).items() if agora - v < 86400}
    cands.sort(key=lambda p: (p["id"] in outros, not p.get("menor_30d"), -(p["score"] + p.get("queda", 0))))
    if not cands:
        print("Facebook: nenhuma oferta nova.")
        return
    ptoken = token_da_pagina(token, pagina)
    for p in cands[:maximo]:
        link = f"{app}/ir/{p['id']}?o=facebook" if app else p["link"]
        r = requests.post(f"{API}/{pagina}/photos", timeout=60,
                          data={"url": p["imagem"], "caption": legenda(p, link, f"{site['url']}/p/{p['slug']}/"),
                                "access_token": ptoken})
        if not r.ok:
            raise SystemExit(f"Facebook recusou o post: {r.status_code} {r.text[:300]}")
        postados[p["id"]] = agora
        print(f"  ✓ Facebook: {p['nome'][:60]}")
    salvar_json(POSTADOS, postados)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fila", action="store_true")
    rodar(ap.parse_args().fila)
