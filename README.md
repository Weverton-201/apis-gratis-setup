# APIs Grátis

Um painel simples no seu Ubuntu para programar no **OpenCode** usando as
APIs que você cadastrar, em fila automática: se uma API bater o limite,
der erro ou demorar demais, a próxima da fila assume sozinha.

**Nenhum provedor vem cadastrado.** Você registra suas próprias chaves
manualmente, direto no painel.

## Instalar ou atualizar

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Weverton-201/apis-gratis-setup/main/install.sh)
```

Rodar de novo atualiza o painel (ele reinicia sozinho com a versão nova)
sem apagar suas chaves, sua fila nem sua pasta escolhida.

## Como usar

1. Abra o painel: menu de aplicativos do Ubuntu → **APIs Grátis**
   (ou rode o comando `apis-gratis`). Ele abre no navegador, em
   `http://127.0.0.1:4001` — só no seu computador.
2. Clique em **+ Adicionar provedor** e cadastre cada API sua:
   - **Nome**: um apelido para você reconhecer (ex.: `OpenRouter`).
   - **Endereço da API**: o endereço compatível com OpenAI do provedor
     (ex.: `https://openrouter.ai/api/v1`).
   - **Modelo**: o nome do modelo nesse provedor (ex.: `openrouter/free`).
   - **Chave**: a sua chave dessa API. **Cole só no painel, nunca em
     chat ou mensagem** — chave é como senha.
3. Ordene a fila com as setinhas **↑ ↓**: a primeira é a principal.
   Só entram na fila os provedores **ligados** e com chave salva.
4. Clique em **Testar** em cada provedor. O teste faz uma chamada de
   verdade e diz o que aconteceu: funcionou, chave recusada, modelo não
   achado, limite atingido ou modelo demorando demais (pode levar até
   2 minutos em modelos gratuitos lentos).
5. Escolha a **pasta do projeto** clicando nas pastas (botão
   **📂 Escolher pasta**) e clique em **✅ Usar esta pasta**.
6. Clique em **▶ Abrir OpenCode**. O motor liga sozinho se precisar e o
   OpenCode abre num terminal, dentro da pasta do projeto, já usando a
   sua fila.

Salvar qualquer mudança (provedor, ordem, ligar/desligar) já vale na
hora: se o motor estiver ligado, ele reinicia sozinho com a fila nova.

## Onde ficam as coisas

Tudo em `~/.config/apis-gratis/`:

- `.env` — suas chaves (só você lê esse arquivo). O painel nunca mostra
  a chave de volta, só “chave salva” e os 4 últimos caracteres.
- `painel-v2.json` — seus provedores (sem as chaves), a ordem e a pasta.
- `config.yaml` e `opencode.json` — gerados pelo painel, não precisa editar.
- Os arquivos da versão antiga do painel não são apagados na atualização.

## Problemas comuns

- **O painel não abriu / abriu o antigo**: rode o comando de instalação
  de novo; ele reinicia o painel com a versão nova.
- **“O modelo demorou demais” no teste**: o provedor está lento ou
  lotado. Tente de novo mais tarde ou deixe ele mais para baixo na fila.
  Na fila, cada provedor tem no máximo 60 segundos antes de passar ao
  próximo, então um provedor travado não trava seu trabalho.
- **“Limite atingido”**: a cota gratuita desse provedor acabou por
  agora. A fila passa para o próximo sozinha; cadastre mais provedores
  para durar mais tempo programando.
