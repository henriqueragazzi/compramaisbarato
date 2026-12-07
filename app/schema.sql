-- Contadores agregados por dia. Não guarda nada que identifique pessoas.
CREATE TABLE IF NOT EXISTS eventos (
  dia TEXT NOT NULL,        -- AAAA-MM-DD (UTC)
  tipo TEXT NOT NULL,       -- mencao (o ChatGPT usou o app) | resultado (produto mostrado) | clique (foi pra loja)
  origem TEXT NOT NULL,     -- chatgpt | site | telegram | outro
  item TEXT NOT NULL,       -- id do produto, nicho ou ferramenta
  n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (dia, tipo, origem, item)
);

-- Vendas da Shopee por dia (gravado pelo robô, agents/vendas.py)
CREATE TABLE IF NOT EXISTS vendas (dia TEXT PRIMARY KEY, pedidos INTEGER, itens INTEGER, comissao REAL, valor REAL, atualizado TEXT);
CREATE TABLE IF NOT EXISTS vendas_itens (dia TEXT, item TEXT, nome TEXT, nicho TEXT, qtd INTEGER, comissao REAL, PRIMARY KEY (dia, item));

-- O que as pessoas pediram ao app no ChatGPT, agregado por dia (sem nada que identifique quem buscou).
-- sem_resultado = quantas dessas buscas não acharam nada no catálogo (sinal de produto que falta).
CREATE TABLE IF NOT EXISTS buscas (
  dia TEXT NOT NULL,
  ferramenta TEXT NOT NULL, -- buscar_produtos | guias_de_compra
  consulta TEXT NOT NULL,
  n INTEGER NOT NULL DEFAULT 0,
  sem_resultado INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (dia, ferramenta, consulta)
);

-- Limpeza única (idempotente): em 25/11/2026 um robô com cara de navegador abriu ~1.470 links /ir/ do site
-- de uma vez. Esses cliques passam para clique_robo. Depois da primeira execução não sobra nada para mover.
INSERT INTO eventos (dia, tipo, origem, item, n)
  SELECT dia, 'clique_robo', origem, item, n FROM eventos WHERE dia = '2026-11-25' AND tipo = 'clique' AND origem = 'site'
  ON CONFLICT(dia, tipo, origem, item) DO UPDATE SET n = n + excluded.n;
DELETE FROM eventos WHERE dia = '2026-11-25' AND tipo = 'clique' AND origem = 'site';
