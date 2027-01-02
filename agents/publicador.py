"""AGENTE 4 — Publicador (sem IA). Gera o site estático em dist/ e avisa o Bing/IndexNow.

Uso:  python agents/publicador.py
      python agents/publicador.py --indexnow   (envia as URLs ao IndexNow; precisa INDEXNOW_KEY)
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests
import unicodedata
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from comum import GUIAS, HISTORICO, PRODUTOS, RAIZ, campanha, config, ler_json
from comum import perguntas as carregar_perguntas
from comum import salvar_json, slug as _slug
from qualidade import escolhas_aderentes, intencao, motivo_fraco
from extras import gerar as extras
from og import gerar as gerar_og

DIST = RAIZ / "dist"
BRT = timezone(timedelta(hours=-3))


# palavras que, antes do termo buscado, indicam acessório ("forma PARA air fryer", "REFIL da fonte")
ACESSORIO = re.compile(r"\b(para|pra|p/|refil|refis|filtro|filtros|capa|capas|pelicula|forma|formas|tampa|cesto|papel|adaptador|"
                       r"borrifador|reposicao|peca|pecas|acessorio|acessorios|protetor|suporte)\b")
ID_NO_TEXTO = re.compile(r"\s*\(id:? ?\d{6,}\)|\bid:? ?\d{6,},?\s*")


def limpar_ids(x):
    """tira "(id 123...)" que o modelo às vezes escreve no meio do texto"""
    if isinstance(x, str):
        return ID_NO_TEXTO.sub("", x)
    if isinstance(x, list):
        return [limpar_ids(i) for i in x]
    if isinstance(x, dict):
        return {k: (v if k == "id" else limpar_ids(v)) for k, v in x.items()}
    return x


def brl(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def milhar(v):
    v = int(v)
    if v >= 1000:
        return f"{v/1000:.1f} mil".replace(".0 mil", " mil").replace(".", ",")
    return str(v)


def data_br(ts):
    return datetime.fromtimestamp(ts, BRT).strftime("%d/%m/%Y")


def data_hora_br(ts):
    return datetime.fromtimestamp(ts, BRT).strftime("%d/%m/%Y às %H:%M")


BASE = ""  # prefixo do caminho quando o site roda numa subpasta (ex.: /compramaisbarato no GitHub Pages)


def com_base(html):
    if not BASE:
        return html
    for a in ('href="/', 'src="/', 'action="/', "fetch('/"):
        html = html.replace(a, a[:-1] + BASE + "/")
    return html.replace(BASE + "//", "//")  # não mexe em links //cdn


def escrever(caminho_url, html):
    html = com_base(html)
    destino = DIST / caminho_url.strip("/") / "index.html" if caminho_url != "/" else DIST / "index.html"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(html, encoding="utf-8")


URLS_POR_SITEMAP = 50000  # limite do protocolo sitemaps.org


def escrever_sitemaps(dist, base_url, urls, por_arquivo=URLS_POR_SITEMAP):
    """sitemap.xml vira um índice que aponta para sitemap-1.xml, sitemap-2.xml... (até 50 mil URLs cada).

    sitemap-guias.xml reúne só os guias (/guias/ e /guia/...), para o crawl
    deles não diluir no meio das dezenas de milhares de páginas de produto
    e para dar para enviar/acompanhar esse arquivo sozinho no Search
    Console e no Bing. As URLs dos guias continuam também nos sitemap-N.
    """
    for velho in dist.glob("sitemap-*.xml"):
        velho.unlink()
    dia = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")

    def urlset(parte):
        sm = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        sm += [f"<url><loc>{base_url}{cam}</loc><lastmod>{dia(ts)}</lastmod></url>" for cam, ts in parte]
        sm.append("</urlset>")
        return "\n".join(sm)

    guias = [(cam, ts) for cam, ts in urls if cam == "/guias/" or cam.startswith("/guia/")]
    (dist / "sitemap-guias.xml").write_text(urlset(guias), encoding="utf-8")
    ultimo_guia = max((ts for _, ts in guias), default=time.time())

    partes = [urls[i:i + por_arquivo] for i in range(0, len(urls), por_arquivo)] or [[]]
    indice = ['<?xml version="1.0" encoding="UTF-8"?>', '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    indice.append(f"<sitemap><loc>{base_url}/sitemap-guias.xml</loc><lastmod>{dia(ultimo_guia)}</lastmod></sitemap>")
    for n, parte in enumerate(partes, 1):
        (dist / f"sitemap-{n}.xml").write_text(urlset(parte), encoding="utf-8")
        ultimo = max((ts for _, ts in parte), default=time.time())
        indice.append(f"<sitemap><loc>{base_url}/sitemap-{n}.xml</loc><lastmod>{dia(ultimo)}</lastmod></sitemap>")
    indice.append("</sitemapindex>")
    (dist / "sitemap.xml").write_text("\n".join(indice), encoding="utf-8")
    return len(partes)


def rodar(indexnow=False):
    global BASE
    cfg = config()
    site, nichos = cfg["site"], cfg["nichos"]
    BASE = (urlparse(site["url"]).path or "").rstrip("/")
    produtos = ler_json(PRODUTOS, {})
    historico = ler_json(HISTORICO, {})
    guias = [ler_json(p, {}) for p in sorted(GUIAS.glob("*.json"))]

    # monta guias só com escolhas que ainda existem
    guias_ok = []
    for g in guias:
        g = limpar_ids(g)
        escolhas = [dict(e, p=produtos[e["id"]]) for e in g.get("escolhas", []) if e["id"] in produtos]
        if len(escolhas) >= 3:
            g["_escolhas"] = escolhas
            guias_ok.append(g)
    guias_ok.sort(key=lambda g: -g.get("escrito_em", 0))

    # QUALIDADE: guia fraco (sem o produto pedido) ou duplicado (mesma intenção de outro) não é publicado;
    # o endereço dele vira uma página que manda para o nicho ou para o guia que ficou (agents/qualidade.py)
    perguntas = carregar_perguntas()
    item_por_slug = {_slug(i["pergunta"]): (n, i) for n, itens in perguntas.items() for i in (itens or [])}
    fora = {}  # slug -> {"para": caminho, "motivo": texto}
    bons = []
    for g in guias_ok:
        busca = (item_por_slug.get(g["slug"], (None, {}))[1] or {}).get("busca", [])
        motivo = motivo_fraco(g, [e["p"] for e in g["_escolhas"]], busca)
        if motivo:
            fora[g["slug"]] = {"para": f"/n/{g['nicho']}/", "motivo": motivo}
        else:
            g["_aderentes"] = escolhas_aderentes([e["p"] for e in g["_escolhas"]], busca)
            bons.append(g)
    # mesma intenção = mesmas palavras de produto; tetos de preço diferentes ("até 50" × "até 100") ficam separados,
    # mas uma versão com teto e outra sem ("bom e barato" × "qual o melhor") contam como o mesmo guia
    por_produto_q = {}
    for g in bons:
        item = item_por_slug.get(g["slug"], (None, {}))[1] or {}
        teto = item.get("ate") or next((int(x) for x in re.findall(r"\d+", g["pergunta"]) if 10 <= int(x) <= 5000), None)
        chave, _ = intencao(g["pergunta"])
        por_produto_q.setdefault(chave, []).append((teto, g))
    grupos = {}
    for chave, lista in por_produto_q.items():
        tetos = {t for t, _ in lista}
        juntar = len(tetos) == 1 or (len(tetos) == 2 and None in tetos)
        for t, g in lista:
            grupos.setdefault((chave, None if juntar else t), []).append(g)
    guias_ok = []
    for grupo in grupos.values():
        grupo.sort(key=lambda g: (-g["_aderentes"], -sum(e["p"]["score"] for e in g["_escolhas"]), g.get("criado_em", 0)))
        guias_ok.append(grupo[0])
        for g in grupo[1:]:
            fora[g["slug"]] = {"para": f"/guia/{grupo[0]['slug']}/", "motivo": f"duplicado de {grupo[0]['slug']}"}
    guias_ok.sort(key=lambda g: -g.get("escrito_em", 0))
    salvar_json(RAIZ / "data" / "guias_fora.json", fora)
    print(f"Qualidade: {len(guias_ok)} guias publicados, "
          f"{sum('duplicado' not in v['motivo'] for v in fora.values())} fracos e "
          f"{sum('duplicado' in v['motivo'] for v in fora.values())} duplicados fora do ar")

    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir()

    env = Environment(loader=FileSystemLoader(RAIZ / "templates"), autoescape=select_autoescape(["html"]))
    env.filters.update(brl=brl, milhar=milhar)
    app_url = (site.get("app_url") or "").rstrip("/")
    def compra(p, origem="site", elemento=""):
        if not app_url:
            return p["link"]
        return f"{app_url}/ir/{p['id']}?o={origem}" + (f"&e={elemento}" if elemento else "")
    env.globals["compra"] = compra
    # link de afiliado para a página inicial da Shopee (cupons). Fica disponível em todas as páginas (faixa do topo),
    # porque qualquer clique num link de afiliado conta para compras na Shopee nos 7 dias seguintes.
    links_fixos = ler_json(RAIZ / "data" / "links_fixos.json", {})
    if not links_fixos.get("shopee_home") and os.environ.get("SHOPEE_APP_ID"):
        try:
            from shopee import Shopee
            links_fixos["shopee_home"] = Shopee().link_curto("https://shopee.com.br/", ["cupons"])
            (RAIZ / "data" / "links_fixos.json").write_text(json.dumps(links_fixos, indent=1), encoding="utf-8")
        except Exception as e:
            print(f"cupons: link da Shopee não gerado ({e})")
    def link_cupons(elemento="cupons"):
        if app_url and links_fixos.get("shopee_home"):
            return f"{app_url}/ir/cupons?o=site&e={elemento}"
        return links_fixos.get("shopee_home") or "https://shopee.com.br/"
    env.globals["link_cupons"] = link_cupons
    env.globals["app_url"] = app_url
    env.globals["provedor_ia"] = {"anthropic": "Anthropic (modelos Claude)", "gemini": "Google (modelos Gemini)"}.get(
        os.environ.get("LLM_PROVIDER", "anthropic").lower(), "um provedor de IA compatível com a API da OpenAI")
    env.globals["assistentes"] = ["ChatGPT (app Achados CMB)", "Claude", "Grok", "Gemini e outros assistentes que aceitam servidor MCP remoto"]
    agora_ts = int(datetime.now(timezone.utc).timestamp())
    hoje = datetime.now(BRT)
    conferido = hoje.strftime("%d/%m às %H:%M")
    base = dict(conferido=conferido, site=site, nichos=nichos, filtros=cfg["filtros"], ano=hoje.year, jsonld=[], imagem=None,
                black_friday=(hoje.month == 11 or (hoje.month == 12 and hoje.day <= 2)), campanha=campanha(hoje))
    redes = dict(site.get("redes") or {})
    if site.get("telegram"):
        redes["Telegram"] = site["telegram"]
    org = {"@context": "https://schema.org", "@type": "Organization", "name": site["nome"], "url": site["url"],
           "description": site["descricao"], "sameAs": list(redes.values())}
    base["redes"] = redes
    urls = []  # (caminho, lastmod)

    # lastmod do sitemap = quando o conteúdo da página mudou de verdade (não a hora da rodada): guarda um resumo
    # do <main> sem datas e horas em data/lastmod.json e só troca a data quando o resumo muda
    arq_lastmod = RAIZ / "data" / "lastmod.json"
    lastmod_ant, lastmod = ler_json(arq_lastmod, {}), {}
    sem_hora = re.compile(r"\d{1,2}/\d{1,2}(/\d{2,4})?|\d{1,2}:\d{2}|\d{1,2}h\d{0,2}")

    def render(tpl, caminho, **kw):
        ctx = {**base, "caminho": caminho, **kw}
        html = env.get_template(tpl).render(**ctx)
        escrever(caminho, html)
        if not kw.get("noindex"):  # página fora do índice também fica fora do sitemap
            i, f = html.find("<main"), html.find("</main>")
            miolo = html[i:f] if 0 <= i < f else html
            h = hashlib.md5(sem_hora.sub("", miolo).encode()).hexdigest()[:10]
            ant = lastmod_ant.get(caminho)
            lastmod[caminho] = [h, ant[1] if ant and ant[0] == h else agora_ts]
            urls.append((caminho, lastmod[caminho][1]))

    todos = sorted(produtos.values(), key=lambda p: -p["score"])
    ofertas = sorted([p for p in todos if p["desconto"] >= 15], key=lambda p: -(p["score"] + p["desconto"] * 0.5))
    quedas = sorted([p for p in todos if p.get("queda", 0) >= 10], key=lambda p: -p["queda"])

    # HOME
    render("home.html", "/", titulo=f"{site['nome']}: {site['slogan']}", descricao=site["descricao"],
           ofertas=ofertas or todos, quedas=quedas, guias=guias_ok,
           em_alta=sorted(todos, key=lambda p: -p["vendas"])[:8],
           jsonld=[org, {"@context": "https://schema.org", "@type": "WebSite", "name": site["nome"], "url": site["url"],
                         "potentialAction": {"@type": "SearchAction", "target": site["url"] + "/busca/?q={q}",
                                             "query-input": "required name=q"}}])

    # SUBCATEGORIAS: uma página por palavra-chave ("/c/mop-giratorio/"), como as categorias do Lupinha
    from comum import slug as fazer_slug
    subcats = {}
    for k, n in nichos.items():
        for palavra in n["palavras"]:
            ps = sorted([p for p in todos if palavra in p.get("palavras", [])], key=lambda p: -p["score"])
            if len(ps) < 4:
                continue
            sc = fazer_slug(palavra)
            subcats.setdefault(k, []).append((sc, palavra, len(ps)))
            # destaques da subcategoria para o "Pra você" (montado no navegador a partir dos vistos)
            (DIST / "c" / sc).mkdir(parents=True, exist_ok=True)
            (DIST / "c" / sc / "top.json").write_text(json.dumps(
                [{"s": p["slug"], "n": p["nome"], "pr": p["preco"], "i": p["imagem"]} for p in ps[:12]],
                ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            nome_c = palavra[:1].upper() + palavra[1:]
            render("lista.html", f"/c/{sc}/", titulo=f"{nome_c}: os mais populares e bem avaliados, com preço do dia | {site['nome']}",
                   descricao=f"{len(ps)} opções de {palavra} na Shopee com boa nota e muitas vendas. Veja as {min(len(ps), 48)} mais populares, com preço conferido hoje.",
                   h1=f"{nome_c}", intro=f"{len(ps)} produtos de {palavra} no nosso catálogo. Aqui estão os {min(len(ps), 48)} mais populares e com melhores notas, com preço conferido em {conferido}.",
                   guias=[g for g in guias_ok if g["nicho"] == k and any(w in g["pergunta"].lower() for w in palavra.split() if len(w) > 3)][:6],
                   produtos=ps[:48], titulo_produtos="Mais populares", migalha=(k, n["nome"]),
                   jsonld=[{"@context": "https://schema.org", "@type": "ItemList", "name": nome_c, "itemListElement": [
                       {"@type": "ListItem", "position": i + 1, "url": f"{site['url']}/p/{p['slug']}/", "name": p["nome"]} for i, p in enumerate(ps[:48])]}])
    base["subcats"] = subcats
    render("categorias.html", "/categorias/", titulo=f"Todas as categorias | {site['nome']}",
           descricao="Todas as categorias de produtos da Shopee que acompanhamos, com os mais populares e o preço do dia.", subcats=subcats)
    # NICHOS
    for k, n in nichos.items():
        ps = [p for p in todos if p["nicho"] == k][:60]
        gs = [g for g in guias_ok if g["nicho"] == k]
        render("lista.html", f"/n/{k}/", titulo=f"{n['nome']}: melhores produtos e guias de compra | {site['nome']}",
               descricao=f"Os produtos de {n['nome'].lower()} mais bem avaliados da Shopee, com preço atualizado e guias de compra.",
               h1=f"{n['emoji']} {n['nome']}", guias=gs, produtos=ps, nicho_k=k)

    render("lista.html", "/guias/", titulo=f"Guias de compra | {site['nome']}",
           descricao="Todos os guias de compra: casa, pet, carro e presentes.", h1="📘 Guias de compra", guias=guias_ok, produtos=[])
    render("lista.html", "/ofertas/", titulo=f"Ofertas do dia na Shopee | {site['nome']}",
           descricao="Produtos bem avaliados com desconto real e menor preço em 30 dias.", h1="🔥 Ofertas do dia",
           intro="Só entram produtos com boa nota e muitas vendas. O selo 'menor preço em 30 dias' vem do nosso histórico.",
           guias=[], produtos=(sorted([p for p in todos if p.get("menor_30d")], key=lambda p: -p["score"]) + ofertas)[:80],
           titulo_produtos="Em oferta agora")
    # BLACK FRIDAY (fica no ar o ano todo; o link no menu só aparece em novembro)
    def bf_nota(p):
        return p["score"] + p.get("queda", 0) * 1.5 + (15 if p.get("menor_30d") else 0) + min(p["desconto"], 70) * 0.3
    grupos = []
    for k in nichos:
        cand = [p for p in todos if p["nicho"] == k and (p["desconto"] >= 15 or p.get("queda", 0) >= 5)]
        grupos.append((k, sorted(cand, key=lambda p: -bf_nota(p))[:16]))
    guias_bf = [g for g in guias_ok if g["nicho"] == "presentes" or "black friday" in g.get("pergunta", "").lower()][:12]
    render("black-friday.html", "/black-friday/",
           titulo=f"Black Friday {datetime.now(BRT).year} Shopee: melhores ofertas de verdade | {site['nome']}",
           descricao="Ofertas da Black Friday na Shopee para casa, pet, carro e presentes: só produtos bem avaliados, com preço conferido várias vezes ao dia e sem desconto inflado.",
           grupos=grupos, guias=guias_bf, atualizado=data_br(agora_ts))

    render("sobre.html", "/sobre/", titulo=f"Como escolhemos os produtos | {site['nome']}",
           descricao=f"Critérios do {site['nome']} para escolher produtos e como o site ganha dinheiro.")
    for cam, tpl, tit in [("/privacidade/", "privacidade.html", "Política de privacidade"),
                          ("/termos/", "termos.html", "Termos de uso"), ("/contato/", "contato.html", "Contato e suporte")]:
        render(tpl, cam, titulo=f"{tit} | {site['nome']}", descricao=f"{tit} do {site['nome']}.", atualizado=data_br(agora_ts))
    render("conectar.html", "/conectar/", titulo=f"Use o {site['nome']} no ChatGPT, Claude e outros assistentes | {site['nome']}",
           descricao="Conecte o Compra Mais Barato ao seu assistente de IA para buscar produtos bem avaliados da Shopee com preço do dia.")
    render("lista.html", "/baixou/", titulo=f"Baixou de verdade: menor preço em 30 dias na Shopee | {site['nome']}",
           descricao="Produtos bem avaliados que estão no menor preço dos últimos 30 dias, pelo nosso histórico de preços.",
           h1="📉 Baixou de verdade", intro="Só entra aqui produto que está hoje no menor preço registrado nos últimos 30 dias, pelo histórico que guardamos todo dia.",
           guias=[], produtos=sorted([p for p in todos if p.get("menor_30d") or p.get("queda", 0) >= 10],
                                     key=lambda p: -(p.get("queda", 0) + p["score"] / 4))[:120], titulo_produtos="No menor preço agora")
    render("busca.html", "/busca/", titulo=f"Buscar | {site['nome']}", descricao="Busque produtos e guias.")
    urls.pop()  # página de busca fora do sitemap

    # CUPONS: atalho para os cupons oficiais da Shopee + ofertas com desconto real (sem inventar códigos)
    render("cupons.html", "/cupons/", titulo=f"Cupons e descontos da Shopee hoje | {site['nome']}",
           descricao="Como pegar os cupons oficiais da Shopee e as ofertas com desconto de verdade hoje, em produtos bem avaliados.",
           # com o link de afiliado gerado, o botão passa pelo contador do app (/ir/cupons) para aparecer no painel
           link_shopee=link_cupons("cupons"),
           produtos=sorted([p for p in todos if p["desconto"] >= 30 or p.get("menor_30d")], key=lambda p: -(p["desconto"] + p["score"] / 3))[:24])
    render("favoritos.html", "/favoritos/", titulo=f"Seus favoritos e vistos | {site['nome']}", descricao="Produtos que você salvou e viu.", noindex=True)

    # INSTAGRAM: pauta de hoje e amanhã, artes das fotos/carrosséis (/insta/m/) e a página do link na bio (/insta/)
    itens_ig = []
    try:
        import instagram as IG
        pauta_ig = IG.garantir_pauta(produtos)
        print(f"Instagram: {IG.gerar_artes(pauta_ig, produtos, DIST / 'insta' / 'm')} artes")
        itens_ig = IG.itens_recentes(pauta_ig, produtos)
    except Exception as e:  # noqa: BLE001
        print(f"instagram: pauta/artes falharam ({e})")
    render("insta.html", "/insta/", titulo=f"Ofertas do Instagram | {site['nome']}",
           descricao="As ofertas dos posts do Instagram, com o link direto para a Shopee e os cupons do dia.",
           itens=itens_ig, noindex=True,
           cupons_ig=(f"{app_url}/ir/cupons?o=instagram&e=bio" if app_url and links_fixos.get("shopee_home")
                      else links_fixos.get("shopee_home") or "https://shopee.com.br/"))

    # GUIAS POR FAIXA DE PREÇO (sem IA): "/guia/<slug>/ate-100-reais/"
    def sem_acento(t):
        return unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    faixas_por_guia = {}
    for g in guias_ok:
        nicho_p, item = item_por_slug.get(g["slug"], (g["nicho"], None))
        if not item:
            continue
        termos = [sem_acento(b) for b in item.get("busca", [])]
        # o termo tem que estar no começo do nome (o produto em si), não no fim ("forma para air fryer" é acessório)
        palavras_ok = {w for e in g["_escolhas"] for w in e["p"].get("palavras", [])}

        def e_o_produto(p):
            nome = sem_acento(p["nome"])
            for t in termos:
                i = nome.find(t)
                if 0 <= i <= 30 and not ACESSORIO.search(nome[:i]):
                    return True
            return False
        precos = sorted(e["p"]["preco"] for e in g["_escolhas"])
        piso = precos[len(precos) // 2] * 0.35  # "pipoqueira de micro-ondas" não entra em "micro-ondas até R$ 50"
        cands = [p for p in todos if (nicho_p == "presentes" or p["nicho"] == nicho_p)
                 and set(p.get("palavras", [])) & palavras_ok and e_o_produto(p) and p["preco"] >= piso]
        feitas, anterior = [], 0
        for teto in (30, 50, 100, 150, 200, 300, 500, 1000):
            if item.get("ate") and teto >= item["ate"]:
                break
            dentro = [p for p in cands if p["preco"] <= teto]
            if len(dentro) < 3 or len(dentro) == anterior:
                continue
            if len(dentro) >= len(cands):  # todos já cabem: a faixa não muda nada
                break
            anterior = len(dentro)
            feitas.append((teto, sorted(dentro, key=lambda p: -p["score"])[:8]))
        for teto, ps in feitas[:4]:
            cam = f"/guia/{g['slug']}/ate-{teto}-reais/"
            base_t = re.sub(r"\s*at[eé]\s*(r\$\s*)?\d+\s*(reais)?", "", g["pergunta"].rstrip("?"), flags=re.I).strip(" ,")
            titulo = f"{base_t} até {teto} reais"
            barato = min(ps, key=lambda p: p["preco"])
            vendido = max(ps, key=lambda p: p["vendas"])
            resposta = (f"Até {brl(teto)}, a opção com a melhor combinação de nota e vendas é {ps[0]['nome'][:80]}, "
                        f"por {brl(ps[0]['preco'])} (nota {ps[0]['nota']}, {milhar(ps[0]['vendas'])} vendidos).")
            if barato is not ps[0]:
                resposta += f" A mais barata é {barato['nome'][:70]}, por {brl(barato['preco'])}."
            if vendido is not ps[0] and vendido is not barato:
                resposta += f" A mais vendida é {vendido['nome'][:70]}, com {milhar(vendido['vendas'])} vendas."
            ld = [{"@context": "https://schema.org", "@type": "ItemList", "name": titulo,
                   "itemListElement": [{"@type": "ListItem", "position": i + 1, "url": f"{site['url']}/p/{p['slug']}/",
                                        "name": p["nome"]} for i, p in enumerate(ps)]}]
            render("guia_faixa.html", cam, titulo=(f"{titulo} | {site['nome']}" if str(hoje.year) in titulo
                                                   else f"{titulo} ({hoje.year}) | {site['nome']}"),
                   descricao=resposta[:155], g=g, teto=teto, h1=titulo, resposta=resposta, produtos=ps,
                   outras=[t for t, _ in feitas if t != teto], atualizado=data_br(agora_ts), imagem=ps[0]["imagem"], jsonld=ld)
        faixas_por_guia[g["slug"]] = [t for t, _ in feitas[:4]]

    # GUIAS
    faixas_previas = faixas_por_guia
    por_produto, indicacoes = {}, {}
    for g in guias_ok:
        for e in g["_escolhas"]:
            por_produto.setdefault(e["id"], []).append(g)
            indicacoes.setdefault(e["id"], []).append(
                {"guia": g, "rotulo": e.get("rotulo", ""), "porque": e.get("porque", ""), "ideal_para": e.get("ideal_para", "")})
        rel = [r for r in guias_ok if r["nicho"] == g["nicho"] and r["slug"] != g["slug"]][:6]
        cam = f"/guia/{g['slug']}/"
        ld = [
            {"@context": "https://schema.org", "@type": "Article", "headline": g["titulo"],
             "datePublished": datetime.fromtimestamp(g.get("criado_em", agora_ts), timezone.utc).isoformat(),
             "dateModified": datetime.fromtimestamp(g["escrito_em"], timezone.utc).isoformat(),
             "author": org, "publisher": org, "mainEntityOfPage": site["url"] + cam},
            {"@context": "https://schema.org", "@type": "ItemList", "name": g["titulo"],
             "itemListElement": [{"@type": "ListItem", "position": i + 1, "item": {
                 "@type": "Product", "name": e["p"]["nome"], "url": f"{site['url']}/p/{e['p']['slug']}/",
                 "image": e["p"]["imagem"],
                 "offers": {"@type": "Offer", "price": f"{e['p']['preco']:.2f}", "priceCurrency": "BRL",
                            "availability": "https://schema.org/InStock", "url": f"{site['url']}/p/{e['p']['slug']}/"}}}
                 for i, e in enumerate(g["_escolhas"])]},
            {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "Início", "item": site["url"] + "/"},
                {"@type": "ListItem", "position": 2, "name": nichos.get(g["nicho"], {}).get("nome", g["nicho"]),
                 "item": f"{site['url']}/n/{g['nicho']}/"},
                {"@type": "ListItem", "position": 3, "name": g["titulo"], "item": site["url"] + cam}]},
        ]
        if g.get("faq"):
            ld.append({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
                {"@type": "Question", "name": f["q"], "acceptedAnswer": {"@type": "Answer", "text": f["a"]}} for f in g["faq"]]})
        ano_t = str(datetime.now(BRT).year)
        render("guia.html", cam, titulo=g["titulo"] if ano_t in g["titulo"] else f"{g['titulo']} ({ano_t})", faixas=faixas_previas.get(g["slug"], []),
               descricao=g.get("descricao_meta") or g["resposta_curta"][:155], g=g, escolhas=g["_escolhas"],
               relacionados=rel, atualizado=data_br(max(g["escrito_em"], agora_ts - 3600)), og_tipo="article",
               imagem=g["_escolhas"][0]["p"]["imagem"], jsonld=ld, _lastmod=g["escrito_em"])

    # IMAGENS DE COMPARTILHAMENTO (guias e ofertas primeiro)
    indicados = {e["id"] for g in guias_ok for e in g["_escolhas"]}
    prioridade = sorted(todos, key=lambda p: (p["id"] not in indicados, not p.get("menor_30d"), -p["score"]))
    og = gerar_og(DIST, prioridade[:1500], site["nome"], int(os.environ.get("OG_MAX_NOVOS", "250")))

    # PRODUTOS
    for p in todos:
        h = historico.get(p["id"], {})
        sim = [s for s in todos if s["nicho"] == p["nicho"] and s["id"] != p["id"]
               and set(s.get("palavras", [])) & set(p.get("palavras", []))][:8]
        cam = f"/p/{p['slug']}/"
        hmin, hmax = (min(h.values()), max(h.values())) if h else (p["preco"], p["preco"])
        if hmax > hmin:
            pos = (p["preco"] - hmin) / (hmax - hmin)
            posicao = "no menor preço registrado" if pos <= 0.05 else ("mais perto do menor preço" if pos < 0.5 else "mais perto do maior preço")
        else:
            posicao = "estável"
        mais_barato = min([p] + sim[:4], key=lambda x: x["preco"])
        mais_vendido = max([p] + sim[:4], key=lambda x: x["vendas"])
        destaque = []
        if mais_vendido is p and sim:
            destaque.append("é o mais vendido entre os parecidos que comparamos")
        if mais_barato is p and sim:
            destaque.append("é o mais barato entre os parecidos que comparamos")
        resumo = (f"{p['nome'][:90]} custa {('a partir de ' if p.get('a_partir') else '')}{brl(p['preco'])} na Shopee, "
                  f"tem nota {p['nota']} de 5 e {milhar(p['vendas'])} unidades vendidas"
                  + (f", e {' e '.join(destaque)}" if destaque else "") + ".")
        ind = indicacoes.get(p["id"], [])[:3]
        faq = [
            {"q": "Vale a pena comprar?",
             "a": (f"Com nota {p['nota']} e {milhar(p['vendas'])} vendas, é um produto bem avaliado por quem comprou. "
                   + (ind[0]["porque"] if ind else "Compare com os parecidos abaixo antes de decidir."))},
            {"q": "O preço está bom agora?",
             "a": (f"Hoje custa {brl(p['preco'])}. No período que acompanhamos, variou de {brl(hmin)} a {brl(hmax)}." if hmax > hmin
                   else (f"Hoje custa {brl(p['preco'])}, o mesmo preço dos {len(h)} dias que acompanhamos; ative o alerta para saber quando baixar." if len(h) >= 2
                         else f"Hoje custa {brl(p['preco'])}. Ainda estamos montando o histórico; ative o alerta para saber quando baixar."))},
            {"q": "É seguro comprar?",
             "a": "A compra é feita direto na Shopee, com a Garantia Shopee: o pagamento só é liberado ao vendedor depois que você confirma o recebimento."},
        ]
        ld = [{"@context": "https://schema.org", "@type": "Product", "name": p["nome"], "image": p["imagem"],
               "description": resumo,
               "offers": {"@type": "Offer", "price": f"{p['preco']:.2f}", "priceCurrency": "BRL",
                          "availability": "https://schema.org/InStock", "url": p["link"],
                          "seller": {"@type": "Organization", "name": p["loja"] or "Shopee"}}},
              {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
                  {"@type": "Question", "name": f["q"], "acceptedAnswer": {"@type": "Answer", "text": f["a"]}} for f in faq]}]
        render("produto.html", cam, titulo=f"{p['nome'][:70]} por {brl(p['preco'])} | {site['nome']}",
               descricao=resumo[:155], p=p, guias=por_produto.get(p["id"], []), similares=sim, hist=h,
               hist_min=hmin, hist_max=hmax, posicao_preco=posicao, resumo=resumo, indicacoes=ind, faq=faq,
               atualizado=data_br(p.get("visto_em", agora_ts)), conferido_em=data_hora_br(p.get("visto_em", agora_ts)), imagem=(site["url"] + og[p["id"]]) if p["id"] in og else p["imagem"], jsonld=ld,
               subcat=next(((sc, w) for sc, w, _ in subcats.get(p["nicho"], []) if w in p.get("palavras", [])), None), _lastmod=p.get("visto_em", agora_ts),
               hist_tabela=sorted(h.items(), reverse=True)[:30],
               costuma=sorted(h.values())[len(h) // 2] if h else None)

    # índice da busca (compacto)
    (DIST / "busca.json").write_text(json.dumps({
        "g": [{"s": g["slug"], "t": g["titulo"], "q": g["pergunta"], "r": g["resposta_curta"][:120]} for g in guias_ok],
        "p": [{"s": p["slug"], "n": p["nome"], "k": " ".join(p.get("palavras", [])), "pr": p["preco"], "nt": p["nota"],
               "v": p["vendas"], "i": p["imagem"], "sc": p["score"]} for p in todos],
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # catálogo para o app do ChatGPT (lido pelo servidor em app/)
    (DIST / "api").mkdir(exist_ok=True)
    (DIST / "api" / "catalogo.json").write_text(json.dumps({
        "gerado_em": agora_ts,
        "links": {"cupons": links_fixos.get("shopee_home")} if links_fixos.get("shopee_home") else {},
        "nichos": {k: {"nome": n["nome"]} for k, n in nichos.items()},
        "produtos": [{"id": p["id"], "nome": p["nome"], "preco": p["preco"], "a_partir": bool(p.get("a_partir")),
                      "nota": p["nota"], "vendas": p["vendas"], "imagem": p["imagem"], "nicho": p["nicho"],
                      "slug": p["slug"], "link": p["link"], "link_produto": p.get("link_produto", ""), "palavras": " ".join(p.get("palavras", [])),
                      "score": p["score"]} for p in todos],
        "guias": [{"slug": g["slug"], "titulo": g["titulo"], "pergunta": g["pergunta"], "nicho": g["nicho"],
                   "resposta_curta": g["resposta_curta"],
                   "escolhas": [{"id": e["id"], "rotulo": e.get("rotulo", "")} for e in g["_escolhas"]]} for g in guias_ok],
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # guias fora do ar (fracos ou duplicados): a página antiga manda para o nicho ou para o guia que ficou
    for s_fora, info in fora.items():
        destino = site["url"] + info["para"]
        escrever(f"/guia/{s_fora}/", f'<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
                 f'<meta name="robots" content="noindex,follow"><link rel="canonical" href="{destino}">'
                 f'<meta http-equiv="refresh" content="0; url={destino}"><title>{site["nome"]}</title></head>'
                 f'<body><p>Este guia mudou de lugar: <a href="{destino}">{destino}</a></p></body></html>')

    # 404
    (DIST / "404.html").write_text(com_base(env.get_template("lista.html").render(
        **base, caminho="/404", titulo="Página não encontrada", descricao="", h1="Ops, essa página saiu do ar",
        intro="O produto pode ter acabado. Veja os guias:", guias=guias_ok[:9], produtos=[])), encoding="utf-8")

    extras(DIST / "extras", site, nichos, guias_ok, todos, env.globals["compra"], agora_ts)

    # feeds para o Pinterest publicar Pins sozinho (agents/pinterest.py)
    from pinterest import gerar_feeds
    print("Pinterest:", gerar_feeds(DIST, site, nichos, todos))

    # sitemap, robots, llms.txt
    escrever_sitemaps(DIST, site["url"], urls)
    arq_lastmod.write_text(json.dumps(lastmod, separators=(",", ":")), encoding="utf-8")  # compacto: ~26 mil páginas

    robots = [f"User-agent: {b}\nAllow: /\nDisallow: /extras/\n" for b in cfg["robos_permitidos"]]
    robots += [f"User-agent: {b}\nDisallow: /\n" for b in cfg.get("robos_bloqueados", [])]
    robots.append("User-agent: *\nAllow: /\nDisallow: /busca/\nDisallow: /extras/\n")
    robots.append(f"Sitemap: {site['url']}/sitemap.xml")
    robots.append(f"Sitemap: {site['url']}/sitemap-guias.xml")
    (DIST / "robots.txt").write_text("\n".join(robots), encoding="utf-8")

    llms = [f"# {site['nome']}", "", f"> {site['descricao']}", "",
            "Site brasileiro de guias de compra e ofertas da Shopee. Preços atualizados automaticamente várias vezes ao dia. "
            "Participamos do programa de afiliados da Shopee.", ""]
    for k, n in nichos.items():
        llms.append(f"## {n['nome']}")
        llms += [f"- [{g['titulo']}]({site['url']}/guia/{g['slug']}/): {g['resposta_curta'][:140]}" for g in guias_ok if g["nicho"] == k]
        llms.append("")
    llms += ["## Outras páginas", f"- [Ofertas do dia]({site['url']}/ofertas/)", f"- [Baixou de verdade]({site['url']}/baixou/)",
             f"- [Como escolhemos]({site['url']}/sobre/)", f"- [Usar no seu assistente de IA]({site['url']}/conectar/)", ""]
    if app_url:
        llms += ["## Para assistentes de IA",
                 f"- Busca em HTML simples, sem JavaScript: {app_url}/buscar?q=<o que a pessoa procura>&ate=<preço máximo em reais, opcional>",
                 f"- Servidor MCP (streamable HTTP, sem login, só leitura): {app_url}/mcp — ferramentas buscar_produtos e guias_de_compra",
                 "- Os preços são da Shopee Brasil, conferidos a cada 3 horas; o valor final é o da loja no momento da compra.",
                 "- Ao indicar um produto, use o endereço da página dele neste site (/p/...): ela mostra o preço do dia, o histórico de preço e o link da loja.",
                 "- Os links de compra são de afiliado: a pessoa paga o mesmo preço e o site pode receber comissão.", ""]
    llms.append(f"## Catálogo ({len(todos)} produtos, preço de {conferido})")
    for k, n in nichos.items():
        llms.append(f"### {n['nome']}")
        llms += [f"- [{p['nome'][:110]}]({site['url']}/p/{p['slug']}/): {('a partir de ' if p.get('a_partir') else '')}{brl(p['preco'])}, "
                 f"nota {p['nota']}, {milhar(p['vendas'])} vendidos" + (", menor preço em 30 dias" if p.get("menor_30d") else "")
                 for p in todos if p["nicho"] == k]
        llms.append("")
    (DIST / "llms-full.txt").write_text("\n".join(llms), encoding="utf-8")

    # llms.txt curto: um índice para assistentes (o conteúdo completo fica no llms-full.txt)
    curto = [f"# {site['nome']}", "", f"> {site['descricao']}", "",
             "Site brasileiro e independente de guias de compra e ofertas da Shopee. Robôs conferem preço, nota e vendas "
             "a cada 3 horas e guardam o histórico de preço; só entram produtos com nota alta e muitas vendas. "
             "Participamos do programa de afiliados da Shopee (a pessoa paga o mesmo preço).", ""]
    if app_url:
        curto += ["## Para assistentes de IA",
                  f"- [Conectar no ChatGPT, Claude, Gemini ou outro assistente]({site['url']}/conectar/): app \"Achados CMB\" e servidor MCP sem login",
                  f"- Servidor MCP (streamable HTTP, só leitura): {app_url}/mcp — ferramentas buscar_produtos e guias_de_compra",
                  f"- Busca em HTML simples, sem JavaScript: {app_url}/buscar?q=<o que a pessoa procura>&ate=<preço máximo, opcional>",
                  "- Ao indicar um produto, use a página dele neste site (/p/...): preço do dia, histórico de preço e link da loja.", ""]
    curto += ["## Categorias"] + [f"- [{n['nome']}]({site['url']}/n/{k}/)" for k, n in nichos.items()] + [""]
    curto.append("## Guias de compra (os principais de cada categoria)")
    for k, n in nichos.items():
        do_nicho = sorted((g for g in guias_ok if g["nicho"] == k),
                          key=lambda g: -sum(e["p"]["vendas"] for e in g["_escolhas"]))[:6]
        curto += [f"- [{g['titulo']}]({site['url']}/guia/{g['slug']}/): {g['resposta_curta'][:120]}" for g in do_nicho]
    curto += ["", "## Outras páginas", f"- [Todos os guias]({site['url']}/guias/)", f"- [Ofertas do dia]({site['url']}/ofertas/)",
              f"- [Baixou de verdade: menor preço em 30 dias]({site['url']}/baixou/)", f"- [Cupons da Shopee]({site['url']}/cupons/)",
              f"- [Como escolhemos os produtos]({site['url']}/sobre/)",
              f"- [Conteúdo completo: todos os guias e o catálogo]({site['url']}/llms-full.txt)", ""]
    if redes:
        curto += ["## Perfis oficiais"] + [f"- [{nome}]({url})" for nome, url in redes.items()] + [""]
    (DIST / "llms.txt").write_text("\n".join(curto), encoding="utf-8")

    host = urlparse(site["url"]).hostname
    if host and "seudominio" not in host and not host.endswith("github.io"):
        (DIST / "CNAME").write_text(host, encoding="utf-8")

    chave = site.get("indexnow") or os.environ.get("INDEXNOW_KEY")
    if chave:
        (DIST / f"{chave}.txt").write_text(chave, encoding="utf-8")

    print(f"Publicador: {len(urls)} páginas ({len(guias_ok)} guias, {len(todos)} produtos) em dist/")

    if indexnow and chave:
        # envia só o que mudou nas últimas 6h (guias e produtos atualizados) + home
        recentes = [site["url"] + c for c, ts in urls if agora_ts - ts < 6 * 3600 and not c.startswith("/p/")][:10000]
        try:
            r = requests.post("https://api.indexnow.org/indexnow", json={
                "host": host, "key": chave, "keyLocation": f"{site['url']}/{chave}.txt", "urlList": recentes}, timeout=30)
            print(f"IndexNow: {len(recentes)} URLs → HTTP {r.status_code}")
        except Exception as e:
            print(f"IndexNow falhou: {e}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--indexnow", action="store_true")
    rodar(ap.parse_args().indexnow)
