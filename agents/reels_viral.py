"""Reels no formato dos perfis grandes de achadinhos (pesquisa de dez/2026 nos 5 maiores do Instagram).

O que os Reels que passam de 100 mil views desses perfis têm em comum, e o que este módulo copia:
- Gancho de problema/curiosidade/POV na 1ª imagem, numa caixa branca com texto preto (estilo legenda do TikTok),
  no terço de cima. O preço NÃO é o gancho ("Se você tem gato, precisa disso", "Carregar X na mão é um saco").
- Curto (9 a 12 s), com corte a cada ~2,5 s (foto inteira → detalhe → outro detalhe → foto inteira).
- Preço como "revelação" no meio ("E custa só R$ 19,90").
- Chamada para COMENTAR uma palavra ("Comenta QUERO que eu te mando o link"). O comentário puxa o alcance e o
  robô responde no direct com o link (instagram.py --responder).

Uso: renderizar(item, pasta, palavra="QUERO") -> caminho do mp4
"""
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

sys.path.insert(0, os.path.dirname(__file__))
from videos import FPS, H, W, brl, falar_preco, fonte, narrar, quebrar, rodar  # noqa: E402

PRETO, BRANCO, LARANJA, VERDE = (17, 17, 17), (255, 255, 255), (238, 77, 45), (22, 163, 74)
DUR_MIN = 9
TOPO = 300  # abaixo do cabeçalho do Reels (nome do perfil / áudio)

# ganchos de reserva por nicho, quando a IA não responde (sem preço, sem promessa exagerada)
RESERVA = {
    "casa": ["Esse achado resolveu um problema chato aqui em casa", "Quem gosta de casa organizada precisa ver isso"],
    "pet": ["Se você tem pet, precisa ver isso", "Meu pet aprovou esse achado da Shopee"],
    "carro": ["Todo mundo que tem carro devia ter isso", "Esse achado deixou meu carro muito mais prático"],
    "presentes": ["Presente barato que parece caro", "Achei o presente perfeito e não gastei quase nada"],
    "beleza": ["Achado de beleza que vale cada centavo", "Esse achado entrou na minha rotina e não sai mais"],
    "natal": ["Sua decoração de Natal precisa disso", "Achado de Natal que deixa tudo mais bonito"],
    "tecnologia": ["Achado que facilita muito o dia a dia", "Não sabia que precisava disso até testar"],
}


def ganchos(itens):
    """Gancho escrito (caixa do vídeo) e fala (narração) por item, com 1 chamada de IA barata para todos."""
    base = {}
    for i in itens:
        op = RESERVA.get(i.get("nicho"), ["Achado da Shopee que vale a pena ver"])
        g = op[int(i["id"]) % len(op)] if str(i["id"]).isdigit() else op[0]
        nome = i.get("curto") or " ".join(i["nome"].split()[:3])
        base[i["id"]] = {"gancho": g, "fala": f"{g}. Olha esse {nome.lower()}."}
    if not os.environ.get("LLM_API_KEY"):
        return base
    try:
        from llm import gerar_json
        r = gerar_json(
            "Você escreve ganchos de Reels de perfis de achadinhos da Shopee que viralizam no Brasil. Responda só JSON.",
            "Para cada produto, escreva:\n"
            "- gancho: frase curta (máx. 55 caracteres) para a 1ª imagem do vídeo, no estilo dos perfis grandes de "
            "achadinhos: problema do dia a dia, POV, curiosidade ou 'se você tem X, precisa disso'. Linguagem falada, "
            "sem preço, sem marca, sem emoji, sem prometer o que o produto não faz, sem palavras como 'milagroso'.\n"
            "- fala: a mesma ideia em 1 ou 2 frases curtas para narração (máx. 18 palavras), terminando com o nome "
            "simples do produto.\n"
            "Exemplos de gancho: 'Carregar garrafinha na mão é um saco', 'Se você tem gato, precisa disso', "
            "'POV: você descobriu como organizar a pia'.\n"
            'JSON: {"id": {"gancho": "...", "fala": "..."}}\n'
            + json.dumps({i["id"]: {"nome": i["nome"], "nicho": i.get("nicho")} for i in itens}, ensure_ascii=False),
            max_tokens=2000)
        out = {}
        for k, v in base.items():
            g = (r.get(k) or {}) if isinstance(r, dict) else {}
            gancho, fala = str(g.get("gancho") or "").strip(), str(g.get("fala") or "").strip()
            out[k] = {"gancho": gancho[:70] if 8 <= len(gancho) <= 70 else v["gancho"],
                      "fala": fala[:160] if 8 <= len(fala) <= 160 else v["fala"]}
        return out
    except Exception as e:  # noqa: BLE001
        print("  ganchos: usando os de reserva:", e)
        return base


def _caixa(d, y, texto, f, cor=PRETO, fundo=BRANCO, pad=26, esp=8, largura=W - 200):
    """Caixa estilo legenda do TikTok: fundo sólido, cantos arredondados, texto centralizado."""
    linhas = quebrar(d, texto, f, largura)
    alt = len(linhas) * (f.size + esp) - esp
    larg = max(d.textlength(l, font=f) for l in linhas)
    d.rounded_rectangle([(W - larg) / 2 - pad, y - pad + 4, (W + larg) / 2 + pad, y + alt + pad], 24, fill=fundo)
    for l in linhas:
        d.text(((W - d.textlength(l, font=f)) / 2, y), l, font=f, fill=cor)
        y += f.size + esp
    return y + pad


def _pilula(d, y, texto, f, fundo):
    w = d.textlength(texto, font=f) + 52
    d.rounded_rectangle([(W - w) / 2, y, (W + w) / 2, y + f.size + 30], (f.size + 30) // 2, fill=fundo)
    d.text(((W - w) / 2 + 26, y + 12), texto, font=f, fill=BRANCO)
    return y + f.size + 30


def _textos(item, gancho, palavra, pasta):
    preco = ("a partir de " if item.get("a_partir") else "") + brl(item["preco"])
    telas = []
    for c in range(3):
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        if c == 0:
            _caixa(d, TOPO, gancho, fonte("Bold", 64))
        elif c == 1:
            y = _caixa(d, TOPO, f"E custa só {preco}", fonte("Black", 70))
            if item.get("desconto", 0) >= 10:
                _pilula(d, y + 24, f"-{item['desconto']}% hoje", fonte("Black", 50), VERDE)
        else:
            y = _caixa(d, TOPO, f"Comenta {palavra} que eu te mando o link", fonte("Black", 66),
                       cor=BRANCO, fundo=LARANJA)
            _caixa(d, y + 30, f"ou link na bio · oferta nº {item['n']}", fonte("Bold", 40))
        p = pasta / f"t{c}.png"
        im.save(p)
        telas.append(p)
    return telas


def _cenas(foto, pasta):
    """4 tomadas 1080x1920: foto inteira, 2 detalhes e foto inteira. Fundo = a própria foto desfocada."""
    lado = max(W, H)
    fundo = foto.resize((lado, lado), Image.LANCZOS).crop(((lado - W) // 2, 0, (lado - W) // 2 + W, H))
    fundo = Image.blend(fundo.filter(ImageFilter.GaussianBlur(45)), Image.new("RGB", (W, H), (0, 0, 0)), 0.30)
    s = min(foto.size)
    foto = ImageOps.fit(foto, (s, s), Image.LANCZOS)
    cortes = [None, (0.40, 0.42), (0.60, 0.60), None]
    saida = []
    for k, c in enumerate(cortes):
        tela = fundo.copy()
        if c is None:
            prod = foto.resize((W, W), Image.LANCZOS)
            tela.paste(prod, (0, 690))
        else:  # detalhe: 60% da foto ampliada, ocupando mais da tela
            t = int(s * 0.6)
            x0 = min(max(int(c[0] * s - t / 2), 0), s - t)
            y0 = min(max(int(c[1] * s - t / 2), 0), s - t)
            prod = foto.crop((x0, y0, x0 + t, y0 + t)).resize((W, W), Image.LANCZOS)
            tela.paste(prod, (0, 640))
        p = pasta / f"c{k}.png"
        tela.save(p)
        saida.append(p)
    return saida


def renderizar(item, pasta, gancho, fala, palavra="QUERO"):
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    preco = item["preco"]
    texto_voz = (f"{fala} E custa só {falar_preco(preco)}. Comenta {palavra.lower()} que eu te mando o link no direct!")
    voz = pasta / "voz.mp3"
    dur_voz = narrar(texto_voz, voz)
    dur = max(DUR_MIN, round((dur_voz or 0) + 0.7, 2))
    foto_arq = pasta / "foto.jpg"
    if not foto_arq.exists():
        req = urllib.request.Request(item["imagem"], headers={"User-Agent": "Mozilla/5.0"})
        foto_arq.write_bytes(urllib.request.urlopen(req, timeout=30).read())
    cenas = _cenas(Image.open(foto_arq).convert("RGB"), pasta)
    telas = _textos(item, gancho, palavra, pasta)
    # tempos: cortes em 0 / 28% / 50% / 72%; textos: gancho até 45%, preço até 72%, chamada até o fim
    cortes = [0, 0.28, 0.50, 0.72, 1.0]
    janelas = [(0, 0.45), (0.45, 0.72), (0.72, 1.0)]
    entradas, filtro = [], ""
    for k, c in enumerate(cenas):
        seg = round((cortes[k + 1] - cortes[k]) * dur, 3)
        entradas += ["-loop", "1", "-framerate", str(FPS), "-t", str(seg), "-i", str(c)]
        n = max(int(seg * FPS), 1)
        # 1ª tomada com "soco" de zoom; as outras com aproximação lenta (sempre tem movimento na tela)
        z = "if(lt(on,15),1.16-0.0107*on,1.0+0.0010*(on-15))" if k == 0 else f"1.0+{0.06 / n:.6f}*on"
        filtro += (f"[{k}]scale=1620:2880,zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                   f"d=1:s={W}x{H}:fps={FPS},trim=end_frame={n},setpts=PTS-STARTPTS[s{k}];")
    filtro += "".join(f"[s{k}]" for k in range(4)) + "concat=n=4:v=1:a=0[base];"
    for i, (a, b) in enumerate(janelas):
        entradas += ["-loop", "1", "-framerate", str(FPS), "-t", str(dur), "-i", str(telas[i])]
        ta, tb = round(a * dur, 2), round(b * dur, 2)
        ant = "base" if i == 0 else f"v{i}"
        filtro += f"[{ant}][{4 + i}]overlay=0:0:enable='between(t,{ta},{tb - 0.001})'[v{i + 1}];"
    filtro += "[v3]format=yuv420p[out];"
    if dur_voz:
        entradas += ["-i", str(voz)]
        filtro += f"[7]apad,atrim=0:{dur}[aud]"
    else:
        entradas += ["-f", "lavfi", "-t", str(dur), "-i", "anullsrc=r=44100:cl=stereo"]
        filtro += "[7]anull[aud]"
    tmp, fim = pasta / "video.tmp.mp4", pasta / "video.mp4"
    rodar(["ffmpeg", "-y", "-v", "error", *entradas, "-filter_complex", filtro, "-map", "[out]", "-map", "[aud]",
           "-c:v", "libx264", "-crf", "21", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(FPS),
           "-c:a", "aac", "-b:a", "128k", "-t", str(dur), "-movflags", "+faststart", str(tmp)])
    os.replace(tmp, fim)
    for x in [*cenas, *telas, voz]:
        Path(x).unlink(missing_ok=True)
    return fim


if __name__ == "__main__":  # prévia local: python agents/reels_viral.py PASTA [id]
    from comum import PRODUTOS, ler_json
    prods = ler_json(PRODUTOS, {})
    alvo = sys.argv[2] if len(sys.argv) > 2 else next(iter(prods))
    p = {**prods[alvo], "n": 99}
    g = ganchos([p])[p["id"]]
    print(g)
    print(renderizar(p, Path(sys.argv[1]), g["gancho"], g["fala"]))
