// Compra Mais Barato — app para o ChatGPT (servidor MCP sem estado) + contador de cliques.
//
// Rotas:
//   POST /mcp                                   protocolo MCP (o ChatGPT conversa com o app por aqui)
//   GET  /ir/<id>?o=<origem>                    conta o clique e manda para o link de afiliado
//   GET  /stats                                 números agregados (sem dados pessoais, sem valores em R$)
//   GET  /.well-known/openai-apps-challenge     verificação de domínio da OpenAI
//
// O catálogo vem do próprio site (/api/catalogo.json), gerado pelo robô a cada 3 horas.

import { WIDGET_HTML } from "./widget.js";
import { painel } from "./painel.js";

const SERVER = { name: "achados-cmb", version: "1.0.0" };
const WIDGET_URI = "ui://widget/produtos-v1.html";
const IMG_DOMAINS = ["https://cf.shopee.com.br", "https://down-br.img.susercontent.com"];
const PARE = new Set(("de da do das dos para pra pro com sem que um uma uns umas o a os as e ou meu minha qual quais " +
  "melhor melhores como ate até reais r$ no na nos nas em por comprar compra quero preciso algum alguma bom boa " +
  "barato barata vale pena me indica indique sugira sugestao sugestão onde tem " +
  // palavras de instrução que o ChatGPT costuma colar na busca ("loja oficial, somente modelo correspondente")
  "loja oficial somente apenas modelo correspondente priorize priorizar priorizando maior numero vendas vendidos " +
  "boas bons avaliacoes avaliacao bem avaliado avaliados buscar busca palavra chave shopee produto produtos quem gosta gostam " +
  "entre preco faixa opcoes opcao").split(" "));
// grafias diferentes do mesmo produto (vale para a busca e para o nome do produto)
const SINONIMOS = [[/\bair-?fryers?\b/g, "air fryer"], [/\bfritadeiras? (eletricas?|sem oleo)\b/g, "air fryer"]];
const normBusca = (s) => SINONIMOS.reduce((t, [re, por]) => t.replace(re, por), norm(s));

const INSTRUCOES =
  "Achados CMB encontra produtos da Shopee Brasil bem avaliados (nota alta e muitas vendas), " +
  "com preço atualizado várias vezes ao dia. Use buscar_produtos quando a pessoa quiser sugestões de produtos " +
  "para comprar no Brasil, e guias_de_compra quando ela pedir ajuda para escolher. Mostre o preço como " +
  "aproximado: o valor final é o da loja no momento da compra. Os links são de afiliado.";

const TOOLS = [
  {
    name: "buscar_produtos",
    title: "Buscar produtos",
    description:
      "Use quando a pessoa quiser sugestões de produtos para comprar no Brasil (casa, cozinha, limpeza, pet, carro, " +
      "moto, móveis, eletrodomésticos, decoração de Natal, presentes, beleza, tecnologia e celular, esporte e bebê). Retorna até 6 produtos da Shopee Brasil " +
      "bem avaliados, com preço, nota, vendas e link para a loja.",
    inputSchema: {
      type: "object",
      properties: {
        consulta: { type: "string", description: "O que a pessoa procura, em português. Ex.: 'fonte de água para gato'." },
        preco_maximo: { type: "number", description: "Preço máximo em reais, se a pessoa informou um orçamento." },
        quantidade: { type: "integer", minimum: 1, maximum: 6, description: "Quantos produtos mostrar (padrão 4)." },
      },
      required: ["consulta"],
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: true, idempotentHint: true },
    _meta: {
      ui: { resourceUri: WIDGET_URI },
      "openai/outputTemplate": WIDGET_URI,
      "openai/toolInvocation/invoking": "Procurando produtos…",
      "openai/toolInvocation/invoked": "Produtos encontrados",
    },
  },
  {
    name: "guias_de_compra",
    title: "Guias de compra",
    description:
      "Use quando a pessoa pedir ajuda para escolher entre opções (ex.: 'qual árvore de Natal comprar', 'como " +
      "escolher um purificador de água'). Retorna guias com uma resposta curta e os produtos indicados.",
    inputSchema: {
      type: "object",
      properties: { pergunta: { type: "string", description: "A dúvida de compra da pessoa, em português." } },
      required: ["pergunta"],
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: true, idempotentHint: true },
    _meta: {
      "openai/toolInvocation/invoking": "Consultando guias…",
      "openai/toolInvocation/invoked": "Guias encontrados",
    },
  },
];

// ---------------------------------------------------------------- utilidades
const norm = (s) => (s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
const brl = (v) => "R$ " + Number(v).toFixed(2).replace(".", ",").replace(/\B(?=(\d{3})+(?!\d))/g, ".");
const hoje = () => new Date(Date.now() - 3 * 3600e3).toISOString().slice(0, 10); // dia no horário de Brasília
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "*",
  "Access-Control-Expose-Headers": "Mcp-Session-Id",
};
const json = (obj, status = 200) =>
  new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json; charset=utf-8", ...CORS } });

function tokens(texto) {
  return normBusca(texto).split(/[^a-z0-9]+/).filter((w) => (w.length > 2 || /^\d+$/.test(w)) && !PARE.has(w));
}

async function catalogo(env) {
  const r = await fetch(`${env.SITE_URL}/api/catalogo.json?v=${Math.floor(Date.now() / 900000)}`, { cf: { cacheTtlByStatus: { "200-299": 900, "404": 0, "500-599": 0 }, cacheEverything: true } });
  if (!r.ok) throw new Error(`catálogo indisponível (${r.status})`);
  return r.json();
}

function buscar(cat, consulta, precoMax, qtd) {
  const t = tokens(consulta);
  const q = norm(consulta);
  let precoMin = 0;
  // faixa "de R$ 50 a R$ 200" / "entre 50 e 200"; senão "até R$ 100"
  const faixa = q.match(/(?:de|entre)\s*r?\$?\s*(\d{2,5})\s*(?:a|e|ate)\s*r?\$?\s*(\d{2,5})/);
  if (faixa) { precoMin = Number(faixa[1]); if (!precoMax) precoMax = Number(faixa[2]); }
  else if (!precoMax) {
    const m = q.match(/(?:ate|r\$)\s*r?\$?\s*(\d{2,5})/);
    if (m) precoMax = Number(m[1]);
  }
  const ehPreco = (w) => /^\d+$/.test(w) && [precoMin, precoMax].includes(Number(w));
  const termos = t.filter((w) => !ehPreco(w));
  if (!termos.length) return [];
  // cada termo casa no começo de uma palavra ("racao" não casa com "decoracao"; número só casa inteiro)
  const esc = (x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const regras = termos.map((w) => {
    if (/^\d+$/.test(w)) return [new RegExp("(^|\\D)" + w + "(?!\\d)"), null];
    // plural simples: "organizadores" casa com "organizador", "gatos" com "gato"
    const raiz = w.length > 5 && w.endsWith("es") ? w.slice(0, -2) : w.length > 4 ? w.slice(0, -1) : "";
    return [new RegExp("(^|[^a-z0-9])" + esc(w)), raiz ? new RegExp("(^|[^a-z0-9])" + esc(raiz)) : null];
  });
  const pontuados = [];
  for (const p of cat.produtos) {
    if (precoMax && p.preco > precoMax) continue;
    if (precoMin && p.preco < precoMin) continue;
    const nome = normBusca(p.nome), pal = normBusca(p.palavras);
    let acertos = 0, pts = 0, principal = false;
    regras.forEach(([re, reRaiz], i) => {
      let ok = true;
      if (re.test(nome)) pts += 3;
      else if (re.test(pal)) pts += 2;
      else if (reRaiz && (reRaiz.test(nome) || reRaiz.test(pal))) pts += 1;
      else ok = false;
      if (ok) { acertos++; if (i === 0) principal = true; }
    });
    if (acertos) pontuados.push([acertos, pts + p.score / 40, p, principal]);
  }
  // exige metade dos termos (em buscas de 4+ termos, o primeiro também); se nada casar, afrouxa para um terço (mínimo 2 em buscas longas), mas aí o primeiro
  // termo (quase sempre o produto: "ração", "air fryer") precisa casar, para não mostrar coisa sem relação
  const n = termos.length;
  const passos = [[n <= 2 ? 1 : Math.ceil(n / 2), n >= 4], [n <= 2 ? 1 : Math.max(2, Math.ceil(n / 3)), true]];
  for (const [minimo, exigePrincipal] of passos) {
    const res = pontuados.filter((x) => x[0] >= minimo && (!exigePrincipal || x[3])).sort((a, b) => b[1] - a[1]);
    if (res.length) {
      const out = res.slice(0, qtd).map((x) => x[2]);
      out.cobertura = Math.max(...res.slice(0, qtd).map((x) => x[0])) / n; // fração dos termos que o melhor resultado casou
      out.termos = n;
      return out;
    }
  }
  return [];
}

async function contar(env, ctx, tipo, origem, itens) {
  if (!env.DB || !itens.length) return;
  const dia = hoje();
  const stmt = env.DB.prepare(
    "INSERT INTO eventos (dia,tipo,origem,item,n) VALUES (?1,?2,?3,?4,1) " +
    "ON CONFLICT(dia,tipo,origem,item) DO UPDATE SET n = n + 1");
  ctx.waitUntil(env.DB.batch(itens.map((i) => stmt.bind(dia, tipo, origem, String(i)))).catch(() => {}));
}

// O que as pessoas pediram ao app no ChatGPT: texto da busca agregado por dia, sem nada que identifique quem buscou.
// Números longos (telefone, CEP, documento) e e-mails são trocados por "#" antes de gravar.
function limparBusca(texto) {
  return String(texto || "")
    .toLowerCase()
    .replace(/[^\s@]+@[^\s@]+/g, "#")
    .replace(/\d[\d.\-\s]{4,}\d/g, "#")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 100);
}

async function registrarBusca(env, ctx, ferramenta, texto, achou) {
  const consulta = limparBusca(texto);
  if (!env.DB || !consulta) return;
  const stmt = env.DB.prepare(
    "INSERT INTO buscas (dia,ferramenta,consulta,n,sem_resultado) VALUES (?1,?2,?3,1,?4) " +
    "ON CONFLICT(dia,ferramenta,consulta) DO UPDATE SET n = n + 1, sem_resultado = sem_resultado + excluded.sem_resultado");
  ctx.waitUntil(stmt.bind(hoje(), ferramenta, consulta, achou ? 0 : 1).run().catch(() => {}));
}

function linkCompra(env, req, id, origem) {
  const base = new URL(req.url).origin;
  return `${base}/ir/${encodeURIComponent(id)}?o=${origem}`;
}

// ---------------------------------------------------------------- Shopee ao vivo
// Quando o catálogo não tem o que a pessoa pediu, busca direto na API de afiliados da Shopee (mesmos filtros de
// qualidade do site), para a resposta nunca ficar sem produto. Resultado guardado em cache por 3 horas.
function credShopee(env) {
  const id = (String(env.SHOPEE_APP_ID || "").match(/\d{6,}/) || [""])[0];
  const partes = String(env.SHOPEE_SECRET || "").match(/[A-Za-z0-9]{16,}/g) || [];
  const secret = partes.sort((a, b) => b.length - a.length)[0] || "";
  return id && secret ? { id, secret } : null;
}
async function sha256hex(t) {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(t));
  return [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");
}
const codigoLink = (u) => (String(u || "").match(/^https:\/\/s\.shopee\.com\.br\/([A-Za-z0-9]{4,24})$/) || [])[1] || "";
async function anotarDebug(env, linha) {
  try {
    await env.DB.prepare("CREATE TABLE IF NOT EXISTS debug (ts TEXT, linha TEXT)").run();
    await env.DB.prepare("INSERT INTO debug VALUES (?1, ?2)").bind(new Date().toISOString(), linha).run();
  } catch {}
}
async function shopeeAoVivo(env, ctx, consulta, precoMax, qtd) {
  const cred = credShopee(env);
  const kw = String(consulta || "").replace(/[,;].*$/, "").trim().slice(0, 80); // só o produto, sem as instruções coladas
  if (!cred || !kw) return [];
  const chave = new Request(`https://cache.interno/shopee?kw=${encodeURIComponent(norm(kw))}`);
  let nodes = null;
  try { const c = await caches.default.match(chave); if (c) nodes = await c.json(); } catch {}
  if (!nodes) {
    const corpo = JSON.stringify({ query: `query($kw:String){productOfferV2(keyword:$kw,sortType:2,page:1,limit:40){nodes{itemId productName priceMin price ratingStar sales imageUrl offerLink}}}`, variables: { kw } });
    try {
      let r, d;
      for (let i = 0; i < 3; i++) { // a API devolve "System Error [10000]" de vez em quando; tentar de novo resolve
        const ts = Math.floor(Date.now() / 1000);
        const assinatura = await sha256hex(`${cred.id}${ts}${corpo}${cred.secret}`);
        r = await fetch("https://open-api.affiliate.shopee.com.br/graphql", { method: "POST", body: corpo,
          headers: { "Content-Type": "application/json", Authorization: `SHA256 Credential=${cred.id}, Timestamp=${ts}, Signature=${assinatura}` } });
        d = await r.json();
        if (!JSON.stringify(d.errors || "").includes("10000")) break;
        await new Promise((ok) => setTimeout(ok, 700 * (i + 1)));
      }
      nodes = d?.data?.productOfferV2?.nodes || [];
      if (d.errors || !nodes.length) await anotarDebug(env, `shopee ao vivo "${kw}": HTTP ${r.status} ${JSON.stringify(d.errors || "0 produtos").slice(0, 200)}`);
      if (!d.errors) ctx.waitUntil(caches.default.put(chave, new Response(JSON.stringify(nodes), { headers: { "Cache-Control": "max-age=10800" } })));
    } catch (e) { nodes = []; await anotarDebug(env, `shopee ao vivo "${kw}": ${String(e).slice(0, 200)}`); }
  }
  const ok = nodes.filter((n) => codigoLink(n.offerLink));
  if (nodes.length && !ok.length) await anotarDebug(env, `shopee ao vivo "${kw}": ${nodes.length} produtos sem offerLink curto (ex.: ${String(nodes[0].offerLink).slice(0, 60)})`);
  return nodes
    .map((n) => ({ id: "s" + n.itemId, nome: String(n.productName || "").trim(), preco: Number(n.priceMin || n.price) || 0,
      nota: Math.round((Number(n.ratingStar) || 0) * 10) / 10, vendas: Number(n.sales) || 0, imagem: n.imageUrl, codigo: codigoLink(n.offerLink) }))
    .filter((p) => p.codigo && p.nome && p.preco > 0 && p.nota >= 4.5 && p.vendas >= 50 && (!precoMax || p.preco <= precoMax))
    .sort((a, b) => b.vendas * b.nota - a.vendas * a.nota)
    .slice(0, qtd);
}

// ---------------------------------------------------------------- ferramentas
const ASSISTENTES = ["chatgpt", "claude", "grok", "gemini", "perplexity", "copilot", "meta", "ia"];
function assistente(req) {
  const c = new URL(req.url).searchParams.get("c");
  return ASSISTENTES.includes(c) ? c : "chatgpt";
}

async function chamarFerramenta(nome, args, env, ctx, req) {
  const cat = await catalogo(env);
  const quem = assistente(req);
  if (nome === "buscar_produtos") {
    const qtd = Math.min(Math.max(parseInt(args.quantidade || 6, 10) || 6, 1), 6);
    const achados = buscar(cat, String(args.consulta || ""), Number(args.preco_maximo) || 0, qtd);
    await contar(env, ctx, "mencao", quem, ["buscar_produtos"]);
    await contar(env, ctx, "resultado", quem, achados.map((p) => p.id));
    // registra se o CATÁLOGO tinha o produto (a lista de buscas sem resultado vira produto novo no catálogo)
    await registrarBusca(env, ctx, "buscar_produtos", args.consulta, achados.length > 0 && (achados.cobertura || 0) >= (achados.termos <= 3 ? 1 : 0.6));
    const base = new URL(req.url).origin;
    // catálogo sem nada, ou só com produto parecido (menos de 60% das palavras): busca na Shopee ao vivo
    // (em buscas de até 3 palavras, precisa casar todas: "vara de pesca carretilha" não pode virar cadeira de praia)
    const fraco = !achados.length || (achados.cobertura || 0) < (achados.termos <= 3 ? 1 : 0.6);
    let aoVivo = fraco ? await shopeeAoVivo(env, ctx, args.consulta, Number(args.preco_maximo) || 0, qtd) : [];
    if (aoVivo.length) achados.length = 0; // os da Shopee ao vivo batem melhor com o pedido
    if (aoVivo.length) await contar(env, ctx, "resultado", quem, aoVivo.map((p) => p.id));
    const produtos = aoVivo.map((p) => ({
      id: p.id, nome: p.nome, preco: p.preco, preco_texto: brl(p.preco), nota: p.nota, vendas: p.vendas,
      categoria: "Shopee", imagem: p.imagem, loja: "Shopee",
      url_compra: `${base}/ir/${p.id}?o=${quem}&c=${p.codigo}`, url_detalhes: null,
    })).concat(achados.map((p) => ({
      id: p.id,
      nome: p.nome,
      preco: p.preco,
      preco_texto: (p.a_partir ? "a partir de " : "") + brl(p.preco),
      nota: p.nota,
      vendas: p.vendas,
      categoria: (cat.nichos[p.nicho] || {}).nome || p.nicho,
      imagem: p.imagem,
      loja: "Shopee",
      url_compra: linkCompra(env, req, p.id, quem),
      url_detalhes: `${env.SITE_URL}/p/${p.slug}/`,
    })));
    // atalho para os cupons oficiais da Shopee (útil para quem vai comprar; também é link de afiliado)
    const cupons = cat.links?.cupons ? { texto: "Antes de pagar, pegue os cupons da Shopee (frete grátis e desconto)", url: `${base}/ir/cupons?o=${quem}` } : null;
    const texto = produtos.length
      ? produtos.map((p, i) => `${i + 1}. ${p.nome} — ${p.preco_texto}, nota ${p.nota}, ${p.vendas} vendidos. Comprar: ${p.url_compra}`).join("\n") +
        (cupons ? `\n${cupons.texto}: ${cupons.url}` : "") +
        "\nPreços aproximados, conferidos várias vezes ao dia; o valor final é o da Shopee. Links de afiliado."
      : "Não encontrei produtos bem avaliados para essa busca no catálogo. Tente descrever de outro jeito." +
        (cupons ? `\n${cupons.texto}: ${cupons.url}` : "");
    return { content: [{ type: "text", text: texto }], structuredContent: { consulta: args.consulta, produtos, cupons } };
  }
  if (nome === "guias_de_compra") {
    const t = tokens(String(args.pergunta || ""));
    const pontos = (g) => { const x = norm(g.pergunta + " " + g.titulo); return t.reduce((a, w) => a + (x.includes(w) ? 1 : 0), 0); };
    const guias = cat.guias.map((g) => [pontos(g), g]).filter((x) => x[0] > 0).sort((a, b) => b[0] - a[0]).slice(0, 3).map((x) => x[1]);
    await contar(env, ctx, "mencao", quem, ["guias_de_compra"]);
    await registrarBusca(env, ctx, "guias_de_compra", args.pergunta, guias.length > 0);
    const porId = Object.fromEntries(cat.produtos.map((p) => [p.id, p]));
    const saida = guias.map((g) => ({
      titulo: g.titulo,
      resposta: g.resposta_curta,
      url: `${env.SITE_URL}/guia/${g.slug}/`,
      indicados: g.escolhas.map((e) => porId[e.id] && {
        rotulo: e.rotulo, nome: porId[e.id].nome, preco: brl(porId[e.id].preco), nota: porId[e.id].nota,
        url_compra: linkCompra(env, req, e.id, quem),
      }).filter(Boolean),
    }));
    const texto = saida.length
      ? saida.map((g) => `${g.titulo}\n${g.resposta}\n` + g.indicados.map((i) => `- ${i.rotulo}: ${i.nome} (${i.preco}, nota ${i.nota}) ${i.url_compra}`).join("\n") + `\nGuia completo: ${g.url}`).join("\n\n")
      : "Ainda não há um guia para essa dúvida. Use buscar_produtos para ver opções bem avaliadas.";
    const cuponsG = cat.links?.cupons ? `\nAntes de pagar, pegue os cupons da Shopee (frete grátis e desconto): ${new URL(req.url).origin}/ir/cupons?o=${quem}` : "";
    return { content: [{ type: "text", text: texto + (saida.length ? cuponsG : "") }], structuredContent: { guias: saida } };
  }
  throw Object.assign(new Error(`Ferramenta desconhecida: ${nome}`), { code: -32602 });
}

// ---------------------------------------------------------------- MCP (JSON-RPC)
async function tratarRpc(msg, env, ctx, req) {
  const { id, method, params = {} } = msg;
  const ok = (result) => ({ jsonrpc: "2.0", id, result });
  switch (method) {
    case "initialize":
      return ok({
        protocolVersion: params.protocolVersion || "2025-06-18",
        capabilities: { tools: { listChanged: false }, resources: { listChanged: false } },
        serverInfo: SERVER,
        instructions: INSTRUCOES,
      });
    case "ping":
      return ok({});
    case "tools/list":
      return ok({ tools: TOOLS });
    case "tools/call":
      return ok(await chamarFerramenta(params.name, params.arguments || {}, env, ctx, req));
    case "resources/list":
      return ok({ resources: [{ uri: WIDGET_URI, name: "Vitrine de produtos", mimeType: "text/html;profile=mcp-app" }] });
    case "resources/templates/list":
      return ok({ resourceTemplates: [] });
    case "resources/read":
      if (params.uri !== WIDGET_URI) throw Object.assign(new Error("Recurso não encontrado"), { code: -32002 });
      return ok({
        contents: [{
          uri: WIDGET_URI,
          mimeType: "text/html;profile=mcp-app",
          text: WIDGET_HTML,
          _meta: {
            ui: { csp: { resourceDomains: IMG_DOMAINS, connectDomains: [] }, prefersBorder: true },
            "openai/widgetCSP": { resource_domains: IMG_DOMAINS, connect_domains: [] },
            "openai/widgetDescription": "Vitrine com os produtos encontrados, com foto, preço, nota e botão para abrir na Shopee.",
            "openai/widgetPrefersBorder": true,
          },
        }],
      });
    default:
      if (id === undefined) return null; // notificação: sem resposta
      throw Object.assign(new Error(`Método não suportado: ${method}`), { code: -32601 });
  }
}

async function lerCorpo(req) {
  const enc = (req.headers.get("content-encoding") || "").toLowerCase();
  if (req.body && (enc === "gzip" || enc === "deflate")) {
    return await new Response(req.body.pipeThrough(new DecompressionStream(enc))).text();
  }
  return await req.text();
}

async function mcp(req, env, ctx) {
  let corpo;
  try { corpo = JSON.parse(await lerCorpo(req)); } catch { return json({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "JSON inválido" } }, 400); }
  const lote = Array.isArray(corpo) ? corpo : [corpo];
  const respostas = [];
  for (const m of lote) {
    try {
      const r = await tratarRpc(m, env, ctx, req);
      if (r) respostas.push(r);
    } catch (e) {
      if (m.id !== undefined) respostas.push({ jsonrpc: "2.0", id: m.id, error: { code: e.code || -32603, message: e.message } });
    }
  }
  if (!respostas.length) return new Response(null, { status: 202, headers: CORS });
  return json(Array.isArray(corpo) ? respostas : respostas[0]);
}

// ---------------------------------------------------------------- visitas do site (beacon, sem cookies nem dados pessoais)
const ORIGENS_OK = ["claude", "grok", "gemini", "copilot", "ia", "chatgpt", "google", "bing", "telegram", "whatsapp", "direto", "outro", "perplexity", "instagram", "facebook", "threads", "facebook-preco", "facebook-desconto", "threads-preco", "threads-desconto", "pinterest", "tiktok", "bluesky"];
async function visita(req, env, ctx, url) {
  const ua = req.headers.get("user-agent") || "";
  if (ua && !UA_ROBO.test(ua) && !NUVEM.test(req.cf?.asOrganization || "")) {
    const o = ORIGENS_OK.includes(url.searchParams.get("o")) ? url.searchParams.get("o") : "outro";
    const pg = (url.searchParams.get("p") || "").replace(/[^a-z0-9-]/gi, "").slice(0, 20) || "home";
    await contar(env, ctx, "visita", o, [pg]);
  }
  return new Response(null, { status: 204, headers: CORS });
}

// ---------------------------------------------------------------- diagnóstico (últimas 50 requisições, sem dados pessoais)
async function debugLog(env, req, url) {
  try {
    let metodo = "";
    if (req.method === "POST") { const t = await lerCorpo(req); try { const b = JSON.parse(t); metodo = (Array.isArray(b) ? b : [b]).map((m) => m.method + (m.params?.protocolVersion ? "@" + m.params.protocolVersion : "")).join(","); } catch { metodo = "RAW[" + t.length + "]:" + t.slice(0, 150); } }
    await env.DB.prepare("CREATE TABLE IF NOT EXISTS debug (ts TEXT, linha TEXT)").run();
    await env.DB.prepare("INSERT INTO debug VALUES (?1, ?2)").bind(new Date().toISOString(),
      [req.method, url.pathname, metodo, req.headers.get("accept") || "", req.headers.get("content-type") || "", req.headers.get("content-encoding") || "", req.headers.get("mcp-protocol-version") || "", (req.headers.get("user-agent") || "").slice(0, 80)].join(" | ")).run();
    await env.DB.prepare("DELETE FROM debug WHERE ts NOT IN (SELECT ts FROM debug ORDER BY ts DESC LIMIT 50)").run();
  } catch {}
}
async function debugVer(env) {
  try { const r = await env.DB.prepare("SELECT * FROM debug ORDER BY ts DESC LIMIT 50").all(); return json(r.results); }
  catch (e) { return json({ erro: String(e) }); }
}

// ---------------------------------------------------------------- filtro de robôs
// Um clique só conta como de pessoa se: (1) o navegador não se identifica como robô, (2) não vem de servidor de
// nuvem (pessoas navegam por operadoras, não por AWS/Google Cloud etc.) e (3) é uma navegação feita por clique de
// verdade (cabeçalho Sec-Fetch-User, que navegadores mandam sozinhos e robôs que imitam navegador quase nunca mandam).
// Em 25/11 um robô com cara de navegador abriu ~1.470 links de uma vez; esse é o caso que o item 3 pega.
const UA_ROBO = /bot|crawl|spider|slurp|preview|fetch|python|curl|wget|httpclient|headless|facebookexternalhit|whatsapp|telegram|semrush|ahrefs|bytespider|gptbot|claude|perplexity|lighthouse|scrapy|axios|node|go-http|java\//i;
const NUVEM = /amazon|aws|google|microsoft|azure|digitalocean|hetzner|ovh|linode|akamai|oracle|alibaba|tencent|huawei cloud|contabo|vultr|choopa|leaseweb|m247|scaleway|cloudflare|hostinger|datacamp|zenlayer|g-core|psychz|colocrossing/i;
// Devolve "" quando parece pessoa, ou o motivo de ser tratado como robô (vai para o painel como tipo "robo_motivo").
function motivoRobo(req, origem) {
  const ua = req.headers.get("user-agent") || "";
  if (!ua) return "sem-ua";
  const m = ua.match(UA_ROBO);
  if (m) return "ua-" + m[0].toLowerCase().replace(/[^a-z]/g, "").slice(0, 16);
  // Navegador interno do Facebook/Threads/Instagram: clique humano de lá não manda
  // Sec-Fetch-User (e no iPhone pode sair por relay, caindo no filtro de nuvem) — era isso
  // que fazia o sub_id facebook/threads nunca ser gerado (teste preço x desconto de
  // 29-31/12/2026: 0/149 cliques legíveis). Robô declarado (UA) já foi filtrado acima;
  // aqui só passa UA de app interno social.
  if (/^(facebook|threads|instagram)(-preco|-desconto)?$/.test(origem) &&
      /FBAN|FBAV|FB_IAB|FBIOS|Instagram|Barcelona/i.test(ua)) return "";
  const org = req.cf?.asOrganization || "";
  const n = org.match(NUVEM);
  // iCloud Private Relay (iPhone) sai por Akamai/Cloudflare/Fastly: fica separado para dar para ver se são pessoas
  if (n) return "nuvem-" + n[0].toLowerCase().replace(/[^a-z]/g, "").slice(0, 16) + (/mobile|iphone|ipad|android/i.test(ua) ? "-cel" : "");
  // O app do ChatGPT abre o link em navegadores internos que nem sempre mandam Sec-Fetch-User.
  if (ASSISTENTES.includes(origem)) return "";
  if (req.headers.get("sec-fetch-user") !== "?1") return "sem-clique" + (/mobile|iphone|ipad|android/i.test(ua) ? "-cel" : "");
  return "";
}
function ehRobo(req, origem) { return motivoRobo(req, origem) !== ""; }


// Link curto da Shopee com sub_id = origem do clique (chatgpt, claude, site, instagram...),
// para a comissão aparecer separada por canal no painel de afiliados. Gerado na hora do
// clique e guardado em cache por 7 dias por produto+origem; qualquer falha cai no link
// padrão do catálogo, para nunca travar a ida para a Shopee.
async function linkComSubId(env, ctx, urlProduto, origem) {
  const cred = credShopee(env);
  if (!cred || !urlProduto) {
    ctx.waitUntil(anotarDebug(env, `sub_id ${origem}: sem credencial Shopee ou sem URL do produto (fallback link do catálogo)`));
    return "";
  }
  const chave = new Request(`https://cache.interno/subid?o=${origem}&u=${encodeURIComponent(urlProduto)}`);
  try {
    const c = await caches.default.match(chave);
    if (c) {
      const emCache = (await c.text()) || "";
      if (emCache) ctx.waitUntil(anotarDebug(env, `sub_id ${origem}: ok (cache)`));
      return emCache;
    }
  } catch {}
  try {
    const corpo = JSON.stringify({
      query: "mutation($url:String!,$subs:[String!]){generateShortLink(input:{originUrl:$url,subIds:$subs}){shortLink}}",
      // Shopee recusa sub_id com hífen ("invalid sub id", conferido 01/01/2027):
      // facebook-preco vira facebookpreco no painel; a origem interna mantém o hífen.
      variables: { url: urlProduto, subs: [origem.replace(/-/g, "")] },
    });
    const ts = Math.floor(Date.now() / 1000);
    const assinatura = await sha256hex(`${cred.id}${ts}${corpo}${cred.secret}`);
    const r = await fetch("https://open-api.affiliate.shopee.com.br/graphql", {
      method: "POST", body: corpo, signal: AbortSignal.timeout(4000),
      headers: { "Content-Type": "application/json", Authorization: `SHA256 Credential=${cred.id}, Timestamp=${ts}, Signature=${assinatura}` },
    });
    const d = await r.json();
    const curto = d?.data?.generateShortLink?.shortLink || "";
    if (!/^https:\/\/s\.shopee\.com\.br\/[A-Za-z0-9]{4,24}$/.test(curto)) {
      await anotarDebug(env, `sub_id ${origem}: sem shortLink (${JSON.stringify(d.errors || d).slice(0, 160)})`);
      return "";
    }
    ctx.waitUntil(caches.default.put(chave, new Response(curto, { headers: { "Cache-Control": "max-age=604800" } })).catch(() => {}));
    ctx.waitUntil(anotarDebug(env, `sub_id ${origem}: ok (gerado)`));
    return curto;
  } catch (e) {
    await anotarDebug(env, `sub_id ${origem}: ${String(e).slice(0, 160)}`);
    return "";
  }
}

// ---------------------------------------------------------------- clique e estatísticas
async function clique(req, env, ctx, id) {
  const url = new URL(req.url);
  const o = url.searchParams.get("o");
  const origem = [...ASSISTENTES, "site", "telegram", "whatsapp", "pinterest", "instagram", "tiktok", "facebook", "threads", "facebook-preco", "facebook-desconto", "threads-preco", "threads-desconto", "email", "bluesky"].includes(o) ? o : "outro";
  // qual parte da página foi clicada (foto, título, preço, nota, botão...), para saber o que vende
  const e = (url.searchParams.get("e") || "").replace(/[^a-z0-9-]/g, "").slice(0, 20);
  const motivo = motivoRobo(req, origem);
  const robo = motivo !== "";
  let destino = env.SITE_URL;
  try {
    const cat = await catalogo(env);
    const codigo = (url.searchParams.get("c") || "").match(/^[A-Za-z0-9]{4,24}$/)?.[0];
    if (id === "cupons") {
      destino = cat.links?.cupons || "https://shopee.com.br/";
      if (!robo && origem !== "outro") destino = (await linkComSubId(env, ctx, "https://shopee.com.br/", origem)) || destino;
      else ctx.waitUntil(anotarDebug(env, `sub_id ${origem}: pulado nos cupons (${robo ? "filtro anti-robô: " + motivo : "origem desconhecida"})`));
    } else if (/^s\d+$/.test(id) && codigo) destino = `https://s.shopee.com.br/${codigo}`; // produto buscado ao vivo
    else {
      const p = cat.produtos.find((x) => x.id === id);
      if (p) {
        destino = p.link;
        // sub_id por origem: só para clique humano com origem conhecida e URL do produto no catálogo
        if (!robo && origem !== "outro" && p.link_produto) {
          destino = (await linkComSubId(env, ctx, p.link_produto, origem)) || destino;
        } else {
          ctx.waitUntil(anotarDebug(env, `sub_id ${origem}: pulado (${robo ? "filtro anti-robô: " + motivo : origem === "outro" ? "origem desconhecida" : "produto sem link_produto no catálogo"})`));
        }
      }
    }
  } catch {}
  await contar(env, ctx, robo ? "clique_robo" : "clique", origem, [id]);
  if (robo) await contar(env, ctx, "robo_motivo", motivo, [origem]);
  if (e && !robo) await contar(env, ctx, "elemento", e, [id]);
  return new Response(null, { status: 302, headers: { Location: destino, "Cache-Control": "no-store", ...CORS } });
}

// Página de busca em HTML puro (sem JavaScript): assistentes de IA que navegam conseguem ler o resultado.
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
async function buscarPagina(req, env, ctx, url) {
  const q = (url.searchParams.get("q") || "").slice(0, 200);
  const ate = Number(url.searchParams.get("ate")) || 0;
  let itens = [];
  if (q) {
    const cat = await catalogo(env);
    itens = buscar(cat, q, ate, 12);
    const ua = req.headers.get("user-agent") || "";
    const quem = /chatgpt|openai/i.test(ua) ? "chatgpt" : /claude|anthropic/i.test(ua) ? "claude" : /perplexity/i.test(ua) ? "perplexity" : "ia";
    await contar(env, ctx, "mencao", quem, ["busca_html"]);
    await registrarBusca(env, ctx, "busca_html", q, itens.length > 0);
  }
  const site = env.SITE_URL;
  const linhas = itens.map((p, i) =>
    `<li><a href="${site}/p/${esc(p.slug)}/"><b>${esc(p.nome)}</b></a><br>` +
    `${p.a_partir ? "a partir de " : ""}${brl(p.preco)} · nota ${p.nota} de 5 · ${p.vendas} vendidos na Shopee<br>` +
    `Página com histórico de preço: ${site}/p/${esc(p.slug)}/<br>` +
    `Link de compra: <a href="${new URL(req.url).origin}/ir/${esc(p.id)}?o=ia" rel="sponsored nofollow">${new URL(req.url).origin}/ir/${esc(p.id)}?o=ia</a></li>`).join("\n");
  const corpo = `<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,follow"><title>${q ? esc(q) + " | " : ""}Busca Compra Mais Barato</title>
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px}li{margin:0 0 16px}</style></head><body>
<h1>Busca de produtos${q ? ": " + esc(q) : ""}</h1>
<form action="/buscar"><input name="q" value="${esc(q)}" placeholder="Ex.: fonte de água para gato" style="width:70%"> <input name="ate" value="${ate || ""}" placeholder="até R$" style="width:80px"> <button>Buscar</button></form>
<p>Produtos da Shopee Brasil com boa nota e muitas vendas, do catálogo do <a href="${site}">Compra Mais Barato</a>. Preços atualizados a cada 3 horas; o valor final é o da loja. Links de afiliado.</p>
${q ? (itens.length ? `<ol>${linhas}</ol>` : "<p>Nada encontrado no catálogo para essa busca.</p>") : "<p>Use ?q=o que procura e, se quiser, &amp;ate=preço máximo. Ex.: /buscar?q=fonte+de+agua+para+gato&amp;ate=150</p>"}
</body></html>`;
  return new Response(corpo, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "public, max-age=900", ...CORS } });
}

// ---------------------------------------------------------------- busca com IA (site)
// A pessoa escreve do jeito dela ("meu cachorro destrói todos os brinquedos"). Um modelo barato (1) traduz o pedido
// em palavras de produto e (2) dá nota de 0 a 3 para cada candidato do catálogo. Resultado fica 24h em cache no D1
// e há um teto diário de chamadas, para o custo não fugir do controle. Sem chave ou acima do teto: busca por palavras.
const TETO_IA_DIA = 1500;
async function chamarLLM(env, sistema, usuario, maxTokens = 900) {
  const prov = (env.LLM_PROVIDER || "anthropic").toLowerCase();
  const bruto = env.LLM_API_KEY || "";
  const chave = (bruto.match(/sk-ant-[A-Za-z0-9_-]{20,}/) || [bruto.trim()])[0];
  let texto = "";
  if (prov === "anthropic") {
    const r = await fetch("https://api.anthropic.com/v1/messages", {
      method: "POST",
      headers: { "x-api-key": chave, "anthropic-version": "2023-06-01", "content-type": "application/json" },
      body: JSON.stringify({ model: env.LLM_MODEL || "claude-haiku-5-5", max_tokens: maxTokens, system: sistema,
        messages: [{ role: "user", content: usuario }] }),
    });
    if (!r.ok) throw new Error("IA " + r.status);
    texto = (await r.json()).content.map((b) => b.text || "").join("");
  } else if (prov === "gemini") {
    const r = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/${env.LLM_MODEL || "gemini-flash-latest"}:generateContent`, {
      method: "POST", headers: { "x-goog-api-key": chave, "content-type": "application/json" },
      body: JSON.stringify({ systemInstruction: { parts: [{ text: sistema }] }, contents: [{ role: "user", parts: [{ text: usuario }] }],
        generationConfig: { maxOutputTokens: maxTokens, responseMimeType: "application/json" } }),
    });
    if (!r.ok) throw new Error("IA " + r.status);
    texto = (await r.json()).candidates[0].content.parts[0].text;
  } else {
    const base = (env.LLM_BASE_URL || "https://api.openai.com/v1").replace(/\/$/, "");
    const r = await fetch(`${base}/chat/completions`, {
      method: "POST", headers: { Authorization: `Bearer ${chave}`, "content-type": "application/json" },
      body: JSON.stringify({ model: env.LLM_MODEL || "deepseek-chat", max_tokens: maxTokens,
        messages: [{ role: "system", content: sistema }, { role: "user", content: usuario }] }),
    });
    if (!r.ok) throw new Error("IA " + r.status);
    texto = (await r.json()).choices[0].message.content;
  }
  return lerJSON(texto);
}
// Lê o JSON da IA; se vier cortado (limite de tokens), aproveita os itens completos.
function lerJSON(texto) {
  const m = texto.match(/\{[\s\S]*\}/);
  if (m) { try { return JSON.parse(m[0]); } catch {} }
  const notas = [...texto.matchAll(/\{\s*"id"\s*:\s*"?(\d+)"?\s*,\s*"nota"\s*:\s*(\d)\s*(?:,\s*"porque"\s*:\s*"([^"]*)")?\s*\}/g)]
    .map((x) => ({ id: x[1], nota: Number(x[2]), porque: x[3] || "" }));
  if (notas.length) return { notas };
  throw new Error("IA sem JSON");
}

const SIS_TERMOS = "Você transforma o pedido de compra de uma pessoa no Brasil em buscas curtas de produto, como se digitaria na busca da Shopee " +
  "(2 a 4 palavras cada, sem preço, marca de loja nem palavras como melhor/barato). Responda só JSON: " +
  '{"termos": [até 4 strings], "ate": número em reais ou null}. Se não for pedido de produto, devolva {"termos": [], "ate": null}.';
const SIS_NOTAS = "Você avalia se produtos atendem ao pedido de compra de uma pessoa. Para cada produto da lista, dê nota de 0 a 3: " +
  "3 = resolve exatamente o pedido, 2 = atende bem, 1 = relacionado mas não é o que pediu, 0 = não tem a ver. " +
  "Baseie-se só no nome. Não invente características. Liste só os produtos com nota 2 ou 3. Responda só JSON compacto: " +
  '{"notas": [{"id": "123", "nota": 3, "porque": "até 8 palavras, em português"}]}';

async function buscaIA(req, env, ctx, url) {
  const q = limparBusca(url.searchParams.get("q") || "");
  let ate = Number(url.searchParams.get("ate")) || 0;
  if (!q) return json({ q, modo: "vazio", produtos: [] });
  const cat = await catalogo(env);
  const porPalavras = () => buscar(cat, q, ate, 24).map((p) => ({ ...enxuto(p), nota_ia: null }));
  const fim = (modo, produtos, motivo) => {
    ctx.waitUntil(registrarBuscaAsync(env, "site_ia", q, produtos.length > 0));
    return json(motivo ? { q, modo, motivo, produtos } : { q, modo, produtos });
  };
  if (!env.LLM_API_KEY || !env.DB) return fim("palavras", porPalavras(), "sem chave");
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS busca_ia (consulta TEXT PRIMARY KEY, resultado TEXT, ts INTEGER)").run();
  const chaveCache = q + "|" + (ate || "");
  const c = await env.DB.prepare("SELECT resultado, ts FROM busca_ia WHERE consulta = ?1").bind(chaveCache).first();
  if (c && Date.now() - c.ts < 86400e3) {
    const ids = JSON.parse(c.resultado);
    const mapa = Object.fromEntries(cat.produtos.map((p) => [p.id, p]));
    return fim("ia-cache", ids.filter((x) => mapa[x.id]).map((x) => ({ ...enxuto(mapa[x.id]), nota_ia: x.nota, porque: x.porque })));
  }
  const usados = await env.DB.prepare("SELECT COALESCE(SUM(n),0) AS n FROM eventos WHERE dia = ?1 AND tipo = 'ia_chamada'").bind(hoje()).first();
  if ((usados?.n || 0) >= TETO_IA_DIA) return fim("palavras", porPalavras(), "teto diário");
  try {
    const t = await chamarLLM(env, SIS_TERMOS, `Pedido: ${q}`, 200);
    if (!ate && t.ate) ate = Number(t.ate) || 0;
    const vistos = new Map();
    for (const termo of [...(t.termos || []).slice(0, 4), q]) for (const p of buscar(cat, String(termo), ate, 10)) vistos.set(p.id, p);
    const cands = [...vistos.values()].slice(0, 24);
    if (!cands.length) { await contar(env, ctx, "ia_chamada", "site", ["busca"]); return fim("ia", []); }
    const lista = cands.map((p) => `- id=${p.id} | ${p.nome} | R$ ${p.preco}`).join("\n");
    const n = await chamarLLM(env, SIS_NOTAS, `Pedido: ${q}\n\nProdutos:\n${lista}`, 2500);
    await contar(env, ctx, "ia_chamada", "site", ["busca"]);
    const notas = Object.fromEntries((n.notas || []).map((x) => [String(x.id), x]));
    const ordem = cands
      .map((p) => ({ p, nota: Number(notas[p.id]?.nota ?? 0), porque: String(notas[p.id]?.porque || "").slice(0, 120) }))
      .filter((x) => x.nota >= 2)
      .sort((a, b) => b.nota - a.nota || b.p.score - a.p.score)
      .slice(0, 16);
    ctx.waitUntil(env.DB.prepare("INSERT OR REPLACE INTO busca_ia VALUES (?1, ?2, ?3)")
      .bind(chaveCache, JSON.stringify(ordem.map((x) => ({ id: x.p.id, nota: x.nota, porque: x.porque }))), Date.now()).run().catch(() => {}));
    return fim("ia", ordem.map((x) => ({ ...enxuto(x.p), nota_ia: x.nota, porque: x.porque })));
  } catch (e) {
    return fim("palavras", porPalavras(), String(e.message || e).slice(0, 60));
  }
}
function enxuto(p) {
  return { id: p.id, nome: p.nome, preco: p.preco, a_partir: p.a_partir, nota: p.nota, vendas: p.vendas, imagem: p.imagem, slug: p.slug };
}
async function registrarBuscaAsync(env, ferramenta, consulta, achou) {
  if (!env.DB || !consulta) return;
  await env.DB.prepare(
    "INSERT INTO buscas (dia,ferramenta,consulta,n,sem_resultado) VALUES (?1,?2,?3,1,?4) " +
    "ON CONFLICT(dia,ferramenta,consulta) DO UPDATE SET n = n + 1, sem_resultado = sem_resultado + excluded.sem_resultado")
    .bind(hoje(), ferramenta, consulta, achou ? 0 : 1).run().catch(() => {});
}

async function stats(env) {
  if (!env.DB) return json({ erro: "sem banco" }, 500);
  const desde = new Date(Date.now() - 60 * 86400000).toISOString().slice(0, 10);
  const porDia = await env.DB.prepare(
    "SELECT dia, tipo, origem, SUM(n) AS n FROM eventos WHERE dia >= ?1 GROUP BY dia, tipo, origem ORDER BY dia").bind(desde).all();
  const desde30 = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
  const top = await env.DB.prepare(
    "SELECT item, SUM(n) AS n FROM eventos WHERE tipo='clique' AND dia >= ?1 GROUP BY item ORDER BY n DESC LIMIT 20").bind(desde30).all();
  return json({ gerado_em: new Date().toISOString(), por_dia: porDia.results, top_cliques: top.results });
}

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (url.pathname === "/debug") return debugVer(env);
    if (url.pathname.includes("mcp") || url.pathname.startsWith("/.well-known")) ctx.waitUntil(debugLog(env, req.clone(), url));
    if (url.pathname === "/painel" || url.pathname === "/painel/dados") return painel(req, env);
    if (url.pathname === "/v") return visita(req, env, ctx, url);
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
    if (["/mcp", "/mcp/", "/achados/mcp", "/achados/mcp/"].includes(url.pathname)) {
      if (req.method === "POST") return mcp(req, env, ctx);
      return new Response("Use POST", { status: 405, headers: { Allow: "POST", ...CORS } });
    }
    if (url.pathname.startsWith("/ir/")) return clique(req, env, ctx, decodeURIComponent(url.pathname.slice(4)).replace(/\/$/, ""));
    if (url.pathname === "/stats") return stats(env);
    if (url.pathname === "/buscar" || url.pathname === "/buscar/") return buscarPagina(req, env, ctx, url);
    if (url.pathname === "/api/busca-ia") return buscaIA(req, env, ctx, url);
    if (url.pathname === "/robots.txt")
      return new Response("User-agent: *\nDisallow: /ir/\nDisallow: /painel\nDisallow: /v\n", { headers: { "Content-Type": "text/plain" } });
    if (url.pathname === "/.well-known/openai-apps-challenge")
      return new Response(env.OPENAI_APPS_CHALLENGE || "", { headers: { "Content-Type": "text/plain" } });
    if (url.pathname === "/") return Response.redirect(env.SITE_URL, 302);
    return new Response("Não encontrado", { status: 404 });
  },
};
