"""AGENTE 3 — Redator de guias (usa modelo barato; ~1 chamada por guia).

Para cada pergunta em perguntas.yaml, escolhe os melhores produtos do catálogo
e pede ao modelo um guia curto e direto, no formato que o ChatGPT gosta de citar.
Só reescreve guias novos, com produtos que sumiram ou com mais de 21 dias.

Uso:  python agents/redator.py              (até 15 guias por rodada)
      python agents/redator.py --max 60 --forcar
"""
import argparse
import time
import unicodedata


from comum import GUIAS, PRODUTOS, RAIZ, agora, ler_json, salvar_json, slug
from comum import perguntas as carregar_perguntas
from llm import gerar_json
from qualidade import escolhas_aderentes, motivo_fraco

DIAS_REESCREVER = 21

SISTEMA = """Você é redator de um site brasileiro de guias de compra. Escreve em português do Brasil, claro, direto e honesto.
Regras obrigatórias:
- Use SOMENTE os produtos da lista recebida, pelo "id". Não invente produtos, marcas, medidas ou especificações que não estejam no nome.
- O "id" serve só para o campo "id": nunca escreva o id nem "(id ...)" nos textos.
- Se os produtos da lista NÃO forem o que o leitor pediu (só acessórios, outro produto, outra categoria), responda apenas {"sem_produto": true}. Nunca escreva que não encontrou o produto, que a lista não tem o item ou que nenhum produto serve.
- NUNCA diga que testou, usou ou avaliou pessoalmente. Baseie-se em nota, número de vendas, preço e no que o nome descreve.
- Não prometa resultados (saúde, segurança) nem use superlativos falsos.
- PREÇO, NOTA E VENDAS DA LISTA SERVEM SÓ PARA VOCÊ ESCOLHER E ORDENAR. O texto fica no ar por semanas e a tabela ao lado mostra os valores vivos e datados; número exato no texto vence e contradiz a tabela. Por isso, em NENHUM campo de texto ("resposta_curta", "intro", "porque", "ideal_para", "como_escolher", "faq", "descricao_meta", "titulo", "rotulo"):
  - NUNCA escreva preço exato ou fechado (nada de "R$ 1.849,90", "por R$ 420" ou "custa R$ 1.879"). Use faixa ampla ("na faixa dos R$ 400", "entre R$ 1.800 e R$ 2.400", "abaixo de R$ 500") ou posição relativa ("o mais barato da tabela", "o mais vendido da lista", "o melhor custo-benefício entre os listados").
  - NUNCA escreva nota exata ("nota 4,9"), vendas exatas ("2.572 vendidos") nem desconto exato ("37% off"). Diga "nota alta", "um dos mais vendidos", "em promoção na tabela".
  - Quando o valor importar, remeta à tabela: "confira o preço e a nota atualizados na tabela abaixo".
  - Exemplo RUIM: "O X custa R$ 419,90, tem nota 4,9 e 2.572 vendidos." Exemplo BOM: "O X é o mais vendido da tabela, na faixa dos R$ 400, com nota alta; confira o preço atualizado abaixo."
- "resposta_curta" responde a pergunta em 2 ou 3 frases logo de cara, citando o produto principal, para quem ele serve e a faixa ampla de preço (sem valor exato).
- Escolha de 3 a 6 produtos, cada um para um perfil diferente (melhor geral, mais barato, mais vendido, etc.).
- Dicas e FAQ devem ser úteis de verdade (como escolher, cuidados, erros comuns), mesmo sem produto.
- Seja ENXUTO: intro com até 3 frases; "porque" e "ideal_para" com até 2 frases cada; 3 a 5 itens em "como_escolher"; 3 perguntas no "faq"; "descricao_meta" com até 155 caracteres.
Responda APENAS com o JSON, sem ``` e sem texto antes ou depois, neste formato:
{"titulo": str, "resposta_curta": str, "intro": str,
 "escolhas": [{"id": str, "rotulo": str, "porque": str, "ideal_para": str}],
 "como_escolher": [str], "faq": [{"q": str, "a": str}], "descricao_meta": str}"""


def norm(t):
    return unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()


def candidatos(produtos, item, nicho):
    termos = [norm(b) for b in item["busca"]]
    teto = item.get("ate")
    achados = []
    for p in produtos.values():
        if nicho != "presentes" and p["nicho"] != nicho:
            continue
        no_nome = any(t in norm(p["nome"]) for t in termos)
        nas_palavras = any(t in norm(" ".join(p.get("palavras", []))) for t in termos)
        if not (no_nome or nas_palavras):
            continue
        if teto and p["preco"] > teto:
            continue
        achados.append((no_nome, p))
    # primeiro os produtos cujo NOME casa com a busca (a palavra de busca da Shopee também traz acessórios)
    return [p for _, p in sorted(achados, key=lambda x: (not x[0], -x[1]["score"]))][:12]


def nao_citadas():
    """Perguntas em que o último monitor de IA (com resposta válida) não encontrou o site."""
    arquivos = sorted((RAIZ / "data" / "monitor").glob("*.json"), reverse=True)
    for arq in arquivos:
        linhas = ler_json(arq, [])
        validas = [l for l in linhas if any(isinstance(v, dict) and "citado" in v for v in l.values())]
        if validas:
            return {l["pergunta"] for l in validas if not any(isinstance(v, dict) and v.get("citado") for v in l.values())}
    return set()


def precisa_reescrever(guia, produtos, forcar, item=None):
    if forcar or not guia:
        return True
    escolhidos = [produtos[e["id"]] for e in guia.get("escolhas", []) if e["id"] in produtos]
    if item and motivo_fraco(guia, escolhidos, item.get("busca", [])):
        # guia fraco (fora do ar): tenta de novo a cada 2 dias, pode ter chegado produto que sirva
        return agora() - guia.get("tentado_em", 0) > 2 * 86400
    if agora() - guia.get("escrito_em", 0) > DIAS_REESCREVER * 86400:
        return True
    vivos = [e for e in guia.get("escolhas", []) if e["id"] in produtos]
    return len(vivos) < 3


def rodar(maximo=15, forcar=False, minutos=0):
    fim = time.time() + minutos * 60 if minutos else None
    perguntas = carregar_perguntas()
    produtos = ler_json(PRODUTOS, {})
    feitos = 0
    # ordem: perguntas ainda sem guia, depois as que o monitor de IA mostrou que não citam o site, depois o resto
    prioridade = nao_citadas()
    # perguntas duplicadas de outra (o Publicador manda o guia para o que ficou): não gasta IA reescrevendo
    duplicadas = {s for s, v in ler_json(RAIZ / "data" / "guias_fora.json", {}).items() if "duplicado" in v.get("motivo", "")}
    fila = [(nicho, item) for nicho, itens in perguntas.items() for item in itens]
    fila.sort(key=lambda x: ((GUIAS / f"{slug(x[1]['pergunta'])}.json").exists(), x[1]["pergunta"] not in prioridade))
    for nicho, item in fila:
            if feitos >= maximo:
                print(f"Limite de {maximo} guias nesta rodada.")
                return
            if fim and time.time() > fim:
                print(f"Limite de {minutos} min nesta rodada ({feitos} guias escritos); o resto fica para a próxima.")
                return
            s = slug(item["pergunta"])
            if s in duplicadas:
                continue
            caminho = GUIAS / f"{s}.json"
            guia = ler_json(caminho, None)
            if not precisa_reescrever(guia, produtos, forcar, item):
                continue
            cands = candidatos(produtos, item, nicho)
            if escolhas_aderentes(cands, item["busca"]) < 3:
                print(f"  - pulando (menos de 3 produtos com esse nome no catálogo): {item['pergunta']}")
                continue
            lista = "\n".join(
                f'- id={p["id"]} | {p["nome"]} | R$ {p["preco"]:.2f} | nota {p["nota"]} | {p["vendas"]} vendidos'
                + (f' | {p["desconto"]}% off' if p["desconto"] else "")
                for p in cands
            )
            usuario = f"Pergunta do leitor: {item['pergunta']}\n" + (
                f"Orçamento máximo: R$ {item['ate']}\n" if item.get("ate") else "") + f"\nProdutos disponíveis:\n{lista}"
            try:
                hoje = time.strftime("%d/%m/%Y")
                g = gerar_json(SISTEMA + f"\n- Hoje é {hoje}. Se citar ano no título ou no texto, use {hoje[-4:]}.",
                               usuario, max_tokens=5000)
            except Exception as e:
                print(f"  ! erro no guia '{item['pergunta']}': {e}")
                continue
            def desistir(motivo):
                print(f"  ! guia descartado ({motivo}): {item['pergunta']}")
                if guia:  # guarda a tentativa para não gastar IA de novo nas próximas rodadas
                    guia["tentado_em"] = agora()
                    salvar_json(caminho, guia)
            if g.get("sem_produto"):
                desistir("a IA não achou produto que sirva")
                continue
            ids_validos = {p["id"] for p in cands}
            g["escolhas"] = [e for e in g.get("escolhas", []) if str(e.get("id")) in ids_validos]
            for e in g["escolhas"]:
                e["id"] = str(e["id"])
            if len(g["escolhas"]) < 3:
                print(f"  ! guia descartado (escolhas inválidas): {item['pergunta']}")
                continue
            por_id = {p["id"]: p for p in cands}
            fraco = motivo_fraco(g, [por_id[e["id"]] for e in g["escolhas"]], item["busca"])
            if fraco:
                desistir(fraco)
                continue
            g.update({"slug": s, "pergunta": item["pergunta"], "nicho": nicho,
                      "escrito_em": agora(), "criado_em": (guia or {}).get("criado_em", agora())})
            salvar_json(caminho, g)
            feitos += 1
            print(f"  ✓ guia: {item['pergunta']}")
    print(f"Redator: {feitos} guias escritos.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=15)
    ap.add_argument("--forcar", action="store_true")
    ap.add_argument("--minutos", type=float, default=0, help="para de escrever guias novos depois desse tempo")
    a = ap.parse_args()
    rodar(a.max, a.forcar, a.minutos)
