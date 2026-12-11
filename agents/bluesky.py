"""AGENTE 14 — Ofertas no Bluesky (sem IA, grátis).

Posta 1 oferta a cada ~2h (8h às 23h de Brasília), com foto e cartão de link, sem repetir produto em 7 dias.
O Bluesky é grande no Brasil e a API é grátis. Cada clique passa pelo contador do app (origem "bluesky").

Segredos: BLUESKY_HANDLE (ex.: compramaisbarato.bsky.social) e BLUESKY_SENHA (uma "senha de app" criada em
Bluesky → Configurações → Privacidade e segurança → Senhas de app; não use a senha da conta).
Uso: python agents/bluesky.py --fila
"""
import argparse
import io
import os
import time
from datetime import datetime, timezone

import requests

from comum import DADOS, PRODUTOS, config, ler_json, salvar_json
from telegram import BRASILIA, brl

POSTADOS = DADOS / "bluesky_postados.json"
PDS = "https://bsky.social/xrpc"
INTERVALO_MIN = 115


def sessao():
    r = requests.post(f"{PDS}/com.atproto.server.createSession", timeout=30,
                      json={"identifier": os.environ["BLUESKY_HANDLE"].strip().lstrip("@"),
                            "password": os.environ["BLUESKY_SENHA"].strip()})
    r.raise_for_status()
    j = r.json()
    return j["did"], {"Authorization": f"Bearer {j['accessJwt']}"}


def miniatura(url, auth):
    """Baixa a foto do produto, reduz para menos de ~950 KB e sobe como blob."""
    try:
        img = requests.get(url, timeout=30).content
        if len(img) > 950_000:
            from PIL import Image
            im = Image.open(io.BytesIO(img)).convert("RGB")
            im.thumbnail((1000, 1000))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=82)
            img = buf.getvalue()
        r = requests.post(f"{PDS}/com.atproto.repo.uploadBlob", data=img, timeout=30,
                          headers={**auth, "Content-Type": "image/jpeg"})
        r.raise_for_status()
        return r.json()["blob"]
    except Exception as e:  # noqa: BLE001
        print(f"  (foto não enviada: {str(e)[:100]})")
        return None


def texto_do_post(p, link):
    selo = "📉 Menor preço em 30 dias\n" if p.get("menor_30d") else ("🔥 Oferta\n" if p.get("desconto", 0) >= 30 else "")
    desc = f" (-{p['desconto']}%)" if p.get("desconto") else ""
    vendas = f" · {p['vendas']:,} vendidos".replace(",", ".") if p.get("vendas") else ""
    corpo = f"{selo}{{nome}}\n\nPor {brl(p['preco'])}{desc}\n⭐ {p['nota']}{vendas}\n\n🛒 "
    sobra = 295 - len(corpo.format(nome="")) - len(link)
    nome = p["nome"] if len(p["nome"]) <= sobra else p["nome"][:max(sobra - 1, 20)].rstrip() + "…"
    return corpo.format(nome=nome) + link


def postar(did, auth, p, link, pagina):
    texto = texto_do_post(p, link)
    ini = len(texto.encode("utf-8")) - len(link.encode("utf-8"))
    registro = {
        "$type": "app.bsky.feed.post", "text": texto, "langs": ["pt"],
        "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "facets": [{"index": {"byteStart": ini, "byteEnd": ini + len(link.encode("utf-8"))},
                    "features": [{"$type": "app.bsky.richtext.facet#link", "uri": link}]}],
        "embed": {"$type": "app.bsky.embed.external",
                  "external": {"uri": link, "title": p["nome"][:120], "description": f"{brl(p['preco'])} na Shopee · histórico de preço: {pagina}"}},
    }
    blob = miniatura(p["imagem"], auth) if p.get("imagem") else None
    if blob:
        registro["embed"]["external"]["thumb"] = blob
    r = requests.post(f"{PDS}/com.atproto.repo.createRecord", headers=auth, timeout=30,
                      json={"repo": did, "collection": "app.bsky.feed.post", "record": registro})
    r.raise_for_status()


def rodar(fila=True):
    if not (os.environ.get("BLUESKY_HANDLE") and os.environ.get("BLUESKY_SENHA")):
        print("Sem BLUESKY_HANDLE/BLUESKY_SENHA: robô do Bluesky em espera.")
        return
    agora = time.time()
    postados = {k: v for k, v in ler_json(POSTADOS, {}).items() if agora - v < 7 * 86400}
    if fila:
        hora = datetime.fromtimestamp(agora, BRASILIA).hour
        ultimo = max(postados.values(), default=0)
        if not 8 <= hora < 23 or agora - ultimo < INTERVALO_MIN * 60:
            print("Bluesky: sem post agora (fora do horário ou post recente).")
            return
    site = config()["site"]
    app = (site.get("app_url") or "").rstrip("/")
    produtos = ler_json(PRODUTOS, {})
    cands = [p for p in produtos.values() if p["id"] not in postados and p.get("imagem")
             and (p.get("menor_30d") or p.get("queda", 0) >= 15 or p.get("desconto", 0) >= 40)]
    cands.sort(key=lambda p: (not p.get("menor_30d"), -(p["score"] + p.get("queda", 0))))
    if not cands:
        print("Bluesky: nenhuma oferta nova.")
        return
    p = cands[0]
    link = f"{app}/ir/{p['id']}?o=bluesky" if app else p["link"]
    pagina = f"{site['url']}/p/{p['slug']}/"
    did, auth = sessao()
    postar(did, auth, p, link, pagina)
    postados[p["id"]] = agora
    salvar_json(POSTADOS, postados)
    print(f"  ✓ Bluesky: {p['nome'][:60]}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fila", action="store_true")
    rodar(ap.parse_args().fila)
