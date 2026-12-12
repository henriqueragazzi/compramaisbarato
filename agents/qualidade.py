"""Regras de qualidade dos guias (usadas pelo Redator e pelo Publicador).

- guia fraco: menos de 3 escolhas cujo NOME é o produto pedido, ou texto que admite não ter achado o produto.
  Guia fraco não é publicado (vira página que manda para o nicho, fora do sitemap e do llms.txt) e o Redator
  tenta de novo nas próximas rodadas, quando houver produtos que sirvam.
- guias duplicados: perguntas com a mesma intenção ("Mop giratório bom e barato" × "Qual o melhor mop giratório?")
  e o mesmo teto de preço. Fica o guia mais forte; os outros mandam para ele.
"""
import re
import unicodedata

ADMITE_FALTA = re.compile(r"nenhum (produto|dos produtos|item|dos itens)|nao encontr|nao ha (nenhum|produto)|"
                          r"nao temos (nenhum|esse|este)|lista nao (tem|traz|inclui)")
VAZIAS = set("o a os as de do da dos das para pra com e em um uma uns umas qual quais melhor melhores bom boa bons boas "
             "barato barata baratos baratas vale pena comprar como escolher que ate reais r mais no na nos nas por "
             "funciona sao tem ou mesmo realmente custo beneficio bonito bonita bonitos bonitas resistente resistentes".split())


def norm(t):
    return unicodedata.normalize("NFKD", str(t)).encode("ascii", "ignore").decode().lower()


def casa(termo, nome):
    """Todas as palavras do termo (com 3+ letras) aparecem no nome: "fone bluetooth" casa com "Fone de Ouvido Bluetooth"."""
    ws = [w for w in re.findall(r"[a-z0-9]+", norm(termo)) if len(w) > 2]
    n = norm(nome)
    return bool(ws) and all(w in n for w in ws)


def escolhas_aderentes(produtos_escolhidos, busca):
    return sum(any(casa(t, p["nome"]) for t in busca) for p in produtos_escolhidos)


def motivo_fraco(guia, produtos_escolhidos, busca):
    """Devolve o motivo se o guia é fraco, ou None. produtos_escolhidos: os produtos (dict) das escolhas que existem."""
    texto = norm(" ".join([guia.get("resposta_curta", ""), guia.get("intro", "")]
                          + [f"{e.get('porque', '')} {e.get('ideal_para', '')}" for e in guia.get("escolhas", [])]))
    if ADMITE_FALTA.search(texto):
        return "o texto admite que não achou o produto"
    if busca and escolhas_aderentes(produtos_escolhidos, busca) < 3:
        return "menos de 3 escolhas são o produto pedido"
    return None


def intencao(pergunta, ate=None):
    ws = [w.rstrip("s") for w in re.findall(r"[a-z]+", norm(pergunta)) if w not in VAZIAS and len(w) > 1]
    return (frozenset(ws), ate or None)
