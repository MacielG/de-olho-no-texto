#!/usr/bin/env python3
"""De Olho no Texto — motor v0 (Fase 1).

Vigia o Congresso Nacional pelas APIs oficiais da Câmara e do Senado,
detecta mudanças reais em proposições acompanhadas e monta alertas no
template fixo do projeto. Custo R$ 0, determinístico, SEM chamadas de IA:
não existe conta paga de IA nem chave neste repositório.

Camadas implementadas (conforme a consulta ao Gemini):
- Camada 1 — vigia de metadados: SHA-256 do estado canônico de cada
  proposição (status, ementa, tramitações, relacionadas, votações, Senado).
  Sem mudança, o script encerra sem baixar texto e sem gastar nada.
- Camada 3 — diff estrutural (difflib) + detector determinístico de
  bandeiras vermelhas (regex/palavras-chave) + verificador de referências
  fantasmas (tabela local, só com entradas verificadas).
- Fonte DOU (20/12/2026, desenho DESENHO-INLABS-DOU.md): uma vez por
  dia, na corrida a partir do meio-dia de Brasília, a busca pública sem
  login em pesquisa.in.gov.br (Seção 1) procura a sanção/publicação de
  cada proposição — o número da lei resultante, quando a tramitação já
  o registra, e o padrão "sancionado, se transforma na Lei nº …" nos
  atos do dia. Sanção confirmada vira alerta `sancao_publicada`, com o
  link público do ato no DOU como fonte oficial. A estreia da fonte é
  baseline (registra sem alertar, como a pauta) e uma sanção já
  registrada nunca gera segundo alerta. Se a busca falhar (HTTP ou
  bloqueio do portal), o estado da fonte é preservado e a conferência
  fica para a próxima corrida — falha nunca vira "sem sanção"
  silencioso.

O QUE ESTE SCRIPT NÃO FAZ:
- Não publica nada no Facebook. Ele só detecta, monta o rascunho do
  alerta e o coloca numa fila (estado.json -> fila_alertas). A postagem é
  feita por publicar.py, chamada pelo workflow, e só com dry_run=false.
- Não inventa link nem placar: o link oficial vem da API
  (urlInteiroTeor, senão uri). Sem link oficial, o alerta fica como
  rascunho (publicaria=false) e nunca é postado.
- Não extrai PDF: urlInteiroTeor em PDF é registrado, mas o texto não é
  extraído com stdlib (camada 2 com PyMuPDF fica para depois).
- Não acompanha comissões em v0: a pauta vigiada é só a do Plenário
  (órgão PLEN). Comissões (CCJ, CAE, CFT) ficam para a próxima versão.
- Lição da sonda (11/12/2026, 39 chamadas, 12×200 e 27×400): os
  sub-endpoints /tramitacoes, /relacionadas, /votacoes e
  /eventos/{id}/pauta rejeitam QUALQUER parâmetro de consulta
  ("Parâmetro(s) inválido(s).", HTTP 400) — só a URL nua funciona.
  Por isso este script não envia parâmetro nenhum nessas chamadas e
  ordena localmente por dataHora. Sem parâmetros, a API devolve a
  primeira página (~15 itens) com `links` para as próximas: o motor
  segue os links rel=next (até 10 páginas) para não perder a
  tramitação/votação mais recente. Se os `links` não existirem ou o
  formato diferir, o motor segue com a primeira página e registra
  isso — nunca quebra a corrida. Só /eventos e a busca /proposicoes
  aceitam parâmetros (a sonda provou: 200).
  E uma fonte que falha nunca vira lista vazia silenciosa: a corrida
  marca os dados como incompletos e preserva o estado anterior.

Uso:
    python3 motor.py [--resultados DIR] [--dry-run true|false]

Saídas (em DIR, por padrão "resultados/"):
    estado.json           estado persistido (hashes, fila de alertas, pauta)
    ultima-corrida.json   resumo da corrida (mudanças, flags, HTTP, erros)
    calendario.json       votações próximas com data e próximas sem data
    alerta-rascunho.json  primeiro alerta da fila (ou {"ha_alerta": false})
    alerta-rascunho.md    texto do alerta, pronto para revisão

Primeira corrida = BASELINE: registra o estado atual e não gera alerta
(não há estado anterior para comparar). A partir da segunda, qualquer
mudança real vira alerta.
"""

import difflib
import hashlib
import http.cookiejar
import json
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

CAMARA_API = "https://dadosabertos.camara.leg.br/api/v2"
SENADO_API = "https://legis.senado.leg.br/dadosabertos"
USER_AGENT = "de-olho-no-texto/0.1 (+https://github.com/MacielG/de-olho-no-texto)"

# Teto de páginas seguidas via links rel=next (a API devolve ~15 itens
# por página sem parâmetros). 10 páginas = ~150 itens por fonte.
MAX_PAGINAS = 10

# Proposições acompanhadas na Fase 1. O id da Câmara do PL 6155 é
# 2662639, confirmado pela sonda de 11/12/2026 (busca por sigla/número/
# ano). Se o id fixo falhar (detalhe 404), o motor resolve de novo pela
# busca e grava o novo id no estado.
# Ampliação de 15/12/2026 (5 alvos novos, decisão do Guilherme):
# - PL 2338/2023 (id 2487262) e PL 4675/2025 (id 2562481): ids
#   confirmados nas fichas oficiais da Câmara (fichadetramitacao).
# - PEC 32/2015 (id 1228863), PL 2896/2022 (id 2340532) e PL 1893/2026
#   (id 2617268): entraram sem id fixo e o motor resolveu pela busca
#   oficial (sigla/número/ano, o mesmo método da sonda) na corrida de
#   baseline de 15/12/2026 23:07 BRT; os ids foram conferidos pela
#   ementa gravada no estado e fixados aqui — nunca chutados.
PROPOSICOES = [
    {
        "apelido": "PEC 26/2026",
        "siglaTipo": "PEC",
        "numero": 26,
        "ano": 2026,
        "camara_id": 2664325,
        "tema": "PEC 26: o ajuste fiscal",
    },
    {
        "apelido": "PL 6155/2026",
        "siglaTipo": "PL",
        "numero": 6155,
        "ano": 2026,
        "camara_id": 2662639,
        "tema": "PL 6155: big tech, banco e o detalhe escondido",
    },
    {
        "apelido": "PL 2338/2023",
        "siglaTipo": "PL",
        "numero": 2338,
        "ano": 2023,
        "camara_id": 2487262,
        "tema": "PL 2338: a lei da inteligência artificial",
    },
    {
        "apelido": "PL 4675/2025",
        "siglaTipo": "PL",
        "numero": 4675,
        "ano": 2025,
        "camara_id": 2562481,
        "tema": "PL 4675: concorrência nos mercados digitais",
    },
    {
        "apelido": "PEC 32/2015",
        "siglaTipo": "PEC",
        "numero": 32,
        "ano": 2015,
        "camara_id": 1228863,
        "tema": "PEC 32: maioridade penal aos 16",
    },
    {
        "apelido": "PL 2896/2022",
        "siglaTipo": "PL",
        "numero": 2896,
        "ano": 2022,
        "camara_id": 2340532,
        "tema": "PL 2896: a quarentena de estatais e agências",
    },
    {
        "apelido": "PL 1893/2026",
        "siglaTipo": "PL",
        "numero": 1893,
        "ano": 2026,
        "camara_id": 2617268,
        "tema": "PL 1893: negociação coletiva no serviço público",
    },
]

# Bandeiras vermelhas (camada 3): padrão -> fragmento neutro e factual
# usado no alerta. O fragmento descreve o que o texto diz, sem julgar
# quem ganha ou perde — isso depende de revisão.
BANDEIRAS = [
    (r"precat[óo]rio", "precatório", "o texto trata de precatórios"),
    (r"\bCNJ\b", "CNJ", "o texto envolve o CNJ"),
    (r"\bBPC\b", "BPC", "o texto mexe com o BPC"),
    (r"\bLOAS\b", "LOAS", "o texto mexe com o BPC (LOAS)"),
    (r"na forma da lei", "na forma da lei",
     "há pontos delegados para definição futura, 'na forma da lei'"),
    (r"sal[áa]rio m[íi]nimo", "salário mínimo",
     "o texto mexe com o salário mínimo"),
    (r"\bescala\b", "escala", "o texto mexe com escala de trabalho"),
    (r"\bjornada\b", "jornada", "o texto mexe com jornada de trabalho"),
    (r"sem prazo", "sem prazo", "há dispositivo sem prazo definido"),
    (r"suspens[ãa]o", "suspensão", "o texto prevê suspensão"),
    (r"regulamento", "regulamento", "detalhes ficam para regulamento"),
    (r"revogam-se", "revogam-se", "o texto revoga dispositivos"),
]

# Referências fantasmas verificadas (tabela local, só cresce com entradas
# confirmadas no texto oficial). Cada item: (regex, descrição factual).
REFERENCIAS_FANTASMA = [
    (r"art\.\s*149\s*,?\s*§\s*5[ºo]?",
     "o texto cita o art. 149, § 5º da Constituição, parágrafo que ainda "
     "não existe — só passa a existir se a PEC 26 for aprovada"),
]

RODAPE = ("*De Olho no Texto: a gente lê o texto oficial antes de "
          "virar lei, pra você não descobrir depois.*")
# Nota sobre o rodapé: assinatura fixa do modelo aprovado pelo Guilherme
# em 15/12/2026. É um slogan da página — não afirma IA nem revisão humana,
# então continua honesto para o motor v0 determinístico. (O rodapé antigo
# dizia "Leitura automática dos textos oficiais; não substitui orientação
# jurídica" e saiu junto com o template antigo.)

DOMINIOS_OFICIAIS = (
    "camara.leg.br",
    "senado.leg.br",
    "legis.senado.leg.br",
    "planalto.gov.br",
    "in.gov.br",
    "stf.jus.br",
    "dadosabertos.camara.leg.br",
)


# ---------------------------------------------------------------- HTTP

class HttpClient:
    """Cliente HTTP mínimo (stdlib). get()/post_form() devolvem
    (status, content_type, body). As requisições passam por um opener
    com jar de cookies: as APIs da Câmara/Senado não usam cookies (nada
    muda para elas), mas a busca do DOU (pesquisa.in.gov.br) exige o
    fluxo de sessão — GET da página de busca grava o cookie e o POST do
    formulário o devolve (desenho DESENHO-INLABS-DOU.md, §6)."""

    def __init__(self, timeout=30):
        self.timeout = timeout
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def _abrir(self, req):
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return (resp.status,
                        resp.headers.get_content_type() or "",
                        resp.read())
        except urllib.error.HTTPError as err:
            try:
                corpo = err.read()
            except Exception:
                corpo = b""
            ctype = ""
            try:
                ctype = err.headers.get_content_type() or ""
            except Exception:
                pass
            return err.code, ctype, corpo
        except Exception as exc:  # rede fora do ar, DNS, timeout
            return 0, "", str(exc).encode("utf-8", "replace")

    def get(self, url, headers=None):
        req_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, headers=req_headers)
        return self._abrir(req)

    def post_form(self, url, campos, headers=None, encoding="iso-8859-1"):
        """POST de formulário (application/x-www-form-urlencoded).
        O corpo é codificado em ISO-8859-1 por padrão porque é o charset
        das páginas legadas da Imprensa Nacional — é assim que o
        navegador codifica o formulário da busca do DOU."""
        req_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        if headers:
            req_headers.update(headers)
        dados = urllib.parse.urlencode(
            campos, encoding=encoding).encode("ascii", "replace")
        req = urllib.request.Request(url, data=dados, headers=req_headers)
        return self._abrir(req)


def parse_json(corpo):
    """Decodifica JSON; devolve None quando o corpo não é JSON válido."""
    try:
        return json.loads(corpo.decode("utf-8", "replace"))
    except Exception:
        return None


def _sem_acento(texto):
    return "".join(
        c for c in unicodedata.normalize("NFD", texto or "")
        if unicodedata.category(c) != "Mn"
    ).lower()


# ---------------------------------------------------------------- Câmara

def camara_buscar_proposicao(client, sigla, numero, ano):
    """Resolve o id da Câmara por sigla/número/ano. Devolve (http, item|None)."""
    url = (f"{CAMARA_API}/proposicoes?siglaTipo={sigla}&numero={numero}"
           f"&ano={ano}")
    status, _ct, corpo = client.get(url)
    dados = (parse_json(corpo) or {}).get("dados") or []
    return status, (dados[0] if dados else None)


def camara_detalhe(client, pid):
    url = f"{CAMARA_API}/proposicoes/{pid}"
    status, _ct, corpo = client.get(url)
    return status, (parse_json(corpo) or {}).get("dados") or {}


def camara_lista_paginada(client, url, max_paginas=MAX_PAGINAS):
    """Busca uma lista da Câmara seguindo os links rel=next.

    Os sub-endpoints rejeitam qualquer parâmetro de consulta (sonda de
    11/12/2026): só a URL nua funciona, e ela devolve a primeira página
    (~15 itens) com `links` para as próximas. Devolve (status, dados,
    info), onde info traz paginas, links (se a resposta trouxe `links`)
    e truncado (se ainda havia próxima página ao bater no teto).
    Se uma página depois da primeira falhar, o status é o da falha e os
    dados já coletados são devolvidos — quem chama marca a fonte como
    incompleta, em vez de afirmar "sem mudança" com lista parcial.
    Sem `links` (ou com formato diferente), segue com a primeira página.
    """
    dados = []
    info = {"paginas": 0, "links": False, "truncado": False}
    proxima = url
    visitadas = set()
    status_final = 0
    while proxima and info["paginas"] < max_paginas:
        if proxima in visitadas:
            break
        visitadas.add(proxima)
        atual = proxima
        status, _ct, corpo = client.get(atual)
        status_final = status
        if status != 200:
            return status, dados, info
        payload = parse_json(corpo) or {}
        dados.extend(payload.get("dados") or [])
        info["paginas"] += 1
        links = payload.get("links")
        proxima = None
        if isinstance(links, list):
            if links:
                info["links"] = True
            for link in links:
                if (isinstance(link, dict) and link.get("rel") == "next"
                        and link.get("href")):
                    href = link["href"]
                    # Proteção contra loop: o próximo nunca é a página atual.
                    if href != atual:
                        proxima = href
                    break
    if proxima:
        info["truncado"] = True
    return status_final, dados, info


def camara_tramitacoes(client, pid):
    """Tramitações. URL nua + paginação por links (a sonda de 11/12/2026
    provou que qualquer parâmetro dá 400). A ordenação por dataHora é
    feita localmente em executar(). Devolve (status, dados, info)."""
    return camara_lista_paginada(
        client, f"{CAMARA_API}/proposicoes/{pid}/tramitacoes")


def camara_relacionadas(client, pid):
    """Relacionadas (substitutivos, emendas etc.). URL nua + paginação
    por links. Devolve (status, dados, info)."""
    return camara_lista_paginada(
        client, f"{CAMARA_API}/proposicoes/{pid}/relacionadas")


def camara_votacoes(client, pid):
    """Votações da proposição. 404 = sem votos registrados (não é erro).
    URL nua + paginação por links. O status é o que importa: quem chama
    decide o que fazer com ele. Devolve (status, dados, info)."""
    status, dados, info = camara_lista_paginada(
        client, f"{CAMARA_API}/proposicoes/{pid}/votacoes")
    if status != 200:
        return status, [], info
    return status, dados, info


def camara_eventos(client, data_inicio, data_fim, itens=100):
    url = (f"{CAMARA_API}/eventos?dataInicio={data_inicio}&dataFim={data_fim}"
           f"&ordem=ASC&ordenarPor=dataHoraInicio&itens={itens}&pagina=1")
    status, _ct, corpo = client.get(url)
    return status, (parse_json(corpo) or {}).get("dados") or []


def camara_pauta(client, evento_id):
    """Pauta do evento. URL nua + paginação por links. Devolve
    (status, dados, info)."""
    return camara_lista_paginada(
        client, f"{CAMARA_API}/eventos/{evento_id}/pauta")


# ---------------------------------------------------------------- Senado

def senado_processo(client, sigla, numero, ano):
    """Endpoint atual /processo (os antigos /materia estão DEPRECADOS)."""
    url = (f"{SENADO_API}/processo.json?sigla={sigla}&numero={numero}"
           f"&ano={ano}")
    status, ctype, corpo = client.get(url)
    return status, ctype, corpo


def _caminhar(obj):
    """Gera (caminho_de_chaves, valor) para cada nó de um JSON."""
    if isinstance(obj, dict):
        for chave, valor in obj.items():
            yield (chave,), valor
            for sub, val in _caminhar(valor):
                yield (chave,) + sub, val
    elif isinstance(obj, list):
        for i, valor in enumerate(obj):
            for sub, val in _caminhar(valor):
                yield (i,) + sub, val


def extrair_senado(dados):
    """Extrai situação, ementa e tramitações do JSON do Senado sem depender
    do formato exato (a estrutura do /processo não foi inspecionada ao vivo:
    a API é inalcançável desta VM). Devolve dict com o que foi encontrado e
    uma amostra bruta para conferência na primeira corrida real."""
    achado = {"situacao": None, "ementa": None, "tramitacoes": []}
    if not isinstance(dados, (dict, list)):
        return achado
    for caminho, valor in _caminhar(dados):
        if not caminho or not isinstance(caminho[-1], str):
            continue
        chave = _sem_acento(caminho[-1])
        if isinstance(valor, str) and not valor.strip():
            continue
        if chave in ("situacaoatual", "situacao", "descricaosituacao",
                     "nomesituacao") and isinstance(valor, str):
            achado["situacao"] = achado["situacao"] or valor.strip()
        elif chave in ("ementamateria", "ementa") and isinstance(valor, str):
            achado["ementa"] = achado["ementa"] or valor.strip()
    # Tramitações: qualquer lista sob uma chave com "tramitac".
    for caminho, valor in _caminhar(dados):
        if (isinstance(valor, list) and caminho
                and isinstance(caminho[-1], str)
                and "tramitac" in _sem_acento(caminho[-1])):
            for item in valor:
                if not isinstance(item, dict):
                    continue
                desc = None
                data = None
                for k, v in item.items():
                    kn = _sem_acento(k)
                    if isinstance(v, str):
                        if kn in ("descricao", "descricaotramitacao",
                                  "textotramitacao"):
                            desc = desc or v.strip()
                        elif kn in ("data", "datatramitacao", "datahora"):
                            data = data or v.strip()
                if desc or data:
                    achado["tramitacoes"].append(
                        {"data": data, "descricao": desc})
    return achado


# ---------------------------------------------------------------- DOU

# Fonte DOU (desenho DESENHO-INLABS-DOU.md, decisão e prova no §6):
# busca pública SEM login em pesquisa.in.gov.br — a "busca alternativa"
# que a própria página oficial da Imprensa Nacional aponta enquanto a
# busca principal está em manutenção. Rota 100% automática e gratuita,
# do ambiente do motor: GET da página de busca (grava o cookie de
# sessão) + POST do formulário de consulta. O POST disparado por script
# puro foi rejeitado pelo WAF do portal a partir desta VM em 20/12/2026
# ("Request Rejected"); o fluxo completo de sessão é a reprodução fiel
# do caminho do navegador, que funcionou na prova da Rota B. Se a fonte
# falhar, quem chama preserva o estado e tenta na próxima corrida.
DOU_BASE = "https://pesquisa.in.gov.br/imprensa/core"
DOU_JORNAL_SECAO1 = "515"  # código do jornal "DOU Seção 1" na busca
# A edição do dia é publicada de manhã; a conferência roda na primeira
# corrida a partir do meio-dia de Brasília (uma vez por dia basta).
DOU_HORA_MINIMA_BRT = 12
# Numa corrida, confere no máximo os últimos N dias ainda não
# conferidos (se o motor ficar dias sem rodar, não perde a sanção).
DOU_DIAS_RETROATIVOS = 3


def _numero_formatado(numero):
    """1893 -> '1.893' (o DOU escreve os números com ponto de milhar)."""
    try:
        return f"{int(numero):,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(numero)


def _decodificar_pagina(corpo):
    """Decodifica uma página legada: tenta UTF-8 e cai para ISO-8859-1
    (o charset declarado das páginas da Imprensa Nacional)."""
    try:
        return corpo.decode("utf-8")
    except Exception:
        return corpo.decode("iso-8859-1", "replace")


class _TextoSimples(HTMLParser):
    """Texto visível de um trecho HTML, ignorando só script/style
    (diferente de _TextoHtml, que também ignora nav/header/footer —
    aqui o trecho já é o miolo de um item de resultado)."""

    def __init__(self):
        super().__init__()
        self.partes = []
        self._ignorar = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._ignorar += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._ignorar = max(0, self._ignorar - 1)

    def handle_data(self, data):
        if self._ignorar == 0:
            self.partes.append(data)

    def texto(self):
        return re.sub(r"\s+", " ", "".join(self.partes)).strip()


_ANCORA_ATO = re.compile(
    r'<a\s[^>]*href="([^"]*visualiza/index\.jsp[^"]*)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL)


def analisar_resultados_dou(html, url_base):
    """Extrai os itens da página de resultados da busca do DOU.

    Cada item é um ato: o link público (visualiza/index.jsp?jornal=
    515&pagina=N&data=DD/MM/AAAA — o mesmo link que o XML do INLABS
    traz em `pdfPage`) e o trecho de texto visível ao redor do link,
    onde a busca mostra o contexto do termo encontrado. O link vem do
    href real da página — nunca é montado nem inventado.
    Devolve (itens, total_declarado|None).
    """
    itens = []
    achados = list(_ANCORA_ATO.finditer(html or ""))
    for i, m in enumerate(achados):
        href = m.group(1).replace("&amp;", "&")
        link = urllib.parse.urljoin(url_base, href)
        consulta = urllib.parse.parse_qs(
            urllib.parse.urlparse(link).query)
        parser = _TextoSimples()
        parser.feed(m.group(2))
        inicio = m.end()
        fim = achados[i + 1].start() if i + 1 < len(achados) else len(html)
        parser.feed(html[inicio:fim])
        itens.append({
            "link": link,
            "jornal": (consulta.get("jornal") or [None])[0],
            "pagina": (consulta.get("pagina") or [None])[0],
            "data": (consulta.get("data") or [None])[0],
            "trecho": parser.texto()[:800],
        })
    texto_visivel = _TextoSimples()
    texto_visivel.feed(html or "")
    m_total = re.search(r"(\d+)\s+itens?\s+encontrados?",
                        texto_visivel.texto(), re.IGNORECASE)
    total = int(m_total.group(1)) if m_total else None
    return itens, total


def dou_buscar(client, termo, data_br, jornal=DOU_JORNAL_SECAO1):
    """Uma busca na Seção 1 do DOU de um dia, pela rota pública.

    Devolve (ok, info). ok=False quando a fonte falha: HTTP != 200,
    página de rejeição do WAF ("Request Rejected") ou resposta que não
    parece a página de resultados (sem itens e sem o total declarado) —
    nesses casos NADA é afirmado sobre o dia. ok=True com itens=[] é a
    busca que respondeu e não achou nada naquele dia.
    """
    info = {"http": {}, "itens": [], "total": None, "erro": None}
    url_busca = f"{DOU_BASE}/start.action"
    status, _ct, _corpo = client.get(
        url_busca, headers={"Accept": "text/html"})
    info["http"]["pagina_busca"] = status
    if status != 200:
        info["erro"] = (f"página de busca do DOU falhou "
                        f"(HTTP {status})")
        return False, info
    campos = {
        "edicao.txtPesquisa": termo,
        "edicao.jornal": jornal,
        "edicao.dtInicio": data_br,
        "edicao.dtFim": data_br,
        "edicao.ano": data_br[-4:],
        "pesquisaEdicoes": "pesquisaEdicoes",
    }
    url_post = f"{DOU_BASE}/consulta.action"
    status, _ct, corpo = client.post_form(
        url_post, campos, headers={"Referer": url_busca})
    info["http"]["consulta"] = status
    texto = _decodificar_pagina(corpo)
    if status != 200 or "Request Rejected" in texto:
        info["erro"] = (f"busca do DOU rejeitada ou falhou "
                        f"(HTTP {status})")
        return False, info
    itens, total = analisar_resultados_dou(texto, url_post)
    info["itens"] = itens
    info["total"] = total
    if not itens and total is None and \
            "diario oficial" not in _sem_acento(texto):
        info["erro"] = "página de resultados do DOU em formato inesperado"
        return False, info
    return True, info


def extrair_sancao_dou(trecho, prop, lei_conhecida=None):
    """Confirma, no trecho de um resultado da busca, que o ato é a
    sanção (ou promulgação) DESTA proposição. Conservador: exige o
    marcador de sanção, a menção à proposição (tipo + número + ano) ou
    à lei conhecida, e extrai o rótulo resultante SÓ do que está
    escrito no trecho. Devolve {rotulo, numero, tipo} ou None."""
    trecho = trecho or ""
    norm = _sem_acento(trecho)
    num_fmt = _numero_formatado(prop["numero"])
    eh_pec = prop["siglaTipo"] == "PEC"
    menciona_prop = (
        num_fmt in trecho and str(prop["ano"]) in norm and
        ("projeto de lei" in norm or "proposta de emenda" in norm
         or "emenda a constituicao" in norm))
    menciona_lei = bool(lei_conhecida) and lei_conhecida in trecho
    if eh_pec:
        # PEC não é sancionada pelo Presidente: é promulgada e vira
        # Emenda Constitucional, publicada no DOU.
        if "emenda constitucional" in norm and (menciona_prop
                                                or menciona_lei):
            m = re.search(r"Emenda Constitucional\s*n[ºo]\s*(\d+)",
                          trecho)
            if m:
                return {"rotulo": f"Emenda Constitucional nº {m.group(1)}",
                        "numero": m.group(1), "tipo": "emenda"}
        return None
    if "sancion" not in norm:
        return None
    if not (menciona_prop or menciona_lei):
        return None
    # A lei resultante aparece no padrão "sancionado, se transforma na
    # Lei nº X" — é essa a primeira escolha. Sem o padrão, vale um
    # "Lei nº X" do trecho que NÃO seja o número da própria proposição
    # (o ato cita "Projeto de Lei nº 1.893" antes de dizer a lei).
    m = re.search(r"transforma(?:-se)?\s+na\s+Lei\s*n[ºo]\s*([\d.]+)",
                  trecho)
    if not m:
        for cand in re.finditer(r"Lei\s*n[ºo]\s*([\d.]+)", trecho):
            if cand.group(1) != num_fmt:
                m = cand
    if m:
        return {"rotulo": f"Lei nº {m.group(1)}",
                "numero": m.group(1), "tipo": "lei"}
    if lei_conhecida:
        return {"rotulo": f"Lei nº {lei_conhecida}",
                "numero": lei_conhecida, "tipo": "lei"}
    return None


def _termo_proposicao_dou(prop):
    """O termo de busca da proposição, do jeito que o ato de sanção a
    cita: 'Projeto de Lei nº 1.893, de 2026'."""
    num = _numero_formatado(prop["numero"])
    if prop["siglaTipo"] == "PEC":
        return f"Proposta de Emenda à Constituição nº {num}, de {prop['ano']}"
    return f"Projeto de Lei nº {num}, de {prop['ano']}"


def _lei_da_tramitacao(estado_prop):
    """Sinal 1 do desenho (§6): a tramitação já registra a lei
    resultante? Procura 'Lei nº X' num status/descrição/situação que
    fale de transformação ou sanção. Devolve o número ou None."""
    textos = [
        estado_prop.get("status") or "",
        (estado_prop.get("ultima_tramitacao") or {}).get("descricao") or "",
        (estado_prop.get("senado") or {}).get("situacao") or "",
    ]
    for texto in textos:
        norm = _sem_acento(texto)
        if "lei" in norm and ("transformad" in norm or "sancion" in norm):
            m = re.search(r"Lei\s*n[ºo]\s*([\d.]+)", texto)
            if m:
                return m.group(1)
    return None


def conferir_dou(client, estado, prop, hoje, agora):
    """Confere a fonte DOU de UMA proposição até o dia `hoje` (data de
    Brasília). Atualiza estado["proposicoes"][apelido]["dou"] e, havendo
    sanção nova fora da baseline, coloca o alerta na fila.

    Estado da fonte: {ultima_data_conferida, baseline_em, sancao:
    {rotulo, numero, tipo, data_dou, link, pagina}, lei_numero}.
    - Estreia da fonte (sem ultima_data_conferida): BASELINE — confere
      só o dia de hoje, registra o que achar e NÃO alerta (a trava é a
      mesma dos alertas de pauta: alvo que estreia não posta).
    - Sanção já registrada com o mesmo rótulo: nunca gera 2º alerta.
    - Busca que falha num dia: o dia NÃO é marcado como conferido, o
      estado anterior da fonte é preservado e o erro volta em info.
    Devolve (info, ids_de_alertas_novos).
    """
    apelido = prop["apelido"]
    info = {"data": hoje.isoformat(), "verificado": False,
            "baseline": False, "sancao_detectada": False,
            "buscas": [], "erro": None}
    novos = []
    est = estado.get("proposicoes", {}).get(apelido)
    if est is None:
        info["erro"] = "proposição sem estado (fonte DOU aguarda baseline)"
        return info, novos
    dou = est.get("dou") or {}
    hoje_iso = hoje.isoformat()
    if dou.get("ultima_data_conferida") == hoje_iso:
        info["verificado"] = True
        info["ja_conferido_hoje"] = True
        return info, novos
    baseline = not dou.get("ultima_data_conferida")
    info["baseline"] = baseline
    if baseline:
        datas = [hoje]
    else:
        try:
            ultima = datetime.strptime(
                dou["ultima_data_conferida"], "%Y-%m-%d").date()
        except Exception:
            datas = [hoje]
        else:
            inicio = max(ultima + timedelta(days=1),
                         hoje - timedelta(days=DOU_DIAS_RETROATIVOS - 1))
            datas = []
            dia = inicio
            while dia <= hoje:
                datas.append(dia)
                dia += timedelta(days=1)
    for data in datas:
        data_br = data.strftime("%d/%m/%Y")
        lei_conhecida = dou.get("lei_numero") or _lei_da_tramitacao(est)
        termos = [_termo_proposicao_dou(prop)]
        if lei_conhecida:
            termos.append(f"Lei nº {lei_conhecida}")
        achados = []
        falhou = False
        for termo in termos:
            ok, res = dou_buscar(client, termo, data_br)
            info["buscas"].append({
                "data": data_br, "termo": termo, "http": res["http"],
                "itens": len(res["itens"]), "total": res["total"],
                "erro": res["erro"]})
            if not ok:
                info["erro"] = res["erro"]
                falhou = True
                break
            for item in res["itens"]:
                sancao = extrair_sancao_dou(
                    item["trecho"], prop, lei_conhecida)
                if sancao:
                    achados.append({**item, **sancao})
        if falhou:
            break  # o dia não é marcado; a próxima corrida tenta de novo
        dou["ultima_data_conferida"] = data.isoformat()
        info["verificado"] = True
        for achado in achados:
            ja = dou.get("sancao") or {}
            if ja.get("rotulo") == achado["rotulo"]:
                continue  # sanção já registrada: nunca republicar
            dou["sancao"] = {
                "rotulo": achado["rotulo"],
                "numero": achado["numero"],
                "tipo": achado["tipo"],
                "data_dou": data_br,
                "link": achado["link"],
                "pagina": achado["pagina"],
                "trecho": achado["trecho"][:400],
            }
            if achado["tipo"] == "lei":
                dou["lei_numero"] = achado["numero"]
            info["sancao_detectada"] = True
            if baseline:
                continue  # estreia da fonte: registra, não alerta
            link = achado["link"]
            fonte_dou = montar_fonte(
                "Diário Oficial da União", apelido, link, "ato_dou",
                agora.isoformat(), "busca_dou_pesquisa_in_gov_br")
            bandeiras = escanear_bandeiras(achado["trecho"])
            fantasmas = escanear_fantasmas(achado["trecho"])
            if re.search(r"\bveto", achado["trecho"], re.IGNORECASE):
                fantasmas.append({"descricao":
                                  "o ato registra veto presidencial a "
                                  "trechos do texto — confira no ato "
                                  "quais foram vetados"})
            if re.search(r"entra em vigor|vig[êe]ncia",
                         achado["trecho"], re.IGNORECASE):
                fantasmas.append({"descricao":
                                  "o ato define quando o texto entra "
                                  "em vigor — confira a data no ato"})
            if achado["tipo"] == "emenda":
                fato = (f"{apelido} foi promulgada e publicada no "
                        f"Diário Oficial da União de {data_br}: virou a "
                        f"{achado['rotulo']}.")
            else:
                fato = (f"{apelido} foi sancionada e publicada no "
                        f"Diário Oficial da União de {data_br}: virou a "
                        f"{achado['rotulo']}.")
            acao = ("O ciclo da proposição se fechou — confira o texto "
                    "publicado, na íntegra, na fonte oficial.")
            texto_alerta = montar_alerta(
                apelido, prop["tema"], "sancao_publicada", fato, acao,
                bandeiras, fantasmas, link,
                orgao="Diário Oficial da União")
            alerta_id = hash_estado(
                apelido + "sancao_publicada" + achado["rotulo"]
                + data_br)[:16]
            fila = estado.setdefault("fila_alertas", [])
            if not any(a.get("id") == alerta_id for a in fila):
                fila.append({
                    "id": alerta_id,
                    "apelido": apelido,
                    "tipo": "sancao_publicada",
                    "quando": agora.isoformat(),
                    "texto": texto_alerta,
                    "link_oficial": link,
                    "fonte": fonte_dou,
                    "tamanho": len(texto_alerta),
                    "bandeiras": [b["chave"] for b in bandeiras],
                    "fantasmas": [f["descricao"] for f in fantasmas],
                })
                novos.append(alerta_id)
    if baseline and info["verificado"]:
        # Só vira baseline de fato quando ao menos um dia foi conferido
        # com a busca respondendo; estreia com a fonte fora do ar não
        # queima a baseline (a próxima corrida estreia de novo).
        dou["baseline_em"] = agora.isoformat()
    est["dou"] = dou
    return info, novos


# ---------------------------------------------------------------- Camada 3

def escanear_bandeiras(texto):
    """Devolve a lista de bandeiras encontradas: [{chave, fragmento}]."""
    texto = texto or ""
    achadas = []
    for padrao, chave, fragmento in BANDEIRAS:
        if re.search(padrao, texto, re.IGNORECASE):
            achadas.append({"chave": chave, "fragmento": fragmento})
    return achadas


def escanear_fantasmas(texto):
    """Devolve as referências fantasmas encontradas: [{descricao}]."""
    texto = texto or ""
    achadas = []
    for padrao, descricao in REFERENCIAS_FANTASMA:
        if re.search(padrao, texto, re.IGNORECASE):
            achadas.append({"descricao": descricao})
    return achadas


def extrair_placar(voto):
    """Extrai o placar de um registro de votação, tentando as variações de
    nome de campo conhecidas. Devolve dict ou None (nunca inventa número)."""
    if not isinstance(voto, dict):
        return None
    chaves_sim = ("votossim", "placarsim", "sim", "votosfavoraveis",
                  "favoraveis")
    chaves_nao = ("votosnao", "placarnao", "nao", "votoscontrarios",
                  "contrarios")
    chaves_abs = ("votosabstencao", "placarabstencao", "abstencao",
                  "abstencoes")

    def _pegar(chaves):
        for k, v in voto.items():
            if _sem_acento(k) in chaves and isinstance(v, int):
                return v
        return None

    sim = _pegar(chaves_sim)
    nao = _pegar(chaves_nao)
    abst = _pegar(chaves_abs)
    if sim is None and nao is None:
        return None
    return {
        "sim": sim,
        "nao": nao,
        "abstencao": abst,
        "aprovada": voto.get("aprovada"),
        "dataHora": voto.get("dataHora") or voto.get("data"),
    }


class _TextoHtml(HTMLParser):
    """Extrai texto legível de HTML, ignorando script/style/nav/header/footer."""

    def __init__(self):
        super().__init__()
        self.partes = []
        self._ignorar = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "header", "footer"):
            self._ignorar += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "header", "footer"):
            self._ignorar = max(0, self._ignorar - 1)

    def handle_data(self, data):
        if self._ignorar == 0:
            self.partes.append(data)

    def texto(self):
        return re.sub(r"\s+", " ", "".join(self.partes)).strip()


def buscar_texto_inteiro(client, url):
    """Tenta baixar o texto inteiro oficial. Devolve dict com o resultado.
    PDF não é extraído com stdlib (fica registrado para a camada 2)."""
    if not url:
        return {"presente": False}
    if url.lower().endswith(".pdf"):
        return {"presente": True, "formato": "pdf",
                "extracao": "nao_suportada_stdlib"}
    status, ctype, corpo = client.get(url, headers={"Accept": "text/html"})
    if status != 200:
        return {"presente": True, "formato": "desconhecido",
                "http": status, "extracao": "falhou"}
    if "html" not in (ctype or ""):
        return {"presente": True, "formato": ctype or "desconhecido",
                "http": status, "extracao": "formato_nao_suportado"}
    parser = _TextoHtml()
    try:
        parser.feed(corpo.decode("utf-8", "replace"))
    except Exception as exc:
        return {"presente": True, "formato": "html", "http": status,
                "extracao": "falhou", "erro": str(exc)[:200]}
    texto = parser.texto()[:200000]
    return {"presente": True, "formato": "html", "http": status,
            "extracao": "ok", "caracteres": len(texto), "texto": texto}


# ---------------------------------------------------------------- Alerta

def montar_alerta(apelido, tema, tipo, fato, acao, bandeiras, fantasmas, link,
                  orgao="Câmara dos Deputados"):
    """Monta o alerta no modelo aprovado pelo Guilherme em 15/12/2026
    (até ~1.200 caracteres, sem inventar nada — todos os blocos vêm dos
    campos existentes: fato, ação e pontos de atenção detectados).
    Devolve o texto. O tamanho final é registrado no rascunho."""
    if fantasmas or bandeiras:
        pontos = [f["descricao"] for f in fantasmas]
        pontos += [b["fragmento"] for b in bandeiras]
        detalhe = "; ".join(pontos) + "."
    else:
        detalhe = ("Nenhum detalhe escondido detectado neste trecho — "
                   "o texto completo está na fonte oficial.")
    partes = [
        "🚨 MUDOU NO CONGRESSO",
        f"**{apelido} — {tema}**",
        "",
        "📌 O que aconteceu",
        fato,
        "",
        "⚠️ O detalhe escondido",
        detalhe,
        "",
        "👀 Por que isso importa pra você",
        acao,
        "",
        "🔎 Confira você mesmo",
        f"Fonte oficial: {orgao} — {link}",
        "",
        RODAPE,
    ]
    texto = "\n".join(partes)
    # Encurta só o meio (o detalhe) se passar de 1.200 caracteres; nunca
    # corta o link nem a assinatura.
    if len(texto) > 1200:
        excesso = len(texto) - 1200
        if len(detalhe) > excesso + 3:
            detalhe = detalhe[:len(detalhe) - excesso - 3].rstrip() + "…"
        else:
            detalhe = "Veja os pontos de atenção na fonte oficial."
        partes[7] = detalhe
        texto = "\n".join(partes)
    return texto


def formatar_data_hora(iso):
    """'2026-12-11T21:40' -> '11/12/2026 às 21:40'. Sem inventar nada:
    se o formato for outro, devolve o texto como veio."""
    if not iso:
        return ""
    try:
        data = iso[:10]
        ano, mes, dia = data.split("-")
        hora = iso[11:16]
        if hora:
            return f"{dia}/{mes}/{ano} às {hora}"
        return f"{dia}/{mes}/{ano}"
    except Exception:
        return iso


def formatar_data(iso):
    """'2026-12-11' -> '11/12/2026'."""
    if not iso:
        return ""
    try:
        ano, mes, dia = iso[:10].split("-")
        return f"{dia}/{mes}/{ano}"
    except Exception:
        return iso


def link_eh_oficial(link):
    """Só aceita link de domínio oficial conhecido (nunca link inventado)."""
    if not link:
        return False
    try:
        host = urllib.parse.urlparse(link).netloc.lower()
    except Exception:
        return False
    return any(host == d or host.endswith("." + d) for d in DOMINIOS_OFICIAIS)


def montar_fonte(orgao, apelido, link, tipo_link, quando_iso, origem):
    """Registro da fonte de um alerta/proposição no pipeline.

    Todo alerta carrega sua fonte registrada — não só no texto, mas como
    dado estruturado em estado.json, alerta-rascunho.json e
    ultima-corrida.json — para que qualquer pessoa confira o que foi
    dito no texto oficial. Sem link oficial válido, o alerta fica como
    rascunho e nunca é postado (ver link_eh_oficial / publicaria).
    """
    return {
        "orgao": orgao,
        "proposicao": apelido,
        "link": link,
        "tipo_link": tipo_link,
        "dominio_oficial": link_eh_oficial(link),
        "origem": origem,
        "verificado_em": quando_iso,
    }


# ---------------------------------------------------------------- Estado

def carregar_estado(caminho):
    try:
        with open(caminho, encoding="utf-8") as f:
            estado = json.load(f)
        if isinstance(estado, dict):
            return estado
    except Exception:
        pass
    return {"versao": 1, "proposicoes": {}, "pauta_conhecida": [],
            "fila_alertas": []}


def salvar_json(caminho, dados):
    os.makedirs(os.path.dirname(caminho) or ".", exist_ok=True)
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)


def hash_estado(canonico):
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- Motor

def executar(client, dir_resultados, agora=None, dry_run=True):
    """Roda uma varredura completa. Devolve o resumo da corrida e escreve
    estado.json, ultima-corrida.json, calendario.json e o rascunho."""
    agora = agora or datetime.now(timezone.utc)
    os.makedirs(dir_resultados, exist_ok=True)
    caminho_estado = os.path.join(dir_resultados, "estado.json")
    estado = carregar_estado(caminho_estado)
    baseline = not estado.get("proposicoes")
    erros = []
    truncados = []
    http_log = {}
    resumo_props = {}
    novos_alertas = []
    baseline_nesta_corrida = set()

    for prop in PROPOSICOES:
        apelido = prop["apelido"]
        anterior = estado["proposicoes"].get(apelido, {})
        resumo = {"http": {}, "mudou": None, "novidades": [],
                  "dados_completos": False, "fontes_falharam": []}
        resumo_props[apelido] = resumo

        # --- Resolver o id da Câmara (se ainda não conhecido) ---
        camara_id = prop.get("camara_id") or anterior.get("camara_id")
        if not camara_id:
            status, item = camara_buscar_proposicao(
                client, prop["siglaTipo"], prop["numero"], prop["ano"])
            resumo["http"]["buscar_id"] = status
            http_log[f"{apelido}/buscar_id"] = status
            if item and item.get("id"):
                camara_id = item["id"]
            else:
                resumo["fontes_falharam"] = ["buscar_id"]
                erros.append(f"{apelido}: id da Câmara não resolvido "
                             f"(HTTP {status})")
                continue

        # --- Detalhe, tramitações, relacionadas, votações ---
        status, detalhe = camara_detalhe(client, camara_id)
        resumo["http"]["detalhe"] = status
        http_log[f"{apelido}/detalhe"] = status
        if status == 404:
            # O id fixo pode ter mudado: resolve de novo pela busca.
            st_busca, item = camara_buscar_proposicao(
                client, prop["siglaTipo"], prop["numero"], prop["ano"])
            resumo["http"]["buscar_id_retry"] = st_busca
            http_log[f"{apelido}/buscar_id_retry"] = st_busca
            novo_id = item.get("id") if item else None
            if novo_id and novo_id != camara_id:
                camara_id = novo_id
                status, detalhe = camara_detalhe(client, camara_id)
                resumo["http"]["detalhe"] = status
                http_log[f"{apelido}/detalhe"] = status
                erros.append(f"{apelido}: id da Câmara mudou para "
                             f"{camara_id} (busca por sigla/número/ano)")
        if status != 200 or not detalhe:
            resumo["fontes_falharam"] = ["detalhe"]
            erros.append(f"{apelido}: detalhe da Câmara falhou "
                         f"(HTTP {status})")
            continue
        status_tram, tramitacoes, pag_tram = camara_tramitacoes(
            client, camara_id)
        resumo["http"]["tramitacoes"] = status_tram
        http_log[f"{apelido}/tramitacoes"] = status_tram
        status_rel, relacionadas, pag_rel = camara_relacionadas(
            client, camara_id)
        resumo["http"]["relacionadas"] = status_rel
        http_log[f"{apelido}/relacionadas"] = status_rel
        status_vot, votacoes, pag_vot = camara_votacoes(client, camara_id)
        resumo["http"]["votacoes"] = status_vot
        http_log[f"{apelido}/votacoes"] = status_vot
        resumo["paginacao"] = {
            "tramitacoes": pag_tram,
            "relacionadas": pag_rel,
            "votacoes": pag_vot,
        }
        for fonte, info in resumo["paginacao"].items():
            if info.get("truncado"):
                truncados.append(
                    f"{apelido}/{fonte} ({info['paginas']} págs.)")
        # Ordenação local por dataHora (a API não aceita nenhum parâmetro
        # nesses endpoints — sonda de 11/12/2026 — e a ordem devolvida é
        # a da API, sem garantia).
        tramitacoes = sorted(tramitacoes,
                             key=lambda t: t.get("dataHora") or "",
                             reverse=True)
        votacoes = sorted(votacoes,
                          key=lambda v: v.get("dataHora") or "",
                          reverse=True)

        ementa = detalhe.get("ementa") or ""
        status_prop = (detalhe.get("statusProposicao") or {}).get("descricao")
        url_inteiro = detalhe.get("urlInteiroTeor")
        uri_api = detalhe.get("uri")
        link_oficial = url_inteiro or uri_api
        tipo_link = ("inteiro_teor" if url_inteiro else
                     ("uri_api" if uri_api else None))
        fonte_prop = montar_fonte(
            "Câmara dos Deputados", apelido, link_oficial, tipo_link,
            agora.isoformat(), "api_camara_detalhe")
        resumo["link_oficial"] = link_oficial
        resumo["fonte"] = fonte_prop

        # --- Senado ---
        st_sen, ct_sen, corpo_sen = senado_processo(
            client, prop["siglaTipo"], prop["numero"], prop["ano"])
        resumo["http"]["senado"] = st_sen
        http_log[f"{apelido}/senado"] = st_sen
        senado = {"situacao": None, "ementa": None, "tramitacoes": []}
        senado_bruto = None
        senado_ok = False
        if st_sen == 200:
            dados_sen = parse_json(corpo_sen)
            if dados_sen is not None:
                senado_ok = True
                senado = extrair_senado(dados_sen)
                if not senado["situacao"] and not senado["tramitacoes"]:
                    senado_bruto = corpo_sen.decode("utf-8", "replace")[:3000]
            else:
                senado_bruto = corpo_sen.decode("utf-8", "replace")[:3000]
                erros.append(f"{apelido}: Senado devolveu corpo não-JSON "
                             f"(content-type {ct_sen or 'desconhecido'})")
        else:
            erros.append(f"{apelido}: Senado falhou (HTTP {st_sen})")
        if senado_bruto:
            resumo["senado_formato_nao_reconhecido"] = True
            resumo["senado_amostra"] = senado_bruto

        # --- Portão de completude: sem os dados de comparação, não há
        # baseline nem "sem mudança". Uma fonte que falhou (HTTP 400 na
        # corrida de 11/12/2026) não pode virar lista vazia silenciosa:
        # o estado anterior é preservado e a próxima corrida tenta de novo.
        fontes_ok = {
            "detalhe": True,
            "tramitacoes": status_tram == 200,
            "relacionadas": status_rel == 200,
            "votacoes": status_vot in (200, 404),  # 404 = sem votos
            "senado": senado_ok,
        }
        resumo["fontes_ok"] = fontes_ok
        resumo["dados_completos"] = all(fontes_ok.values())
        if not resumo["dados_completos"]:
            resumo["fontes_falharam"] = sorted(
                k for k, ok in fontes_ok.items() if not ok)
            resumo["mudou"] = None
            erros.append(
                f"{apelido}: dados incompletos — "
                + ", ".join(
                    f"{k} HTTP {resumo['http'].get(k, '?')}"
                    for k in resumo["fontes_falharam"])
                + "; sem afirmação de mudança nesta corrida")
            continue

        # --- Camada 1: hash canônico do estado ---
        canonico = json.dumps({
            "status": status_prop,
            "ementa": ementa,
            "urlInteiroTeor": url_inteiro,
            "tramitacoes": [
                {"dataHora": t.get("dataHora"),
                 "descricao": t.get("descricaoTramitacao"),
                 "orgao": t.get("siglaOrgao")}
                for t in tramitacoes
            ],
            "relacionadas": sorted(
                str(r.get("id")) for r in relacionadas if r.get("id")),
            "votacoes": [
                {"dataHora": v.get("dataHora"), "aprovada": v.get("aprovada")}
                for v in votacoes
            ],
            "senado": senado,
        }, ensure_ascii=False, sort_keys=True)
        hash_novo = hash_estado(canonico)

        ultima_tram = tramitacoes[0] if tramitacoes else {}
        ultimo_voto = votacoes[0] if votacoes else {}
        placar = extrair_placar(ultimo_voto) if ultimo_voto else None
        ids_rel = sorted(str(r.get("id")) for r in relacionadas if r.get("id"))

        novo_estado_prop = {
            "camara_id": camara_id,
            "hash": hash_novo,
            "status": status_prop,
            "ementa": (ementa or "")[:1000],
            "url_inteiro_teor": url_inteiro,
            "uri_api": uri_api,
            "fonte": fonte_prop,
            "ultima_tramitacao": {
                "dataHora": ultima_tram.get("dataHora"),
                "descricao": ultima_tram.get("descricaoTramitacao"),
                "orgao": ultima_tram.get("siglaOrgao"),
            },
            "relacionadas_conhecidas": ids_rel,
            "ultimo_placar": placar,
            "senado": senado,
        }

        # A fonte DOU guarda o próprio sub-estado dentro da proposição:
        # a substituição do estado da tramitação nunca o apaga.
        if anterior.get("dou"):
            novo_estado_prop["dou"] = anterior["dou"]

        if baseline or anterior.get("hash") is None:
            # Primeira vez que vemos a proposição: só registra, sem alerta.
            estado["proposicoes"][apelido] = novo_estado_prop
            resumo["baseline"] = True
            if not baseline:
                # Proposição nova num sistema já rodando: a baseline
                # dela também cobre a pauta desta corrida (ver o bloco
                # da pauta) — incluir um alvo nunca gera postagem na
                # corrida de estreia.
                baseline_nesta_corrida.add(apelido)
            continue

        if hash_novo == anterior.get("hash"):
            resumo["mudou"] = False
            continue

        # --- Mudança real: identificar o que é novo ---
        resumo["mudou"] = True
        texto_base = " ".join([
            ementa,
            " ".join(t.get("descricaoTramitacao") or "" for t in tramitacoes),
            " ".join(r.get("ementa") or "" for r in relacionadas),
        ])
        bandeiras = escanear_bandeiras(texto_base)
        fantasmas = escanear_fantasmas(texto_base)

        # Texto inteiro oficial (só HTML; PDF fica registrado sem extração).
        # O escaneamento de fantasmas também roda no texto inteiro, porque
        # a citação (ex.: art. 149, § 5º) vive no texto, não na ementa.
        if url_inteiro:
            inteiro = buscar_texto_inteiro(client, url_inteiro)
            resumo["texto_inteiro"] = {k: v for k, v in inteiro.items()
                                       if k != "texto"}
            if inteiro.get("extracao") == "ok" and inteiro.get("texto"):
                fantasmas += [f for f in
                              escanear_fantasmas(inteiro["texto"])
                              if f not in fantasmas]

        # Diff estrutural da ementa + tramitações (para o resumo da corrida).
        texto_anterior = "\n".join([
            anterior.get("ementa") or "",
            (anterior.get("ultima_tramitacao") or {}).get("descricao") or "",
        ])
        texto_novo = "\n".join([
            ementa,
            (ultima_tram.get("descricaoTramitacao") or ""),
        ])
        diff = "\n".join(list(difflib.unified_diff(
            texto_anterior.splitlines(), texto_novo.splitlines(),
            lineterm=""))[:40])
        resumo["diff"] = diff
        resumo["bandeiras"] = [b["chave"] for b in bandeiras]
        resumo["fantasmas"] = [f["descricao"] for f in fantasmas]

        # Novas tramitações (dataHora depois da última conhecida).
        ultima_conhecida = (anterior.get("ultima_tramitacao") or {}).get(
            "dataHora") or ""
        novas_tram = [t for t in tramitacoes
                      if (t.get("dataHora") or "") > ultima_conhecida]
        novos_rel = [r for r in relacionadas
                     if str(r.get("id")) not in
                     set(anterior.get("relacionadas_conhecidas") or [])]
        voto_novo = False
        if placar and placar != anterior.get("ultimo_placar"):
            voto_novo = True
            resumo["novidades"].append("votacao")
        if novos_rel:
            resumo["novidades"].append(
                f"{len(novos_rel)} documento(s) relacionado(s) novo(s)")
        if (anterior.get("status") is not None
                and status_prop != anterior.get("status")):
            resumo["novidades"].append("status")
        if novas_tram:
            resumo["novidades"].append(
                f"{len(novas_tram)} tramitação(ões) nova(s)")

        # --- Montar o alerta (um por proposição mudada, por corrida) ---
        fato = None
        acao = None
        tipo = "tramitacao"
        if voto_novo and ultimo_voto:
            tipo = "votacao"
            data_voto = formatar_data(ultimo_voto.get("dataHora") or "")
            resultado = ""
            if placar and placar.get("aprovada") is True:
                resultado = " Resultado: aprovada."
            elif placar and placar.get("aprovada") is False:
                resultado = " Resultado: rejeitada."
            placar_txt = ""
            if placar and placar.get("sim") is not None \
                    and placar.get("nao") is not None:
                placar_txt = (f" Placar: {placar['sim']} a {placar['nao']}"
                              + (f" ({placar['abstencao']} abstenções)."
                                 if placar.get("abstencao") is not None
                                 else "."))
            fato = (f"Em {data_voto}, a Câmara votou {apelido}."
                    f"{resultado}{placar_txt}")
            acao = "Acompanhe o resultado e a próxima etapa da votação."
        elif novos_rel:
            tipo = "relacionado"
            rel = novos_rel[0]
            ementa_rel = (rel.get("ementa") or "")[:200]
            fato = (f"Entrou na tramitação um documento novo ligado a "
                    f"{apelido}: {rel.get('siglaTipo')} {rel.get('numero')}/"
                    f"{rel.get('ano')}"
                    + (f" — {ementa_rel}" if ementa_rel else "") + ". "
                    "Substitutivos e emendas entram como documentos "
                    "relacionados: é aqui que o texto pode mudar de "
                    "madrugada.")
            acao = ("Guarde este alerta e acompanhe a leitura detalhada "
                    "do documento novo.")
        elif novas_tram:
            tipo = "tramitacao"
            t0 = novas_tram[0]
            fato = (f"Nova tramitação em "
                    f"{formatar_data_hora(t0.get('dataHora') or '')}: "
                    f"{t0.get('descricaoTramitacao') or ''} "
                    f"({t0.get('siglaOrgao') or 'Câmara'}).")
            acao = "Guarde este alerta e acompanhe a próxima etapa."
        elif status_prop != anterior.get("status"):
            tipo = "status"
            fato = f"O status de {apelido} mudou para: {status_prop}."
            acao = "Guarde este alerta e acompanhe a próxima etapa."

        if fato:
            texto_alerta = montar_alerta(
                apelido, prop["tema"], tipo, fato, acao,
                bandeiras, fantasmas, link_oficial or "")
            alerta_id = hash_estado(apelido + tipo + fato +
                                    (link_oficial or ""))[:16]
            fila = estado.setdefault("fila_alertas", [])
            if not any(a.get("id") == alerta_id for a in fila):
                fila.append({
                    "id": alerta_id,
                    "apelido": apelido,
                    "tipo": tipo,
                    "quando": agora.isoformat(),
                    "texto": texto_alerta,
                    "link_oficial": link_oficial,
                    "fonte": fonte_prop,
                    "tamanho": len(texto_alerta),
                    "bandeiras": [b["chave"] for b in bandeiras],
                    "fantasmas": [f["descricao"] for f in fantasmas],
                })
                novos_alertas.append(alerta_id)

        estado["proposicoes"][apelido] = novo_estado_prop

    # --- Eventos e pauta (Plenário) ---
    hoje = agora.date()
    data_inicio = hoje.isoformat()
    data_fim = (hoje + timedelta(days=7)).isoformat()
    st_ev, eventos = camara_eventos(client, data_inicio, data_fim)
    http_log["eventos"] = st_ev
    pauta_nova = []
    pauta_sem_pauta = []
    total_plen = 0
    calendario_com_data = []
    for ev in eventos:
        orgaos = ev.get("orgaos") or []
        siglas = [o.get("sigla") for o in orgaos if isinstance(o, dict)]
        if "PLEN" not in siglas:
            continue  # v0: só o Plenário (comissões ficam p/ depois)
        total_plen += 1
        st_pauta, pauta, pag_pauta = camara_pauta(client, ev.get("id"))
        http_log[f"pauta/{ev.get('id')}"] = st_pauta
        http_log[f"pauta/{ev.get('id')}/paginas"] = pag_pauta["paginas"]
        if pag_pauta.get("truncado"):
            truncados.append(
                f"pauta/{ev.get('id')} ({pag_pauta['paginas']} págs.)")
        if st_pauta == 400:
            # Evento sem pauta: a sonda de 11/12/2026 mostrou que a URL
            # nua devolve 200 com dados=[] para evento sem pauta, então
            # um 400 aqui é inesperado — mas não é erro fatal: se TODAS
            # as pautas falharem, o resumo sinaliza.
            pauta_sem_pauta.append(ev.get("id"))
            continue
        if st_pauta != 200:
            erros.append(f"Pauta do evento {ev.get('id')} falhou "
                         f"(HTTP {st_pauta})")
            continue
        for item in pauta:
            # A pauta da Câmara usa "proposicao_" e
            # "proposicaoRelacionada_" (com sublinhado) — a chave
            # "proposicao" não existe na resposta real (sonda de
            # 11/12/2026, corpo da pauta do evento 85725). Uma proposição
            # pode estar na pauta diretamente ou via um requerimento
            # sobre ela (ex.: REQ de dispensa de interstício cuja
            # relacionada_ é a PEC) — as duas contam.
            ids_item = set()
            for chave in ("proposicao_", "proposicaoRelacionada_",
                          "proposicao"):
                sub = item.get(chave)
                if isinstance(sub, dict) and sub.get("id") is not None:
                    try:
                        ids_item.add(int(sub["id"]))
                    except (TypeError, ValueError):
                        pass
            if item.get("idProposicao") is not None:
                try:
                    ids_item.add(int(item["idProposicao"]))
                except (TypeError, ValueError):
                    pass
            if not ids_item:
                continue
            for prop in PROPOSICOES:
                cid = (prop.get("camara_id")
                       or estado["proposicoes"].get(prop["apelido"], {})
                       .get("camara_id"))
                if not cid or int(cid) not in ids_item:
                    continue
                # Direta (proposicao_ ou proposicao) tem precedência
                # sobre via requerimento (só a relacionada_ casa).
                via_direta = False
                for chave in ("proposicao_", "proposicao"):
                    sub = item.get(chave)
                    if (isinstance(sub, dict)
                            and sub.get("id") is not None
                            and int(sub["id"]) == int(cid)):
                        via_direta = True
                via = "pauta" if via_direta else "requerimento"
                entrada = {
                    "apelido": prop["apelido"],
                    "evento_id": ev.get("id"),
                    "data": (ev.get("dataHoraInicio") or "")[:10],
                    "evento": ev.get("descricao") or "Plenário",
                    "ordem": item.get("ordem"),
                    "via": via,
                }
                calendario_com_data.append(entrada)
                chave = f"{ev.get('id')}:{cid}"
                conhecidas = {p.get("chave")
                              for p in estado.get("pauta_conhecida", [])}
                if chave not in conhecidas:
                    pauta_nova.append(entrada)
                    estado.setdefault("pauta_conhecida", []).append(
                        {**entrada, "chave": chave})
    if st_ev != 200:
        erros.append(f"Eventos da Câmara falharam (HTTP {st_ev})")

    # Alertas de pauta (proposição entrou na Ordem do Dia).
    # Exceção: proposição que fez baseline NESTA corrida (foi incluída
    # agora num sistema já rodando) não gera alerta de pauta — a
    # entrada já foi registrada como conhecida em silêncio no bloco
    # acima, para a inclusão de um alvo novo nunca sair postando no
    # meio do caminho. Numa instalação nova (baseline global), o
    # comportamento é o original: a pauta do dia é notícia e alerta.
    pauta_alertavel = []
    pauta_baseline = []
    for entrada in pauta_nova:
        if entrada["apelido"] in baseline_nesta_corrida:
            pauta_baseline.append(entrada)
        else:
            pauta_alertavel.append(entrada)
    for entrada in pauta_alertavel:
        apelido = entrada["apelido"]
        prop = next(p for p in PROPOSICOES if p["apelido"] == apelido)
        est_prop = estado["proposicoes"].get(apelido, {})
        link = (est_prop.get("url_inteiro_teor")
                or est_prop.get("uri_api"))
        fonte_pauta = est_prop.get("fonte") or montar_fonte(
            "Câmara dos Deputados", apelido, link,
            ("inteiro_teor" if est_prop.get("url_inteiro_teor") else
             ("uri_api" if est_prop.get("uri_api") else None)),
            agora.isoformat(), "api_camara_detalhe")
        if entrada.get("via") == "requerimento":
            # Não é a proposição em si na pauta, e sim um requerimento
            # sobre ela (ex.: dispensa de interstício) — o fato precisa
            # dizer isso, sem afirmar que a PEC em si entrou na pauta.
            fato = (f"Um requerimento sobre {apelido} entrou na pauta do "
                    f"Plenário da Câmara para "
                    f"{formatar_data(entrada['data']) or 'data a confirmar'}.")
        else:
            fato = (f"{apelido} entrou na pauta do Plenário da Câmara para "
                    f"{formatar_data(entrada['data']) or 'data a confirmar'}.")
        acao = (f"A votação está marcada para "
                f"{formatar_data(entrada['data'])}. "
                "Acompanhe o resultado aqui na página.")
        texto_alerta = montar_alerta(
            apelido, prop["tema"], "pauta", fato, acao, [], [], link or "")
        alerta_id = hash_estado(apelido + "pauta" + fato +
                                (link or ""))[:16]
        fila = estado.setdefault("fila_alertas", [])
        if not any(a.get("id") == alerta_id for a in fila):
            fila.append({
                "id": alerta_id,
                "apelido": apelido,
                "tipo": "pauta",
                "quando": agora.isoformat(),
                "texto": texto_alerta,
                "link_oficial": link,
                "fonte": fonte_pauta,
                "tamanho": len(texto_alerta),
                "bandeiras": [],
                "fantasmas": [],
            })
            novos_alertas.append(alerta_id)

    # --- Fonte DOU: sanção/publicação (uma vez por dia) ---
    # Roda na primeira corrida a partir do meio-dia de Brasília (a
    # edição do dia já foi publicada) e só uma vez por dia por alvo —
    # o estado da fonte (ultima_data_conferida) é quem impede a
    # repetição nas corridas seguintes. Cliente sem post_form (ex.:
    # cliente de teste antigo) = fonte não configurada nesta corrida.
    resumo_dou = {}
    dou_ativo = False
    dou_falhou = False
    if getattr(client, "post_form", None) is not None:
        agora_brt = agora - timedelta(hours=3)
        if agora_brt.hour >= DOU_HORA_MINIMA_BRT:
            dou_ativo = True
            for prop in PROPOSICOES:
                info_dou, novos_dou = conferir_dou(
                    client, estado, prop, agora_brt.date(), agora)
                resumo_dou[prop["apelido"]] = info_dou
                novos_alertas.extend(novos_dou)
                if info_dou.get("erro"):
                    dou_falhou = True
                    erros.append(
                        f"{prop['apelido']}: fonte DOU — "
                        f"{info_dou['erro']}; estado da fonte "
                        "preservado, sem afirmação sobre sanção "
                        "nesta corrida")

    # --- Calendário: com data (pauta) e sem data (acompanhadas, fora) ---
    em_pauta = {c["apelido"] for c in calendario_com_data}
    calendario_sem_data = []
    for prop in PROPOSICOES:
        apelido = prop["apelido"]
        if apelido in em_pauta:
            continue
        est = estado["proposicoes"].get(apelido, {})
        observacao = "sem data marcada na pauta do Plenário"
        if st_ev != 200:
            observacao = (f"pauta indisponível nesta corrida "
                          f"(eventos HTTP {st_ev})")
        calendario_sem_data.append({
            "apelido": apelido,
            "status": est.get("status"),
            "data": None,
            "observacao": observacao,
        })
    calendario = {
        "atualizado_em": agora.isoformat(),
        "eventos_ok": st_ev == 200,
        "com_data": sorted(calendario_com_data, key=lambda c: c["data"] or ""),
        "sem_data": calendario_sem_data,
    }
    salvar_json(os.path.join(dir_resultados, "calendario.json"), calendario)

    # --- Completude geral da corrida (para o rascunho e o resumo) ---
    dados_incompletos = any(
        not r.get("dados_completos", True) for r in resumo_props.values()
    ) or st_ev != 200
    pauta_todas_400 = bool(total_plen) and \
        len(pauta_sem_pauta) == total_plen
    aviso = None
    if dados_incompletos:
        aviso = ("Fontes oficiais falharam nesta corrida — 'sem mudança' "
                 "NÃO pode ser afirmado nem descartado; os dados anteriores "
                 "foram preservados e a próxima corrida tenta de novo.")
    if pauta_todas_400:
        aviso = (aviso + " " if aviso else "") + (
            "Todas as pautas retornaram 400 — eventos sem pauta ou "
            "falha na API da Câmara nesta corrida.")
    if truncados:
        aviso = (aviso + " " if aviso else "") + (
            "Paginação truncada no teto de 10 páginas em: "
            + ", ".join(truncados)
            + " — itens além de ~150 por fonte não foram vistos "
            "nesta corrida.")
    if dou_falhou:
        aviso = (aviso + " " if aviso else "") + (
            "A fonte DOU (sanção/publicação) falhou nesta corrida — "
            "a conferência ficou para a próxima e o estado da fonte "
            "foi preservado; 'sem sanção' NÃO pode ser afirmado.")

    # --- Rascunho: primeiro alerta da fila ---
    fila = estado.get("fila_alertas") or []
    if fila:
        primeiro = fila[0]
        link_ok = link_eh_oficial(primeiro.get("link_oficial"))
        publicaria = bool(link_ok)
        motivo = None
        if not link_ok:
            motivo = "sem link oficial (urlInteiroTeor e uri ausentes na API)"
        rascunho = {
            "ha_alerta": True,
            "alerta_id": primeiro["id"],
            "apelido": primeiro["apelido"],
            "tipo": primeiro["tipo"],
            "quando": primeiro["quando"],
            "texto": primeiro["texto"],
            "link_oficial": primeiro.get("link_oficial"),
            "fonte": primeiro.get("fonte"),
            "tamanho": primeiro["tamanho"],
            "publicaria": publicaria,
            "motivo": motivo,
            "dry_run": dry_run,
            "fila_tamanho": len(fila),
        }
    else:
        motivo = "nenhuma mudança real detectada nesta corrida"
        if dados_incompletos:
            motivo = ("dados indisponíveis — fontes oficiais falharam; "
                      "mudança não pode ser afirmada nem descartada")
        rascunho = {
            "ha_alerta": False,
            "publicaria": False,
            "motivo": motivo,
            "dry_run": dry_run,
            "fila_tamanho": 0,
        }
    salvar_json(os.path.join(dir_resultados, "alerta-rascunho.json"),
                rascunho)
    if rascunho["ha_alerta"]:
        with open(os.path.join(dir_resultados, "alerta-rascunho.md"),
                  "w", encoding="utf-8") as f:
            f.write(rascunho["texto"] + "\n")

    estado["atualizado_em"] = agora.isoformat()
    salvar_json(caminho_estado, estado)

    resumo_corrida = {
        "quando": agora.isoformat(),
        "dry_run": dry_run,
        "baseline": baseline,
        "dados_incompletos": dados_incompletos,
        "aviso": aviso,
        "pauta_sem_pauta": pauta_sem_pauta,
        "pauta_todas_400": pauta_todas_400,
        "paginacao_truncada": truncados,
        "mudanca_detectada": bool(novos_alertas) or bool(pauta_alertavel),
        "novos_alertas": novos_alertas,
        "pauta_nova": pauta_nova,
        "pauta_baseline": pauta_baseline,
        "dou": {"ativo": dou_ativo, "falhou": dou_falhou,
                "proposicoes": resumo_dou},
        "proposicoes": resumo_props,
        "calendario": {"com_data": len(calendario["com_data"]),
                       "sem_data": len(calendario["sem_data"])},
        "alerta": {
            "gerado": rascunho["ha_alerta"],
            "publicaria": rascunho["publicaria"],
            "motivo": rascunho.get("motivo"),
            "tamanho": rascunho.get("tamanho"),
            "fonte": rascunho.get("fonte"),
            "fila_tamanho": rascunho["fila_tamanho"],
        },
        "postagem": None,  # publicar.py preenche depois, se postar
        "http": http_log,
        "erros": erros,
    }
    salvar_json(os.path.join(dir_resultados, "ultima-corrida.json"),
                resumo_corrida)
    return resumo_corrida


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    dir_resultados = "resultados"
    dry_run = True
    i = 0
    while i < len(argv):
        if argv[i] == "--resultados" and i + 1 < len(argv):
            dir_resultados = argv[i + 1]
            i += 2
        elif argv[i] == "--dry-run" and i + 1 < len(argv):
            dry_run = argv[i + 1].lower() not in ("false", "0", "no", "nao")
            i += 2
        else:
            print(f"argumento desconhecido: {argv[i]}", file=sys.stderr)
            return 2
    resumo = executar(HttpClient(), dir_resultados, dry_run=dry_run)
    print(json.dumps(resumo, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
