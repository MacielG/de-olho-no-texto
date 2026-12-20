#!/usr/bin/env python3
"""Testes locais do motor v0 — De Olho no Texto.

Rodam sem tocar na API real e sem postar nada no Facebook:
    python3 -m unittest test_motor -v

Cenários cobertos:
  (a) sem mudança -> nada acontece
  (b) nova tramitação -> alerta gerado
  (c) substitutivo em /relacionadas -> detectado
  (d) evento na pauta -> calendário atualizado
  (d2) proposição na pauta via proposicaoRelacionada_ (requerimento)
  (e) sem link oficial -> rascunho, sem postar
  (f) dry_run=true -> o POST do Facebook nunca é chamado
  (g) fonte com 400 -> dados incompletos, sem baseline oco
  (h) pauta com 400 -> "sem pauta", não erro
  (i) sem dados de comparação -> sem alerta e estado preservado
  (j) tramitações em ordem crescente -> ordenação local por dataHora
  (k) URLs dos sub-endpoints sem nenhum parâmetro (sonda 11/12/2026)
  (l) paginação por links: item mais recente na 2ª página (tramit.)
  (m) paginação por links: voto mais recente na 2ª página (votação)
  (n) alvo novo em sistema rodando: baseline de estreia sem alerta
      de pauta (a inclusão de um alvo nunca posta na corrida de estreia)
  (s1) fonte DOU: estreia é baseline — sanção achada no dia da estreia
      é registrada, mas NÃO alerta
  (s2) fonte DOU: sanção publicada no DOU -> exatamente 1 alerta
      `sancao_publicada` com o link público do ato; reexecução no mesmo
      dia não reconsulta e no dia seguinte não republica
  (s3) fonte DOU: busca sem resultado avança a data conferida, sem
      alerta e sem erro
  (s4) fonte DOU: portal rejeita (WAF) -> fonte marcada incompleta,
      estado preservado, sem alerta e sem "sem sanção" silencioso
  (s5) fonte DOU: antes do meio-dia de Brasília a fonte nem consulta
Extras: votação com placar, referência fantasma, bandeiras, link oficial,
rodapé honesto (sem "assistida por IA" no v0 determinístico).
"""

from datetime import datetime, timedelta, timezone  # noqa: E402

import json
import os
import sys
import tempfile
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import motor  # noqa: E402
import publicar  # noqa: E402

LINK_PEC = ("https://www.camara.leg.br/proposicoesWeb/prop_mostrarintegra"
            "?codteor=1234567&filename=pec-26-teste.pdf")
LINK_PL = ("https://www.camara.leg.br/proposicoesWeb/prop_mostrarintegra"
           "?codteor=7654321&filename=pl-6155-teste.pdf")


def _json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class FakeClient:
    """Cliente HTTP de mentira: responde com fixtures por URL."""

    def __init__(self, rotas):
        # rotas: lista de (prefixo_ou_url_exata, (status, content_type, corpo))
        self.rotas = rotas
        self.chamadas = []

    def get(self, url, headers=None):
        self.chamadas.append(url)
        melhor = None
        for padrao, resposta in self.rotas:
            if url == padrao:
                return resposta
            if url.startswith(padrao):
                if melhor is None or len(padrao) > len(melhor[0]):
                    melhor = (padrao, resposta)
        if melhor:
            return melhor[1]
        return 404, "application/json", b"{}"


def _detalhe(pid, ementa, status="Aguardando Deliberação", link=LINK_PEC):
    return {"dados": {
        "id": pid, "uri": f"https://dadosabertos.camara.leg.br/api/v2/proposicoes/{pid}",
        "siglaTipo": "PEC", "numero": 26, "ano": 2026, "ementa": ementa,
        "urlInteiroTeor": link,
        "statusProposicao": {"descricao": status},
    }}


def _tramitacoes(*itens):
    return {"dados": [
        {"dataHora": d, "descricaoTramitacao": desc, "siglaOrgao": org}
        for d, desc, org in itens]}


def _relacionadas(*itens):
    return {"dados": [
        {"id": i, "siglaTipo": s, "numero": n, "ano": a, "ementa": e}
        for i, s, n, a, e in itens]}


def _senado(situacao="Remetida à Câmara dos Deputados"):
    return {"Processo": {
        "Materia": {
            "CodigoMateria": "123456",
            "SiglaSubtipoMateria": "PEC",
            "NumeroMateria": 26,
            "AnoMateria": 2026,
            "EmentaMateria": "Altera a Constituição Federal.",
            "SituacaoAtual": {"DescricaoSituacao": situacao},
        },
        "Tramitacao": [
            {"DataTramitacao": "2026-12-10",
             "DescricaoTramitacao": "Aprovada em 2º turno no Senado."},
        ],
    }}


def montar_rotas(tram_pec, rel_pec, vot_pec=(), eventos=(), pauta=(),
                 detalhe_pec=None, senado=None, tram_pl=(), rel_pl=(),
                 detalhe_pl=None, falhas=None):
    """Monta as rotas de fixture. tram_pec/rel_pl etc. são listas já no
    formato de resposta da API (dict com 'dados').
    falhas: dict {trecho_da_url: (status, corpo_dict)} — substitui a
    resposta da rota cujo prefixo contenha o trecho. Ex.: {"/tramitacoes":
    (400, {...})} faz TODAS as tramitações falharem; {"/2664325/tramitacoes":
    (400, {...})} faz só as da PEC 26 falharem; {"/eventos/": (400, {...})}
    faz só a pauta falhar (a lista de eventos usa o prefixo "/eventos?")."""
    rotas = []
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes?siglaTipo=PEC&numero=26&ano=2026",
        (200, "application/json", _json_bytes({"dados": [{"id": 2664325}]}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes?siglaTipo=PL&numero=6155&ano=2026",
        (200, "application/json", _json_bytes({"dados": [{"id": 2662639}]}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2664325",
        (200, "application/json", _json_bytes(
            detalhe_pec or _detalhe(2664325, "Altera a Constituição Federal.")))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2664325/tramitacoes",
        (200, "application/json", _json_bytes(tram_pec))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2664325/relacionadas",
        (200, "application/json", _json_bytes(rel_pec))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2664325/votacoes",
        (200, "application/json", _json_bytes({"dados": list(vot_pec)}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2662639",
        (200, "application/json", _json_bytes(
            detalhe_pl or _detalhe(2662639, "Cria a Cide-Digital.", link=LINK_PL)))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2662639/tramitacoes",
        (200, "application/json", _json_bytes(tram_pl))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2662639/relacionadas",
        (200, "application/json", _json_bytes(rel_pl))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/2662639/votacoes",
        (200, "application/json", _json_bytes({"dados": []}))))
    rotas.append((
        "https://legis.senado.leg.br/dadosabertos/processo.json?sigla=PEC&numero=26&ano=2026",
        (200, "application/json", _json_bytes(senado or _senado()))))
    rotas.append((
        "https://legis.senado.leg.br/dadosabertos/processo.json?sigla=PL&numero=6155&ano=2026",
        (200, "application/json", _json_bytes(
            {"Processo": {"Materia": {"SituacaoAtual": {"DescricaoSituacao": "Em tramitação"}}}}))))
    # Rotas genéricas das demais proposições acompanhadas (fixture
    # mínima válida: busca, detalhe, listas vazias e Senado genérico),
    # para a suíte acompanhar a lista de alvos do motor quando ela
    # crescer. O id fictício só é usado para alvo sem id fixo no código.
    for i, prop in enumerate(motor.PROPOSICOES):
        if prop["apelido"] in ("PEC 26/2026", "PL 6155/2026"):
            continue
        fid = prop.get("camara_id") or (9900000 + i)
        base_prop = "https://dadosabertos.camara.leg.br/api/v2/proposicoes"
        rotas.append((
            f"{base_prop}?siglaTipo={prop['siglaTipo']}"
            f"&numero={prop['numero']}&ano={prop['ano']}",
            (200, "application/json", _json_bytes({"dados": [{"id": fid}]}))))
        rotas.append((
            f"{base_prop}/{fid}",
            (200, "application/json", _json_bytes(
                _detalhe(fid, f"Ementa fictícia de {prop['apelido']}.",
                         link=LINK_PL)))))
        for sub in ("tramitacoes", "relacionadas", "votacoes"):
            rotas.append((
                f"{base_prop}/{fid}/{sub}",
                (200, "application/json", _json_bytes({"dados": []}))))
        rotas.append((
            "https://legis.senado.leg.br/dadosabertos/processo.json"
            f"?sigla={prop['siglaTipo']}&numero={prop['numero']}"
            f"&ano={prop['ano']}",
            (200, "application/json", _json_bytes(
                {"Processo": {"Materia": {"SituacaoAtual": {
                    "DescricaoSituacao": "Em tramitação"}}}}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/eventos?",
        (200, "application/json", _json_bytes({"dados": list(eventos)}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/eventos/",
        (200, "application/json", _json_bytes({"dados": list(pauta)}))))
    if falhas:
        novas = []
        for padrao, resposta in rotas:
            substituida = resposta
            for trecho, (status, corpo) in falhas.items():
                if trecho in padrao:
                    substituida = (status, "application/json",
                                   _json_bytes(corpo))
            novas.append((padrao, substituida))
        rotas = novas
    return rotas


class FakeClientDou(FakeClient):
    """FakeClient + post_form, para a fonte DOU (pesquisa.in.gov.br).

    handler_post(url, campos) -> (status, content_type, corpo).
    Sem post_form o motor nem tenta a fonte DOU — é assim que os
    testes antigos (FakeClient puro) ficam determinísticos em
    qualquer horário.
    """

    def __init__(self, rotas, handler_post):
        super().__init__(rotas)
        self.handler_post = handler_post
        self.posts = []

    def post_form(self, url, campos, headers=None, encoding="iso-8859-1"):
        self.posts.append((url, dict(campos)))
        return self.handler_post(url, campos)


def _dou_pagina(itens, total=None):
    """Página de resultados da busca do DOU (fixture, ISO-8859-1).
    itens: lista de (pagina, data_br, trecho)."""
    if total is None:
        total = len(itens)
    partes = [
        "<html><head><title>Diário Oficial da União - busca</title>"
        "</head><body>",
        f"<div>{total} itens encontrados.</div>",
    ]
    for pagina, data_br, trecho in itens:
        partes.append(
            '<div class="item">'
            f'<a href="../jsp/visualiza/index.jsp?jornal=515'
            f'&pagina={pagina}&data={data_br}">Diário Oficial da '
            f'União - Seção 1</a><p>{trecho}</p></div>')
    partes.append("</body></html>")
    return "".join(partes).encode("iso-8859-1")


# Trecho de resultado como a busca devolve para o ato de sanção do
# PL 1893/2026 (o padrão real: "sancionado, se transforma na Lei nº …").
TRECHO_SANCAO_1893 = (
    "Atos do Poder Executivo. Faço saber que o Congresso Nacional "
    "decreta e eu sanciono a seguinte lei, oriunda do Projeto de Lei "
    "nº 1.893, de 2026: o projeto, após sancionado, se transforma na "
    "Lei nº 15.300, de 19 de dezembro de 2026.")
TERMO_1893 = "Projeto de Lei nº 1.893, de 2026"
ROTA_DOU_INICIO = (
    "https://pesquisa.in.gov.br/imprensa/core/start.action",
    (200, "text/html",
     "<html><body>Busca - Diário Oficial da União</body></html>"
     .encode("iso-8859-1")))


def _handler_dou(paginas):
    """paginas: dict {(termo, data_br): corpo_bytes}. Chave ausente =
    busca respondida com 0 itens."""
    def handler(url, campos):
        chave = (campos.get("edicao.txtPesquisa"),
                 campos.get("edicao.dtInicio"))
        corpo = paginas.get(chave)
        if corpo is None:
            corpo = _dou_pagina([], total=0)
        return 200, "text/html", corpo
    return handler


def rodar(rotas, tmp, dry_run=True):
    client = FakeClient(rotas)
    resumo = motor.executar(client, tmp, dry_run=dry_run)
    estado = json.load(open(os.path.join(tmp, "estado.json"),
                            encoding="utf-8"))
    rascunho = json.load(open(os.path.join(tmp, "alerta-rascunho.json"),
                              encoding="utf-8"))
    calendario = json.load(open(os.path.join(tmp, "calendario.json"),
                                encoding="utf-8"))
    return resumo, estado, rascunho, calendario, client


class TestMotor(unittest.TestCase):

    def test_a_sem_mudanca_nada_acontece(self):
        """(a) Segunda corrida idêntica: sem mudança, sem alerta, sem post."""
        with tempfile.TemporaryDirectory() as tmp:
            rotas = montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas())
            resumo1, _, rasc1, _, _ = rodar(rotas, tmp)
            self.assertTrue(resumo1["baseline"])
            self.assertFalse(rasc1["ha_alerta"])
            resumo2, _, rasc2, cal2, _ = rodar(rotas, tmp)
            self.assertFalse(resumo2["baseline"])
            self.assertFalse(resumo2["mudanca_detectada"])
            self.assertFalse(rasc2["ha_alerta"])
            self.assertEqual(rasc2["fila_tamanho"], 0)
            self.assertEqual(cal2["com_data"], [])
            self.assertEqual(len(cal2["sem_data"]),
                             len(motor.PROPOSICOES))

    def test_b_nova_tramitacao_gera_alerta(self):
        """(b) Tramitação nova -> mudança detectada, alerta no template."""
        with tempfile.TemporaryDirectory() as tmp:
            base = _tramitacoes(
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
            rodar(montar_rotas(tram_pec=base, rel_pec=_relacionadas()), tmp)
            novo = _tramitacoes(
                ("2026-12-11T21:40", "Aprovada em 2º turno.", "PLEN"),
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
            resumo, estado, rasc, _, _ = rodar(
                montar_rotas(tram_pec=novo, rel_pec=_relacionadas()), tmp)
            self.assertTrue(resumo["mudanca_detectada"])
            self.assertTrue(rasc["ha_alerta"])
            self.assertTrue(rasc["publicaria"])
            self.assertEqual(rasc["tipo"], "tramitacao")
            self.assertIn("🚨 MUDOU NO CONGRESSO", rasc["texto"])
            self.assertIn("**PEC 26/2026 —", rasc["texto"])
            self.assertIn("📌 O que aconteceu", rasc["texto"])
            self.assertIn("⚠️ O detalhe escondido", rasc["texto"])
            self.assertIn("👀 Por que isso importa pra você", rasc["texto"])
            self.assertIn("🔎 Confira você mesmo", rasc["texto"])
            self.assertIn("Fonte oficial:", rasc["texto"])
            self.assertIn("2º turno", rasc["texto"])
            self.assertIn(LINK_PEC, rasc["texto"])
            self.assertLessEqual(len(rasc["texto"]), 1200)
            self.assertEqual(len(estado["fila_alertas"]), 1)

    def test_b_fonte_registrada_no_pipeline(self):
        """Fonte: todo alerta carrega o registro da fonte no pipeline.

        estado.json (proposição + fila), alerta-rascunho.json e
        ultima-corrida.json trazem fonte com orgão, proposição, link
        oficial, tipo do link e domínio oficial — não só no texto.
        """
        with tempfile.TemporaryDirectory() as tmp:
            base = _tramitacoes(
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
            rodar(montar_rotas(tram_pec=base, rel_pec=_relacionadas()), tmp)
            novo = _tramitacoes(
                ("2026-12-11T21:40", "Aprovada em 2º turno.", "PLEN"),
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
            resumo, estado, rasc, _, _ = rodar(
                montar_rotas(tram_pec=novo, rel_pec=_relacionadas()), tmp)
            fonte_fila = estado["fila_alertas"][0]["fonte"]
            self.assertEqual(fonte_fila["link"], LINK_PEC)
            self.assertEqual(fonte_fila["proposicao"], "PEC 26/2026")
            self.assertEqual(fonte_fila["orgao"], "Câmara dos Deputados")
            self.assertEqual(fonte_fila["tipo_link"], "inteiro_teor")
            self.assertTrue(fonte_fila["dominio_oficial"])
            self.assertEqual(
                estado["proposicoes"]["PEC 26/2026"]["fonte"], fonte_fila)
            self.assertEqual(rasc["fonte"], fonte_fila)
            self.assertEqual(resumo["alerta"]["fonte"], fonte_fila)
            self.assertEqual(resumo["proposicoes"]["PEC 26/2026"]["fonte"],
                             fonte_fila)
            self.assertIn(LINK_PEC, rasc["texto"])

    def test_b_votacao_com_placar(self):
        """(b2) Votação nova com placar da API -> alerta de votação real."""
        with tempfile.TemporaryDirectory() as tmp:
            base = _tramitacoes(
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
            rodar(montar_rotas(tram_pec=base, rel_pec=_relacionadas()), tmp)
            voto = {"dataHora": "2026-12-11T21:40", "aprovada": True,
                    "votosSim": 356, "votosNao": 116, "votosAbstencao": 3}
            resumo, _, rasc, _, _ = rodar(montar_rotas(
                tram_pec=base, rel_pec=_relacionadas(), vot_pec=[voto]), tmp)
            self.assertTrue(resumo["mudanca_detectada"])
            self.assertEqual(rasc["tipo"], "votacao")
            self.assertIn("356 a 116", rasc["texto"])
            self.assertIn("aprovada", rasc["texto"].lower())

    def test_c_substitutivo_em_relacionadas(self):
        """(c) Documento novo em /relacionadas -> detectado como alerta."""
        with tempfile.TemporaryDirectory() as tmp:
            rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas()), tmp)
            resumo, _, rasc, _, _ = rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(
                    (777001, "EMC", 1, 2026, "Emenda de comissão."))), tmp)
            self.assertTrue(resumo["mudanca_detectada"])
            self.assertEqual(rasc["tipo"], "relacionado")
            self.assertIn("EMC 1/2026", rasc["texto"])
            self.assertIn("documento novo", rasc["texto"])

    def test_d_evento_na_pauta_atualiza_calendario(self):
        """(d) Proposição na pauta do Plenário -> calendário + alerta.

        A pauta real da Câmara usa "proposicao_" (com sublinhado) —
        a chave "proposicao" não existe na resposta (sonda 11/12/2026,
        pauta do evento 85725)."""
        with tempfile.TemporaryDirectory() as tmp:
            evento = {"id": 555, "dataHoraInicio": "2026-12-11T14:00",
                      "descricao": "Sessão Deliberativa Extraordinária",
                      "orgaos": [{"sigla": "PLEN"}]}
            pauta = [{"ordem": 1,
                      "proposicao_": {"id": 2664325, "siglaTipo": "PEC",
                                      "numero": 26, "ano": 2026}}]
            resumo, _, rasc, cal, _ = rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(),
                eventos=[evento], pauta=pauta), tmp)
            self.assertEqual(len(cal["com_data"]), 1)
            self.assertEqual(cal["com_data"][0]["apelido"], "PEC 26/2026")
            self.assertEqual(cal["com_data"][0]["data"], "2026-12-11")
            self.assertEqual(cal["com_data"][0]["via"], "pauta")
            self.assertEqual(len(cal["sem_data"]),
                             len(motor.PROPOSICOES) - 1)
            self.assertTrue(rasc["ha_alerta"])
            self.assertEqual(rasc["tipo"], "pauta")
            self.assertIn("pauta", rasc["texto"].lower())

    def test_d2_evento_na_pauta_via_requerimento(self):
        """(d2) A proposição aparece na pauta só como
        proposicaoRelacionada_ (ex.: REQ 4663/2026 de dispensa de
        interstício, cuja relacionada é a PEC 26) -> o calendário
        também a lista, com via='requerimento', e o alerta diz que é
        um requerimento sobre a proposição, não a proposição em si."""
        with tempfile.TemporaryDirectory() as tmp:
            evento = {"id": 85725, "dataHoraInicio": "2026-12-11T10:00",
                      "descricao": "Sessão Deliberativa Extraordinária",
                      "orgaos": [{"sigla": "PLEN"}]}
            pauta = [{"ordem": 1, "titulo": "REQ 4663/2026",
                      "proposicao_": {"id": 999001, "siglaTipo": "REQ",
                                      "numero": 4663, "ano": 2026},
                      "proposicaoRelacionada_": {
                          "id": 2664325, "siglaTipo": "PEC",
                          "numero": 26, "ano": 2026}}]
            resumo, _, rasc, cal, _ = rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(),
                eventos=[evento], pauta=pauta), tmp)
            self.assertEqual(len(cal["com_data"]), 1)
            self.assertEqual(cal["com_data"][0]["apelido"], "PEC 26/2026")
            self.assertEqual(cal["com_data"][0]["data"], "2026-12-11")
            self.assertEqual(cal["com_data"][0]["via"], "requerimento")
            self.assertTrue(rasc["ha_alerta"])
            self.assertEqual(rasc["tipo"], "pauta")
            self.assertIn("requerimento", rasc["texto"].lower())

    def test_rodape_honesto_sem_ia(self):
        """A assinatura do modelo novo (aprovado em 15/12/2026) é um
        slogan da página: não afirma IA nem revisão humana — o motor v0
        é determinístico e o texto não pode dizer 'assistida por IA'."""
        with tempfile.TemporaryDirectory() as tmp:
            base = _tramitacoes(
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
            rodar(montar_rotas(tram_pec=base, rel_pec=_relacionadas()), tmp)
            novo = _tramitacoes(
                ("2026-12-11T21:40", "Aprovada em 2º turno.", "PLEN"),
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
            _, _, rasc, _, _ = rodar(
                montar_rotas(tram_pec=novo, rel_pec=_relacionadas()), tmp)
            self.assertTrue(rasc["ha_alerta"])
            self.assertIn("*De Olho no Texto: a gente lê o texto oficial "
                          "antes de virar lei", rasc["texto"])
            self.assertNotIn("assistida por IA", rasc["texto"])
            self.assertNotIn("inteligência artificial",
                             rasc["texto"].lower())
            self.assertLessEqual(len(rasc["texto"]), 1200)

    def test_modelo_novo_com_ponto_de_atencao(self):
        """Modelo aprovado em 15/12/2026, com ponto de atenção: todos os
        blocos presentes, detalhe = ponto detectado, sem a frase antiga
        'depende de revisão' e sem os rótulos do template anterior."""
        texto = motor.montar_alerta(
            "PEC 26/2026", "tema de teste", "tramitacao",
            "Nova tramitação em 11/12/2026 às 21:40: aprovada em 2º "
            "turno (PLEN).",
            "Guarde este alerta e acompanhe a próxima etapa.",
            [], [{"descricao": "o texto cita o art. 149, § 5º da "
                               "Constituição, que ainda não existe"}],
            LINK_PEC)
        self.assertTrue(texto.startswith("🚨 MUDOU NO CONGRESSO"))
        self.assertIn("**PEC 26/2026 — tema de teste**", texto)
        self.assertIn("📌 O que aconteceu", texto)
        self.assertIn("aprovada em 2º turno", texto)
        self.assertIn("⚠️ O detalhe escondido", texto)
        self.assertIn("art. 149, § 5º", texto)
        self.assertIn("👀 Por que isso importa pra você", texto)
        self.assertIn("Guarde este alerta", texto)
        self.assertIn("🔎 Confira você mesmo", texto)
        self.assertIn(f"Fonte oficial: Câmara dos Deputados — {LINK_PEC}",
                      texto)
        self.assertTrue(texto.endswith(motor.RODAPE))
        self.assertNotIn("depende de revisão", texto)
        self.assertNotIn("QUEM GANHA E QUEM PERDE", texto)
        self.assertNotIn("O QUE MUDOU:", texto)
        self.assertLessEqual(len(texto), 1200)

    def test_modelo_novo_sem_ponto_de_atencao(self):
        """Sem ponto detectado, o bloco ⚠️ traz a frase honesta do modelo
        novo — nunca detalhe inventado nem 'depende de revisão'."""
        texto = motor.montar_alerta(
            "PL 6155/2026", "tema de teste", "tramitacao",
            "Nova tramitação em 11/12/2026 às 10:00: recebido na "
            "comissão (CFT).",
            "Guarde este alerta e acompanhe a próxima etapa.",
            [], [], LINK_PL)
        self.assertIn("⚠️ O detalhe escondido", texto)
        self.assertIn("Nenhum detalhe escondido detectado neste trecho",
                      texto)
        self.assertIn("o texto completo está na fonte oficial", texto)
        self.assertNotIn("depende de revisão", texto)
        self.assertIn(LINK_PL, texto)
        self.assertTrue(texto.endswith(motor.RODAPE))
        self.assertLessEqual(len(texto), 1200)

    def test_e_sem_link_oficial_rascunho_sem_postar(self):
        """(e) Sem urlInteiroTeor e sem uri -> rascunho, publicaria=false."""
        with tempfile.TemporaryDirectory() as tmp:
            detalhe_sem_link = {"dados": {
                "id": 2664325, "uri": None, "siglaTipo": "PEC", "numero": 26,
                "ano": 2026, "ementa": "Altera a Constituição Federal.",
                "urlInteiroTeor": None,
                "statusProposicao": {"descricao": "Em tramitação"}}}
            rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(),
                detalhe_pec=detalhe_sem_link), tmp)
            resumo, _, rasc, _, _ = rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-11T21:40", "Aprovada em 2º turno.", "PLEN"),
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(),
                detalhe_pec=detalhe_sem_link), tmp)
            self.assertTrue(resumo["mudanca_detectada"])
            self.assertTrue(rasc["ha_alerta"])
            self.assertFalse(rasc["publicaria"])
            self.assertIn("sem link oficial", rasc["motivo"])

            # publicar.py com esse rascunho não posta nada.
            os.environ.pop("FACEBOOK_PAGE_TOKEN", None)
            chamadas = []
            real_urlopen = urllib.request.urlopen

            def _fake_urlopen(req, timeout=None):
                chamadas.append(req)
                raise AssertionError("publicar.py não deve chamar a rede")

            urllib.request.urlopen = _fake_urlopen
            try:
                codigo = publicar.main(["--resultados", tmp])
            finally:
                urllib.request.urlopen = real_urlopen
            self.assertEqual(codigo, 0)
            self.assertEqual(chamadas, [])
            pub = json.load(open(os.path.join(tmp, "publicacao.json"),
                                 encoding="utf-8"))
            self.assertFalse(pub["postado"])

    def test_f_dry_run_nunca_posta(self):
        """(f) Em dry_run, o motor nunca toca no Facebook e o workflow
        só posta com dry_run=false (condição no motor.yml)."""
        # 1. motor.py não contém nenhuma referência ao Facebook no código
        # (só no docstring, que explica que ele NÃO publica lá).
        caminho_motor = os.path.join(os.path.dirname(
            os.path.abspath(__file__)), "motor.py")
        fonte = open(caminho_motor, encoding="utf-8").read()
        abertura = fonte.find('"""')
        fechamento = fonte.find('"""', abertura + 3)
        codigo = fonte[fechamento + 3:] if fechamento > 0 else fonte
        self.assertNotIn("facebook", codigo.lower())
        self.assertNotIn("graph.facebook", codigo.lower())
        self.assertNotIn("FACEBOOK_PAGE_TOKEN", codigo)
        # 2. O workflow só chama publicar.py quando dry_run é 'false'.
        caminho_wf = os.path.join(os.path.dirname(
            os.path.abspath(__file__)), "motor.yml")
        wf = open(caminho_wf, encoding="utf-8").read()
        self.assertIn("DRY_RUN", wf)
        self.assertIn("dry_run", wf)
        self.assertIn("env.DRY_RUN == 'false'", wf)
        # 3. publicar.py sem token não faz nenhuma chamada HTTP.
        with tempfile.TemporaryDirectory() as tmp:
            rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas()), tmp)
            rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-11T21:40", "Aprovada em 2º turno.", "PLEN"),
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas()), tmp, dry_run=True)
            rasc = json.load(open(os.path.join(tmp, "alerta-rascunho.json"),
                                  encoding="utf-8"))
            self.assertTrue(rasc["dry_run"])
            os.environ.pop("FACEBOOK_PAGE_TOKEN", None)
            chamadas = []
            real_urlopen = urllib.request.urlopen

            def _fake_urlopen(req, timeout=None):
                chamadas.append(req)
                raise AssertionError("nenhuma chamada HTTP em dry_run")

            urllib.request.urlopen = _fake_urlopen
            try:
                codigo = publicar.main(["--resultados", tmp])
            finally:
                urllib.request.urlopen = real_urlopen
            self.assertEqual(codigo, 0)
            self.assertEqual(chamadas, [])

    def test_g_fonte_400_sem_baseline_ocoo(self):
        """(g) tramitacoes/relacionadas/votacoes com 400 -> dados
        incompletos: sem hash, sem 'mudou', sem alerta; a corrida
        seguinte refaz a baseline sem alerta falso."""
        erro400 = {"titulo": "Requisição inválida",
                   "mensagem": "Parâmetro inválido.", "status": 400}
        falhas = {
            "/2664325/tramitacoes": (400, erro400),
            "/2664325/relacionadas": (400, erro400),
            "/2664325/votacoes": (400, erro400),
        }
        base = _tramitacoes(
            ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
        with tempfile.TemporaryDirectory() as tmp:
            resumo1, estado1, rasc1, _, _ = rodar(
                montar_rotas(tram_pec=base, rel_pec=_relacionadas(),
                             falhas=falhas), tmp)
            prop = resumo1["proposicoes"]["PEC 26/2026"]
            self.assertFalse(prop["dados_completos"])
            self.assertIsNone(prop["mudou"])
            self.assertEqual(prop["fontes_falharam"],
                             ["relacionadas", "tramitacoes", "votacoes"])
            self.assertTrue(resumo1["dados_incompletos"])
            self.assertIsNotNone(resumo1["aviso"])
            self.assertFalse(resumo1["mudanca_detectada"])
            self.assertFalse(rasc1["ha_alerta"])
            self.assertIn("dados indisponíveis", rasc1["motivo"])
            self.assertNotIn("hash", estado1["proposicoes"].get(
                "PEC 26/2026", {}))
            # O PL 6155 (fontes OK) fez baseline normal.
            self.assertTrue(resumo1["proposicoes"]["PL 6155/2026"]
                            ["dados_completos"])
            # Corrida 2, agora com os dados OK -> baseline da PEC, sem alerta.
            resumo2, _, rasc2, _, _ = rodar(
                montar_rotas(tram_pec=base, rel_pec=_relacionadas()), tmp)
            self.assertTrue(resumo2["proposicoes"]["PEC 26/2026"]
                            .get("baseline"))
            self.assertFalse(resumo2["mudanca_detectada"])
            self.assertFalse(rasc2["ha_alerta"])

    def test_h_pauta_400_e_sem_pauta(self):
        """(h) Evento com pauta 400 -> 'sem pauta', não erro; o calendário
        segue e a falha fica visível no resumo."""
        erro400 = {"titulo": "Requisição inválida",
                   "mensagem": "O evento não possui pauta.", "status": 400}
        evento = {"id": 83197, "dataHoraInicio": "2026-12-11T14:00",
                  "descricao": "Sessão Solene",
                  "orgaos": [{"sigla": "PLEN"}]}
        with tempfile.TemporaryDirectory() as tmp:
            resumo, _, rasc, cal, _ = rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(),
                eventos=[evento], pauta=[],
                falhas={"/eventos/": (400, erro400)}), tmp)
            self.assertEqual(resumo["erros"], [])
            self.assertEqual(resumo["pauta_sem_pauta"], [83197])
            self.assertTrue(resumo["pauta_todas_400"])
            self.assertEqual(cal["com_data"], [])
            self.assertFalse(rasc["ha_alerta"])

    def test_i_sem_dados_de_comparacao_sem_alerta(self):
        """(i) Baseline OK; corrida com fontes 400 -> sem alerta e sem
        'mudou'; o estado guardado não é corrompido e a corrida seguinte,
        com os dados de volta e idênticos, não gera alerta falso."""
        erro400 = {"titulo": "Requisição inválida",
                   "mensagem": "Parâmetro inválido.", "status": 400}
        base = _tramitacoes(
            ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
        falhas = {"/2664325/tramitacoes": (400, erro400),
                  "/2664325/relacionadas": (400, erro400),
                  "/2664325/votacoes": (400, erro400)}
        with tempfile.TemporaryDirectory() as tmp:
            rodar(montar_rotas(tram_pec=base, rel_pec=_relacionadas()), tmp)
            resumo2, estado2, rasc2, _, _ = rodar(
                montar_rotas(tram_pec=base, rel_pec=_relacionadas(),
                             falhas=falhas), tmp)
            prop2 = resumo2["proposicoes"]["PEC 26/2026"]
            self.assertFalse(prop2["dados_completos"])
            self.assertIsNone(prop2["mudou"])
            self.assertFalse(resumo2["mudanca_detectada"])
            self.assertFalse(rasc2["ha_alerta"])
            self.assertEqual(estado2["fila_alertas"], [])
            # O hash guardado na baseline continua lá.
            self.assertIn("hash", estado2["proposicoes"]["PEC 26/2026"])
            # Corrida 3: dados de volta, idênticos -> sem mudança.
            resumo3, _, rasc3, _, _ = rodar(
                montar_rotas(tram_pec=base, rel_pec=_relacionadas()), tmp)
            self.assertFalse(resumo3["mudanca_detectada"])
            self.assertFalse(rasc3["ha_alerta"])
            self.assertFalse(resumo3["proposicoes"]["PEC 26/2026"]["mudou"])

    def test_j_ordem_local_por_dataHora(self):
        """(j) A API devolve as tramitações em ordem crescente; o motor
        ordena localmente e a mais recente continua sendo a última."""
        asc = _tramitacoes(
            ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"),
            ("2026-12-11T21:40", "Aprovada em 2º turno.", "PLEN"))
        with tempfile.TemporaryDirectory() as tmp:
            resumo1, estado1, _, _, _ = rodar(
                montar_rotas(tram_pec=asc, rel_pec=_relacionadas()), tmp)
            self.assertTrue(resumo1["baseline"])
            ult = estado1["proposicoes"]["PEC 26/2026"]["ultima_tramitacao"]
            self.assertEqual(ult["dataHora"], "2026-12-11T21:40")
            self.assertIn("2º turno", ult["descricao"])
            # Nova tramitação, ainda em ordem crescente -> alerta.
            asc2 = _tramitacoes(
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"),
                ("2026-12-11T21:40", "Aprovada em 2º turno.", "PLEN"),
                ("2026-12-12T10:00", "Remetida ao Senado.", "PLEN"))
            resumo2, _, rasc2, _, _ = rodar(
                montar_rotas(tram_pec=asc2, rel_pec=_relacionadas()), tmp)
            self.assertTrue(resumo2["mudanca_detectada"])
            self.assertIn("Remetida ao Senado", rasc2["texto"])

    def test_k_urls_sem_parametros_nos_subendpoints(self):
        """(k) Sonda de 11/12/2026: os sub-endpoints rejeitam qualquer
        parâmetro — as URLs montadas pelo motor não podem ter '?'."""
        with tempfile.TemporaryDirectory() as tmp:
            rotas = montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas())
            _, _, _, _, client = rodar(rotas, tmp)
            alvos = ("/tramitacoes", "/relacionadas", "/votacoes", "/pauta")
            for url in client.chamadas:
                for alvo in alvos:
                    if alvo in url:
                        self.assertNotIn(
                            "?", url,
                            f"URL com parâmetro proibido: {url}")
            # Os únicos com parâmetro permitido: /eventos, a busca
            # /proposicoes e o /processo do Senado (sonda de 11/12/2026).
            permitidos = ("/eventos?", "/proposicoes?", "/processo.json?")
            for url in client.chamadas:
                if "?" not in url:
                    continue
                self.assertTrue(
                    any(p in url for p in permitidos),
                    f"parâmetro fora dos endpoints permitidos: {url}")

    def test_l_paginacao_links_tramitacoes(self):
        """(l) Paginação por links: a tramitação mais recente está na
        segunda página e o motor a encontra (não perde o item novo)."""
        proxima = ("https://dadosabertos.camara.leg.br/api/v2/proposicoes/"
                   "2664325/tramitacoes?pagina=2")
        pag1 = {"dados": [
            {"dataHora": "2026-12-10T23:00",
             "descricaoTramitacao": "Aprovada em 1º turno.",
             "siglaOrgao": "PLEN"}],
            "links": [{"rel": "next", "href": proxima}]}
        pag2_vazia = {"dados": [], "links": [
            {"rel": "self", "href": proxima}]}
        pag2_nova = {"dados": [
            {"dataHora": "2026-12-11T21:40",
             "descricaoTramitacao": "Aprovada em 2º turno.",
             "siglaOrgao": "PLEN"}],
            "links": [{"rel": "self", "href": proxima}]}

        def rotas(pag2):
            base = montar_rotas(tram_pec=pag1, rel_pec=_relacionadas())
            base.append((proxima, (200, "application/json",
                                   _json_bytes(pag2))))
            return base

        with tempfile.TemporaryDirectory() as tmp:
            resumo1, estado1, _, _, client1 = rodar(rotas(pag2_vazia), tmp)
            self.assertTrue(resumo1["baseline"])
            pag = resumo1["proposicoes"]["PEC 26/2026"]["paginacao"]
            self.assertEqual(pag["tramitacoes"]["paginas"], 2)
            self.assertTrue(pag["tramitacoes"]["links"])
            self.assertIn(proxima, client1.chamadas)
            # Corrida 2: o item novo aparece na página 2.
            resumo2, _, rasc2, _, _ = rodar(rotas(pag2_nova), tmp)
            self.assertTrue(resumo2["mudanca_detectada"])
            self.assertTrue(rasc2["ha_alerta"])
            self.assertIn("2º turno", rasc2["texto"])

    def test_m_paginacao_links_votacoes(self):
        """(m) Paginação por links também vale para votações: o voto mais
        recente está na segunda página e vira alerta de votação."""
        url_vot = ("https://dadosabertos.camara.leg.br/api/v2/proposicoes/"
                   "2664325/votacoes")
        proxima = url_vot + "?pagina=2"
        pag1 = {"dados": [], "links": [{"rel": "next", "href": proxima}]}
        voto = {"dataHora": "2026-12-11T21:40", "aprovada": True,
                "votosSim": 356, "votosNao": 116, "votosAbstencao": 3}
        pag2_vazia = {"dados": [], "links": [{"rel": "self", "href": proxima}]}
        pag2_voto = {"dados": [voto],
                     "links": [{"rel": "self", "href": proxima}]}

        def rotas(pag2):
            base = montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(), vot_pec=[])
            # A rota de votações do montar_rotas não traz links: troca
            # pela página 1 com rel=next (a rota exata vence o prefixo).
            base = [r for r in base if r[0] != url_vot]
            base.append((url_vot, (200, "application/json",
                                   _json_bytes(pag1))))
            base.append((proxima, (200, "application/json",
                                   _json_bytes(pag2))))
            return base

        with tempfile.TemporaryDirectory() as tmp:
            resumo1, _, _, _, client1 = rodar(rotas(pag2_vazia), tmp)
            self.assertTrue(resumo1["baseline"])
            pag = resumo1["proposicoes"]["PEC 26/2026"]["paginacao"]
            self.assertEqual(pag["votacoes"]["paginas"], 2)
            self.assertTrue(pag["votacoes"]["links"])
            self.assertIn(proxima, client1.chamadas)
            # Corrida 2: o voto aparece na página 2.
            resumo2, _, rasc2, _, _ = rodar(rotas(pag2_voto), tmp)
            self.assertTrue(resumo2["mudanca_detectada"])
            self.assertEqual(rasc2["tipo"], "votacao")
            self.assertIn("356 a 116", rasc2["texto"])

    def test_n_alvo_novo_em_sistema_rodando_baseline_sem_alerta_pauta(self):
        """(n) Alvo incluído num sistema já rodando: a corrida de
        estreia dele é baseline completa — mesmo estando na pauta do
        Plenário, NÃO gera alerta nem postagem; a entrada da pauta é
        registrada como conhecida e o calendário a lista. Na corrida
        seguinte, uma pauta NOVA do mesmo alvo alerta normalmente."""
        base = _tramitacoes(
            ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN"))
        evento = {"id": 556, "dataHoraInicio": "2026-12-16T14:00",
                  "descricao": "Sessão Deliberativa Extraordinária",
                  "orgaos": [{"sigla": "PLEN"}]}
        pauta_ia = [{"ordem": 1,
                     "proposicao_": {"id": 2487262, "siglaTipo": "PL",
                                     "numero": 2338, "ano": 2023}}]
        erro400 = {"titulo": "Requisição inválida",
                   "mensagem": "Parâmetro inválido.", "status": 400}
        with tempfile.TemporaryDirectory() as tmp:
            # Corrida 1: o PL 2338/2023 está fora do ar (ainda não
            # "incluído"); os demais fazem a baseline global.
            rodar(montar_rotas(
                tram_pec=base, rel_pec=_relacionadas(),
                falhas={"/proposicoes/2487262": (400, erro400)}), tmp)
            # Corrida 2: o alvo "entra" e já está na pauta -> baseline
            # silenciosa: sem alerta, fila vazia, pauta registrada.
            resumo2, estado2, rasc2, cal2, _ = rodar(montar_rotas(
                tram_pec=base, rel_pec=_relacionadas(),
                eventos=[evento], pauta=pauta_ia), tmp)
            self.assertTrue(resumo2["proposicoes"]["PL 2338/2023"]
                            .get("baseline"))
            self.assertEqual(len(resumo2["pauta_baseline"]), 1)
            self.assertFalse(resumo2["mudanca_detectada"])
            self.assertFalse(rasc2["ha_alerta"])
            self.assertEqual(estado2["fila_alertas"], [])
            self.assertEqual(len(cal2["com_data"]), 1)
            self.assertEqual(cal2["com_data"][0]["apelido"],
                             "PL 2338/2023")
            # Corrida 3: pauta nova (outro evento) do mesmo alvo ->
            # alerta de pauta normal.
            evento2 = {"id": 557, "dataHoraInicio": "2026-12-17T14:00",
                       "descricao": "Sessão Deliberativa Extraordinária",
                       "orgaos": [{"sigla": "PLEN"}]}
            resumo3, _, rasc3, _, _ = rodar(montar_rotas(
                tram_pec=base, rel_pec=_relacionadas(),
                eventos=[evento2], pauta=pauta_ia), tmp)
            self.assertEqual(resumo3["pauta_baseline"], [])
            self.assertTrue(rasc3["ha_alerta"])
            self.assertEqual(rasc3["tipo"], "pauta")
            self.assertEqual(rasc3["apelido"], "PL 2338/2023")

    def test_referencia_fantasma_e_bandeiras(self):
        """O detector marca art. 149, § 5º e as palavras de risco."""
        texto = ("A Cide-Digital é criada com base no art. 149, § 5º da "
                 "Constituição. O BPC terá deduções na forma da lei, sem "
                 "prazo definido, e o CNJ julgará o precatório.")
        fantasmas = motor.escanear_fantasmas(texto)
        self.assertEqual(len(fantasmas), 1)
        self.assertIn("149", fantasmas[0]["descricao"])
        chaves = {b["chave"] for b in motor.escanear_bandeiras(texto)}
        self.assertTrue({"BPC", "na forma da lei", "sem prazo", "CNJ",
                         "precatório"} <= chaves)

    def test_placar_variacoes_e_link_oficial(self):
        self.assertEqual(
            motor.extrair_placar({"placarSim": 10, "placarNao": 5})["sim"], 10)
        self.assertIsNone(motor.extrair_placar({"descricao": "votação"}))
        self.assertTrue(motor.link_eh_oficial(
            "https://www.camara.leg.br/x"))
        self.assertTrue(motor.link_eh_oficial(
            "https://dadosabertos.camara.leg.br/api/v2/proposicoes/1"))
        self.assertFalse(motor.link_eh_oficial("https://exemplo.com/x"))
        self.assertFalse(motor.link_eh_oficial(""))

    def test_senado_formato_alternativo(self):
        """O extrator do Senado não depende de um formato único."""
        dados = {"Materias": {"Materia": {
            "EmentaMateria": "Teste.",
            "SituacaoAtual": {"DescricaoSituacao": "Aguardando votação."}}}}
        achado = motor.extrair_senado(dados)
        self.assertEqual(achado["situacao"], "Aguardando votação.")
        self.assertEqual(achado["ementa"], "Teste.")

    # --- publicar.py: normalização \r e idempotência (16/12/2026) ---

    def _preparar_publicacao(self, tmp, texto, ultimo_alerta=None):
        """Monta resultados/ mínimo para rodar publicar.main de verdade."""
        rasc = {
            "ha_alerta": True, "publicaria": True,
            "alerta_id": "abc123abc123abc1", "apelido": "PL 1893/2026",
            "tipo": "relacionado", "texto": texto,
            "link_oficial": "https://www.camara.leg.br/x",
            "fonte": {"orgao": "Câmara dos Deputados",
                      "proposicao": "PL 1893/2026",
                      "link": "https://www.camara.leg.br/x"},
        }
        with open(os.path.join(tmp, "alerta-rascunho.json"), "w",
                  encoding="utf-8") as f:
            json.dump(rasc, f, ensure_ascii=False)
        estado = {"fila_alertas": [{"id": "abc123abc123abc1"}],
                  "ultimo_alerta": ultimo_alerta}
        with open(os.path.join(tmp, "estado.json"), "w",
                  encoding="utf-8") as f:
            json.dump(estado, f, ensure_ascii=False)

    def _fake_graph(self, mensagem_devolvida, registro):
        """urlopen falso da Graph API: /me, POST /feed, GET no post."""
        class Resp:
            def __init__(self, payload):
                self.status = 200
                self._corpo = json.dumps(payload).encode("utf-8")

            def read(self):
                return self._corpo

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _fake(req, timeout=None):
            url = req.full_url
            metodo = req.get_method()
            registro.append((metodo, url))
            if "/me?" in url:
                return Resp({"id": "111", "name": "Página Teste"})
            if metodo == "POST" and url.endswith("/feed"):
                corpo = req.data.decode("utf-8")
                registro.append(("POST-corpo", corpo))
                return Resp({"id": "111_999"})
            if "111_999" in url:
                return Resp({"id": "111_999",
                             "message": mensagem_devolvida,
                             "permalink_url": "https://fb.test/111_999"})
            raise AssertionError("URL inesperada: " + url)

        return _fake

    def test_o_texto_com_cr_verifica_ok(self):
        """(o) Texto com \r\n (vindo da API da Câmara): o Facebook devolve
        sem \r; com a normalização, a verificação casa, postado=True e a
        fila esvazia. Regressão do loop de repostagem de 16/12/2026."""
        with tempfile.TemporaryDirectory() as tmp:
            texto = "Linha um.\r\nLinha dois com • item.\rFim."
            self._preparar_publicacao(tmp, texto)
            registro = []
            fake = self._fake_graph(
                "Linha um.\nLinha dois com • item.\nFim.", registro)
            real = urllib.request.urlopen
            urllib.request.urlopen = fake
            os.environ["FACEBOOK_PAGE_TOKEN"] = "token-de-teste"
            try:
                codigo = publicar.main(["--resultados", tmp])
            finally:
                urllib.request.urlopen = real
                os.environ.pop("FACEBOOK_PAGE_TOKEN", None)
            self.assertEqual(codigo, 0)
            pub = json.load(open(os.path.join(tmp, "publicacao.json"),
                                 encoding="utf-8"))
            self.assertTrue(pub["postado"])
            self.assertIsNone(pub["erro"])
            self.assertEqual(pub["post_id"], "111_999")
            # O POST já nasce normalizado (sem \r no corpo enviado).
            corpos = [c for m, c in registro if m == "POST-corpo"]
            self.assertEqual(len(corpos), 1)
            self.assertNotIn("%0D", corpos[0])
            estado = json.load(open(os.path.join(tmp, "estado.json"),
                                    encoding="utf-8"))
            self.assertEqual(estado["fila_alertas"], [])
            self.assertEqual(estado["ultimo_alerta"]["post_id"], "111_999")

    def test_p_verificacao_divergente_com_post_nao_reposta(self):
        """(p) POST retornou post_id mas o GET devolve texto divergente:
        o alerta é marcado como publicado (com aviso), sai da fila e o
        código é 0 — nunca volta para repostagem."""
        with tempfile.TemporaryDirectory() as tmp:
            self._preparar_publicacao(tmp, "Texto esperado do alerta.")
            registro = []
            fake = self._fake_graph("Texto totalmente diferente.", registro)
            real = urllib.request.urlopen
            urllib.request.urlopen = fake
            os.environ["FACEBOOK_PAGE_TOKEN"] = "token-de-teste"
            try:
                codigo = publicar.main(["--resultados", tmp])
            finally:
                urllib.request.urlopen = real
                os.environ.pop("FACEBOOK_PAGE_TOKEN", None)
            self.assertEqual(codigo, 0)
            pub = json.load(open(os.path.join(tmp, "publicacao.json"),
                                 encoding="utf-8"))
            self.assertTrue(pub["postado"])
            self.assertIn("não repostar", pub["aviso"])
            posts = [1 for m, u in registro
                     if m == "POST" and u.endswith("/feed")]
            self.assertEqual(len(posts), 1)
            estado = json.load(open(os.path.join(tmp, "estado.json"),
                                    encoding="utf-8"))
            self.assertEqual(estado["fila_alertas"], [])

    def test_r_limpeza_apaga_duplicados_listados(self):
        """(r) Com resultados/limpeza-duplicados.json presente, publicar
        apaga cada id via DELETE (token da Página), grava o resultado e
        remove o arquivo de pedido — mesmo sem alerta na fila."""
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "alerta-rascunho.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"ha_alerta": False}, f)
            with open(os.path.join(tmp, "limpeza-duplicados.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"post_ids": ["111_1", "111_2"]}, f)

            class Resp:
                def __init__(self, payload):
                    self.status = 200
                    self._corpo = json.dumps(payload).encode("utf-8")

                def read(self):
                    return self._corpo

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            deletes = []

            def _fake(req, timeout=None):
                if "/me?" in req.full_url:
                    return Resp({"id": "111", "name": "Página Teste"})
                if req.get_method() == "DELETE":
                    deletes.append(req.full_url)
                    return Resp({"success": True})
                raise AssertionError("chamada inesperada: " + req.full_url)

            real = urllib.request.urlopen
            urllib.request.urlopen = _fake
            os.environ["FACEBOOK_PAGE_TOKEN"] = "token-de-teste"
            try:
                codigo = publicar.main(["--resultados", tmp])
            finally:
                urllib.request.urlopen = real
                os.environ.pop("FACEBOOK_PAGE_TOKEN", None)
            self.assertEqual(codigo, 0)
            self.assertEqual(len(deletes), 2)
            self.assertFalse(os.path.exists(
                os.path.join(tmp, "limpeza-duplicados.json")))
            res = json.load(open(os.path.join(
                tmp, "limpeza-resultado.json"), encoding="utf-8"))
            self.assertTrue(all(r["apagado"] for r in res["resultados"]))

    def test_q_alerta_ja_publicado_nao_faz_post(self):
        """(q) Alerta já consta como ultimo_alerta com post_id: publicar
        remove da fila sem chamar o POST (idempotência pré-POST)."""
        with tempfile.TemporaryDirectory() as tmp:
            ultimo = {"alerta_id": "abc123abc123abc1",
                      "post_id": "111_555",
                      "permalink_url": "https://fb.test/111_555"}
            self._preparar_publicacao(tmp, "Texto qualquer.",
                                      ultimo_alerta=ultimo)
            registro = []
            fake = self._fake_graph("tanto faz", registro)
            real = urllib.request.urlopen
            urllib.request.urlopen = fake
            os.environ["FACEBOOK_PAGE_TOKEN"] = "token-de-teste"
            try:
                codigo = publicar.main(["--resultados", tmp])
            finally:
                urllib.request.urlopen = real
                os.environ.pop("FACEBOOK_PAGE_TOKEN", None)
            self.assertEqual(codigo, 0)
            self.assertEqual(registro, [])  # nenhuma chamada HTTP
            pub = json.load(open(os.path.join(tmp, "publicacao.json"),
                                 encoding="utf-8"))
            self.assertTrue(pub["postado"])
            self.assertEqual(pub["post_id"], "111_555")
            estado = json.load(open(os.path.join(tmp, "estado.json"),
                                    encoding="utf-8"))
            self.assertEqual(estado["fila_alertas"], [])


class TestDou(unittest.TestCase):
    """Fonte DOU (sanção/publicação) — desenho DESENHO-INLABS-DOU.md."""

    # 15:00 UTC = 12:00 em Brasília (a partir do meio-dia a fonte roda).
    AGORA_20 = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
    AGORA_21 = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
    AGORA_22 = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)

    def _rodar_dou(self, paginas, tmp, agora, handler=None):
        rotas = montar_rotas(
            tram_pec=_tramitacoes(
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
            rel_pec=_relacionadas())
        rotas.append(ROTA_DOU_INICIO)
        client = FakeClientDou(rotas, handler or _handler_dou(paginas))
        resumo = motor.executar(client, tmp, agora=agora, dry_run=True)
        estado = json.load(open(os.path.join(tmp, "estado.json"),
                                encoding="utf-8"))
        rascunho = json.load(open(os.path.join(tmp, "alerta-rascunho.json"),
                                  encoding="utf-8"))
        return resumo, estado, rascunho, client

    def test_s1_baseline_da_fonte_nao_alerta(self):
        """(s1) Estreia da fonte DOU com a sanção já no DOU do dia:
        registra a sanção no estado, mas NÃO gera alerta (baseline)."""
        paginas = {(TERMO_1893, "20/12/2026"): _dou_pagina(
            [(3, "20/12/2026", TRECHO_SANCAO_1893)])}
        with tempfile.TemporaryDirectory() as tmp:
            resumo, estado, rasc, _ = self._rodar_dou(
                paginas, tmp, self.AGORA_20)
            self.assertTrue(resumo["dou"]["ativo"])
            self.assertFalse(resumo["dou"]["falhou"])
            info = resumo["dou"]["proposicoes"]["PL 1893/2026"]
            self.assertTrue(info["baseline"])
            self.assertTrue(info["sancao_detectada"])
            self.assertFalse(rasc["ha_alerta"])
            self.assertEqual(estado["fila_alertas"], [])
            dou = estado["proposicoes"]["PL 1893/2026"]["dou"]
            self.assertEqual(dou["ultima_data_conferida"], "2026-12-20")
            self.assertEqual(dou["sancao"]["rotulo"], "Lei nº 15.300")
            self.assertEqual(dou["lei_numero"], "15.300")

    def test_s2_sancao_gera_um_alerta_e_nao_republica(self):
        """(s2) Sanção publicada no dia seguinte à baseline: exatamente
        1 alerta sancao_publicada, com o link público do ato e a fonte
        do DOU registrada. Reexecução no mesmo dia nem reconsulta;
        no dia seguinte, a mesma sanção não gera 2º alerta."""
        link_ato = ("https://pesquisa.in.gov.br/imprensa/jsp/visualiza/"
                    "index.jsp?jornal=515&pagina=3&data=21/12/2026")
        with tempfile.TemporaryDirectory() as tmp:
            # Dia 20: baseline da fonte, DOU sem nada.
            self._rodar_dou({}, tmp, self.AGORA_20)
            # Dia 21: a sanção saiu no DOU.
            paginas = {(TERMO_1893, "21/12/2026"): _dou_pagina(
                [(3, "21/12/2026", TRECHO_SANCAO_1893)])}
            resumo, estado, rasc, _ = self._rodar_dou(
                paginas, tmp, self.AGORA_21)
            self.assertTrue(resumo["mudanca_detectada"])
            self.assertEqual(len(estado["fila_alertas"]), 1)
            alerta = estado["fila_alertas"][0]
            self.assertEqual(alerta["tipo"], "sancao_publicada")
            self.assertEqual(alerta["apelido"], "PL 1893/2026")
            self.assertEqual(alerta["link_oficial"], link_ato)
            self.assertTrue(rasc["ha_alerta"])
            self.assertTrue(rasc["publicaria"])
            self.assertIn("Lei nº 15.300", rasc["texto"])
            self.assertIn("Diário Oficial da União de 21/12/2026",
                          rasc["texto"])
            self.assertIn(f"Fonte oficial: Diário Oficial da União — "
                          f"{link_ato}", rasc["texto"])
            self.assertEqual(alerta["fonte"]["orgao"],
                             "Diário Oficial da União")
            self.assertTrue(alerta["fonte"]["dominio_oficial"])
            self.assertLessEqual(len(rasc["texto"]), 1200)
            # Reexecução no mesmo dia: a fonte nem reconsulta.
            _, estado3, _, client3 = self._rodar_dou(
                paginas, tmp, self.AGORA_21)
            self.assertEqual(client3.posts, [])
            self.assertEqual(len(estado3["fila_alertas"]), 1)
            # Dia 22: a mesma sanção aparece de novo na busca — o
            # registro existente impede o 2º alerta.
            paginas22 = {(TERMO_1893, "22/12/2026"): _dou_pagina(
                [(3, "22/12/2026", TRECHO_SANCAO_1893)])}
            _, estado4, _, _ = self._rodar_dou(
                paginas22, tmp, self.AGORA_22)
            self.assertEqual(len(estado4["fila_alertas"]), 1)
            self.assertEqual(estado4["fila_alertas"][0]["id"],
                             alerta["id"])

    def test_s3_busca_sem_resultado_nao_muda_estado(self):
        """(s3) Busca respondida com 0 itens: a data é marcada como
        conferida, sem alerta, sem erro e sem sanção inventada."""
        with tempfile.TemporaryDirectory() as tmp:
            resumo, estado, rasc, _ = self._rodar_dou(
                {}, tmp, self.AGORA_20)
            info = resumo["dou"]["proposicoes"]["PL 1893/2026"]
            self.assertTrue(info["verificado"])
            self.assertIsNone(info["erro"])
            self.assertFalse(info["sancao_detectada"])
            self.assertFalse(resumo["dou"]["falhou"])
            dou = estado["proposicoes"]["PL 1893/2026"]["dou"]
            self.assertEqual(dou["ultima_data_conferida"], "2026-12-20")
            self.assertNotIn("sancao", dou)
            self.assertFalse(rasc["ha_alerta"])
            self.assertIn("hash", estado["proposicoes"]["PL 1893/2026"])

    def test_s4_waf_preserva_estado_e_marca_incompleto(self):
        """(s4) O portal rejeita a busca (página 'Request Rejected' do
        WAF): a fonte é marcada como falha, a data NÃO é marcada como
        conferida, o estado da tramitação fica intacto e nada é
        postado nem afirmado sobre sanção."""
        waf = (200, "text/html",
               b"<html><head><title>Request Rejected</title></head>"
               b"<body>The requested URL was rejected.</body></html>")

        def handler_waf(url, campos):
            return waf

        with tempfile.TemporaryDirectory() as tmp:
            resumo, estado, rasc, _ = self._rodar_dou(
                {}, tmp, self.AGORA_20, handler=handler_waf)
            self.assertTrue(resumo["dou"]["ativo"])
            self.assertTrue(resumo["dou"]["falhou"])
            info = resumo["dou"]["proposicoes"]["PL 1893/2026"]
            self.assertIsNotNone(info["erro"])
            self.assertIn("DOU", resumo["aviso"])
            self.assertTrue(any("DOU" in e for e in resumo["erros"]))
            self.assertFalse(rasc["ha_alerta"])
            self.assertEqual(estado["fila_alertas"], [])
            dou = estado["proposicoes"]["PL 1893/2026"].get("dou") or {}
            self.assertNotIn("ultima_data_conferida", dou)
            self.assertNotIn("sancao", dou)
            # A tramitação fez a baseline normalmente (hash presente):
            # a falha do DOU não apaga nem contamina as outras fontes.
            self.assertIn("hash", estado["proposicoes"]["PL 1893/2026"])

    def test_s5_antes_do_meio_dia_nao_consulta(self):
        """(s5) Antes do meio-dia de Brasília a edição do dia ainda
        não é conferida: a fonte fica inativa e nenhum POST sai."""
        cedo = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            resumo, estado, _, client = self._rodar_dou(
                {}, tmp, cedo)
            self.assertFalse(resumo["dou"]["ativo"])
            self.assertEqual(client.posts, [])
            self.assertNotIn("dou",
                             estado["proposicoes"]["PL 1893/2026"])

    def test_s6_extrator_e_parser_dou(self):
        """Unidades: o parser extrai link/página/data do resultado e o
        extrator só confirma sanção com o marcador + a proposição."""
        itens, total = motor.analisar_resultados_dou(
            _dou_pagina([(3, "21/12/2026", TRECHO_SANCAO_1893)])
            .decode("iso-8859-1"),
            "https://pesquisa.in.gov.br/imprensa/core/consulta.action")
        self.assertEqual(total, 1)
        self.assertEqual(len(itens), 1)
        self.assertEqual(itens[0]["pagina"], "3")
        self.assertEqual(itens[0]["data"], "21/12/2026")
        self.assertTrue(itens[0]["link"].startswith(
            "https://pesquisa.in.gov.br/imprensa/jsp/visualiza/"))
        prop = {"siglaTipo": "PL", "numero": 1893, "ano": 2026}
        sancao = motor.extrair_sancao_dou(itens[0]["trecho"], prop)
        self.assertEqual(sancao["rotulo"], "Lei nº 15.300")
        # Sem marcador de sanção, não confirma.
        self.assertIsNone(motor.extrair_sancao_dou(
            "Projeto de Lei nº 1.893, de 2026 segue em tramitação.",
            prop))
        # Sanção de OUTRA proposição não confirma.
        self.assertIsNone(motor.extrair_sancao_dou(
            "O Projeto de Lei nº 2.000, de 2026, sancionado, se "
            "transforma na Lei nº 15.301, de 2026.", prop))

    # --- Plano B: varredura da edição pelo visualiza (desenho §8) ---

    def _rodar_dou_varredura(self, paginas_por_data, tmp, agora,
                             total_paginas=3, falhas_pagina=()):
        """Busca SEMPRE bloqueada pelo WAF; a conferência depende da
        varredura. paginas_por_data: {(data_br, numero): texto} —
        página fora do dict sai com texto genérico sem alvos.
        falhas_pagina: {(data_br, numero)} que respondem HTTP 500."""
        rotas = montar_rotas(
            tram_pec=_tramitacoes(
                ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
            rel_pec=_relacionadas())
        rotas.append(ROTA_DOU_INICIO)
        datas = {data for data, _n in paginas_por_data}
        datas |= {data for data, _n in falhas_pagina}
        datas.add((agora - timedelta(hours=3)).strftime("%d/%m/%Y"))
        for data_br in sorted(datas):
            indice = (
                "<html><head><title>Página 1 do Diário Oficial da "
                "União - Seção 1</title></head><frameset>"
                f'<frame src="../visualiza/navegaJornalSumario.jsp'
                f'?jornal=515&pagina=1&data={data_br}'
                f'&totalArquivos={total_paginas}">'
                "</frameset></html>").encode("iso-8859-1")
            rotas.append((
                f"https://pesquisa.in.gov.br/imprensa/jsp/visualiza/"
                f"index.jsp?jornal=515&pagina=1&data={data_br}",
                (200, "text/html", indice)))
            for numero in range(1, total_paginas + 1):
                url_pdf = (
                    f"https://pesquisa.in.gov.br/imprensa/servlet/"
                    f"INPDFViewer?jornal=515&pagina={numero}"
                    f"&data={data_br}&captchafield=firstAccess"
                    f"&totalArquivos={total_paginas}")
                if (data_br, numero) in falhas_pagina:
                    rotas.append((url_pdf, (500, "text/html", b"erro")))
                    continue
                texto = paginas_por_data.get(
                    (data_br, numero),
                    "Atos do Poder Executivo. Portaria de pessoal. "
                    "Nomeações e exonerações de servidores.")
                rotas.append((url_pdf, (200, "application/pdf",
                                        _pdf_pagina(texto))))

        def handler_waf(url, campos):
            return (200, "text/html",
                    b"<html><head><title>Request Rejected</title>"
                    b"</head><body>The requested URL was rejected."
                    b"</body></html>")

        client = FakeClientDou(rotas, handler_waf)
        resumo = motor.executar(client, tmp, agora=agora, dry_run=True)
        estado = json.load(open(os.path.join(tmp, "estado.json"),
                                encoding="utf-8"))
        rascunho = json.load(open(os.path.join(tmp, "alerta-rascunho.json"),
                                  encoding="utf-8"))
        return resumo, estado, rascunho, client

    def test_s7_waf_varredura_acha_sancao_e_alerta(self):
        """(s7) Busca bloqueada pelo WAF, mas a varredura da edição
        pelo visualiza lê as páginas e acha a sanção: o dia é
        conferido, o alerta sai com o link público do ato na página
        certa e a fonte registrada como varredura. No dia seguinte a
        mesma sanção, de novo via varredura, NÃO republica."""
        with tempfile.TemporaryDirectory() as tmp:
            # Dia 20: baseline — busca no WAF, varredura sem alvo.
            resumo, estado, rasc, _ = self._rodar_dou_varredura(
                {}, tmp, self.AGORA_20)
            self.assertFalse(resumo["dou"]["falhou"])
            info = resumo["dou"]["proposicoes"]["PL 1893/2026"]
            self.assertTrue(info["verificado"])
            self.assertTrue(info["baseline"])
            vias = [b for b in info["buscas"]
                    if b.get("via") == "varredura_visualiza"]
            self.assertEqual(len(vias), 1)
            self.assertEqual(vias[0]["paginas"], 3)
            self.assertEqual(vias[0]["paginas_lidas"], 3)
            self.assertFalse(rasc["ha_alerta"])
            # Dia 21: a sanção está na página 3 da edição.
            paginas = {("21/12/2026", 3): TRECHO_SANCAO_1893}
            resumo, estado, rasc, _ = self._rodar_dou_varredura(
                paginas, tmp, self.AGORA_21)
            self.assertTrue(resumo["mudanca_detectada"])
            self.assertEqual(len(estado["fila_alertas"]), 1)
            alerta = estado["fila_alertas"][0]
            link_ato = ("https://pesquisa.in.gov.br/imprensa/jsp/"
                        "visualiza/index.jsp?jornal=515&pagina=3"
                        "&data=21/12/2026")
            self.assertEqual(alerta["tipo"], "sancao_publicada")
            self.assertEqual(alerta["link_oficial"], link_ato)
            self.assertEqual(alerta["fonte"]["origem"],
                             "varredura_dou_visualiza_in_gov_br")
            self.assertTrue(alerta["fonte"]["dominio_oficial"])
            self.assertIn("Lei nº 15.300", rasc["texto"])
            dou = estado["proposicoes"]["PL 1893/2026"]["dou"]
            self.assertEqual(dou["ultima_data_conferida"], "2026-12-21")
            self.assertEqual(dou["sancao"]["rotulo"], "Lei nº 15.300")
            self.assertEqual(dou["sancao"]["pagina"], "3")
            # Dia 22: a mesma sanção na edição do dia 22 — sem 2º alerta.
            paginas22 = {("22/12/2026", 3): TRECHO_SANCAO_1893}
            _, estado22, _, _ = self._rodar_dou_varredura(
                paginas22, tmp, self.AGORA_22)
            self.assertEqual(len(estado22["fila_alertas"]), 1)
            self.assertEqual(estado22["fila_alertas"][0]["id"],
                             alerta["id"])

    def test_s8_waf_varredura_sem_alvo_confere_o_dia(self):
        """(s8) Busca no WAF e varredura completa sem nenhum alvo: o
        dia é marcado como conferido, sem erro, sem alerta e sem
        sanção inventada."""
        with tempfile.TemporaryDirectory() as tmp:
            resumo, estado, rasc, _ = self._rodar_dou_varredura(
                {}, tmp, self.AGORA_20)
            info = resumo["dou"]["proposicoes"]["PL 1893/2026"]
            self.assertTrue(info["verificado"])
            self.assertIsNone(info["erro"])
            self.assertFalse(info["sancao_detectada"])
            self.assertFalse(resumo["dou"]["falhou"])
            dou = estado["proposicoes"]["PL 1893/2026"]["dou"]
            self.assertEqual(dou["ultima_data_conferida"], "2026-12-20")
            self.assertNotIn("sancao", dou)
            self.assertFalse(rasc["ha_alerta"])

    def test_s9_varredura_incompleta_preserva_estado(self):
        """(s9) Busca no WAF e UMA página da edição não responde: a
        varredura é incompleta, o dia NÃO é marcado como conferido, o
        erro nomeia a falha e nada é afirmado nem postado."""
        with tempfile.TemporaryDirectory() as tmp:
            resumo, estado, rasc, _ = self._rodar_dou_varredura(
                {}, tmp, self.AGORA_20,
                falhas_pagina={("20/12/2026", 2)})
            self.assertTrue(resumo["dou"]["falhou"])
            info = resumo["dou"]["proposicoes"]["PL 1893/2026"]
            self.assertIsNotNone(info["erro"])
            self.assertIn("incompleta", info["erro"])
            self.assertFalse(info["verificado"])
            self.assertFalse(rasc["ha_alerta"])
            self.assertEqual(estado["fila_alertas"], [])
            dou = estado["proposicoes"]["PL 1893/2026"].get("dou") or {}
            self.assertNotIn("ultima_data_conferida", dou)
            self.assertNotIn("sancao", dou)

    def test_s10_varredura_edicao_inexistente(self):
        """(s10) Fim de semana: o portal responde que não há arquivo
        para a data (sem Seção 1). É resposta válida: a varredura
        devolve ok com total_paginas=0 e edicao_inexistente=True."""
        indice = (
            "<html><head><title>Página Inexistente - Imprensa "
            "Nacional</title></head><body>Os seguintes problemas "
            "foram encontrados: - Não foi encontrado nenhuma arquivo "
            "para os parâmetros informados.</body></html>"
        ).encode("iso-8859-1")
        rotas = [(
            "https://pesquisa.in.gov.br/imprensa/jsp/visualiza/"
            "index.jsp?jornal=515&pagina=1&data=19/12/2026",
            (200, "text/html", indice))]
        client = FakeClientDou(rotas, _handler_dou({}))
        ok, info, paginas = motor.dou_varrer_edicao(
            client, "19/12/2026")
        self.assertTrue(ok)
        self.assertTrue(info["edicao_inexistente"])
        self.assertEqual(info["total_paginas"], 0)
        self.assertEqual(paginas, [])

    def test_s11_extrator_pdf_e_achados_varredura(self):
        """(s11) Unidades do Plano B: o extrator stdlib lê o texto de
        um PDF de página (e devolve '' para o que não é PDF); os
        achados da varredura confirmam a sanção DESTA proposição e
        ignoram a de outra."""
        texto = motor.extrair_texto_pdf(_pdf_pagina(
            "LEI Nº 15.300, DE 21 DE DEZEMBRO DE 2026 Institui o "
            "programa de teste."))
        self.assertIn("LEI Nº 15.300, DE 21 DE DEZEMBRO DE 2026",
                      texto)
        self.assertIn("Institui o programa de teste.", texto)
        self.assertEqual(motor.extrair_texto_pdf(b"nao e um pdf"), "")
        self.assertEqual(motor.extrair_texto_pdf(b""), "")
        prop = {"siglaTipo": "PL", "numero": 1893, "ano": 2026,
                "apelido": "PL 1893/2026"}
        paginas = [(1, "Atos diversos sem relação com o alvo."),
                   (3, TRECHO_SANCAO_1893)]
        achados = motor.dou_achados_varredura(
            paginas, prop, None, "21/12/2026")
        self.assertEqual(len(achados), 1)
        self.assertEqual(achados[0]["rotulo"], "Lei nº 15.300")
        self.assertEqual(achados[0]["pagina"], "3")
        self.assertEqual(achados[0]["via"], "varredura_visualiza")
        self.assertIn("pagina=3&data=21/12/2026", achados[0]["link"])
        # Sanção de outra proposição na página não vira achado.
        paginas_outra = [(2, "O Projeto de Lei nº 2.000, de 2026, "
                             "sancionado, se transforma na Lei "
                             "nº 15.301, de 2026.")]
        self.assertEqual(motor.dou_achados_varredura(
            paginas_outra, prop, None, "21/12/2026"), [])


def _pdf_literal(texto):
    """Texto -> string literal de PDF (escapes octais p/ não-ASCII)."""
    partes = []
    for ch in texto:
        if ch in "()\\" or ord(ch) < 32:
            partes.append(f"\\{ord(ch):03o}")
        elif ord(ch) < 127:
            partes.append(ch)
        else:
            partes.append(f"\\{ch.encode('cp1252')[0]:03o}")
    return "".join(partes)


def _pdf_pagina(texto):
    """PDF mínimo de UMA página com o texto dado (fixture do Plano B):
    fonte simples WinAnsi, stream sem compressão — o mesmo formato
    essencial que o extrator lê nos PDFs reais do INPDFViewer."""
    linhas = []
    atual = ""
    for palavra in texto.split(" "):
        if len(atual) + len(palavra) + 1 > 88 and atual:
            linhas.append(atual)
            atual = palavra
        else:
            atual = f"{atual} {palavra}".strip()
    if atual:
        linhas.append(atual)
    comandos = ["BT /F1 12 Tf"]
    for i, linha in enumerate(linhas):
        if i:
            comandos.append("0 -16 Td")
        comandos.append(f"({_pdf_literal(linha)}) Tj")
    comandos.append("ET")
    stream = "\n".join(comandos).encode("ascii")
    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding /WinAnsiEncoding >>",
    ]
    saida = bytearray(b"%PDF-1.4\n")
    for i, obj in enumerate(objetos, start=1):
        saida += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    saida += b"trailer << >>\n%%EOF\n"
    return bytes(saida)


if __name__ == "__main__":
    unittest.main()
