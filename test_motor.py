#!/usr/bin/env python3
"""Testes locais do motor v0 — De Olho no Texto.

Rodam sem tocar na API real e sem postar nada no Facebook:
    python3 -m unittest test_motor -v

Cenários cobertos:
  (a) sem mudança -> nada acontece
  (b) nova tramitação -> alerta gerado
  (c) substitutivo em /relacionadas -> detectado
  (d) evento na pauta -> calendário atualizado
  (e) sem link oficial -> rascunho, sem postar
  (f) dry_run=true -> o POST do Facebook nunca é chamado
Extras: votação com placar, referência fantasma, bandeiras, link oficial.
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
                 detalhe_pl=None):
    """Monta as rotas de fixture. tram_pec/rel_pl etc. são listas já no
    formato de resposta da API (dict com 'dados')."""
    rotas = []
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes?siglaTipo=PEC&numero=26&ano=2026",
        (200, "application/json", _json_bytes({"dados": [{"id": 2664325}]}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes?siglaTipo=PL&numero=6155&ano=2026",
        (200, "application/json", _json_bytes({"dados": [{"id": 9999999}]}))))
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
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/9999999",
        (200, "application/json", _json_bytes(
            detalhe_pl or _detalhe(9999999, "Cria a Cide-Digital.", link=LINK_PL)))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/9999999/tramitacoes",
        (200, "application/json", _json_bytes(tram_pl))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/9999999/relacionadas",
        (200, "application/json", _json_bytes(rel_pl))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/proposicoes/9999999/votacoes",
        (200, "application/json", _json_bytes({"dados": []}))))
    rotas.append((
        "https://legis.senado.leg.br/dadosabertos/processo.json?sigla=PEC&numero=26&ano=2026",
        (200, "application/json", _json_bytes(senado or _senado()))))
    rotas.append((
        "https://legis.senado.leg.br/dadosabertos/processo.json?sigla=PL&numero=6155&ano=2026",
        (200, "application/json", _json_bytes(
            {"Processo": {"Materia": {"SituacaoAtual": {"DescricaoSituacao": "Em tramitação"}}}}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/eventos?",
        (200, "application/json", _json_bytes({"dados": list(eventos)}))))
    rotas.append((
        "https://dadosabertos.camara.leg.br/api/v2/eventos/",
        (200, "application/json", _json_bytes({"dados": list(pauta)}))))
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
            self.assertEqual(len(cal2["sem_data"]), 2)  # PEC 26 e PL 6155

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
            self.assertIn("O QUE MUDOU:", rasc["texto"])
            self.assertIn("QUEM GANHA E QUEM PERDE:", rasc["texto"])
            self.assertIn("O QUE FAZER AGORA:", rasc["texto"])
            self.assertIn("Fonte oficial:", rasc["texto"])
            self.assertIn("2º turno", rasc["texto"])
            self.assertIn(LINK_PEC, rasc["texto"])
            self.assertLessEqual(len(rasc["texto"]), 900)
            self.assertEqual(len(estado["fila_alertas"]), 1)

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
        """(d) Proposição na pauta do Plenário -> calendário + alerta."""
        with tempfile.TemporaryDirectory() as tmp:
            evento = {"id": 555, "dataHoraInicio": "2026-12-11T14:00",
                      "descricao": "Sessão Deliberativa Extraordinária",
                      "orgaos": [{"sigla": "PLEN"}]}
            pauta = [{"ordem": 1, "proposicao": {"id": 2664325}}]
            resumo, _, rasc, cal, _ = rodar(montar_rotas(
                tram_pec=_tramitacoes(
                    ("2026-12-10T23:00", "Aprovada em 1º turno.", "PLEN")),
                rel_pec=_relacionadas(),
                eventos=[evento], pauta=pauta), tmp)
            self.assertEqual(len(cal["com_data"]), 1)
            self.assertEqual(cal["com_data"][0]["apelido"], "PEC 26/2026")
            self.assertEqual(cal["com_data"][0]["data"], "2026-12-11")
            self.assertEqual(len(cal["sem_data"]), 1)  # só o PL 6155
            self.assertTrue(rasc["ha_alerta"])
            self.assertEqual(rasc["tipo"], "pauta")
            self.assertIn("pauta", rasc["texto"].lower())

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


if __name__ == "__main__":
    unittest.main()
