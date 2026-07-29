# FortiClient VPN - Documentação do Sistema

## Visão Geral

O **FortiClient VPN** é um container Docker baseado em Debian 12 slim e strongSwan (charon + swanctl/VICI) para estabelecer conexões VPN IKEv2/IPsec com gateways FortiGate/FortiClient.

O sistema opera sem dependência do daemon starter legado ou sockets `af_key` no kernel host, utilizando exclusivamente o subsistema **`kernel-netlink/XFRM`** e alocando um **IP interno estático (`10.64.4.10`)** para roteamento determinístico.

---

## Arquitetura do Sistema

```
┌──────────────────────────────────────────────────────────────────────────┐
│                             Docker Host                                  │
├──────────────────────────────────────────────────────────────────────────┤
│                                                                          │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │ Container: forticlient-vpn                                         │  │
│  │ IPv4 Fixo: 10.64.4.10 (Rede bridge: forticlient-vpn-net 10.64.4.0/24)│  │
│  │                                                                    │  │
│  │  ┌──────────────────────────────────────────────────────────────┐  │  │
│  │  │ strongSwan charon daemon (processo direto)                   │  │  │
│  │  │ - VICI Control Socket (/var/run/charon.vici)                  │  │  │
│  │  │ - XFRM / AF_NETLINK interface                                  │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  │                                 ▲                                  │  │
│  │                                 │ swanctl / VICI IPC               │  │
│  │  ┌──────────────────────────────┴──────────────────────────────┐  │  │
│  │  │ entrypoint.sh (Gera /etc/swanctl/conf.d/vpn.conf)            │  │  │
│  │  └──────────────────────────────────────────────────────────────┘  │  │
│  └────────────────────────────────────────────────────────────────────┘  │
│                                    │                                     │
│  ┌─────────────────────────────────┴──────────────────────────────────┐  │
│  │ Outros Containers (network_mode: "service:vpn")                    │  │
│  └────────────────────────────────────────────────────────────────────┘  │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ (IPsec IKEv2 / ESP)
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
- **Autenticação**: PSK (Fase 1) + EAP-MSCHAPv2 (Fase 2)
- **Orquestração**: Docker Compose (Network Bridge + IPAM Estático)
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
├── docker-compose.yml     # Orquestração do container e definição da rede 10.64.4.0/24
├── Dockerfile             # Imagem Debian com strongswan-charon e swanctl
├── README.md              # Documentação orientada ao usuário e git log
├── deploy-production.sh   # Script automatizado de deploy em produção via SSH
├── docs/
│   └── SYSTEM.md          # Documentação técnica do sistema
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
- Define a rede `vpn_net` com driver `bridge`, sub-rede `10.64.4.0/24` e IP fixo `10.64.4.10`.
- Define parâmetros de `sysctls` no namespace de rede do container (`ip_forward=1`, `accept_redirects=0`, `send_redirects=0`).

### 3. docker/entrypoint.sh
1. Valida variáveis de ambiente obrigatórias (`VPN_GATEWAY`, `VPN_USER`, `VPN_PASSWORD`, `VPN_PSK`).
2. Configura desabilitação de plugins incompatíveis (ex: `kernel-pfkey`, `kernel-libipsec`, `bypass-lan`, `stroke`).
3. Gera o arquivo `/etc/strongswan.conf` habilitando `kernel-netlink` com `route_table = 0` e socket VICI (`/var/run/charon.vici`).
4. Gera o arquivo `/etc/swanctl/conf.d/vpn.conf` com as especificações da conexão `forticlient` (IKEv2, PSK, EAP-MSCHAPv2, propostas IKE/ESP, DPD e lifetimes).
5. Inicia o daemon `charon` em segundo plano e monitora a existência do socket VICI.
6. Carrega as configurações executando `swanctl --load-all --noprompt`.
7. Trata sinais de parada (`SIGTERM`, `SIGINT`) para encerramento gracioso do daemon.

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
| `VPN_CONTAINER_IP` | `10.64.4.10` | IP fixo alocado ao container no Docker |
| `VPN_DOCKER_SUBNET` | `10.64.4.0/24` | Sub-rede IPAM da rede Docker `vpn_net` |
| `VPN_REMOTE_TS` | `0.0.0.0/0` | Tráfego remoto protegido (Full Tunnel ou lista CIDR) |
| `VPN_FORCE_ENCAPSULATION` | `yes` | Força encapsulamento UDP 4500 (NAT-Traversal) |
| `VPN_MOBIKE` | `no` | Habilita/desabilita protocolo MOBIKE |
| `VPN_CHARON_LOGLEVEL` | `1` | Nível de log do charon (0 a 4) |
| `VPN_NAT_KEEPALIVE` | `300` | Intervalo de keepalive NAT em segundos |
| `VPN_BLOCK_IPV6` | `yes` | Bloqueia tráfego IPv6 no container |

---

## Solução de Problemas

1. **Socket VICI não encontrado**:
   Verifique os logs de inicialização do charon: `docker compose logs vpn`.
2. **Falha na autenticação EAP-MSCHAPv2**:
   Confirme se `VPN_USER` e `VPN_PASSWORD` estão corretos no `.env`.
3. **Falha no estabelecimento IKE SA (PSK incorreta ou gateway inalcançável)**:
   Teste a conectividade ICMP/UDP com `VPN_GATEWAY` e valide a chave `VPN_PSK`.
4. **Verificação manual das Security Associations (SAs)**:
   ```sh
   docker compose exec vpn swanctl --list-sas
   ```
