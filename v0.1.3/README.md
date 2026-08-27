# Zabbix Sync Manager

## Correções da versão 0.1.3

- Corrige a senha do usuário de laboratório `sync.demo` para respeitar a política de senha do Zabbix 7.0.22 (não contém username, nome ou sobrenome).
- O `sync-backend` não depende mais do sucesso do `lab-seed`; o seed é apenas dado de demonstração e não bloqueia o portal.
- O `lab-seed` continua idempotente para os objetos já criados e pode ser executado novamente após uma falha parcial.
- A senha de laboratório pode ser sobrescrita por `LAB_USER_PASSWORD` no `.env`.

- Corrigidas as URLs internas do laboratório para `http://zbx1-web:8080/api_jsonrpc.php` e `http://zbx2-web:8080/api_jsonrpc.php`.
- Adicionada migração automática de `data/connections.json` criado pelas versões 0.1.0/0.1.1, sem apagar configurações reais/customizadas.
- Separados os cookies de sessão dos dois frontends com `ZBX_SESSION_NAME`, permitindo manter Zabbix 1 e Zabbix 2 logados ao mesmo tempo em `localhost:8081` e `localhost:8082`.
- Aumentada a tolerância do `lab-seed` durante a primeira inicialização dos bancos/Zabbix Server.
- O backend do portal agora só inicia depois que o `lab-seed` confirma que as duas APIs estão prontas, evitando o 502 transitório durante a primeira criação dos bancos.

## Correções da versão 0.1.1

- Corrigido o build do frontend com TypeScript 5.8 (`TS5096`) removendo `allowImportingTsExtensions` do `tsconfig.node.json`.


Portal sem autenticação para comparar e sincronizar seletivamente configurações de um **Zabbix 1 (origem)** para um **Zabbix 2 (destino)**.

Escopo implementado:

- usuários;
- grupos de usuários;
- roles de usuários;
- media types;
- trigger actions (`eventsource = 0`);
- scripts globais.

A sincronização é **unidirecional (Zabbix 1 → Zabbix 2)**, trabalha por **nome lógico** e não tenta reaproveitar IDs do ambiente de origem.

## O que o frontend faz

- lista todos os objetos do Zabbix 1 por categoria;
- mostra o estado no Zabbix 2: `Ausente`, `Diferente` ou `Equalizado`;
- permite filtrar por nome e status;
- permite marcar individualmente por checkbox;
- permite selecionar somente pendentes ou todos os itens visíveis;
- gera um **preview** antes da alteração;
- mostra dependências adicionadas automaticamente e simula dependências que serão criadas no mesmo plano;
- invalida o preview se a seleção/opções forem alteradas;
- executa um preflight no backend antes da primeira escrita e bloqueia o plano quando alguma referência não pode ser resolvida;
- executa create/update e mostra o resultado item a item.

## Dependências tratadas

O backend remapeia IDs do Zabbix 1 para IDs do Zabbix 2 usando nomes/chaves lógicas.

- usuário → role, user groups e media types de suas mídias;
- script → user group e host group de restrição;
- trigger action → media type, user group, user, script, host, host group, template e trigger;
- user group → host group/template group de permissões e tag filters.

Se `Incluir dependências automaticamente` estiver ativo, dependências que também fazem parte do escopo do portal são adicionadas ao plano automaticamente. Hosts, host groups, templates, template groups e triggers **não são migrados por este portal**; quando forem referenciados, precisam existir previamente no Zabbix 2.

## Importante sobre usuários

A senha de um usuário é `write-only` na API do Zabbix. Portanto:

- usuário que já existe no Zabbix 2: a senha do destino é preservada;
- usuário novo: o portal exige uma **senha temporária** antes do sync.

## Importante sobre segredos

Senhas/segredos de media types e scripts podem não ser retornados pela API. O portal não usa esses campos na comparação e não sobrescreve um segredo quando o Zabbix 1 o devolve vazio/mascarado. Depois da migração, valide manualmente credenciais SMTP, SSH e integrações que dependam de segredo.

## Modo de equalização

O portal faz **create/update**, mas **não apaga objetos extras do Zabbix 2**. Isso é proposital para reduzir o risco operacional.

## Subindo o laboratório completo

Pré-requisitos:

- Docker Engine;
- Docker Compose v2.

Na raiz do projeto:

```bash
cp .env.example .env
docker compose up -d --build
```

Serviços:

| Serviço | URL/porta |
|---|---|
| Sync Manager | http://localhost:8095 |
| Zabbix 1 | http://localhost:8081 |
| Zabbix 2 | http://localhost:8082 |
| Zabbix server 1 | localhost:10061 |
| Zabbix server 2 | localhost:10062 |

> Os dois frontends usam nomes de cookie diferentes. Portanto, abrir `localhost:8081` e `localhost:8082` simultaneamente não deve mais derrubar a sessão do outro ambiente.

Credencial padrão dos dois Zabbix de laboratório:

- usuário: `Admin`
- senha: `zabbix`

O serviço `lab-seed` aguarda as APIs ficarem prontas e cria no **Zabbix 1** objetos de teste com prefixo `SYNC -` e o usuário `sync.demo`. No **Zabbix 2**, ele cria uma versão propositalmente divergente do media type `SYNC - Webhook Demo` para validar o fluxo de `UPDATE`.

Senha do usuário de teste criado diretamente no Zabbix 1:

```text
N7!xQ4@pL2#vR8-k
```

Para migrar esse usuário para o Zabbix 2 pelo portal, informe outra senha temporária no campo do Sync Manager.

## Primeiro teste sugerido

1. Abra `http://localhost:8095`.
2. Aguarde o inventário carregar.
3. Em **Media types**, o `SYNC - Webhook Demo` deve aparecer como `Diferente`.
4. Em **Roles**, **Grupos**, **Scripts**, **Usuários** e **Trigger actions**, os objetos `SYNC` devem aparecer como ausentes no destino.
5. Selecione `SYNC - Notify Demo` em Trigger actions.
6. Deixe `Incluir dependências automaticamente` ativo.
7. Informe uma senha temporária forte para o novo usuário que será incluído como dependência, caso o plano inclua esse usuário.
8. Clique em **Gerar preview**.
9. Confira o plano e clique em **Sincronizar agora**.
10. Atualize o inventário e confira os status.

> A action demo referencia o user group e o media type; ela não referencia host/trigger, então o primeiro teste funciona mesmo nos Zabbix vazios do laboratório.

## Usando com seus Zabbix reais

Abra a aba **Conexões** e configure, para cada lado:

- URL completa de `api_jsonrpc.php` que o container `sync-backend` consiga acessar;
- usuário/senha de um Super Admin **ou** API token com permissões suficientes;
- validação SSL ligada/desligada conforme seu ambiente.

Para o escopo completo (especialmente usuários, roles, grupos e media types), use uma credencial Super Admin. A própria documentação do Zabbix restringe várias dessas operações a Super Admin.

Exemplo de URL:

```text
https://zabbix1.exemplo.local/api_jsonrpc.php
```

## Segurança

O frontend foi feito **sem autenticação**, conforme solicitado. Ele permite disparar alterações administrativas no Zabbix 2. Portanto:

- não exponha a porta `8095` diretamente à Internet;
- coloque o serviço atrás de VPN, firewall, rede administrativa ou reverse proxy com controle de acesso;
- proteja o arquivo `data/connections.json`, pois ele guarda as credenciais configuradas no portal;
- prefira API tokens dedicados em produção.

## Estrutura

```text
zabbix-sync-manager/
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   └── zabbix_sync.py
│   ├── Dockerfile
│   ├── requirements.txt
│   └── seed_lab.py
├── frontend/
│   ├── src/
│   ├── nginx/default.conf
│   └── Dockerfile
├── data/
├── docker-compose.yml
├── Makefile
└── README.md
```

## Endpoints do backend

- `GET /api/health`
- `GET /api/config`
- `PUT /api/config`
- `POST /api/test-connections`
- `GET /api/inventory`
- `POST /api/preview`
- `POST /api/sync`


## Validações incluídas

O projeto inclui testes de lógica em `tests/test_sync_logic.py`. Para executá-los fora dos containers:

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests/test_sync_logic.py
```

Eles cobrem filtragem de campos condicionais de media types/scripts, dependências automáticas, simulação de dependências planejadas e remapeamento de usuários.

## Solução de problemas do laboratório

Se você veio da versão 0.1.0/0.1.1/0.1.2 e já possui `data/connections.json`, a 0.1.3 mantém a migração automática das duas URLs internas antigas. Não é necessário apagar os volumes nem perder os objetos criados nos Zabbix.

Para confirmar as URLs usadas pelo backend:

```bash
docker compose exec sync-backend python -c "from app.main import load_config; print(load_config())"
```

No laboratório, elas devem conter `zbx1-web:8080` e `zbx2-web:8080`.

Para acompanhar somente os componentes relevantes:

```bash
docker compose logs -f sync-backend lab-seed zbx1-web zbx2-web
```

## Reset completo do laboratório

```bash
docker compose down -v --remove-orphans
docker compose up -d --build
```

Ou:

```bash
make reset
```

Isso apaga os bancos de laboratório e recria os dois ambientes do zero.
