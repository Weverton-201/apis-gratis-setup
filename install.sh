#!/usr/bin/env bash
# APIs Grátis — instalador/atualizador de 1 clique para Ubuntu
#
# Instala: o painel visual (programa "APIs Grátis"), o motor LiteLLM
# (troca automática entre APIs gratuitas), o Claude Code e o OpenCode,
# já configurados para usar a fila de APIs grátis.
#
# Rodar de novo ATUALIZA tudo sem apagar suas chaves nem suas escolhas
# do painel.
set -euo pipefail

REPO_URL="https://github.com/Weverton-201/apis-gratis-setup.git"
INSTALL_DIR="$HOME/apis-gratis-setup"
CONFIG_DIR="$HOME/.config/apis-gratis"
OPENCODE_CONFIG_DIR="$HOME/.config/opencode"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="$HOME/.local/share/applications"
export PATH="$BIN_DIR:$HOME/.opencode/bin:$PATH"

echo "==> APIs Grátis (Ubuntu) — instalando/atualizando..."

# 1) Dependências básicas
missing=()
for cmd in curl git python3; do
  command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "==> Instalando dependências: ${missing[*]}"
  sudo apt-get update -y
  sudo apt-get install -y curl git python3 python3-venv ca-certificates
fi

# 2) Baixar/atualizar este projeto
if [ -d "$INSTALL_DIR/.git" ]; then
  git -C "$INSTALL_DIR" pull --ff-only || true
elif [ ! -f "$INSTALL_DIR/painel/painel.py" ]; then
  git clone "$REPO_URL" "$INSTALL_DIR"
fi

# 3) uv (gerenciador Python) + LiteLLM (o motor)
if ! command -v uv >/dev/null 2>&1; then
  echo "==> Instalando uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$BIN_DIR:$PATH"
fi
echo "==> Instalando/atualizando o LiteLLM (motor)..."
uv tool install --force 'litellm[proxy]'

# 4) OpenCode (se ainda não tiver)
if ! command -v opencode >/dev/null 2>&1; then
  echo "==> Instalando OpenCode..."
  curl -fsSL https://opencode.ai/install | bash || \
    echo "!! Não consegui instalar o OpenCode agora; o resto continua."
  export PATH="$HOME/.opencode/bin:$BIN_DIR:$PATH"
fi

# 5) Claude Code (se ainda não tiver) — se der erro, não trava o resto
if ! command -v claude >/dev/null 2>&1; then
  echo "==> Instalando Claude Code..."
  curl -fsSL https://claude.ai/install.sh | bash || \
    echo "!! Não consegui instalar o Claude Code agora; o resto continua."
  export PATH="$BIN_DIR:$PATH"
fi

# 6) Configurações e painel
mkdir -p "$CONFIG_DIR" "$OPENCODE_CONFIG_DIR" "$BIN_DIR" "$APPS_DIR"

# Painel visual (o programa)
cp "$INSTALL_DIR/painel/painel.py" "$CONFIG_DIR/painel.py"

# Fila padrão só na primeira vez — depois quem manda é o painel,
# para não apagar a ordem/provedores que você escolheu.
if [ ! -f "$CONFIG_DIR/config.yaml" ]; then
  cp "$INSTALL_DIR/litellm/config.yaml" "$CONFIG_DIR/config.yaml"
fi

# OpenCode apontando para o motor local (com backup da config antiga)
if [ -f "$OPENCODE_CONFIG_DIR/opencode.json" ] && \
   ! cmp -s "$INSTALL_DIR/opencode/opencode.json" "$OPENCODE_CONFIG_DIR/opencode.json"; then
  cp "$OPENCODE_CONFIG_DIR/opencode.json" \
     "$OPENCODE_CONFIG_DIR/opencode.json.bak-$(date +%Y%m%d%H%M%S)"
  echo "==> Backup do seu opencode.json antigo criado."
fi
cp "$INSTALL_DIR/opencode/opencode.json" "$OPENCODE_CONFIG_DIR/opencode.json"

# 7) Chaves (.env) — na primeira vez pergunta; depois só completa o que falta,
#    sem apagar nenhuma chave já salva.
ENV_FILE="$CONFIG_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
  echo ""
  echo "==> Cole suas chaves gratuitas (Enter para pular qualquer uma)."
  echo "    Você precisa de pelo menos UMA. Dá para adicionar depois pelo painel."
  read -r -p "100milionseek (hms-...): " HMS_KEY || true
  read -r -p "OpenRouter (sk-or-...): " OR_KEY || true
  read -r -p "Google Gemini: " GEMINI_KEY || true
  read -r -p "NVIDIA NIM (nvapi-...): " NV_KEY || true
  read -r -p "Groq (gsk_...): " GROQ_KEY || true
  MASTER_KEY="sk-local-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  umask 077
  cat > "$ENV_FILE" <<EOF
HMS_API_KEY=${HMS_KEY:-}
OPENROUTER_API_KEY=${OR_KEY:-}
GEMINI_API_KEY=${GEMINI_KEY:-}
NVIDIA_API_KEY=${NV_KEY:-}
GROQ_API_KEY=${GROQ_KEY:-}
CUSTOM_API_KEY=
LITELLM_MASTER_KEY=${MASTER_KEY}
EOF
  chmod 600 "$ENV_FILE"
  echo "==> Chaves salvas em $ENV_FILE (só você lê esse arquivo)."
else
  echo "==> Mantendo suas chaves atuais em $ENV_FILE"
  for var in HMS_API_KEY OPENROUTER_API_KEY GEMINI_API_KEY NVIDIA_API_KEY \
             GROQ_API_KEY CUSTOM_API_KEY; do
    grep -q "^${var}=" "$ENV_FILE" || echo "${var}=" >> "$ENV_FILE"
  done
  if ! grep -q "^LITELLM_MASTER_KEY=." "$ENV_FILE"; then
    echo "LITELLM_MASTER_KEY=sk-local-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')" >> "$ENV_FILE"
  fi
  chmod 600 "$ENV_FILE"
fi

# 8) Comandos
# 8a) apis-gratis — abre o painel visual no navegador
cat > "$BIN_DIR/apis-gratis" <<'EOF'
#!/usr/bin/env bash
# Abre o painel visual do APIs Grátis (liga o painel se ele estiver fechado).
set -euo pipefail
URL="http://127.0.0.1:4001"
if ! curl -fs -o /dev/null --max-time 2 "$URL/"; then
  mkdir -p "$HOME/.config/apis-gratis"
  nohup python3 "$HOME/.config/apis-gratis/painel.py" \
    >> "$HOME/.config/apis-gratis/painel.log" 2>&1 &
  for _ in $(seq 1 20); do
    curl -fs -o /dev/null --max-time 2 "$URL/" && break
    sleep 0.5
  done
fi
if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL" >/dev/null 2>&1 || true
fi
echo "Painel APIs Grátis: $URL"
EOF
chmod +x "$BIN_DIR/apis-gratis"

# 8b) apis-gratis-start — liga só o motor, neste terminal (jeito antigo)
cat > "$BIN_DIR/apis-gratis-start" <<'EOF'
#!/usr/bin/env bash
# Liga o motor (proxy LiteLLM) neste terminal. Ctrl+C desliga.
# Dica: pelo painel (comando: apis-gratis) dá para ligar/desligar com botão.
set -euo pipefail
set -a
# shellcheck disable=SC1091
source "$HOME/.config/apis-gratis/.env"
set +a
echo "Motor ligado em http://127.0.0.1:4000 — deixe este terminal aberto."
echo "Em outro terminal: apis-gratis-claude  (ou: opencode)"
exec litellm --config "$HOME/.config/apis-gratis/config.yaml" --host 127.0.0.1 --port 4000
EOF
chmod +x "$BIN_DIR/apis-gratis-start"

# 8c) apis-gratis-claude — Claude Code já usando a fila de APIs grátis
cat > "$BIN_DIR/apis-gratis-claude" <<'EOF'
#!/usr/bin/env bash
# Abre o Claude Code usando a fila de APIs gratuitas (liga o motor se precisar).
set -euo pipefail
CONFIG_DIR="$HOME/.config/apis-gratis"
set -a
# shellcheck disable=SC1091
source "$CONFIG_DIR/.env"
set +a
export PATH="$HOME/.local/bin:$PATH"
if ! curl -fs -o /dev/null --max-time 2 "http://127.0.0.1:4000/health/liveliness"; then
  echo "Ligando o motor (proxy)..."
  nohup litellm --config "$CONFIG_DIR/config.yaml" --host 127.0.0.1 --port 4000 \
    >> "$CONFIG_DIR/proxy.log" 2>&1 &
  echo $! > "$CONFIG_DIR/proxy.pid"
  for _ in $(seq 1 30); do
    curl -fs -o /dev/null --max-time 2 "http://127.0.0.1:4000/health/liveliness" && break
    sleep 0.5
  done
fi
unset ANTHROPIC_API_KEY
export ANTHROPIC_BASE_URL="http://127.0.0.1:4000"
export ANTHROPIC_AUTH_TOKEN="$LITELLM_MASTER_KEY"
export ANTHROPIC_MODEL="coder"
export CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1
exec claude "$@"
EOF
chmod +x "$BIN_DIR/apis-gratis-claude"

# 9) Atalho no menu de aplicativos do Ubuntu
cat > "$APPS_DIR/apis-gratis.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=APIs Grátis
Comment=Painel para programar com APIs gratuitas no Claude Code e no OpenCode
Exec=$BIN_DIR/apis-gratis
Icon=utilities-terminal
Terminal=false
Categories=Development;
EOF
chmod +x "$APPS_DIR/apis-gratis.desktop"
command -v update-desktop-database >/dev/null 2>&1 && \
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true

echo ""
echo "✅ Pronto! Agora é tudo pelo programa, sem mexer em código:"
echo ""
echo "   1) Abra o painel: menu de aplicativos → \"APIs Grátis\""
echo "      (ou rode o comando: apis-gratis)"
echo "   2) Cole suas chaves grátis, ligue os provedores e clique em Salvar."
echo "   3) Escolha a pasta do seu projeto no painel (botão \"Escolher pasta\")."
echo "   4) Clique em \"Abrir Claude Code\" ou \"Abrir OpenCode\" e programe."
echo ""
echo "   Se uma API bater o limite, a próxima da fila assume sozinha."
echo ""

# 10) Abrir o painel agora (se tiver tela/navegador)
if [ -n "${DISPLAY:-}" ] && command -v xdg-open >/dev/null 2>&1; then
  "$BIN_DIR/apis-gratis" || true
fi
