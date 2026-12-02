"""Vídeos diários para a Shopee Vídeo (e Reels/Shorts): 3 ofertas por dia, 9s, 1080x1920, tela cheia.

Formato pensado para a Shopee Vídeo: sem faixas vazias (o fundo é a própria foto desfocada), movimento logo no
1º segundo, texto só na parte de cima (a de baixo é coberta pelo card do produto no app) e chamada final para
"tocar no produto". Sem link externo no vídeo.

Saída: dist/extras/videos/ (página com download, legenda e link do produto para marcar no app).
Os vídeos do dia ficam em cache_videos/AAAA-MM-DD (cache do GitHub Actions), então só são renderizados 1x por dia.
Uso: python agents/videos.py [--n 3] [--forcar]
"""
import argparse
import html
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, os.path.dirname(__file__))
from comum import DADOS, PRODUTOS, RAIZ, config, ler_json, salvar_json  # noqa: E402

BRT = timezone(timedelta(hours=-3))
W, H, FPS, DUR = 1080, 1920, 30, 9
FONTES = RAIZ / "assets" / "fontes"
FEITOS = DADOS / "videos_feitos.json"
CACHE = RAIZ / "cache_videos"
DIST = RAIZ / "dist" / "extras" / "videos"
LARANJA, BRANCO, VERDE = (238, 77, 45), (255, 255, 255), (22, 163, 74)
# janelas de texto (s): gancho, prova social, chamada
CENAS = [(0, 3.2), (3.2, 6.2), (6.2, DUR)]


def brl(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def fonte(peso, tam):
    return ImageFont.truetype(str(FONTES / f"Inter-{peso}.otf"), tam)


def escolher(produtos, feitos, n):
    """Melhores ofertas reais, nichos diferentes, sem repetir produto dos últimos 21 dias."""
    hoje = datetime.now(BRT).date()
    recentes = {i for i, d in feitos.items() if (hoje - datetime.fromisoformat(d).date()).days < 21}
    cands = [p for p in produtos.values()
             if p["id"] not in recentes and p.get("preco_antigo") and p["desconto"] >= 25 and p["nota"] >= 4.7
             and p["vendas"] >= 100 and p.get("imagem")]
    cands.sort(key=lambda p: -(p["score"] + p.get("queda", 0) * 1.5 + (15 if p.get("menor_30d") else 0)
                               + p["desconto"] * 0.3))
    out, nichos = [], set()
    for p in cands:
        if p["nicho"] in nichos:
            continue
        nichos.add(p["nicho"])
        out.append(p)
        if len(out) == n:
            break
    return out


def nomes_curtos(prods):
    """Nome curto para o gancho (IA barata, 1 chamada para todos); se falhar, corta o nome original."""
    base = {p["id"]: " ".join(p["nome"].split()[:4]) for p in prods}
    if not os.environ.get("LLM_API_KEY"):
        return base
    try:
        from llm import gerar_json
        r = gerar_json("Você encurta nomes de produtos da Shopee para legenda de vídeo. Responda só JSON.",
                       "Para cada produto, dê um nome curto e natural em português (2 a 4 palavras, sem marca, "
                       "sem medidas, sem a palavra 'kit' se não for essencial). JSON: {\"id\": \"nome\"}.\n"
                       + json.dumps({p["id"]: p["nome"] for p in prods}, ensure_ascii=False), max_tokens=1500)
        return {i: (r.get(i) or base[i]).strip()[:32] for i in base}
    except Exception as e:  # noqa: BLE001
        print("  nomes curtos: usando corte simples:", e)
        return base


def quebrar(d, texto, f, largura):
    linhas, atual = [], ""
    for w in texto.split():
        t = (atual + " " + w).strip()
        if d.textlength(t, font=f) <= largura:
            atual = t
        else:
            linhas.append(atual)
            atual = w
    return linhas + [atual]


def caixa_texto(d, y, texto, f, cor=BRANCO, fundo=(0, 0, 0, 150), pad=22, esp=10):
    """Texto centralizado sobre um retângulo arredondado semitransparente (legível sobre qualquer foto)."""
    linhas = quebrar(d, texto, f, W - 160)
    alt = len(linhas) * (f.size + esp) - esp
    larg = max(d.textlength(l, font=f) for l in linhas)
    d.rounded_rectangle([(W - larg) / 2 - pad, y - pad, (W + larg) / 2 + pad, y + alt + pad], 26, fill=fundo)
    for l in linhas:
        d.text(((W - d.textlength(l, font=f)) / 2, y), l, font=f, fill=cor)
        y += f.size + esp
    return y + pad


def selo(d, x, y, texto, f, cor):
    w = d.textlength(texto, font=f) + 44
    d.rounded_rectangle([x - w / 2, y, x + w / 2, y + f.size + 30], (f.size + 30) // 2, fill=cor)
    d.text((x - w / 2 + 22, y + 13), texto, font=f, fill=BRANCO)
    return y + f.size + 30


def camadas(p, nome, pasta):
    """3 PNGs transparentes, um por cena. Texto só entre y=190 e y≈760 (acima do produto)."""
    preco = brl(p["preco"]) + ("+" if p.get("a_partir") else "")
    gancho = (f"Menor preço em 30 dias: {nome.lower()}" if p.get("menor_30d")
              else f"Achei {nome.lower()} por {brl(p['preco'])} na Shopee")
    arquivos = []
    for c in range(3):
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        y = 200
        if c == 0:
            y = caixa_texto(d, y, gancho, fonte("Black", 70))
            y = selo(d, W / 2, y + 26, f"-{p['desconto']}% hoje", fonte("Black", 54), VERDE)
        elif c == 1:
            vendas = f"{p['vendas']:,}".replace(",", ".")
            y = caixa_texto(d, y, f"Nota {str(p['nota']).replace('.', ',')} e {vendas} vendidos", fonte("Black", 64))
            f = fonte("Bold", 46)
            antigo = f"de {brl(p['preco_antigo'])}"
            y = caixa_texto(d, y + 20, f"{antigo}  por {preco}", f)
        else:
            y = caixa_texto(d, y, "Toque no produto aqui embaixo", fonte("Black", 66), fundo=LARANJA + (235,))
            y = caixa_texto(d, y + 20, f"{preco} · preço pode mudar", fonte("Bold", 42))
            # seta para baixo
            cx, cy = W / 2, y + 40
            d.polygon([(cx - 55, cy), (cx + 55, cy), (cx, cy + 70)], fill=LARANJA)
        caminho = pasta / f"t{c}.png"
        im.save(caminho)
        arquivos.append(caminho)
    return arquivos


def rodar(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-800:])


def renderizar(p, nome, pasta):
    pasta.mkdir(parents=True, exist_ok=True)
    foto = pasta / "foto.jpg"
    urllib.request.urlretrieve(p["imagem"], foto)
    img = Image.open(foto).convert("RGB")
    # fundo: a própria foto cobrindo a tela, desfocada e escurecida (nada de faixas vazias)
    lado = max(W, H)
    fundo = img.resize((lado, lado), Image.LANCZOS).crop(((lado - W) // 2, 0, (lado - W) // 2 + W, H))
    fundo = fundo.filter(ImageFilter.GaussianBlur(40))
    fundo = Image.blend(fundo, Image.new("RGB", (W, H), (0, 0, 0)), 0.35)
    fundo.save(pasta / "fundo.png")
    img.resize((W, W), Image.LANCZOS).save(pasta / "q.png")
    t = camadas(p, nome, pasta)
    n = DUR * FPS
    # entrada com "soco" de zoom (1.18 → 1.0 em 0,6s) e depois zoom lento: movimento desde o 1º quadro
    z = "if(lt(on,18),1.18-0.01*on,1.0+0.0011*(on-18))"
    filtro = (f"[1]scale=2160:2160,zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{W}:fps={FPS}[p];"
              f"[0][p]overlay=0:780[a];")
    for i, (a, b) in enumerate(CENAS):
        filtro += (f"[{'a' if i == 0 else f'v{i}'}][{i + 2}]overlay=0:0:enable='between(t,{a},{b - 0.001})'"
                   f"{'[v' + str(i + 1) + ']' if i < 2 else ',format=yuv420p[out]'};")
    tmp, fim = pasta / "video.tmp.mp4", pasta / "video.mp4"
    rodar(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(FPS), "-t", str(DUR), "-i", str(pasta / "fundo.png"),
           "-loop", "1", "-framerate", str(FPS), "-t", str(DUR), "-i", str(pasta / "q.png"),
           *sum([["-i", str(x)] for x in t], []),
           "-f", "lavfi", "-t", str(DUR), "-i", "anullsrc=r=44100:cl=stereo",
           "-filter_complex", filtro.rstrip(";"), "-map", "[out]", "-map", "5:a",
           "-frames:v", str(n), "-c:v", "libx264", "-crf", "21", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           "-r", str(FPS), "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(tmp)])
    os.replace(tmp, fim)
    for x in ["foto.jpg", "fundo.png", "q.png", *[f"t{c}.png" for c in range(3)]]:
        (pasta / x).unlink(missing_ok=True)
    return fim


def legenda(p, nome, tags):
    vendas = f"{p['vendas']:,}".replace(",", ".")
    return (f"{nome} por {brl(p['preco'])} (-{p['desconto']}%) ⭐ {str(p['nota']).replace('.', ',')} com "
            f"{vendas} vendidos. Toque no produto para ver o preço de hoje 👇\n\n" + " ".join(tags))


PAGINA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>Vídeos do dia</title><style>
body{{font:16px system-ui,sans-serif;max-width:640px;margin:0 auto;padding:16px;color:#1d1d1f;background:#f5f5f7}}
.c{{background:#fff;border-radius:12px;padding:14px;margin:14px 0;box-shadow:0 1px 3px #0001}}
video{{width:100%;max-width:300px;display:block;margin:0 auto 10px;border-radius:10px}}
pre{{white-space:pre-wrap;font:15px system-ui,sans-serif;background:#f5f5f7;padding:10px;border-radius:8px}}
a.b,button{{display:inline-block;font:inherit;background:#ee4d2d;color:#fff;border:0;border-radius:8px;padding:9px 14px;
text-decoration:none;cursor:pointer;margin:4px 4px 0 0}} .s{{color:#666;font-size:14px}}</style></head><body>
<h1>Vídeos do dia · {data}</h1>
<p class="s">Para cada vídeo: 1) baixe; 2) no app da Shopee, poste em Shopee Vídeo; 3) marque o produto (use "Abrir na
Shopee" para achar); 4) escolha uma música da biblioteca da Shopee; 5) cole a legenda.</p>{corpo}
<script>function cp(b){{navigator.clipboard.writeText(b.parentElement.querySelector('pre').innerText).then(()=>{{b.textContent='Copiado ✓';setTimeout(()=>b.textContent='Copiar legenda',1500)}})}}</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--forcar", action="store_true", help="renderiza de novo mesmo com cache do dia")
    a = ap.parse_args()
    hoje = datetime.now(BRT).strftime("%Y-%m-%d")
    pasta_dia = CACHE / hoje
    meta = pasta_dia / "videos.json"
    produtos = ler_json(PRODUTOS, {})
    if a.forcar and pasta_dia.exists():
        shutil.rmtree(pasta_dia)
    if not meta.exists():
        feitos = ler_json(FEITOS, {})
        prods = escolher(produtos, feitos, a.n)
        nomes = nomes_curtos(prods)
        tags = config().get("videos", {}).get("hashtags", ["#achadosshopee", "#shopee", "#oferta"])
        lista = []
        for p in prods:
            try:
                renderizar(p, nomes[p["id"]], pasta_dia / p["id"])
            except Exception as e:  # noqa: BLE001
                print(f"  ! vídeo {p['id']} falhou: {e}")
                continue
            feitos[p["id"]] = hoje
            lista.append({"id": p["id"], "nome": nomes[p["id"]], "legenda": legenda(p, nomes[p["id"]], tags),
                          "link": p["link"], "nicho": p["nicho"]})
        pasta_dia.mkdir(parents=True, exist_ok=True)
        salvar_json(meta, lista)
        salvar_json(FEITOS, {i: d for i, d in feitos.items()
                             if (datetime.now(BRT).date() - datetime.fromisoformat(d).date()).days < 60})
    lista = ler_json(meta, [])
    DIST.mkdir(parents=True, exist_ok=True)
    corpo = ""
    for v in lista:
        arq = f"{hoje}-{v['id']}.mp4"
        shutil.copy(pasta_dia / v["id"] / "video.mp4", DIST / arq)
        corpo += (f'<div class="c"><video src="{arq}" controls playsinline preload="metadata"></video>'
                  f'<b>{html.escape(v["nome"])}</b><pre>{html.escape(v["legenda"])}</pre>'
                  f'<a class="b" href="{arq}" download>Baixar vídeo</a>'
                  f'<a class="b" href="{html.escape(v["link"])}" target="_blank" rel="nofollow">Abrir na Shopee</a>'
                  f'<button onclick="cp(this)">Copiar legenda</button></div>')
    (DIST / "index.html").write_text(PAGINA.format(data=datetime.now(BRT).strftime("%d/%m/%Y"),
                                                   corpo=corpo or "<p>Sem vídeos hoje.</p>"), encoding="utf-8")
    print(f"Vídeos: {len(lista)} em /extras/videos/")


if __name__ == "__main__":
    main()
