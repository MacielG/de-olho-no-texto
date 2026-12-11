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
    texto = rascunho.get("texto") or ""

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

    # 3. Verificar com um GET no post.
    url = (GRAPH + "/" + urllib.parse.quote(post_id, safe="")
           + "?fields=id,message,created_time,permalink_url")
    status, corpo = _chamar(token, "GET", url)
    resultado["http"]["verificar"] = status
    try:
        ver = json.loads(corpo)
    except Exception:
        ver = {}
    if status == 200 and ver.get("message") == texto:
        resultado["postado"] = True
        resultado["permalink_url"] = ver.get("permalink_url")
        print("Post verificado no ar:", ver.get("permalink_url"))
    else:
        resultado["erro"] = ("GET no post falhou ou texto divergente: "
                             + corpo[:300])
        print("ERRO:", resultado["erro"])
        registrar()
        return 1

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
