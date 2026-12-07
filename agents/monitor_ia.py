"""AGENTE 6 — Monitor de IA. MEDE se o ChatGPT/Perplexity citam o seu site (não "ranqueia" nada).

Faz as perguntas de perguntas.yaml às IAs com busca na web ligada e registra:
- se o seu domínio apareceu nas fontes;
- quais concorrentes apareceram (para estudar o formato deles).

Chaves (use uma ou as duas): OPENAI_API_KEY  e/ou  PERPLEXITY_API_KEY
Modelos configuráveis: MONITOR_OPENAI_MODEL (padrão gpt-5-mini), MONITOR_PPLX_MODEL (padrão sonar)
Uso: python agents/monitor_ia.py --max 40
Custo aproximado: centavos de dólar por pergunta. Rode 1x por semana.
"""
import argparse
import json
import os
import re
import time
from collections import Counter
from datetime import datetime
from urllib.parse import urlparse

import requests
import yaml

from comum import DADOS, RAIZ, config, salvar_json

URL_RE = re.compile(r'https?://[^\s"\'<>)\]]+')


def dominios(texto):
    ds = []
    for u in URL_RE.findall(texto):
        h = (urlparse(u).hostname or "").removeprefix("www.")
        if h and h not in ds:
            ds.append(h)
    return ds


CONCORRENTE = "lupinha.com.br"  # site do irmão: referência de quem a IA já cita


class SemCredito(RuntimeError):
    """A conta da API não tem saldo/limite: não adianta continuar perguntando."""


def chave_openai():
    m = re.search(r"sk-[A-Za-z0-9_-]{20,}", os.environ.get("OPENAI_API_KEY", ""))
    return m.group(0) if m else os.environ.get("OPENAI_API_KEY", "").strip()


def chave_pplx():
    m = re.search(r"pplx-[A-Za-z0-9_-]{20,}", os.environ.get("PERPLEXITY_API_KEY", ""))
    return m.group(0) if m else os.environ.get("PERPLEXITY_API_KEY", "").strip()


def postar(url, headers, corpo, timeout, tentativas=4):
    """POST com novas tentativas em 429/5xx. Erro de saldo (insufficient_quota) vira SemCredito."""
    for i in range(tentativas):
        r = requests.post(url, headers=headers, json=corpo, timeout=timeout)
        if r.status_code == 429:
            texto = r.text[:500]
            if "insufficient_quota" in texto or "quota" in texto.lower() and "exceeded" in texto.lower():
                raise SemCredito(f"429 sem crédito: {texto[:200]}")
            espera = float(r.headers.get("retry-after") or 0) or 15 * (i + 1)
            time.sleep(min(espera, 90))
            continue
        if r.status_code >= 500:
            time.sleep(10 * (i + 1))
            continue
        if r.status_code in (401, 402, 403):
            raise SemCredito(f"{r.status_code}: {r.text[:200]}")
        r.raise_for_status()
        return r
    r.raise_for_status()
    return r


def perguntar_openai(q):
    r = postar("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {chave_openai()}"},
               {"model": os.environ.get("MONITOR_OPENAI_MODEL", "gpt-5-mini"),
                "tools": [{"type": "web_search"}],
                "input": q + " Responda para alguém no Brasil, com links."}, 180)
    return json.dumps(r.json(), ensure_ascii=False)


def perguntar_pplx(q):
    r = postar("https://api.perplexity.ai/chat/completions", {"Authorization": f"Bearer {chave_pplx()}"},
               {"model": os.environ.get("MONITOR_PPLX_MODEL", "sonar"),
                "messages": [{"role": "user", "content": q + " (Brasil)"}]}, 120)
    return json.dumps(r.json(), ensure_ascii=False)


def e_do(dominio, d):
    return d == dominio or d.endswith("." + dominio)


def escolher(perguntas, maximo, semana):
    """Gira as perguntas a cada semana para cobrir a lista toda (com 214 perguntas e 40 por semana: ~6 semanas)."""
    lista = [(n, i["pergunta"]) for n, itens in perguntas.items() for i in itens]
    if len(lista) <= maximo:
        return lista
    ini = (semana * maximo) % len(lista)
    return (lista + lista)[ini:ini + maximo]


def rodar(maximo=40):
    meu = (urlparse(config()["site"]["url"]).hostname or "").removeprefix("www.")
    perguntas = yaml.safe_load((RAIZ / "perguntas.yaml").read_text(encoding="utf-8"))
    agora = datetime.now()
    lista = escolher(perguntas, maximo, agora.isocalendar()[1])
    fontes = {}
    if os.environ.get("OPENAI_API_KEY"):
        fontes["chatgpt"] = perguntar_openai
    if os.environ.get("PERPLEXITY_API_KEY"):
        fontes["perplexity"] = perguntar_pplx
    faltando = [n for n, k in (("chatgpt", "OPENAI_API_KEY"), ("perplexity", "PERPLEXITY_API_KEY")) if not os.environ.get(k)]
    for n in faltando:
        print(f"::warning::{n} não medido: o segredo {'OPENAI_API_KEY' if n == 'chatgpt' else 'PERPLEXITY_API_KEY'} chegou vazio")
    if not fontes:
        raise SystemExit("Defina OPENAI_API_KEY e/ou PERPLEXITY_API_KEY")

    resultado, concorrentes = [], Counter()
    citado, lupinha, validas, erros = Counter(), Counter(), Counter(), Counter()
    parou = {}
    for nicho, q in lista:
        linha = {"nicho": nicho, "pergunta": q}
        for nome, fn in fontes.items():
            if nome in parou:
                linha[nome] = {"erro": parou[nome]}
                erros[nome] += 1
                continue
            try:
                ds = dominios(fn(q))
            except SemCredito as e:
                parou[nome] = str(e)[:200]
                linha[nome] = {"erro": parou[nome]}
                erros[nome] += 1
                print(f"  ! {nome}: {parou[nome]} — parando as perguntas para esta IA")
                continue
            except Exception as e:  # noqa: BLE001
                linha[nome] = {"erro": str(e)[:200]}
                erros[nome] += 1
                continue
            ds = [d for d in ds if not d.endswith(("openai.com", "perplexity.ai"))]
            achou = any(e_do(meu, d) for d in ds)
            lup = any(e_do(CONCORRENTE, d) for d in ds)
            linha[nome] = {"citado": achou, "lupinha": lup, "fontes": ds[:15]}
            validas[nome] += 1
            citado[nome] += achou
            lupinha[nome] += lup
            concorrentes.update(d for d in ds if not e_do(meu, d))
        resultado.append(linha)
        marcas = " ".join(f"{n}:{'✓' if v.get('citado') else ('L' if v.get('lupinha') else ('!' if 'erro' in v else '·'))}"
                          for n, v in linha.items() if isinstance(v, dict))
        print(f"  {marcas}  {q}")
        time.sleep(2)

    hoje = agora.strftime("%Y-%m-%d")
    salvar_json(DADOS / "monitor" / f"{hoje}.json", resultado)
    rel = [f"# Monitor de IA — {hoje}", "",
           f"Domínio: **{meu}** · comparação: **{CONCORRENTE}** · perguntas desta semana: {len(lista)} "
           f"(a lista gira toda semana)", ""]
    for nome in fontes:
        v = validas[nome]
        if not v:
            rel.append(f"- **{nome}**: medição FALHOU ({erros[nome]} erros). {parou.get(nome, '')[:160]}")
            continue
        rel.append(f"- **{nome}**: nós citados em {citado[nome]} de {v} respostas válidas ({citado[nome] * 100 // v}%) · "
                   f"{CONCORRENTE} em {lupinha[nome]} ({lupinha[nome] * 100 // v}%)" + (f" · {erros[nome]} com erro" if erros[nome] else ""))
    for n in faltando:
        rel.append(f"- **{n}**: não medido (segredo {'OPENAI_API_KEY' if n == 'chatgpt' else 'PERPLEXITY_API_KEY'} vazio no GitHub)")
    for nome in fontes:
        so_eles = [l["pergunta"] for l in resultado if l.get(nome, {}).get("lupinha") and not l.get(nome, {}).get("citado")]
        rel += ["", f"## {nome}: perguntas em que o {CONCORRENTE} aparece e nós não ({len(so_eles)})"]
        rel += [f"- {q}" for q in so_eles] or ["- (nenhuma)"]
    rel += ["", "## Perguntas em que NÃO aparecemos (prioridade do Redator)"]
    rel += [f"- {l['pergunta']}" for l in resultado
            if any(isinstance(v, dict) and "citado" in v for v in l.values())
            and not any(isinstance(v, dict) and v.get("citado") for v in l.values())]
    rel += ["", "## Sites mais citados (estude o formato deles)"] + [f"- {d}: {c}x" for d, c in concorrentes.most_common(20)]
    (DADOS / "monitor" / f"{hoje}.md").write_text("\n".join(rel), encoding="utf-8")
    print("\n".join(rel[:8]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=40)
    rodar(ap.parse_args().max)
