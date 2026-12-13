# APIs Grátis Setup

Programar o dia todo com APIs gratuitas, com **troca automática** quando uma bate o limite.

Um proxy local ([LiteLLM](https://github.com/BerriAI/litellm)) fica entre o [OpenCode](https://opencode.ai) e vários provedores gratuitos. Quando um provedor devolve erro ou limite (429), o LiteLLM tenta o próximo da fila sozinho — você não para de codar.

**Fila padrão:** 100milionseek (DeepSeek V4.1 Flash) → OpenRouter `:free` → NVIDIA NIM → Groq

## Instalação em 1 clique (Ubuntu)

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Weverton-201/apis-gratis-setup/main/install.sh)
```

O instalador:

1. Instala dependências básicas (`curl`, `git`, `python3`) se faltarem
2. Instala o LiteLLM e o OpenCode (se ainda não tiver)
3. Pergunta suas chaves gratuitas e salva em `~/.config/apis-gratis/.env` (permissão 600)
4. Configura o OpenCode para usar o modelo `litellm/coder`

## Uso

```bash
apis-gratis-start   # terminal 1: liga o proxy em http://127.0.0.1:4000
opencode            # terminal 2: já entra no modelo com fallback
```

## Onde pegar as chaves (grátis, sem cartão na maioria)

| Provedor | Cadastro | Observação |
|---|---|---|
| 100milionseek | https://100milionseek.top | 100M tokens/dia prometidos, mas é um terceiro de operador desconhecido — só para estudo/projeto pessoal, nunca dados sensíveis |
| OpenRouter | https://openrouter.ai/keys | Modelos `:free`: 50 req/dia, ou 1.000/dia após comprar US$ 10 em créditos uma vez |
| NVIDIA NIM | https://build.nvidia.com | Catálogo gratuito para prototipagem, ~40 req/min |
| Groq | https://console.groq.com/keys | Muito rápido, teto pequeno de tokens/min |

Você precisa de **pelo menos uma** chave. Quanto mais provedores na fila, mais tempo programando sem parar.

## Segurança

- Suas chaves ficam só no seu computador, em `~/.config/apis-gratis/.env`. Nunca suba esse arquivo para o GitHub.
- Provedores gratuitos de terceiros podem ver seus prompts. Não mande senhas, chaves, dados de clientes ou código privado sensível.
- Uma conta por pessoa em cada provedor. Não crie contas em massa para furar limite — isso derruba o serviço para todo mundo e pode banir suas contas.
- Limites e ofertas gratuitas mudam sem aviso. Se um provedor sair do ar, apague o bloco dele em `~/.config/apis-gratis/config.yaml`.

## Ajustando a fila

Edite `~/.config/apis-gratis/config.yaml`: a ordem em `fallbacks` é a ordem da troca automática. Dá para adicionar Gemini (Google AI Studio), Cloudflare Workers AI, SambaNova e outros — qualquer API compatível com OpenAI entra como `openai/<modelo>` + `api_base`.
