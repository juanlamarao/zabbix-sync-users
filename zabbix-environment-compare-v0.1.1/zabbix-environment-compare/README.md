# Zabbix Environment Compare v0.1.1

## Novidades da v0.1.1

- Itens e triggers agora mostram o **template raiz/original** da entidade, percorrendo recursivamente toda a cadeia `templateid` até a origem, sem limite fixo de níveis.
- O template raiz também entra no objeto normalizado; portanto uma mudança de origem do item/trigger pode aparecer como divergência mesmo quando o restante da configuração estiver igual.
- A tabela de Itens/Triggers ganhou a coluna **Template raiz** (Z1/Z2) e o CSV ganhou `root_template_z1` / `root_template_z2`.
- A aba **Templates continua restrita aos templates relacionados aos hosts da frente**: templates diretamente ligados + todos os templates-pai alcançáveis recursivamente. Ela não varre o catálogo inteiro do Zabbix.
- Discoveries/LLD passam a destacar explicitamente **filter/conditions, LLD macro paths e overrides**; o detalhe completo fica no diff/payload normalizado.
- IDs internos de filters/macro paths/overrides são removidos da comparação. Referências `templateid` dentro de overrides são convertidas para **nome do template**, evitando falso positivo entre ambientes.
- O laboratório agora cria uma cadeia de **5 níveis de templates**, com item e trigger originados no template raiz, para validar a resolução de causa raiz.
- O LLD do laboratório agora possui filter, macro path e override propositalmente diferentes entre Zabbix 1 e Zabbix 2.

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

## Cache

Hosts, templates, items, triggers, LLD, tags, macros e interfaces são coletados em um **snapshot por frente** e mantidos em cache por alguns segundos (padrão `45s`). Isso evita consultar novamente milhares de objetos toda vez que o usuário troca de aba.

O botão **Atualizar** força uma nova coleta.

Eventos e problemas usam a frente/snapshot corrente e os parâmetros de janela configurados.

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

## Performance

Para ambientes grandes:

1. crie frentes menores por domínio operacional;
2. mantenha o cache ativo;
3. use Eventos com janela razoável (24h é o padrão);
4. reduza `max_events_per_side` se uma frente gerar muitos eventos;
5. aumente a janela/tolerância somente quando necessário.

Variável:

```env
CACHE_TTL_SECONDS=45
```

## Exportação

Cada seção pode ser exportada pelo navegador como:

- JSON completo;
- CSV das linhas filtradas.

Isso ajuda a criar uma lista manual de equalização por frente.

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

Para forçar uma nova coleta:

```text
GET /api/compare/{front_id}/{section}?refresh=true
```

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
- testes automatizados do backend: **12/12**;
- `docker-compose.yml` validado como YAML e contém os 9 serviços esperados;
- compatibilidade de parâmetros sensíveis checada contra a API Zabbix 7.0 (incluindo `selectValueMap`, `selectItemDiscovery`, `selectInheritedTags`, `template.get`, `problem.get`);
- foi removido `selectDiscoveryData` de `itemprototype.get`, porque esse parâmetro não existe no ramo 7.0;
- o ambiente em que o pacote foi gerado não possui Docker Engine, então a inicialização real dos containers precisa ser feita na máquina de validação;
- a instalação npm não pôde ser concluída neste ambiente por indisponibilidade DNS para `registry.npmjs.org`; o Dockerfile mantém `NPM_STRICT_SSL=false`, mas isso não resolve DNS. O TypeScript/JSX foi analisado pelo compilador até a etapa em que faltam as dependências React/Vite.
