#!/usr/bin/env python3
"""Sonda da API da Câmara — De Olho no Texto.

Motivo: na corrida real do motor de 11/12/2026 06:38 BRT, /tramitacoes,
/relacionadas e /votacoes retornaram HTTP 400 para a PEC 26 e o PL 6155,
e /eventos/{id}/pauta retornou 400 para os 6 eventos consultados —
enquanto /detalhe, /eventos e o Senado davam 200. A API é inalcançável
da VM da Muse (curl dá HTTP 000), então a sonda roda no GitHub Actions,
onde a API alcança, e imprime o corpo do erro da API, que diz o motivo
do 400 (a API valida os parâmetros e rejeita os que não reconhece).

O que ela testa, para a PEC 26 (id 2664325) e o PL 6155 (id resolvido
por busca):
- a URL exata que o motor monta hoje (sem ordenarPor);
- variantes sem parâmetros, só com itens/pagina, e com os ordenarPor
  antigos (dataHora) e alternativos (sequencia, dataHoraRegistro);
- a pauta dos 6 eventos da corrida real + dos eventos PLEN atuais,
  com variantes de parâmetros;
- a lista de /eventos, com descrição e tipo de cada evento PLEN
  (para saber se os 6 eram eventos sem pauta).

Uso:
    python3 sonda-api.py [--resultados DIR]

Saída: resultados/sonda-api.json (commitado pelo workflow sonda-api.yml)
+ resumo legível no log. Não posta nada no Facebook, não altera o
estado do motor e não usa nenhum token.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

CAMARA_API = "https://dadosabertos.camara.leg.br/api/v2"
USER_AGENT = "de-olho-no-texto/0.1 (+https://github.com/MacielG/de-olho-no-texto)"
EVENTOS_CORRIDA_REAL = [83197, 83239, 83241, 85471, 85719, 85725]


def chamar(url, headers_modo="motor"):
    """Devolve (status, corpo_texto). headers_modo 'motor' usa os mesmos
    headers do motor; 'nenhum' usa os padrões do urllib."""
    if headers_modo == "motor":
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    else:
        headers = {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        try:
            corpo = err.read().decode("utf-8", "replace")
        except Exception:
            corpo = ""
        return err.code, corpo
    except Exception as exc:
        return 0, str(exc)


def mensagem_erro(corpo):
    """Extrai a mensagem de erro do JSON da API, se houver."""
    try:
        dados = json.loads(corpo)
    except Exception:
        return None
    if not isinstance(dados, dict):
        return None
    for chave in ("mensagem", "titulo", "message", "error", "detail"):
        valor = dados.get(chave)
        if isinstance(valor, str) and valor.strip():
            return valor.strip()
    return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    dir_resultados = "resultados"
    i = 0
    while i < len(argv):
        if argv[i] == "--resultados" and i + 1 < len(argv):
            dir_resultados = argv[i + 1]
            i += 2
        else:
            print(f"argumento desconhecido: {argv[i]}", file=sys.stderr)
            return 2

    agora = datetime.now(timezone.utc)
    hoje = agora.date()
    chamadas = []

    def registrar(nome, url, headers_modo="motor"):
        status, corpo = chamar(url, headers_modo)
        item = {
            "nome": nome,
            "url": url,
            "headers": headers_modo,
            "status": status,
            "mensagem_erro": mensagem_erro(corpo),
            "corpo": corpo[:1000],
        }
        chamadas.append(item)
        print(f"[{status}] {nome}: {url}"
              + (f" — {item['mensagem_erro']}" if item["mensagem_erro"] else ""))
        return status, corpo

    # --- Controle: o detalhe funciona (era 200 na corrida real) ---
    registrar("controle_detalhe_pec26",
              f"{CAMARA_API}/proposicoes/2664325")

    # --- Resolver o id do PL 6155 pela busca (como o motor faz) ---
    status, corpo = registrar(
        "buscar_id_pl6155",
        f"{CAMARA_API}/proposicoes?siglaTipo=PL&numero=6155&ano=2026")
    id_pl = None
    try:
        dados = json.loads(corpo).get("dados") or []
        if dados:
            id_pl = dados[0].get("id")
    except Exception:
        pass
    print(f"PL 6155 resolvido: id={id_pl}")

    # --- Tramitações: URL do motor + variantes ---
    base_tram = f"{CAMARA_API}/proposicoes/2664325/tramitacoes"
    registrar("tramitacoes_motor", base_tram + "?itens=100&pagina=1")
    registrar("tramitacoes_sem_params", base_tram)
    registrar("tramitacoes_itens15", base_tram + "?itens=15&pagina=1")
    registrar("tramitacoes_ordem_desc", base_tram + "?ordem=DESC&itens=10&pagina=1")
    registrar("tramitacoes_antiga_dataHora",
              base_tram + "?ordem=DESC&ordenarPor=dataHora&itens=10&pagina=1")
    registrar("tramitacoes_ordenar_sequencia",
              base_tram + "?ordem=DESC&ordenarPor=sequencia&itens=10&pagina=1")
    registrar("tramitacoes_antiga_sem_accept",
              base_tram + "?ordem=DESC&ordenarPor=dataHora&itens=10&pagina=1",
              headers_modo="nenhum")

    # --- Relacionadas: URL do motor + variantes ---
    base_rel = f"{CAMARA_API}/proposicoes/2664325/relacionadas"
    registrar("relacionadas_motor", base_rel + "?itens=100&pagina=1")
    registrar("relacionadas_sem_params", base_rel)
    registrar("relacionadas_itens15", base_rel + "?itens=15&pagina=1")

    # --- Votações: URL do motor + variantes ---
    base_vot = f"{CAMARA_API}/proposicoes/2664325/votacoes"
    registrar("votacoes_motor", base_vot + "?itens=20&pagina=1")
    registrar("votacoes_sem_params", base_vot)
    registrar("votacoes_antiga_dataHora",
              base_vot + "?ordem=DESC&ordenarPor=dataHora&itens=5&pagina=1")
    registrar("votacoes_dataHoraRegistro",
              base_vot + "?ordem=DESC&ordenarPor=dataHoraRegistro&itens=5&pagina=1")
    registrar("votacoes_ordem_desc",
              base_vot + "?ordem=DESC&itens=5&pagina=1")

    # --- PL 6155: confirmar que não é específico da PEC 26 ---
    if id_pl:
        registrar("pl6155_tramitacoes_motor",
                  f"{CAMARA_API}/proposicoes/{id_pl}/tramitacoes?itens=100&pagina=1")
        registrar("pl6155_tramitacoes_antiga",
                  f"{CAMARA_API}/proposicoes/{id_pl}/tramitacoes"
                  "?ordem=DESC&ordenarPor=dataHora&itens=10&pagina=1")
        registrar("pl6155_relacionadas_motor",
                  f"{CAMARA_API}/proposicoes/{id_pl}/relacionadas?itens=100&pagina=1")

    # --- Eventos atuais: que tipo de evento PLEN existe agora ---
    data_inicio = hoje.isoformat()
    data_fim = (hoje + timedelta(days=7)).isoformat()
    status, corpo = registrar(
        "eventos_atuais",
        f"{CAMARA_API}/eventos?dataInicio={data_inicio}&dataFim={data_fim}"
        "&ordem=ASC&ordenarPor=dataHoraInicio&itens=100&pagina=1")
    eventos_plen = []
    try:
        for ev in (json.loads(corpo).get("dados") or []):
            siglas = [o.get("sigla") for o in (ev.get("orgaos") or [])
                      if isinstance(o, dict)]
            if "PLEN" in siglas:
                eventos_plen.append({
                    "id": ev.get("id"),
                    "descricao": ev.get("descricao"),
                    "codTipoEvento": ev.get("codTipoEvento"),
                    "dataHoraInicio": ev.get("dataHoraInicio"),
                    "situacao": ev.get("situacao"),
                })
    except Exception:
        pass
    print(f"Eventos PLEN atuais: {len(eventos_plen)}")

    # --- Pauta: os 6 eventos da corrida real + os PLEN atuais ---
    ids_pauta = list(dict.fromkeys(
        EVENTOS_CORRIDA_REAL + [e["id"] for e in eventos_plen
                                if e.get("id")]))
    for eid in ids_pauta:
        base = f"{CAMARA_API}/eventos/{eid}/pauta"
        registrar(f"pauta_{eid}_motor", base + "?itens=100&pagina=1")
        registrar(f"pauta_{eid}_sem_params", base)
        registrar(f"pauta_{eid}_itens15", base + "?itens=15&pagina=1")

    total = len(chamadas)
    ok200 = sum(1 for c in chamadas if c["status"] == 200)
    falhas400 = sum(1 for c in chamadas if c["status"] == 400)
    resultado = {
        "quando": agora.isoformat(),
        "pl6155_id": id_pl,
        "eventos_plen_atuais": eventos_plen,
        "resumo": {"total": total, "ok_200": ok200, "falhas_400": falhas400},
        "chamadas": chamadas,
    }
    os.makedirs(dir_resultados, exist_ok=True)
    caminho = os.path.join(dir_resultados, "sonda-api.json")
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(resultado, f, ensure_ascii=False, indent=2)
    print(f"\nSonda concluída: {ok200}/{total} com HTTP 200, "
          f"{falhas400} com HTTP 400. Resultado em {caminho}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
