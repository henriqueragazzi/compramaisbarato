"""AGENTE 13 — Pinterest automático por RSS (sem IA, grátis, sem chave de API).

O publicador gera um feed por nicho em /feeds/pinterest-<nicho>.xml com as melhores ofertas (foto, nome, preço).
No Pinterest (conta comercial, grátis): Configurações → Criação de Pins em massa → Publicação automática →
colar o endereço do feed e escolher a pasta. O Pinterest cria os Pins sozinho quando entram produtos novos
(até 200 por dia) e cada Pin leva para a página do produto no site, onde fica o botão de compra.
"""
from datetime import datetime, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape

POR_FEED = 50


def brl(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def descricao(p, nicho_nome):
    partes = [f"{p['nome'][:200]}.", f"Por {'a partir de ' if p.get('a_partir') else ''}{brl(p['preco'])}"
              + (f" ({p['desconto']}% off)" if p.get("desconto") else "") + "."]
    if p.get("menor_30d"):
        partes.append("Menor preço dos últimos 30 dias.")
    if p.get("nota"):
        vendas = f"{p['vendas']:,}".replace(",", ".") if p.get("vendas") else ""
        partes.append(f"Nota {p['nota']}" + (f", {vendas} vendidos" if vendas else "") + " na Shopee.")
    partes.append(f"Mais achados de {nicho_nome.lower()} com preço conferido no Compra Mais Barato.")
    return " ".join(partes)[:480]


def gerar_feeds(dist, site, nichos, produtos):
    """Escreve dist/feeds/pinterest-<nicho>.xml e devolve {nicho: quantidade}."""
    pasta = dist / "feeds"
    pasta.mkdir(parents=True, exist_ok=True)
    base = site["url"].rstrip("/")
    feitos = {}
    for chave, n in nichos.items():
        nome = n.get("nome", chave)
        do_nicho = [p for p in produtos if p.get("nicho") == chave and p.get("imagem") and p.get("slug")]
        # ofertas boas primeiro; entre elas, as mais novas no catálogo aparecem como Pins novos
        do_nicho.sort(key=lambda p: -(p["score"] + (8 if p.get("menor_30d") else 0) + min(p.get("desconto") or 0, 50) * 0.2))
        do_nicho = sorted(do_nicho[:POR_FEED], key=lambda p: -(p.get("primeira_vez") or 0))
        itens = []
        for p in do_nicho:
            quando = datetime.fromtimestamp(p.get("primeira_vez") or p.get("visto_em") or 0, timezone.utc)
            link = f"{base}/p/{p['slug']}/?utm_source=pinterest&utm_medium=pin"
            titulo = f"{p['nome'][:85]} — {brl(p['preco'])}"
            itens.append(
                "<item>"
                f"<title>{escape(titulo)}</title>"
                f"<link>{escape(link)}</link>"
                f"<guid isPermaLink=\"false\">cmb-{escape(str(p['id']))}</guid>"
                f"<pubDate>{format_datetime(quando)}</pubDate>"
                f"<description>{escape(descricao(p, nome))}</description>"
                f"<enclosure url=\"{escape(p['imagem'])}\" type=\"image/jpeg\" length=\"0\"/>"
                f"<media:content url=\"{escape(p['imagem'])}\" medium=\"image\"/>"
                "</item>")
        xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>'
               f"<title>{escape(site['nome'])} — {escape(nome)}</title>"
               f"<link>{escape(base)}/</link>"
               f"<description>{escape('Achados da Shopee com preço conferido: ' + nome)}</description>"
               "<language>pt-BR</language>"
               + "".join(itens) + "</channel></rss>")
        (pasta / f"pinterest-{chave}.xml").write_text(xml, encoding="utf-8")
        feitos[chave] = len(itens)
    return feitos
