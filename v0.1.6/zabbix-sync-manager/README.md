# Zabbix Sync Manager

## Versão 0.1.6 — proteção contra IDs locais

Esta versão transforma a regra arquitetural **“identidade lógica primeiro; ID do destino somente no último momento”** em uma validação obrigatória do backend.

Principais mudanças:

- todo payload de preview/preflight/sync passa por uma **proteção de identidade** antes de chamar a API do Zabbix 2;
- IDs relacionais são aceitos somente quando pertencem ao snapshot do Zabbix 2 (ou são placeholders planejados durante o preview);
- sentinelas semânticas do Zabbix, como `hostid=0` para host atual, continuam permitidas;
- campos locais internos retornados pela API (`operationid`, `actionid`, `opmessage_grpid`, `opmessage_usrid`, `opcommand_hstid`, `opcommand_grpid`, `opgroupid`, `optemplateid`, `optagid`, `opconditionid`, `conditionid`) são removidos/bloqueados;
- qualquer novo campo com formato `...id` que não esteja explicitamente classificado é bloqueado por padrão (fail closed);
- `formulaid` de Action é exceção explícita, pois é uma identidade lógica arbitrária da fórmula e não um ID de banco;
- Trigger Actions continuam remapeando Host Group, Host, Trigger e Template por identidade lógica; o código também trata defensivamente referência a Service por nome quando presente em objetos Action;
- o terminal de logs mostra linhas de validação da proteção de identidade durante preview, preflight e sync;
- versão da API `/api/health` atualizada para `0.1.6`.

### Matriz de identidade lógica

| Objeto/referência | Identidade usada entre instâncias |
|---|---|
| Role | `name` |
| User Group | `name` |
| User | `username` |
| Media Type | `name` |
| Script | `menu_path + name` |
| Trigger Action | `name` |
| Host Group | `name` |
| Template Group | `name` |
| Host | nome técnico `host` |
| Template | nome técnico `host` |
| Trigger | `host técnico + descrição` |
| Service | `name` (exige correspondência única) |
| Frontend Module | `module.id` estável; nunca `moduleid` do banco |

### Laboratório opcional

Uso real (somente portal):

```bash
docker compose up -d --build
```

Laboratório completo, quando necessário:

```bash
docker compose --profile lab up -d --build
```

Sem `--profile lab`, apenas `sync-backend` e `sync-frontend` são iniciados.

### Validação automatizada

A suíte desta versão possui **27 testes**, incluindo IDs propositalmente diferentes entre origem e destino, bloqueio de ID desconhecido, módulos/Services de Role, Scripts por chave composta e referências de Actions.

## Correções da versão 0.1.5

- Auditoria completa de referências locais entre instâncias: IDs do Zabbix 1 nunca são reutilizados como identidade no Zabbix 2.
- Roles: `services.read.list[].serviceid` e `services.write.list[].serviceid` agora são traduzidos `serviceid Z1 -> nome do Service -> serviceid Z2`.
- Roles: se o Service não existir de forma única por nome no destino, o preview bloqueia antes de qualquer escrita.
- Scripts: a identidade lógica passou a respeitar a unicidade real do Zabbix 7.0, `name + menu_path`, em vez de `scriptid` ou nome isolado. No portal, scripts com menu aparecem como `menu_path / nome`.
- Actions: remoção defensiva de IDs internos/read-only de linhas de operação (`operationid`, `opmessage_grpid`, `opcommand_hstid`, etc.) antes de criar/atualizar.
- Actions: o valor especial `hostid=0` (host atual) é preservado como sentinela e não é tratado como ID de banco.
- Os IDs Z1/Z2 mostrados na tabela são apenas diagnóstico local; seleção, comparação e sincronização usam chaves lógicas.
- Testes ampliados para garantir remapeamento de Role/Service, User Group, Script, User e referências de Action com IDs diferentes entre os dois ambientes.

### Regra de identidade entre instâncias

O Sync Manager usa IDs apenas na chamada final da API quando o próprio Zabbix exige um ID. Esse ID é sempre obtido **no destino**, depois de localizar o objeto por uma identidade portátil:

| Objeto/referência | Identidade portátil |
|---|---|
| Role | nome |
| User group | nome |
| User | username |
| Media type | nome |
| Script | `menu_path + nome` |
| Action | nome (somente trigger actions neste projeto) |
| Host group / Template group | nome |
| Host | nome técnico `host` |
| Template | nome técnico `host` |
| Trigger | host técnico + descrição; bloqueia se houver ambiguidade |
| Service usado em Role | nome; bloqueia se não for único |
| Frontend module usado em Role | `module.id` estável do módulo (não `moduleid` do banco) |

IDs do destino (`roleid`, `usrgrpid`, `serviceid`, etc.) aparecem no payload final porque a API do Zabbix os exige, mas são resolvidos no Zabbix 2 imediatamente antes da operação.

Portal sem autenticação para comparar e sincronizar seletivamente configurações de um **Zabbix 1 (origem)** para um **Zabbix 2 (destino)**.

## Versão 0.1.4

### Correção de Roles

A v0.1.3 copiava `rules.modules[].moduleid` diretamente do Zabbix 1 para o Zabbix 2. Esse campo é um ID local do banco e não é portátil entre instalações.

A v0.1.4:

- consulta `module.get` nos dois ambientes;
- identifica o módulo pelo `id` estável definido pelo módulo (com `relative_path` como fallback);
- remapeia para o `moduleid` real do Zabbix 2 no `role.create`/`role.update`;
- ignora referências de módulo com `moduleid` vazio, que são inválidas para escrita;
- bloqueia o preview com mensagem clara se a Role usa um módulo que não existe no destino;
- compara Roles usando a identidade estável do módulo, evitando marcar como diferente apenas porque os IDs locais são diferentes.

Isso corrige erros como:

```text
Zabbix 2 / role.create: Invalid params. - Module with ID "" is not available for user role "...".
```

### Terminal de logs no frontend

Preview e Sync possuem agora um painel de debug imediatamente abaixo dos botões de ação.

O terminal:

- possui altura fixa;
- possui rolagem vertical e horizontal;
- não força a rolagem para o final quando chegam novos logs;
- mostra em tempo real as etapas de snapshot, dependências, preflight, categoria, método API, create/update, warnings e erros;
- possui botão **Limpar**;
- mostra o estado `Na fila`, `Executando`, `Concluído` ou `Falhou`.

O backend também grava os erros relevantes no stdout do container. Exemplo:

```bash
docker compose logs -f sync-backend
```

### Laboratório opcional

Os dois Zabbix de teste não são mais obrigatórios.

Por padrão:

```bash
docker compose up -d --build
```

sobe somente:

```text
sync-backend
sync-frontend
```

Para subir também o laboratório:

```bash
docker compose --profile lab up -d --build
```

Isso adiciona:

```text
zbx1-db
zbx1-server
zbx1-web
zbx2-db
zbx2-server
zbx2-web
lab-seed
```

Os volumes dos bancos continuam definidos e não são apagados ao parar o laboratório, desde que você não use `-v`.

## Escopo implementado

- usuários;
- grupos de usuários;
- roles de usuários;
- media types;
- trigger actions (`eventsource = 0`);
- scripts globais.

A sincronização é **unidirecional Zabbix 1 → Zabbix 2**, trabalha por nomes/chaves lógicas e não reaproveita IDs do ambiente de origem quando esses IDs são locais ao banco.

## Fluxo do frontend

- lista objetos do Zabbix 1;
- mostra o estado no Zabbix 2: `Ausente`, `Diferente` ou `Equalizado`;
- permite filtrar e selecionar individualmente;
- gera Preview antes da alteração;
- adiciona dependências internas automaticamente quando solicitado;
- executa preflight antes da primeira escrita;
- bloqueia o plano quando uma referência externa não pode ser resolvida;
- executa create/update e apresenta resultado item a item;
- exibe logs em tempo real durante Preview e Sync.

## Ordem de sincronização

O backend aplica objetos nesta ordem:

```text
Roles
  ↓
Media types
  ↓
User groups
  ↓
Scripts
  ↓
Users
  ↓
Trigger actions
```

Assim um usuário que depende de uma Role nova só é criado após a Role ter sido criada com sucesso.

## Dependências tratadas

- usuário → role, user groups e media types das mídias;
- script → user group e host group de restrição;
- trigger action → media type, user group, user, script, host, host group, template e trigger;
- user group → host group/template group de permissões e tag filters;
- role → módulos de frontend, com remapeamento entre os IDs locais dos dois ambientes.

Hosts, host groups, templates, template groups, triggers e módulos de frontend **não são instalados/migrados pelo portal**. Quando forem referenciados, precisam existir previamente no Zabbix 2.

## Usuários

A senha de um usuário é write-only na API do Zabbix.

- usuário já existente no Zabbix 2: senha do destino preservada;
- usuário novo: informar senha temporária no portal.

## Segredos

Senhas/segredos de media types e scripts podem não ser retornados pela API. O portal não sobrescreve um segredo quando o Zabbix 1 o devolve vazio ou mascarado. Valide manualmente credenciais SMTP, SSH e integrações após a migração.

## Usando somente com ambientes reais

### Primeira subida

```bash
cp .env.example .env
docker compose up -d --build
```

Acesse:

```text
http://localhost:8095
```

Vá para **Conexões** e configure:

- URL completa de `api_jsonrpc.php` do Zabbix 1;
- URL completa de `api_jsonrpc.php` do Zabbix 2;
- usuário/senha Super Admin ou API token com permissões suficientes;
- validação TLS/SSL de acordo com o ambiente.

Para sincronizar Roles/Users/User Groups/Media Types, use credencial Super Admin.

### Atualizando da v0.1.3

Se você substituir os arquivos na mesma pasta, mantenha:

```text
data/connections.json
```

Se extrair a v0.1.4 em uma pasta nova, copie o `data/connections.json` da instalação anterior para a nova pasta antes de subir os containers.

Se os Zabbix de laboratório da v0.1.3 ainda estiverem rodando e você quiser ficar somente com o portal:

```bash
docker compose --profile lab down --remove-orphans
docker compose up -d --build
```

**Não use `-v`** se quiser preservar os bancos de laboratório para uso futuro.

## Laboratório

Para iniciar portal + laboratório:

```bash
docker compose --profile lab up -d --build
```

URLs:

| Serviço | URL/porta |
|---|---|
| Sync Manager | http://localhost:8095 |
| Zabbix 1 | http://localhost:8081 |
| Zabbix 2 | http://localhost:8082 |
| Zabbix server 1 | localhost:10061 |
| Zabbix server 2 | localhost:10062 |

Credencial padrão do laboratório:

```text
Admin / zabbix
```

Usuário de demonstração no Zabbix 1:

```text
sync.demo
N7!xQ4@pL2#vR8-k
```

## Logs

Logs do portal:

```bash
docker compose logs -f sync-backend sync-frontend
```

Logs incluindo laboratório:

```bash
docker compose --profile lab logs -f
```

O terminal da própria tela é a forma recomendada de acompanhar uma operação de Preview/Sync.

## Endpoints

Compatibilidade síncrona:

- `GET /api/health`
- `GET /api/config`
- `PUT /api/config`
- `POST /api/test-connections`
- `GET /api/inventory`
- `POST /api/preview`
- `POST /api/sync`

Jobs com log em tempo real usados pelo frontend:

- `POST /api/jobs/preview`
- `POST /api/jobs/sync`
- `GET /api/jobs/{job_id}`

## Segurança

O frontend não possui autenticação, conforme solicitado.

- não exponha a porta 8095 diretamente à Internet;
- use VPN, firewall, rede administrativa ou reverse proxy com controle de acesso;
- proteja `data/connections.json`;
- prefira tokens dedicados em produção.

## Testes

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests/test_sync_logic.py
```

A v0.1.4 inclui testes específicos de remapeamento de módulos de Roles, além dos testes anteriores de dependências e payloads.
