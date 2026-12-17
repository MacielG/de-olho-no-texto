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
Extras: votação com placar, referência fantasma, bandeiras, link oficial,
rodapé honesto (sem "assistida por IA" no v0 determinístico).
"""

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


if __name__ == "__main__":
    unittest.main()
