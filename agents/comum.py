import json
import os
import math
import re
import time
import unicodedata
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parent.parent
DADOS = Path(os.environ.get("ACHADINHO_DADOS", RAIZ / "data"))  # demo usa outra pasta
PRODUTOS = DADOS / "produtos.json"
HISTORICO = DADOS / "historico_precos.json"
GUIAS = DADOS / "guias"
PERGUNTAS_AUTO = RAIZ / "data" / "perguntas_auto.yaml"  # perguntas novas achadas pelos agentes de pesquisa


def config():
    return yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))


def perguntas():
    """perguntas.yaml (feitas à mão) + data/perguntas_auto.yaml (dos agentes de pesquisa), sem repetir."""
    base = yaml.safe_load((RAIZ / "perguntas.yaml").read_text(encoding="utf-8")) or {}
    auto = yaml.safe_load(PERGUNTAS_AUTO.read_text(encoding="utf-8")) if PERGUNTAS_AUTO.exists() else {}
    vistos = {slug(i["pergunta"]) for itens in base.values() for i in (itens or [])}
    for nicho, itens in (auto or {}).items():
        for i in itens or []:
            s = slug(i["pergunta"])
            if s not in vistos:
                vistos.add(s)
                base.setdefault(nicho, []).append(i)
    return base


def ler_json(caminho, padrao):
    p = Path(caminho)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else padrao


def salvar_json(caminho, dados):
    p = Path(caminho)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def slug(texto, maximo=80):
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return t[:maximo].rstrip("-")


def agora():
    return int(time.time())


def pontuacao(p):
    """Nota de 0 a ~100 usada para ordenar: qualidade + popularidade + desconto + comissão."""
    nota = float(p.get("nota") or 0)
    vendas = int(p.get("vendas") or 0)
    desconto = float(p.get("desconto") or 0)
    comissao = float(p.get("comissao") or 0)
    preco = float(p.get("preco") or 0)
    ganho = preco * comissao  # comissão estimada em R$ por venda
    return round(
        math.log10(ganho + 1) * 15  # R$1→4,5 · R$5→11,7 · R$20→19,8 · R$100→30
        +
        (nota - 4) * 30            # 4.0→0, 5.0→30
        + math.log10(vendas + 1) * 10   # 1k vendas→30, 10k→40
        + min(desconto, 70) * 0.2  # até 14
        + min(comissao, 0.2) * 80, # até 16
        2,
    )


# ---------------------------------------------------------------- campanhas da Shopee
# Datas em que muita gente entra na Shopee para comprar várias coisas: como a comissão vale para tudo o que a pessoa
# compra depois do clique, nessas datas o site e o Telegram dão destaque ao atalho dos cupons.
_DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def campanha(hoje):
    """Campanha em destaque na data (datetime no horário de Brasília) ou None.
    Datas duplas (1.1 … 12.12): dos 4 dias antes até o próprio dia. Natal: 13 a 24/12."""
    from datetime import date
    d = date(hoje.year, hoje.month, hoje.day)
    m = d.month
    if True:
        alvo = date(d.year, m, m)
        falta = (alvo - d).days
        if 0 <= falta <= 4:
            quando = "hoje" if falta == 0 else "amanhã" if falta == 1 else f"{_DIAS_SEMANA[alvo.weekday()]}, {alvo:%d/%m}"
            return {"nome": f"{m}.{m}", "titulo": f"{m}.{m} da Shopee", "quando": quando, "hoje": falta == 0,
                    "data": alvo.isoformat(),
                    "texto": "Nas datas duplas a Shopee costuma liberar cupons extras de frete grátis e de desconto."}
    if m == 12 and 13 <= d.day <= 24:
        return {"nome": "Natal", "titulo": "Compras de Natal na Shopee", "quando": "até 24/12", "hoje": d.day == 24,
                "data": f"{d.year}-12-24",
                "texto": "Na reta final do Natal vale conferir os cupons de frete grátis e o prazo de entrega antes de comprar."}
    return None
