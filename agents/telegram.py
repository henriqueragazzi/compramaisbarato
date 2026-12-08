"""AGENTE 5 — Distribuidor no Telegram (sem IA).

Posta no seu canal as melhores ofertas novas (menor preço em 30 dias ou queda forte),
sem repetir o mesmo produto em 7 dias. Crie o bot no @BotFather e adicione-o como admin do canal.
Variáveis: TELEGRAM_BOT_TOKEN, TELEGRAM_CANAL (ex.: @meucanal)
Uso: python agents/telegram.py --max 5
     python agents/telegram.py --fila   (1 post a cada ~1h30, das 8h às 23h de Brasília; roda pelo bot.yml)
"""
import argparse
import html
import os
import time
from datetime import datetime, timedelta, timezone

import requests

from comum import DADOS, HISTORICO, PRODUTOS, campanha, config, ler_json, salvar_json

POSTADOS = DADOS / "telegram_postados.json"


def brl(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


BRASILIA = timezone(timedelta(hours=-3))
INTERVALO_MIN = 85  # minutos entre posts na fila (o agendador do GitHub atrasa uns minutos)


def hora_de_postar(postados, agora):
    hora = datetime.fromtimestamp(agora, BRASILIA).hour
    if not 8 <= hora < 23:
        return False, f"fora do horário ({hora}h em Brasília)"
    ultimo = max(postados.values(), default=0)
    if agora - ultimo < INTERVALO_MIN * 60:
        return False, f"último post há {int((agora - ultimo) / 60)} min"
    return True, ""


def enviar(token, dados, tentativas=3):
    """Envia com novas tentativas: a conexão com o Telegram às vezes cai (connection reset)."""
    for i in range(tentativas):
        try:
            return requests.post(f"https://api.telegram.org/bot{token}/sendPhoto", timeout=30, data=dados)
        except (requests.ConnectionError, requests.Timeout) as e:
            print(f"  (Telegram: {str(e)[:100]} — tentando de novo)")
            time.sleep(5 * (i + 1))
    return None


def post_campanha(token, canal, site, app, postados, agora):
    """Em datas de campanha, 1 post por dia (a partir das 10h) com o atalho dos cupons. True se postou."""
    hoje = datetime.fromtimestamp(agora, BRASILIA)
    c = campanha(hoje)
    chave = f"campanha-{hoje:%Y-%m-%d}"
    if not c or chave in postados or hoje.hour < 10:
        return False
    link = f"{app}/ir/cupons?o=telegram" if app else f"{site}/cupons/"
    titulo = f"🔥 {c['titulo']} é HOJE!" if c["hoje"] else f"🔥 {c['titulo']}: {c['quando']}"
    texto = (f"<b>{html.escape(titulo)}</b>\n\n{html.escape(c['texto'])}\n\n"
             "Dica: resgate os cupons <b>antes</b> de ir para o pagamento, senão eles não aparecem no carrinho.\n\n"
             f"🎟️ Abrir os cupons da Shopee: {html.escape(link)}\n"
             f"📉 Ofertas com preço conferido: {html.escape(site)}/cupons/")
    for i in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=30,
                              data={"chat_id": canal, "text": texto, "parse_mode": "HTML", "disable_web_page_preview": "true"})
            break
        except (requests.ConnectionError, requests.Timeout):
            r = None
            time.sleep(5 * (i + 1))
    if r is not None and r.ok:
        postados[chave] = agora
        print(f"  ✓ post de campanha ({c['nome']})")
        return True
    print(f"  ! campanha: {r.text[:200] if r is not None else 'sem conexão com o Telegram'}")
    return False


def rodar(maximo=5, fila=False):
    from tg import token as _token
    token = _token()
    cfg_site = config()["site"]
    canal = os.environ.get("TELEGRAM_CANAL") or "@" + cfg_site.get("telegram", "").rstrip("/").split("/")[-1]
    site = cfg_site["url"]
    produtos = ler_json(PRODUTOS, {})
    historico = ler_json(HISTORICO, {})
    app = (cfg_site.get("app_url") or "").rstrip("/")
    postados = ler_json(POSTADOS, {})
    agora = time.time()
    postados = {k: v for k, v in postados.items() if agora - v < 7 * 86400}
    if fila:
        ok, motivo = hora_de_postar(postados, agora)
        if not ok:
            print(f"Fila do Telegram: sem post agora ({motivo}).")
            return
        maximo = 1
        if post_campanha(token, canal, site, app, postados, agora):
            salvar_json(POSTADOS, postados)
            return
    cands = [p for p in produtos.values() if p["id"] not in postados and (p.get("menor_30d") or p.get("queda", 0) >= 15 or p["desconto"] >= 40)]
    # primeiro os que estão no menor preço dos últimos 30 dias
    cands.sort(key=lambda p: (not p.get("menor_30d"), -(p["score"] + p.get("queda", 0))))
    for p in cands[:maximo]:
        selo = "📉 MENOR PREÇO EM 30 DIAS\n" if p.get("menor_30d") else ""
        antigo = f"<s>{brl(p['preco_antigo'])}</s> " if p.get("preco_antigo") else ""
        desc = f"  (-{p['desconto']}%)" if p["desconto"] else ""
        h = sorted(historico.get(p["id"], {}).values())
        costuma = h[len(h) // 2] if len(h) >= 5 else None
        costuma_txt = f"\nCostuma custar {brl(costuma)}" if costuma and costuma > p["preco"] * 1.03 else ""
        link = f"{app}/ir/{p['id']}?o=telegram" if app else p["link"]
        texto = (f"{selo}<b>{html.escape(p['nome'][:120])}</b>\n\n{antigo}Por <b>{brl(p['preco'])}</b>"
                 f"{desc}{costuma_txt}\n⭐ {p['nota']} · {p['vendas']} vendidos\n\n"
                 f"🛒 {html.escape(link)}\n📊 Histórico de preço: {html.escape(site)}/p/{p['slug']}/")
        r = enviar(token, {"chat_id": canal, "photo": p["imagem"], "caption": texto[:1024], "parse_mode": "HTML"})
        if r is not None and r.ok:
            postados[p["id"]] = agora
            print(f"  ✓ {p['nome'][:60]}")
        else:
            print(f"  ! {r.text[:200] if r is not None else 'sem conexão com o Telegram'}")
        time.sleep(3)
    salvar_json(POSTADOS, postados)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=5)
    ap.add_argument("--fila", action="store_true", help="posta no máximo 1, respeitando horário e intervalo")
    a = ap.parse_args()
    rodar(a.max, a.fila)
