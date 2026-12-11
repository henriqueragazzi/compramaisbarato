"""AGENTES 10 e 11 — Pesquisadores de perguntas (ChatGPT e Google). Usam o modelo barato 1 vez por rodada.

Os dois procuram o que as pessoas realmente perguntam e ainda não tem guia no site, e acrescentam essas perguntas
em data/perguntas_auto.yaml. O Redator escreve os guias na próxima rodada do robô (perguntas sem guia vão primeiro)
e o Monitor de IA passa a medir se o site é citado nelas.

  chatgpt  O que pedem no ChatGPT: buscas reais feitas no app "Achados CMB" (painel do app, últimos 30 dias)
           e os temas dos guias que o lupinha.com.br tem e nós não (é o site que o ChatGPT mais cita no nicho).
  google   O que buscam no Google: sugestões do autocompletar do Google Brasil ("melhor X", "X vale a pena",
           "qual X comprar"...) para as palavras dos nichos do config.yaml (gira um pedaço da lista a cada rodada).

Só entra pergunta com pelo menos 3 produtos do catálogo para montar o guia, que não repete uma pergunta existente
e que não é de categoria proibida (remédio, arma, adulto, cigarro/vape, aposta).

Segredos: LLM_API_KEY (+ LLM_PROVIDER/LLM_MODEL) e, para o agente chatgpt, PAINEL_SENHA.
Uso:  python agents/pesquisador.py chatgpt --max 8
      python agents/pesquisador.py google --max 8
"""
import argparse
import hashlib
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import urlparse

import requests
import yaml

from comum import PERGUNTAS_AUTO, PRODUTOS, RAIZ, config, ler_json, perguntas, slug
from llm import gerar_json
from redator import candidatos, norm

LUPINHA = "https://lupinha.com.br"
UA = {"User-Agent": "Mozilla/5.0 (compatible; CompraMaisBaratoBot/1.0; +https://www.compramaisbarato.com.br)"}
PROIBIDO = re.compile(r"remedio|medicament|tratamento|emagrec|anabol|arma\b|armas\b|pistola|faca tatica|municao|"
                      r"airsoft|sex|erotic|adult|cigarr|vape|pod descart|narguil|tabaco|aposta|bet\b|cassino", re.I)
INTENCAO = re.compile(r"melhor|vale a pena|qual|barat|bom|boa|comprar|custo beneficio|para presente|ate \d+|"
                      r"recomend|indica|top|preco", re.I)
PADROES_GOOGLE = ["melhor {kw}", "{kw} vale a pena", "qual {kw} comprar", "{kw} bom e barato", "{kw} para"]

SISTEMA = """Você ajuda um site brasileiro de guias de compra (produtos da Shopee) a escolher PERGUNTAS NOVAS para virar guias.
Recebe: (1) o que as pessoas pediram ou buscaram, com a contagem; (2) os nichos do site; (3) as perguntas que já têm guia.
Transforme os pedidos em perguntas naturais, como alguém digitaria no ChatGPT ou no Google, em português do Brasil
(ex.: "Qual a melhor fonte de água para gato silenciosa?", "Violão eletroacústico bom para iniciante até 800 reais").
Regras:
- Uma pergunta por produto/intenção. Junte pedidos parecidos numa pergunta só. Prefira os pedidos mais frequentes.
- NÃO repita nem reformule uma pergunta que já existe (mesmo produto e mesma intenção = já existe).
- Ignore: o que não é produto, serviços, nomes de lojas ou pedidos de "loja oficial", dados pessoais, e categorias
  proibidas (remédios e tratamentos, armas, conteúdo adulto, cigarros e vapes, apostas).
- Sem marca na pergunta, a não ser que a marca seja o próprio pedido de muita gente (ex.: "air fryer Philco vale a pena?").
- "busca": de 1 a 4 termos curtos para achar o produto pelo NOME no catálogo (ex.: ["fonte", "bebedouro"]), sem preço.
- "ate": preço máximo em reais só se o pedido tiver orçamento; senão null.
- "nicho": um dos ids de nicho recebidos.
Responda APENAS com JSON: {"perguntas": [{"pergunta": str, "nicho": str, "busca": [str], "ate": int|null, "de": str}]}
onde "de" é o pedido original que gerou a pergunta."""


# ---------------------------------------------------------------- fontes
def buscas_do_app():
    """Buscas feitas no app do ChatGPT (painel do app, últimos 30 dias)."""
    senha = os.environ.get("PAINEL_SENHA", "").strip()
    app = (config()["site"].get("app_url") or "").rstrip("/")
    if not senha or not app:
        print("::warning::Sem PAINEL_SENHA (ou app_url): buscas do app não lidas.")
        return []
    ck = hashlib.sha256(("painel:" + senha).encode()).hexdigest()
    r = requests.get(f"{app}/painel/dados", cookies={"painel": ck}, timeout=30)
    r.raise_for_status()
    return [(b["consulta"], int(b.get("n") or 1)) for b in r.json().get("buscas") or []]


def temas_lupinha(maximo=150):
    """Temas dos guias do lupinha.com.br, tirados do sitemap (só o endereço das páginas; nada do texto delas)."""
    vistos, temas, fila = set(), [], [f"{LUPINHA}/sitemap.xml"]
    while fila and len(vistos) < 8:
        url = fila.pop(0)
        if url in vistos:
            continue
        vistos.add(url)
        try:
            r = requests.get(url, headers=UA, timeout=30)
            r.raise_for_status()
            raiz = ET.fromstring(r.content)
        except Exception as e:  # noqa: BLE001
            print(f"  (lupinha: {url} não lido: {str(e)[:80]})")
            continue
        for loc in raiz.iter():
            if not loc.tag.endswith("loc") or not loc.text:
                continue
            u = loc.text.strip()
            if u.endswith(".xml"):
                fila.append(u)
                continue
            partes = [p for p in urlparse(u).path.split("/") if p]
            if not partes or partes[0] in ("produto", "p", "loja", "tag", "categoria", "autor"):
                continue
            tema = partes[-1].replace("-", " ")
            if len(tema.split()) >= 3 and not re.search(r"\d{5,}", tema):
                temas.append((tema, 1))
    return temas[:maximo]


def sugestoes_google(palavras, por_rodada=24):
    """Autocompletar do Google Brasil para um pedaço das palavras dos nichos (gira a cada semana)."""
    semana = datetime.now().isocalendar()[1]
    ini = (semana * por_rodada) % max(len(palavras), 1)
    escolhidas = (palavras + palavras)[ini:ini + por_rodada]
    achadas = {}
    for kw in escolhidas:
        for padrao in PADROES_GOOGLE:
            q = padrao.format(kw=kw)
            try:
                r = requests.get("https://suggestqueries.google.com/complete/search",
                                 params={"client": "firefox", "hl": "pt-BR", "gl": "br", "q": q},
                                 headers=UA, timeout=15)
                r.raise_for_status()
                sugs = r.json()[1]
            except Exception as e:  # noqa: BLE001
                print(f"  (google: '{q}' falhou: {str(e)[:80]})")
                sugs = []
            for s in sugs:
                if s != q and INTENCAO.search(norm(s)):
                    achadas[s] = achadas.get(s, 0) + 1
            time.sleep(0.6)
    print(f"  google: {len(achadas)} sugestões com intenção de compra ({len(escolhidas)} palavras)")
    return sorted(achadas.items(), key=lambda x: -x[1])


# ---------------------------------------------------------------- escolha
def escolher(pedidos, agente, maximo):
    cfg = config()
    nichos = {k: v.get("nome", k) for k, v in cfg["nichos"].items()}
    existentes = perguntas()
    ja = [i["pergunta"] for itens in existentes.values() for i in itens or []]
    pedidos = [(t, n) for t, n in pedidos if t and not PROIBIDO.search(norm(t))][:200]
    if not pedidos:
        print("Nada novo para analisar.")
        return [], []
    usuario = ("Pedidos (texto | vezes):\n" + "\n".join(f"- {t[:140]} | {n}" for t, n in pedidos)
               + "\n\nNichos (id: nome):\n" + "\n".join(f"- {k}: {v}" for k, v in nichos.items())
               + "\n\nPerguntas que JÁ existem:\n" + "\n".join(f"- {q}" for q in ja)
               + f"\n\nDevolva no máximo {maximo * 2} perguntas novas, das mais pedidas para as menos.")
    resp = gerar_json(SISTEMA, usuario, max_tokens=4000)
    produtos = ler_json(PRODUTOS, {})
    slugs = {slug(q) for q in ja}
    novas, motivos = [], []
    for p in resp.get("perguntas") or []:
        q, nicho = str(p.get("pergunta", "")).strip(), p.get("nicho")
        busca = [str(b).strip() for b in p.get("busca") or [] if str(b).strip()][:4]
        if not q or nicho not in nichos or not busca or PROIBIDO.search(norm(q)):
            motivos.append(f"{q or '?'}: incompleta ou fora das regras")
            continue
        if slug(q) in slugs:
            motivos.append(f"{q}: já existe")
            continue
        item = {"pergunta": q, "busca": busca}
        if isinstance(p.get("ate"), (int, float)) and p["ate"] > 0:
            item["ate"] = int(p["ate"])
        termos = [norm(b) for b in busca]
        n_prod = sum(any(t in norm(c["nome"]) for t in termos) for c in candidatos(produtos, item, nicho))
        if n_prod < 3:
            motivos.append(f"{q}: só {n_prod} produto(s) com esse nome no catálogo")
            continue
        item.update({"origem": agente, "de": str(p.get("de", ""))[:140], "em": datetime.now().strftime("%Y-%m-%d")})
        novas.append((nicho, item))
        slugs.add(slug(q))
        if len(novas) >= maximo:
            break
    return novas, motivos


def salvar(novas, agente, motivos, n_pedidos):
    auto = yaml.safe_load(PERGUNTAS_AUTO.read_text(encoding="utf-8")) if PERGUNTAS_AUTO.exists() else {}
    auto = auto or {}
    for nicho, item in novas:
        auto.setdefault(nicho, []).append(item)
    if novas:
        PERGUNTAS_AUTO.parent.mkdir(parents=True, exist_ok=True)
        PERGUNTAS_AUTO.write_text("# Perguntas achadas pelos agentes de pesquisa (agents/pesquisador.py). Pode apagar as ruins.\n"
                                  + yaml.safe_dump(auto, allow_unicode=True, sort_keys=False, width=200),
                                  encoding="utf-8")
    hoje = datetime.now().strftime("%Y-%m-%d")
    rel = [f"# Pesquisador {agente} — {hoje}", "", f"Pedidos analisados: {n_pedidos} · perguntas novas: {len(novas)}", "",
           "## Perguntas novas (viram guias na próxima rodada do robô)"]
    rel += [f"- [{n}] {i['pergunta']}  ← {i['de']}" for n, i in novas] or ["- (nenhuma)"]
    rel += ["", "## Descartadas"] + ([f"- {m}" for m in motivos] or ["- (nenhuma)"])
    pasta = RAIZ / "data" / "pesquisa"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"{hoje}-{agente}.md").write_text("\n".join(rel), encoding="utf-8")
    print("\n".join(rel))


def rodar(agente, maximo):
    if agente == "chatgpt":
        pedidos = []
        try:
            pedidos += buscas_do_app()
        except Exception as e:  # noqa: BLE001
            print(f"::warning::painel do app não lido: {str(e)[:150]}")
        print(f"  app: {len(pedidos)} buscas")
        lup = temas_lupinha()
        print(f"  lupinha: {len(lup)} temas")
        pedidos += lup
    else:
        palavras = [w for v in config()["nichos"].values() for w in v.get("palavras", [])]
        pedidos = sugestoes_google(palavras)
    novas, motivos = escolher(pedidos, agente, maximo)
    salvar(novas, agente, motivos, len(pedidos))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("agente", choices=["chatgpt", "google"])
    ap.add_argument("--max", type=int, default=8)
    a = ap.parse_args()
    rodar(a.agente, a.max)
