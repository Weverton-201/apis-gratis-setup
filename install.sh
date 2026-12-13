#!/usr/bin/env bash
# APIs Grátis Setup — instalador de 1 clique para Ubuntu
# Instala LiteLLM (troca automática entre APIs) + OpenCode já configurado.
set -euo pipefail

REPO_URL="https://github.com/Weverton-201/apis-gratis-setup.git"
INSTALL_DIR="$HOME/apis-gratis-setup"
CONFIG_DIR="$HOME/.config/apis-gratis"
OPENCODE_CONFIG_DIR="$HOME/.config/opencode"

echo "==> APIs Grátis Setup (Ubuntu)"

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

# 2) Baixar/atualizar este repositório (quando rodado via curl, os arquivos não existem ainda)
if [ ! -f "$INSTALL_DIR/litellm/config.yaml" ]; then
  if [ -d "$INSTALL_DIR/.git" ]; then
    git -C "$INSTALL_DIR" pull --ff-only
  else
    git clone "$REPO_URL" "$INSTALL_DIR"
  fi
fi

# 3) uv (gerenciador Python) + LiteLLM
if ! command -v uv >/dev/null 2>&1; then
  echo "==> Instalando uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
echo "==> Instalando LiteLLM (proxy)..."
uv tool install --force 'litellm[proxy]'

# 4) OpenCode (se ainda não tiver)
if ! command -v opencode >/dev/null 2>&1; then
  echo "==> Instalando OpenCode..."
  curl -fsSL https://opencode.ai/install | bash
  export PATH="$HOME/.opencode/bin:$HOME/.local/bin:$PATH"
fi

# 5) Configurações
mkdir -p "$CONFIG_DIR" "$OPENCODE_CONFIG_DIR" "$HOME/.local/bin"
cp "$INSTALL_DIR/litellm/config.yaml" "$CONFIG_DIR/config.yaml"

if [ -f "$OPENCODE_CONFIG_DIR/opencode.json" ]; then
  cp "$OPENCODE_CONFIG_DIR/opencode.json" "$OPENCODE_CONFIG_DIR/opencode.json.bak-$(date +%Y%m%d%H%M%S)"
  echo "==> Backup do seu opencode.json antigo criado."
fi
cp "$INSTALL_DIR/opencode/opencode.json" "$OPENCODE_CONFIG_DIR/opencode.json"

# 6) Chaves (.env) — pergunta uma a uma, Enter pula
ENV_FILE="$CONFIG_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
  echo ""
  echo "==> Cole suas chaves gratuitas (Enter para pular qualquer uma)."
  echo "    Você precisa de pelo menos UMA para funcionar."
  read -r -p "100milionseek (hms-...): " HMS_KEY || true
  read -r -p "OpenRouter (sk-or-...): " OR_KEY || true
  read -r -p "NVIDIA NIM (nvapi-...): " NV_KEY || true
  read -r -p "Groq (gsk_...): " GROQ_KEY || true
  MASTER_KEY="sk-local-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  umask 077
  cat > "$ENV_FILE" <<EOF
HMS_API_KEY=${HMS_KEY:-}
OPENROUTER_API_KEY=${OR_KEY:-}
NVIDIA_API_KEY=${NV_KEY:-}
GROQ_API_KEY=${GROQ_KEY:-}
LITELLM_MASTER_KEY=${MASTER_KEY}
EOF
  chmod 600 "$ENV_FILE"
  echo "==> Chaves salvas em $ENV_FILE (só você lê esse arquivo)."
else
  echo "==> Mantendo suas chaves atuais em $ENV_FILE"
fi

# 7) Comando para ligar o proxy
cat > "$HOME/.local/bin/apis-gratis-start" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
set -a
# shellcheck disable=SC1091
source "$HOME/.config/apis-gratis/.env"
set +a
echo "LiteLLM em http://127.0.0.1:4000 — deixe este terminal aberto."
echo "Em outro terminal, rode: opencode"
exec litellm --config "$HOME/.config/apis-gratis/config.yaml" --host 127.0.0.1 --port 4000
EOF
chmod +x "$HOME/.local/bin/apis-gratis-start"

echo ""
echo "✅ Pronto! Para usar:"
echo "   1) apis-gratis-start        (liga o proxy com troca automática)"
echo "   2) opencode                  (em outro terminal, modelo: litellm/coder)"
echo ""
echo "Se uma API bater o limite (429), o LiteLLM troca sozinho para a próxima da fila."
echo "Edite as chaves depois em: $ENV_FILE"
