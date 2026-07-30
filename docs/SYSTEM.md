# FortiClient VPN - Documentação do Sistema

## Visão Geral

O **FortiClient VPN** é um container Docker baseado em Debian 12 slim e strongSwan (charon + swanctl/VICI) para estabelecer conexões VPN IKEv2/IPsec com gateways FortiGate/FortiClient.

O sistema opera sem dependência do daemon starter legado ou sockets `af_key` no kernel host, utilizando exclusivamente o subsistema **`kernel-netlink/XFRM`** e permitindo a solicitação de um **IP Virtual estático no túnel IPsec (`VPN_VIRTUAL_IP=10.64.4.10/32`)** via IKEv2 Configuration Payload (Mode Config).

---

## Arquitetura do Sistema

```
┌──────────────────────────────────────────────────────────────────────────┐
│                             Docker Host                                  │
├──────────────────────────────────────────────────────────────────────────┤
│                                                                          │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │ Container: forticlient-vpn                                         │  │
│  │ Rede Docker Bridge: forticlient-vpn-net (10.250.0.0/24)             │  │
│  │                                                                    │  │
│  │  ┌──────────────────────────────────────────────────────────────┐  │  │
│  │  │ strongSwan charon daemon (processo direto)                   │  │  │
│  │  │ - VICI Control Socket (/var/run/charon.vici)                  │  │  │
│  │  │ - XFRM / AF_NETLINK interface                                  │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  │                                 ▲                                  │  │
│  │                                 │ swanctl / VICI IPC               │  │
│  │  ┌──────────────────────────────┴──────────────────────────────┐  │  │
│  │  │ entrypoint.sh (Gera vpn.conf com vips = ${VPN_VIRTUAL_IP})    │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  └────────────────────────────────────────────────────────────────────┘  │
│                                    │                                     │
│  ┌─────────────────────────────────┴──────────────────────────────────┐  │
│  │ Outros Containers (network_mode: "service:vpn")                    │  │
│  └────────────────────────────────────────────────────────────────────┘  │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ (IPsec IKEv2 / ESP)
                                     │ Solicitação de Virtual IP: 10.64.4.10/32
                                     ▼
                    ┌─────────────────────────────────┐
                    │      FortiGate VPN Gateway      │
                    │   (LAN ou Servidor Externo)     │
                    └─────────────────────────────────┘
```

---

## Stack Tecnológica

- **Sistema Operacional**: Debian 12 (`slim`)
- **VPN Daemon**: `strongswan-charon` (IKEv2 nativo via VICI)
- **Ferramenta de Gerenciamento**: `strongswan-swanctl`
- **IP Virtual (VIP)**: IKEv2 Configuration Payload (`vips = ${VPN_VIRTUAL_IP:-10.64.4.10/32}`)
- **Autenticação**: PSK (Fase 1) + EAP-MSCHAPv2 (Fase 2)
- **Orquestração**: Docker Compose (Network Bridge)
- **Kernel Linux**: XFRM via `AF_NETLINK` (Sem necessidade de `/dev/net/tun` ou `af_key`)

---

## Estrutura de Arquivos

```
fortclient-vpn/
├── .env                    # Configurações de ambiente local / LAN
├── .env.example           # Template de configuração local
├── .env.production        # Configurações de produção (servidor externo)
├── .env.production.example# Template de configuração de produção
├── .gitignore             # Ignora .env e credenciais
├── .dockerignore          # Exclui arquivos desnecessários do build
├── docker-compose.yml     # Orquestração do container VPN
├── Dockerfile             # Imagem Debian com strongswan-charon e swanctl
├── README.md              # Documentação orientada ao usuário e git log
├── deploy-production.sh   # Script automatizado de deploy em produção via SSH
├── docs/
│   └── SYSTEM.md          # Documentação técnica do sistema
├── tests/
│   └── test_vpn_config.sh # Suíte de testes automatizados e validação do VIP
└── docker/
    ├── entrypoint.sh      # Script de inicialização e gerenciamento do charon/swanctl
    └── healthcheck.sh     # Verificação do status do túnel via swanctl
```

---

## Componentes Principais

### 1. Dockerfile
- Instala `strongswan-charon` e `strongswan-swanctl` (evitando `strongswan-starter` e dependências `af_key`).
- Instala plugins de criptografia para suporte a EAP-MSCHAPv2 (`libstrongswan-extra-plugins`, `libcharon-extra-plugins`, `libcharon-extauth-plugins`).
- Define o entrypoint `/entrypoint.sh` e o script de healthcheck `/healthcheck.sh`.

### 2. docker-compose.yml
- Configura o container `forticlient-vpn`.
- Atribui os privilégios mínimos necessários: `NET_ADMIN` e `NET_BIND_SERVICE`.
- Define a rede `vpn_net` com driver `bridge` e sub-rede padrão `10.250.0.0/24`.
- Define parâmetros de `sysctls` no namespace de rede do container (`ip_forward=1`, `accept_redirects=0`, `send_redirects=0`).

### 3. docker/entrypoint.sh
1. Valida variáveis de ambiente obrigatórias (`VPN_GATEWAY`, `VPN_USER`, `VPN_PASSWORD`, `VPN_PSK`).
2. Define e normaliza a variável `VPN_VIRTUAL_IP="${VPN_VIRTUAL_IP:-10.64.4.10/32}"` (garantindo notação CIDR `/32` para IPs de host).
3. Configura desabilitação preventiva de plugins incompatíveis (`kernel-pfkey`, `kernel-libipsec`, `bypass-lan`, `ha`, `forecast`, `stroke`, `pkcs11`, `tpm`).
4. Gera o arquivo `/etc/strongswan.conf` habilitando `kernel-netlink` com `route_table = 0` e socket VICI (`/var/run/charon.vici`).
5. Gera o arquivo `/etc/swanctl/conf.d/vpn.conf` especificando `vips = ${VPN_VIRTUAL_IP}` na conexão `forticlient`.
6. Inicia o daemon `charon` em segundo plano e monitora a existência do socket VICI.
7. Carrega as configurações executando `swanctl --load-all --noprompt`.
8. Trata sinais de parada (`SIGTERM`, `SIGINT`) para encerramento gracioso do daemon.

### 4. docker/healthcheck.sh
Executa a verificação periódica da SA IKEv2 via socket VICI:
```sh
swanctl --list-sas --ike "${VPN_NAME}" 2>/dev/null | grep -q 'ESTABLISHED'
```

---

## Tabela de Variáveis de Ambiente

| Variável | Padrão | Descrição |
|---|---|---|
| `VPN_GATEWAY` | *(obrigatório)* | IP ou hostname do FortiGate |
| `VPN_USER` | *(obrigatório)* | Usuário da VPN (EAP identity) |
| `VPN_PASSWORD` | *(obrigatório)* | Senha do usuário |
| `VPN_PSK` | *(obrigatório)* | Chave Pré-Compartilhada IKE |
| `VPN_VIRTUAL_IP` | `10.64.4.10` | IP Virtual solicitado ao FortiGate via IKEv2 CFG payload (Mode Config) |
| `VPN_DOCKER_SUBNET` | `10.250.0.0/24` | Sub-rede IPAM da rede Docker `vpn_net` |
| `VPN_REMOTE_TS` | `0.0.0.0/0` | Tráfego remoto protegido (Full Tunnel ou lista CIDR) |
| `VPN_FORCE_ENCAPSULATION` | `yes` | Força encapsulamento UDP 4500 (NAT-Traversal) |
| `VPN_MOBIKE` | `no` | Habilita/desabilita protocolo MOBIKE |
| `VPN_CHARON_LOGLEVEL` | `1` | Nível de log do charon (0 a 4) |
| `VPN_NAT_KEEPALIVE` | `300` | Intervalo de keepalive NAT em segundos |
| `VPN_BLOCK_IPV6` | `yes` | Bloqueia tráfego IPv6 no container |

---

## Solução de Problemas

1. **FortiGate ignora ou rejeita a solicitação do VIP `10.64.4.10`**:
   Certifique-se de que no FortiGate o pool de IPs virtuais ou a reserva estática de IP para o usuário/grupo da VPN permite o IP `10.64.4.10`. Se o FortiGate for configurado apenas para alocação dinâmica via DHCP/pool, ajuste `VPN_VIRTUAL_IP=0.0.0.0` no `.env`.
2. **Socket VICI não encontrado**:
   Verifique os logs de inicialização do charon: `docker compose logs vpn`.
3. **Falha na autenticação EAP-MSCHAPv2**:
   Confirme se `VPN_USER` e `VPN_PASSWORD` estão corretos no `.env`.
4. **Verificação manual das Security Associations (SAs) e IP Virtual atribuído**:
   ```sh
   docker compose exec vpn swanctl --list-sas
   ```
