#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
APIs Grátis — painel de controle (interface gráfica local).

Um programinha simples, em português, para configurar as APIs gratuitas
sem mexer em código: colar as chaves, ligar/desligar cada provedor,
mudar a ordem da fila, testar, ligar o motor (proxy LiteLLM) e abrir
o Claude Code ou o OpenCode já configurados.

- Só biblioteca padrão do Python (sem instalar nada).
- Escuta SOMENTE em 127.0.0.1:4001 (ninguém de fora acessa).
- As chaves ficam em ~/.config/apis-gratis/.env (permissão 600) e
  NUNCA são devolvidas para a página (só "chave salva ✓ …1234").
- As escolhas do painel ficam em ~/.config/apis-gratis/painel.json.
- Ao salvar, o arquivo ~/.config/apis-gratis/config.yaml é gerado
  automaticamente a partir das escolhas.
"""

import argparse
import json
import os
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = HOME / ".config" / "apis-gratis"
ENV_FILE = CONFIG_DIR / ".env"
CONFIG_YAML = CONFIG_DIR / "config.yaml"
STATE_FILE = CONFIG_DIR / "painel.json"
PID_FILE = CONFIG_DIR / "proxy.pid"
LOG_FILE = CONFIG_DIR / "proxy.log"
PROXY_PORT = 4000
PAINEL_PORT = 4001

# ---------------------------------------------------------------------------
# Provedores conhecidos
#   id          -> identificador interno
#   nome        -> nome amigável mostrado no painel
#   descricao   -> explicação curta, sem jargão
#   env         -> nome da variável da chave no .env
#   modelo      -> modelo padrão (editável no painel)
#   prefixo     -> prefixo que o LiteLLM usa antes do modelo
#   api_base    -> endereço da API (só quando o LiteLLM precisa saber)
#   teste_base  -> endereço compatível com OpenAI para o botão "Testar"
#   pegar_chave -> página para criar a chave grátis
#   teste_timeout (opcional) -> segundos que o botão "Testar" espera
#   fila_timeout  (opcional) -> segundos que a fila espera esse provedor
#                               antes de passar para o próximo
# ---------------------------------------------------------------------------
PROVEDORES = [
    {
        "id": "hms",
        "nome": "100milionseek (DeepSeek grátis)",
        "descricao": "Promete muitos tokens por dia. É um site de terceiro, "
                     "de dono desconhecido: use só para estudo e projeto pessoal.",
        "env": "HMS_API_KEY",
        "modelo": "deepseek-v4.1-flash-free",
        "prefixo": "openai/",
        "api_base": "https://100milionseek.top/v1",
        "teste_base": "https://100milionseek.top/v1",
        "pegar_chave": "https://100milionseek.top",
    },
    {
        "id": "kilo",
        "nome": "Kilo (modelos grátis)",
        "descricao": "Modelos gratuitos com limite de 200 pedidos por hora. "
                     "Atenção: os modelos grátis podem registrar e usar o "
                     "que você manda para melhorar o serviço — só para "
                     "estudo e projeto pessoal, nada de código sensível. "
                     "Pode demorar para responder: deixe mais para baixo "
                     "na fila.",
        "env": "KILO_API_KEY",
        "modelo": "kilo-auto/free",
        "prefixo": "openai/",
        "api_base": "https://ai-gateway.kilo.ai/api/v1",
        "teste_base": "https://ai-gateway.kilo.ai/api/v1",
        "pegar_chave": "https://app.kilo.ai",
        # O modelo grátis do Kilo às vezes demora muito para responder:
        # o teste espera até 2 min, mas na fila ele só segura 60s antes
        # de passar para o próximo provedor.
        "teste_timeout": 120,
        "fila_timeout": 60,
    },
    {
        "id": "openrouter",
        "nome": "OpenRouter (modelos grátis)",
        "descricao": "Uma chave só, vários modelos gratuitos. Limite diário "
                     "de pedidos; quando acabar, a fila passa para o próximo.",
        "env": "OPENROUTER_API_KEY",
        "modelo": "openrouter/free",
        "prefixo": "openrouter/",
        "api_base": None,
        "teste_base": "https://openrouter.ai/api/v1",
        "pegar_chave": "https://openrouter.ai/keys",
    },
    {
        "id": "gemini",
        "nome": "Google Gemini",
        "descricao": "Modelos Flash do Google com cota gratuita generosa. "
                     "No plano grátis, o Google pode usar o conteúdo para "
                     "melhorar os produtos dele.",
        "env": "GEMINI_API_KEY",
        "modelo": "gemini-2.5-flash",
        "prefixo": "gemini/",
        "api_base": None,
        "teste_base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "pegar_chave": "https://aistudio.google.com/apikey",
    },
    {
        "id": "nvidia",
        "nome": "NVIDIA NIM",
        "descricao": "Catálogo grande de modelos gratuitos para testar e "
                     "prototipar.",
        "env": "NVIDIA_API_KEY",
        "modelo": "z-ai/glm-5.2",
        "prefixo": "nvidia_nim/",
        "api_base": None,
        "teste_base": "https://integrate.api.nvidia.com/v1",
        "pegar_chave": "https://build.nvidia.com",
    },
    {
        "id": "groq",
        "nome": "Groq",
        "descricao": "Muito rápido, mas com teto pequeno de uso por minuto. "
                     "Bom como reserva para tarefas curtas.",
        "env": "GROQ_API_KEY",
        "modelo": "openai/gpt-oss-120b",
        "prefixo": "groq/",
        "api_base": None,
        "teste_base": "https://api.groq.com/openai/v1",
        "pegar_chave": "https://console.groq.com/keys",
    },
]
POR_ID = {p["id"]: p for p in PROVEDORES}
CUSTOM_ID = "personalizado"
CUSTOM_ENV = "CUSTOM_API_KEY"
ORDEM_PADRAO = [p["id"] for p in PROVEDORES] + [CUSTOM_ID]


# ---------------------------------------------------------------------------
# Arquivos de configuração (.env, painel.json, config.yaml)
# ---------------------------------------------------------------------------
def ler_env():
    """Lê ~/.config/apis-gratis/.env e devolve um dicionário."""
    valores = {}
    if ENV_FILE.exists():
        for linha in ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            chave, valor = linha.split("=", 1)
            valores[chave.strip()] = valor.strip().strip('"').strip("'")
    return valores


def gravar_env(valores):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    linhas = [
        "# Chaves das APIs gratuitas — gerado pelo painel APIs Grátis.",
        "# NUNCA suba este arquivo para o GitHub nem mande para ninguém.",
    ]
    ordem = [p["env"] for p in PROVEDORES] + [CUSTOM_ENV, "LITELLM_MASTER_KEY"]
    for chave in ordem:
        linhas.append(f"{chave}={valores.get(chave, '')}")
    for chave, valor in valores.items():
        if chave not in ordem:
            linhas.append(f"{chave}={valor}")
    ENV_FILE.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    os.chmod(ENV_FILE, 0o600)


def estado_padrao():
    return {
        "ordem": list(ORDEM_PADRAO),
        "provedores": {
            p["id"]: {"ligado": True, "modelo": p["modelo"]} for p in PROVEDORES
        },
        "personalizado": {
            "nome": "",
            "endereco": "",
            "modelo": "",
            "ligado": False,
        },
        "pasta_projeto": str(HOME),
    }


def ler_estado():
    """Lê o painel.json; na primeira vez, cria o padrão (as chaves que já
    existirem no .env são aproveitadas automaticamente)."""
    estado = estado_padrao()
    if STATE_FILE.exists():
        try:
            salvo = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            salvo = {}
        if isinstance(salvo, dict):
            ordem = [i for i in salvo.get("ordem", []) if i in ORDEM_PADRAO]
            for i in ORDEM_PADRAO:
                if i not in ordem:
                    ordem.append(i)
            estado["ordem"] = ordem
            for pid, dados in (salvo.get("provedores") or {}).items():
                if pid in estado["provedores"] and isinstance(dados, dict):
                    if "ligado" in dados:
                        estado["provedores"][pid]["ligado"] = bool(dados["ligado"])
                    if dados.get("modelo"):
                        estado["provedores"][pid]["modelo"] = str(dados["modelo"])
            pers = salvo.get("personalizado")
            if isinstance(pers, dict):
                for campo in ("nome", "endereco", "modelo"):
                    if pers.get(campo):
                        estado["personalizado"][campo] = str(pers[campo])
                if "ligado" in pers:
                    estado["personalizado"]["ligado"] = bool(pers["ligado"])
            if salvo.get("pasta_projeto"):
                estado["pasta_projeto"] = str(salvo["pasta_projeto"])
    return estado


def gravar_estado(estado):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(estado, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def normalizar_pasta(texto):
    """Expande ~ e devolve o caminho absoluto (sem exigir que exista)."""
    texto = (texto or "").strip()
    if not texto:
        return HOME
    caminho = Path(texto).expanduser()
    if not caminho.is_absolute():
        caminho = HOME / caminho
    return caminho


def pasta_projeto_atual(estado=None):
    """Pasta escolhida no painel. Se ela não existir mais, cai para a
    pasta pessoal e devolve um aviso amigável junto."""
    estado = estado if estado is not None else ler_estado()
    pasta = normalizar_pasta(estado.get("pasta_projeto") or str(HOME))
    if pasta.is_dir():
        return pasta, ""
    return HOME, (f"A pasta escolhida ({pasta}) não existe mais, então "
                  f"vou abrir na sua pasta pessoal ({HOME}). "
                  "Escolha outra pasta no painel quando quiser.")


def atalhos_pastas():
    candidatos = [
        ("🏠 Pasta pessoal", HOME),
        ("📄 Documentos", HOME / "Documentos"),
        ("📄 Documentos", HOME / "Documents"),
        ("🖥️ Área de Trabalho", HOME / "Área de Trabalho"),
        ("🖥️ Área de Trabalho", HOME / "Desktop"),
        ("⬇️ Downloads", HOME / "Downloads"),
        ("💻 projetos", HOME / "projetos"),
        ("💻 Projetos", HOME / "Projetos"),
        ("💻 workspace", HOME / "workspace"),
        ("💻 dev", HOME / "dev"),
        ("💻 code", HOME / "code"),
    ]
    vistos, atalhos = set(), []
    for nome, caminho in candidatos:
        if caminho.is_dir() and str(caminho) not in vistos:
            vistos.add(str(caminho))
            atalhos.append({"nome": nome, "caminho": str(caminho)})
    return atalhos


def listar_pastas(texto):
    """Lista só os NOMES das subpastas (nunca arquivos nem conteúdo)."""
    pasta = normalizar_pasta(texto)
    if not pasta.exists():
        return False, f"Não achei a pasta {pasta}. Confira o caminho e tente de novo.", None
    if not pasta.is_dir():
        return False, f"{pasta} não é uma pasta. Escolha uma pasta, não um arquivo.", None
    subpastas = []
    try:
        for item in sorted(pasta.iterdir(), key=lambda x: x.name.lower()):
            try:
                if item.is_dir() and not item.name.startswith("."):
                    subpastas.append({"nome": item.name, "caminho": str(item)})
            except OSError:
                continue
    except OSError:
        return False, f"Não consegui abrir a pasta {pasta} (sem permissão?).", None
    pai = str(pasta.parent) if pasta.parent != pasta else None
    return True, "", {"atual": str(pasta), "pai": pai,
                      "pastas": subpastas, "atalhos": atalhos_pastas()}


def salvar_pasta(texto):
    pasta = normalizar_pasta(texto)
    if not pasta.exists():
        return False, f"Não achei a pasta {pasta}. Confira o caminho e tente de novo."
    if not pasta.is_dir():
        return False, f"{pasta} não é uma pasta. Escolha uma pasta, não um arquivo."
    estado = ler_estado()
    estado["pasta_projeto"] = str(pasta)
    gravar_estado(estado)
    return True, f"Pasta do projeto salva: {pasta}"


def fila_ativa(estado, env):
    """Provedores ligados E com chave, na ordem da fila.
    Devolve lista de dicts prontos para gerar o config.yaml."""
    fila = []
    for pid in estado["ordem"]:
        if pid == CUSTOM_ID:
            pers = estado["personalizado"]
            if (
                pers.get("ligado")
                and pers.get("endereco", "").strip()
                and pers.get("modelo", "").strip()
                and env.get(CUSTOM_ENV, "").strip()
            ):
                fila.append({
                    "id": CUSTOM_ID,
                    "nome": pers.get("nome", "").strip() or "Provedor personalizado",
                    "modelo_litellm": "openai/" + pers["modelo"].strip(),
                    "api_base": pers["endereco"].strip().rstrip("/"),
                    "env": CUSTOM_ENV,
                    "timeout": None,
                })
            continue
        prov = POR_ID[pid]
        dados = estado["provedores"][pid]
        if dados.get("ligado") and env.get(prov["env"], "").strip():
            fila.append({
                "id": pid,
                "nome": prov["nome"],
                "modelo_litellm": prov["prefixo"] + dados["modelo"].strip(),
                "api_base": prov["api_base"],
                "env": prov["env"],
                "timeout": prov.get("fila_timeout"),
            })
    return fila


def gerar_config_yaml(estado, env):
    """Gera o config.yaml do LiteLLM a partir das escolhas do painel.
    O primeiro da fila vira o modelo principal 'coder'; se ele falhar
    ou bater o limite, o LiteLLM tenta o próximo sozinho."""
    fila = fila_ativa(estado, env)
    linhas = [
        "# Gerado automaticamente pelo painel APIs Grátis — não precisa editar.",
        "# Fila de APIs gratuitas com troca automática: se um provedor der",
        "# erro ou bater o limite, o próximo da fila é tentado sozinho.",
        "",
    ]
    if not fila:
        linhas += [
            "# NENHUM provedor ligado com chave ainda.",
            "# Abra o painel (comando: apis-gratis), cole pelo menos uma",
            "# chave, ligue o provedor e clique em Salvar.",
            "model_list: []",
            "",
        ]
    else:
        apelidos = []
        linhas.append("model_list:")
        for i, item in enumerate(fila):
            apelido = "coder" if i == 0 else f"coder-{item['id']}"
            apelidos.append(apelido)
            linhas.append(f"  # {i + 1}º da fila: {item['nome']}")
            linhas.append(f"  - model_name: {apelido}")
            linhas.append("    litellm_params:")
            linhas.append(f"      model: {json.dumps(item['modelo_litellm'])}")
            if item["api_base"]:
                linhas.append(f"      api_base: {json.dumps(item['api_base'])}")
            linhas.append(f"      api_key: os.environ/{item['env']}")
            if item.get("timeout"):
                # Provedor lento (ex.: Kilo): se ele travar, a fila passa
                # para o próximo em vez de esperar o limite geral de 180s.
                # "timeout" limita a resposta completa e "stream_timeout"
                # limita a espera pelo primeiro pedaço da resposta.
                linhas.append(f"      timeout: {int(item['timeout'])}")
                linhas.append(f"      stream_timeout: {int(item['timeout'])}")
            linhas.append("")
        linhas.append("router_settings:")
        linhas.append("  routing_strategy: simple-shuffle")
        linhas.append("  num_retries: 1")
        linhas.append("  allowed_fails: 2")
        linhas.append("  cooldown_time: 120")
        linhas.append("  fallbacks:")
        for i, apelido in enumerate(apelidos):
            proximos = apelidos[i + 1:]
            lista = ", ".join(json.dumps(a) for a in proximos)
            linhas.append(f"    - {apelido}: [{lista}]")
        linhas.append("")
    linhas += [
        "litellm_settings:",
        "  drop_params: true",
        "  request_timeout: 180",
        "",
        "general_settings:",
        "  master_key: os.environ/LITELLM_MASTER_KEY",
        "",
    ]
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_YAML.write_text("\n".join(linhas), encoding="utf-8")
    return fila


# ---------------------------------------------------------------------------
# Proxy (motor LiteLLM em 127.0.0.1:4000)
# ---------------------------------------------------------------------------
def master_key(env=None):
    env = env if env is not None else ler_env()
    return env.get("LITELLM_MASTER_KEY", "")


def proxy_responde():
    """Testa se o motor está de pé (sem expor chave nenhuma)."""
    for caminho, usar_chave in (("/health/liveliness", False), ("/v1/models", True)):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{PROXY_PORT}{caminho}")
            if usar_chave and master_key():
                req.add_header("Authorization", f"Bearer {master_key()}")
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status < 500:
                    return True
        except urllib.error.HTTPError as e:
            if e.code < 500:  # respondeu (ex.: 401) = está de pé
                return True
        except OSError:
            continue
    return False


def pid_salvo():
    try:
        return int(PID_FILE.read_text().strip())
    except (OSError, ValueError):
        return None


def processo_vivo(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def achar_litellm():
    caminho = shutil.which("litellm") or str(HOME / ".local" / "bin" / "litellm")
    return caminho if Path(caminho).exists() else None


def ligar_proxy():
    if proxy_responde():
        return True, "O motor já estava ligado."
    binario = achar_litellm()
    if not binario:
        return False, ("Não achei o LiteLLM instalado. Rode o instalador "
                       "de novo (comando de 1 clique no README).")
    if not CONFIG_YAML.exists():
        gerar_config_yaml(ler_estado(), ler_env())
    env = dict(os.environ)
    env.update({k: v for k, v in ler_env().items() if v})
    env["PATH"] = str(HOME / ".local" / "bin") + os.pathsep + env.get("PATH", "")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(LOG_FILE, "ab")
    proc = subprocess.Popen(
        [binario, "--config", str(CONFIG_YAML),
         "--host", "127.0.0.1", "--port", str(PROXY_PORT)],
        stdout=log, stderr=log, stdin=subprocess.DEVNULL,
        env=env, start_new_session=True,
    )
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    for _ in range(30):  # espera até ~15s o motor responder
        if proxy_responde():
            return True, "Motor ligado! Já pode abrir o Claude Code ou o OpenCode."
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    return False, ("O motor não respondeu. Veja o arquivo de registro em "
                   "~/.config/apis-gratis/proxy.log ou tente de novo.")


def desligar_proxy():
    pid = pid_salvo()
    if pid and processo_vivo(pid):
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        for _ in range(20):
            if not processo_vivo(pid):
                break
            time.sleep(0.25)
        if processo_vivo(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    try:
        PID_FILE.unlink()
    except OSError:
        pass
    return True, "Motor desligado."


def reiniciar_proxy_se_ligado():
    if pid_salvo() and processo_vivo(pid_salvo()) or proxy_responde():
        desligar_proxy()
        ok, _ = ligar_proxy()
        return ok
    return None


# ---------------------------------------------------------------------------
# Teste de chave (chamada mínima real à API do provedor)
# ---------------------------------------------------------------------------
def _eh_timeout(erro):
    """True se o erro foi 'demorou demais', e não falha de conexão.
    O urllib levanta timeout de vários jeitos: TimeoutError/socket.timeout
    direto, ou URLError com o motivo (reason) sendo um timeout."""
    if isinstance(erro, (TimeoutError, socket.timeout)):
        return True
    motivo = getattr(erro, "reason", None)
    if isinstance(motivo, (TimeoutError, socket.timeout)):
        return True
    texto = str(motivo or erro).lower()
    return "timed out" in texto or "timeout" in texto


def testar_provedor(pid, chave_digitada="", personalizado=None):
    env = ler_env()
    # Modelos gratuitos podem demorar: espera generosa no teste
    # (Kilo até 2 min; os demais, 1 min).
    timeout = 60
    if pid == CUSTOM_ID:
        pers = personalizado or ler_estado()["personalizado"]
        base = (pers.get("endereco") or "").strip().rstrip("/")
        modelo = (pers.get("modelo") or "").strip()
        chave = chave_digitada.strip() or env.get(CUSTOM_ENV, "")
        if not base or not modelo:
            return False, "Preencha o endereço e o modelo do provedor personalizado."
    elif pid in POR_ID:
        prov = POR_ID[pid]
        base = prov["teste_base"]
        modelo = ler_estado()["provedores"][pid]["modelo"]
        chave = chave_digitada.strip() or env.get(prov["env"], "")
        timeout = int(prov.get("teste_timeout") or timeout)
    else:
        return False, "Provedor desconhecido."
    if not chave:
        return False, "Cole a chave primeiro (ou salve uma) para poder testar."

    corpo = json.dumps({
        "model": modelo,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 5,
    }).encode("utf-8")
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=corpo,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {chave}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
        return True, "Funcionou! A chave está válida e o modelo respondeu. ✓"
    except urllib.error.HTTPError as e:
        detalhe = ""
        try:
            detalhe = e.read().decode("utf-8", "ignore")[:200]
        except OSError:
            pass
        if e.code in (401, 403):
            return False, "A chave foi recusada. Confira se copiou a chave inteira, sem espaços."
        if e.code == 404:
            return False, "Não achei esse modelo nesse provedor. Confira o nome do modelo."
        if e.code == 429:
            return False, ("A chave é válida, mas o limite gratuito já foi "
                           "atingido por agora. Tente de novo mais tarde.")
        return False, f"O provedor respondeu com erro {e.code}. {detalhe}".strip()
    except OSError as e:
        if _eh_timeout(e):
            espera = ("2 minutos" if timeout >= 120
                      else f"{timeout} segundos")
            return False, (
                f"O modelo demorou demais para responder (esperei até "
                f"{espera}). A conexão com o provedor funcionou, então "
                "não parece ser sua internet: tente de novo mais tarde "
                "ou deixe esse provedor mais para baixo na fila.")
        return False, ("Não consegui falar com o provedor. Confira sua "
                       "internet e tente de novo.")


# ---------------------------------------------------------------------------
# Abrir Claude Code / OpenCode num terminal, já configurados
# ---------------------------------------------------------------------------
def comando_app(app, pasta=None):
    """Comando de terminal que entra na pasta do projeto e lê a
    chave-mestra do .env (sem mostrá-la)."""
    if pasta is None:
        pasta, _ = pasta_projeto_atual()
    entrar = f"cd {shlex.quote(str(pasta))} || exit 1; "
    ler_master = (
        "export LITELLM_MASTER_KEY=\"$(grep '^LITELLM_MASTER_KEY=' "
        "\"$HOME/.config/apis-gratis/.env\" | cut -d= -f2-)\"; "
    )
    if app == "claude":
        return (
            entrar
            + ler_master
            + "unset ANTHROPIC_API_KEY; "
            + "export ANTHROPIC_BASE_URL=http://127.0.0.1:4000; "
            + "export ANTHROPIC_AUTH_TOKEN=\"$LITELLM_MASTER_KEY\"; "
            + "export ANTHROPIC_MODEL=coder; "
            + "export CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1; "
            + "exec claude"
        )
    return entrar + ler_master + "exec opencode"


def abrir_app(app):
    nome = "Claude Code" if app == "claude" else "OpenCode"
    binario = "claude" if app == "claude" else "opencode"
    if not (shutil.which(binario) or (HOME / ".local" / "bin" / binario).exists()
            or (HOME / ".opencode" / "bin" / binario).exists()):
        return False, (f"O {nome} ainda não está instalado. Rode o instalador "
                       "de novo (comando de 1 clique no README)."), None
    if not proxy_responde():
        ok, msg = ligar_proxy()
        if not ok:
            return False, f"Não consegui ligar o motor antes de abrir: {msg}", None
    pasta, aviso = pasta_projeto_atual()
    comando = comando_app(app, pasta)
    env = dict(os.environ)
    env["PATH"] = (str(HOME / ".local" / "bin") + os.pathsep
                   + str(HOME / ".opencode" / "bin") + os.pathsep
                   + env.get("PATH", ""))
    pasta_txt = str(pasta)
    terminais = [
        ("gnome-terminal", ["gnome-terminal", f"--working-directory={pasta_txt}",
                            "--", "bash", "-lc", comando]),
        ("konsole", ["konsole", "--workdir", pasta_txt,
                     "-e", "bash", "-lc", comando]),
        ("xfce4-terminal", ["xfce4-terminal", f"--working-directory={pasta_txt}",
                            "-e", f"bash -lc {shlex.quote(comando)}"]),
        ("xterm", ["xterm", "-e", "bash", "-lc", comando]),
    ]
    for nome_term, argv in terminais:
        if shutil.which(nome_term):
            try:
                subprocess.Popen(argv, env=env, cwd=pasta_txt,
                                 start_new_session=True,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                msg = f"Abrindo o {nome} em {pasta_txt}…"
                if aviso:
                    msg = aviso + " " + msg
                return True, msg, None
            except OSError:
                continue
    return False, ("Não achei um terminal para abrir automaticamente. "
                   "Copie o comando abaixo e cole num terminal:"), comando


# ---------------------------------------------------------------------------
# Página do painel
# ---------------------------------------------------------------------------
PAGINA = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>APIs Grátis — Painel</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         background:#0f172a; color:#e2e8f0; }
  .wrap { max-width: 880px; margin: 0 auto; padding: 24px 16px 64px; }
  h1 { font-size: 30px; margin: 8px 0 4px; }
  .sub { color:#94a3b8; margin: 0 0 20px; font-size: 16px; }
  .card { background:#1e293b; border:1px solid #334155; border-radius:16px;
          padding:20px; margin:16px 0; }
  .card h2 { margin:0 0 6px; font-size:20px; }
  .desc { color:#94a3b8; margin:0 0 14px; line-height:1.45; }
  .status { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
  .bolinha { width:16px; height:16px; border-radius:50%; background:#64748b; flex:none; }
  .bolinha.on { background:#22c55e; box-shadow:0 0 10px #22c55e; }
  .bolinha.off { background:#ef4444; }
  button { font-size:16px; border:0; border-radius:12px; padding:12px 20px;
           cursor:pointer; font-weight:600; }
  button:disabled { opacity:.55; cursor:wait; }
  .verde { background:#22c55e; color:#052e16; }
  .vermelho { background:#ef4444; color:#fff; }
  .azul { background:#38bdf8; color:#082f49; }
  .roxo { background:#a78bfa; color:#2e1065; }
  .cinza { background:#334155; color:#e2e8f0; }
  .grande { font-size:19px; padding:16px 26px; flex:1; min-width:220px; }
  .linha { display:flex; gap:12px; flex-wrap:wrap; align-items:center; }
  label { display:block; font-size:14px; color:#cbd5e1; margin:12px 0 6px; font-weight:600; }
  input[type=text], input[type=password], input[type=url] {
    width:100%; padding:12px; border-radius:10px; border:1px solid #475569;
    background:#0f172a; color:#e2e8f0; font-size:16px; }
  .salva { color:#4ade80; font-size:14px; margin-top:6px; }
  .cabeca { display:flex; align-items:flex-start; gap:12px; }
  .cabeca h2 { flex:1; }
  .setas button { padding:8px 12px; font-size:18px; }
  .liga { display:flex; align-items:center; gap:8px; font-size:16px; font-weight:600;
          margin:0; cursor:pointer; }
  .liga input { width:22px; height:22px; accent-color:#22c55e; }
  a { color:#38bdf8; }
  .aviso { background:#422006; border:1px solid #b45309; color:#fde68a;
           border-radius:12px; padding:14px 16px; line-height:1.5; margin:16px 0; }
  .msg { margin-top:12px; font-size:15px; line-height:1.5; white-space:pre-wrap;
         word-break:break-word; }
  .msg.ok { color:#4ade80; } .msg.erro { color:#f87171; }
  .pos { background:#334155; color:#e2e8f0; border-radius:999px; padding:2px 10px;
         font-size:13px; font-weight:700; }
  code.cmd { display:block; background:#020617; border:1px solid #334155; border-radius:10px;
             padding:12px; margin-top:10px; font-size:13px; overflow-x:auto; white-space:pre; }
  .pasta-lista { max-height:300px; overflow-y:auto; border:1px solid #334155;
                 border-radius:12px; margin-top:12px; }
  .pasta-item { display:block; width:100%; text-align:left; background:none;
                color:#e2e8f0; border-radius:0; padding:12px 16px; font-weight:500; }
  .pasta-item:hover { background:#334155; }
  .atalho { padding:8px 14px; font-size:14px; }
  .rodape { color:#64748b; font-size:14px; text-align:center; margin-top:28px; line-height:1.6; }
</style>
</head>
<body>
<div class="wrap">
  <h1>🚀 APIs Grátis</h1>
  <p class="sub">Programe o dia todo com APIs gratuitas. Se uma bater o limite,
     a próxima da fila assume sozinha — no Claude Code e no OpenCode.</p>

  <div class="card">
    <h2>Motor (proxy)</h2>
    <p class="desc">É ele que recebe os pedidos do Claude Code/OpenCode e
       distribui entre as APIs da fila. Precisa estar ligado para programar.</p>
    <div class="status">
      <span class="bolinha" id="bolinha"></span>
      <strong id="statusTexto">Verificando…</strong>
      <span style="flex:1"></span>
      <button class="verde" id="btnLigar">▶ Ligar motor</button>
      <button class="vermelho" id="btnDesligar">⏹ Desligar</button>
    </div>
    <div class="msg" id="msgProxy"></div>
  </div>

  <div class="card">
    <h2>Programar agora</h2>
    <p class="desc">Abre o programa já configurado para usar a fila de APIs
       grátis (o motor é ligado automaticamente, se precisar).</p>
    <label for="pastaInput">📁 Pasta do projeto</label>
    <p class="desc" id="pastaTexto" style="margin-bottom:8px"></p>
    <input type="text" id="pastaInput" placeholder="Ex.: ~/projetos/meu-projeto">
    <div class="linha" style="margin-top:12px">
      <button class="cinza" id="btnEscolherPasta">📂 Escolher pasta</button>
      <button class="cinza" id="btnUsarCaminho">Usar caminho digitado</button>
    </div>
    <div class="msg" id="msgPasta"></div>
    <div id="seletorPasta" style="display:none">
      <div class="linha" id="atalhosPasta" style="margin-top:14px"></div>
      <p class="desc" style="margin:14px 0 0">Você está em: <strong id="pastaNavegando"></strong></p>
      <div class="linha" style="margin-top:10px">
        <button class="cinza" id="btnSubirPasta">⬆ Subir um nível</button>
        <button class="verde" id="btnUsarEstaPasta">✅ Usar esta pasta</button>
        <button class="cinza" id="btnFecharSeletor">Fechar</button>
      </div>
      <div class="pasta-lista" id="listaPastas"></div>
    </div>
    <div class="linha" style="margin-top:18px">
      <button class="roxo grande" id="btnClaude">Abrir Claude Code</button>
      <button class="azul grande" id="btnOpenCode">Abrir OpenCode</button>
    </div>
    <div class="msg" id="msgApp"></div>
    <div id="cmdCopiar"></div>
  </div>

  <div class="aviso">⚠️ <strong>Cuidado com o 100milionseek:</strong> é um site de
    terceiro, de dono desconhecido (não é a DeepSeek). Use só para estudo e
    projeto pessoal. Nunca mande senhas, chaves, dados de clientes ou código
    privado sensível por nenhuma API gratuita.</div>

  <h2 style="margin:28px 0 4px;">Fila de APIs</h2>
  <p class="desc">Cole a chave de cada provedor que você tiver, ligue os que
     quer usar e ordene com as setas ↑ ↓ — o <strong>1º da fila</strong> é o
     principal; os outros entram quando ele falhar ou bater o limite.
     Depois clique em <strong>Salvar</strong>.</p>
  <div id="provedores"></div>

  <div class="card">
    <div class="linha">
      <button class="verde grande" id="btnSalvar">💾 Salvar tudo</button>
    </div>
    <div class="msg" id="msgSalvar"></div>
  </div>

  <p class="rodape">Suas chaves ficam só neste computador
     (~/.config/apis-gratis/.env) e nunca aparecem nesta página.<br>
     Uma conta por pessoa em cada provedor — nada de criar contas em massa
     para furar limite.</p>
</div>

<script>
const $ = id => document.getElementById(id);
let dados = null;

async function api(caminho, corpo) {
  const opt = corpo ? {method:"POST", headers:{"Content-Type":"application/json"},
                       body: JSON.stringify(corpo)} : {};
  const r = await fetch(caminho, opt);
  return r.json();
}
function mostrar(id, texto, ok) {
  const el = $(id); el.textContent = texto || "";
  el.className = "msg " + (ok === true ? "ok" : ok === false ? "erro" : "");
}

function esc(t) {
  return String(t ?? "").replace(/[&<>"']/g,
    c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
let pastaNavegando = "", pastaPai = null;

function mostrarPastaAtual(caminho, aviso) {
  $("pastaTexto").textContent = "O Claude Code vai abrir em: " + caminho +
    (aviso ? " — " + aviso : "");
  if (document.activeElement !== $("pastaInput")) $("pastaInput").value = caminho;
}

async function salvarPasta(caminho) {
  const r = await api("/api/pasta", {caminho});
  mostrar("msgPasta", r.mensagem, r.ok);
  if (r.ok) {
    $("seletorPasta").style.display = "none";
    const s = await api("/api/status");
    mostrarPastaAtual(s.pasta_projeto, s.pasta_aviso);
  }
  return r;
}

async function listarPastas(caminho) {
  const r = await api("/api/pastas", {caminho});
  if (!r.ok) { mostrar("msgPasta", r.mensagem, false); return; }
  mostrar("msgPasta", "");
  pastaNavegando = r.atual; pastaPai = r.pai;
  $("pastaNavegando").textContent = r.atual;
  $("btnSubirPasta").disabled = !r.pai;
  const at = $("atalhosPasta"); at.innerHTML = "";
  (r.atalhos || []).forEach(a => {
    const b = document.createElement("button");
    b.className = "cinza atalho"; b.textContent = a.nome;
    b.onclick = () => listarPastas(a.caminho);
    at.appendChild(b);
  });
  const lista = $("listaPastas"); lista.innerHTML = "";
  if (!r.pastas.length) {
    lista.innerHTML = '<p class="desc" style="padding:12px 16px;margin:0">' +
      "Nenhuma subpasta aqui. Se esta é a pasta do projeto, clique em " +
      "<strong>Usar esta pasta</strong>.</p>";
  }
  r.pastas.forEach(p => {
    const b = document.createElement("button");
    b.className = "pasta-item"; b.textContent = "📁 " + p.nome;
    b.onclick = () => listarPastas(p.caminho);
    lista.appendChild(b);
  });
}

async function atualizarStatus() {
  try {
    const s = await api("/api/status");
    $("bolinha").className = "bolinha " + (s.proxy ? "on" : "off");
    $("statusTexto").textContent = s.proxy ? "Motor ligado ✓" : "Motor desligado";
    $("btnLigar").disabled = s.proxy;
    $("btnDesligar").disabled = !s.proxy;
    if (s.pasta_projeto) mostrarPastaAtual(s.pasta_projeto, s.pasta_aviso);
    return s;
  } catch (e) {
    $("statusTexto").textContent = "Não consegui falar com o painel";
  }
}

function cardProvedor(p, posicao) {
  const div = document.createElement("div");
  div.className = "card provedor"; div.dataset.id = p.id;
  const chaveSalva = p.tem_chave
    ? `<div class="salva">🔑 Chave salva ✓ (termina em …${p.chave_final}) — deixe o campo vazio para manter</div>` : "";
  let extra = "";
  if (p.id === "personalizado") {
    extra = `
      <label>Nome (do seu jeito)</label>
      <input type="text" class="f-nome" value="${p.nome_personalizado || ""}" placeholder="Ex.: Minha API">
      <label>Endereço da API (compatível com OpenAI)</label>
      <input type="url" class="f-endereco" value="${p.endereco || ""}" placeholder="https://exemplo.com/v1">`;
  }
  div.innerHTML = `
    <div class="cabeca">
      <h2><span class="pos">${posicao}º</span> ${p.nome}</h2>
      <div class="setas">
        <button class="cinza btn-sobe" title="Subir na fila">↑</button>
        <button class="cinza btn-desce" title="Descer na fila">↓</button>
      </div>
    </div>
    <p class="desc">${p.descricao}</p>
    <label class="liga"><input type="checkbox" class="f-ligado" ${p.ligado ? "checked" : ""}>
      Usar este provedor na fila</label>
    ${extra}
    <label>Chave de API ${p.pegar_chave ? `· <a href="${p.pegar_chave}" target="_blank" rel="noopener">pegar chave grátis ↗</a>` : ""}</label>
    <input type="password" class="f-chave" autocomplete="off"
           placeholder="${p.tem_chave ? "•••••••• (chave já salva)" : "Cole sua chave aqui"}">
    ${chaveSalva}
    <label>Modelo</label>
    <input type="text" class="f-modelo" value="${p.modelo || ""}">
    <div class="linha" style="margin-top:14px">
      <button class="cinza btn-testar">Testar chave</button>
    </div>
    <div class="msg msg-teste"></div>`;
  div.querySelector(".btn-sobe").onclick = () => mover(div, -1);
  div.querySelector(".btn-desce").onclick = () => mover(div, 1);
  div.querySelector(".btn-testar").onclick = async ev => {
    const btn = ev.target; btn.disabled = true;
    btn.textContent = p.id === "kilo"
      ? "Testando… pode levar até 2 min"
      : "Testando… pode demorar um pouco";
    const msg = div.querySelector(".msg-teste");
    msg.className = "msg"; msg.textContent = "";
    const corpo = {id: p.id, chave: div.querySelector(".f-chave").value};
    if (p.id === "personalizado") {
      corpo.personalizado = {
        nome: div.querySelector(".f-nome").value,
        endereco: div.querySelector(".f-endereco").value,
        modelo: div.querySelector(".f-modelo").value,
      };
    }
    try {
      const r = await api("/api/testar", corpo);
      msg.textContent = r.mensagem; msg.className = "msg " + (r.ok ? "ok" : "erro");
    } catch (e) { msg.textContent = "Erro ao testar."; msg.className = "msg erro"; }
    btn.disabled = false; btn.textContent = "Testar chave";
  };
  return div;
}

function renumerar() {
  document.querySelectorAll("#provedores .provedor").forEach((div, i) => {
    div.querySelector(".pos").textContent = (i + 1) + "º";
  });
}
function mover(div, direcao) {
  const pai = div.parentNode;
  if (direcao < 0 && div.previousElementSibling)
    pai.insertBefore(div, div.previousElementSibling);
  if (direcao > 0 && div.nextElementSibling)
    pai.insertBefore(div.nextElementSibling, div);
  renumerar();
}

async function carregar() {
  dados = await api("/api/status");
  const caixa = $("provedores"); caixa.innerHTML = "";
  dados.provedores.forEach((p, i) => caixa.appendChild(cardProvedor(p, i + 1)));
  await atualizarStatus();
}

$("btnLigar").onclick = async () => {
  $("btnLigar").disabled = true; mostrar("msgProxy", "Ligando o motor…");
  const r = await api("/api/proxy", {acao: "ligar"});
  mostrar("msgProxy", r.mensagem, r.ok); await atualizarStatus();
};
$("btnDesligar").onclick = async () => {
  const r = await api("/api/proxy", {acao: "desligar"});
  mostrar("msgProxy", r.mensagem, r.ok); await atualizarStatus();
};

async function abrir(app, btn) {
  btn.disabled = true; mostrar("msgApp", "Preparando…"); $("cmdCopiar").innerHTML = "";
  const r = await api("/api/abrir", {app});
  mostrar("msgApp", r.mensagem, r.ok);
  if (r.comando) $("cmdCopiar").innerHTML =
    `<code class="cmd">${r.comando.replace(/</g, "&lt;")}</code>`;
  btn.disabled = false; await atualizarStatus();
}
$("btnClaude").onclick = e => abrir("claude", e.target);
$("btnOpenCode").onclick = e => abrir("opencode", e.target);

$("btnSalvar").onclick = async () => {
  const btn = $("btnSalvar"); btn.disabled = true; btn.textContent = "Salvando…";
  const ordem = [], provedores = {}; let personalizado = null;
  document.querySelectorAll("#provedores .provedor").forEach(div => {
    const id = div.dataset.id; ordem.push(id);
    const item = {
      ligado: div.querySelector(".f-ligado").checked,
      modelo: div.querySelector(".f-modelo").value.trim(),
      chave: div.querySelector(".f-chave").value.trim(),
    };
    if (id === "personalizado") {
      personalizado = {...item,
        nome: div.querySelector(".f-nome").value.trim(),
        endereco: div.querySelector(".f-endereco").value.trim()};
    } else provedores[id] = item;
  });
  try {
    const r = await api("/api/salvar", {ordem, provedores, personalizado});
    mostrar("msgSalvar", r.mensagem, r.ok);
    if (r.ok) await carregar();
  } catch (e) { mostrar("msgSalvar", "Erro ao salvar.", false); }
  btn.disabled = false; btn.textContent = "💾 Salvar tudo";
};

$("btnEscolherPasta").onclick = async () => {
  $("seletorPasta").style.display = "block";
  await listarPastas($("pastaInput").value.trim() || "~");
};
$("btnUsarCaminho").onclick = () => salvarPasta($("pastaInput").value.trim());
$("btnSubirPasta").onclick = () => { if (pastaPai) listarPastas(pastaPai); };
$("btnUsarEstaPasta").onclick = () => salvarPasta(pastaNavegando);
$("btnFecharSeletor").onclick = () => { $("seletorPasta").style.display = "none"; };

carregar();
setInterval(atualizarStatus, 5000);
</script>
</body>
</html>
"""


def dados_para_pagina():
    estado = ler_estado()
    env = ler_env()
    provedores = []
    for pid in estado["ordem"]:
        if pid == CUSTOM_ID:
            pers = estado["personalizado"]
            chave = env.get(CUSTOM_ENV, "")
            provedores.append({
                "id": CUSTOM_ID,
                "nome": "Outro provedor (personalizado)",
                "descricao": "Achou outra API gratuita compatível com OpenAI? "
                             "Adicione aqui: nome, endereço, modelo e chave.",
                "ligado": pers.get("ligado", False),
                "modelo": pers.get("modelo", ""),
                "nome_personalizado": pers.get("nome", ""),
                "endereco": pers.get("endereco", ""),
                "tem_chave": bool(chave.strip()),
                "chave_final": chave.strip()[-4:] if chave.strip() else "",
                "pegar_chave": None,
            })
        else:
            prov = POR_ID[pid]
            chave = env.get(prov["env"], "")
            provedores.append({
                "id": pid,
                "nome": prov["nome"],
                "descricao": prov["descricao"],
                "ligado": estado["provedores"][pid]["ligado"],
                "modelo": estado["provedores"][pid]["modelo"],
                "tem_chave": bool(chave.strip()),
                "chave_final": chave.strip()[-4:] if chave.strip() else "",
                "pegar_chave": prov["pegar_chave"],
            })
    pasta, aviso = pasta_projeto_atual(estado)
    return {"proxy": proxy_responde(), "provedores": provedores,
            "pasta_projeto": str(pasta),
            "pasta_salva": estado.get("pasta_projeto", str(HOME)),
            "pasta_aviso": aviso}


def salvar(dados):
    estado = ler_estado()
    env = ler_env()

    ordem = [i for i in dados.get("ordem", []) if i in ORDEM_PADRAO]
    for i in ORDEM_PADRAO:
        if i not in ordem:
            ordem.append(i)
    estado["ordem"] = ordem

    for pid, item in (dados.get("provedores") or {}).items():
        if pid not in POR_ID or not isinstance(item, dict):
            continue
        estado["provedores"][pid]["ligado"] = bool(item.get("ligado"))
        if item.get("modelo", "").strip():
            estado["provedores"][pid]["modelo"] = item["modelo"].strip()
        if item.get("chave", "").strip():  # campo vazio = manter a salva
            env[POR_ID[pid]["env"]] = item["chave"].strip()

    pers = dados.get("personalizado")
    if isinstance(pers, dict):
        estado["personalizado"] = {
            "nome": (pers.get("nome") or "").strip(),
            "endereco": (pers.get("endereco") or "").strip(),
            "modelo": (pers.get("modelo") or "").strip(),
            "ligado": bool(pers.get("ligado")),
        }
        if pers.get("chave", "").strip():
            env[CUSTOM_ENV] = pers["chave"].strip()

    if not env.get("LITELLM_MASTER_KEY", "").strip():
        env["LITELLM_MASTER_KEY"] = "sk-local-" + secrets.token_hex(16)

    gravar_estado(estado)
    gravar_env(env)
    fila = gerar_config_yaml(estado, env)

    if not fila:
        return False, ("Salvei suas escolhas, mas nenhum provedor está ligado "
                       "com chave. Cole pelo menos uma chave, ligue o "
                       "provedor e salve de novo.")
    nomes = " → ".join(item["nome"] for item in fila)
    reiniciou = reiniciar_proxy_se_ligado()
    extra = ""
    if reiniciou is True:
        extra = " O motor foi reiniciado para aplicar."
    elif reiniciou is False:
        extra = " Atenção: o motor não voltou a responder; tente ligar de novo."
    return True, f"Salvo! Fila atual: {nomes}.{extra}"


# ---------------------------------------------------------------------------
# Servidor HTTP (só 127.0.0.1)
# ---------------------------------------------------------------------------
class Painel(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silêncio no terminal
        pass

    def responder_json(self, obj, status=200):
        corpo = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def ler_corpo(self):
        try:
            tamanho = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            tamanho = 0
        if tamanho <= 0 or tamanho > 1_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(tamanho).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            corpo = PAGINA.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)
        elif self.path == "/api/status":
            self.responder_json(dados_para_pagina())
        else:
            self.responder_json({"ok": False, "mensagem": "Página não encontrada."}, 404)

    def do_POST(self):
        dados = self.ler_corpo()
        try:
            if self.path == "/api/salvar":
                ok, msg = salvar(dados)
                self.responder_json({"ok": ok, "mensagem": msg})
            elif self.path == "/api/pastas":
                ok, msg, dados_pastas = listar_pastas(dados.get("caminho", ""))
                resposta = {"ok": ok, "mensagem": msg}
                if dados_pastas:
                    resposta.update(dados_pastas)
                self.responder_json(resposta)
            elif self.path == "/api/pasta":
                ok, msg = salvar_pasta(dados.get("caminho", ""))
                self.responder_json({"ok": ok, "mensagem": msg})
            elif self.path == "/api/proxy":
                if dados.get("acao") == "ligar":
                    ok, msg = ligar_proxy()
                else:
                    ok, msg = desligar_proxy()
                self.responder_json({"ok": ok, "mensagem": msg})
            elif self.path == "/api/testar":
                ok, msg = testar_provedor(
                    dados.get("id", ""),
                    dados.get("chave", "") or "",
                    dados.get("personalizado"),
                )
                self.responder_json({"ok": ok, "mensagem": msg})
            elif self.path == "/api/abrir":
                app = dados.get("app")
                if app not in ("claude", "opencode"):
                    self.responder_json({"ok": False, "mensagem": "Programa desconhecido."})
                else:
                    ok, msg, comando = abrir_app(app)
                    self.responder_json({"ok": ok, "mensagem": msg, "comando": comando})
            else:
                self.responder_json({"ok": False, "mensagem": "Página não encontrada."}, 404)
        except Exception as e:  # nunca derrubar o painel por um erro bobo
            self.responder_json(
                {"ok": False, "mensagem": f"Deu um erro inesperado: {e}"}, 500
            )


def main():
    parser = argparse.ArgumentParser(description="Painel APIs Grátis (local)")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("PAINEL_PORT", PAINEL_PORT)))
    args = parser.parse_args()
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    servidor = ThreadingHTTPServer(("127.0.0.1", args.port), Painel)
    print(f"Painel APIs Grátis em http://127.0.0.1:{args.port} (Ctrl+C para fechar)")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
