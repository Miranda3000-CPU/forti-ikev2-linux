# FortiClient IKEv2/IPsec em Docker Compose

Container com strongSwan para conectar em um gateway FortiGate/FortiClient VPN usando IKEv2/IPsec.

## Arquitetura

```
Container (isolado)
└── charon  (daemon IKEv2)
    ├── Interface de controle : VICI → swanctl        (sem stroke, sem starter)
    └── Interface de kernel   : kernel-netlink/XFRM   (sem af_key, sem PF_KEY)
```

| Item | Antes (stroke) | Agora (VICI/swanctl) |
|---|---|---|
| Módulo host necessário | `af_key` ❌ | Nenhum ✅ |
| Interface de controle | stroke (legado) | VICI (moderno) |
| Interface de kernel | PF_KEY (AF_KEY socket) | AF_NETLINK/XFRM |
| Pacote instalado | `strongswan` (metapacote) | `strongswan-charon` + `strongswan-swanctl` |
| Restart automático | starter daemon | loop no entrypoint |

> O host precisa apenas dos módulos `xfrm_user` e `xfrm_interface`, que já vêm carregados na maioria das distribuições Linux modernas.

## Uso

1. Crie o arquivo `.env`:

   ```sh
   cp .env.example .env
   ```

2. Edite as credenciais:

   ```env
   VPN_GATEWAY=198.51.100.20
   VPN_USER=meu.usuario
   VPN_PASSWORD=minha-senha
   VPN_PSK=minha-chave-pre-compartilhada
   ```

3. Suba o container:

   ```sh
   docker compose up -d --build
   ```

4. Veja os logs:

   ```sh
   docker compose logs -f vpn
   ```

5. Valide o túnel (aguarde ~15s após subir):

   ```sh
   docker compose exec vpn swanctl --list-sas
   ```

   Procure por `ESTABLISHED` na saída.

## Usando a VPN em outro serviço

Para que outro container use a mesma pilha de rede da VPN:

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

## Variáveis

Obrigatórias:

- `VPN_GATEWAY`: IP ou DNS do gateway FortiGate.
- `VPN_USER`: usuário da VPN.
- `VPN_PASSWORD`: senha da VPN.
- `VPN_PSK`: chave pré-compartilhada.

Opcionais:

- `VPN_REMOTE_TS`: tráfego remoto protegido. Use `0.0.0.0/0` para full tunnel ou sub-redes como `10.0.0.0/8,172.16.0.0/12`.
- `VPN_IKE_PROPOSALS`: propostas IKEv2.
- `VPN_ESP_PROPOSALS`: propostas ESP (DH group adicionado automaticamente via `VPN_ESP_DH_GROUP`).
- `VPN_ESP_DH_GROUP`: DH group para PFS nas SAs filhas. Padrão: `modp8192`.
- `VPN_REMOTE_ID`: identidade esperada do gateway. Padrão: `%any`.
- `VPN_LOCAL_ID`: identidade local. Padrão: valor de `VPN_USER`.
- `VPN_EAP_IDENTITY`: identidade EAP. Padrão: valor de `VPN_USER`.
- `VPN_FORCE_ENCAPSULATION`: força NAT-T. Padrão: `yes`.
- `VPN_MOBIKE`: habilita MOBIKE. Padrão: `no`.
- `VPN_CHARON_LOGLEVEL`: nível de log do charon (0-4). Padrão: `1`.
- `VPN_BLOCK_IPV6`: bloqueia IPv6 no container. Padrão: `yes`.
- `VPN_NAT_KEEPALIVE`: intervalo keepalive NAT em segundos. Padrão: `300`.
- `VPN_DOCKER_SUBNET`: subnet da rede Docker interna. Padrão: `10.250.0.0/24`.

## Comandos úteis

```sh
# Status do túnel
docker compose exec vpn swanctl --list-sas

# Detalhes completos (IKE SAs + children)
docker compose exec vpn swanctl --list-sas --raw

# Conexões carregadas
docker compose exec vpn swanctl --list-conns

# Re-iniciar a conexão manualmente
docker compose exec vpn swanctl --initiate --child forticlient

# Healthcheck manual
docker compose exec vpn /healthcheck.sh && echo "SAUDAVEL" || echo "FALHOU"
```

## Deploy em Produção (IP externo)

| Ambiente | Servidor | Gateway | Arquivo |
|----------|----------|---------|---------| 
| LAN local | mesma rede do FortiGate | `10.55.1.100` (privado) | `.env` |
| Produção | `177.74.2.190` (externo) | `177.74.61.33` (público) | `.env.production` |

```sh
# Deploy automático
./deploy-production.sh

# Ou manualmente
scp .env.production root@177.74.2.190:/home/jeiel/forticlient-vpn/.env
ssh root@177.74.2.190 "cd /home/jeiel/forticlient-vpn && docker compose down && docker compose up -d --build"

# Acompanhar logs no servidor
ssh root@177.74.2.190 "cd /home/jeiel/forticlient-vpn && docker compose logs -f vpn"

# Validar túnel no servidor
ssh root@177.74.2.190 "cd /home/jeiel/forticlient-vpn && docker compose exec vpn swanctl --list-sas"
```

## Observações

- O container usa `CAP_NET_ADMIN` apenas (sem `CAP_SYS_MODULE`, sem `privileged`).
- O tráfego IPsec é processado pelo subsistema XFRM do kernel Linux via AF_NETLINK — sem TUN/TAP.
- O loop de reinicialização do charon roda **dentro do container**, sem dependência do starter daemon.
- Em caso de queda da VPN, o DPD (`dpd_action = restart`) reinicia automaticamente o túnel.
