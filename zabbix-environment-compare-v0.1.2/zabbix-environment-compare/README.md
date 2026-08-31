# Zabbix Environment Compare v0.1.2

## Correções da v0.1.2 — ambientes grandes / 502

Esta versão muda a estratégia de coleta para evitar `502 Bad Gateway` em ambientes com muitos hosts, itens e triggers.

- **Coleta por seção:** abrir Hosts não carrega mais itens/triggers/LLD; cada aba consulta somente o conjunto de dados necessário.
- **Batch por host IDs:** `item.get`, `trigger.get`, `discoveryrule.get`, prototypes e problemas são divididos em lotes configuráveis (`ZABBIX_BATCH_SIZE`, padrão 100).
- **Jobs de coleta:** a primeira carga/Atualizar inicia `POST /api/collect/...` e retorna imediatamente. A coleta continua no backend; o navegador consulta o job até concluir. Assim a coleta não fica presa ao timeout do reverse proxy.
- **Cache por frente + seção:** o resultado já normalizado é reutilizado na paginação/filtros; um LRU limita quantas seções pesadas ficam simultaneamente em memória.
- **Paginação server-side:** padrão 200 linhas por página (100/200/500/1000 na UI), evitando enviar dezenas de milhares de objetos em um único JSON ao navegador.
- **Filtros server-side:** host/nome/key/template raiz/diferenças, status e somente alertas são aplicados sobre o resultado completo no backend antes de paginar.
- **Console no portal:** mostra método da API, Zabbix/lado, lote atual, quantidade retornada, duração, job, trace ID e traceback quando houver erro. Os mesmos registros saem em `docker compose logs compare-backend`.
- **Timeouts configuráveis:** `ZABBIX_API_TIMEOUT_SECONDS` por chamada JSON-RPC; Nginx do frontend está com `proxy_read_timeout 900s` como proteção adicional.
- **Eventos em lotes:** `event.get` passa a consultar grupos de host IDs em lotes, deduplicar por `eventid` e aplicar o limite global aos eventos mais recentes.
- **Problemas em lotes:** `problem.get` é fragmentado e deduplicado por `eventid`.

### Variáveis recomendadas para o primeiro teste real

```env
ZABBIX_BATCH_SIZE=100
ZABBIX_API_TIMEOUT_SECONDS=180
CACHE_TTL_SECONDS=300
MAX_SECTION_CACHE_ENTRIES=4
CONSOLE_LOG_LIMIT=3000
```

Se a console mostrar que um lote específico de `item.get` ou `trigger.get` ainda fica pesado, reduza progressivamente:

```env
ZABBIX_BATCH_SIZE=50
```

ou, em ambiente muito grande/lento:

```env
ZABBIX_BATCH_SIZE=25
```

## Novidades preservadas da v0.1.1

- Itens e triggers mostram o **template raiz/original** percorrendo recursivamente `templateid`, sem limite fixo de níveis.
- A aba Templates continua restrita à cadeia de templates dos hosts da frente.
- Discoveries/LLD com filtros, condições, macro paths e overrides normalizados sem depender de IDs.

Portal **read-only** para comparar dois ambientes Zabbix da mesma versão por frentes/grupos operacionais. Foi pensado para cenários de migração/equalização em que os mesmos equipamentos estão sendo monitorados nos dois lados (por exemplo, dois serviços de proxy encaminhando dados para dois Zabbix Servers diferentes).

O sistema **não compara IDs** (`hostid`, `itemid`, `triggerid`, `eventid` etc.). IDs podem e normalmente serão diferentes entre os ambientes. A comparação usa nomes técnicos, keys e outras identidades lógicas.

## Objetivo

Criar frentes como:

- `Network` → grupo(s) `Network` no Zabbix 1 contra grupo(s) `Network` no Zabbix 2;
- `PAN/Network` → grupo(s) específico(s) de firewalls;
- `Linux` → um ou vários grupos de servidores;
- qualquer combinação de grupos distinta em cada lado.

Cada frente é criada e editada pela interface. O backend consulta somente os hosts que pertencem aos grupos daquela frente.

Por padrão, o **Zabbix 1 considera somente hosts ativos**. No Zabbix 2 hosts desabilitados continuam sendo carregados para que um host ativo na origem e desabilitado no destino apareça como divergência.

## Seções da comparação

### Configuração

- **Hosts**
  - nome técnico;
  - nome visível;
  - status;
  - descrição;
  - inventory mode;
  - todos os host groups do host;
  - templates diretamente ligados;
  - interfaces.
- **Templates**
  - descobre **somente** os templates ligados aos hosts da frente;
  - percorre recursivamente todos os templates-pai, sem limite fixo de níveis;
  - não carrega templates sem relação com os hosts selecionados;
  - compara por nome técnico;
  - grupos de template;
  - templates-pai;
  - tags;
  - macros (sem revelar `SECRET_TEXT`).
- **Itens**
  - identidade: `host técnico + key_`;
  - resolve e exibe o **template raiz** do item herdado seguindo `templateid` até o objeto original;
  - item criado diretamente no host é indicado como `Direto no host`;
  - nome, tipo, value type, status, delay, history, trends, units etc.;
  - preprocessing;
  - master item remapeado por identidade lógica;
  - interface;
  - value map pelo nome;
  - tags são mostradas também na seção de Tags.
- **Triggers**
  - identidade principal: hosts envolvidos + descrição;
  - resolve e exibe o **template raiz** da trigger herdada seguindo `templateid` até a trigger original;
  - expressões;
  - recovery expression;
  - prioridade/severidade;
  - status;
  - correlation/manual close;
  - tags;
  - dependências resolvidas pelo nome lógico da trigger, inclusive dependências fora do grupo quando a API permite resolvê-las.
- **Discoveries / LLD**
  - identidade: `host técnico + key_`;
  - configuração da regra;
  - filtro completo (`evaltype`, fórmula e condições);
  - preprocessing;
  - LLD macro paths (`lld_macro` + JSONPath/XPath);
  - overrides completos (ordem, stop, filtro, condições e operações);
  - IDs internos dos objetos LLD são ignorados; templates referenciados em overrides são comparados por nome;
  - lifetime/enabled lifetime;
  - master item lógico.
- **Tags**
  - tags diretas de host;
  - tags herdadas dos templates do host;
  - tags de item;
  - tags de trigger.
- **Macros**
  - macros definidas diretamente nos hosts da frente;
  - nome, tipo e descrição;
  - macros `SECRET_TEXT` têm o valor ocultado e são marcadas como não comparáveis por valor.

### Execução / saúde

- **Dados coletados**
  - compara o último valor disponível de cada item habilitado;
  - compara `lastclock` com tolerância configurável;
  - tolerância numérica configurável para valores;
  - indica item sem dado recente (`stale`).
- **Eventos**
  - janela configurável (padrão 24h);
  - eventos de trigger;
  - event IDs são ignorados;
  - pareamento por trigger lógica + valor do evento + severidade;
  - tolerância configurável de segundos entre os clocks;
  - limite de eventos por lado configurável para proteger a API.
- **Problemas atuais**
  - problemas não resolvidos;
  - trigger lógica;
  - severidade;
  - acknowledged;
  - suppressed;
  - tags.
- **Interfaces**
  - IP/DNS/porta/tipo/main/useip;
  - estado `available`;
  - texto de erro;
  - `errors_from`;
  - interfaces indisponíveis são destacadas.
- **Não suportados**
  - items com `state=1` ou erro;
  - triggers com estado desconhecido/erro;
  - regras LLD em estado não suportado/erro;
  - mostra se o problema existe só no Zabbix 1, só no Zabbix 2 ou nos dois.
- **Saúde LLD**
  - estado e erro da regra;
  - quantidade de itens descobertos;
  - itens marcados como `lost`;
  - quantidade de item prototypes;
  - diferenças de saúde entre os ambientes.

> **Dados coletados:** esta versão compara o **último dado de cada item**, não faz diff de todo o histórico do banco. Isso mantém a consulta utilizável em frentes com milhares de itens. Uma comparação histórica amostral/por janela pode ser adicionada depois sem mudar a arquitetura.

## Regras de identidade (IDs ignorados)

| Objeto | Identidade usada |
|---|---|
| Host | `host` (nome técnico) |
| Template | `host` do template (nome técnico) |
| Item | `host::key_` |
| LLD | `host::key_` |
| Trigger | hosts envolvidos + `description`; duplicatas são pareadas por expressão |
| Macro | `host::macro` |
| Tag | tipo do objeto + dono lógico + nome da tag |
| Interface | host + tipo + main + posição estável após ordenar endereço/porta |
| Evento | trigger lógica + value + severity + clock dentro da tolerância |
| Problema | trigger lógica |

## Coleta, jobs, cache e paginação

A v0.1.2 não cria mais um snapshot monolítico com todos os objetos. Cada seção tem um perfil de coleta próprio.

Exemplos:

- **Hosts:** `host.get` + grupos/interfaces/templates necessários à aba.
- **Itens:** hosts mínimos + `item.get` em lotes + somente a linhagem necessária para resolver o template raiz.
- **Dados coletados:** `item.get` em lotes trazendo somente identidade, status, `lastvalue`, `lastclock`, state/error.
- **Triggers:** `trigger.get` em lotes + linhagem/dependências necessárias.
- **Discoveries:** somente regras LLD e referências auxiliares necessárias.
- **Tags/Macros/Interfaces:** só os selects relacionados àquela visão.

Fluxo da interface:

```text
POST /api/collect/{front}/{section}
        ↓
job queued/running
        ↓
GET /api/collect/jobs/{job_id}
        ↓
completed
        ↓
GET /api/compare/{front}/{section}?page=...
```

Portanto uma coleta de vários minutos não depende de uma conexão HTTP aberta no navegador.

O cache é por **frente + seção**. O padrão é 300 segundos e, para limitar memória, somente as 4 seções mais recentemente usadas permanecem no cache (LRU).

```env
CACHE_TTL_SECONDS=300
MAX_SECTION_CACHE_ENTRIES=4
```

O botão **Atualizar agora** força uma nova coleta daquela seção. Trocar página ou filtro utiliza o cache existente.

## Rodar somente o portal (ambiente real)

Pré-requisitos:

- Docker Engine;
- Docker Compose v2.

```bash
cp .env.example .env
docker compose up -d --build compare-backend compare-frontend
```

Ou:

```bash
make up
```

Acesse:

```text
http://localhost:8195
```

Por padrão **nenhum Zabbix de laboratório sobe**.

Na aba **Conexões** configure:

- Zabbix 1;
- Zabbix 2;
- URL completa de `/api_jsonrpc.php`;
- API token ou usuário/senha;
- validação SSL.

Exemplo:

```text
https://zabbix1.empresa.local/api_jsonrpc.php
https://zabbix2.empresa.local/api_jsonrpc.php
```

O endereço precisa ser acessível **de dentro do container `compare-backend`**.

### Permissões

O portal de produção não chama métodos de criação/update/delete no Zabbix. Portanto, prefira um usuário/API token dedicado com:

- leitura dos host groups utilizados pelas frentes;
- permissão de chamada dos métodos de API de leitura necessários (`host.get`, `template.get`, `item.get`, `trigger.get`, `discoveryrule.get`, `itemprototype.get`, `triggerprototype.get`, `event.get`, `problem.get`, `hostgroup.get`, `apiinfo.version`).

O usuário também precisa ter acesso de leitura aos hosts/objetos que serão comparados.

## Criando uma frente

Abra **Frentes → Nova frente**.

Exemplo:

```text
Nome: Network

Zabbix 1:
  Network
  Network/Datacenter

Zabbix 2:
  Network
  Network/Datacenter
```

Ou os grupos podem ter nomes diferentes nos dois lados:

```text
Frente: PAN Network
Zabbix 1: PAN/network
Zabbix 2: Network/PaloAlto
```

O escopo de hosts vem da associação configurada. Porém, na comparação individual de um host, **todos os grupos aos quais aquele host pertence** são considerados. Portanto um host no grupo da frente que perdeu outro host group no Zabbix 2 aparecerá como diferente.

## Laboratório opcional via profile

O laboratório só sobe quando o profile `lab` é explicitamente ativado:

```bash
docker compose --profile lab up -d --build
```

Ou:

```bash
make lab
```

URLs:

| Serviço | URL/porta |
|---|---|
| Compare Portal | http://localhost:8195 |
| Zabbix 1 LAB | http://localhost:8181 |
| Zabbix 2 LAB | http://localhost:8182 |
| Zabbix Server 1 | localhost:10161 |
| Zabbix Server 2 | localhost:10162 |

Credenciais dos dois Zabbix LAB:

```text
Admin / zabbix
```

Os nomes de cookie dos dois frontends Zabbix são diferentes, então é possível manter os dois logados no navegador ao mesmo tempo.

### O que o seed cria

O serviço `compare-lab-seed` aguarda as duas APIs e cria divergências propositalmente:

- grupo `LAB/Network`;
- grupo adicional `LAB/Shared`;
- host `cmp-router-01` nos dois lados, mas com IP diferente;
- `cmp-switch-01` somente no Zabbix 1;
- `cmp-firewall-extra` somente no Zabbix 2;
- macro `{$LAB_SITE}` com valor A/B;
- itens iguais, diferentes e exclusivos de um lado;
- trigger `LAB metric high` com prioridade diferente;
- LLD `lab.discovery` com lifetime, filtro, macro path e override diferentes;
- dados enviados via `history.push` com valor propositalmente diferente;
- LLD válido no Zabbix 1 e payload inválido no Zabbix 2 para produzir erro de discovery;
- tentativa de item interno intencionalmente inválido no Zabbix 2 para produzir `not supported` (se o patch level rejeitar o item já no `item.create`, o seed apenas registra aviso e continua);
- grupo de template `LAB/Templates`;
- cadeia de cinco níveis `LAB Template Network → LAB Template Layer 4 → LAB Template Layer 3 → LAB Template Layer 2 → LAB Template Root`;
- item `lab.root.metric` e trigger `LAB inherited root trigger` criados no `LAB Template Root` e herdados até o host, para validar a coluna **Template raiz**;
- diferença proposital de configuração no template raiz.

A frente padrão `LAB / Network` já aponta `LAB/Network` → `LAB/Network`.

Depois que o seed terminar, aguarde alguns segundos para o Zabbix processar trigger/LLD/eventos e abra o portal.

O seed é one-shot. O estado esperado após execução bem-sucedida é:

```text
zbx-compare-lab-seed   Exited (0)
```

### Parar somente o laboratório

Sem derrubar o backend/frontend do portal:

```bash
make lab-down
```

Ou:

```bash
docker compose --profile lab stop \
  compare-zbx1-db compare-zbx1-server compare-zbx1-web \
  compare-zbx2-db compare-zbx2-server compare-zbx2-web compare-lab-seed
```

Para apagar totalmente os bancos do laboratório e recriar:

```bash
make lab-reset
```

## Builds em rede com inspeção TLS / certificado corporativo

Mantive a customização solicitada nos Dockerfiles.

`.env`:

```env
PIP_INDEX_URL=https://pypi.org/simple
PIP_TRUSTED_HOST=pypi.org files.pythonhosted.org
NPM_REGISTRY=https://registry.npmjs.org/
NPM_STRICT_SSL=false
```

Para Nexus/Artifactory interno, por exemplo:

```env
PIP_INDEX_URL=https://nexus.empresa.local/repository/pypi/simple
PIP_TRUSTED_HOST=nexus.empresa.local
NPM_REGISTRY=https://nexus.empresa.local/repository/npm/
NPM_STRICT_SSL=false
```

Essa configuração afeta o download das dependências durante o **build**. A validação TLS da API do Zabbix é configurada separadamente na tela **Conexões**.

## Segurança

O frontend não possui autenticação própria. Mesmo sendo read-only em relação ao Zabbix:

- não publique `8195` diretamente na Internet;
- use VPN/rede administrativa/reverse proxy com controle de acesso;
- `data/settings.json` contém URLs e credenciais/tokens configurados;
- não versione `data/settings.json`;
- use token dedicado somente de leitura sempre que possível.

## SECRET_TEXT

A API do Zabbix não retorna o valor de macros do tipo `Secret macro`. Por isso:

- presença é comparada;
- nome é comparado;
- tipo é comparado;
- descrição é comparada;
- **valor secreto não é comparado**.

O portal mostra um aviso nesses casos, sem tentar inferir ou revelar o segredo.

## Performance / tuning

Para o ambiente real, comece com:

```env
ZABBIX_BATCH_SIZE=100
ZABBIX_API_TIMEOUT_SECONDS=180
CACHE_TTL_SECONDS=300
MAX_SECTION_CACHE_ENTRIES=4
```

A console permite identificar o gargalo. Exemplo:

```text
Network/items/ab12cd34 | Zabbix 1: item.get: lote 7/24 (100 IDs)
source                  | Zabbix 1: → item.get
source                  | Zabbix 1: ✓ item.get 18432 registro(s) em 11.8s
Network/items/ab12cd34 | Zabbix 1: item.get: lote 7/24 retornou 18432 registro(s)
```

Se um lote chegar perto do timeout, reduza `ZABBIX_BATCH_SIZE`. Se todos os lotes forem rápidos, 100–200 costuma reduzir a quantidade total de round-trips.

Crie frentes coerentes por domínio operacional sempre que possível; além de facilitar a correção manual, isso limita o volume de cada coleta.

Eventos continuam protegidos por `max_events_per_side` e janela temporal.

## Exportação

Cada seção pode ser exportada pelo navegador como **JSON/CSV da página atualmente carregada**. Isso evita construir um arquivo gigantesco no browser em ambientes com centenas de milhares de linhas.

A contagem dos cards continua sendo global para toda a seção; a paginação informa quantas linhas restaram depois dos filtros.

## Endpoints

```text
GET  /api/health
GET  /api/config
PUT  /api/config
POST /api/test-connections
GET  /api/groups

GET    /api/fronts
POST   /api/fronts
PUT    /api/fronts/{id}
DELETE /api/fronts/{id}

POST /api/cache/clear

POST /api/collect/{front_id}/{section}
GET  /api/collect/jobs/{job_id}
GET  /api/collect/status/{front_id}/{section}

GET    /api/logs
DELETE /api/logs

GET  /api/compare/{front_id}/{section}
```

Seções válidas:

```text
hosts
templates
items
triggers
discoveries
tags
macros
data
events
problems
interfaces
unsupported
lld_health
```

Para forçar uma nova coleta (mesmo fluxo usado pelo botão **Atualizar agora**):

```text
POST /api/collect/{front_id}/{section}?refresh=true
```

O `GET /api/compare/...` é usado para paginação/filtro depois que a seção já estiver em cache. Existe um caminho síncrono legado com `refresh=true`, mas a interface não o utiliza porque o job é mais seguro em ambientes grandes.

## Testes locais do backend

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

## Estrutura

```text
zabbix-environment-compare/
├── backend/
│   ├── app/
│   │   ├── comparison.py
│   │   ├── main.py
│   │   ├── models.py
│   │   └── zabbix_client.py
│   ├── Dockerfile
│   ├── requirements.txt
│   └── seed_lab.py
├── frontend/
│   ├── src/
│   │   ├── main.tsx
│   │   └── styles.css
│   ├── nginx/default.conf
│   ├── Dockerfile
│   └── package.json
├── tests/
├── data/
├── .env.example
├── docker-compose.yml
├── Makefile
└── README.md
```

## Estado de validação desta entrega

- módulos Python compilados com sucesso;
- testes automatizados do backend: **14/14**;
- testes adicionais validam que `item.get` é realmente quebrado em lotes e que a seção Hosts não consulta Items/Triggers/LLD;
- endpoints `/api/health`, `/api/fronts`, `/api/config`, `/api/logs` validados com FastAPI TestClient;
- fluxo de job `POST /api/collect` → polling → `GET /api/compare` validado com TestClient;
- `docker-compose.yml` validado como YAML e contém os 9 serviços esperados;
- TypeScript/JSX da nova interface (paginação + console + job status) passou pela checagem sintática com stubs locais;
- este runtime não consegue baixar as dependências npm do registry (timeout/DNS), portanto o `npm run build` real precisa ocorrer no Docker da sua máquina — o Dockerfile mantém `NPM_STRICT_SSL=false` conforme solicitado;
- este runtime não possui Docker Engine, então a inicialização real dos containers continua sendo validada na sua máquina.
