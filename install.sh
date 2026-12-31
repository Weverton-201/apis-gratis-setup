#!/usr/bin/env bash
# APIs Grátis — instalador/atualizador de 1 clique para Ubuntu
#
# Instala o painel local "APIs Grátis", o motor LiteLLM (fila com troca
# automática entre as APIs que VOCÊ cadastrar) e o OpenCode.
# Nenhum provedor vem cadastrado: você registra suas chaves no painel.
#
# Rodar de novo ATUALIZA tudo: reinicia o painel com a versão nova e
# preserva suas chaves, sua fila e sua pasta em ~/.config/apis-gratis.
set -euo pipefail

REPO_URL="https://github.com/Weverton-201/apis-gratis-setup.git"
INSTALL_DIR="$HOME/apis-gratis-setup"
CONFIG_DIR="$HOME/.config/apis-gratis"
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
  sudo apt-get install -y curl git python3 ca-certificates
fi

# 2) Baixar/atualizar este projeto (ou usar a pasta local, nos testes)
SOURCE_DIR="${APIS_GRATIS_SOURCE_DIR:-}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo "")"
if [ -z "$SOURCE_DIR" ] && [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/painel/painel.py" ]; then
  SOURCE_DIR="$SCRIPT_DIR"
fi
if [ -z "$SOURCE_DIR" ]; then
  if [ -d "$INSTALL_DIR/.git" ]; then
    git -C "$INSTALL_DIR" pull --ff-only || \
      echo "!! Não consegui atualizar a cópia local; usando a que já existe."
  elif [ ! -f "$INSTALL_DIR/painel/painel.py" ]; then
    git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
  fi
  SOURCE_DIR="$INSTALL_DIR"
fi

# 3) LiteLLM (o motor), se ainda não tiver
if ! command -v litellm >/dev/null 2>&1; then
  if ! command -v uv >/dev/null 2>&1; then
    echo "==> Instalando uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$BIN_DIR:$PATH"
  fi
  echo "==> Instalando o LiteLLM (motor)..."
  uv tool install 'litellm[proxy]'
fi

# 4) OpenCode, se ainda não tiver
if ! command -v opencode >/dev/null 2>&1; then
  echo "==> Instalando OpenCode..."
  curl -fsSL https://opencode.ai/install | bash || \
    echo "!! Não consegui instalar o OpenCode agora; o resto continua."
  export PATH="$HOME/.opencode/bin:$BIN_DIR:$PATH"
fi

# 5) Painel novo (a config e as chaves em ~/.config/apis-gratis ficam)
mkdir -p "$CONFIG_DIR" "$BIN_DIR" "$APPS_DIR"
cp "$SOURCE_DIR/painel/painel.py" "$CONFIG_DIR/painel.py"

# Chave-mestra local do motor: cria se faltar, sem tocar nas suas chaves
ENV_FILE="$CONFIG_DIR/.env"
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"
if ! grep -q "^LITELLM_MASTER_KEY=." "$ENV_FILE"; then
  echo "LITELLM_MASTER_KEY=sk-local-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')" >> "$ENV_FILE"
  chmod 600 "$ENV_FILE"
fi

# 6) Comandos
# 6a) apis-gratis — abre o painel no navegador, sempre na versão mais
#     recente: derruba qualquer painel antigo rodando e sobe um novo.
cat > "$BIN_DIR/apis-gratis" <<'EOF'
#!/usr/bin/env bash
# Abre o painel APIs Grátis sempre atualizado: se houver uma cópia mais
# nova do painel na pasta do projeto, usa ela; derruba o painel que
# estiver rodando (pode ser código antigo) e sobe um novo.
set -euo pipefail
URL="http://127.0.0.1:4001"
PAINEL="$HOME/.config/apis-gratis/painel.py"
NOVO="$HOME/apis-gratis-setup/painel/painel.py"
mkdir -p "$HOME/.config/apis-gratis"
if [ -f "$NOVO" ] && ! cmp -s "$NOVO" "$PAINEL" 2>/dev/null; then
  cp "$NOVO" "$PAINEL"
fi
pkill -f "$PAINEL" >/dev/null 2>&1 || true
sleep 1
nohup python3 "$PAINEL" >> "$HOME/.config/apis-gratis/painel.log" 2>&1 &
for _ in $(seq 1 20); do
  curl -fs -o /dev/null --max-time 2 "$URL/" && break
  sleep 0.5
done
if [ -n "${DISPLAY:-}" ]; then
  # Abre como janela de aplicativo (sem abas nem barra de endereço),
  # para parecer um app de verdade e fixar na barra com o ícone certo.
  NAVEGADOR=""
  for candidato in google-chrome google-chrome-stable chromium chromium-browser; do
    if command -v "$candidato" >/dev/null 2>&1; then NAVEGADOR="$candidato"; break; fi
  done
  if [ -n "$NAVEGADOR" ]; then
    nohup "$NAVEGADOR" --app="$URL" --class=ApisGratis >/dev/null 2>&1 &
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
fi
echo "Painel APIs Grátis: $URL"
EOF
chmod +x "$BIN_DIR/apis-gratis"

# 6b) apis-gratis-start — liga só o motor neste terminal (opcional;
#     pelo painel é só clicar em "Ligar motor")
cat > "$BIN_DIR/apis-gratis-start" <<'EOF'
#!/usr/bin/env bash
# Liga o motor (LiteLLM) neste terminal. Ctrl+C desliga.
set -euo pipefail
set -a
# shellcheck disable=SC1091
source "$HOME/.config/apis-gratis/.env"
set +a
echo "Motor ligado em http://127.0.0.1:4000 — deixe este terminal aberto."
exec litellm --config "$HOME/.config/apis-gratis/config.yaml" \
  --host 127.0.0.1 --port 4000
EOF
chmod +x "$BIN_DIR/apis-gratis-start"

# Comando da versão antiga que não existe mais nesta versão
rm -f "$BIN_DIR/apis-gratis-claude"

# 7) Atalho no menu de aplicativos do Ubuntu, com ícone próprio
#    (antes era o ícone de terminal, que confundia com o terminal)
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
mkdir -p "$ICON_DIR"
cat > "$ICON_DIR/apis-gratis.svg" <<'SVG'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#22d3ee"/>
      <stop offset="1" stop-color="#6366f1"/>
    </linearGradient>
  </defs>
  <rect x="6" y="6" width="116" height="116" rx="28" fill="url(#g)"/>
  <circle cx="46" cy="46" r="17" fill="none" stroke="#ffffff" stroke-width="11"/>
  <path d="M58 58 L96 96 M82 82 L96 68 M70 70 L82 58" stroke="#ffffff"
        stroke-width="11" stroke-linecap="round" fill="none"/>
</svg>
SVG
cat > "$APPS_DIR/apis-gratis.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=APIs Grátis
Comment=Painel para programar no OpenCode com suas APIs em fila automática
Exec=$BIN_DIR/apis-gratis
Icon=$ICON_DIR/apis-gratis.svg
StartupWMClass=ApisGratis
Terminal=false
Categories=Development;
EOF
chmod +x "$APPS_DIR/apis-gratis.desktop"
command -v update-desktop-database >/dev/null 2>&1 && \
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true

# 8) Reiniciar o painel para a versão nova valer agora
pkill -f "$CONFIG_DIR/painel.py" >/dev/null 2>&1 || true
sleep 1
nohup python3 "$CONFIG_DIR/painel.py" >> "$CONFIG_DIR/painel.log" 2>&1 &
for _ in $(seq 1 20); do
  curl -fs -o /dev/null --max-time 2 "http://127.0.0.1:4001/" && break
  sleep 0.5
done

echo ""
echo "✅ Pronto! Agora é tudo pelo painel, sem mexer em código:"
echo ""
echo "   1) Abra o painel: menu de aplicativos → \"APIs Grátis\""
echo "      (ou rode o comando: apis-gratis)"
echo "   2) Clique em \"+ Adicionar provedor\" e cadastre cada API sua"
echo "      (nome, endereço, modelo e chave — a chave só no painel)."
echo "   3) Ordene a fila com as setinhas e teste cada provedor."
echo "   4) Escolha a pasta do projeto e clique em \"Abrir OpenCode\"."
echo ""
echo "   Se uma API bater o limite, a próxima da fila assume sozinha."
echo ""

# 9) Abrir o painel como janela de aplicativo agora (se tiver tela)
if [ -z "${APIS_GRATIS_SEM_ABRIR:-}" ] && [ -n "${DISPLAY:-}" ]; then
  "$BIN_DIR/apis-gratis" >/dev/null 2>&1 || true
fi
