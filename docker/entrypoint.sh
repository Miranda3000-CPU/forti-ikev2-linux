#!/bin/sh
set -eu

require_env() {
  name="$1"
  eval "value=\${$name:-}"
  if [ -z "$value" ]; then
    echo "Missing required environment variable: $name" >&2
    exit 1
  fi
}

quote_secret() {
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
}

require_env VPN_GATEWAY
require_env VPN_USER
require_env VPN_PASSWORD
require_env VPN_PSK

VPN_NAME="${VPN_NAME:-forticlient}"
VPN_REMOTE_ID="${VPN_REMOTE_ID:-%any}"
VPN_LOCAL_ID="${VPN_LOCAL_ID:-$VPN_USER}"
VPN_EAP_IDENTITY="${VPN_EAP_IDENTITY:-$VPN_USER}"
VPN_REMOTE_TS="${VPN_REMOTE_TS:-0.0.0.0/0}"
VPN_IKE_PROPOSALS="${VPN_IKE_PROPOSALS:-aes128-sha256-modp4096,aes256-sha256-modp4096,aes256-sha256-modp2048,aes256-sha256-modp1536,aes256-sha256-modp1024,aes256-sha1-modp2048,aes256-sha1-modp1536,aes256-sha1-modp1024,aes128-sha256-modp2048,aes128-sha256-modp1536,aes128-sha256-modp1024,aes128-sha1-modp2048,aes128-sha1-modp1536,aes128-sha1-modp1024}"
VPN_ESP_PROPOSALS="${VPN_ESP_PROPOSALS:-aes256-sha256,aes256-sha1,aes128-sha256,aes128-sha1}"
VPN_IKE_LIFETIME="${VPN_IKE_LIFETIME:-86400}"
VPN_ESP_LIFETIME="${VPN_ESP_LIFETIME:-43200}"
VPN_ESP_DH_GROUP="${VPN_ESP_DH_GROUP:-modp8192}"
VPN_DPD_DELAY="${VPN_DPD_DELAY:-5s}"
VPN_DPD_TIMEOUT="${VPN_DPD_TIMEOUT:-15s}"
VPN_DPD_RETRY="${VPN_DPD_RETRY:-3}"
VPN_KEYINGTRIES="${VPN_KEYINGTRIES:-%forever}"
VPN_FORCE_ENCAPSULATION="${VPN_FORCE_ENCAPSULATION:-yes}"
VPN_MOBIKE="${VPN_MOBIKE:-no}"
VPN_UNIQUEIDS="${VPN_UNIQUEIDS:-no}"
VPN_NAT_KEEPALIVE="${VPN_NAT_KEEPALIVE:-300}"
VPN_CHARON_LOGLEVEL="${VPN_CHARON_LOGLEVEL:-1}"
VPN_BLOCK_IPV6="${VPN_BLOCK_IPV6:-yes}"

mkdir -p /etc/ipsec.d /run/strongswan

# Optional hardware-backed key plugins are installed as dependencies of
# strongSwan extras, but this VPN uses PSK + EAP and does not need them.
if [ -f /etc/strongswan.d/charon/pkcs11.conf ]; then
  sed -i 's/load = yes/load = no/' /etc/strongswan.d/charon/pkcs11.conf
fi
if [ -f /etc/strongswan.d/charon/tpm.conf ]; then
  sed -i 's/load = yes/load = no/' /etc/strongswan.d/charon/tpm.conf
fi

cat >/etc/ipsec.conf <<EOF
config setup
    uniqueids=${VPN_UNIQUEIDS}
    charondebug="ike ${VPN_CHARON_LOGLEVEL}, knl ${VPN_CHARON_LOGLEVEL}, cfg ${VPN_CHARON_LOGLEVEL}, net ${VPN_CHARON_LOGLEVEL}, esp ${VPN_CHARON_LOGLEVEL}, dmn ${VPN_CHARON_LOGLEVEL}, mgr ${VPN_CHARON_LOGLEVEL}"

conn %default
    keyexchange=ikev2
    type=tunnel
    dpdaction=restart
    dpddelay=${VPN_DPD_DELAY}
    dpdtimeout=${VPN_DPD_TIMEOUT}
    fragmentation=yes
    forceencaps=${VPN_FORCE_ENCAPSULATION}
    keyingtries=${VPN_KEYINGTRIES}
    mobike=${VPN_MOBIKE}
    installpolicy=yes

conn ${VPN_NAME}
    auto=start
    right=${VPN_GATEWAY}
    rightid=${VPN_REMOTE_ID}
    rightauth=psk
    rightsubnet=${VPN_REMOTE_TS}
    left=%defaultroute
    leftsourceip=%config
    leftid=${VPN_LOCAL_ID}
    leftauth=eap-mschapv2
    eap_identity=${VPN_EAP_IDENTITY}
    ike=${VPN_IKE_PROPOSALS}!
    esp=$(printf '%s' "${VPN_ESP_PROPOSALS}" | sed -E "s/[^,]+/&-${VPN_ESP_DH_GROUP}/g")!
    ikelifetime=${VPN_IKE_LIFETIME}s
    lifetime=${VPN_ESP_LIFETIME}s
EOF

cat >/etc/ipsec.secrets <<EOF
: PSK "$(quote_secret "$VPN_PSK")"
${VPN_EAP_IDENTITY} : EAP "$(quote_secret "$VPN_PASSWORD")"
EOF
chmod 600 /etc/ipsec.secrets

mkdir -p /etc/strongswan.d/charon

cat >/etc/strongswan.conf <<EOF
charon {
    ikesa_keepalive = ${VPN_NAT_KEEPALIVE}
    install_routes = yes
    install_virtual_ip = yes
}
EOF

# These sysctls can fail on restricted runtimes; Compose also declares them.
sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.all.accept_redirects=0 >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.all.send_redirects=0 >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.default.accept_redirects=0 >/dev/null 2>&1 || true
sysctl -w net.ipv4.conf.default.send_redirects=0 >/dev/null 2>&1 || true

if [ "${VPN_BLOCK_IPV6}" = "yes" ]; then
  sysctl -w net.ipv6.conf.all.disable_ipv6=1 >/dev/null 2>&1 || true
  sysctl -w net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1 || true
fi

ipsec start --nofork
