"""Instagram: 6 posts por dia (3 Reels, 2 carrosséis, 1 foto) com ofertas do catálogo.

Como o link na legenda do Instagram não é clicável, cada produto ganha um número ("oferta nº 123") e a bio aponta
para /insta/ no site, onde cada número tem o botão para a Shopee (link de afiliado, passando pelo contador com
o=instagram) e o atalho para os cupons.

Partes:
- pauta: os posts de hoje e de amanhã ficam escolhidos em data/instagram/pauta.json (feito pelo publicador, a cada 3h),
  para que a página /insta/ e as imagens (dist/insta/m/) já estejam no ar quando o post sair.
- imagens: foto e carrossel (1080x1350) são geradas pelo publicador e servidas pelo site (a API do Instagram
  só aceita imagem por URL pública).
- Reels: renderizado na hora do post (reaproveita agents/videos.py) e enviado direto para o Instagram
  (upload "resumable", sem precisar hospedar o vídeo).
- post: o workflow instagram.yml roda de hora em hora e publica o post do horário pela API oficial
  (Instagram API com login do Instagram, graph.instagram.com).

Segredos: IG_TOKEN e IG_USER_ID. Com o token de usuário do sistema do app "Compra Mais Barato Robo"
(começa com EAA, nunca expira) a API usada é a graph.facebook.com e não há renovação. Com token do login do
Instagram (IGAA...), usa graph.instagram.com e o token é renovado sozinho 1x por semana e a versão
renovada fica criptografada em data/instagram/token.enc (chave derivada de SHOPEE_SECRET).

Uso:
  python agents/instagram.py --devido        imprime o formato do post deste horário (ou nada)
  python agents/instagram.py --postar        publica o post deste horário
  python agents/instagram.py --previa PASTA  gera a pauta e as artes de hoje numa pasta, sem publicar
"""
import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

sys.path.insert(0, os.path.dirname(__file__))
from comum import DADOS, PRODUTOS, RAIZ, config, ler_json, salvar_json  # noqa: E402

BRT = timezone(timedelta(hours=-3))
PASTA = DADOS / "instagram"
PAUTA = PASTA / "pauta.json"
POSTADOS = PASTA / "postados.json"
COFRE = PASTA / "token.enc"
CACHE_FOTOS = RAIZ / "cache_og" / "ig"
API_IG = "https://graph.instagram.com/v22.0"      # token do "login do Instagram" (IGAA...)
API_FB = "https://graph.facebook.com/v22.0"       # token de usuário do sistema do "login unificado" (EAA...)
API = API_IG
RUPLOAD = "https://rupload.facebook.com/ig-api-upload/v22.0"

# horário de Brasília e formato de cada post do dia (o fim da tarde e a noite têm mais gente no Instagram)
# Reels são o que traz alcance nos perfis grandes de achadinhos: 4 Reels + 2 carrosséis por dia
SLOTS = [(9, "reels"), (12, "carrossel"), (15, "reels"), (18, "reels"), (20, "carrossel"), (22, "reels")]
PALAVRA = "QUERO"   # "Comenta QUERO que eu te mando o link": o robô responde no direct (--responder)
RESPONDIDOS = PASTA / "respondidos.json"
RESPONDER_DIAS = 7  # a Meta só deixa responder no direct comentários de até 7 dias
JANELA_H = 3          # se o robô atrasar, o post ainda sai até 3h depois do horário
ITENS_CARROSSEL = 4
NAO_REPETIR_DIAS = 21
CAMPOS = ["id", "nome", "preco", "preco_antigo", "desconto", "nota", "vendas", "imagem", "nicho", "a_partir",
          "menor_30d", "slug", "link"]
IW, IH = 1080, 1350
LARANJA, ESCURO, CINZA, VERDE, BRANCO = (238, 77, 45), (29, 29, 31), (110, 110, 118), (22, 163, 74), (255, 255, 255)


# ------------------------------------------------------------------ pauta
def agora():
    return datetime.now(BRT)


# marcas famosas costumam vir em produto "inspirado"/falsificado: fora do Instagram para não gerar denúncia de marca
MARCAS = re.compile(r"\b(nike|adidas|puma|lacoste|gucci|louis vuitton|chanel|prada|disney|marvel|stanley|"
                    r"hello kitty|pokemon|barbie|lv|dior|versace|tommy|calvin klein|ralph lauren)\b", re.I)


def _parecido(p):
    """Chave para não pôr dois produtos quase iguais no mesmo dia (mesmo anúncio em lojas diferentes)."""
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", p["nome"].lower()).split()[:3])


def _candidato(p):
    return (not MARCAS.search(p.get("nome", "")) and p.get("imagem") and p.get("nota", 0) >= 4.7 and p.get("vendas", 0) >= 100
            and (p.get("desconto", 0) >= 15 or p.get("menor_30d")))


def _nota(p):
    return p["score"] + p.get("queda", 0) * 1.5 + (15 if p.get("menor_30d") else 0) + p.get("desconto", 0) * 0.3


def _usados(pauta, hoje):
    usados = set()
    for dia, posts in pauta.get("dias", {}).items():
        if (hoje - datetime.fromisoformat(dia).date()).days < NAO_REPETIR_DIAS:
            usados |= {i["id"] for post in posts for i in post["itens"]}
    return usados


def _montar_dia(produtos, usados, pauta, nomes_curtos):
    cands = sorted([p for p in produtos.values() if p["id"] not in usados and _candidato(p)], key=lambda p: -_nota(p))
    usados_dia, nichos_dia, posts = set(), set(), []
    vistos = set()
    cands = [p for p in cands if not (_parecido(p) in vistos or vistos.add(_parecido(p)))]
    for hora, formato in SLOTS:
        if formato == "carrossel":
            # um nicho por carrossel ("4 achados de Pet"), diferente dos outros posts do dia quando der
            por_nicho = {}
            for p in cands:
                if p["id"] not in usados_dia:
                    por_nicho.setdefault(p["nicho"], []).append(p)
            ok = [n for n, l in por_nicho.items() if len(l) >= ITENS_CARROSSEL]
            if not ok:
                continue
            nicho = next((n for n in ok if n not in nichos_dia), ok[0])
            escolha = por_nicho[nicho][:ITENS_CARROSSEL]
        else:
            escolha = [next((p for p in cands if p["id"] not in usados_dia and p["nicho"] not in nichos_dia),
                            next((p for p in cands if p["id"] not in usados_dia), None))]
            if escolha[0] is None:
                continue
        itens = []
        for p in escolha:
            usados_dia.add(p["id"])
            nichos_dia.add(p["nicho"])
            item = {k: p.get(k) for k in CAMPOS}
            item["n"] = pauta["proximo"]
            pauta["proximo"] += 1
            itens.append(item)
        posts.append({"hora": hora, "formato": formato, "itens": itens,
                      **({"nicho": escolha[0]["nicho"]} if formato == "carrossel" else {})})
    # nome curto (2 a 4 palavras) para o texto das artes: 1 chamada de IA barata por dia, com corte simples se falhar
    todos = [i for post in posts for i in post["itens"]]
    if todos:
        curtos = nomes_curtos(todos)
        for i in todos:
            i["curto"] = curtos.get(i["id"]) or " ".join(i["nome"].split()[:3])
    return posts


def garantir_pauta(produtos=None, dias=2, nomes_curtos=None):
    """Garante a pauta de hoje e dos próximos dias. Devolve a pauta."""
    produtos = produtos if produtos is not None else ler_json(PRODUTOS, {})
    if nomes_curtos is None:
        from videos import nomes_curtos  # noqa: PLC0415
    pauta = ler_json(PAUTA, {"proximo": 1, "dias": {}})
    hoje = agora().date()
    mudou = False
    for k in range(dias):
        dia = (hoje + timedelta(days=k)).isoformat()
        if dia not in pauta["dias"] and produtos:
            pauta["dias"][dia] = _montar_dia(produtos, _usados(pauta, hoje), pauta, nomes_curtos)
            mudou = True
    antigos = [d for d in pauta["dias"] if (hoje - datetime.fromisoformat(d).date()).days > 30]
    for d in antigos:
        del pauta["dias"][d]
    if mudou or antigos:
        PASTA.mkdir(parents=True, exist_ok=True)
        salvar_json(PAUTA, pauta)
    return pauta


def atual(item, produtos):
    """Dados do item com preço/nota atuais do catálogo (se o produto ainda estiver lá)."""
    p = produtos.get(item["id"])
    return {**item, **{k: p.get(k) for k in CAMPOS if k in p}} if p else item


def itens_recentes(pauta, produtos, dias=3):
    """Para a página /insta/: itens de hoje e dos últimos dias, do número mais novo para o mais antigo."""
    hoje = agora().date()
    out = []
    for dia, posts in pauta.get("dias", {}).items():
        d = datetime.fromisoformat(dia).date()
        if 0 <= (hoje - d).days < dias:
            for post in posts:
                for i in post["itens"]:
                    out.append({**atual(i, produtos), "dia": dia, "hora": post["hora"]})
    return sorted(out, key=lambda i: -i["n"])


# ------------------------------------------------------------------ artes
def _fonte(peso, tam):
    from videos import fonte  # noqa: PLC0415
    return fonte(peso, tam)


def brl(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _foto(item):
    CACHE_FOTOS.mkdir(parents=True, exist_ok=True)
    arq = CACHE_FOTOS / f"{item['id']}.jpg"
    if not arq.exists():
        req = urllib.request.Request(item["imagem"], headers={"User-Agent": "Mozilla/5.0"})
        arq.write_bytes(urllib.request.urlopen(req, timeout=30).read())
    return Image.open(arq).convert("RGB")


def _texto_centro(d, y, texto, f, cor, largura=IW - 120, max_linhas=2, esp=8):
    from videos import quebrar  # noqa: PLC0415
    linhas = quebrar(d, texto, f, largura)
    if len(linhas) > max_linhas:
        linhas = linhas[:max_linhas]
        while d.textlength(linhas[-1] + "…", font=f) > largura and " " in linhas[-1]:
            linhas[-1] = linhas[-1].rsplit(" ", 1)[0]
        linhas[-1] += "…"
    for l in linhas:
        d.text(((IW - d.textlength(l, font=f)) / 2, y), l, font=f, fill=cor)
        y += f.size + esp
    return y


def _pilula(d, cx, y, texto, f, fundo, cor=BRANCO, pad=26):
    w = d.textlength(texto, font=f) + pad * 2
    h = f.size + 26
    d.rounded_rectangle([cx - w / 2, y, cx + w / 2, y + h], h // 2, fill=fundo)
    d.text((cx - w / 2 + pad, y + 11), texto, font=f, fill=cor)
    return y + h


def arte_produto(item, destino):
    """Foto de um produto (post de foto e slides do carrossel), 1080x1350."""
    im = Image.new("RGB", (IW, IH), (250, 247, 245))
    d = ImageDraw.Draw(im)
    # faixa do topo com o número da oferta
    d.rectangle([0, 0, IW, 120], fill=LARANJA)
    t = f"OFERTA Nº {item['n']}"
    f = _fonte("Black", 58)
    d.text(((IW - d.textlength(t, font=f)) / 2, 28), t, font=f, fill=BRANCO)
    # foto do produto
    lado = 760
    foto = ImageOps.fit(_foto(item), (lado, lado), Image.LANCZOS)
    mask = Image.new("L", (lado, lado), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, lado, lado], 36, fill=255)
    x0, y0 = (IW - lado) // 2, 150
    im.paste(foto, (x0, y0), mask)
    if item.get("desconto", 0) >= 10:
        _pilula(d, x0 + lado - 120, y0 + 24, f"-{item['desconto']}%", _fonte("Black", 46), VERDE)
    y = y0 + lado + 26
    y = _texto_centro(d, y, item["nome"], _fonte("Bold", 38), ESCURO, max_linhas=2)
    preco = ("a partir de " if item.get("a_partir") else "") + brl(item["preco"])
    fp = _fonte("Black", 76 if not item.get("a_partir") else 62)
    y += 6
    d.text(((IW - d.textlength(preco, font=fp)) / 2, y), preco, font=fp, fill=ESCURO)
    y += fp.size + 10
    vendas = f"{item['vendas']:,}".replace(",", ".")
    linha = f"Nota {str(item['nota']).replace('.', ',')} · {vendas} vendidos"
    if item.get("preco_antigo") and item.get("desconto", 0) >= 10:
        linha = f"era {brl(item['preco_antigo'])} · " + linha
    y = _texto_centro(d, y, linha, _fonte("Bold", 34), CINZA, max_linhas=1)
    # rodapé: como achar o link
    d.rectangle([0, IH - 96, IW, IH], fill=ESCURO)
    t = f"Comenta {PALAVRA} que eu te mando o link"
    f = _fonte("Black", 44)
    d.text(((IW - d.textlength(t, font=f)) / 2, IH - 74), t, font=f, fill=BRANCO)
    im.save(destino, "JPEG", quality=88, optimize=True)


def arte_capa(post, nichos, destino):
    """Primeiro slide do carrossel: título + 4 fotos com o número de cada uma."""
    im = Image.new("RGB", (IW, IH), LARANJA)
    d = ImageDraw.Draw(im)
    nome = (nichos.get(post.get("nicho"), {}) or {}).get("curto") or (nichos.get(post.get("nicho"), {}) or {}).get("nome", "")
    titulo = f"{len(post['itens'])} achados de {nome.split(',')[0]} com desconto hoje" if nome else "Achados com desconto hoje"
    y = _texto_centro(d, 60, titulo, _fonte("Black", 70), BRANCO, max_linhas=2, esp=6)
    lado, gap = 450, 30
    x0 = (IW - (lado * 2 + gap)) // 2
    y0 = max(y + 30, 270)
    fn = _fonte("Black", 40)
    for k, item in enumerate(post["itens"][:4]):
        x, yy = x0 + (k % 2) * (lado + gap), y0 + (k // 2) * (lado + gap)
        foto = ImageOps.fit(_foto(item), (lado, lado), Image.LANCZOS)
        mask = Image.new("L", (lado, lado), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, lado, lado], 30, fill=255)
        im.paste(foto, (x, yy), mask)
        etq = f"nº {item['n']}"
        w = d.textlength(etq, font=fn) + 36
        d.rounded_rectangle([x + 16, yy + 16, x + 16 + w, yy + 16 + fn.size + 22], 20, fill=ESCURO)
        d.text((x + 34, yy + 26), etq, font=fn, fill=BRANCO)
    t = "Arraste para ver os preços  →"
    f = _fonte("Black", 44)
    d.text(((IW - d.textlength(t, font=f)) / 2, IH - 110), t, font=f, fill=BRANCO)
    im.save(destino, "JPEG", quality=88, optimize=True)


def nome_arquivo(post, k=None):
    """Arquivo da arte no site: /insta/m/<n>.jpg (produto) e /insta/m/c<n>.jpg (capa do carrossel)."""
    return f"c{post['itens'][0]['n']}.jpg" if k is None else f"{post['itens'][k]['n']}.jpg"


def gerar_artes(pauta, produtos, pasta, dias=None):
    """Gera as imagens das fotos e carrosséis de hoje e amanhã (chamado pelo publicador, saída em dist/insta/m/)."""
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    nichos = config()["nichos"]
    hoje = agora().date()
    dias = dias or [hoje.isoformat(), (hoje + timedelta(days=1)).isoformat()]
    feitos = 0
    for dia in dias:
        for post in pauta.get("dias", {}).get(dia, []):
            if post["formato"] == "reels":
                continue
            try:
                itens = [atual(i, produtos) for i in post["itens"]]
                for k, item in enumerate(itens):
                    arte_produto(item, pasta / nome_arquivo(post, k))
                    feitos += 1
                if post["formato"] == "carrossel":
                    arte_capa({**post, "itens": itens}, nichos, pasta / nome_arquivo(post))
                    feitos += 1
            except Exception as e:  # noqa: BLE001
                print(f"  ! instagram: arte de {dia} {post['hora']}h falhou: {e}")
    return feitos


# ------------------------------------------------------------------ legenda
TAGS_NICHO = {"casa": "#casa #organizacao #utilidadesdomesticas", "pet": "#pet #gatos #cachorros",
              "carro": "#carro #acessoriosautomotivos", "presentes": "#presentes #ideiasdepresente",
              "beleza": "#beleza #skincare #maquiagem", "moveis": "#casa #decoracao #eletrodomesticos",
              "natal": "#natal #decoracaodenatal", "tecnologia": "#tecnologia #celular #gadgets",
              "esporte": "#academia #esporte #camping", "bebe": "#maternidade #bebe #infantil"}


def legenda(post, produtos):
    itens = [atual(i, produtos) for i in post["itens"]]
    hora = agora().strftime("%d/%m às %Hh")
    if len(itens) == 1:
        i = itens[0]
        topo = (f"🔥 Menor preço em 30 dias: {i['curto']}" if i.get("menor_30d") else f"🔥 Achado da Shopee: {i['curto']}")
        preco = ("a partir de " if i.get("a_partir") else "") + brl(i["preco"])
        era = f" (era {brl(i['preco_antigo'])}, -{i['desconto']}%)" if i.get("preco_antigo") and i.get("desconto", 0) >= 10 else ""
        vendas = f"{i['vendas']:,}".replace(",", ".")
        abre = (f"{i['gancho']} 👀\n\n" if i.get("gancho") else "") + topo
        corpo = (f"{abre}\n\n💰 {preco}{era}\n⭐ Nota {str(i['nota']).replace('.', ',')} · {vendas} vendidos"
                 f"\n\n📩 Comenta {PALAVRA} que eu te mando o link no direct!"
                 f"\n👉 Ou no link da bio (\"Ofertas do Insta\"), oferta nº {i['n']}.")
    else:
        linhas = []
        for i in itens:
            p = ("a partir de " if i.get("a_partir") else "") + brl(i["preco"])
            linhas.append(f"nº {i['n']} · {i['curto']}: {p}" + (f" (-{i['desconto']}%)" if i.get("desconto", 0) >= 10 else ""))
        corpo = ("🛒 Achados com desconto de verdade hoje:\n\n" + "\n".join(linhas) +
                 f"\n\n📩 Comenta {PALAVRA} que eu te mando os links no direct!"
                 "\n👉 Ou no link da bio (\"Ofertas do Insta\"), procure o número.")
    nicho = itens[0].get("nicho", "")
    return (corpo + "\n🎟️ No mesmo link tem o atalho para os cupons de frete grátis da Shopee."
            f"\n\nPreço conferido em {hora}; pode mudar na Shopee."
            "\n#publi Link de afiliado: posso ganhar comissão, sem custo extra para você."
            f"\n\n#achadinhos #achadosshopee #shopee {TAGS_NICHO.get(nicho, '')}").strip()


# ------------------------------------------------------------------ token
def _segredo(nome):
    v = os.environ.get(nome, "")
    m = re.search(r"[A-Za-z0-9_\-|.]{8,}", v)
    return m.group(0) if m else ""


def _fernet():
    from cryptography.fernet import Fernet  # noqa: PLC0415
    s = _segredo("SHOPEE_SECRET")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"ig:" + s.encode()).digest())) if s else None


def token():
    """Token em uso: o renovado (cofre) se o segredo IG_TOKEN não mudou desde então; renova 1x por semana."""
    base = _segredo("IG_TOKEN")
    if not base:
        raise SystemExit("Sem IG_TOKEN")
    marca = hashlib.sha256(base.encode()).hexdigest()[:16]
    cofre, f = {}, _fernet()
    if f and COFRE.exists():
        try:
            cofre = json.loads(f.decrypt(COFRE.read_bytes()))
        except Exception:  # noqa: BLE001
            cofre = {}
    if base.startswith("EAA"):  # token de usuário do sistema (app Compra Mais Barato Robo): nunca expira
        global API
        API = API_FB
        return base
    if cofre.get("marca") != marca:  # o Henrique trocou o token no GitHub: vale o novo
        cofre = {"marca": marca, "token": base, "renovado": 0}
    if f and time.time() - cofre.get("renovado", 0) > 7 * 86400:
        try:
            import requests  # noqa: PLC0415
            r = requests.get("https://graph.instagram.com/refresh_access_token",
                             params={"grant_type": "ig_refresh_token", "access_token": cofre["token"]}, timeout=30)
            if r.ok and r.json().get("access_token"):
                cofre.update(token=r.json()["access_token"], renovado=time.time())
                PASTA.mkdir(parents=True, exist_ok=True)
                COFRE.write_bytes(f.encrypt(json.dumps(cofre).encode()))
                print("token do Instagram renovado (vale mais 60 dias)")
            else:
                print("::warning::não consegui renovar o token do Instagram:", r.text[:300])
        except Exception as e:  # noqa: BLE001
            print("::warning::renovação do token falhou:", e)
    return cofre["token"]


# ------------------------------------------------------------------ publicação
class ErroIG(Exception):
    pass


def _api(metodo, caminho, tk, **params):
    import requests  # noqa: PLC0415
    r = requests.request(metodo, f"{API}/{caminho}", data=params if metodo == "POST" else None,
                         params={"access_token": tk, **(params if metodo == "GET" else {})}, timeout=60)
    j = r.json() if r.headers.get("content-type", "").startswith(("application/json", "text/javascript")) else {}
    if not r.ok or "error" in j:
        raise ErroIG(f"{caminho}: {r.status_code} {json.dumps(j.get('error', r.text[:300]), ensure_ascii=False)[:400]}")
    return j


def _esperar(cid, tk, limite=300):
    fim = time.time() + limite
    while time.time() < fim:
        st = _api("GET", cid, tk, fields="status_code,status").get("status_code")
        if st == "FINISHED":
            return
        if st in ("ERROR", "EXPIRED"):
            raise ErroIG(f"container {cid}: {st}")
        time.sleep(8)
    raise ErroIG(f"container {cid}: demorou demais")


def _url_ok(url):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        return urllib.request.urlopen(req, timeout=20).status == 200
    except Exception:  # noqa: BLE001
        return False


def publicar(post, produtos, tk, uid):
    site = config()["site"]["url"].rstrip("/")
    caminho = renderizar_reels(post, produtos) if post["formato"] == "reels" else None
    texto = legenda(post, produtos)
    if post["formato"] == "foto":
        url = f"{site}/insta/m/{nome_arquivo(post, 0)}"
        if not _url_ok(url):
            raise ErroIG(f"imagem ainda não está no site: {url}")
        cid = _api("POST", f"{uid}/media", tk, image_url=url, caption=texto)["id"]
    elif post["formato"] == "carrossel":
        urls = [f"{site}/insta/m/{nome_arquivo(post)}"] + [f"{site}/insta/m/{nome_arquivo(post, k)}"
                                                         for k in range(len(post["itens"]))]
        faltam = [u for u in urls if not _url_ok(u)]
        if faltam:
            raise ErroIG(f"imagens ainda não estão no site: {faltam[:2]}")
        filhos = [_api("POST", f"{uid}/media", tk, image_url=u, is_carousel_item="true")["id"] for u in urls]
        for c in filhos:
            _esperar(c, tk)
        cid = _api("POST", f"{uid}/media", tk, media_type="CAROUSEL", children=",".join(filhos), caption=texto)["id"]
    else:
        cid = _api("POST", f"{uid}/media", tk, media_type="REELS", upload_type="resumable", caption=texto,
                   share_to_feed="true")["id"]
        import requests  # noqa: PLC0415
        dados = Path(caminho).read_bytes()
        r = requests.post(f"{RUPLOAD}/{cid}", data=dados, timeout=300, headers={
            "Authorization": f"OAuth {tk}", "offset": "0", "file_size": str(len(dados))})
        if not r.ok:
            raise ErroIG(f"envio do vídeo: {r.status_code} {r.text[:300]}")
    _esperar(cid, tk)
    mid = _api("POST", f"{uid}/media_publish", tk, creation_id=cid)["id"]
    try:
        link = _api("GET", mid, tk, fields="permalink").get("permalink")
    except ErroIG:
        link = None
    return mid, link


def renderizar_reels(post, produtos, pasta=None):
    """Reels no formato dos perfis grandes de achadinhos (agents/reels_viral.py). Guarda o gancho no item,
    para a legenda usar o mesmo."""
    import reels_viral  # noqa: PLC0415
    i = atual(post["itens"][0], produtos)
    pasta = Path(pasta or RAIZ / "cache_videos" / "ig" / str(i["n"]))
    if not i.get("gancho"):
        g = reels_viral.ganchos([i])[i["id"]]
        post["itens"][0].update(gancho=g["gancho"], fala=g["fala"])
        i.update(gancho=g["gancho"], fala=g["fala"])
    if not (pasta / "video.mp4").exists():
        reels_viral.renderizar(i, pasta, i["gancho"], i.get("fala") or i["gancho"], PALAVRA)
    return pasta / "video.mp4"


# ------------------------------------------------------------------ comentários → direct
GATILHO = re.compile(r"\b(quero+|qro|link|links|eu|amei|manda|me manda|preço|preco|onde)\b|🙋|🙏|🙌|❤|😍", re.I)


def _api_json(caminho, tk, corpo):
    import requests  # noqa: PLC0415
    r = requests.post(f"{API}/{caminho}", params={"access_token": tk}, json=corpo, timeout=60)
    j = r.json() if r.headers.get("content-type", "").startswith(("application/json", "text/javascript")) else {}
    if not r.ok or "error" in j:
        raise ErroIG(f"{caminho}: {r.status_code} {json.dumps(j.get('error', r.text[:300]), ensure_ascii=False)[:400]}")
    return j


def mensagem_dm(itens, app_url):
    linhas = []
    for i in itens:
        url = f"{app_url}/ir/{i['id']}?o=instagram&e=dm" if app_url else i.get("link")
        linhas.append(f"🛒 Oferta nº {i['n']} · {i.get('curto') or i['nome'][:40]}:\n{url}")
    cupons = f"\n\n🎟️ Antes de pagar, pega os cupons de frete grátis: {app_url}/ir/cupons?o=instagram&e=dm" if app_url else ""
    return ("Oi! Aqui está o link que você pediu 😊\n\n" + "\n\n".join(linhas) + cupons +
            "\n\nO preço pode mudar na Shopee. Link de afiliado: posso ganhar comissão, sem custo extra para você.")


def responder(pauta, postados, tk, uid):
    """Responde no direct quem comentou a palavra nos posts dos últimos 7 dias, e responde o comentário em público."""
    app_url = (config()["site"].get("app_url") or "").rstrip("/")
    feitos = ler_json(RESPONDIDOS, {})
    limite = agora() - timedelta(days=RESPONDER_DIAS)
    enviados = falhas = 0
    for chave, info in list(postados.items()):
        try:
            if datetime.fromisoformat(info["em"]) < limite:
                continue
        except Exception:  # noqa: BLE001
            continue
        dia, hora = chave.rsplit("-", 1)
        post = next((p for p in pauta.get("dias", {}).get(dia, []) if str(p["hora"]) == hora), None)
        if not post:
            continue
        try:
            coms = _api("GET", f"{info['id']}/comments", tk, fields="id,text,from,timestamp", limit="100").get("data", [])
            try:
                total = _api("GET", info["id"], tk, fields="comments_count").get("comments_count")
            except ErroIG:
                total = "?"
            print(f"  {chave}: {len(coms)} comentários lidos de {total}" + (f" (ex.: {coms[0].get('text', '')[:30]!r})" if coms else ""))
        except ErroIG as e:
            print(f"::warning::comentários de {chave}: {e}")
            continue
        for c in coms:
            if c["id"] in feitos or (c.get("from") or {}).get("id") == uid or not GATILHO.search(c.get("text", "")):
                continue
            dm_ok = False
            try:
                _api_json(f"{uid}/messages", tk, {"recipient": {"comment_id": c["id"]},
                                                  "message": {"text": mensagem_dm(post["itens"], app_url)}})
                dm_ok = True
                enviados += 1
            except ErroIG as e:
                falhas += 1
                print(f"::warning::direct para o comentário {c['id']} falhou: {e}")
            nums = ", ".join(f"nº {i['n']}" for i in post["itens"])
            resp = ("Te mandei no direct! 📩 Se não aparecer, olha em Solicitações de mensagem 😉" if dm_ok else
                    f"O link tá na bio, em \"Ofertas do Insta\": oferta {nums} 😉")
            try:
                _api("POST", f"{c['id']}/replies", tk, message=resp)
            except ErroIG as e:
                print(f"::warning::resposta pública ao comentário {c['id']} falhou: {e}")
            feitos[c["id"]] = {"em": agora().isoformat(timespec="minutes"), "dm": dm_ok, "post": chave}
    if enviados or falhas:
        PASTA.mkdir(parents=True, exist_ok=True)
        salvar_json(RESPONDIDOS, dict(list(feitos.items())[-3000:]))
    print(f"Instagram: {enviados} directs enviados, {falhas} falharam")


def devido(pauta, postados, quando=None):
    quando = quando or agora()
    dia = quando.date().isoformat()
    for k, post in enumerate(pauta.get("dias", {}).get(dia, [])):
        chave = f"{dia}-{post['hora']}"
        if chave not in postados and post["hora"] <= quando.hour < post["hora"] + JANELA_H:
            return chave, post
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--devido", action="store_true")
    ap.add_argument("--postar", action="store_true")
    ap.add_argument("--previa", metavar="PASTA")
    ap.add_argument("--responder", action="store_true")
    a = ap.parse_args()
    produtos = ler_json(PRODUTOS, {})
    if a.previa:
        pasta = Path(a.previa)
        pauta = garantir_pauta(produtos)
        dia = agora().date().isoformat()
        gerar_artes(pauta, produtos, pasta, [dia])
        with open(pasta / "legendas.txt", "w", encoding="utf-8") as f:
            for post in pauta["dias"].get(dia, []):
                f.write(f"===== {post['hora']}h · {post['formato']} =====\n{legenda(post, produtos)}\n\n")
        print(f"prévia em {pasta}")
        return
    pauta = garantir_pauta(produtos)
    postados = ler_json(POSTADOS, {})
    chave, post = devido(pauta, postados)
    if a.devido:
        print(post["formato"] if post else "")
        return
    if a.responder:
        responder(pauta, postados, token(), _segredo("IG_USER_ID"))
        return
    if a.postar:
        if not post:
            print("nada para postar neste horário")
            return
        uid = _segredo("IG_USER_ID")
        tk = token()
        try:
            mid, link = publicar(post, produtos, tk, uid)
        except ErroIG as e:
            print(f"::warning::Instagram: post {chave} ({post['formato']}) não saiu: {e}")
            return
        salvar_json(PAUTA, pauta)  # guarda o gancho do Reels (usado também na página /insta/)
        postados[chave] = {"id": mid, "link": link, "formato": post["formato"], "numeros": [i["n"] for i in post["itens"]],
                           "em": agora().isoformat(timespec="minutes")}
        salvar_json(POSTADOS, dict(list(postados.items())[-500:]))
        print(f"Instagram: post {chave} ({post['formato']}) publicado: {link or mid}")


if __name__ == "__main__":
    main()
