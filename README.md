# APIs Grátis 🚀

Programe o dia todo com **APIs gratuitas**, no **Claude Code** e no **OpenCode**,
sem ficar parado quando uma API bate o limite.

Funciona assim: um "motor" no seu próprio computador recebe os pedidos do
Claude Code/OpenCode e manda para a primeira API da fila. Se ela der erro ou
bater o limite gratuito, o motor tenta a próxima **sozinho** — você nem percebe.

**Fila padrão:** 100milionseek (DeepSeek grátis) → Kilo → OpenRouter → Google Gemini → NVIDIA NIM → Groq

E o melhor: **você não precisa mexer em código**. Tudo é feito num painel
visual, com botões.

## Instalar (ou atualizar) — 1 comando

Abra o terminal do Ubuntu, cole isto e aperte Enter:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Weverton-201/apis-gratis-setup/main/install.sh)
```

Ele instala o painel, o motor, o Claude Code e o OpenCode (o que ainda não
tiver) e já abre o painel no navegador no final.

> Já tinha instalado antes? Rode o mesmo comando: ele **atualiza tudo sem
> apagar suas chaves** nem as suas escolhas do painel.

## Usar — 3 passos

1. **Abra o programa:** menu de aplicativos do Ubuntu → **APIs Grátis**
   (ou rode o comando `apis-gratis` no terminal).
2. **Cole suas chaves:** cada provedor tem um link *"pegar chave grátis"*.
   Crie a conta, copie a chave, cole no campo, ligue o provedor e clique em
   **💾 Salvar tudo**. Você precisa de **pelo menos uma** chave — quanto mais
   provedores na fila, mais tempo programando sem parar.
   - Quer mudar a prioridade? Use as setas **↑ ↓** — o **1º da fila** é o
     principal; os outros são reservas.
   - Botão **Testar chave** confere se a chave funciona. Modelos
     gratuitos podem demorar para responder (o Kilo, até 2 minutos no
     teste); se der "demorou demais", não é sua internet — tente de novo
     ou deixe esse provedor mais para baixo na fila.
   - Achou outra API gratuita? Adicione no cartão **"Outro provedor"**.
3. **Escolha a pasta do projeto:** no cartão *"Programar agora"*, clique em
   **📂 Escolher pasta** e navegue até a pasta do seu projeto (ou cole o
   caminho no campo e clique em **Usar caminho digitado**). O painel mostra
   *"O Claude Code vai abrir em: ..."*. A escolha fica salva para as próximas
   vezes — atualizar o programa não apaga essa escolha.
4. **Programe:** clique em **Abrir Claude Code** ou **Abrir OpenCode**.
   O motor liga sozinho e o programa abre já configurado, **dentro da pasta
   que você escolheu** — sem precisar navegar pelo terminal.

Só isso. Se uma API bater o limite no meio do trabalho, a próxima assume.

## Comandos (se preferir o terminal)

| Comando | O que faz |
|---|---|
| `apis-gratis` | Abre o painel visual |
| `apis-gratis-claude` | Abre o Claude Code usando a fila de APIs grátis |
| `apis-gratis-start` | Liga só o motor, neste terminal (Ctrl+C desliga) |
| `opencode` | OpenCode já configurado (com o motor ligado) |

## Onde pegar as chaves (grátis)

| Provedor | Cadastro | Observação |
|---|---|---|
| 100milionseek | https://100milionseek.top | Promete 100M tokens/dia, mas é um terceiro de dono desconhecido — só para estudo/projeto pessoal |
| Kilo | https://app.kilo.ai | Modelos grátis (200 pedidos/hora); podem registrar/usar seus prompts — só estudo/projeto pessoal |
| OpenRouter | https://openrouter.ai/keys | Modelos grátis com limite diário de pedidos |
| Google Gemini | https://aistudio.google.com/apikey | Cota gratuita generosa; no plano grátis o Google pode usar o conteúdo para melhorar os produtos dele |
| NVIDIA NIM | https://build.nvidia.com | Catálogo grande de modelos gratuitos para prototipar |
| Groq | https://console.groq.com/keys | Muito rápido, teto pequeno de uso por minuto |

## Segurança — leia, é rapidinho

- Suas chaves ficam **só no seu computador**, em `~/.config/apis-gratis/.env`.
  Nunca suba esse arquivo para o GitHub nem mande para ninguém.
- O painel só funciona no seu computador (endereço `127.0.0.1`) e **nunca
  mostra suas chaves** de volta — só confirma que estão salvas.
- APIs gratuitas de terceiros podem ver o que você manda. **Nunca** envie
  senhas, chaves, dados de clientes ou código privado sensível.
  O 100milionseek, em especial, é de dono desconhecido: só estudo.
- **Uma conta por pessoa** em cada provedor. Criar contas em massa para furar
  limite derruba o serviço para todo mundo e pode banir suas contas.
- Limites e ofertas gratuitas mudam sem aviso. Se um provedor sair do ar,
  desligue ele no painel e salve — o resto da fila continua.

## Deu algum problema?

- **"Motor desligado" no painel:** clique em **▶ Ligar motor**. Se não ligar,
  confira se pelo menos um provedor está ligado **e** com chave salva.
- **Claude Code/OpenCode não abre:** rode o instalador de novo (comando lá em
  cima) — ele completa o que faltar sem apagar nada.
- **Uma chave parou de funcionar:** use o botão **Testar chave** no painel;
  a mensagem explica em português o que houve.
