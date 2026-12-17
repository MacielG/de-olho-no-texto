#!/usr/bin/env python3
"""De Olho no Texto — publicar.py.

Publica o primeiro alerta da fila (resultados/alerta-rascunho.json) na
Página do Facebook via Graph API. Só roda quando o workflow decide que é
hora de postar (dry_run=false). Sozinho, não faz nada perigoso:

- sem alerta na fila -> sai sem postar;
- alerta sem link oficial (publicaria=false) -> sai sem postar;
- sem token FACEBOOK_PAGE_TOKEN -> sai sem postar;
- token inválido / erro da API -> registra o erro e sai sem postar.

Quando posta com sucesso, verifica o post com um GET, remove o alerta da
fila em estado.json e registra o resultado em resultados/publicacao.json
(e no resumo da corrida, resultados/ultima-corrida.json).

Duas proteções (correção de 16/12/2026, loop de repostagem do PL 1893):
- Normalização de quebras de linha: o texto da API da Câmara pode trazer
  CRLF (\r\n); o Facebook descarta o \r ao publicar. O texto é normalizado
  (CRLF/CR -> LF) ANTES do POST e a verificação compara os dois lados
  normalizados — sem isso, a conferência byte a byte nunca casa.
- Idempotência: se o POST retornou um post_id, o alerta é considerado
  publicado e sai da fila MESMO se a verificação divergir (a divergência
  vira aviso no resultado, nunca motivo para repostar). E se o alerta já
  consta como ultimo_alerta com post_id, ele é removido da fila sem
  novo POST.

O token nunca é impresso no log: vai só no header Authorization, e o
GitHub mascara segredos nos logs.

Uso:
    FACEBOOK_PAGE_TOKEN=... python3 publicar.py [--resultados DIR]
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

GRAPH = "https://graph.facebook.com/v21.0"


def _chamar(token, metodo, url, dados=None):
    headers = {"Authorization": "Bearer " + token}
    if dados is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=dados, method=metodo,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        try:
            return err.code, err.read().decode("utf-8", "replace")
        except Exception:
            return err.code, ""
    except Exception as exc:
        return 0, str(exc)


def _processar_limpeza(dir_resultados):
    """Limpeza pontual de posts duplicados, quando pedida por arquivo.

    Se existir resultados/limpeza-duplicados.json com {"post_ids": [...]},
    apaga cada post via DELETE na Graph API (com o token da Página, que
    só existe neste ambiente de execução), grava o desfecho em
    resultados/limpeza-resultado.json e reescreve o arquivo de pedido só
    com os ids que falharem (ou o remove, se todos apagarem). Sem o
    arquivo, não faz nada. Nunca levanta exceção: limpeza não pode
    derrubar a publicação. Criado para apagar os 9 duplicados do loop
    de repostagem de 16/12/2026, mantendo o primeiro post do alerta.
    """
    caminho_pedido = os.path.join(dir_resultados, "limpeza-duplicados.json")
    pedido = _carregar_json(caminho_pedido)
    if not isinstance(pedido, dict) or not pedido.get("post_ids"):
        return
    token = os.environ.get("FACEBOOK_PAGE_TOKEN") or ""
    if not token:
        print("Limpeza: sem token — pedido mantido para a próxima corrida.")
        return
    try:
        status, corpo = _chamar(token, "GET", GRAPH + "/me?fields=id,name")
        if status != 200:
            print("Limpeza: GET /me falhou — pedido mantido.")
            return
        resultados = []
        restantes = []
        for post_id in pedido["post_ids"]:
            url = GRAPH + "/" + urllib.parse.quote(str(post_id), safe="")
            st, resp = _chamar(token, "DELETE", url)
            apagado = False
            if st == 200:
                try:
                    apagado = bool(json.loads(resp).get("success"))
                except Exception:
                    apagado = False
            resultados.append({"post_id": post_id, "http": st,
                               "apagado": apagado})
            if not apagado:
                restantes.append(post_id)
            print(f"Limpeza: DELETE {post_id} -> HTTP {st} "
                  f"apagado={apagado}")
        _salvar_json(os.path.join(dir_resultados, "limpeza-resultado.json"),
                     {"quando": datetime.now(timezone.utc).isoformat(),
                      "resultados": resultados})
        if restantes:
            _salvar_json(caminho_pedido, {"post_ids": restantes})
        else:
            os.remove(caminho_pedido)
    except Exception as exc:  # limpeza nunca derruba o publicar
        print("Limpeza: erro inesperado (ignorado):", exc)


def _normalizar_quebras(texto):
    """CRLF/CR -> LF. O Facebook normaliza a quebra de linha ao publicar
    (descarta o \\r); comparar sem normalizar gera divergência falsa."""
    return (texto or "").replace("\r\n", "\n").replace("\r", "\n")


def _carregar_json(caminho):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _salvar_json(caminho, dados):
    os.makedirs(os.path.dirname(caminho) or ".", exist_ok=True)
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)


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

    # Limpeza pontual de duplicados (se pedida por arquivo) roda antes de
    # tudo: independe de haver alerta na fila.
    _processar_limpeza(dir_resultados)

    agora = datetime.now(timezone.utc).isoformat()
    resultado = {
        "quando": agora,
        "postado": False,
        "alerta_id": None,
        "post_id": None,
        "permalink_url": None,
        "page_id": None,
        "page_name": None,
        "fonte": None,
        "http": {},
        "motivo": None,
        "erro": None,
        "aviso": None,
    }

    def registrar():
        _salvar_json(os.path.join(dir_resultados, "publicacao.json"),
                     resultado)
        resumo = _carregar_json(
            os.path.join(dir_resultados, "ultima-corrida.json"))
        if isinstance(resumo, dict):
            resumo["postagem"] = resultado
            _salvar_json(
                os.path.join(dir_resultados, "ultima-corrida.json"), resumo)

    rascunho = _carregar_json(
        os.path.join(dir_resultados, "alerta-rascunho.json"))
    if not rascunho or not rascunho.get("ha_alerta"):
        resultado["motivo"] = "nenhum alerta na fila"
        print("Nada a postar:", resultado["motivo"])
        registrar()
        return 0
    if not rascunho.get("publicaria"):
        resultado["motivo"] = ("alerta sem link oficial — fica como "
                               "rascunho")
        resultado["alerta_id"] = rascunho.get("alerta_id")
        resultado["fonte"] = rascunho.get("fonte")
        print("Nada a postar:", resultado["motivo"])
        registrar()
        return 0

    # Registro da fonte no resultado da publicação: o post só sai com
    # a fonte oficial registrada no pipeline (motor.py -> fonte).
    resultado["fonte"] = rascunho.get("fonte") or {
        "orgao": "Câmara dos Deputados",
        "proposicao": rascunho.get("apelido"),
        "link": rascunho.get("link_oficial"),
        "tipo_link": None,
        "dominio_oficial": None,
        "origem": "alerta-rascunho-sem-fonte",
        "verificado_em": agora,
    }

    token = os.environ.get("FACEBOOK_PAGE_TOKEN") or ""
    if not token:
        resultado["motivo"] = "segredo FACEBOOK_PAGE_TOKEN ausente"
        resultado["alerta_id"] = rascunho.get("alerta_id")
        print("Nada a postar:", resultado["motivo"])
        registrar()
        return 0

    resultado["alerta_id"] = rascunho.get("alerta_id")
    # Normaliza ANTES de qualquer uso: o POST já nasce com LF puro e a
    # verificação compara texto normalizado dos dois lados.
    texto = _normalizar_quebras(rascunho.get("texto") or "")

    # Guarda de idempotência (pré-POST): se este alerta já foi publicado
    # (ultimo_alerta com post_id), ele só está na fila por engano —
    # remover sem repostar.
    estado_pre = _carregar_json(os.path.join(dir_resultados, "estado.json"))
    if isinstance(estado_pre, dict):
        ultimo = estado_pre.get("ultimo_alerta") or {}
        if (ultimo.get("alerta_id") == rascunho.get("alerta_id")
                and ultimo.get("post_id")):
            fila = estado_pre.get("fila_alertas") or []
            estado_pre["fila_alertas"] = [
                a for a in fila
                if a.get("id") != rascunho.get("alerta_id")]
            _salvar_json(os.path.join(dir_resultados, "estado.json"),
                         estado_pre)
            resultado["postado"] = True
            resultado["post_id"] = ultimo.get("post_id")
            resultado["permalink_url"] = ultimo.get("permalink_url")
            resultado["motivo"] = ("alerta já publicado anteriormente — "
                                   "removido da fila sem repostar")
            print("Nada a postar:", resultado["motivo"])
            registrar()
            return 0

    # 1. Resolver a Página via GET /me (o id vem da API, não é fixado).
    status, corpo = _chamar(token, "GET", GRAPH + "/me?fields=id,name")
    resultado["http"]["me"] = status
    try:
        me = json.loads(corpo)
    except Exception:
        me = {}
    if status != 200 or not me.get("id"):
        resultado["erro"] = "GET /me falhou: " + corpo[:300]
        print("ERRO:", resultado["erro"])
        registrar()
        return 1
    page_id = me["id"]
    resultado["page_id"] = page_id
    resultado["page_name"] = me.get("name")
    print("Página resolvida:", page_id, "-", me.get("name"))

    # 2. Publicar o alerta.
    dados = urllib.parse.urlencode({"message": texto}).encode("utf-8")
    status, corpo = _chamar(token, "POST", GRAPH + "/" + page_id + "/feed",
                            dados=dados)
    resultado["http"]["publicar"] = status
    try:
        pub = json.loads(corpo)
    except Exception:
        pub = {}
    post_id = pub.get("id")
    if status != 200 or not post_id:
        resultado["erro"] = "POST /feed falhou: " + corpo[:300]
        print("ERRO:", resultado["erro"])
        registrar()
        return 1
    resultado["post_id"] = post_id
    print("Post publicado:", post_id)

    # 3. Verificar com um GET no post. A comparação é feita com os dois
    # lados normalizados (o Facebook devolve o texto sem \r).
    url = (GRAPH + "/" + urllib.parse.quote(post_id, safe="")
           + "?fields=id,message,created_time,permalink_url")
    status, corpo = _chamar(token, "GET", url)
    resultado["http"]["verificar"] = status
    try:
        ver = json.loads(corpo)
    except Exception:
        ver = {}
    if status == 200 and _normalizar_quebras(ver.get("message")) == texto:
        resultado["postado"] = True
        resultado["permalink_url"] = ver.get("permalink_url")
        print("Post verificado no ar:", ver.get("permalink_url"))
    else:
        # Guarda de idempotência (pós-POST): o POST retornou post_id, ou
        # seja, o post EXISTE. Marcar como publicado e tirar da fila —
        # devolver o alerta à fila foi o que gerou o loop de repostagem
        # de 16/12/2026 (10 posts idênticos). A divergência fica como
        # aviso, nunca como motivo para repostar.
        resultado["postado"] = True
        resultado["permalink_url"] = ver.get("permalink_url")
        resultado["aviso"] = (
            "verificação divergiu ou falhou, mas o POST retornou post_id "
            f"{post_id} — alerta marcado como publicado para não repostar. "
            "Detalhe: " + corpo[:300])
        print("AVISO:", resultado["aviso"])

    # 4. Tirar o alerta da fila (ele já foi publicado).
    estado = _carregar_json(os.path.join(dir_resultados, "estado.json"))
    if isinstance(estado, dict):
        fila = estado.get("fila_alertas") or []
        estado["fila_alertas"] = [a for a in fila
                                  if a.get("id") != rascunho.get("alerta_id")]
        estado["ultimo_alerta"] = {
            "alerta_id": rascunho.get("alerta_id"),
            "apelido": rascunho.get("apelido"),
            "tipo": rascunho.get("tipo"),
            "post_id": post_id,
            "permalink_url": resultado.get("permalink_url"),
            "quando": agora,
        }
        _salvar_json(os.path.join(dir_resultados, "estado.json"), estado)
    registrar()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
