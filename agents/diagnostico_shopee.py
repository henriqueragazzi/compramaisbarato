"""Diagnóstico da API de afiliados da Shopee (sem IA). Só lê; não grava nada.

Testa: (1) se o campo productCatIds vem nos produtos, (2) se productOfferV2 aceita
productCatId, (3) a página 2 das buscas por palavra (que tem dado "System Error 10000")
e (4) o tempo de cada chamada.
Uso: python agents/diagnostico_shopee.py
"""
import json
import time
from collections import Counter

from shopee import Shopee, ShopeeAPIError


def medir(api, rotulo, query, variaveis=None):
    t = time.time()
    try:
        d = api._post(query, variaveis, tentativas=1)
        ok = True
    except (ShopeeAPIError, Exception) as e:  # noqa: BLE001
        d, ok = str(e)[:300], False
    print(f"[{'OK ' if ok else 'ERRO'}] {rotulo} ({time.time() - t:.1f}s)")
    return d if ok else None


def main():
    api = Shopee()
    cats = Counter()
    # 1) categorias dos produtos
    q1 = """query($kw:String){ productOfferV2(keyword:$kw, sortType:2, limit:20){
        nodes { itemId productName productCatIds } pageInfo { hasNextPage } } }"""
    for kw in ["fonte para gato", "organizador de gaveta", "fone bluetooth", "suporte celular carro"]:
        d = medir(api, f"productCatIds em '{kw}'", q1, {"kw": kw})
        if d:
            nodes = d["productOfferV2"]["nodes"]
            for n in nodes:
                for c in n.get("productCatIds") or []:
                    cats[c] += 1
            print("   exemplo:", json.dumps(nodes[:2], ensure_ascii=False)[:300])
    print("Categorias mais vistas:", cats.most_common(15))

    # 2) busca por categoria (pega a categoria mais funda dos exemplos)
    q2 = """query($cat:Int,$page:Int){ productOfferV2(productCatId:$cat, sortType:2, page:$page, limit:50){
        nodes { itemId productName sales ratingStar commissionRate productCatIds } pageInfo { page hasNextPage } } }"""
    for cat, _ in cats.most_common(4):
        for pagina in (1, 2, 5):
            d = medir(api, f"productCatId={cat} página {pagina}", q2, {"cat": int(cat), "page": pagina})
            if d:
                nodes = d["productOfferV2"]["nodes"]
                print(f"   {len(nodes)} produtos, hasNextPage={d['productOfferV2']['pageInfo']['hasNextPage']}",
                      "|", " / ".join(n["productName"][:35] for n in nodes[:3]))
            time.sleep(1)

    # 3) página 2 por palavra, com e sem pausa
    q3 = """query($kw:String,$page:Int){ productOfferV2(keyword:$kw, sortType:2, page:$page, limit:50){
        nodes { itemId } pageInfo { hasNextPage } } }"""
    for pausa in (1, 4):
        for kw in ["cama pet", "câmera de ré"]:
            medir(api, f"'{kw}' página 1", q3, {"kw": kw, "page": 1})
            time.sleep(pausa)
            d = medir(api, f"'{kw}' página 2 (pausa {pausa}s)", q3, {"kw": kw, "page": 2})
            if d:
                print(f"   {len(d['productOfferV2']['nodes'])} produtos")
    for limite in (20, 30):
        d = medir(api, f"'cama pet' página 2 limit {limite}", q3.replace("limit:50", f"limit:{limite}"), {"kw": "cama pet", "page": 2})


if __name__ == "__main__":
    main()
