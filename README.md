# De Olho no Texto

Monitoramento do Congresso Nacional para alertar a população sobre o que está
sendo votado — antes de virar lei. Leitura dos textos oficiais (Câmara e
Senado), em linguagem simples, com a fonte oficial linkada em cada alerta.

## Como funciona

1. **Motor de monitoramento** (GitHub Actions, custo R$ 0): consulta as APIs
   oficiais da Câmara (`dadosabertos.camara.leg.br/api/v2`) e do Senado
   (`legis.senado.leg.br/dadosabertos`), detecta mudanças reais em
   proposições acompanhadas e extrai os links oficiais das respostas da API
   — nenhum link é inventado.
2. **Revisão humana**: nada é publicado sem aprovação.
3. **Publicação**: os alertas aprovados vão para a página do Facebook
   [De Olho no Texto](https://www.facebook.com/profile.php?id=61597665921242).

## Status

Fase 1 — validação do motor. O workflow `teste-apis.yml` verifica se o runner
do GitHub Actions alcança as APIs da Câmara e do Senado e extrai o link
oficial da PEC 26/2026. O resultado fica em `resultados/teste-apis.json`.

## Estrutura

- `.github/workflows/teste-apis.yml` — workflow de teste de conectividade
- `resultados/` — resultados das execuções do motor

## Regras

- Só vale fonte oficial (camara.leg.br, senado.leg.br, legis.senado.leg.br,
  planalto.gov.br, in.gov.br, stf.jus.br).
- Nenhum dado pessoal, credencial ou token neste repositório.
- Nenhum fato sem citação literal do texto oficial.
