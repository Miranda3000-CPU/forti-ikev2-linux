FROM debian:12-slim

ENV DEBIAN_FRONTEND=noninteractive

# strongswan-charon  : daemon charon (IKEv2) com interface VICI/swanctl
# strongswan-swanctl : cliente swanctl para gerenciar charon via VICI
# NÃO instalamos strongswan-starter/stroke: evita dependência de AF_KEY (kernel af_key)
# O charon usa kernel-netlink (XFRM via AF_NETLINK) que não requer módulo extra no host.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        iproute2 \
        iptables \
        libcharon-extauth-plugins \
        libcharon-extra-plugins \
        libstrongswan-extra-plugins \
        strongswan-charon \
        strongswan-swanctl \
    && rm -rf /var/lib/apt/lists/*
# libstrongswan-extra-plugins: fornece crypto (des, md4) necessário para eap-mschapv2
# kernel-libipsec (do pacote acima) é desabilitado via strongswan.conf (load = no)
# — sem /dev/net/tun, não precisa e não crashará

COPY docker/entrypoint.sh /entrypoint.sh
COPY docker/healthcheck.sh /healthcheck.sh

RUN chmod +x /entrypoint.sh /healthcheck.sh

ENTRYPOINT ["/entrypoint.sh"]
