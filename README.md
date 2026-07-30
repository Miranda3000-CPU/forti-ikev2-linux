# FortiClient IKEv2/IPsec em Docker Compose

Container Docker com **strongSwan** para estabelecer túneis VPN IKEv2/IPsec com gateways FortiGate/FortiClient, com solicitação de **IP Virtual Fixo no túnel IPsec (`VPN_VIRTUAL_IP=10.64.4.10/32`)**, arquitetura moderna baseada em **VICI/swanctl** e suporte a múltiplos ambientes (LAN e Produção Externa).

---

## 📜 Histórico & Evolução do Projeto (Git Log)

A evolução do projeto ao longo dos commits reflete a otimização contínua de desempenho, estabilidade e segurança:

1. **`b553767` / `8668dd3` — Inicialização do projeto**:
   - Criação da primeira versão da documentação, `Dockerfile` e `docker-compose.yml`.
   - Setup inicial baseado no daemon `strongSwan` clássico.

2. **`fc8fcf7` — Alinhamento com exportação do FortiGate (`FGT.conf`)**:
   - Adaptação das propostas criptográficas IKEv2/ESP, tempos de vida (*lifetimes* de 86400s / 43200s), DPD (Dead Peer Detection) e Keep-Alive de NAT alinhados com o arquivo de exportação real do FortiGate (`FGT.conf`).

3. **`e9a5e94` — Isolamento em Sub-rede Docker**:
   - Introdução de sub-rede dedicada no Docker Compose para permitir que outros containers se conectem ou compartilhem a pilha de rede.

4. **`64f61fc` — Suporte a Produção Externa e Script de Deploy**:
   - Criação do script `./deploy-production.sh` e do template `.env.production.example` para suporte a servidores de produção em IP externo (`177.74.2.190`) conectando ao IP público do FortiGate (`177.74.61.33`).

5. **`c1605c2` — Migração Arquitetural para VICI/swanctl e Ajuste de Rotas**:
   - **Substituição do `ipsec` (starter/stroke) pelo daemon `charon` direto + `swanctl` via socket VICI (`unix:///var/run/charon.vici`)**.
   - **Eliminação de dependências do módulo de kernel `af_key` (PF_KEY)**: O processamento de pacotes IPsec utiliza exclusivamente o subsistema `kernel-netlink/XFRM` do kernel Linux.
   - Remoção de comandos `ip rule add` conflitantes em namespaces Docker isolados.

6. **Solicitação de IP Virtual Fixo no Túnel IPsec (`10.64.4.10/32`) e Testes Automatizados**:
   - Configuração do parâmetro `vips = ${VPN_VIRTUAL_IP}` (padrão `10.64.4.10/32`) no arquivo de configuração do swanctl (`vpn.conf`). Durante a fase IKE_AUTH, o cliente envia ao FortiGate via IKEv2 Configuration Payload (CP) o IP de host específico com o qual deseja se conectar na VPN.
   - Normalização automática de IPs simples (`10.64.4.10` -> `10.64.4.10/32`) no `entrypoint.sh` e desabilitação preventiva de plugins conflitantes (`ha`, `forecast`, `kernel-libipsec`, `bypass-lan`).
   - Adição de suíte de testes automatizados (`tests/test_vpn_config.sh`) para prevenção de regressões.

---

## 🛠️ Como Funciona (Arquitetura)

### Diagrama de Funcionamento

```
┌──────────────────────────────────────────────────────────────────────────┐
│                             Host Server                                  │
├──────────────────────────────────────────────────────────────────────────┤
│                                                                          │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │ Container: forticlient-vpn                                         │  │
│  │ Rede Docker Bridge: forticlient-vpn-net (10.250.0.0/24)             │  │
│  │                                                                    │  │
│  │  ┌──────────────────────────────────────────────────────────────┐  │  │
│  │  │ strongSwan charon daemon (processo direto, sem starter)       │  │  │
│  │  │ - Control Interface: VICI socket (/var/run/charon.vici)        │  │  │
│  │  │ - Kernel Interface: kernel-netlink (AF_NETLINK / XFRM)         │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  │                                 ▲                                  │  │
│  │                                 │ (swanctl via VICI)               │  │
│  │  ┌──────────────────────────────┴──────────────────────────────┐  │  │
│  │  │ entrypoint.sh (Solicita VIP 10.64.4.10 no payload IKEv2 CFG)  │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  └────────────────────────────────────────────────────────────────────┘  │
│                                    │                                     │
│  ┌─────────────────────────────────┴──────────────────────────────────┐  │
│  │ Containers Clientes (opção: network_mode: "service:vpn")            │  │
│  └────────────────────────────────────────────────────────────────────┘  │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ (Encapsulamento UDP 4500 / IPsec)
                                     │ Solicitando Virtual IP: 10.64.4.10
                                     ▼
                    ┌─────────────────────────────────┐
                    │      Gateway FortiGate VPN      │
                    │ (Atribui VIP 10.64.4.10 no túnel)│
                    └─────────────────────────────────┘
```

### Componentes Internos
- **`charon`**: Daemon nativo de IKEv2 do strongSwan, iniciado diretamente em background no container.
- **VICI / `swanctl`**: Interface moderna em C/IPC baseada em UNIX sockets que substitui a interface `stroke` (obsoleta).
- **IP Virtual (VIP / Mode Config)**: Através de `vips = ${VPN_VIRTUAL_IP}`, o strongSwan solicita formalmente o IP virtual `10.64.4.10` ao gateway FortiGate via payload de configuração IKEv2 (CP).
- **`kernel-netlink` / XFRM**: O gerenciamento de SAs (Security Associations) e SPs (Security Policies) é feito via AF_NETLINK direto no kernel Linux, sem necessidade de dispositivos `/dev/net/tun` ou sockets `af_key`.
- **Autenticação Dupla**:
  - **Fase 1 (IKE_SA)**: Autenticação via Chave Pré-Compartilhada (PSK).
  - **Fase 2 (CHILD_SA)**: Autenticação do usuário via EAP-MSCHAPv2.

---

## 📌 Quando se Usa

Este container é indicado para:
1. **Atribuição de IP Fixo na VPN corporativa (`10.64.4.10`)**: Quando a política do FortiGate exige ou permite que o cliente solicite um IP virtual interno fixo no túnel IPsec (útil para liberação em firewalls internos e regras de ACL por IP de origem na rede remota).
2. **Acesso a Redes Privadas Corporativas a partir de Containers**: Quando microsserviços, aplicações web ou bots rodando em Docker precisam acessar bancos de dados, APIs ou servidores internos protegidos por um firewall FortiGate.
3. **Ambientes onde o Host não pode instalar FortiClient VPN**: Elimina a necessidade de instalar o cliente FortiClient GUI ou de gerenciar drivers TUN/TAP no sistema operacional do servidor host.
4. **Servidores em Cloud/External VPS que precisam de túnel seguro com a LAN da empresa**: Permite que uma máquina remota se conecte com a rede corporativa interna usando IPsec dial-up.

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
VPN_GATEWAY=10.55.1.100       # IP do FortiGate (LAN) ou IP público em Produção
VPN_USER=meu.usuario           # Usuário VPN
VPN_PASSWORD=minha-senha       # Senha do usuário
VPN_PSK=chave-pre-compartilhada # PSK do FortiGate

VPN_VIRTUAL_IP=10.64.4.10      # IP Virtual solicitado ao FortiGate no túnel IPsec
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

### 3. Validação do Túnel e do IP Virtual

Aguarde cerca de 10 a 15 segundos e verifique as SAs ativas e o IP atribuído:

```sh
docker compose exec vpn swanctl --list-sas
```

> **Resultado Esperado:** A saída deve exibir a SA IKE e a CHILD_SA no estado `ESTABLISHED` / `INSTALLED`, mostrando o IP virtual `10.64.4.10` atribuído ao túnel.

---

## 🌍 Produção: Servidor Externo vs LAN

| Característica | Ambiente LAN Local | Ambiente Produção (Servidor Externo) |
|---|---|---|
| **Servidor Host** | Máquina local / VM na mesma rede física | Servidor VPS/Cloud Externo (ex: `177.74.2.190`) |
| **Gateway FortiGate** | IP Privado LAN (ex: `10.55.1.100`) | IP Público (ex: `177.74.61.33`) |
| **IP Virtual Solicitado** | `VPN_VIRTUAL_IP=10.64.4.10` | `VPN_VIRTUAL_IP=10.64.4.10` |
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

  # Aplicação consumidora que acessa a VPN:
  minha-app:
    image: curlimages/curl:latest
    network_mode: "service:vpn"
    depends_on:
      vpn:
        condition: service_healthy
    command: ["curl", "-v", "http://10.55.1.50/api"]
```

Com `network_mode: "service:vpn"`, o container `minha-app` assume exatamente o mesmo namespace de rede do `forticlient-vpn`, roteando todo o seu tráfego através do IP virtual `10.64.4.10` no túnel IPsec.

---

## 🛠️ Comandos de Diagnóstico Úteis

```sh
# Verificar status resumido do túnel e IP virtual atribuído
docker compose exec vpn swanctl --list-sas

# Listar todas as conexões configuradas e o vips definido
docker compose exec vpn swanctl --list-conns

# Reiniciar manualmente o túnel VPN
docker compose exec vpn swanctl --initiate --child forticlient

# Executar o healthcheck do container
docker compose exec vpn /healthcheck.sh && echo "OK" || echo "FALHA"

# Inspecionar tabela de roteamento e políticas XFRM
docker compose exec vpn ip route list
docker compose exec vpn ip xfrm policy
```
