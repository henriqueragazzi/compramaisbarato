"""AGENTE 1 — Caçador de ofertas (sem IA, custo zero de tokens).

Pesquisa cada palavra-chave dos nichos na API da Shopee e, depois, as categorias da Shopee
mais comuns em cada nicho (productCatId), girando as páginas a cada rodada. Filtra por qualidade,
guarda o histórico de preço e marca "menor preço em 30 dias".

Uso:  python agents/cacador.py            (todos os nichos)
      python agents/cacador.py --nicho pet
"""
import argparse
import concurrent.futures as cf
import os
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime, timezone

from comum import DADOS, HISTORICO, PRODUTOS, agora, config, ler_json, pontuacao, salvar_json, slug
from shopee import Shopee, ShopeeAPIError

DIAS_PARA_EXPIRAR = 7
ESTADO = DADOS / "cacador_estado.json"
DESCONTO_MAXIMO = 70


def num(v, padrao=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return padrao


def normalizar(n, nicho, palavra):
    preco = num(n.get("priceMin") or n.get("price"))
    preco_max = num(n.get("priceMax"))
    desconto = num(n.get("priceDiscountRate"))
    # desconto acima de 70% quase sempre é preço riscado inflado pela loja: não mostramos
    if desconto > DESCONTO_MAXIMO:
        desconto = 0
    preco_antigo = round(preco / (1 - desconto / 100), 2) if 0 < desconto <= DESCONTO_MAXIMO else None
    return {
        "id": str(n["itemId"]),
        "shop_id": str(n.get("shopId", "")),
        "nome": (n.get("productName") or "").strip(),
        "loja": n.get("shopName", ""),
        "preco": round(preco, 2),
        "a_partir": preco_max > preco * 1.05,  # tem variações mais caras (tamanho/cor)
        "preco_antigo": preco_antigo,
        "desconto": round(desconto),
        "vendas": int(num(n.get("sales"))),
        "nota": round(num(n.get("ratingStar")), 1),
        "comissao": num(n.get("commissionRate")),
        "imagem": n.get("imageUrl", ""),
        "link_produto": n.get("productLink", ""),
        "link": n.get("offerLink") or "",
        "nicho": nicho,
        "palavras": [palavra] if palavra else [],
        "cats": [int(c) for c in (n.get("productCatIds") or [])],
    }


def sem_acento(t):
    return unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()

def passa_filtro(p, f):
    f = {**f, **f.get("por_nicho", {}).get(p["nicho"], {})}
    # regras por palavra (eletro grande): piso/teto de preço e termos de acessório
    # valem para qualquer palavra do produto que tenha regra em filtros.por_palavra
    nome = sem_acento(p["nome"])
    for palavra in p.get("palavras", []):
        r = f.get("por_palavra", {}).get(sem_acento(palavra))
        if not r:
            continue
        if p["preco"] < r.get("preco_minimo", 0) or p["preco"] > r.get("preco_maximo", float("inf")):
            return False
        if any(sem_acento(t) in nome for t in r.get("excluir", [])):
            return False
        f = {**f, **{k: v for k, v in r.items() if k in ("nota_minima", "vendas_minimas", "comissao_minima")}}
    return (
        p["nota"] >= f["nota_minima"]
        and p["vendas"] >= f["vendas_minimas"]
        and p["comissao"] >= f["comissao_minima"]
        and p["preco"] > 0
        and p["link"]
    )




class Orcamento:
    """Limita tempo e número de chamadas da rodada (a rodada inteira do robô deve ficar abaixo de ~40 min)."""

    def __init__(self, minutos, max_chamadas):
        self.fim = time.time() + minutos * 60
        self.max = max_chamadas
        self.chamadas = self.erros = self.puladas = 0
        self.trava = threading.Lock()

    def pode(self):
        with self.trava:
            if time.time() > self.fim or self.chamadas >= self.max:
                self.puladas += 1
                return False
            self.chamadas += 1
            return True


def coletar(api, tarefas, orc, workers):
    """Executa as buscas em paralelo. tarefa = (tipo, nicho, alvo, pagina). Devolve [(tarefa, nodes)]."""
    def uma(t):
        if not orc.pode():
            return t, None
        tipo, _, alvo, pagina = t
        try:
            if tipo == "palavra":
                nodes, _ = api.buscar_produtos(alvo, ordem=2, pagina=pagina, limite=50)
            else:
                nodes, _ = api.buscar_categoria(alvo, ordem=2, pagina=pagina, limite=50)
            return t, nodes
        except ShopeeAPIError as e:
            with orc.trava:
                orc.erros += 1
            print(f"  ! erro em {tipo} '{alvo}' p{pagina}: {str(e)[:160]}")
            return t, None
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(uma, tarefas))


def categorias_dos_nichos(produtos, nichos, por_nicho, minimo=3):
    """Categorias-folha da Shopee mais comuns nos produtos de cada nicho (cada categoria fica com um nicho só)."""
    contagem = {}
    for p in produtos.values():
        cats = p.get("cats") or []
        if cats and p["nicho"] in nichos:
            contagem.setdefault(cats[-1], Counter())[p["nicho"]] += 1
    dono = {}
    for cat, c in contagem.items():
        nicho, n = c.most_common(1)[0]
        if n >= minimo:
            dono.setdefault(nicho, []).append((n, cat))
    return {k: [cat for _, cat in sorted(v, reverse=True)[:por_nicho]] for k, v in dono.items()}


def rodar(somente_nicho=None):
    inicio = time.time()
    cfg = config()
    f = cfg["filtros"]
    cc = {"paginas_por_palavra": 2, "workers": 3, "minutos": 22, "max_chamadas": 900,
          "categorias_por_nicho": 8, "paginas_por_categoria": 3, "paginas_max_categoria": 15, **cfg.get("cacador", {})}
    api = Shopee()
    produtos = ler_json(PRODUTOS, {})
    historico = ler_json(HISTORICO, {})
    estado = ler_json(ESTADO, {"rodada": 0})
    hoje = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    t = agora()
    novos = atualizados = 0
    nichos = {k: v for k, v in cfg["nichos"].items() if not somente_nicho or k == somente_nicho}
    orc = Orcamento(cc["minutos"], cc["max_chamadas"])
    palavras_norm = {k: [(w, sem_acento(w)) for w in n["palavras"]] for k, n in nichos.items()}

    def guardar(n, chave, palavra):
        nonlocal novos, atualizados
        p = normalizar(n, chave, palavra)
        if not palavra:  # veio da categoria: liga às palavras do nicho que aparecem no nome
            nome = sem_acento(p["nome"])
            p["palavras"] = [w for w, wn in palavras_norm.get(chave, []) if wn in nome]
            p["fonte"] = "categoria"
        if not passa_filtro(p, f):
            return
        antigo = produtos.get(p["id"])
        if antigo:
            p["palavras"] = sorted(set(antigo.get("palavras", [])) | set(p["palavras"]))
            p["primeira_vez"] = antigo.get("primeira_vez", t)
            p["slug"] = antigo["slug"]
            p["nicho"] = antigo.get("nicho", p["nicho"])
            if antigo.get("fonte") != "categoria" or palavra:
                p.pop("fonte", None)
            atualizados += 1
        else:
            p["primeira_vez"] = t
            p["slug"] = f"{slug(p['nome'], 70)}-{p['id']}"
            novos += 1
        p["visto_em"] = t
        produtos[p["id"]] = p
        h = historico.setdefault(p["id"], {})  # histórico: menor preço do dia
        h[hoje] = min(h.get(hoje, p["preco"]), p["preco"])

    # 1) palavras-chave dos nichos
    tarefas = [("palavra", k, w, pg) for k, n in nichos.items() for w in n["palavras"]
               for pg in range(1, cc["paginas_por_palavra"] + 1)]
    for (tipo, chave, alvo, _), nodes in coletar(api, tarefas, orc, cc["workers"]):
        for n in nodes or []:
            guardar(n, chave, alvo)
    t_palavras = time.time() - inicio
    print(f"  palavras: {len(tarefas)} buscas em {t_palavras / 60:.1f} min")

    # 2) categorias da Shopee mais comuns em cada nicho, girando as páginas a cada rodada
    cats = categorias_dos_nichos(produtos, nichos, cc["categorias_por_nicho"])
    passo = cc["paginas_por_categoria"]
    primeira = 1 + (estado["rodada"] * passo) % max(cc["paginas_max_categoria"], passo)
    tarefas = [("categoria", k, cat, pg) for k, lista in cats.items() for cat in lista
               for pg in range(primeira, primeira + passo)]
    for (tipo, chave, alvo, _), nodes in coletar(api, tarefas, orc, cc["workers"]):
        for n in nodes or []:
            guardar(n, chave, "")
    print(f"  categorias: {sum(len(v) for v in cats.values())} categorias, páginas {primeira}-{primeira + passo - 1}, {len(tarefas)} buscas")

    # expira produtos que sumiram da API (sem estoque / fora do programa)
    limite = t - DIAS_PARA_EXPIRAR * 86400
    for pid in [k for k, v in produtos.items() if v.get("visto_em", 0) < limite]:
        produtos.pop(pid)

    # selo "menor preço em 30 dias" e queda de preço (+ bônus de quem é clicado de verdade: agents/cliques.py)
    from cliques import bonus, carregar as carregar_cliques
    cliques = carregar_cliques()
    for pid, p in produtos.items():
        h = historico.get(pid, {})
        ultimos = [v for d, v in sorted(h.items())[-30:]]
        p["menor_30d"] = len(ultimos) >= 7 and p["preco"] <= min(ultimos)
        anteriores = ultimos[:-1]
        p["queda"] = round((max(anteriores) - p["preco"]) / max(anteriores) * 100) if anteriores and max(anteriores) > p["preco"] else 0
        p["score"] = round(pontuacao(p) + bonus(cliques.get(pid, 0)), 2)

    # limita tamanho por nicho (teto próprio em filtros.por_nicho.<nicho>.max_produtos,
    # com fallback para o teto único filtros.max_produtos_por_nicho)
    for chave in cfg["nichos"]:
        teto = f.get("por_nicho", {}).get(chave, {}).get("max_produtos", f["max_produtos_por_nicho"])
        do_nicho = sorted((p for p in produtos.values() if p["nicho"] == chave), key=lambda p: -p["score"])
        for p in do_nicho[teto:]:
            produtos.pop(p["id"], None)

    # histórico só dos últimos 90 dias
    for pid in list(historico):
        if pid not in produtos:
            historico.pop(pid)
        else:
            historico[pid] = dict(sorted(historico[pid].items())[-90:])

    salvar_json(PRODUTOS, produtos)
    salvar_json(HISTORICO, historico)
    duracao = (time.time() - inicio) / 60
    estado.update({"rodada": estado["rodada"] + 1, "ultima": t, "minutos": round(duracao, 1), "chamadas": orc.chamadas,
                   "erros": orc.erros, "puladas": orc.puladas, "categorias": cats})
    salvar_json(ESTADO, estado)
    por_nicho = Counter(p["nicho"] for p in produtos.values())
    resumo = (f"Caçador: {novos} novos, {atualizados} atualizados, {len(produtos)} no catálogo "
              f"({sum(1 for p in produtos.values() if p.get('fonte') == 'categoria')} vindos de categoria). "
              f"{orc.chamadas} chamadas, {orc.erros} com erro, {orc.puladas} puladas pelo limite, {duracao:.1f} min.")
    print(resumo)
    print("  por nicho:", dict(por_nicho))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(f"### Caçador\n{resumo}\n\nPor nicho: {dict(por_nicho)}\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--nicho")
    rodar(ap.parse_args().nicho)
