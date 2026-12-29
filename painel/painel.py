#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
APIs Grátis — painel local (versão nova, só OpenCode).

Página local, em português simples, para cadastrar manualmente os
provedores de API que você quiser (nome, endereço, modelo e chave),
ordenar a fila, testar cada um, ligar o motor inteligente e abrir o
OpenCode na pasta do projeto já usando a fila.

- Nenhum provedor vem cadastrado: a lista começa vazia.
- Só biblioteca padrão do Python; roda só em 127.0.0.1.
- As chaves ficam em ~/.config/apis-gratis/.env (permissão 600) e
  nunca voltam para a página (só aparece "chave salva" + 4 finais).
- O estado (provedores sem chave, ordem, pasta) fica em
  ~/.config/apis-gratis/painel-v2.json. Os arquivos da versão antiga
  (painel.json e as chaves antigas do .env) não são apagados.
"""
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = HOME / ".config" / "apis-gratis"
ENV_FILE = CONFIG_DIR / ".env"
ESTADO_FILE = CONFIG_DIR / "painel-v2.json"
CONFIG_YAML = CONFIG_DIR / "config.yaml"
OPENCODE_JSON = CONFIG_DIR / "opencode.json"
PID_FILE = CONFIG_DIR / "proxy.pid"
LOG_FILE = CONFIG_DIR / "proxy.log"
PAINEL_PORT = int(os.environ.get("PAINEL_PORT", "4001"))
PROXY_PORT = int(os.environ.get("PROXY_PORT", "4000"))
TESTE_TIMEOUT = int(os.environ.get("PAINEL_TESTE_TIMEOUT", "45"))
FILA_TIMEOUT = 60  # segundos por provedor na fila antes de passar ao próximo

TRAVA = threading.Lock()


# ---------------------------------------------------------------------------
# Arquivos: .env (chaves) e estado (sem chaves)
# ---------------------------------------------------------------------------
def ler_env():
    env = {}
    try:
        for linha in ENV_FILE.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if linha and not linha.startswith("#") and "=" in linha:
                nome, valor = linha.split("=", 1)
                env[nome.strip()] = valor.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


def gravar_env(atualizacoes, remover=()):
    """Atualiza variáveis no .env preservando as outras linhas (inclusive
    chaves da versão antiga, que ficam como backup). Permissão 600."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    linhas = []
    try:
        linhas = ENV_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        pass
    restantes = dict(atualizacoes)
    saida = []
    for linha in linhas:
        nome = linha.split("=", 1)[0].strip() if "=" in linha else ""
        if nome in remover:
            continue
        if nome in restantes:
            saida.append(f"{nome}={restantes.pop(nome)}")
        else:
            saida.append(linha)
    for nome, valor in restantes.items():
        saida.append(f"{nome}={valor}")
    tmp = ENV_FILE.with_suffix(".env.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as arq:
        arq.write("\n".join(saida) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(ENV_FILE)
    os.chmod(ENV_FILE, 0o600)


def garantir_master_key():
    env = ler_env()
    if not env.get("LITELLM_MASTER_KEY"):
        gravar_env({"LITELLM_MASTER_KEY": "sk-local-" + secrets.token_hex(16)})
        env = ler_env()
    return env.get("LITELLM_MASTER_KEY", "")


def estado_padrao():
    return {"provedores": [], "pasta_projeto": "",
            "inteligente": True, "saude": {}, "codegraph": False}


def ler_estado():
    try:
        dados = json.loads(ESTADO_FILE.read_text(encoding="utf-8"))
        if isinstance(dados, dict) and isinstance(dados.get("provedores"), list):
            dados.setdefault("pasta_projeto", "")
            dados.setdefault("inteligente", True)
            dados.setdefault("codegraph", False)
            if not isinstance(dados.get("saude"), dict):
                dados["saude"] = {}
            return dados
    except (OSError, ValueError):
        pass
    return estado_padrao()


def gravar_estado(estado):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = ESTADO_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(estado, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    tmp.replace(ESTADO_FILE)


def var_da_chave(pid):
    return f"PROV_{pid.upper()}_API_KEY"


def limpar_chave(chave):
    """Tira sujeira de copiar/colar das pontas da chave: espaços, aspas
    e pontuação de embrulho como o ")" de "(idx-...sh)". Chaves de API
    não terminam com esses sinais."""
    limpa = (chave or "").strip().strip("\"'`").strip()
    return limpa.lstrip("([{<").rstrip(")]}>,;").strip().strip("\"'`").strip()


def limpar_endereco(endereco):
    endereco = (endereco or "").strip().rstrip("/")
    if endereco.endswith("/chat/completions"):
        endereco = endereco[: -len("/chat/completions")].rstrip("/")
    return endereco


def validar_provedor(dados):
    nome = (dados.get("nome") or "").strip()
    endereco = limpar_endereco(dados.get("endereco") or "")
    modelo = (dados.get("modelo") or "").strip()
    if not nome:
        return None, "Dê um nome ao provedor (ex.: OpenRouter)."
    partes = urllib.parse.urlparse(endereco)
    if partes.scheme not in ("http", "https") or not partes.netloc:
        return None, ("Endereço inválido. Cole o endereço da API, começando "
                      "com https:// (ex.: https://openrouter.ai/api/v1).")
    if not modelo:
        return None, "Preencha o modelo (ex.: openrouter/free)."
    return {"nome": nome, "endereco": endereco, "modelo": modelo}, None


def fila_ativa(estado, env):
    """Provedores ligados e com chave, na ordem da lista."""
    fila = []
    for prov in estado["provedores"]:
        if prov.get("ligado") and env.get(var_da_chave(prov["id"]), "").strip():
            fila.append(prov)
    return fila


# ---------------------------------------------------------------------------
# Configuração gerada: LiteLLM (fila) + OpenCode (modelo único)
# ---------------------------------------------------------------------------
def gerar_configs(estado=None, env=None):
    estado = estado if estado is not None else ler_estado()
    env = env if env is not None else ler_env()
    fila = fila_ativa(estado, env)
    linhas = [
        "# Gerado automaticamente pelo painel APIs Grátis — não precisa editar.",
        "# Fila na ordem do painel: se um provedor der erro, bater o limite",
        "# ou demorar mais de 60s, o próximo assume sozinho.",
        "",
    ]
    if not fila:
        linhas += [
            "# Nenhum provedor ligado com chave ainda.",
            "# Abra o painel (comando: apis-gratis) e adicione um provedor.",
            "model_list: []",
            "",
        ]
    else:
        apelidos = []
        linhas.append("model_list:")
        for i, prov in enumerate(fila):
            apelido = "coder" if i == 0 else f"coder-{i + 1}"
            apelidos.append(apelido)
            linhas.append(f"  # {i + 1}º da fila: {prov['nome']}")
            linhas.append(f"  - model_name: {apelido}")
            linhas.append("    litellm_params:")
            linhas.append(f"      model: {json.dumps('openai/' + prov['modelo'])}")
            linhas.append(f"      api_base: {json.dumps(prov['endereco'])}")
            linhas.append(f"      api_key: os.environ/{var_da_chave(prov['id'])}")
            linhas.append(f"      timeout: {FILA_TIMEOUT}")
            linhas.append(f"      stream_timeout: {FILA_TIMEOUT}")
            linhas.append("")
        linhas.append("router_settings:")
        linhas.append("  num_retries: 0")
        linhas.append("  allowed_fails: 1")
        linhas.append("  cooldown_time: 60")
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

    opencode = {
        "$schema": "https://opencode.ai/config.json",
        "model": "litellm/coder",
        "provider": {
            "litellm": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "APIs Grátis (fila automática)",
                "options": {
                    "baseURL": f"http://127.0.0.1:{PROXY_PORT}/v1",
                    "apiKey": "{env:LITELLM_MASTER_KEY}",
                },
                "models": {
                    "coder": {
                        "name": "Coder (fila automática de APIs)",
                        "limit": {"context": 198000, "output": 64000},
                    }
                },
            }
        },
    }
    OPENCODE_JSON.write_text(
        json.dumps(opencode, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    gravar_config_opencode_v2()
    return fila


def gravar_config_opencode_v2():
    """OpenCode 2 ignora OPENCODE_CONFIG e o formato antigo ("provider").

    Ele lê ~/.config/opencode/opencode.json no formato novo
    ("providers" + "package" + "settings"). Aqui só adicionamos o
    provedor da fila e o modelo padrão, preservando o resto da
    configuração dele, com backup do arquivo original na primeira vez.
    A chave continua fora do arquivo: vai pela variável de ambiente
    LITELLM_MASTER_KEY, que o botão de abrir exporta antes de lançar
    o OpenCode com --standalone (servidor próprio enxerga a variável).
    """
    destino = HOME / ".config" / "opencode" / "opencode.json"
    atual = {}
    if destino.is_file():
        try:
            dados = json.loads(destino.read_text(encoding="utf-8"))
            if isinstance(dados, dict):
                atual = dados
        except (OSError, ValueError):
            atual = {}
    novo = dict(atual)
    novo.setdefault("$schema", "https://opencode.ai/config.json")
    novo["model"] = "litellm/coder"
    # Remove uma eventual entrada antiga da fila no formato V1 para não
    # misturar formatos no mesmo provedor.
    if isinstance(novo.get("provider"), dict):
        prov_v1 = dict(novo["provider"])
        prov_v1.pop("litellm", None)
        if prov_v1:
            novo["provider"] = prov_v1
        else:
            novo.pop("provider", None)
    provedores = novo.get("providers")
    provedores = dict(provedores) if isinstance(provedores, dict) else {}
    provedores["litellm"] = {
        "name": "APIs Grátis (fila automática)",
        "env": ["LITELLM_MASTER_KEY"],
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": f"http://127.0.0.1:{PROXY_PORT}/v1"},
        "models": {
            "coder": {
                "name": "Coder (fila automática de APIs)",
                "limit": {"context": 198000, "output": 64000},
            }
        },
    }
    novo["providers"] = provedores
    texto = json.dumps(novo, ensure_ascii=False, indent=2) + "\n"
    try:
        if destino.is_file() and destino.read_text(encoding="utf-8") == texto:
            return
        destino.parent.mkdir(parents=True, exist_ok=True)
        backup = destino.with_name("opencode.json.antes-apis-gratis")
        if destino.is_file() and not backup.exists():
            backup.write_text(destino.read_text(encoding="utf-8"),
                              encoding="utf-8")
        destino.write_text(texto, encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Motor: proxy inteligente próprio (127.0.0.1:PROXY_PORT)
#
# Substitui o LiteLLM: o OpenCode fala com este proxy (modelo "coder") e
# ele tenta os provedores um por um, lendo o estado a cada pedido (salvar
# no painel vale na hora, sem reiniciar). Além de erro HTTP/limite/demora,
# detecta "ferramenta quebrada": o modelo responde 200 mas escreve a
# chamada de ferramenta como texto — isso conta como falha e o próximo
# provedor assume. Cada provedor tem nota de saúde: quem funciona sobe,
# quem falha desce e fica de castigo por um tempo.
# ---------------------------------------------------------------------------
_MOTOR = {"servidor": None, "thread": None}

CAMPOS_REPASSADOS = (
    "messages", "tools", "tool_choice", "temperature", "top_p",
    "max_tokens", "max_completion_tokens", "stop", "presence_penalty",
    "frequency_penalty", "response_format", "seed", "parallel_tool_calls",
    "reasoning_effort",
)

# Sinais de que o modelo escreveu a chamada de ferramenta como texto.
MARCAS_FERRAMENTA_QUEBRADA = (
    "[Assistant tool call]", "<value#", "<function_calls>", "<invoke name=",
)


def _saude_de(estado, pid):
    saude = estado.setdefault("saude", {})
    s = saude.get(pid)
    if not isinstance(s, dict):
        s = {"pontos": 0, "falhas_seguidas": 0, "castigo_ate": 0,
             "ultimo_erro": "", "ultimo_sucesso": 0}
        saude[pid] = s
    return s


def registrar_saude(prov, sucesso, motivo="", quebrada=False):
    """Atualiza nota/castigo do provedor e grava o estado. Log curto sem
    chaves e sem conteúdo das mensagens (só provedor, resultado, motivo)."""
    agora = time.time()
    with TRAVA:
        estado = ler_estado()
        s = _saude_de(estado, prov["id"])
        if sucesso:
            s["pontos"] = min(20, s.get("pontos", 0) + 2)
            s["falhas_seguidas"] = 0
            s["castigo_ate"] = 0
            s["ultimo_sucesso"] = agora
            resultado = "ok"
        else:
            s["falhas_seguidas"] = s.get("falhas_seguidas", 0) + 1
            castigo = {1: 60, 2: 300}.get(s["falhas_seguidas"], 900)
            if quebrada:
                s["pontos"] = max(-20, s.get("pontos", 0) - 5)
                castigo = max(castigo, 300)
            else:
                s["pontos"] = max(-20, s.get("pontos", 0) - 3)
            s["castigo_ate"] = agora + castigo
            s["ultimo_erro"] = motivo[:120]
            resultado = f"falha ({motivo}) castigo {castigo}s nota {s['pontos']}"
        gravar_estado(estado)
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as arq:
            arq.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} "
                      f"{prov['nome']}: {resultado}\n")
    except OSError:
        pass


def ordem_tentativa(estado, env):
    """Ordem de tentativa dos provedores ligados com chave. Com a troca
    inteligente ligada: nota maior primeiro (desempate = ordem manual) e
    quem está de castigo vai pro fim (só tenta se os outros falharem)."""
    fila = fila_ativa(estado, env)
    if not estado.get("inteligente", True):
        return fila
    agora = time.time()
    saude = estado.get("saude") or {}

    def chave(item):
        i, prov = item
        s = saude.get(prov["id"]) or {}
        de_castigo = 1 if (s.get("castigo_ate") or 0) > agora else 0
        return (de_castigo, -(s.get("pontos") or 0), i)

    return [prov for _, prov in sorted(enumerate(fila), key=chave)]


def _texto_do_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        partes = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                partes.append(item["text"])
        return "".join(partes)
    return ""


def tentar_provedor(prov, chave, pedido):
    """Uma tentativa num provedor. Devolve (ok, dados, motivo, quebrada).
    O upstream é chamado sem streaming (buffer) para dar tempo de
    detectar ferramenta quebrada antes de responder ao OpenCode."""
    corpo = {k: pedido[k] for k in CAMPOS_REPASSADOS if k in pedido}
    corpo["model"] = prov["modelo"]
    corpo["stream"] = False
    for tentativa in range(2):
        req = urllib.request.Request(
            limpar_endereco(prov["endereco"]) + "/chat/completions",
            data=json.dumps(corpo).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {chave}",
                     "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                                   "APIsGratis/1.0"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=FILA_TIMEOUT) as resp:
                bruto = resp.read()
        except urllib.error.HTTPError as e:
            try:
                e.read()
            except OSError:
                pass
            if (e.code == 400 and tentativa == 0
                    and "max_completion_tokens" in corpo):
                corpo["max_tokens"] = corpo.pop("max_completion_tokens")
                continue
            if e.code == 429:
                return False, None, "limite atingido (429)", False
            if e.code in (401, 403):
                return False, None, f"chave recusada ou bloqueada ({e.code})", False
            return False, None, f"erro {e.code} do provedor", False
        except OSError as e:
            if _eh_timeout(e):
                return False, None, f"demorou mais de {FILA_TIMEOUT}s", False
            return False, None, "não conectou", False
        break
    try:
        dados = json.loads(bruto.decode("utf-8", "replace"))
    except ValueError:
        return False, None, "resposta inválida (não é JSON)", False
    choices = dados.get("choices") if isinstance(dados, dict) else None
    if not isinstance(choices, list) or not choices:
        return False, None, "resposta vazia (sem choices)", False
    mensagem = choices[0].get("message") or {}
    tool_calls = mensagem.get("tool_calls")
    texto = _texto_do_content(mensagem.get("content"))
    if any(marca in texto for marca in MARCAS_FERRAMENTA_QUEBRADA):
        return False, None, "ferramenta quebrada (chamada escrita como texto)", True
    if pedido.get("tools") and not tool_calls and not texto.strip():
        return False, None, "resposta vazia sem ferramenta", True
    if not tool_calls and not texto.strip():
        return False, None, "resposta vazia", False
    return True, dados, "", False


def _chunks_sse(dados):
    """Sintetiza o streaming (SSE) a partir da resposta completa."""
    escolha = (dados.get("choices") or [{}])[0]
    mensagem = escolha.get("message") or {}
    base = {"id": dados.get("id") or "chatcmpl-apis-gratis",
            "object": "chat.completion.chunk",
            "created": dados.get("created") or int(time.time()),
            "model": "coder"}

    def chunk(delta, finish=None, usage=None):
        c = dict(base)
        c["choices"] = [{"index": 0, "delta": delta,
                         "finish_reason": finish}]
        if usage is not None:
            c["usage"] = usage
        return f"data: {json.dumps(c, ensure_ascii=False)}\n\n"

    yield chunk({"role": "assistant", "content": ""})
    texto = _texto_do_content(mensagem.get("content"))
    if texto:
        yield chunk({"content": texto})
    tool_calls = mensagem.get("tool_calls") or []
    if tool_calls:
        delta_calls = []
        for i, tc in enumerate(tool_calls):
            funcao = tc.get("function") or {}
            argumentos = funcao.get("arguments")
            if not isinstance(argumentos, str):
                argumentos = json.dumps(argumentos or {}, ensure_ascii=False)
            delta_calls.append({
                "index": i,
                "id": tc.get("id") or f"call_{i}",
                "type": tc.get("type") or "function",
                "function": {"name": funcao.get("name") or "",
                             "arguments": argumentos},
            })
        yield chunk({"tool_calls": delta_calls})
    finish = escolha.get("finish_reason") or (
        "tool_calls" if tool_calls else "stop")
    yield chunk({}, finish=finish)
    if dados.get("usage"):
        c = dict(base)
        c["choices"] = []
        c["usage"] = dados["usage"]
        yield f"data: {json.dumps(c, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


class Proxy(BaseHTTPRequestHandler):
    """Motor inteligente: POST /v1/chat/completions, GET /v1/models."""

    def log_message(self, *args):
        pass  # sem registro de acessos (e nenhuma chave em log)

    def _json(self, dados, status=200):
        corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _autorizado(self):
        esperado = "Bearer " + garantir_master_key()
        return (self.headers.get("Authorization") or "") == esperado

    def do_GET(self):
        rota = urllib.parse.urlparse(self.path).path
        if rota == "/health/liveliness":
            return self._json({"status": "ok"})
        if rota == "/v1/models":
            if not self._autorizado():
                return self._json({"error": {"message": "Chave-mestra "
                    "inválida.", "code": 401}}, 401)
            return self._json({"object": "list", "data": [
                {"id": "coder", "object": "model",
                 "owned_by": "apis-gratis"}]})
        return self._json({"error": {"message": "Não achei isso.",
                                     "code": 404}}, 404)

    def do_POST(self):
        rota = urllib.parse.urlparse(self.path).path
        if rota != "/v1/chat/completions":
            return self._json({"error": {"message": "Não achei isso.",
                                         "code": 404}}, 404)
        if not self._autorizado():
            return self._json({"error": {"message": "Chave-mestra "
                "inválida.", "code": 401}}, 401)
        try:
            tamanho = int(self.headers.get("Content-Length") or 0)
            pedido = json.loads(self.rfile.read(tamanho) or b"{}")
            if not isinstance(pedido, dict):
                raise ValueError
        except (ValueError, OSError):
            return self._json({"error": {"message": "Pedido inválido.",
                                         "code": 400}}, 400)
        estado = ler_estado()
        env = ler_env()
        fila = ordem_tentativa(estado, env)
        if not fila:
            return self._json({"error": {"message":
                "Nenhuma API ligada com chave na fila. Abra o painel "
                "APIs Grátis e cadastre/ligue um provedor.",
                "code": 502}}, 502)
        motivos = []
        for prov in fila:
            chave = limpar_chave(env.get(var_da_chave(prov["id"]), ""))
            ok, dados, motivo, quebrada = tentar_provedor(prov, chave, pedido)
            registrar_saude(prov, ok, motivo, quebrada)
            if not ok:
                motivos.append(f"{prov['nome']}: {motivo}")
                continue
            dados["model"] = "coder"
            if pedido.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for parte in _chunks_sse(dados):
                    self.wfile.write(parte.encode("utf-8"))
                    self.wfile.flush()
                return
            return self._json(dados)
        mensagem = ("Todas as APIs da fila falharam agora. "
                    + " · ".join(motivos))
        return self._json({"error": {"message": mensagem, "code": 502},
                           "mensagem": mensagem}, 502)


def _motor_legado_responde():
    """Motor antigo (LiteLLM de versão anterior) ainda na porta?"""
    for caminho, usar_chave in (("/health/liveliness", False),
                                ("/v1/models", True)):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{PROXY_PORT}{caminho}")
            chave = ler_env().get("LITELLM_MASTER_KEY", "")
            if usar_chave and chave:
                req.add_header("Authorization", f"Bearer {chave}")
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status < 500:
                    return True
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return True
        except OSError:
            continue
    return False


def motor_responde():
    # Só o motor novo conta como ligado. O antigo (LiteLLM) respondendo
    # na porta não pode fingir que está tudo certo: ligar_motor() o
    # substitui, e a página avisa para clicar em "Ligar motor".
    return _MOTOR["servidor"] is not None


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


def achar_binario(nome, *extras):
    caminho = shutil.which(nome)
    if caminho:
        return caminho
    for extra in extras:
        if Path(extra).exists():
            return str(extra)
    return None


def _matar_motor_legado():
    pid = pid_salvo()
    if pid and processo_vivo(pid):
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        for _ in range(40):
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


def ligar_motor():
    if _MOTOR["servidor"] is not None:
        return True, "O motor já estava ligado."
    fila = gerar_configs()
    if not fila:
        return False, ("Adicione pelo menos um provedor ligado com chave "
                       "antes de ligar o motor.")
    garantir_master_key()
    if _motor_legado_responde():
        _matar_motor_legado()  # libera a porta do motor antigo (LiteLLM)
        for _ in range(20):
            if not _motor_legado_responde():
                break
            time.sleep(0.25)
    try:
        servidor = ThreadingHTTPServer(("127.0.0.1", PROXY_PORT), Proxy)
    except OSError:
        return False, (f"A porta {PROXY_PORT} já está ocupada por outro "
                       "programa. Feche o programa que está usando essa "
                       "porta (ou desligue o motor antigo) e tente de novo.")
    servidor.daemon_threads = True
    thread = threading.Thread(target=servidor.serve_forever,
                              name="motor-inteligente", daemon=True)
    thread.start()
    _MOTOR["servidor"] = servidor
    _MOTOR["thread"] = thread
    return True, "Motor ligado! Já pode abrir o OpenCode."


def desligar_motor():
    servidor = _MOTOR["servidor"]
    if servidor is not None:
        _MOTOR["servidor"] = None
        _MOTOR["thread"] = None
        servidor.shutdown()
        servidor.server_close()
    _matar_motor_legado()
    return True, "Motor desligado."


def aplicar_mudanca():
    """Depois de salvar provedores/ordem: regenera as configs. O proxy
    lê o estado a cada pedido, então não precisa reiniciar o motor —
    exceto se quem estiver na porta for o motor antigo (LiteLLM), que
    é trocado pelo proxy inteligente na hora."""
    gerar_configs()
    if _MOTOR["servidor"] is None and _motor_legado_responde():
        ok, msg = ligar_motor()
        if ok:
            return "Salvo e motor inteligente ligado com a fila nova. ✓"
        return f"Salvo, mas o motor não religou: {msg}"
    return "Salvo. ✓"


# ---------------------------------------------------------------------------
# Teste de um provedor (chamada mínima real)
# ---------------------------------------------------------------------------
def _eh_timeout(erro):
    if isinstance(erro, (TimeoutError, socket.timeout)):
        return True
    motivo = getattr(erro, "reason", None)
    if isinstance(motivo, (TimeoutError, socket.timeout)):
        return True
    texto = str(motivo or erro).lower()
    return "timed out" in texto or "timeout" in texto


def testar(endereco, modelo, chave):
    if not chave:
        return False, "Cole a chave primeiro para poder testar."
    corpo = json.dumps({
        "model": modelo,
        "messages": [{"role": "user", "content": "ping"}],
        # Modelos que "pensam" (DeepSeek, Glimmer...) gastam o limite
        # pensando: com teto pequeno a resposta vem vazia/erro (ex.:
        # InferDex pede algumas centenas). 256 cobre sem custar quase nada.
        "max_tokens": 256,
    }).encode("utf-8")
    req = urllib.request.Request(
        limpar_endereco(endereco) + "/chat/completions",
        data=corpo,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {chave}",
                 # Sem isto, proteções anti-robô (ex.: a da Groq) bloqueiam
                 # o teste com 403 mesmo com a chave válida.
                 "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                               "APIsGratis/1.0"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TESTE_TIMEOUT) as resp:
            resp.read()
        return True, "Funcionou! A chave está válida e o modelo respondeu. ✓"
    except urllib.error.HTTPError as e:
        detalhe = ""
        try:
            detalhe = e.read().decode("utf-8", "ignore")[:200]
        except OSError:
            pass
        if e.code == 401:
            return False, ("A chave foi recusada. Confira se copiou a chave "
                           f"inteira, sem espaços. {detalhe}").strip()
        if e.code == 403:
            return False, ("O provedor bloqueou a chamada de teste (403), "
                           "sem dizer que a chave é inválida. Pode ser "
                           "proteção anti-robô ou falta de permissão dessa "
                           "chave para esse modelo.")
        if e.code == 404:
            return False, ("Não achei esse modelo nesse endereço. Confira o "
                           "nome do modelo e o endereço da API.")
        if e.code == 429:
            return False, ("A chave é válida, mas o limite foi atingido por "
                           "agora. Tente de novo mais tarde ou deixe esse "
                           "provedor mais para baixo na fila.")
        return False, f"O provedor respondeu com erro {e.code}. {detalhe}".strip()
    except OSError as e:
        if _eh_timeout(e):
            espera = ("2 minutos" if TESTE_TIMEOUT >= 120
                      else f"{TESTE_TIMEOUT} segundos")
            return False, (
                f"O modelo demorou demais para responder (esperei até "
                f"{espera}). A conexão com o provedor funcionou, então não "
                "parece ser sua internet: tente de novo mais tarde ou deixe "
                "esse provedor mais para baixo na fila.")
        return False, ("Não consegui conectar nesse endereço. Confira o "
                       "endereço da API e sua internet, e tente de novo.")


# ---------------------------------------------------------------------------
# CodeGraph: mapa do código (100% local) que o OpenCode consulta via MCP
#
# O CodeGraph (colbymchenry/codegraph) indexa o projeto numa pasta
# .codegraph/ e o próprio OpenCode lança o servidor MCP dele ao abrir
# (entrada "codegraph" em mcp.servers no opencode.json). O painel só
# instala o programa, faz a ligação com o OpenCode e garante o mapa da
# pasta escolhida antes de abrir. Nada sai do computador; a telemetria
# anônima dele é desligada na instalação.
# ---------------------------------------------------------------------------
CODEGRAPH_INSTALADOR = (
    "curl -fsSL https://raw.githubusercontent.com/colbymchenry/"
    "codegraph/main/install.sh | sh")
CODEGRAPH_TIMEOUT_INSTALAR = 300
CODEGRAPH_TIMEOUT_INIT = 180


def binario_codegraph():
    return achar_binario("codegraph", HOME / ".local" / "bin" / "codegraph")


def _env_codegraph():
    env = dict(os.environ)
    env["PATH"] = (str(HOME / ".local" / "bin") + os.pathsep
                   + str(HOME / ".opencode" / "bin") + os.pathsep
                   + env.get("PATH", ""))
    env["CODEGRAPH_TELEMETRY"] = "0"
    return env


def _resumo_erro(saida, limite=300):
    """Últimas linhas úteis de uma saída de comando, sem códigos de cor,
    para mostrar o erro real sem despejar a tela inteira no painel."""
    texto = re.sub(r"\x1b\[[0-9;]*m", "", saida or "")
    linhas = [linha.strip(" │◇◆●┌└├─╮╯") for linha in texto.splitlines()]
    linhas = [linha for linha in linhas if linha]
    return " ".join(linhas[-3:])[-limite:]


def _rodar_codegraph(argv, timeout, cwd=None):
    """Roda um comando e devolve (ok, resumo_da_saida)."""
    try:
        proc = subprocess.run(argv, cwd=cwd, env=_env_codegraph(),
                              capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"demorou mais de {timeout} segundos e foi interrompido"
    except OSError as e:
        return False, str(e)
    saida = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        return False, _resumo_erro(saida) or f"código de erro {proc.returncode}"
    return True, _resumo_erro(saida)


def codegraph_configurado():
    """A entrada MCP do CodeGraph já está na config do OpenCode?"""
    for nome in ("opencode.json", "opencode.jsonc"):
        arquivo = HOME / ".config" / "opencode" / nome
        try:
            dados = json.loads(arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        servidores = ((dados.get("mcp") or {}).get("servers")
                      if isinstance(dados, dict) else None)
        if isinstance(servidores, dict) and "codegraph" in servidores:
            return True
    return False


def estado_codegraph(estado=None):
    estado = estado if estado is not None else ler_estado()
    pasta = (estado.get("pasta_projeto") or "").strip()
    return {
        "instalado": bool(binario_codegraph()),
        "configurado": codegraph_configurado(),
        "ativado": bool(estado.get("codegraph")),
        "mapa_na_pasta": bool(pasta) and (Path(pasta) / ".codegraph").is_dir(),
    }


def criar_mapa_codegraph(pasta):
    """Cria o mapa (.codegraph) da pasta. Devolve (ok, mensagem)."""
    binario = binario_codegraph()
    if not binario:
        return False, "o CodeGraph não está instalado"
    ok, detalhe = _rodar_codegraph(
        [binario, "init", "--yes", str(pasta)],
        CODEGRAPH_TIMEOUT_INIT, cwd=pasta)
    if ok and (Path(pasta) / ".codegraph").is_dir():
        return True, "mapa do código criado ✓"
    return False, detalhe or "o mapa não foi criado"


def instalar_codegraph():
    """Botão Instalar/Ativar: instala o programa (se faltar), liga no
    OpenCode e já cria o mapa da pasta escolhida, se houver."""
    if not binario_codegraph():
        ok, detalhe = _rodar_codegraph(
            ["bash", "-lc", CODEGRAPH_INSTALADOR],
            CODEGRAPH_TIMEOUT_INSTALAR)
        if not ok or not binario_codegraph():
            return False, ("Não consegui instalar o CodeGraph. O erro foi: "
                           f"{detalhe}. Confira sua internet e tente de "
                           "novo — nada mudou no resto do painel.")
    binario = binario_codegraph()
    ok, detalhe = _rodar_codegraph(
        [binario, "install", "--target=opencode", "--location=global",
         "--yes"], 120)
    if not ok:
        return False, ("O CodeGraph instalou, mas não consegui ligar ele "
                       f"no OpenCode. O erro foi: {detalhe}. Tente de novo "
                       "pelo botão.")
    _rodar_codegraph([binario, "telemetry", "off"], 30)
    estado = ler_estado()
    estado["codegraph"] = True
    gravar_estado(estado)
    # A config do OpenCode acabou de ganhar a entrada do CodeGraph;
    # regenerar a nossa parte preservando essa entrada (merge).
    gerar_configs()
    pasta = (estado.get("pasta_projeto") or "").strip()
    if pasta and Path(pasta).is_dir() \
            and not (Path(pasta) / ".codegraph").is_dir():
        ok_mapa, detalhe_mapa = criar_mapa_codegraph(pasta)
        if ok_mapa:
            return True, ("CodeGraph instalado e ligado no OpenCode ✓ "
                          "E o mapa da sua pasta já foi criado. É só "
                          "abrir o OpenCode.")
        return True, ("CodeGraph instalado e ligado no OpenCode ✓ "
                      f"O mapa da pasta ainda não foi criado ({detalhe_mapa}), "
                      "mas o painel tenta de novo ao abrir o OpenCode.")
    return True, ("CodeGraph instalado e ligado no OpenCode ✓ "
                  "Ao abrir o OpenCode, o painel cria o mapa da pasta "
                  "do projeto sozinho.")


# ---------------------------------------------------------------------------
# Pasta do projeto e abertura do OpenCode
# ---------------------------------------------------------------------------
def listar_pastas(caminho):
    base = Path(caminho).expanduser() if caminho else HOME
    if not base.is_dir():
        base = HOME
    pastas = []
    try:
        for item in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if item.is_dir() and not item.name.startswith("."):
                pastas.append({"nome": item.name, "caminho": str(item)})
    except OSError:
        pass
    atalhos = []
    for nome in ("", "Documentos", "Documents", "Área de Trabalho",
                 "Desktop", "projetos", "Projetos"):
        alvo = HOME / nome if nome else HOME
        if alvo.is_dir():
            atalhos.append({"nome": nome or "Início (home)",
                            "caminho": str(alvo)})
    pai = str(base.parent) if base.parent != base else ""
    return {"atual": str(base), "pai": pai, "pastas": pastas,
            "atalhos": atalhos}


def comando_opencode(pasta):
    """Comando que entra na pasta (mesmo com espaços), lê a chave-mestra
    do .env sem mostrá-la e abre o OpenCode usando a fila do painel."""
    return (
        f"cd {shlex.quote(str(pasta))} || exit 1; "
        "export LITELLM_MASTER_KEY=\"$(grep '^LITELLM_MASTER_KEY=' "
        "\"$HOME/.config/apis-gratis/.env\" | cut -d= -f2-)\"; "
        "export OPENCODE_CONFIG=\"$HOME/.config/apis-gratis/opencode.json\"; "
        "unset OPENCODE_CONFIG_CONTENT; "
        "export PATH=\"$HOME/.opencode/bin:$HOME/.local/bin:$PATH\"; "
        # O modelo já vem do opencode.json gerado pelo painel; a versão
        # atual do OpenCode não aceita mais a opção --model. O
        # --standalone usa servidor próprio, sem depender do serviço em
        # segundo plano. Se fechar com erro, o terminal fica aberto
        # mostrando a mensagem em vez de sumir sem explicação.
        "opencode --standalone; codigo=$?; "
        "if [ $codigo -ne 0 ]; then echo; "
        "echo \"O OpenCode fechou com erro (codigo $codigo).\"; "
        "echo \"Tire uma foto desta tela e mande para o Muse.\"; "
        "read -r -p \"Aperte Enter para fechar...\" _; fi"
    )


def abrir_opencode():
    estado = ler_estado()
    pasta = (estado.get("pasta_projeto") or "").strip()
    if not pasta:
        return False, ("Escolha primeiro a pasta do seu projeto aqui no "
                       "painel (botão \"Escolher pasta\"). Assim o OpenCode "
                       "abre no lugar certo."), None
    if not Path(pasta).is_dir():
        return False, (f"A pasta escolhida não existe mais: {pasta}. "
                       "Escolha outra pasta aqui no painel."), None
    if not fila_ativa(estado, ler_env()):
        return False, ("Adicione pelo menos um provedor ligado com chave "
                       "antes de abrir o OpenCode."), None
    if not achar_binario("opencode", HOME / ".opencode" / "bin" / "opencode",
                         HOME / ".local" / "bin" / "opencode"):
        return False, ("O OpenCode ainda não está instalado. Rode o "
                       "instalador de novo (comando no README)."), None
    gerar_configs()
    if not motor_responde():
        ok, msg = ligar_motor()
        if not ok:
            return False, f"Não consegui ligar o motor antes de abrir: {msg}", None
    # CodeGraph ativado e pasta ainda sem mapa: cria antes de abrir.
    # Se falhar, avisa mas abre mesmo assim — mapa é ajuda, não trava.
    aviso_codegraph = ""
    if estado.get("codegraph") and binario_codegraph() \
            and not (Path(pasta) / ".codegraph").is_dir():
        ok_mapa, detalhe_mapa = criar_mapa_codegraph(pasta)
        aviso_codegraph = (
            " 🗺️ Mapa do código criado para esta pasta."
            if ok_mapa else
            f" ⚠️ Não consegui criar o mapa do CodeGraph ({detalhe_mapa}); "
            "o OpenCode abriu sem ele desta vez.")
    comando = comando_opencode(pasta)
    env = dict(os.environ)
    env["PATH"] = (str(HOME / ".local" / "bin") + os.pathsep
                   + str(HOME / ".opencode" / "bin") + os.pathsep
                   + env.get("PATH", ""))
    terminais = [
        ("gnome-terminal", ["gnome-terminal",
                            f"--working-directory={pasta}",
                            "--", "bash", "-lc", comando]),
        ("konsole", ["konsole", "--workdir", pasta,
                     "-e", "bash", "-lc", comando]),
        ("xfce4-terminal", ["xfce4-terminal",
                            f"--working-directory={pasta}",
                            "-e", f"bash -lc {shlex.quote(comando)}"]),
        ("xterm", ["xterm", "-e", "bash", "-lc", comando]),
    ]
    for nome_term, argv in terminais:
        if shutil.which(nome_term):
            try:
                subprocess.Popen(argv, env=env, cwd=pasta,
                                 start_new_session=True,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return True, (f"Abrindo o OpenCode em {pasta}…"
                              f"{aviso_codegraph}"), comando
            except OSError:
                continue
    return False, ("Não achei um terminal para abrir automaticamente. "
                   "Copie o comando abaixo e cole num terminal:"
                   f"{aviso_codegraph}"), comando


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
  .sub { color:#94a3b8; margin: 0 0 20px; font-size: 16px; line-height:1.5; }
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
  .cinza { background:#334155; color:#e2e8f0; }
  .grande { font-size:19px; padding:16px 26px; width:100%; }
  .linha { display:flex; gap:12px; flex-wrap:wrap; align-items:center; }
  label { display:block; font-size:14px; color:#cbd5e1; margin:12px 0 6px; font-weight:600; }
  input[type=text], input[type=password] {
    width:100%; padding:12px; border-radius:10px; border:1px solid #475569;
    background:#0f172a; color:#e2e8f0; font-size:16px; }
  .salva { color:#4ade80; font-size:14px; margin-top:6px; }
  .saude { font-size:14px; margin-top:6px; color:#94a3b8; }
  .saude.boa { color:#4ade80; } .saude.ruim { color:#fbbf24; }
  .cabeca { display:flex; align-items:flex-start; gap:12px; }
  .cabeca h2 { flex:1; }
  .setas button { padding:8px 12px; font-size:18px; }
  .alca { cursor:grab; font-size:22px; color:#94a3b8; padding:2px 6px;
          user-select:none; touch-action:none; }
  .alca:active { cursor:grabbing; }
  .arrastando { opacity:.45; border-color:#38bdf8; }
  .liga { display:flex; align-items:center; gap:8px; font-size:16px; font-weight:600;
          margin:0; cursor:pointer; }
  .liga input { width:22px; height:22px; accent-color:#22c55e; }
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
  .vazio { border:2px dashed #475569; border-radius:16px; padding:28px 20px;
           text-align:center; color:#94a3b8; line-height:1.6; margin:16px 0; }
  .rodape { color:#64748b; font-size:14px; text-align:center; margin-top:28px; line-height:1.6; }
</style>
</head>
<body>
<div class="wrap">
  <h1>🚀 APIs Grátis</h1>
  <p class="sub">Cadastre suas APIs, coloque na ordem que quiser e programe no
     OpenCode. Se uma bater o limite ou demorar, a próxima da fila assume sozinha.</p>

  <div class="card">
    <h2>Motor</h2>
    <p class="desc">É ele que recebe os pedidos do OpenCode e distribui entre
       as APIs da sua fila. Precisa estar ligado para programar — o botão
       “Abrir OpenCode” liga sozinho se precisar.</p>
    <div class="status">
      <div class="bolinha" id="bolinha"></div>
      <strong id="statusTexto">Verificando…</strong>
      <span id="filaTexto" style="color:#94a3b8"></span>
    </div>
    <div class="linha" style="margin-top:14px">
      <button class="verde" id="btnLigar">Ligar motor</button>
      <button class="vermelho" id="btnDesligar">Desligar motor</button>
    </div>
    <label class="liga" style="margin-top:16px">
      <input type="checkbox" id="chkInteligente" checked>
      🧠 Troca inteligente de APIs</label>
    <p class="desc" style="margin-top:6px">Ligado: quem responde bem sobe
       na fila; quem dá erro, bate o limite, demora ou quebra a ferramenta
       desce e fica de castigo por um tempo. Desligado: vale só a ordem
       que você montou arrastando.</p>
    <div class="msg" id="msgMotor"></div>
  </div>

  <div class="card">
    <h2>Suas APIs (a fila)</h2>
    <p class="desc">A ordem importa: a primeira é a principal; se ela falhar,
       a segunda assume, e assim por diante. Arraste pelo ☰ para mudar a
       ordem (ou use as setinhas ↑ ↓). Com a 🧠 troca inteligente ligada,
       os cartões sobem e descem sozinhos conforme a nota de cada uma —
       as melhores vão pro topo e quem está de castigo vai pro fim.
       Só entram na fila as ligadas e com chave salva.</p>
    <div id="lista"></div>
    <div id="formNovo" style="display:none">
      <label>Nome (para você reconhecer)</label>
      <input type="text" id="novoNome" placeholder="Ex.: OpenRouter">
      <label>Endereço da API</label>
      <input type="text" id="novoEndereco" placeholder="Ex.: https://openrouter.ai/api/v1">
      <label>Modelo</label>
      <input type="text" id="novoModelo" placeholder="Ex.: openrouter/free">
      <label>Chave (cole só aqui, nunca no chat)</label>
      <input type="password" id="novoChave" placeholder="Cole a chave aqui" autocomplete="off">
      <div class="linha" style="margin-top:16px">
        <button class="verde" id="btnAdicionarConfirmar">Adicionar à fila</button>
        <button class="cinza" id="btnAdicionarCancelar">Cancelar</button>
      </div>
      <div class="msg" id="msgNovo"></div>
    </div>
    <button class="azul grande" id="btnAdicionar" style="margin-top:8px">+ Adicionar provedor</button>
  </div>

  <div class="card">
    <h2>Pasta do projeto</h2>
    <p class="desc">O OpenCode abre dentro desta pasta, já no seu projeto.</p>
    <p id="pastaAtual" style="font-size:16px">Nenhuma pasta escolhida ainda.</p>
    <div class="linha">
      <button class="cinza" id="btnEscolherPasta">📂 Escolher pasta</button>
    </div>
    <div id="seletorPasta" style="display:none">
      <div class="linha" id="atalhosPasta" style="margin-top:14px"></div>
      <p style="margin:14px 0 0">Você está em: <strong id="pastaNavegando"></strong></p>
      <div class="pasta-lista" id="listaPastas"></div>
      <div class="linha" style="margin-top:14px">
        <button class="verde" id="btnUsarPasta">✅ Usar esta pasta</button>
        <button class="cinza" id="btnFecharSeletor">Cancelar</button>
      </div>
      <label>Ou digite o caminho da pasta</label>
      <input type="text" id="pastaDigitada" placeholder="Ex.: /home/voce/meu-projeto">
      <div class="linha" style="margin-top:10px">
        <button class="cinza" id="btnUsarDigitada">Usar o caminho digitado</button>
      </div>
    </div>
    <div class="msg" id="msgPasta"></div>
  </div>

  <div class="card">
    <h2>🗺️ CodeGraph — mapa do código</h2>
    <p class="desc">Cria um mapa do seu projeto (onde cada função está e
       como tudo se conecta) para o OpenCode achar as coisas sem abrir
       arquivo por arquivo — gasta menos das suas APIs. É 100% local:
       nada sai do seu computador. Depois de ativar, o painel cria o
       mapa da pasta do projeto sozinho ao abrir o OpenCode.</p>
    <div class="status">
      <div class="bolinha" id="bolinhaCodegraph"></div>
      <strong id="statusCodegraph">Verificando…</strong>
    </div>
    <div class="linha" style="margin-top:14px">
      <button class="azul" id="btnCodegraph">Instalar e ativar</button>
    </div>
    <div class="msg" id="msgCodegraph"></div>
  </div>

  <button class="verde grande" id="btnAbrir">▶ Abrir OpenCode</button>
  <div class="msg" id="msgAbrir"></div>
  <code class="cmd" id="comandoManual" style="display:none"></code>

  <p class="rodape">Suas chaves ficam só no seu computador
     (~/.config/apis-gratis/.env). Nunca cole uma chave em chat, site ou
     mensagem — chave é como senha.</p>
</div>

<script>
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

async function api(caminho, corpo) {
  const r = await fetch(caminho, corpo === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(corpo),
  });
  return r.json();
}

function mostrarMsg(id, r) {
  const el = $(id);
  el.textContent = r.mensagem || "";
  el.className = "msg " + (r.ok ? "ok" : "erro");
}

let pastaNavegando = "";

async function atualizarStatus() {
  try {
    const s = await api("/api/estado");
    $("bolinha").className = "bolinha " + (s.motor ? "on" : "off");
    $("statusTexto").textContent = s.motor ? "Motor ligado ✓"
      : s.motor_legado
        ? "Motor antigo ligado — clique em Ligar motor para trocar pelo novo"
        : "Motor desligado";
    $("filaTexto").textContent = s.na_fila === 1
      ? "1 API na fila" : s.na_fila + " APIs na fila";
    $("btnLigar").disabled = s.motor;
    $("btnDesligar").disabled = !s.motor && !s.motor_legado;
    $("chkInteligente").checked = s.inteligente !== false;
    $("pastaAtual").innerHTML = s.pasta_projeto
      ? "Pasta escolhida: <strong>" + esc(s.pasta_projeto) + "</strong>"
      : "Nenhuma pasta escolhida ainda.";
    const cg = s.codegraph || {};
    const cgPronto = cg.instalado && cg.configurado && cg.ativado;
    $("bolinhaCodegraph").className = "bolinha " + (cgPronto ? "on" : "off");
    $("statusCodegraph").textContent = !cg.instalado
      ? "Ainda não instalado"
      : cgPronto
        ? (cg.mapa_na_pasta
            ? "Ativado ✓ — mapa da pasta pronto"
            : "Ativado ✓ — o mapa é criado ao abrir o OpenCode")
        : "Instalado, mas ainda não ativado neste painel";
    $("btnCodegraph").textContent = cgPronto
      ? "Reinstalar / reparar" : "Instalar e ativar";
    return s;
  } catch (e) {
    $("statusTexto").textContent = "Não consegui falar com o painel";
  }
}

function seloSaude(p) {
  const s = p.saude || {};
  const nota = s.pontos ?? 0;
  if (s.castigo_ate && s.castigo_ate * 1000 > Date.now()) {
    const hora = new Date(s.castigo_ate * 1000)
      .toLocaleTimeString("pt-BR", {hour: "2-digit", minute: "2-digit"});
    return `<div class="saude ruim">😴 De castigo até ${hora} (nota ${nota})` +
      (s.ultimo_erro ? ` — último erro: ${esc(s.ultimo_erro)}` : "") + `</div>`;
  }
  if (nota < 0 || s.ultimo_erro) {
    return `<div class="saude ruim">⚠️ Nota ${nota}` +
      (s.ultimo_erro ? ` — último erro: ${esc(s.ultimo_erro)}` : "") + `</div>`;
  }
  return `<div class="saude boa">✅ Funcionando bem (nota ${nota})</div>`;
}

function cardProvedor(p, posicao, total) {
  const div = document.createElement("div");
  div.className = "card"; div.dataset.id = p.id;
  const salva = p.tem_chave
    ? `<div class="salva">🔑 Chave salva ✓ (termina em …${esc(p.chave_final)}) — deixe o campo vazio para manter</div>` : "";
  div.innerHTML = `
    <div class="cabeca">
      <span class="alca" title="Arraste para mudar a ordem">☰</span>
      <h2><span class="pos">${posicao}º da fila</span> ${esc(p.nome)}</h2>
      <div class="setas linha">
        <button class="cinza" data-acao="subir" ${posicao === 1 ? "disabled" : ""}>↑</button>
        <button class="cinza" data-acao="descer" ${posicao === total ? "disabled" : ""}>↓</button>
      </div>
    </div>
    <label class="liga"><input type="checkbox" class="f-ligado" ${p.ligado ? "checked" : ""}>
      Ligado (entra na fila)</label>
    <label>Nome</label>
    <input type="text" class="f-nome" value="${esc(p.nome)}">
    <label>Endereço da API</label>
    <input type="text" class="f-endereco" value="${esc(p.endereco)}">
    <label>Modelo</label>
    <input type="text" class="f-modelo" value="${esc(p.modelo)}">
    <label>Chave</label>
    <input type="password" class="f-chave" placeholder="Cole aqui só para trocar a chave" autocomplete="off">
    ${salva}
    ${seloSaude(p)}
    <div class="linha" style="margin-top:16px">
      <button class="verde" data-acao="salvar">Salvar</button>
      <button class="azul" data-acao="testar">Testar</button>
      <button class="cinza" data-acao="excluir">Excluir</button>
    </div>
    <div class="msg"></div>`;

  const msg = div.querySelector(".msg");
  const lerForm = () => ({
    nome: div.querySelector(".f-nome").value,
    endereco: div.querySelector(".f-endereco").value,
    modelo: div.querySelector(".f-modelo").value,
    ligado: div.querySelector(".f-ligado").checked,
    chave: div.querySelector(".f-chave").value,
  });

  div.querySelector('[data-acao="salvar"]').onclick = async (ev) => {
    const btn = ev.target;
    const btnTestar = div.querySelector('[data-acao="testar"]');
    btn.disabled = true; btn.textContent = "Testando… até 45s";
    btnTestar.disabled = true;
    msg.textContent = "Testando antes de salvar — só entra se passar.";
    msg.className = "msg";
    const r = await api("/api/provedores/" + p.id, lerForm());
    msg.textContent = r.mensagem; msg.className = "msg " + (r.ok ? "ok" : "erro");
    if (r.ok) carregar();
    btn.disabled = false; btn.textContent = "Salvar";
    btnTestar.disabled = false;
  };
  div.querySelector('[data-acao="testar"]').onclick = async (ev) => {
    const btn = ev.target;
    const btnSalvar = div.querySelector('[data-acao="salvar"]');
    btn.disabled = true; btn.textContent = "Testando… até 45s";
    btnSalvar.disabled = true;
    msg.textContent = ""; msg.className = "msg";
    try {
      const r = await api("/api/provedores/" + p.id + "/testar", lerForm());
      msg.textContent = r.mensagem; msg.className = "msg " + (r.ok ? "ok" : "erro");
    } catch (e) {
      msg.textContent = "Erro ao testar."; msg.className = "msg erro";
    }
    btn.disabled = false; btn.textContent = "Testar";
    btnSalvar.disabled = false;
  };
  div.querySelector('[data-acao="excluir"]').onclick = async () => {
    if (!confirm("Excluir " + p.nome + " da fila? A chave salva dele também será apagada.")) return;
    const r = await api("/api/provedores/" + p.id + "/excluir", {});
    if (r.ok) carregar();
    else { msg.textContent = r.mensagem; msg.className = "msg erro"; }
  };
  for (const direcao of ["subir", "descer"]) {
    div.querySelector(`[data-acao="${direcao}"]`).onclick = async () => {
      await api("/api/provedores/" + p.id, {...lerForm(), sem_teste: true});
      await api("/api/provedores/" + p.id + "/mover", {direcao});
      carregar();
    };
  }
  div.querySelector(".f-ligado").onchange = async () => {
    const r = await api("/api/provedores/" + p.id,
                        {...lerForm(), sem_teste: true});
    msg.textContent = r.mensagem; msg.className = "msg " + (r.ok ? "ok" : "erro");
    atualizarStatus();
  };
  const alca = div.querySelector(".alca");
  alca.addEventListener("mousedown", () => { div.draggable = true; });
  alca.addEventListener("touchstart", () => { div.draggable = true; },
    {passive: true});
  div.addEventListener("dragstart", (ev) => {
    div.classList.add("arrastando");
    ev.dataTransfer.effectAllowed = "move";
    ev.dataTransfer.setData("text/plain", p.id);
  });
  div.addEventListener("dragend", async () => {
    div.classList.remove("arrastando");
    div.draggable = false;
    renumerar();
    const ids = [...document.querySelectorAll("#lista > .card")]
      .map((c) => c.dataset.id);
    const r = await api("/api/ordem", {ids});
    if (!r.ok) { msg.textContent = r.mensagem; msg.className = "msg erro"; }
    carregar();
  });
  return div;
}

async function carregar() {
  const s = await atualizarStatus();
  const lista = $("lista");
  lista.innerHTML = "";
  if (!s || !s.provedores.length) {
    lista.innerHTML = `<div class="vazio">Nenhum provedor cadastrado ainda.<br>
      Clique em <strong>+ Adicionar provedor</strong> e cadastre a primeira API
      com nome, endereço, modelo e chave.</div>`;
    return;
  }
  let exibidos = s.provedores.map((p, i) => ({p, manual: i}));
  if (s.inteligente !== false) {
    const agora = Date.now() / 1000;
    exibidos.sort((a, b) => {
      const sa = a.p.saude || {}, sb = b.p.saude || {};
      const castigoA = (sa.castigo_ate || 0) > agora ? 1 : 0;
      const castigoB = (sb.castigo_ate || 0) > agora ? 1 : 0;
      if (castigoA !== castigoB) return castigoA - castigoB;
      const nota = (sb.pontos || 0) - (sa.pontos || 0);
      return nota !== 0 ? nota : a.manual - b.manual;
    });
  }
  exibidos.forEach(({p}, i) =>
    lista.appendChild(cardProvedor(p, i + 1, exibidos.length)));
}

// Com a troca inteligente ligada, os cartões se reordenam sozinhos
// conforme as notas mudam — sem atrapalhar quem está digitando.
setInterval(async () => {
  const ativo = document.activeElement;
  if (ativo && (ativo.tagName === "INPUT" || ativo.tagName === "TEXTAREA"))
    return;
  if (document.querySelector(".arrastando")) return;
  try {
    const s = await api("/api/estado");
    if (!s || s.inteligente === false) return;
    const assinatura = s.provedores
      .map((p) => p.id + ":" + ((p.saude || {}).pontos || 0) + ":" +
        (((p.saude || {}).castigo_ate || 0) > Date.now() / 1000 ? 1 : 0))
      .join(",");
    if (window._assinaturaSaude && window._assinaturaSaude !== assinatura)
      carregar();
    window._assinaturaSaude = assinatura;
  } catch (e) { /* painel fora do ar: tenta de novo no próximo ciclo */ }
}, 10000);

function renumerar() {
  const cards = [...document.querySelectorAll("#lista > .card")];
  cards.forEach((c, i) => {
    c.querySelector(".pos").textContent = (i + 1) + "º da fila";
    c.querySelector('[data-acao="subir"]').disabled = i === 0;
    c.querySelector('[data-acao="descer"]').disabled = i === cards.length - 1;
  });
}

$("lista").addEventListener("dragover", (ev) => {
  ev.preventDefault();
  const arrastando = document.querySelector(".arrastando");
  if (!arrastando) return;
  const depois = [...document.querySelectorAll("#lista > .card:not(.arrastando)")]
    .find((c) => {
      const r = c.getBoundingClientRect();
      return ev.clientY < r.top + r.height / 2;
    });
  if (depois) $("lista").insertBefore(arrastando, depois);
  else $("lista").appendChild(arrastando);
  renumerar();
});

$("btnAdicionar").onclick = () => {
  $("formNovo").style.display = "block";
  $("btnAdicionar").style.display = "none";
  $("novoNome").focus();
};
$("btnAdicionarCancelar").onclick = () => {
  $("formNovo").style.display = "none";
  $("btnAdicionar").style.display = "block";
};
$("btnAdicionarConfirmar").onclick = async (ev) => {
  ev.target.disabled = true; ev.target.textContent = "Testando…";
  mostrarMsg("msgNovo", {ok: true,
    mensagem: "Testando antes de adicionar — só entra na fila se passar."});
  const r = await api("/api/provedores", {
    nome: $("novoNome").value,
    endereco: $("novoEndereco").value,
    modelo: $("novoModelo").value,
    chave: $("novoChave").value,
    ligado: true,
  });
  mostrarMsg("msgNovo", r);
  ev.target.disabled = false; ev.target.textContent = "Adicionar à fila";
  if (r.ok) {
    $("novoNome").value = $("novoEndereco").value =
      $("novoModelo").value = $("novoChave").value = "";
    $("formNovo").style.display = "none";
    $("btnAdicionar").style.display = "block";
    carregar();
  }
};

$("btnLigar").onclick = async (ev) => {
  ev.target.disabled = true; ev.target.textContent = "Ligando…";
  mostrarMsg("msgMotor", await api("/api/motor", {acao: "ligar"}));
  ev.target.textContent = "Ligar motor";
  atualizarStatus();
};
$("btnDesligar").onclick = async () => {
  mostrarMsg("msgMotor", await api("/api/motor", {acao: "desligar"}));
  atualizarStatus();
};
$("chkInteligente").onchange = async (ev) => {
  mostrarMsg("msgMotor",
    await api("/api/inteligente", {ligado: ev.target.checked}));
};

async function navegarPasta(caminho) {
  const r = await api("/api/pastas?caminho=" + encodeURIComponent(caminho || ""));
  pastaNavegando = r.atual;
  $("pastaNavegando").textContent = r.atual;
  const atalhos = $("atalhosPasta");
  atalhos.innerHTML = "";
  for (const a of r.atalhos) {
    const b = document.createElement("button");
    b.className = "cinza atalho"; b.textContent = a.nome;
    b.onclick = () => navegarPasta(a.caminho);
    atalhos.appendChild(b);
  }
  const lista = $("listaPastas");
  lista.innerHTML = "";
  if (r.pai) {
    const b = document.createElement("button");
    b.className = "pasta-item"; b.textContent = "⬆ Voltar (pasta acima)";
    b.onclick = () => navegarPasta(r.pai);
    lista.appendChild(b);
  }
  for (const p of r.pastas) {
    const b = document.createElement("button");
    b.className = "pasta-item"; b.textContent = "📁 " + p.nome;
    b.onclick = () => navegarPasta(p.caminho);
    lista.appendChild(b);
  }
  if (!r.pastas.length) {
    const d = document.createElement("div");
    d.className = "pasta-item"; d.textContent = "(nenhuma subpasta aqui)";
    lista.appendChild(d);
  }
}

$("btnEscolherPasta").onclick = () => {
  $("seletorPasta").style.display = "block";
  navegarPasta("");
};
$("btnFecharSeletor").onclick = () => { $("seletorPasta").style.display = "none"; };
async function usarPasta(caminho) {
  const r = await api("/api/pasta", {caminho});
  mostrarMsg("msgPasta", r);
  if (r.ok) { $("seletorPasta").style.display = "none"; atualizarStatus(); }
}
$("btnUsarPasta").onclick = () => usarPasta(pastaNavegando);
$("btnUsarDigitada").onclick = () => usarPasta($("pastaDigitada").value);

$("btnCodegraph").onclick = async (ev) => {
  ev.target.disabled = true;
  ev.target.textContent = "Instalando… pode levar 1 a 2 minutos";
  mostrarMsg("msgCodegraph", {ok: true,
    mensagem: "Baixando e ligando o CodeGraph no OpenCode. Não feche esta página."});
  try {
    mostrarMsg("msgCodegraph", await api("/api/codegraph/instalar", {}));
  } catch (e) {
    mostrarMsg("msgCodegraph", {ok: false,
      mensagem: "A instalação não respondeu. Tente de novo pelo botão."});
  }
  ev.target.disabled = false;
  atualizarStatus();
};

$("btnAbrir").onclick = async (ev) => {
  ev.target.disabled = true; ev.target.textContent = "Abrindo… (se precisar criar o mapa, leva um pouco)";
  const r = await api("/api/abrir-opencode", {});
  mostrarMsg("msgAbrir", r);
  const cmd = $("comandoManual");
  if (!r.ok && r.comando) { cmd.textContent = r.comando; cmd.style.display = "block"; }
  else cmd.style.display = "none";
  ev.target.disabled = false; ev.target.textContent = "▶ Abrir OpenCode";
  atualizarStatus();
};

carregar();
setInterval(atualizarStatus, 5000);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Servidor HTTP local
# ---------------------------------------------------------------------------
def estado_publico():
    estado = ler_estado()
    env = ler_env()
    provedores = []
    for prov in estado["provedores"]:
        chave = env.get(var_da_chave(prov["id"]), "")
        provedores.append({
            "id": prov["id"], "nome": prov["nome"],
            "endereco": prov["endereco"], "modelo": prov["modelo"],
            "ligado": bool(prov.get("ligado")),
            "tem_chave": bool(chave.strip()),
            "chave_final": limpar_chave(chave)[-4:] if limpar_chave(chave) else "",
            "saude": (estado.get("saude") or {}).get(prov["id"]) or {
                "pontos": 0, "falhas_seguidas": 0, "castigo_ate": 0,
                "ultimo_erro": "", "ultimo_sucesso": 0},
        })
    return {
        "ok": True,
        "provedores": provedores,
        "pasta_projeto": estado.get("pasta_projeto", ""),
        "inteligente": bool(estado.get("inteligente", True)),
        "motor": motor_responde(),
        "motor_legado": (not motor_responde()) and _motor_legado_responde(),
        "na_fila": len(fila_ativa(estado, env)),
        "codegraph": estado_codegraph(estado),
    }


def achar_provedor(estado, pid):
    for prov in estado["provedores"]:
        if prov["id"] == pid:
            return prov
    return None


class Painel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # sem registro de acessos (e nenhuma chave em log)

    def responder_json(self, dados, status=200):
        corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self.host_ok():
            return self.responder_json({"ok": False, "mensagem": "Acesso negado."}, 403)
        rota = urllib.parse.urlparse(self.path)
        if rota.path == "/":
            corpo = PAGINA.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
        elif rota.path == "/api/estado":
            self.responder_json(estado_publico())
        elif rota.path == "/api/pastas":
            caminho = urllib.parse.parse_qs(rota.query).get("caminho", [""])[0]
            self.responder_json({"ok": True, **listar_pastas(caminho)})
        else:
            self.responder_json({"ok": False, "mensagem": "Não achei isso."}, 404)

    def do_POST(self):
        if not self.host_ok():
            return self.responder_json({"ok": False, "mensagem": "Acesso negado."}, 403)
        try:
            tamanho = int(self.headers.get("Content-Length") or 0)
            dados = json.loads(self.rfile.read(tamanho) or b"{}")
            if not isinstance(dados, dict):
                raise ValueError
        except (ValueError, OSError):
            return self.responder_json(
                {"ok": False, "mensagem": "Pedido inválido."}, 400)
        rota = urllib.parse.urlparse(self.path).path
        with TRAVA:
            try:
                self.tratar_post(rota, dados)
            except Exception:
                self.responder_json(
                    {"ok": False,
                     "mensagem": "Algo deu errado no painel. Tente de novo."},
                    500)

    def tratar_post(self, rota, dados):
        # Adicionar provedor
        if rota == "/api/provedores":
            limpo, erro = validar_provedor(dados)
            if erro:
                return self.responder_json({"ok": False, "mensagem": erro})
            chave_nova = limpar_chave(dados.get("chave"))
            ok_teste, msg_teste = testar(
                limpo["endereco"], limpo["modelo"], chave_nova)
            if not ok_teste:
                return self.responder_json(
                    {"ok": False,
                     "mensagem": f"Não adicionei: o teste falhou. {msg_teste} "
                                 "Corrija e tente de novo — ele continua "
                                 "aqui na tela, fora da fila."})
            estado = ler_estado()
            pid = secrets.token_hex(4)
            estado["provedores"].append({
                "id": pid, **limpo,
                "ligado": bool(dados.get("ligado", True)),
            })
            chave = limpar_chave(dados.get("chave"))
            if chave:
                gravar_env({var_da_chave(pid): chave})
            gravar_estado(estado)
            msg = aplicar_mudanca()
            return self.responder_json(
                {"ok": True, "id": pid,
                 "mensagem": f"{limpo['nome']} adicionado à fila. {msg}"})

        if rota == "/api/ordem":
            estado = ler_estado()
            ids = dados.get("ids") or []
            atuais = [p["id"] for p in estado["provedores"]]
            if sorted(ids) != sorted(atuais) or len(ids) != len(atuais):
                return self.responder_json(
                    {"ok": False,
                     "mensagem": "A lista mudou. Recarregue a página e tente de novo."})
            por_id = {p["id"]: p for p in estado["provedores"]}
            estado["provedores"] = [por_id[i] for i in ids]
            gravar_estado(estado)
            msg = aplicar_mudanca()
            return self.responder_json({"ok": True, "mensagem": msg})

        m = re.fullmatch(r"/api/provedores/([a-f0-9]+)(?:/(excluir|mover|testar))?", rota)
        if m:
            pid, acao = m.group(1), m.group(2)
            estado = ler_estado()
            prov = achar_provedor(estado, pid)
            if not prov:
                return self.responder_json(
                    {"ok": False, "mensagem": "Provedor não encontrado."}, 404)
            if acao == "testar":
                limpo, erro = validar_provedor(dados)
                if erro:
                    return self.responder_json({"ok": False, "mensagem": erro})
                chave = limpar_chave(dados.get("chave")) or \
                    limpar_chave(ler_env().get(var_da_chave(pid), ""))
                ok, msg = testar(limpo["endereco"], limpo["modelo"], chave)
                return self.responder_json({"ok": ok, "mensagem": msg})
            if acao == "excluir":
                estado["provedores"] = [
                    p for p in estado["provedores"] if p["id"] != pid]
                gravar_estado(estado)
                gravar_env({}, remover=(var_da_chave(pid),))
                msg = aplicar_mudanca()
                return self.responder_json(
                    {"ok": True, "mensagem": f"Provedor excluído. {msg}"})
            if acao == "mover":
                lista = estado["provedores"]
                i = lista.index(prov)
                j = i - 1 if dados.get("direcao") == "subir" else i + 1
                if 0 <= j < len(lista):
                    lista[i], lista[j] = lista[j], lista[i]
                    gravar_estado(estado)
                    msg = aplicar_mudanca()
                else:
                    msg = "Já está na ponta da fila."
                return self.responder_json({"ok": True, "mensagem": msg})
            # Editar/salvar provedor: só salva se o teste passar, para um
            # provedor quebrado não entrar/subir na fila. Ligar/desligar e
            # setinhas mandam sem_teste (não mudam endereço/modelo/chave).
            limpo, erro = validar_provedor(dados)
            if erro:
                return self.responder_json({"ok": False, "mensagem": erro})
            if not dados.get("sem_teste"):
                chave_teste = limpar_chave(dados.get("chave")) or \
                    limpar_chave(ler_env().get(var_da_chave(pid), ""))
                ok_teste, msg_teste = testar(
                    limpo["endereco"], limpo["modelo"], chave_teste)
                if not ok_teste:
                    return self.responder_json(
                        {"ok": False,
                         "mensagem": f"Não salvei: o teste falhou. {msg_teste} "
                                     "Nada mudou na fila nem na posição."})
            prov.update(limpo)
            prov["ligado"] = bool(dados.get("ligado", prov.get("ligado", True)))
            chave = limpar_chave(dados.get("chave"))
            if chave:
                gravar_env({var_da_chave(pid): chave})
            gravar_estado(estado)
            msg = aplicar_mudanca()
            return self.responder_json({"ok": True, "mensagem": msg})

        if rota == "/api/inteligente":
            estado = ler_estado()
            estado["inteligente"] = bool(dados.get("ligado", True))
            gravar_estado(estado)
            gerar_configs()
            return self.responder_json({"ok": True, "mensagem":
                "Troca inteligente ligada. 🧠" if estado["inteligente"]
                else "Troca inteligente desligada — vale a ordem manual."})

        if rota == "/api/motor":
            if dados.get("acao") == "ligar":
                ok, msg = ligar_motor()
            elif dados.get("acao") == "desligar":
                ok, msg = desligar_motor()
            else:
                ok, msg = False, "Ação desconhecida."
            return self.responder_json({"ok": ok, "mensagem": msg})

        if rota == "/api/pasta":
            caminho = (dados.get("caminho") or "").strip()
            pasta = Path(caminho).expanduser() if caminho else None
            if not pasta or not pasta.is_dir():
                return self.responder_json(
                    {"ok": False,
                     "mensagem": "Essa pasta não existe. Confira o caminho."})
            estado = ler_estado()
            estado["pasta_projeto"] = str(pasta)
            gravar_estado(estado)
            return self.responder_json(
                {"ok": True, "mensagem": f"Pasta do projeto: {pasta} ✓"})

        if rota == "/api/codegraph/instalar":
            ok, msg = instalar_codegraph()
            return self.responder_json({"ok": ok, "mensagem": msg})

        if rota == "/api/abrir-opencode":
            ok, msg, comando = abrir_opencode()
            return self.responder_json(
                {"ok": ok, "mensagem": msg, "comando": comando})

        return self.responder_json(
            {"ok": False, "mensagem": "Não achei isso."}, 404)


def main():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    garantir_master_key()
    gerar_configs()
    try:
        ok_motor, msg_motor = ligar_motor()
        print("Motor:", msg_motor)
    except Exception as e:
        print("Motor não ligou sozinho:", e)
    servidor = ThreadingHTTPServer(("127.0.0.1", PAINEL_PORT), Painel)
    print(f"Painel APIs Grátis em http://127.0.0.1:{PAINEL_PORT}")
    servidor.serve_forever()


if __name__ == "__main__":
    main()
