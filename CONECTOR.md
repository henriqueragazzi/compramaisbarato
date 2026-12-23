# Achados CMB — conector MCP do Compra Mais Barato

Conecte o catálogo do [Compra Mais Barato](https://compramaisbarato.com.br) ao seu assistente de IA e peça do seu jeito: *"fonte de água para gato até 150 reais"*, *"presente para sogra que gosta de cozinhar"*. Ele responde com produtos da Shopee Brasil bem avaliados, com preço do dia e link da loja.

É **grátis, não pede login e só lê o catálogo**: não compra nada e recebe apenas o texto da busca, sem dados que identifiquem você. Os links são de afiliado; você paga o mesmo preço.

Página oficial com passo a passo: https://compramaisbarato.com.br/conectar/

## Endereço do servidor (MCP remoto, Streamable HTTP, sem autenticação)

```
https://app.compramaisbarato.com.br/mcp
```

- **ChatGPT:** procure o app **Achados CMB** nos apps do ChatGPT e toque em conectar. Se ainda não aparecer, adicione à mão nas configurações de apps/conectores (modo desenvolvedor) com o endereço acima.
- **Claude:** Configurações › Conectores › Adicionar conector personalizado, nome "Compra Mais Barato", endereço `https://app.compramaisbarato.com.br/mcp?c=claude`
- **Grok:** em Conectores, crie um conector personalizado com `https://app.compramaisbarato.com.br/mcp?c=grok`
- **Gemini e outros assistentes MCP:** `https://app.compramaisbarato.com.br/mcp?c=ia`

Configuração genérica (clientes que aceitam JSON):

```json
{
  "mcpServers": {
    "achados-cmb": {
      "type": "streamable-http",
      "url": "https://app.compramaisbarato.com.br/mcp"
    }
  }
}
```

## Ferramentas

- **buscar_produtos** — acha produtos pelo que você descreve, com orçamento opcional (`consulta`, `preco_maximo`, `quantidade` até 6). Retorna produtos da Shopee Brasil bem avaliados, com preço, nota, vendas e link para a loja.
- **guias_de_compra** — para quando você quer ajuda para escolher entre opções ("qual o melhor purificador de água para casa?"). Retorna os guias do site com a resposta curta e os produtos indicados.

Preços conferidos várias vezes ao dia; o valor final é o da loja no momento da compra.

## Exemplos de perguntas

- "Acha uma fonte de água para gato até R$ 150, bem avaliada."
- "Preciso de um presente para minha sogra que gosta de cozinhar, até R$ 100."
- "Qual o melhor purificador de água custo-benefício para casa?"
- "Monta uma lista para organizar uma cozinha pequena gastando pouco."
- "Compara opções de sofá retrátil bom e barato e me diz qual vale mais a pena."
- "Quero utilidades de limpeza para banheiro que facilitem a faxina."

## Registro em diretórios

O arquivo [`server.json`](server.json) na raiz deste repositório descreve o servidor no formato do [registro oficial MCP](https://registry.modelcontextprotocol.io) (nome `br.com.compramaisbarato/achados-cmb`, servidor remoto, sem pacote).
