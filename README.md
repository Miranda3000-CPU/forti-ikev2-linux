# FortiClient IKEv2/IPsec em Docker Compose

Container Docker com **strongSwan** para estabelecer túneis VPN IKEv2/IPsec com gateways FortiGate/FortiClient, apresentando IP fixo dedicado (`10.64.4.10`), arquitetura moderna baseada em **VICI/swanctl** e suporte a múltiplos ambientes (LAN e Produção Externa).

---

## 📜 Histórico & Evolução do Projeto (Git Log)

A evolução do projeto ao longo dos commits reflete a otimização contínua de desempenho, estabilidade e segurança:

1. **`b553767` / `8668dd3` — Inicialização do projeto**:
   - Criação da primeira versão da documentação, `Dockerfile` e `docker-compose.yml`.
   - Setup inicial baseado no daemon `strongSwan` clássico.

2. **`fc8fcf7` — Alinhamento com exportação do FortiGate (`FGT.conf`)**:
   - Adaptação das propostas criptográficas IKEv2/ESP, tempos de vida (*lifetimes* de 86400s / 43200s), DPD (Dead Peer Detection) e Keep-Alive de NAT alinhados com o arquivo de exportação real do FortiGate (`FGT.conf`).

3. **`e9a5e94` — Isolamento em Sub-rede Docker**:
   - Introdução de sub-rede dedicada no Docker Compose para permitir que outros containers se conectem ou compartilhem o stack de rede com IP previsível.

4. **`64f61fc` — Suporte a Produção Externa e Script de Deploy**:
   - Criação do script `./deploy-production.sh` e do template `.env.production.example` para suporte a servidores de produção em IP externo (`177.74.2.190`) conectando ao IP público do FortiGate (`177.74.61.33`).

5. **`c1605c2` — Migração Arquitetural para VICI/swanctl e Ajuste de Rotas**:
   - **Substituição do `ipsec` (starter/stroke) pelo daemon `charon` direto + `swanctl` via socket VICI (`unix:///var/run/charon.vici`)**.
   - **Eliminação de dependências do módulo de kernel `af_key` (PF_KEY)**: O processamento de pacotes IPsec utiliza exclusivamente o subsistema `kernel-netlink/XFRM` do kernel Linux.
   - Remoção de comandos `ip rule add` conflitantes em namespaces Docker isolados.

6. **Fixação de IP Estático do Container (`10.64.4.10`)**:
   - Definição da sub-rede Docker como `10.64.4.0/24` e fixação do IP do container `forticlient-vpn` em `10.64.4.10` via IPAM no `docker-compose.yml`, garantindo roteamento determinístico.

---

## 🛠️ Como Funciona (Arquitetura)

### Diagrama de Funcionamento

```
┌──────────────────────────────────────────────────────────────────────────┐
│                             Host Server                                  │
├──────────────────────────────────────────────────────────────────────────┤
│                                                                          │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │ Container: forticlient-vpn (IP Fixo: 10.64.4.10)                   │  │
│  │ Rede: forticlient-vpn-net (Subnet: 10.64.4.0/24)                    │  │
│  │                                                                    │  │
│  │  ┌──────────────────────────────────────────────────────────────┐  │  │
│  │  │ strongSwan charon daemon (processo direto, sem starter)       │  │  │
│  │  │ - Control Interface: VICI socket (/var/run/charon.vici)        │  │  │
│  │  │ - Kernel Interface: kernel-netlink (AF_NETLINK / XFRM)         │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  │                                 ▲                                  │  │
│  │                                 │ (swanctl via VICI)               │  │
│  │  ┌──────────────────────────────┴──────────────────────────────┐  │  │
│  │  │ entrypoint.sh (gera vpn.conf e carrega conexões via VICI)     │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  └────────────────────────────────────────────────────────────────────┘  │
│                                    │                                     │
│  ┌─────────────────────────────────┴──────────────────────────────────┐  │
│  │ Containers Clientes (opção: network_mode: "service:vpn")            │  │
│  └────────────────────────────────────────────────────────────────────┘  │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ (Encapsulamento UDP 4500 / IPsec)
                                     ▼
                    ┌─────────────────────────────────┐
                    │      Gateway FortiGate VPN      │
                    │   (IP LAN ou IP Público)        │
                    └─────────────────────────────────┘
```

### Componentes Internos
- **`charon`**: Daemon nativo de IKEv2 do strongSwan, iniciado diretamente em background no container.
- **VICI / `swanctl`**: Interface moderna em C/IPC baseada em UNIX sockets que substitui a interface `stroke` (obsoleta).
- **`kernel-netlink` / XFRM**: O gerenciamento de SAs (Security Associations) e SPs (Security Policies) é feito via AF_NETLINK direto no kernel Linux, sem necessidade de dispositivos `/dev/net/tun` ou sockets `af_key`.
- **Autenticação Dupla**:
  - **Fase 1 (IKE_SA)**: Autenticação via Chave Pré-Compartilhada (PSK).
  - **Fase 2 (CHILD_SA)**: Autenticação do usuário via EAP-MSCHAPv2.

---

## 📌 Quando se Usa

Este container é indicado para:
1. **Acesso a Redes Privadas Corporativas a partir de Containers**: Quando microsserviços, aplicações web ou bots rodando em Docker precisam acessar bancos de dados, APIs ou servidores internos protegidos por um firewall FortiGate.
2. **Ambientes onde o Host não pode instalar FortiClient VPN**: Elimina a necessidade de instalar o cliente FortiClient GUI ou de gerenciar drivers TUN/TAP no sistema operacional do servidor host.
3. **Servidores em Cloud/External VPS que precisam de túnel seguro com a LAN da empresa**: Permite que uma máquina remota se conecte com a rede corporativa interna usando IPsec dial-up.
4. **Necessidade de IP Interno Fixo para o Container (`10.64.4.10`)**: Ideal quando outros containers ou regras de roteamento do host dependem de um IP de origem fixo e conhecido no Docker network bridge.

---

## 🚀 Como se Usa

### 1. Configuração do Ambiente

Crie o arquivo `.env` a partir do modelo apropriado:

```sh
# Para ambiente de testes / LAN local:
cp .env.example .env

# Ou para ambiente de producao:
cp .env.production.example .env
```

Edite o arquivo `.env` com as credenciais da VPN:

```env
VPN_GATEWAY=10.55.1.100       # IP do FortiGate (LAN) ou IP publico em Produção
VPN_USER=meu.usuario           # Usuário VPN
VPN_PASSWORD=minha-senha       # Senha do usuário
VPN_PSK=chave-pre-compartilhada # PSK do FortiGate

VPN_CONTAINER_IP=10.64.4.10    # IP fixo atribuído ao container
VPN_DOCKER_SUBNET=10.64.4.0/24 # Sub-rede Docker dedicada
```

### 2. Inicialização do Container

Suba o container com o Docker Compose:

```sh
docker compose up -d --build
```

Acompanhe a inicialização nos logs:

```sh
docker compose logs -f vpn
```

### 3. Validação do Túnel VPN

Aguarde cerca de 10 a 15 segundos e verifique as SAs ativas:

```sh
docker compose exec vpn swanctl --list-sas
```

> **Resultado Esperado:** A saída deve exibir a SA IKE e a CHILD_SA no estado `ESTABLISHED` / `INSTALLED`.

---

## 🌍 Produção: Servidor Externo vs LAN

| Característica | Ambiente LAN Local | Ambiente Produção (Servidor Externo) |
|---|---|---|
| **Servidor Host** | Máquina local / VM na mesma rede física | Servidor VPS/Cloud Externo (ex: `177.74.2.190`) |
| **Gateway FortiGate** | IP Privado LAN (ex: `10.55.1.100`) | IP Público (ex: `177.74.61.33`) |
| **Encapsulamento** | NAT-T (UDP 4500) ou UDP 500 | NAT-T forçado (`VPN_FORCE_ENCAPSULATION=yes`, UDP 4500) |
| **Arquivo de Configuração** | `.env` | `.env.production` |
| **Deployment** | `docker compose up -d` local | Script automatizado `./deploy-production.sh` |

### Deploy Automatizado em Produção (Servidor Externo)

O projeto inclui o script `deploy-production.sh` para realizar o deploy remoto em servidor de produção via SSH:

```sh
# Preencha o arquivo .env.production com credenciais de produção
cp .env.production.example .env.production
nano .env.production

# Execute o script de deploy automatizado
./deploy-production.sh
```

O script realiza as seguintes etapas:
1. Envia `.env.production` para o servidor remoto (`$PROD_HOST`).
2. Executa `docker compose down` no servidor.
3. Constrói e reinicia a aplicação com `docker compose up -d --build`.
4. Aguarda o término do healthcheck (30s) e valida a conexão via `swanctl --list-sas`.

---

## 🔗 Compartilhando a Rede da VPN com Outros Containers

Para que uma aplicação (ex: um script Python, container Node.js, cliente cURL ou banco de dados) utilize diretamente o túnel VPN, compartilhe a pilha de rede do container VPN no seu `docker-compose.yml`:

```yaml
services:
  vpn:
    build: .
    container_name: forticlient-vpn
    env_file:
      - .env
    cap_drop:
      - ALL
    cap_add:
      - NET_ADMIN
      - NET_BIND_SERVICE
    restart: unless-stopped
    networks:
      vpn_net:
        ipv4_address: ${VPN_CONTAINER_IP:-10.64.4.10}

  # Aplicação consumidora que acessa a VPN:
  minha-app:
    image: curlimages/curl:latest
    network_mode: "service:vpn"
    depends_on:
      vpn:
        condition: service_healthy
    command: ["curl", "-v", "http://10.55.1.50/api"]
```

Com `network_mode: "service:vpn"`, o container `minha-app` assume exatamente o mesmo namespace de rede do `forticlient-vpn` (IP `10.64.4.10`), roteando todo o seu tráfego através do túnel IPsec.

---

## 🛠️ Comandos de Diagnóstico Úteis

```sh
# Verificar status resumido do túnel
docker compose exec vpn swanctl --list-sas

# Listar todas as conexões configuradas
docker compose exec vpn swanctl --list-conns

# Reiniciar manualmente o túnel VPN
docker compose exec vpn swanctl --initiate --child forticlient

# Executar o healthcheck do container
docker compose exec vpn /healthcheck.sh && echo "OK" || echo "FALHA"

# Inspecionar tabela de roteamento e políticas XFRM
docker compose exec vpn ip route list
docker compose exec vpn ip xfrm policy
```
