#!/bin/sh
# entrypoint.sh — strongSwan IKEv2/IPsec via VICI/swanctl (sem af_key, sem starter)
# Interface: charon (kernel-netlink/XFRM) + swanctl (VICI socket)
# Requer apenas: CAP_NET_ADMIN + módulos xfrm_user/xfrm_interface (padrão no host)
set -eu

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

require_env() {
    name="$1"
    eval "value=\${$name:-}"
    if [ -z "$value" ]; then
        echo "[vpn] ERRO: variável de ambiente obrigatória ausente: $name" >&2
        exit 1
    fi
}

quote_secret() {
    # Escapa backslashes e aspas duplas para uso em arquivos de configuração
    printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
}

log() { printf '[vpn] %s\n' "$*"; }

# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------

require_env VPN_GATEWAY
require_env VPN_USER
require_env VPN_PASSWORD
require_env VPN_PSK

# ---------------------------------------------------------------------------
# Valores padrão
# ---------------------------------------------------------------------------

VPN_NAME="${VPN_NAME:-forticlient}"
VPN_REMOTE_ID="${VPN_REMOTE_ID:-%any}"
VPN_LOCAL_ID="${VPN_LOCAL_ID:-$VPN_USER}"
VPN_EAP_IDENTITY="${VPN_EAP_IDENTITY:-$VPN_USER}"
VPN_REMOTE_TS="${VPN_REMOTE_TS:-0.0.0.0/0}"
VPN_VIRTUAL_IP="${VPN_VIRTUAL_IP:-10.64.4.10/32}"

# Normaliza VPN_VIRTUAL_IP para o formato esperado pelo swanctl (vips requer IP puro, ex: 10.64.4.10)
VPN_VIP_RAW="${VPN_VIRTUAL_IP:-10.64.4.10}"
VPN_VIRTUAL_IP=$(printf '%s' "$VPN_VIP_RAW" | sed 's#/[0-9]*$##')
VPN_VIRTUAL_IP="${VPN_VIRTUAL_IP:-10.64.4.10}"

# Define local_ts (Proxy ID): se não for dinâmico (0.0.0.0), fixa explicitamente o Proxy ID em IP/32
if [ -z "${VPN_LOCAL_TS:-}" ]; then
    if [ "$VPN_VIRTUAL_IP" = "0.0.0.0" ]; then
        VPN_LOCAL_TS="dynamic"
    else
        VPN_LOCAL_TS="${VPN_VIRTUAL_IP}/32"
    fi
fi

VPN_IKE_PROPOSALS="${VPN_IKE_PROPOSALS:-aes256-sha256-modp4096,aes256-sha256-modp8192,aes128-sha256-modp4096,aes256-sha256-modp2048,aes256-sha1-modp2048,aes128-sha256-modp2048}"
VPN_ESP_PROPOSALS="${VPN_ESP_PROPOSALS:-aes256-sha256,aes256-sha1,aes128-sha256}"
VPN_ESP_DH_GROUP="${VPN_ESP_DH_GROUP:-modp8192}"
VPN_IKE_LIFETIME="${VPN_IKE_LIFETIME:-86400}"
VPN_ESP_LIFETIME="${VPN_ESP_LIFETIME:-43200}"
VPN_DPD_DELAY="${VPN_DPD_DELAY:-5s}"
VPN_FORCE_ENCAPSULATION="${VPN_FORCE_ENCAPSULATION:-yes}"
VPN_MOBIKE="${VPN_MOBIKE:-no}"
VPN_CHARON_LOGLEVEL="${VPN_CHARON_LOGLEVEL:-1}"
VPN_BLOCK_IPV6="${VPN_BLOCK_IPV6:-yes}"
VPN_NAT_KEEPALIVE="${VPN_NAT_KEEPALIVE:-300}"
VICI_SOCKET="${VICI_SOCKET:-/var/run/charon.vici}"

# Anexa DH group a cada proposta ESP (ex: aes256-sha256 → aes256-sha256-modp8192)
VPN_ESP_PROPOSALS_FULL=$(printf '%s' "$VPN_ESP_PROPOSALS" \
    | sed -E "s/[^,]+/&-${VPN_ESP_DH_GROUP}/g")

# ---------------------------------------------------------------------------
# Desabilitar plugins que exigem módulos do host (af_key, stroke, hw keys, etc)
# ---------------------------------------------------------------------------

log "Configurando plugins do charon..."

# kernel-pfkey usa AF_KEY sockets → requer módulo 'af_key' no host → DESABILITAR
# kernel-netlink usa AF_NETLINK/XFRM → módulo 'xfrm_user' (já presente) → MANTER
for plugin_conf in \
    /etc/strongswan.d/charon/kernel-pfkey.conf \
    /etc/strongswan.d/charon/kernel-libipsec.conf \
    /etc/strongswan.d/charon/bypass-lan.conf \
    /etc/strongswan.d/charon/ha.conf \
    /etc/strongswan.d/charon/forecast.conf \
    /etc/strongswan.d/charon/stroke.conf \
    /etc/strongswan.d/charon/pkcs11.conf \
    /etc/strongswan.d/charon/tpm.conf; do
    if [ -f "$plugin_conf" ]; then
        sed -i 's/load = yes/load = no/g' "$plugin_conf"
        log "  Plugin desabilitado: $(basename "$plugin_conf" .conf)"
    fi
done

# ---------------------------------------------------------------------------
# strongswan.conf — charon com kernel-netlink/XFRM e interface VICI/swanctl
# ---------------------------------------------------------------------------

mkdir -p /etc/strongswan.d/charon

cat > /etc/strongswan.conf << EOF
charon {
    ikesa_keepalive    = ${VPN_NAT_KEEPALIVE}
    install_routes     = yes
    install_virtual_ip = yes

    # Logs para stdout (docker logs)
    filelog {
        stdout {
            default     = ${VPN_CHARON_LOGLEVEL}
            time_format = %H:%M:%S
            ike = ${VPN_CHARON_LOGLEVEL}
            knl = ${VPN_CHARON_LOGLEVEL}
            cfg = ${VPN_CHARON_LOGLEVEL}
            net = ${VPN_CHARON_LOGLEVEL}
            esp = ${VPN_CHARON_LOGLEVEL}
            dmn = ${VPN_CHARON_LOGLEVEL}
        }
    }

    plugins {
        # kernel-pfkey: usa AF_KEY (requer módulo af_key no host) → DESABILITADO
        # Usamos kernel-netlink (AF_NETLINK/XFRM) que já está disponível
        kernel-pfkey {
            load = no
        }
        # kernel-netlink: XFRM via AF_NETLINK — apenas xfrm_user (já carregado no host)
        # route_table = 0: desabilita criação de regras de roteamento (ip rule add)
        # que falham em namespaces Docker e podem deixar o plugin em estado inválido
        kernel-netlink {
            load        = yes
            route_table = 0
        }
        # kernel-libipsec: requer /dev/net/tun → não disponível → DESABILITADO
        kernel-libipsec {
            load = no
        }
        # bypass-lan: pode crashar ao instalar políticas quando kernel-netlink
        # não inicializou completamente (routing table rules falharam) → DESABILITADO
        # Bypass de tráfego local será gerenciado pelas políticas XFRM diretamente
        bypass-lan {
            load = no
        }
        # VICI: socket de controle usado pelo swanctl
        vici {
            load   = yes
            socket = unix:///var/run/charon.vici
        }
    }
}
EOF

# ---------------------------------------------------------------------------
# swanctl.conf — conexão IKEv2 / EAP-MSCHAPv2 + PSK
# ---------------------------------------------------------------------------

mkdir -p /etc/swanctl/conf.d

cat > /etc/swanctl/conf.d/vpn.conf << SWANEOF
connections {
    ${VPN_NAME} {
        # IKEv2 com NAT-T forçado e MOBIKE desligado (padrão FortiGate dial-up)
        version  = 2
        remote_addrs = ${VPN_GATEWAY}
        proposals    = ${VPN_IKE_PROPOSALS}
        encap        = ${VPN_FORCE_ENCAPSULATION}
        mobike       = ${VPN_MOBIKE}
        dpd_delay    = ${VPN_DPD_DELAY}
        keyingtries  = 0
        rekey_time   = ${VPN_IKE_LIFETIME}s

        # IP virtual solicitado ao gateway FortiGate via IKEv2 CFG payload
        vips = ${VPN_VIRTUAL_IP}

        local {
            auth     = eap-mschapv2
            id       = ${VPN_LOCAL_ID}
            eap_id   = ${VPN_EAP_IDENTITY}
        }

        remote {
            auth = psk
            id   = ${VPN_REMOTE_ID}
        }

        children {
            ${VPN_NAME} {
                remote_ts    = ${VPN_REMOTE_TS}
                local_ts     = ${VPN_LOCAL_TS}
                esp_proposals = ${VPN_ESP_PROPOSALS_FULL}
                dpd_action   = restart
                start_action = start
                mode         = tunnel
                rekey_time   = ${VPN_ESP_LIFETIME}s
            }
        }
    }
}

secrets {
    ike-${VPN_NAME} {
        secret = "$(quote_secret "$VPN_PSK")"
    }
    eap-${VPN_NAME} {
        id     = ${VPN_EAP_IDENTITY}
        secret = "$(quote_secret "$VPN_PASSWORD")"
    }
}
SWANEOF

chmod 600 /etc/swanctl/conf.d/vpn.conf

log "Configuração gerada:"
log "  Gateway   : ${VPN_GATEWAY}"
log "  Usuário   : ${VPN_USER}"
log "  IP Virtual: ${VPN_VIRTUAL_IP}"
log "  Tunel TS  : ${VPN_REMOTE_TS}"
log "  Encap     : ${VPN_FORCE_ENCAPSULATION} | MOBIKE: ${VPN_MOBIKE}"

# ---------------------------------------------------------------------------
# Sysctls de rede (container namespace)
# ---------------------------------------------------------------------------

sysctl -w net.ipv4.ip_forward=1                      >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.all.accept_redirects=0        >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.all.send_redirects=0          >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.default.accept_redirects=0    >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.default.send_redirects=0      >/dev/null 2>&1 || true

if [ "${VPN_BLOCK_IPV6}" = "yes" ]; then
    sysctl -w net.ipv6.conf.all.disable_ipv6=1     >/dev/null 2>&1 || true
    sysctl -w net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------------------
# Loop principal: inicia charon e carrega config via VICI/swanctl
# ---------------------------------------------------------------------------

mkdir -p /run/charon /var/run

run_vpn() {
    log "Iniciando charon (VICI/kernel-netlink)..."

    # Charon sem starter — processo direto, PID gerenciado por nós
    /usr/lib/ipsec/charon &
    CHARON_PID=$!

    # Aguarda socket VICI estar disponível
    log "Aguardando socket VICI em ${VICI_SOCKET}..."
    i=0
    while [ ! -S "${VICI_SOCKET}" ]; do
        i=$((i + 1))
        if [ "$i" -ge 60 ]; then
            log "ERRO: socket VICI não apareceu após 30s — charon pode ter falhado." >&2
            kill "$CHARON_PID" 2>/dev/null || true
            return 1
        fi
        # Verifica se o processo ainda está vivo
        if ! kill -0 "$CHARON_PID" 2>/dev/null; then
            log "ERRO: charon morreu antes do socket VICI aparecer." >&2
            return 1
        fi
        sleep 0.5
    done

    log "charon pronto (PID=${CHARON_PID}). Carregando configuração swanctl..."
    swanctl --load-all --noprompt 2>&1 | while IFS= read -r line; do
        log "  swanctl: $line"
    done

    log "Conexão VPN iniciando (start_action=start)..."
    wait "$CHARON_PID" || true
    log "charon encerrou (PID=${CHARON_PID})."
}

# Captura SIGTERM/SIGINT para shutdown limpo
CHARON_PID=""
cleanup() {
    log "Recebido sinal de parada — encerrando charon..."
    [ -n "$CHARON_PID" ] && kill "$CHARON_PID" 2>/dev/null || true
    exit 0
}
trap cleanup TERM INT

# Loop de reinicialização automática (equivale ao restart do starter, mas dentro do container)
while true; do
    run_vpn || true
    log "Reiniciando charon em 5s..."
    sleep 5
done
