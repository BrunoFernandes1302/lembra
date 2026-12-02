# Guia de conceitos

Explicação, em linguagem simples, de cada peça do projeto e do **porquê** de cada decisão.
Não precisa ler código para entender este documento.

---

## 1. O problema que o RAG resolve

Um LLM (Claude, GPT, Llama…) sabe muita coisa sobre o mundo, mas **nada sobre você** nem
sobre os documentos da sua empresa. Há dois jeitos de dar esse conhecimento a ele:

| Abordagem | Como funciona | Bom para | Ruim para |
|-----------|---------------|----------|-----------|
| **RAG** | A cada pergunta, *busca* os trechos relevantes e *cola* no prompt | Fatos, documentos, coisas que mudam | — |
| **Fine-tuning** | *Re-treina* o modelo com exemplos | Estilo, tom, formato, tarefas repetitivas | Fatos (alucina, desatualiza, caro de refazer) |

Regra prática: **conhecimento → RAG; comportamento → fine-tuning.** Por isso começamos por RAG.

RAG = **R**etrieval (buscar) + **A**ugmented (aumentar o prompt) + **G**eneration (gerar a resposta).

---

## 2. Os dois fluxos

```mermaid
flowchart LR
    subgraph "Alimentar (ingestão)"
        A[Memória em texto] --> B[Chunking] --> C[Embeddings] --> D[(Banco vetorial)]
    end
    subgraph "Perguntar (consulta)"
        P[Pergunta] --> E[Embedding da pergunta] --> F{Busca por<br/>similaridade}
        D --> F
        F --> G[Top-K trechos] --> H[Prompt = regras + trechos + pergunta] --> I[LLM] --> R[Resposta com fontes]
    end
```

O fluxo **Alimentar** acontece uma vez por memória. O fluxo **Perguntar** acontece a cada pergunta.

---

## 3. Chunking — quebrar o texto em pedaços

**O quê:** dividir textos longos em pedaços de ~800 caracteres.

**Por quê:** cada pedaço vai virar *um* vetor. Se uma memória fala da infância, de uma viagem e
do primeiro emprego, um único vetor seria a "média" dos três assuntos e não combinaria bem com
nenhuma pergunta específica. Pedaços focados resultam numa busca precisa.

**Os dois ajustes:**
- `CHUNK_SIZE`: se for pequeno demais, o pedaço perde contexto ("ela foi adotada em 2020", mas ela quem?). Se for grande demais, a busca fica imprecisa.
- `CHUNK_OVERLAP`: repete o final de um pedaço no começo do próximo, para que uma informação que caiu na "fronteira" não se perca.

**Como cortamos:** de forma *recursiva*, respeitando a estrutura do texto. Primeiro tentamos por
parágrafo; se ainda ficar grande, por linha, depois por frase e por último por palavra. Assim
quase nunca cortamos uma frase no meio.

---

## 4. Embeddings — transformar significado em números

**O quê:** um modelo de IA lê um texto e devolve uma lista de números (um **vetor**; aqui são
384 números). É como uma "coordenada" do significado do texto.

**A mágica:** textos com **sentido** parecido ganham coordenadas próximas, mesmo sem nenhuma
palavra em comum:

```
"minha cachorra Mel"   →  [0.12, -0.40, 0.88, ...]  ┐ perto
"meu animal de estimação" → [0.10, -0.38, 0.85, ...] ┘
"meu salário em 2021"  →  [-0.70, 0.22, 0.05, ...]     longe
```

Uma busca por palavra-chave ("cachorra") não acharia "animal de estimação". A busca por
embedding acha. Isso se chama **busca semântica**.

**Similaridade de cosseno:** é a medida de "quão perto" estão dois vetores, de -1 a 1. Quanto
mais perto de 1, mais parecido. É o número `similaridade` que aparece nas fontes.

**Decisões do projeto:**
- **Modelo `multilingual-e5-small`**: entende português, é pequeno (~470 MB) e roda no seu computador, **grátis e sem enviar seus dados para fora**.
- **Prefixos `query:` / `passage:`**: esse modelo foi treinado sabendo diferenciar "texto guardado" de "pergunta". Marcar cada um melhora a busca.
- **Atenção:** pergunta e documentos **precisam** usar o mesmo modelo. Se você trocar o modelo, as coordenadas mudam e é preciso **reindexar** tudo.

---

## 5. Banco vetorial — guardar e buscar vetores

**O quê:** um banco de dados especializado em responder: *"quais vetores estão mais perto deste?"*

**Por que não um banco normal:** comparar a pergunta com milhões de vetores, um por um, é lento.
Bancos vetoriais usam índices aproximados (como o **HNSW**, um "grafo de vizinhos") que
encontram os mais próximos em milissegundos.

**O que guardamos para cada chunk:**
- o **texto** do chunk;
- o **vetor**;
- os **metadados**: de qual memória veio, categoria e data. Servem para citar a fonte e, no futuro, para filtrar (por exemplo, "só memórias de trabalho").

**Aprendizado do primeiro teste real:** com o modelo E5, o trecho certo teve similaridade
~0,87 e os errados ~0,82. Este modelo dá notas altas para tudo, então **a ordem importa mais que o
número**. Consequências: (1) um corte fixo do tipo "só acima de 0,8" não funciona; (2) trechos
irrelevantes também chegam ao LLM, e por isso o prompt manda ignorar o que não responde à
pergunta. Soluções futuras: re-ranking e filtro por categoria.

**Top-K:** quantos trechos trazemos por pergunta (`TOP_K=5`). Se forem poucos, a resposta pode
faltar. Se forem muitos, entra ruído e o custo do prompt aumenta.

**Decisão: fonte da verdade separada do índice**
- Tabela `memorias`: o texto original de tudo que a pessoa escreveu.
- Tabela `chunks`: os pedaços e vetores, **derivados** da tabela acima.

Se mudarmos o modelo de embeddings ou o tamanho do chunk, basta apagar os chunks e recalculá-los
a partir das memórias, sem perder nada. Na empresa é igual: o documento original é a verdade, e o
índice é descartável.

**Histórico:** o protótipo usava **ChromaDB** (banco vetorial local, sem servidor). Com vários
usuários, migramos para **pgvector** no Supabase: o mesmo Postgres guarda texto, vetores e login,
e aplica o isolamento por usuário. Outras opções de mercado: Qdrant, Weaviate, Pinecone.

---

## 6. Geração — o LLM escreve a resposta

Com os trechos em mãos, montamos um prompt em três partes:

1. **Instruções (system prompt):** "responda APENAS com base nas memórias; cite [1], [2]; se não souber, diga que não sabe."
2. **Contexto:** os trechos recuperados, numerados, com categoria e data.
3. **Pergunta** do usuário.

**Por que tanta regra?** Para combater a **alucinação**: sem instrução, o modelo poderia
"completar" com algo plausível porém falso sobre a sua vida. Exigir citações também deixa você
**conferir** de onde veio cada afirmação.

**Provedores atrás da mesma interface** (troca pelo `LLM_PROVIDER` no `.env`):
- **Gemini (API do Google):** tem **nível gratuito** (chave em aistudio.google.com). O preço do grátis: o Google pode usar os trechos e perguntas enviados para melhorar produtos, e pessoas podem lê-los. No pago, não.
- **Claude (API da Anthropic):** pago por uso, não incluso no plano Pro (que cobre só o app e o site). Não usa os dados para treino.
- **Ollama (local):** grátis e 100% privado, mas o computador precisa ficar ligado e ter memória suficiente.
- **Nenhum:** sem IA generativa; o app mostra as memórias encontradas.

**Assinatura × API:** Claude Pro, Gemini Pro e ChatGPT são planos para *pessoas* usarem os apps.
Para um *programa* chamar o modelo, usa-se a API, com cobrança e regras próprias.

**Degradação graciosa:** se o LLM falhar (limite diário, rede, chave inválida), o app não quebra:
mostra as memórias encontradas com um aviso. Um sistema bom continua útil quando uma peça cai.

**Sem IA, filtro "perto do melhor":** como o E5 dá notas parecidas para tudo, no modo sem IA o app
mostra só os trechos com nota até 0,03 abaixo da melhor. É uma **heurística** (regra prática
baseada nos testes), não uma garantia. Com IA isso não é preciso, porque o LLM ignora o irrelevante.

**`effort`:** no Claude, define quanto o modelo "pensa" antes de responder. `low` responde mais
rápido e gasta menos; `high` raciocina mais.

---

## 7. Multiusuário e segurança (Supabase)

Quando várias pessoas usam o mesmo app, o maior risco é **um usuário ver os dados de outro**.

**Onde os dados ficam:** no Supabase, que é um Postgres na nuvem com login pronto. A extensão
**pgvector** ensina o Postgres a guardar vetores e buscar os mais próximos, substituindo o
ChromaDB. As tabelas são `memorias` (texto original, a fonte da verdade) e `chunks` (pedaços e
vetores, o índice).

**Row Level Security (RLS):** cada linha tem um dono (`user_id`). O banco aplica, **em toda
consulta**, a regra "só devolva linhas onde o dono é quem está logado". Por que no banco e não
só no código? Porque código tem bug. Se um dia o app pedir "todas as memórias" por engano, o
banco devolve só as do usuário logado. É a última linha de defesa.

Testado com dois usuários simulados (Ana e Beto):

| Teste | Resultado |
|-------|-----------|
| Beto lista memórias | vê só a dele |
| Beto faz busca vetorial | não encontra nada da Ana |
| Beto tenta apagar a memória da Ana | 0 linhas apagadas |
| Ana busca filtrando por "família" | nada (a memória dela é de "finanças") |

**Como o login conversa com o banco:** ao entrar, o usuário recebe um **token** (JWT), uma
espécie de crachá assinado que diz "eu sou o usuário X". Toda chamada ao banco leva esse
crachá, e o RLS lê quem é o dono a partir dele. Por isso a API **nunca** deve usar a chave
administrativa (`service_role`), que ignora o RLS: ela sempre repassa o crachá do usuário.

**Login (Supabase Auth):**
- A senha nunca é guardada como foi digitada, só um *hash* (bcrypt), uma "impressão digital" que não dá para reverter.
- Ao entrar, a pessoa recebe um **access token (JWT)**, que dura ~1 hora e vai em toda chamada, e um **refresh token**, que renova o JWT sem pedir a senha de novo e mantém o app logado.
- **Confirmação de e-mail desligada** (igual ao projeto Finanças BM): o cadastro é instantâneo e nenhum e-mail é enviado. Motivo: o e-mail embutido do Supabase gratuito só chega a membros da organização. Preço: não se verifica se o e-mail é mesmo da pessoa. Por isso, o cadastro vai exigir **código de convite**, validado **no banco** (não só na tela, que pode ser contornada chamando a API direto).
- "Esqueci minha senha" depende de e-mail, então fica para quando houver um serviço de e-mail próprio (ex.: Resend).

**Teste real pela internet** (duas contas de verdade, mesmo caminho que o app usará):

| Tentativa | Resultado |
|-----------|-----------|
| Beto lê memórias | lista vazia (a da Ana é invisível) |
| Beto apaga a memória da Ana | 0 linhas apagadas |
| Beto cria memória em nome da Ana | bloqueado: HTTP 403, *violates row-level security policy* |
| Sem login, lê memórias | lista vazia |
| Conta da Ana excluída | a memória dela foi apagada junto (*cascade*) |

**Convites (cadastro fechado) — DESLIGADO:** a pedido do dono, o cadastro passou a ser livre (cada testador cria a própria conta). O trigger foi removido, mas tabelas e funções continuam no banco para religar se preciso. Os dados seguem isolados pelo RLS; o risco aberto é estranhos gastarem a cota grátis do Gemini. Como funcionava:
- Tabela `convites`: código aleatório de uso único, validade (14 dias), e-mail opcional.
- **Trigger** = regra que o banco executa sozinho a cada evento. Aqui ele roda a cada conta nova e **cancela o cadastro** se o código for inválido, vencido, já usado ou de outro e-mail. Como está no banco, vale para o app, para a API direta e até para o botão "Add user" do painel: o convite é a **única porta de entrada**.
- `FOR UPDATE` trava o convite durante o cadastro, para que duas pessoas não usem o mesmo código ao mesmo tempo (*condição de corrida*).
- Só **admins** geram convites, pela função `criar_convite`. O primeiro admin nasce de um convite especial (`torna_admin`), resolvendo o "ovo e a galinha".
- **`SECURITY DEFINER`**: a função roda com os poderes de quem a criou, passando por cima do RLS. O verificador do Supabase alerta sobre isso. Aqui é intencional: é a única porta para criar convites, e ela checa se quem chama é admin. Lição: **avisos de ferramentas apontam riscos, não erros**, e cada um precisa de análise.

Testado pela internet: sem código, código inventado, vencido, de outro e-mail e reutilizado foram **barrados**; usuário comum não consegue gerar convite, inserir convite direto nem se promover a admin.

**A API (FastAPI):** é o "garçom" entre o app e o banco. O app manda o pedido junto com o
crachá; a API faz o trabalho de IA (chunking, embeddings, chamada ao LLM) e repassa o **mesmo
crachá** ao Supabase. A API nunca decide sozinha o que a pessoa pode ver: quem decide é o banco.

**Transação ("tudo ou nada"):** salvar uma memória são dois passos (memória + chunks). A função
`salvar_memoria` faz os dois dentro de uma transação. Se o segundo falhar, o primeiro é desfeito,
e nunca sobra uma memória "órfã" que não aparece na busca.

**Teste real ponta a ponta** (API + modelo real + Supabase): "pet" encontrou a cachorra, "gasto
de moradia" encontrou o aluguel e "médico agendado" encontrou o dentista. O Beto não viu nem
apagou nada da Ana. Filtrar "médico agendado" só em `finanças` trouxe o aluguel: o filtro restringe
os candidatos, mas não garante relevância. É o LLM que precisa dizer "não encontrei".

**Filtro por categoria:** a função `buscar_chunks` aceita uma categoria opcional. "Quanto gastei…"
pode buscar só em `finanças`: menos candidatos, menos ruído.

**LGPD:** apagar uma memória apaga os chunks dela; excluir a conta apaga tudo da pessoa
(*on delete cascade*).

**Migrations:** o SQL que criou tudo isso fica salvo em `supabase/migrations/`. É a "receita"
versionada para recriar o banco em qualquer lugar.

---

## 8. O app (PWA)

**PWA (*Progressive Web App*):** um site que se comporta como app. Duas peças fazem isso:
- **Manifest** (`web/manifest.webmanifest`): nome, ícones e cores. Faz o celular oferecer
  "Adicionar à tela inicial" e abrir em tela cheia, sem barra do navegador.
- **Service worker** (`web/sw.js`): programa que o navegador guarda e que serve a "casca" do app
  (telas, estilos, ícones) do próprio celular, por isso abre rápido. **Decisão de privacidade:**
  ele nunca guarda memórias nem respostas, só a casca.

**XSS (*Cross-Site Scripting*):** ataque em que alguém escreve código dentro de um texto (ex.: uma
memória) e esse código "executa" na tela de quem vê. Defesa: todo texto vindo do usuário é exibido
como texto puro (`textContent`), nunca como HTML. Testado: uma memória com código malicioso apareceu
como texto e não executou.

**Sessão no celular:** o app guarda o crachá e, quando ele vence (~1 hora), usa o *refresh token*
para pegar outro sem pedir senha. Ao sair, a tela é limpa: quem entrar depois não vê nada.

**Design system (redesenho v1):** cores, raios, sombras e velocidades de animação são
**variáveis** no topo do `styles.css` (*design tokens*): mudar o tema é trocar poucos valores.
Técnicas usadas: vidro fosco (`backdrop-filter: blur`), fundo "aurora" animado só com CSS,
ícones do Lucide embutidos (funcionam offline), efeitos de hover só em aparelhos com mouse
(`@media (hover: hover)`) e respeito a quem pede "reduzir movimento" no sistema
(`prefers-reduced-motion`).

**Revisão visual v2:**
- O `<select>` nativo foi trocado por um **menu próprio**: a lista do `select` é desenhada pelo
  sistema operacional e o CSS não a alcança. O `select` continua existindo, escondido, guardando
  o valor (aparência nova, comportamento antigo), e um `MutationObserver` redesenha o menu
  quando as opções mudam.
- Vidro fosco (`backdrop-filter`) **não funciona dentro de outro vidro fosco**: a lista do menu
  usa fundo sólido.
- As respostas da IA vêm em marcação (negrito, listas, [1]). São formatadas montando os
  elementos um a um com `textContent`, nunca `innerHTML`, o que mantém a proteção contra XSS.

**Sugestão de categoria (classificação "zero-shot"):** ao parar de digitar por 1,5 s (*debounce*),
a IA escolhe entre as categorias **que a pessoa criou**, ou propõe uma nova. Usa **saída estruturada**:
o Gemini é obrigado a responder no esquema `{categoria, e_nova, motivo}`. Mesmo assim o código
confere (se a IA disser "existente" com um nome fora da lista, vira "nova"). Alternativa
considerada: comparar o embedding da memória com a média dos embeddings de cada categoria. É mais
barato, mas só funciona com muitas memórias já categorizadas e não propõe categorias novas.
Teste real: conta de luz → finanças; cardiologista → saúde; aula de violão → "hobbies" (nova).

**Áudio (falar em vez de digitar):** o app grava no formato nativo do aparelho (Chrome/Android:
WebM/Opus; iPhone: MP4/AAC) e a API manda o áudio ao Gemini, um **modelo multimodal** (entende
áudio, não só texto), que devolve a transcrição. Testado antes de programar: WebM, MP4 e WAV
funcionaram, apesar de WebM não estar na lista oficial. Opus comprime voz muito bem (20 KB contra
290 KB em WAV para o mesmo trecho), o que importa porque a Vercel limita cada envio a 4,5 MB.
Alternativa descartada: o reconhecimento de voz do navegador (Web Speech API), grátis mas instável
em PWA no iPhone. **Privacidade:** o áudio não é guardado, só o texto; com a IA desligada, o áudio
não sai do servidor. No Registrar, o texto vai para a caixa **para revisão** (transcrição erra
nomes) e dispara a sugestão de categoria. Teste de ponta a ponta com microfone falso do Chromium
"falando" um áudio gerado pela voz sintética do Gemini.

**Categorias:** cada pessoa cria as próprias; nada vem pré-definido. Sem categoria escolhida, a
memória vai para "geral" (criada só nesse caso).

**CORS:** por segurança, o navegador só deixa um site chamar uma API de **outro endereço** se a API
autorizar esse endereço. Quando o app for para a Vercel e a API ficar em outro lugar, o endereço do
app entra em `ALLOWED_ORIGINS`.

---

### 8.1 PWA completo: instalar, atalhos e sem internet

**Instalável ≠ instalado.** Manifest + ícones + service worker tornam o app *instalável* (o
diagnóstico do Chrome, `getInstallabilityErrors`, não aponta nenhum erro), mas quase ninguém acha
o "Instalar app" escondido no menu do navegador. Por isso o app oferece o próprio botão:
- **Android/computador:** o navegador dispara `beforeinstallprompt` quando o app é instalável. O app
  **segura** esse evento (`preventDefault`) e o dispara no botão "Instalar", na hora que o usuário
  quiser. O pedido só pode ser usado uma vez.
- **iPhone:** o Safari não tem esse evento; o botão abre um passo a passo (Compartilhar →
  Adicionar à Tela de Início).
- O botão some se o app já está instalado (`display-mode: standalone`) ou se a pessoa dispensou (×).

**Atalhos do ícone:** segurar o ícone instalado mostra "Perguntar" e "Registrar" (`shortcuts` no
manifest → `./?tela=registrar`). O service worker serve a mesma casca para qualquer `?tela=`
(`ignoreSearch`), então os atalhos abrem até sem internet.

**Cores de abertura:** `background_color`/`theme_color` do manifest iguais ao tema padrão (escuro),
para não piscar uma tela branca ao abrir.

**Sem internet:** uma faixa avisa quando a conexão cai (`offline`/`online` do navegador) e some
quando volta. A casca abre do cache; dados nunca ficam no cache (privacidade, seção 8).

### 8.2 Seus dados são seus: exportar e apagar a conta (LGPD)

**Dois direitos do titular** (Lei Geral de Proteção de Dados, art. 18): **portabilidade** (levar os
dados com você) e **eliminação** (pedir que sejam apagados). A política de privacidade já os prometia;
agora o app cumpre (Ajustes → Conta).

**Exportar** (`GET /conta/exportar`): um `.json` com memórias, categorias, ajustes, avaliações e o
vínculo do WhatsApp, só do dono do crachá (o RLS garante). Chunks e vetores ficam de fora: são
*derivados* do texto e se recalculam; incluí-los só deixaria o arquivo enorme. O arquivo é montado no
próprio aparelho, sem passar por nenhum armazenamento.

**Apagar** (`DELETE /conta`): irreversível, então tem três barreiras:
1. digitar **APAGAR** (e o botão só destrava com isso + a senha preenchida);
2. **reautenticação**: a senha é conferida de novo no servidor. Estar logado não basta: um celular
   desbloqueado com o app aberto não pode apagar a vida de alguém;
3. um `confirm()` final, "última chance".

**Como apaga tudo:** todas as tabelas do app apontam para o usuário com `ON DELETE CASCADE`
(conferido no catálogo do Postgres: memórias, chunks, categorias, ajustes, avaliações, vínculo e
códigos do WhatsApp). A função `apagar_minha_conta()` é `SECURITY DEFINER` (o usuário comum não pode
mexer em `auth.users`), mas só apaga `auth.uid()`: **quem chama, e mais ninguém**. Sem cascata em
alguma tabela, sobrariam dados órfãos, o que violaria a promessa de eliminação.

**Lição de interface:** um ícone reaproveitado pelo nome errado (`i-down` era o 👎 das avaliações)
apareceu como "polegar para baixo" nos botões *Instalar* e *Baixar meus dados*. Ícone novo
(`i-download`) e a conferência passou a ser olhar o botão, não só o fluxo.

## 9. Configurar o RAG pelo app (Ajustes)

Cada pessoa tem a **sua** configuração (tabela `config_rag`, com RLS). Sem configuração salva,
valem os padrões do servidor. Os limites (ex.: chunk entre 200 e 3.000) ficam **no banco**.

| Ajuste | O que muda | Trade-off |
|--------|------------|-----------|
| Tamanho do chunk | Em quantos caracteres a memória é quebrada | Menor = busca precisa, pouco contexto; maior = o contrário |
| Sobreposição | Quanto se repete entre pedaços vizinhos | Só age quando o texto quebra em partes menores que ela |
| Top-K | Quantos trechos vão para a IA | Poucos = pode faltar; muitos = ruído e lentidão |
| Margem de relevância | No modo sem IA, quão longe da melhor nota ainda aparece | Pequena = só o melhor; grande = mais ruído |
| Usar IA | Gerar resposta ou só mostrar memórias | Sem IA: grátis e nada vai para o Google |
| Modelo | Flash-Lite (rápido, mais cota) ou Flash (mais elaborado) | Qualidade × cota grátis |
| Instruções | Preferências de formato ("responda em tópicos") | Entram **depois** das regras e não podem anulá-las |

**Teste real (chunk 800 × 250)** numa memória de viagem com 3 parágrafos: com 800 virou 1 chunk
misturando Chile, Atacama e Santiago; com 250 virou 3 chunks, e a pergunta "quanto gastei?"
achou o trecho exato do gasto (0,79) bem à frente dos outros (0,67). Chunks menores, busca mais precisa.

**Reprocessar:** mudar o tamanho do chunk não altera as memórias antigas. O botão "Reprocessar"
refaz pedaços e vetores a partir do texto original (fonte da verdade), num único lote de
embeddings para gastar menos chamadas à API.

**Laboratório:** "testar chunking" mostra como um texto seria quebrado, sem salvar; cada
memória mostra os próprios chunks; cada fonte de resposta mostra a nota de similaridade.

**Editar memória:** se só a categoria ou a data mudam, os vetores são mantidos (economia de cota);
se o texto muda, chunks e vetores são refeitos numa transação.

---

## 10. Avaliação com "LLM como juiz" (`avaliacao/`)

**Por que avaliar:** testar "no olho" com 3 ou 4 perguntas não diz se uma mudança melhorou o
sistema **no geral**. Um **conjunto de avaliação** (perguntas fixas com respostas conhecidas)
rodado a cada mudança dá números comparáveis.

**O conjunto** (`avaliacao/conjunto.json`): 10 memórias fictícias e 14 perguntas de tipos
diferentes (fato, paráfrase, conta, juntar duas memórias, detalhe em texto longo e perguntas
**sem resposta**, para ver se o sistema inventa).

**Duas famílias de métricas:**
- **Busca** (por conta, sem IA): **recall@K** (das memórias certas, quantas vieram), **acerto@1**
  (a 1ª veio certa?), **MRR** (média de 1/posição da primeira certa).
- **Resposta** (decidida por um LLM juiz): **correta** (traz a informação esperada?) e **fiel**
  (tudo o que afirma está nas memórias entregues?). Separadas porque apontam para lugares
  diferentes: *correta mas infiel* = a IA chutou; *fiel mas incorreta* = a busca não trouxe o trecho.

**Decisões:**
- Roda num banco em memória (mesmo chunking, embeddings e LLM do app): repetível e não suja o Supabase.
- Juiz binário (passou/não passou) com justificativa: LLMs são inconsistentes com notas de 1 a 5.
- **Limitação:** Gemini julgando Gemini (viés de autopreferência). Em produção: juiz de outra
  família e conferência humana de uma amostra.

**O que aprendemos rodando:**
1. **Efeito teto:** com 10 memórias e top-K=5, tudo deu 100%. Teste fácil demais não distingue
   configurações. Apertando para top-K=1, a pergunta que precisa de duas memórias quebrou.
2. **Testar o juiz:** `avaliacao/testar_juiz.py` entrega respostas plantadas (certas e erradas).
   Um juiz que aprova tudo não serve.
3. **O juiz errou mesmo assim:** num caso real, leu errado se a pergunta tinha resposta. Correção:
   **o que o código sabe, o código decide** (o tipo da pergunta agora é informado explicitamente),
   e o caso virou teste do juiz. Sempre confira uma amostra à mão.
4. **Ruído:** a mesma pergunta passou numa rodada e falhou na outra. Diferença de 1 em 14 pode
   ser acaso. Avaliação séria usa conjuntos maiores e várias repetições.
5. **Problema real encontrado:** "tenho médico marcado?" → o Lembra achou o dentista, mas abriu
   a resposta com "não encontrei menção a médicos" (literal demais). Candidato a ajuste de prompt.

6. **Antes × depois do prompt "interpretar pelo sentido"** (3 repetições cada): empate em 100% em
   todas as métricas. A falha do "médico" é rara demais para aparecer em 3 tentativas (efeito teto).
   Decisão: adotar o v2, porque **não piorou nada** (inclusive admitir quando não sabe), trata uma
   falha real e alinha com o modo agente. Registro honesto: a prova foi de "não piorou", não de
   "melhorou". Para medir melhorias pequenas: conjunto mais difícil.

**Como usar:** `python avaliacao/avaliar.py --rotulo nome [--chunk-size N --top-k K]`, depois
`python avaliacao/comparar.py`. Mudança só vale se melhorar sem piorar outra métrica.

---

## 11. Importar conversas do WhatsApp

**Por que exportar:** a API oficial do WhatsApp não lê conversas pessoais. Exportar (conversa →
⋮ → Mais → Exportar conversa → Sem mídia) é o caminho oficial, e o usuário escolhe quais conversas entram.

**Leitura do arquivo (`src/lembra/whatsapp.py`):** Android e iPhone exportam em formatos
diferentes (`03/11/2026 14:05 - João: oi` × `[03/11/2026, 14:05:22] João: oi`). Mensagens com
várias linhas continuam sem cabeçalho e são juntadas. Ruído (aviso de criptografia, "mídia
oculta", mensagem apagada) é descartado.

**Chunking de conversa ≠ chunking de texto:** conversa não tem parágrafos; tem mensagens
curtas, autores e horários. A estratégia:
- quebrar por **sessão**: mais de 6 horas sem mensagem começa um bloco novo (assuntos mudam com o tempo);
- blocos grandes são divididos **entre mensagens**, nunca no meio de uma;
- cada bloco vira uma **memória**, com a data como metadado e um cabeçalho de contexto
  ("Conversa de WhatsApp "João" em 04/11/2026, entre Bruno, João Silva") que ajuda a busca.

**Prévia antes de salvar:** mostra mensagens, blocos, período e participantes **sem chamar
nenhuma IA**. Os embeddings saem em lotes de 100.

**Arquivos grandes (até 10 MB / 3000 blocos) sem o usuário dividir nada.** A Vercel limita cada
requisição (corpo de 4,5 MB e tempo máximo), então o **app** divide o arquivo no próprio aparelho
em partes de ~150 KB, sempre no início de uma mensagem, e envia uma por vez (limite de 200 blocos
por parte). Três cuidados:
- *Formato da data:* o app detecta dia/mês × mês/dia no **arquivo inteiro** e informa ao servidor,
  porque uma parte sozinha pode não ter nenhuma data que revele o formato.
- *Rede de segurança:* se uma parte passar de 200 blocos (conversa muito "picada"), o app a divide
  ao meio e tenta de novo, sozinho. Teste com 8 MB sintéticos: 130.400 mensagens antes e depois.
- *Continuar de onde parou:* se a cota da IA acabar no meio, o que foi salvo fica, e o botão
  retoma só as partes que faltam (nunca repete uma parte: isso duplicaria memórias).

**LGPD:** a conversa tem mensagens de outras pessoas. O app avisa para importar só o que o
usuário tem o direito de guardar.

### 11.1 O Lembra como contato no WhatsApp (bot oficial)

**Oficial × não oficial.** Há APIs "não oficiais" (Baileys, WAHA, Evolution) que conectam o
*seu* número como aparelho vinculado e leem todas as conversas. Elas violam os termos do
WhatsApp (banimento sem recurso), precisam de um servidor ligado 24 h e enxergam **tudo**. A
escolha foi a **Cloud API oficial da Meta**: o Lembra vira um contato; você encaminha ou
escreve o que quer guardar. O histórico continua entrando pela exportação (seção 11).

**Webhook.** Em vez de o Lembra perguntar "chegou mensagem?" a cada segundo (*polling*), a
Meta **chama** o nosso endereço `POST /whatsapp/webhook` quando algo acontece. Na hora de
cadastrar, a Meta faz um `GET` com um token combinado (`hub.verify_token`) e devolvemos um
"desafio": prova de que o endereço é nosso.

**Assinatura HMAC (quem está chamando?).** O webhook é público: qualquer pessoa pode mandar um
`POST` fingindo ser a Meta. A Meta calcula `HMAC-SHA256(segredo do app, corpo)` e envia no
cabeçalho `X-Hub-Signature-256`. Recalculamos com o mesmo segredo e comparamos:
- sobre os **bytes exatos** do corpo (antes de interpretar o JSON, que poderia mudar espaços);
- em **tempo constante** (`hmac.compare_digest`), porque uma comparação comum para na 1ª letra
  diferente, e medir esse tempo vazaria a assinatura aos poucos (*timing attack*).

**Agir em nome do usuário sem o login dele.** O app sempre manda o crachá (JWT) de quem está
logado, e o RLS faz o resto. No WhatsApp não há login. Duas saídas:

| | Chave de serviço (`service_role`) | **Crachá emitido pelo servidor** (escolhida) |
|---|---|---|
| Como | Chave-mestra que **ignora** o RLS | Com o segredo do Supabase, o servidor assina um JWT de 5 min com `sub` = o usuário dono do número |
| Se o código errar | Um `where` esquecido expõe **todos** os usuários | O banco continua aplicando o RLS: o pior caso fica no próprio usuário |
| Reuso | Reescrever cada consulta com filtro manual | Todo o RAG funciona igual (mesmo `RepositorioSupabase`) |

Um JWT é só `cabeçalho.conteúdo.assinatura` em base64; `emitir_jwt()` tem ~10 linhas. O
servidor também emite um crachá `service_role` de 60 s, mas ele só serve para **3 funções**
(dono do número, vincular, marcar processada): elas recusam qualquer outro papel.

**Vincular número ↔ conta.** No app, *Ajustes → WhatsApp → Gerar código*; no WhatsApp,
`VINCULAR K7PX2MQA`. Por que tanto cuidado: quem acertar o código de outra pessoa liga o
**próprio** número à conta **dela** e passa a ler suas memórias. Defesas:
- 8 caracteres de 32 símbolos sem ambíguos (sem 0/O, 1/I): 32⁸ ≈ 1 trilhão de combinações;
- vale **10 minutos** e **uma vez** (é apagado ao ser usado);
- no máximo **5 tentativas erradas por número por hora**;
- o app mostra o número vinculado e permite desvincular.

**Idempotência.** Se o servidor demora a responder, a Meta **reenvia** a mesma mensagem.
Sem cuidado, a memória seria salva duas vezes. Cada mensagem tem um id; antes de processar,
gravamos o id numa tabela com chave única. Se já existia, é reenvio e ignoramos.

**Quem decide a ação: regra, não IA.** Termina com "?" → pergunta; `VINCULAR` → vínculo;
`ajuda` → instruções; o resto → memória (aí sim a IA sugere a categoria). Regras são
previsíveis, grátis e instantâneas; a IA fica onde ela agrega (categoria, resposta, transcrição).
"Vincular" falado num áudio é recusado de propósito: transcrição pode errar letras.

**Lição do 1º teste real: o 9º dígito.** As mensagens chegavam (a tabela de idempotência
registrava cada uma), mas o Lembra não respondia. O WhatsApp entrega o remetente brasileiro no
formato antigo, sem o 9 (`55 31 8888-7777`, 12 dígitos), e a Meta recusava o envio para esse
formato (erro 131030). Correção: na hora de **enviar**, celular BR de 12 dígitos ganha o 9; para
**identificar** a pessoa, o número fica como veio. Diagnóstico: separar o caminho em etapas
(chegou? passou na assinatura? enviou?) e olhar a pista que cada etapa deixa.

**Custo.** Responder a quem escreveu para o bot (janela de 24 h) é gratuito ou tem franquia
mensal, conforme a regra vigente da Meta; o número de teste também é gratuito.

---

## 12. Agentes (modo agente, experimental)

Um **agente** é um LLM que recebe **ferramentas** (funções do nosso código) e decide sozinho quais
chamar, em que ordem, olhando os resultados antes de responder. O LLM só **pede**: quem executa e
controla é o código (`src/lembra/agente.py`).

```
Pergunta: "Quanto gasto por mês somando moradia e academia?"
  passo 1: buscar_memorias("moradia aluguel")   -> 3 trechos
  passo 2: buscar_memorias("academia")          -> 3 trechos
  passo 3: calcular("1800 + 450 + 120")         -> 2370
  resposta: "R$ 2.370 por mês [1] [2]"
```

**Ferramentas:** `buscar_memorias` (o RAG virou uma ferramenta, e o agente pode buscar várias vezes),
`listar_memorias` (filtro exato), `listar_categorias`, `calcular`, `data_de_hoje`, `dias_ate`.

**Decisões:**
- **Ciclo manual** (sem o modo automático da biblioteca), para ficar visível e controlável.
- **Limite de 5 passos:** sem limite, um agente pode entrar em ciclo e gastar cota.
- **Calculadora segura:** nunca `eval()`, que executaria qualquer código. Só números e `+ - * / ( )`.
  Testada contra tentativas de injetar código.
- **Erro de ferramenta vira informação** para o LLM, e não derruba o app. Se o agente inteiro
  falhar, o RAG normal assume (degradação graciosa).
- **"Como cheguei aqui":** cada resposta mostra as ferramentas usadas.
- Desligado por padrão: mais lento e gasta várias chamadas por pergunta.

**Lição do teste real:** o agente errou "quantos dias faltam para 21/08" (disse 352; o certo é
291) porque montou a conta somando meses de cabeça, e errou os meses. A calculadora somou certo
uma conta montada errada. **Ferramenta não corrige raciocínio errado: dê a ferramenta certa para
a tarefa.** Com `dias_ate` (datas calculadas em código), passou a acertar.

### 12.1 RAG que raciocina, não que copia (datas e recorrências)

**O problema relatado:** memória "reunião toda última quinta-feira do mês"; pergunta "quando é a
próxima?". A IA respondia "não encontrei" ou repetia a regra. Causa raiz: a busca (R) achava a
memória certa, mas a geração (G) **não sabia que dia era hoje**: sem esse dado, não há como calcular.

**O comportamento ideal de um RAG:** a busca traz os **fatos**; a geração **usa** os fatos para
responder à pergunta (calcula, compara, combina), em vez de devolver o trecho. Para isso o modelo
precisa do contexto que falta nas memórias, como a data de hoje.

**O que mudou:**
- *Modo normal:* `Hoje é quarta-feira, 04/11/2026.` vai **junto da pergunta**, mais uma regra nas
  instruções ("calcule a PRÓXIMA data concreta de recorrências"). Gemini real: "próxima reunião" →
  26/11/2026; "quantos dias faltam" → 22 (antes: "não encontrei").
- *Modo agente:* ferramenta `proxima_ocorrencia`. O modelo só **descreve a regra** em campos
  (`ordem_no_mes`, `ordem=-1`, `quinta-feira`) e o **Python calcula**. Modelos de linguagem erram
  aritmética de calendário; código não. Testes com datas conferidas no calendário (virada de ano,
  fevereiro, "5ª segunda do mês").

**E os tokens?** Medido: instruções ~220 tokens + memórias ~980; a data soma ~8 e a regra ~40
(≈ +4%). O grosso do custo é o top-K, não as instruções. Três cuidados:
- a data vai no **fim** do prompt: o começo (instruções) fica idêntico entre chamadas e continua
  aproveitando o **cache de prompt** do provedor;
- a conta sai da IA e vai para o Python (custo zero de tokens);
- a descrição da ferramenta avisa que ela já sabe a data de hoje: o agente deixou de chamar
  `data_de_hoje` antes (3 → 2 chamadas por pergunta = uma ida e volta a menos com a IA).

### 12.2 Conversa com memória: reescrever a pergunta (*query rewriting*)

**O problema:** cada pergunta era isolada. "Quanto gastei de mercado em outubro?" e depois "e em
setembro?": a busca procurava por "e em setembro?", cujo vetor não tem nada de "mercado".

**A técnica:** antes de buscar, uma chamada curta à IA lê as últimas 3 trocas e reescreve a
pergunta para fazer sentido sozinha ("Quanto gastei de mercado em setembro?"). Busca e resposta
usam a versão completa; o app mostra "Entendi como: …" (transparência: dá para ver se a IA entendeu
errado). Gemini real: "e o do meu pai?" → "Quando é o aniversário do meu pai?"; "e isso vence que
dia?" → "E o aluguel vence que dia?".

**Por que não só mandar o histórico junto?** Ajudaria a *resposta*, mas não a *busca* (o vetor de
"e em setembro?" continua vazio de sentido), e gastaria mais tokens em toda pergunta.

**Custos e cuidados:**
- só reescreve quando a pergunta *parece* depender da anterior (até 6 palavras, ou começa com
  "e/mas/também", ou usa "isso/dele/nesse…"); pergunta completa não paga a chamada extra;
- histórico curto (3 trocas, respostas cortadas) e **só na tela**: não fica no aparelho nem no
  servidor; "Nova conversa" zera;
- o histórico guarda a pergunta **já entendida**: na 3ª pergunta ("e em agosto?") o contexto
  ainda é "mercado", não "e em setembro?";
- a saída da IA é conferida (vazia ou longa demais → usa a original) e, se a reescrita falhar, a
  pergunta segue como veio; o vetor original (calculado em paralelo) só é descartado se reescreveu.

### 12.3 Quando o banco "some": projeto gratuito pausado (e como diagnosticar)

**O sintoma:** todas as perguntas falharam com "Algo deu errado" e, depois, com uma **página HTML inteira**
na tela ("supabase.co | 521: Web server is down"). **A causa:** o projeto gratuito do Supabase é
**pausado depois de ~7 dias sem uso**; pausado, o banco não responde e *todo* endpoint que o usa falha.

**Como foi diagnosticado (e o que quase me enganou):**
- Minha primeira suspeita foi uma mudança minha (fuso horário via `ZoneInfo`, que depende do banco de
  fusos do sistema). Era uma fragilidade real e foi corrigida (Brasília = −03:00 fixo, sem DST desde
  2019), mas **não era a causa**. Lição: duas explicações plausíveis; só a evidência separa.
- A evidência veio de pistas convergentes: nenhum registro de requisição no banco, o endereço do banco
  sem resposta, "database not accessible" e, por fim, `status: INACTIVE` na lista de projetos.

**O que mudou para isso não voltar a confundir:**
- Erro **legível**: resposta que não é JSON (página do Cloudflare) e falha de conexão viram
  "O banco de dados está indisponível no momento", com **HTTP 503** (antes: HTML cru, ou 400).
- Erro inesperado devolve o **tipo** do erro (`Erro interno do servidor (KeyError)`), não o texto
  (que pode ter segredo): a causa aparece na tela de quem testa.
- **Ping diário** (`vercel.json` → cron → `GET /saude/banco`): uma consulta mínima ao banco por dia.
  **Não funcionou como proteção:** o cron rodou nos dias 13, 14 e 15/11 (confirmado nos logs do
  Supabase, sempre com resposta 200) e o projeto foi pausado de novo no dia 16. A documentação do
  Supabase explica: ele pausa o projeto gratuito com pouca *atividade de usuário no banco* na semana
  ("algumas requisições por dia" costumam bastar), e 1 consulta sem login não conta. O endpoint segue
  útil como *health check* (503 se o banco estiver fora). Primeira decisão do dono: aceitar a pausa e
  reativar quando acontecer (a restauração leva de 30 a 40 minutos); a saída garantida é o plano Pro.
  **Lição:** eu havia afirmado que o ping evitaria a pausa sem ter evidência; só a observação (logs
  + a pausa acontecendo mesmo assim) derrubou a hipótese. Medir antes de prometer.
- **Pausado de novo (02/12), nova decisão: uma conta-robô que age como gente** (`lembra/manter_vivo.py`
  + `.github/workflows/manter-banco-vivo.yml`). A cada 4 horas o GitHub Actions roda um script que faz
  o que uma pessoa faz ao abrir o app: **entra** (login no Auth, que grava sessão no banco) e **lê** as
  próprias memórias, categorias e configuração **com o crachá dela**, passando pelo RLS. Diferenças para
  o ping antigo: 6 visitas por dia em vez de 1, com login em vez de anônimo, e tocando Auth + PostgREST.
  - **Por que no GitHub Actions e não na Vercel:** o cron da Vercel no plano grátis roda no máximo 1 vez
    por dia. O Actions permite qualquer intervalo (e é grátis em repositório público).
  - **Alarme de brinde:** se a visita falhar (banco fora, senha errada), o script sai com código 1, o job
    fica vermelho e o **GitHub manda e-mail** ao dono. Ou seja: mesmo que o Supabase pause assim mesmo,
    você fica sabendo na hora, e não pelos testadores.
  - **Armadilha do próprio GitHub:** em repositório público, agendamentos são desligados após 60 dias
    sem atividade. O último passo do workflow "religa" o próprio agendamento, o que zera esse prazo.
  - **Segredos:** só o e-mail e a senha da conta-robô (`ROBO_EMAIL`, `ROBO_SENHA`, em *Settings →
    Secrets and variables → Actions*). URL e chave *publishable* são públicas por natureza (quem protege
    os dados é o RLS) e ficam no próprio workflow. O script nunca imprime e-mail nem senha: o log do
    Actions de repositório público é público.
  - **Sem promessa:** o Supabase não publica a regra exata de "atividade". A hipótese é que login + leituras
    várias vezes ao dia contam como um usuário real. **Como medir:** se passar de 7 dias seguidos sem
    pausa (o que antes não acontecia), a hipótese se sustenta; se pausar, o e-mail avisa e a saída é o Pro.
  - **Conceito geral:** *keep-alive* / *heartbeat* sintético: tráfego artificial que imita o uso real para
    um sistema não "dormir", somado a *monitoramento sintético* (a mesma visita serve de teste de saúde).

**Conceito geral:** *dependência externa que falha* precisa de três coisas: mensagem que o usuário
entende, status HTTP que diz a verdade (503 = "o serviço de que dependo está fora", não 400 = "você
errou") e algo que a mantenha viva ou avise (monitoramento).

### 12.4 Dependência instável (LLM gratuito): tentar de novo e explicar

**O sintoma:** com o banco já no ar, a pergunta trouxe as memórias, mas a resposta escrita falhou ("o
serviço de IA está indisponível ou atingiu o limite"). O Gemini gratuito devolve de vez em quando **503**
("alta demanda", temporário) ou **429** (limite por minuto), e o app desistia na primeira falha.

**Retry com espera (*backoff*):** até 3 tentativas, esperando 1 s e 2,5 s, **só** para erros
temporários (429, 500, 502, 503, 504, queda de conexão). Erro que repetir não resolve (chave inválida,
modelo aposentado: 400, 401, 403, 404) falha na hora, sem gastar tempo nem cota. O tempo é limitado por dois
mecanismos: *timeout* de 10 s em cada chamada ao Gemini e um orçamento total de 12 s para o retry
(se a próxima espera estourar o orçamento, o erro é devolvido na hora). Sem timeout, uma chamada
pendurada consumiria a função inteira e o retry só pioraria.

**Dizer o motivo:** a mensagem passa a explicar o que houve ("está sobrecarregado", "atingiu o limite de
uso", "recusou o pedido (erro 404; pode ser a chave ou o modelo)"), com o código, **sem** o texto do
erro (pode ter detalhes internos). Antes, as três causas viravam a mesma frase e ninguém sabia qual era.

**Reserva para modelo aposentado:** se o `GEMINI_MODEL` configurado responder 404 (aposentado), o app
usa o apelido `gemini-flash-lite-latest`, registra um aviso no log e passa a usar o que funcionou.
Trade-off: ignora em silêncio o nome que o dono configurou (por isso o aviso). Só o 404 aciona a troca;
503/429 continuam no retry, e se o próprio padrão der 404 o erro sobe. 

**A causa real do 404 em produção (e a lição):** a hipótese inicial (variável `GEMINI_MODEL` antiga na
Vercel) estava **errada**: a variável estava correta. O log de produção dizia: *"models/gemini-flash-lite-latest
is not found for API version **v1**"*. O `pyproject` pedia `google-genai>=1.0` sem teto; a Vercel instalou
a 3.x, que passou a usar a API `v1` por padrão (a 2.x usava `v1beta`), e o apelido `-latest` só existe na
`v1beta`. Em desenvolvimento, a 2.x funcionava: "na minha máquina funciona" por diferença de versão da
dependência. Correção: `criar_cliente_gemini` fixa `api_version="v1beta"` em todos os clientes. O `pyproject` também ganhou teto de versão (`google-genai>=2.0,<4`).
**Lição:** o erro com o motivo na tela só dá o código; o texto completo estava no log (`vercel logs`).
Diagnosticar com evidência antes de apontar causa.

**Por que o modelo muda de nome:** o Google aposenta modelos (`gemini-2.5-flash-lite` e
`gemini-2.0-flash-lite` já respondem 404 "no longer available"). O app usa o apelido
`gemini-flash-lite-latest`, que o Google aponta para o modelo atual; nunca fixar o nome de um modelo.

## Desempenho: medir antes de otimizar

Medição de uma pergunta comum: o Gemini respondia em ~1 s (sem "pensar"); o lento eram duas
consultas ao banco de ~0,75 s cada. Causas e correções:
1. **Uma conexão nova por consulta** refazia o "aperto de mão" de criptografia (TLS). Agora uma
   **sessão HTTP reaproveitada** (*keep-alive*): 0,72 s para 0,23 s.
2. **Distância:** a função da Vercel rodava nos EUA e o banco está em São Paulo. Agora a região
   é **São Paulo (`gru1`)**, em `vercel.json`.
3. **Paralelismo:** a configuração do usuário e o embedding da pergunta são buscados **ao mesmo
   tempo**, porque um não depende do outro.

O modo agente é naturalmente mais lento: são várias idas ao LLM por pergunta.

## 13. Fine-tuning

### 13.1 "Treinar só a ponta" da busca: adaptador de embeddings (`finetuning/`)

- **Base congelada:** embeddings do Gemini. **Ponta treinável:** uma matriz W (768 × 768) aplicada
  ao vetor da pergunta (`q' = normaliza(q·W)`), começando como identidade.
- **Perda contrastiva (InfoNCE):** a memória certa deve vencer todas as outras.
- **Regularização:** um freio mantém W perto da identidade (poucos dados).
- **Dados sintéticos:** o Gemini inventou 170 perguntas para as 30 memórias. Treinar com as
  perguntas da prova seria "decorar a prova".
- **Validação (20% das sintéticas) e early stopping.**

**Lições do experimento:**
1. **Efeito teto na validação:** acerto@1 já era 100% antes do treino, e o early stopping guardou a
   matriz inicial. A correção foi usar a **perda de validação** (régua fina: com quanta folga a
   memória certa vence). Ela caiu de 0,71 para 0,40.
2. **O adaptador aprendeu, mas a prova não mudou** (acerto@1 88% → 88%). As falhas eram de
   **tempo** (aluguel antigo × atual), não de significado, e os dados de treino não ensinavam isso.
   **Fine-tuning só melhora o que os dados ensinam: diagnostique o tipo de erro antes de treinar.**
3. **A métrica final já era 100%** (o LLM resolve o conflito lendo as datas). Decisão: **não**
   colocar o adaptador em produção. Otimize onde a métrica final sofre.

### 13.3 Personalização: por que NÃO treinar a cada pergunta

Treinar a cada mensagem seria caro (GPU), instável (o modelo "esquece" o que sabia e pende para a
última conversa), impossível de avaliar antes de usar e fácil de "envenenar". Um checkbox de
"treinar" também não serve ao usuário comum. O que os produtos fazem, em duas camadas:

1. **Personalização sem treino (por usuário, instantânea):** um **perfil de estilo** nas
   instruções da IA. A cada 5 avaliações (👍/👎), a IA relê memórias recentes e avaliações e
   reescreve o perfil (no máximo 6 tópicos, sem fatos da vida). Visível e editável em Ajustes.
   Teste real: das memórias com "grana", "torrei", "rolê" e de dois 👎 em respostas longas, o perfil
   virou "linguagem informal… prefere respostas extremamente diretas e concisas".
2. **Fine-tuning periódico (para o app todo, nos bastidores):** os 👍/👎 viram dados; de tempos em
   tempos treina-se (ex.: LoRA) e **só publica se passar na avaliação**.

### 13.2 Conjunto de avaliação difícil (`avaliacao/conjunto_dificil.json`)

30 memórias com armadilhas: informação desatualizada, memórias parecidas, mesmo nome, contas
com 3 ou mais memórias, negação. Busca: acerto@1 de 88% (a régua mede alguma coisa). Respostas: 100%.

**Ampliado para 40 perguntas (05/11/2026)**, com o tipo novo **tempo** ("quantos dias faltam",
"próxima aula") e data de referência fixa (03/11/2026). Resultado: correta 98%, fiel 98%, recall
100%, acerto@1 91%; **tempo 100%** (as melhorias de data funcionaram). O único erro (d19, "quanto
o João pagou pela pousada?") foi **do juiz**: o Lembra disse corretamente que não sabe quanto cada um
pagou, e o juiz confundiu com o valor total (650). Lições:
- o juiz também precisa saber a data de referência (sem ela, "12/11/2026" parecia ano inventado);
- **efeito teto de novo:** 98% significa que este conjunto já não separa versões boas de ótimas.
  Para medir as próximas melhorias (busca híbrida, re-ranking) será preciso dificultar a **busca**
  (mais memórias, mais parecidas entre si), não as perguntas.

### 13.4 LoRA num modelo pequeno: o resultado (`finetuning/dados/resultado_lora.json`)

**O experimento.** Qwen2.5-0.5B-Instruct (0,5 bilhão de parâmetros, roda em computador comum).
O Gemini serviu de **professor**: respondeu 120 casos no formato do Lembra (destilação), e o
LoRA (r=8 na atenção, 1,08 milhão de parâmetros treináveis = 0,22% do modelo, arquivo de 4,4 MB)
aprendeu a imitar. Treino: 2 épocas, 18 minutos no processador, perda de 1,12 (início) para 0,34.
Prova: as 20 perguntas do **conjunto difícil**, que o treino nunca viu, com as mesmas memórias e
o mesmo juiz.

| Métrica | Sem LoRA | Com LoRA |
|---|---|---|
| Correta | 50% | **60%** |
| Fiel (não inventou) | 70% | **80%** |
| Admitiu não saber, quando era o caso | 0% | **50%** |
| Tempo médio por resposta (CPU) | 2,4 s | 2,7 s |

**O que o LoRA ensinou de fato: o comportamento, não o conhecimento.**
- **Formato e postura:** com LoRA, o modelo responde em frase completa, cita a fonte `[1]` e
  diz "Não encontrei isso nas memórias" quando não há resposta (0% → 50%). Sem LoRA, ele
  respondia "[3]" ou "sangue tipo A" para perguntas sem resposta: **inventava**.
- **Raciocínio não veio junto:** contas com várias memórias continuam erradas e até pioraram
  ("aluguel + condomínio + internet = 17.800"). Um modelo de 0,5 B não tem capacidade para
  isso, e 120 exemplos não criam essa capacidade. Ele também **exagerou** no "não sei" em 2
  perguntas que tinham resposta (d05, d12): aprendeu a recusa um pouco demais.
- **Português do modelo base:** "osartana" e "a sua mel" mostram que o modelo pequeno já
  escrevia mal o português; LoRA ajusta o estilo, não ensina a língua.

**Lições.**
1. *Fine-tuning ensina forma; RAG traz fatos.* Combinação clássica: LoRA para o jeito de
   responder, busca para o conteúdo.
2. *Com 20 perguntas, 10 pontos são 2 perguntas.* Há ruído. O ganho na fidelidade e no "admitir
   que não sabe" é consistente nos exemplos; o "correta +10%" sozinho não seria prova.
3. *Tamanho importa para raciocinar.* Para contas e datas, o caminho é o modo agente com
   ferramentas (`calcular`, `dias_ate`) ou um modelo maior, não mais treino no pequeno.
4. **Não vai para produção:** o Gemini responde 100% desse conjunto. O LoRA serve para o
   modo "100% local e privado" (Ollama), quando a privacidade valer mais que a precisão.

## 14. Glossário rápido

| Termo | Significado |
|-------|-------------|
| **LLM** | *Large Language Model*: o modelo que gera texto |
| **Token** | Pedaço de palavra; é a unidade de custo e de limite dos LLMs |
| **Janela de contexto** | Quanto texto o LLM consegue "ler" de uma vez |
| **Chunk** | Pedaço de um documento |
| **Embedding / vetor** | Lista de números que representa o significado de um texto |
| **Busca semântica** | Busca por significado, não por palavra exata |
| **Top-K** | Os K resultados mais parecidos |
| **Alucinação** | Quando o modelo inventa algo com confiança |
| **Grounding** | "Ancorar" a resposta em fontes fornecidas |
| **Re-ranking** | Segundo passo que reordena os resultados da busca com um modelo mais preciso |
| **Busca híbrida** | Combina busca por palavra-chave (BM25) com busca vetorial |
| **Quantização** | Comprimir um modelo (ex.: 16 bits → 4 bits) para rodar em hardware mais modesto |
| **Fine-tuning / LoRA** | Re-treinar um modelo; LoRA ajusta só uma pequena parte dele, de forma barata |
| **Agente** | LLM que escolhe e chama ferramentas em ciclo até resolver a tarefa |
| **Tool / ferramenta** | Função do seu código que o LLM pode pedir para executar |
| **Congelar camadas** | Impedir que parte do modelo mude durante o treino |
| **RLS** | *Row Level Security*: o banco filtra as linhas por usuário em toda consulta |
| **JWT** | "Crachá" digital assinado que prova quem é o usuário logado |
| **Migration** | Arquivo com as mudanças de estrutura do banco, versionado no Git |
| **Trigger** | Regra que o banco executa automaticamente quando algo acontece (ex.: nova conta) |
| **SECURITY DEFINER** | Função que roda com os poderes de quem a criou, e não de quem a chama |
| **Condição de corrida** | Bug em que duas operações simultâneas interferem uma na outra |
| **PWA** | Site instalável que se comporta como app |
| **Service worker** | Programa do navegador que guarda a "casca" do app para abrir rápido |
| **XSS** | Ataque em que código escondido num texto executa na tela de outra pessoa |
| **CORS** | Regra do navegador que controla quais sites podem chamar uma API |
| **Heurística** | Regra prática que funciona na maioria dos casos, sem garantia |
| **Conjunto de avaliação** | Perguntas fixas com respostas conhecidas, rodadas a cada mudança |
| **LLM como juiz** | Um modelo que avalia as respostas de outro segundo critérios claros |
| **Recall@K / MRR** | Métricas de busca: quantas certas vieram / em que posição veio a primeira certa |
| **Efeito teto** | Teste fácil demais: tudo passa e nada se compara |
| **PEFT** | *Parameter-Efficient Fine-Tuning*: família de técnicas (LoRA etc.) que treinam poucos parâmetros |
| **Webhook** | Endereço seu que outro serviço chama quando algo acontece (o contrário de ficar perguntando) |
| **HMAC** | Assinatura feita com um segredo compartilhado: prova que a mensagem veio de quem tem o segredo e não foi alterada |
| **Timing attack** | Descobrir um segredo medindo quanto tempo uma comparação demora |
| **Cache de prompt** | Desconto do provedor quando o começo do prompt se repete entre chamadas |
| **Query rewriting** | Reescrever a pergunta com o contexto da conversa antes de buscar |
| **Portabilidade / Eliminação** | Direitos da LGPD: levar os dados com você / pedir que sejam apagados |
| **Reautenticação** | Pedir a senha de novo antes de uma ação perigosa, mesmo com a sessão aberta |
| **503** | HTTP "serviço indisponível": o problema não é do pedido, e sim de algo de que o servidor depende |
| **Idempotência** | Processar a mesma coisa duas vezes dá o mesmo resultado que uma vez |
