"""Imagem de compartilhamento (og:image) por produto, com foto, preço, nota e selo — sem IA.

Fica em /og/<id>.jpg. Guarda as imagens prontas em cache_og/ (cache do GitHub Actions) e só refaz
quando o preço muda. Limite de imagens novas por rodada para não pesar no robô.
"""
import io
import shutil
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

RAIZ = Path(__file__).resolve().parent.parent
CACHE = RAIZ / "cache_og"
FONTES = RAIZ / "assets" / "fontes"
LARGURA, ALTURA = 1200, 630
COR = (255, 90, 31)


def _brl(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fonte(nome, tam):
    try:
        return ImageFont.truetype(str(FONTES / nome), tam)
    except OSError:
        return ImageFont.load_default()


def _quebra(draw, texto, fonte, largura, linhas):
    palavras, out, atual = texto.split(), [], ""
    for w in palavras:
        teste = (atual + " " + w).strip()
        if draw.textlength(teste, font=fonte) <= largura:
            atual = teste
        else:
            out.append(atual)
            atual = w
            if len(out) == linhas:
                break
    if len(out) < linhas and atual:
        out.append(atual)
    if len(out) == linhas and " ".join(out) != texto:
        out[-1] = out[-1].rstrip(".,;:") + "…"
    return out


def desenhar(p, site_nome):
    req = urllib.request.Request(p["imagem"], headers={"User-Agent": "Mozilla/5.0"})
    foto = Image.open(io.BytesIO(urllib.request.urlopen(req, timeout=15).read())).convert("RGB")
    foto.thumbnail((ALTURA, ALTURA))
    img = Image.new("RGB", (LARGURA, ALTURA), "white")
    img.paste(foto, ((ALTURA - foto.width) // 2, (ALTURA - foto.height) // 2))
    d = ImageDraw.Draw(img)
    x, w = ALTURA + 40, LARGURA - ALTURA - 80
    d.text((x, 44), site_nome, font=_fonte("Inter-Black.otf", 30), fill=COR)
    y = 110
    for linha in _quebra(d, p["nome"], _fonte("Inter-Bold.otf", 36), w, 4):
        d.text((x, y), linha, font=_fonte("Inter-Bold.otf", 36), fill=(29, 29, 31))
        y += 46
    y += 24
    d.text((x, y), ("a partir de " if p.get("a_partir") else ""), font=_fonte("Inter-Bold.otf", 24), fill=(107, 107, 114))
    d.text((x, y + 28), _brl(p["preco"]), font=_fonte("Inter-Black.otf", 72), fill=(29, 29, 31))
    y += 120
    d.text((x, y), f"Nota {p['nota']} · {p['vendas']:,} vendidos".replace(",", "."), font=_fonte("Inter-Bold.otf", 26), fill=(107, 107, 114))
    if p.get("menor_30d"):
        y += 52
        d.rounded_rectangle((x, y, x + 380, y + 48), 10, fill=(231, 247, 238))
        d.text((x + 16, y + 9), "Menor preço em 30 dias", font=_fonte("Inter-Bold.otf", 26), fill=(10, 138, 74))
    d.text((x, ALTURA - 60), "Preço conferido na Shopee", font=_fonte("Inter-Bold.otf", 22), fill=(150, 150, 156))
    return img


def gerar(destino, produtos, site_nome, maximo_novos=250):
    """Gera/copia imagens para os produtos e devolve {id: caminho público}."""
    CACHE.mkdir(exist_ok=True)
    (destino / "og").mkdir(parents=True, exist_ok=True)
    feitos, novos, erros = {}, 0, 0
    for p in produtos:
        nome = f"{p['id']}-{int(round(p['preco'] * 100))}{'-m' if p.get('menor_30d') else ''}.jpg"
        arq = CACHE / nome
        if not arq.exists():
            if novos >= maximo_novos or erros >= 20:
                continue
            try:
                desenhar(p, site_nome).save(arq, "JPEG", quality=80, optimize=True)
                novos += 1
            except Exception:
                erros += 1
                continue
        shutil.copyfile(arq, destino / "og" / f"{p['id']}.jpg")
        feitos[p["id"]] = f"/og/{p['id']}.jpg"
    # limpa versões antigas do cache (preço mudou)
    vivos = {f"{p['id']}-" for p in produtos}
    atuais = {Path(v).stem for v in feitos.values()}
    for f in CACHE.glob("*.jpg"):
        pid = f.name.split("-")[0]
        if pid in atuais and not f.name.startswith(tuple(f"{pid}-{int(round(p['preco']*100))}" for p in produtos if p["id"] == pid)):
            f.unlink(missing_ok=True)
    print(f"OG: {len(feitos)} imagens ({novos} novas, {erros} erros)")
    return feitos
