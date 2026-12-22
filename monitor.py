#!/usr/bin/env python3
"""Monitor de erro do Motor De Olho no Texto — determinístico, sem IA.

Item 3 da lista única de externalização (aprovada pelo Guilherme em
21/12/2026): substitui o job de agente `monitor-erro-motor-de-olho-no-texto`
(que lia os mesmos arquivos com um LLM a cada 6h) por esta checagem em
código, rodando no GitHub Actions do próprio repo (monitor.yml, a cada
6h). As condições de alerta são as MESMAS do job de agente, sem ampliar
nem encolher:

1. A corrida concluída mais recente do workflow "Motor De Olho no Texto"
   terminou com conclusion=failure;
2. publicacao.json registra falha de postagem (campo `erro` preenchido);
3. A API da Câmara/Senado falhou em 2 corridas seguidas
   (dados_incompletos=true com erros de Câmara/Senado na corrida atual
   E na anterior, lida do histórico git de resultados/ultima-corrida.json);
4. Nenhuma corrida do Motor nas últimas 6h em horário de vigília
   (08:00–02:00 BRT).

Fora dessas condições, silêncio — igual ao job de agente. Cada erro é
avisado UMA vez: as chaves de deduplicação vivem em
resultados/monitor-estado.json (`erros_avisados`), no mesmo formato de
chave que o job de agente usava no controle dele (o estado nasce semeado
com o registro do agente; os dois controles divergem daí em diante, e é
essa divergência zero que a semana de paralelo confere).

Alerta fora da conversa: POST no ntfy (tópico no secret NTFY_TOPIC do
repo). Sem o secret, o alerta fica registrado no estado
(`alertas_sem_canal`) e um ::warning:: aparece no log — nunca crash.
Ao fim de toda execução o workflow pinga o Farol (rotina
`monitor-erro-motor`) num step próprio com if: always().

MODO PARALELO: enquanto `modo_paralelo` for true no estado, os alertas
saem com o prefixo [paralelo] no título. Encerrar o paralelo = editar
esse campo no estado (arquivo comum, editável sem tocar no workflow) +
desligar o job de agente — decisão nomeada, fora desta peça.

Uso (no repo):  GH_TOKEN=... NTFY_TOPIC=... python3 monitor.py
Testes locais:  python3 test_monitor.py
"""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BRT = timezone(timedelta(hours=-3))
REPO = "MacielG/de-olho-no-texto"
NOME_WORKFLOW_MOTOR = "Motor De Olho no Texto"
ARQ_ESTADO = os.path.join("resultados", "monitor-estado.json")
ARQ_ATUAL = os.path.join("resultados", "ultima-corrida.json")
ARQ_PUBLICACAO = os.path.join("resultados", "publicacao.json")


def _parse_iso(texto):
    """ISO 8601 (com Z ou offset) -> datetime com fuso. None se inválido."""
    if not texto:
        return None
    try:
        return datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except ValueError:
        return None


def falha_api(resumo):
    """True se o resumo da corrida marca dados incompletos por falha da
    API da Câmara/Senado (é o sinal que o motor grava em `erros`)."""
    if not isinstance(resumo, dict):
        return False
    if not resumo.get("dados_incompletos"):
        return False
    for erro in resumo.get("erros") or []:
        t = str(erro).lower()
        if "câmara" in t or "camara" in t or "senado" in t:
            return True
    return False


def avaliar(corridas_motor, atual, anterior, publicacao, estado, agora_utc):
    """Função pura de decisão. Devolve (alertas, avisados_atualizado).

    corridas_motor: lista de runs do workflow Motor, MAIS NOVA primeiro
    (dicts com id, status, conclusion, created_at, html_url).
    atual/anterior: dict de resultados/ultima-corrida.json da corrida
    mais recente e da anterior (anterior pode ser None).
    publicacao: dict de resultados/publicacao.json.
    estado: dict do estado do monitor (usa `erros_avisados`).
    agora_utc: datetime com fuso.
    alertas: [{chave, titulo, texto}] só com os erros NOVOS.
    """
    avisados = set(estado.get("erros_avisados") or [])
    alertas = []

    def novo(chave, titulo, texto):
        if chave not in avisados:
            alertas.append({"chave": chave, "titulo": titulo,
                            "texto": texto})
            avisados.add(chave)

    # 1. Corrida concluída mais recente do Motor em failure.
    concluidas = [r for r in corridas_motor
                  if r.get("status") == "completed"]
    if concluidas:
        ult = concluidas[0]
        if ult.get("conclusion") == "failure":
            novo(
                f"failure-{ult.get('id')}",
                "Motor De Olho: corrida falhou",
                f"A corrida concluída mais recente do Motor terminou em "
                f"failure (run {ult.get('id')}, criada em "
                f"{ult.get('created_at')}). {ult.get('html_url') or ''}",
            )

    # 2. Falha de postagem registrada (campo `erro` de publicacao.json).
    #    postado=false com erro=null ("nenhum alerta na fila", "alerta sem
    #    link oficial") NÃO é falha — é o comportamento normal do motor.
    if isinstance(publicacao, dict) and publicacao.get("erro"):
        quando = publicacao.get("quando") or "sem-data"
        alerta_id = publicacao.get("alerta_id")
        if alerta_id:
            chave = f"publicacao-falha-{quando}-alerta-{alerta_id}"
        else:
            chave = f"publicacao-falha-{quando}"
        novo(
            chave,
            "Motor De Olho: postagem falhou",
            f"A publicação falhou em {quando}: "
            f"{str(publicacao['erro'])[:300]}",
        )

    # 3. Câmara/Senado falhando em 2 corridas seguidas.
    if falha_api(atual) and falha_api(anterior):
        quando = (atual or {}).get("quando") or "sem-data"
        erros = "; ".join(str(e) for e in (atual.get("erros") or [])[:3])
        novo(
            f"apis-dados-incompletos-repetido-{quando}",
            "Motor De Olho: Câmara/Senado falhando em 2 corridas seguidas",
            f"dados_incompletos=true com erros de API na corrida atual "
            f"({quando}) e na anterior. Erros atuais: {erros}",
        )

    # 4. Sem corrida do Motor há mais de 6h em horário de vigília.
    if corridas_motor:
        ultima = corridas_motor[0]
        criada = _parse_iso(ultima.get("created_at"))
        if criada is not None:
            idade_h = (agora_utc - criada).total_seconds() / 3600
            agora_brt = agora_utc.astimezone(BRT)
            em_vigilia = agora_brt.hour >= 8 or agora_brt.hour < 2
            if em_vigilia and idade_h > 6:
                chave = ("sem-corrida-6h-" +
                         agora_brt.strftime("%Y-%m-%d-%H-%M"))
                novo(
                    chave,
                    "Motor De Olho: nenhuma corrida há mais de 6h",
                    f"Última corrida do Motor: {ultima.get('created_at')} "
                    f"(há {idade_h:.1f}h), em horário de vigília "
                    f"(08:00–02:00 BRT). O agendamento pode ter parado.",
                )

    return alertas, avisados


# ---------------------------------------------------------------- IO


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


def buscar_corridas_motor(token):
    """Runs recentes do workflow Motor via API do GitHub (a mesma fonte
    que o job de agente consultava). Devolve (lista, erro_ou_None)."""
    url = (f"https://api.github.com/repos/{REPO}/actions/runs"
           f"?per_page=30")
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "monitor-de-olho-no-texto"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            dados = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        return [], f"falha ao listar runs: {exc}"
    corridas = [r for r in dados.get("workflow_runs") or []
                if r.get("name") == NOME_WORKFLOW_MOTOR]
    corridas.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return corridas, None


def ler_corrida_anterior():
    """A versão anterior de resultados/ultima-corrida.json, do histórico
    git (cada corrida do motor commita uma versão nova do arquivo)."""
    try:
        log = subprocess.run(
            ["git", "log", "-2", "--format=%H", "--", ARQ_ATUAL],
            capture_output=True, text=True, timeout=30)
        commits = [l for l in log.stdout.splitlines() if l.strip()]
        if len(commits) < 2:
            return None
        show = subprocess.run(
            ["git", "show", f"{commits[1]}:{ARQ_ATUAL}"],
            capture_output=True, text=True, timeout=30)
        return json.loads(show.stdout)
    except Exception:
        return None


def enviar_ntfy(topico, titulo, texto):
    """POST no ntfy. Devolve (ok, detalhe). Nunca levanta exceção."""
    url = f"https://ntfy.sh/{topico}"
    req = urllib.request.Request(
        url, data=texto.encode("utf-8"), method="POST",
        headers={"Title": titulo, "Tags": "warning"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200, f"http {resp.status}"
    except urllib.error.HTTPError as err:
        return False, f"http {err.code}"
    except Exception as exc:
        return False, str(exc)[:200]


def main():
    agora = _parse_iso(os.environ.get("MONITOR_AGORA_ISO")) \
        or datetime.now(timezone.utc)

    estado = _carregar_json(ARQ_ESTADO)
    if not isinstance(estado, dict):
        estado = {"erros_avisados": [], "modo_paralelo": True}
    estado.setdefault("erros_avisados", [])
    estado.setdefault("modo_paralelo", True)

    corridas, erro_leitura = buscar_corridas_motor(
        os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    atual = _carregar_json(ARQ_ATUAL)
    publicacao = _carregar_json(ARQ_PUBLICACAO)
    anterior = ler_corrida_anterior() if not erro_leitura else None

    if erro_leitura:
        # Sem a lista de runs não dá para julgar as condições 1 e 4, e
        # alertar no escuro seria ruído: registra e sai em silêncio
        # (o Farol acusa se o monitor inteiro parar de rodar).
        print(f"::warning::{erro_leitura}")
        estado["ultima_verificacao"] = agora.isoformat()
        estado["falha_leitura"] = erro_leitura
        _salvar_json(ARQ_ESTADO, estado)
        return 0
    estado.pop("falha_leitura", None)

    alertas, avisados = avaliar(corridas, atual, anterior, publicacao,
                                estado, agora)

    topico = os.environ.get("NTFY_TOPIC") or ""
    prefixo = "[paralelo] " if estado.get("modo_paralelo") else ""
    for alerta in alertas:
        registro = {"chave": alerta["chave"],
                    "quando": agora.isoformat()}
        if topico:
            ok, detalhe = enviar_ntfy(
                topico, prefixo + "De Olho no Texto — monitor",
                f"{alerta['titulo']}\n\n{alerta['texto']}")
            registro["canal"] = "ntfy"
            registro["entregue"] = ok
            registro["detalhe"] = detalhe
            print(f"ALERTA {alerta['chave']}: ntfy ok={ok} ({detalhe})")
        else:
            registro["canal"] = "nenhum (secret NTFY_TOPIC ausente)"
            registro["entregue"] = False
            print(f"::warning::ALERTA sem canal: {alerta['chave']} — "
                  f"{alerta['titulo']}")
        estado.setdefault("alertas_enviados", []).append(registro)

    estado["erros_avisados"] = sorted(avisados)
    estado["ultima_verificacao"] = agora.isoformat()
    if corridas:
        estado["ultima_corrida_vista"] = {
            "id": corridas[0].get("id"),
            "status": corridas[0].get("status"),
            "conclusion": corridas[0].get("conclusion"),
            "created_at": corridas[0].get("created_at"),
        }
    _salvar_json(ARQ_ESTADO, estado)
    print(f"Monitor: {len(alertas)} alerta(s) novo(s); "
          f"{len(corridas)} corrida(s) do Motor na janela lida.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
