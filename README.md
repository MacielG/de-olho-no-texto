# De Olho no Texto

Monitoramento do Congresso Nacional para alertar a população sobre o que está
sendo votado — antes de virar lei. Leitura dos textos oficiais (Câmara e
Senado), em linguagem simples, com a fonte oficial linkada em cada alerta.

## Como funciona

1. **Motor de monitoramento** (`motor.py`, GitHub Actions, custo R$ 0):
   consulta as APIs oficiais da Câmara (`dadosabertos.camara.leg.br/api/v2`)
   e do Senado (`legis.senado.leg.br/dadosabertos`), detecta mudanças reais
   em proposições acompanhadas e extrai os links oficiais das respostas da
   API — nenhum link é inventado.
2. **Alerta em rascunho**: quando há mudança real, o motor monta o alerta
   no template fixo do projeto e o deixa na fila
   (`resultados/alerta-rascunho.md`). Nada é publicado sem passar por aqui.
3. **Publicação** (`publicar.py`): o workflow publica o primeiro alerta da
   fila na página do Facebook
   [De Olho no Texto](https://www.facebook.com/profile.php?id=61597665921242)
   — **só com dry_run=false** (veja "Modo seguro" abaixo).

## O motor (Fase 1)

**O que ele vigia:** PEC 26/2026 (Câmara id 2664325) e PL 6155/2026
(o id da Câmara é resolvido na hora pela busca por sigla/número/ano).
Para cada proposição, ele consulta: detalhe (`/proposicoes/{id}`),
tramitações (`/tramitacoes`), relacionadas (`/relacionadas` — é aqui que
entram substitutivos e emendas, com ID próprio), votações (`/votacoes`) e
o processo no Senado (`/processo` — os endpoints antigos `/materia`
estão DEPRECADOS). A pauta do Plenário vem de `/eventos` +
`/eventos/{id}/pauta` (só órgão PLEN em v0; comissões ficam para depois).

**Camada 1 — vigia de metadados:** SHA-256 do estado canônico de cada
proposição. Sem mudança, a corrida encerra sem baixar texto e sem gastar
nada.

**Camada 3 — detector determinístico:** diff estrutural (difflib) +
bandeiras vermelhas por regex ("na forma da lei", "regulamento",
"precatório", "CNJ", "BPC", "LOAS", "salário mínimo", "sem prazo",
"suspensão", "escala", "jornada", "revogam-se") + verificador de
referências fantasmas (tabela local, só com entradas verificadas — hoje
só o art. 149, § 5º da Constituição, que ainda não existe).

**Primeira corrida = BASELINE:** registra o estado atual e não gera
alerta (não há estado anterior para comparar). A partir da segunda,
qualquer mudança real vira alerta. Exceção: alerta de pauta (proposição
que entrou na Ordem do Dia) dispara já na primeira corrida, porque fala
de uma votação futura, não de uma mudança passada.

**Baseline oca não existe:** se alguma fonte falhar (ex.: HTTP 400), a
corrida marca os dados como incompletos (`dados_completos: false`,
`mudou: null`), preserva o estado anterior e NÃO afirma "sem mudança".
O hash só é calculado e guardado com todas as fontes em HTTP 200, e o
alerta só nasce quando os dados de comparação existem de fato. Uma
corrida com fontes falhando nunca estabelece baseline: a próxima
corrida tenta de novo.

**Pauta 400 = evento sem pauta:** a API responde 400 (em vez de lista
vazia) para eventos sem pauta, como sessões solenes. O motor trata
como "sem pauta", sem registrar erro — mas se TODAS as pautas
retornarem 400, o resumo sinaliza (`pauta_todas_400: true`), porque
pode ser parâmetro errado na URL.

**Lição da primeira corrida real (11/12/2026 06:38 BRT):** `/tramitacoes`,
`/relacionadas`, `/votacoes` e `/eventos/{id}/pauta` retornaram HTTP 400
para PEC 26 e PL 6155, enquanto `/detalhe`, `/eventos` e o Senado davam
200. A API valida os parâmetros e devolve 400 para os que não reconhece
(ex.: `ordenarPor` inválido — confirmado em testes de campo de
24/11/2026). Por isso o motor NÃO envia `ordenarPor` e ordena
localmente por `dataHora`. A sonda (`sonda-api.py`, workflow
`sonda-api.yml`) chama as URLs exatas e variantes no GitHub Actions e
imprime o corpo do erro da API, para o ajuste fino dos parâmetros.

**Um alerta por proposição mudada, por corrida.** Os alertas entram
numa fila (`estado.json` → `fila_alertas`) e são publicados um por
corrida — sem spam e sem perder alerta: se a postagem falhar ou estiver
em dry_run, o alerta aguarda na fila para a próxima corrida.

**Fonte DOU — sanção/publicação (20/12/2026, `DESENHO-INLABS-DOU.md`):**
uma vez por dia, na primeira corrida a partir do meio-dia de Brasília,
o motor confere a Seção 1 do Diário Oficial da União pela busca pública
sem login da Imprensa Nacional (`pesquisa.in.gov.br` — GET da página de
busca para a sessão + POST do formulário, o fluxo completo). Procura,
por proposição, o ato de sanção: o padrão "sancionado, se transforma na
Lei nº …" e o número da lei resultante quando a tramitação já o
registra (para PEC, a promulgação como Emenda Constitucional). Sanção
confirmada no trecho do resultado vira alerta `sancao_publicada` com o
link público do ato (`visualiza/index.jsp?jornal=515&pagina=N&data=…`)
como fonte oficial. A estreia da fonte é **baseline** (registra sem
alertar, como a pauta), a sanção registrada fica em
`estado.json → proposicoes[apelido].dou` e nunca gera segundo alerta, e
se a busca falhar (HTTP ou bloqueio do portal) o dia não é marcado como
conferido e o estado da fonte é preservado — falha nunca vira "sem
sanção" silencioso. Risco conhecido: o WAF do portal rejeitou o POST
por script a partir da VM de desenvolvimento em 20/12/2026; o fluxo de
sessão reproduz o caminho do navegador que funcionou na prova da rota.
**Plano B (20/12/2026, desenho §8):** a busca foi bloqueada pelo WAF
também a partir do GitHub Actions (corrida das 14h08: HTTP 200 com
zero itens, `verificado: false`) — quando a busca falha, a
conferência do dia cai para a **varredura da edição pelo
visualizador oficial**: o índice (`visualiza/index.jsp`) declara o
total de páginas da Seção 1, cada página é um PDF de texto digital do
servlet `INPDFViewer` (a URL precisa de `totalArquivos`, senão
algumas páginas voltam como erro de captcha) e o texto é extraído
por um extrator stdlib próprio (sem OCR — a página já nasce texto).
Os mesmos sinais são procurados em janelas ao redor das âncoras, com
a mesma confirmação conservadora; página que não responde torna a
varredura incompleta e o dia não é marcado. A varredura é cacheada
por edição dentro da corrida (os 7 alvos dividem a mesma leitura) e a
edição regular da Seção 1 é a cobertura — edições extras (jornais
600+) ficam fora, limitação registrada no desenho.

**Regras duras do motor:**
- Nunca inventa link nem placar. O link oficial vem da API
  (`urlInteiroTeor`, senão `uri`). Sem link oficial, o alerta fica como
  rascunho (`publicaria: false`) e nunca é postado.
- O placar só entra no alerta se a API de votações devolver os números.
- `urlInteiroTeor` em PDF é registrado, mas o texto não é extraído com
  stdlib (camada 2, com PyMuPDF, fica para depois). Em HTML, só o
  verificador de referências fantasmas roda sobre o texto.
- O motor nunca toca no Facebook: não há nenhuma referência à Graph API
  no `motor.py` (garantido por teste). A postagem é só do `publicar.py`.

## Cronograma

Horários em UTC (Brasília = UTC-3), no workflow `motor.yml`:
- ter a qui, 11:00–23:59 UTC (08:00–20:59 BRT): a cada 30 min
- qua a sex, 00:00–04:59 UTC (ter a qui, 21:00–01:59 BRT): a cada 30 min
- demais horários: a cada 2h

Um grupo de concorrência impede duas corridas ao mesmo tempo; se a
corrida de 2h cair dentro da janela de plenário, ela aguarda na fila e,
ao rodar, já encontra o estado atualizado — sem alerta duplicado.

## Modo seguro (dry_run)

O padrão é **não postar**. O workflow só chama `publicar.py` quando
`dry_run` é `'false'`:
- Em `dry_run=true` (padrão): o motor detecta, monta o rascunho em
  `resultados/alerta-rascunho.md` e acumula a fila. Nada vai para o
  Facebook.
- Para testar a postagem real: Actions → Motor De Olho no Texto → Run
  workflow → `dry_run: false` (com um alerta na fila).
- Para ligar a postagem real de vez: depois de validar, troque o padrão
  `'true'` por `'false'` na linha `DRY_RUN: ${{ inputs.dry_run || 'true' }}`
  do `motor.yml`.

Sem o segredo `FACEBOOK_PAGE_TOKEN`, o motor segue detectando e
salvando rascunhos; `publicar.py` registra o motivo e não posta.

## Postagem direta

O robô publica sozinho na Página via API oficial do Facebook (Graph API),
sem passar pela Muse:

- **Segredo:** `FACEBOOK_PAGE_TOKEN` — token de acesso da Página
  (Page access token) com a permissão `pages_manage_posts`. Ele é gerado
  a partir do aplicativo do Facebook criado para o projeto (Meta for
  Developers) e convertido em token de longa duração da Página. O valor
  vive **somente** nos segredos do repositório (Settings → Secrets and
  variables → Actions). Nunca aparece em código, em log ou em arquivo.
- **Como o robô resolve a Página:** o workflow chama
  `GET https://graph.facebook.com/v21.0/me` com o token e usa o `id`
  devolvido pela API — nenhum ID é fixado no código.
- **Como publica:** `POST https://graph.facebook.com/v21.0/{page-id}/feed`
  com `Authorization: Bearer` e o texto da mensagem. Depois verifica com
  um GET no post e registra `post_id` e `permalink_url` em
  `resultados/publicacao.json`.
- **Teste:** o workflow `.github/workflows/publicar-facebook.yml` dispara
  só manualmente (workflow_dispatch, com campo opcional de mensagem de
  teste). Ele publica a mensagem de teste, verifica com um GET no post
  retornado e **apaga o post em seguida** — nenhum teste fica no ar.
  O resultado (post_id, verificado sim/não, apagado sim/não, HTTP status
  de cada chamada) é salvo em `resultados/publicacao-teste.json`.
- **Trava de segurança:** mesmo na postagem direta, só vale fonte oficial
  com mudança real, no template fixo do projeto. O token pode ser revogado
  a qualquer momento no Facebook; se isso acontecer, o workflow falha com
  erro claro e nada é publicado.
- **Saúde do token:** o workflow `.github/workflows/saude-token.yml`
  roda todo domingo às 09:00 (Brasília) e registra em
  `resultados/saude-token.json` se o token continua válido.

## Status

Fase 1 — motor v0 em validação. O workflow `teste-apis.yml` verifica se
o runner do GitHub Actions alcança as APIs da Câmara e do Senado e extrai
o link oficial da PEC 26/2026. O workflow `publicar-facebook.yml` testa
a postagem direta na Página. O workflow `motor.yml` é o motor completo
(detectar + rascunhar + postar com dry_run=false). O workflow
`saude-token.yml` vigia a validade do token da Página.

## Estrutura

- `motor.py` — o motor (stdlib, sem dependências)
- `publicar.py` — publica o primeiro alerta da fila no Facebook
- `test_motor.py` — testes locais (`python3 -m unittest test_motor -v`)
- `.github/workflows/motor.yml` — o motor (cron + manual, dry_run)
- `.github/workflows/saude-token.yml` — checagem semanal do token
- `.github/workflows/teste-apis.yml` — workflow de teste de conectividade
- `.github/workflows/publicar-facebook.yml` — workflow de teste da postagem direta no Facebook
- `resultados/` — resultados das execuções do motor

## O que cada arquivo em `resultados/` significa

- `estado.json` — estado persistido do motor: hash de cada proposição,
  última tramitação, relacionadas conhecidas, pauta conhecida e a fila de
  alertas. É o que permite detectar mudança entre corridas. Cada
  proposição e cada alerta na fila trazem `fonte` registrada (órgão,
  proposição, link oficial, tipo do link, domínio oficial, origem na API
  e quando foi verificado) — o registro da fonte no pipeline, não só no
  texto do alerta.
- `ultima-corrida.json` — resumo da última corrida: quando rodou, se era
  baseline, se houve mudança, quais novidades, bandeiras, HTTP de cada
  chamada, erros e o status da postagem. Traz também a `fonte` de cada
  proposição e do alerta gerado.
- `calendario.json` — votações próximas: `com_data` (na pauta do
  Plenário, com data) e `sem_data` (acompanhadas, sem data marcada).
- `alerta-rascunho.json` / `alerta-rascunho.md` — primeiro alerta da fila
  (ou `{"ha_alerta": false}`): texto, link oficial, `fonte` registrada,
  `publicaria` (true/false), motivo e tamanho em caracteres.
- `publicacao.json` — resultado da última tentativa de postagem: postado
  sim/não, `post_id`, `permalink_url`, `fonte` registrada, HTTP de cada chamada, erro.
- `publicacao-teste.json` — resultado do teste de postagem (workflow
  `publicar-facebook.yml`): post de teste publicado, verificado e apagado.
- `saude-token.json` — resultado da checagem semanal do token.
- `sonda-api.json` — resultado da sonda da API da Câmara (workflow
  `sonda-api.yml`): cada URL testada, HTTP e o corpo do erro da API.
- `teste-apis.json` — resultado do teste de conectividade com as APIs.

## Sonda da API da Câmara

Quando o motor encontrar HTTP 400 (ou outro erro sistemático) nas APIs,
a sonda descobre o motivo exato: Actions → Sonda API Câmara → Run
workflow. Ela testa as URLs exatas que o motor monta e variantes (sem
parâmetros, só com `itens`/`pagina`, com os `ordenarPor` antigos e
alternativos) e grava tudo em `resultados/sonda-api.json`, incluindo o
corpo do erro devolvido pela API. Arquivos: `sonda-api.py` (raiz) e
`.github/workflows/sonda-api.yml`.

## Testes locais

```
python3 -m unittest test_motor -v
```

38 testes, sem tocar na API real e sem postar nada: (a) sem mudança,
nada acontece; (b) nova tramitação gera alerta; (b2) votação com placar;
(c) substitutivo em `/relacionadas`; (d) evento na pauta atualiza o
calendário; (e) sem link oficial, rascunho sem postar; (f) dry_run nunca
chama o POST do Facebook; (g) fonte com 400, sem baseline oco;
(h) pauta com 400 é "sem pauta", não erro; (i) sem dados de comparação,
sem alerta e estado preservado; (j) ordenação local por dataHora;
(k) URLs sem parâmetros nos sub-endpoints; (l/m) paginação por links;
(n) alvo novo em sistema rodando faz baseline sem alerta de pauta;
(o–r) publicar.py: normalização de quebras de linha e idempotência
anti-repostagem; (s1–s6) fonte DOU: baseline da fonte sem alerta,
sanção gera exatamente 1 alerta com o link do ato e não republica,
busca sem resultado não muda o estado, rejeição do portal (WAF)
preserva o estado e marca a fonte incompleta, antes do meio-dia a
fonte não consulta, parser/extrator da busca; (s7–s11) Plano B da
fonte DOU: com a busca no WAF, a varredura da edição pelo visualiza
acha a sanção e alerta com o link da página (sem republicar), a
varredura sem alvo confere o dia, página que não responde torna a
varredura incompleta e preserva o estado, edição inexistente (fim de
semana) é resposta válida do portal, e o extrator de PDF stdlib lê a
página e ignora a sanção de outra proposição;
extras: referência fantasma, bandeiras, placar e extrator do Senado em
formato alternativo.

Limitação conhecida: as APIs da Câmara e do Senado são inalcançáveis
desta VM (rede bloqueada), então os testes usam respostas simuladas. A
primeira corrida real no GitHub Actions vai revelar o formato exato das
respostas — o motor salva uma amostra bruta em `ultima-corrida.json`
quando o formato do Senado não é reconhecido, para ajuste fino.

## O que falta para ligar a postagem real

1. Subir os arquivos novos para o repositório (veja "Como subir").
2. Rodar o motor manualmente em dry_run (Actions → Motor De Olho no
   Texto → Run workflow, `dry_run: true`) e conferir
   `resultados/ultima-corrida.json` e `resultados/calendario.json`.
   A primeira corrida é a baseline (sem alerta).
3. Aguardar uma mudança real (ou forçar uma segunda corrida após uma
   tramitação nova) e conferir o rascunho em
   `resultados/alerta-rascunho.md`.
4. Disparar uma vez com `dry_run: false` e conferir o post na Página e
   `resultados/publicacao.json`.
5. Só então trocar o padrão de `dry_run` para `'false'` no `motor.yml`
   (linha `DRY_RUN: ${{ inputs.dry_run || 'true' }}`), para as corridas
   do cron postarem sozinhas.

## Como subir

Os arquivos deste diretório (`motor/`) vão para o repositório pelo
navegador (o push do conector GitHub dá 403):

| Arquivo local | Destino no repositório |
|---|---|
| `motor/motor.py` | `motor.py` (raiz) |
| `motor/publicar.py` | `publicar.py` (raiz) |
| `motor/test_motor.py` | `test_motor.py` (raiz) |
| `motor/sonda-api.py` | `sonda-api.py` (raiz) |
| `motor/motor.yml` | `.github/workflows/motor.yml` |
| `motor/saude-token.yml` | `.github/workflows/saude-token.yml` |
| `motor/sonda-api.yml` | `.github/workflows/sonda-api.yml` |
| `motor/README.md` | `README.md` (raiz, substitui o atual) |

## Regras

- Só vale fonte oficial (camara.leg.br, senado.leg.br, legis.senado.leg.br,
  planalto.gov.br, in.gov.br, stf.jus.br).
- Nenhum dado pessoal, credencial ou token neste repositório.
- Nenhum fato sem citação literal do texto oficial.
