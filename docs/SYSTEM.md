# FortiClient VPN - Documentação do Sistema

## Visão Geral

O **FortiClient VPN** é um container Docker que usa strongSwan para estabelecer uma conexão VPN IKEv2/IPsec com um gateway FortiGate/FortiClient. O sistema foi projetado para ser simples, seguro e fácil de integrar com outros serviços via Docker Compose.

## Arquitetura

```
┌─────────────────────────────────────────────────────────┐
│                    Docker Host                          │
├─────────────────────────────────────────────────────────┤
│  ┌─────────────────────────────────────────────────┐   │
│  │  Container: forticlient-vpn                     │   │
│  │  ┌─────────────────────────────────────────┐   │   │
│  │  │  strongSwan (IPsec daemon)              │   │   │
│  │  │  - IKEv2 key exchange                   │   │   │
│  │  │  - ESP encryption (AES)                 │   │   │
│  │  │  - EAP-MSCHAPv2 authentication         │   │   │
│  │  └─────────────────────────────────────────┘   │   │
│  │  ┌─────────────────────────────────────────┐   │   │
│  │  │  XFRM (kernel Linux)                    │   │   │
│  │  │  - IPsec tunnel interface               │   │   │
│  │  │  - Routing table                        │   │   │
│  │  └─────────────────────────────────────────┘   │   │
│  └─────────────────────────────────────────────────┘   │
│                          │                             │
│                          ▼                             │
│  ┌─────────────────────────────────────────────────┐   │
│  │  Outro Container (network_mode: service:vpn)    │   │
│  └─────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│              FortiGate VPN Gateway                      │
│              (10.55.1.100)                              │
└─────────────────────────────────────────────────────────┘
```

## Stack Tecnológica

- **Sistema Operacional**: Debian 12 (slim)
- **VPN**: strongSwan (IPsec/IKEv2)
- **Autenticação**: PSK (Pre-Shared Key) + EAP-MSCHAPv2 (usuário/senha)
- **Containerização**: Docker Compose
- **Kernel**: XFRM (não tun/tap)

## Estrutura de Arquivos

```
fortclient-vpn/
├── .env                    # Configurações sensíveis (gitignored)
├── .env.example           # Template de configuração
├── .gitignore             # Ignora .env
├── .dockerignore          # Ignora .env, .git, .agents, .codex
├── docker-compose.yml     # Orquestração dos containers
├── Dockerfile             # Build do container
├── README.md              # Documentação principal
└── docker/
    ├── entrypoint.sh      # Script de inicialização
    └── healthcheck.sh     # Verificação de saúde
```

## Componentes Principais

### 1. Dockerfile

- **Base**: `debian:12-slim`
- **Pacotes instalados**:
  - `strongswan` - Daemon IPsec
  - `libcharon-extauth-plugins` - Plugins de autenticação externa
  - `libcharon-extra-plugins` - Plugins extras do charon
  - `libstrongswan-extra-plugins` - Plugins extras do strongSwan
  - `iproute2` - Gerenciamento de rede
  - `iptables` - Firewall
  - `ca-certificates` - Certificados SSL
  - `curl` - Cliente HTTP

### 2. docker-compose.yml

- **Serviço `vpn`**:
  - Container com nome `forticlient-vpn`
  - Capacidade `NET_ADMIN` (necessária para IPsec)
  - Sysctls para forward e anti-redirect
  - Healthcheck a cada 30s
  - Restart automático (`unless-stopped`)

### 3. entrypoint.sh

Script de inicialização que:

1. **Valida variáveis obrigatórias**:
   - `VPN_GATEWAY` - IP/hostname do gateway
   - `VPN_USER` - Usuário da VPN
   - `VPN_PASSWORD` - Senha da VPN
   - `VPN_PSK` - Chave pré-compartilhada

2. **Configura variáveis opcionais** com valores padrão:
   - `VPN_NAME` → `forticlient`
   - `VPN_REMOTE_ID` → `%any`
   - `VPN_LOCAL_ID` → `$VPN_USER`
   - `VPN_EAP_IDENTITY` → `$VPN_USER`
   - `VPN_REMOTE_TS` → `0.0.0.0/0` (full tunnel)
   - `VPN_IKE_PROPOSALS` → Lista completa de propostas IKEv2
   - `VPN_ESP_PROPOSALS` → `aes256-sha256,aes256-sha1,aes128-sha256,aes128-sha1`
   - `VPN_DPD_DELAY` → `30s`
   - `VPN_DPD_TIMEOUT` → `120s`
   - `VPN_KEYINGTRIES` → `%forever`
   - `VPN_FORCE_ENCAPSULATION` → `yes`
   - `VPN_MOBIKE` → `no`
   - `VPN_UNIQUEIDS` → `no`
   - `VPN_CHARON_LOGLEVEL` → `1`

3. **Desabilita plugins desnecessários**:
   - PKCS#11 (hardware key)
   - TPM (trusted platform module)

4. **Gera arquivos de configuração**:
   - `/etc/ipsec.conf` - Configuração do IPsec
   - `/etc/ipsec.secrets` - Chaves e senhas (chmod 600)

5. **Configura sysctls** (com fallback silencioso):
   - `net.ipv4.ip_forward=1`
   - `net.ipv4.conf.all.accept_redirects=0`
   - `net.ipv4.conf.all.send_redirects=0`
   - `net.ipv4.conf.default.accept_redirects=0`
   - `net.ipv4.conf.default.send_redirects=0`

6. **Inicia o strongSwan**:
   ```sh
   ipsec start --nofork
   ```

### 4. healthcheck.sh

Verifica se a VPN está conectada:
```sh
ipsec status "$VPN_NAME" 2>/dev/null | grep -q 'ESTABLISHED'
```

## Fluxo de Conexão

1. Container inicia → `entrypoint.sh` executa
2. Valida variáveis de ambiente obrigatórias
3. Gera `/etc/ipsec.conf` com configuração IKEv2
4. Gera `/etc/ipsec.secrets` com credenciais
5. Inicia `ipsec start --nofork`
6. strongSwan inicia IKE_SA_INIT com gateway
7. Gateway responde com propostas criptográficas
8. Autenticação EAP-MSCHAPv2 (usuário/senha)
9. Tunnel ESP estabelecido
10. Rotas configuradas via XFRM
11. Healthcheck verifica status `ESTABLISHED`

## Configuração

### Variáveis Obrigatórias

| Variável | Descrição | Exemplo |
|----------|-----------|---------|
| `VPN_GATEWAY` | IP ou hostname do FortiGate | `10.55.1.100` |
| `VPN_USER` | Usuário da VPN | `vm.prodepa.forticlient` |
| `VPN_PASSWORD` | Senha da VPN | `f@rtivpn#DTIC` |
| `VPN_PSK` | Chave pré-compartilhada | `gre.dtic.key` |

### Variáveis Opcionais

| Variável | Padrão | Descrição |
|----------|--------|-----------|
| `VPN_NAME` | `forticlient` | Nome da conexão IPsec |
| `VPN_REMOTE_ID` | `%any` | ID esperado do gateway |
| `VPN_LOCAL_ID` | `$VPN_USER` | ID local |
| `VPN_EAP_IDENTITY` | `$VPN_USER` | Identidade EAP |
| `VPN_REMOTE_TS` | `0.0.0.0/0` | Tráfego remoto protegido |
| `VPN_IKE_PROPOSALS` | (lista completa) | Propostas IKEv2 |
| `VPN_ESP_PROPOSALS` | `aes256-sha256,...` | Propostas ESP |
| `VPN_DPD_DELAY` | `30s` | Intervalo de DPD |
| `VPN_DPD_TIMEOUT` | `120s` | Timeout de DPD |
| `VPN_KEYINGTRIES` | `%forever` | Tentativas de keying |
| `VPN_FORCE_ENCAPSULATION` | `yes` | Forçar NAT-T |
| `VPN_MOBIKE` | `no` | Habilitar MOBIKE |
| `VPN_UNIQUEIDS` | `no` | IDs únicos |
| `VPN_CHARON_LOGLEVEL` | `1` | Nível de log |

## Uso

### Iniciar a VPN

```sh
cp .env.example .env
# Editar .env com credenciais reais
docker compose up -d --build
```

### Verificar Logs

```sh
docker compose logs -f vpn
```

### Validar Tunnel

```sh
docker compose exec vpn ipsec statusall
```

### Compartilhar Rede com Outro Container

```yaml
services:
  app:
    image: curlimages/curl:latest
    network_mode: "service:vpn"
    depends_on:
      vpn:
        condition: service_healthy
    command: ["sleep", "infinity"]
```

## Segurança

### Boas Práticas

1. **Nunca commite o `.env`** - já está no `.gitignore`
2. **Permissões do secrets** - `chmod 600` aplicado automaticamente
3. **Container não-privileged** - usa `cap_add: NET_ADMIN` apenas
4. **Sysctls de segurança** - desabilita redirects ICMP

### Módulos do Kernel (Host)

Em alguns hosts, pode ser necessário carregar:

```sh
sudo modprobe af_key
sudo modprobe xfrm_user
```

## Solução de Problemas

### VPN não conecta

1. Verificar logs: `docker compose logs vpn`
2. Verificar status: `docker compose exec vpn ipsec statusall`
3. Testar conectividade: `docker compose exec vpn ping $VPN_GATEWAY`

### Healthcheck falha

1. Verificar se strongSwan está rodando: `docker compose exec vpn ipsec status`
2. Verificar se o gateway responde: `docker compose exec vpn ipsec restart`

### Container não rota tráfego

1. Verificar sysctls: `docker compose exec vpn sysctl net.ipv4.ip_forward`
2. Verificar rotas: `docker compose exec vpn ip route`
3. Verificar XFRM: `docker compose exec vpn ip xfrm state`

## Notas Técnicas

- O container usa **XFRM** do kernel Linux para IPsec, não tun/tap
- **IKEv2** é o protocolo de key exchange (mais rápido e seguro que IKEv1)
- **EAP-MSCHAPv2** é usado para autenticação de usuário/senha
- **NAT-T** (NAT Traversal) é forçado para compatibilidade com FortiGate
- **MOBIKE** é desabilitado pois FortiGate não suporta nativamente
- **DPD** (Dead Peer Detection) detecta conexões perdidas e reconecta automaticamente
