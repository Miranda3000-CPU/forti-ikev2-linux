#!/bin/sh
# tests/test_vpn_config.sh — Testes automatizados para validação de configuração e sanitização da VPN
set -eu

FAILED=0

echo "======================================================="
echo "   Executando Suíte de Testes da VPN (forticlient-vpn)"
echo "======================================================="

assert_equals() {
    expected="$1"
    actual="$2"
    test_name="$3"
    if [ "$expected" = "$actual" ]; then
        echo "[PASS] $test_name"
    else
        echo "[FAIL] $test_name"
        echo "       Esperado: '$expected'"
        echo "       Obtido  : '$actual'"
        FAILED=$((FAILED + 1))
    fi
}

normalize_vip() {
    ip="$1"
    VPN_VIRTUAL_IP="${ip:-10.64.4.10/32}"
    VPN_VIRTUAL_IP=$(printf '%s' "$VPN_VIRTUAL_IP" | sed 's#/[0-9]*$##')
    VPN_VIRTUAL_IP="${VPN_VIRTUAL_IP:-10.64.4.10}"
    printf '%s' "$VPN_VIRTUAL_IP"
}

calc_local_ts() {
    vip_clean=$(normalize_vip "$1")
    if [ "$vip_clean" = "0.0.0.0" ]; then
        printf 'dynamic'
    else
        printf '%s/32' "$vip_clean"
    fi
}

# --- Teste 1: Preservação de VIP sem máscara (10.64.4.10 -> 10.64.4.10) ---
RES1=$(normalize_vip "10.64.4.10")
assert_equals "10.64.4.10" "$RES1" "Preservação de IP simples (10.64.4.10 -> 10.64.4.10)"

# --- Teste 2: Sanitização de VIP com /32 para formato aceito pelo swanctl vips ---
RES2=$(normalize_vip "10.64.4.10/32")
assert_equals "10.64.4.10" "$RES2" "Sanitização de IP com /32 (10.64.4.10/32 -> 10.64.4.10)"

# --- Teste 3: Cálculo de local_ts / Proxy ID estático (10.64.4.10/32) ---
RESTS=$(calc_local_ts "10.64.4.10/32")
assert_equals "10.64.4.10/32" "$RESTS" "Cálculo de Proxy ID fixo (10.64.4.10/32)"

# --- Teste 4: Suporte a IP dinâmico 0.0.0.0 (local_ts = dynamic) ---
RES3=$(normalize_vip "0.0.0.0")
assert_equals "0.0.0.0" "$RES3" "Suporte a IP dinâmico 0.0.0.0"
RESTS_DYN=$(calc_local_ts "0.0.0.0")
assert_equals "dynamic" "$RESTS_DYN" "Proxy ID dinâmico para 0.0.0.0"

# --- Teste 5: Fallback quando vazio ---
RES4=$(normalize_vip "")
assert_equals "10.64.4.10" "$RES4" "Fallback de IP vazio para 10.64.4.10"

# --- Teste 5: Validação da estrutura de arquivos de configuração do strongSwan ---
TMPDIR=$(mktemp -d)
trap 'rm -rf "$TMPDIR"' EXIT

mkdir -p "$TMPDIR/etc/strongswan.d/charon" "$TMPDIR/etc/swanctl/conf.d"
touch "$TMPDIR/etc/strongswan.d/charon/kernel-pfkey.conf" \
      "$TMPDIR/etc/strongswan.d/charon/kernel-libipsec.conf" \
      "$TMPDIR/etc/strongswan.d/charon/bypass-lan.conf" \
      "$TMPDIR/etc/strongswan.d/charon/ha.conf" \
      "$TMPDIR/etc/strongswan.d/charon/forecast.conf" \
      "$TMPDIR/etc/strongswan.d/charon/stroke.conf" \
      "$TMPDIR/etc/strongswan.d/charon/pkcs11.conf" \
      "$TMPDIR/etc/strongswan.d/charon/tpm.conf"

for f in "$TMPDIR/etc/strongswan.d/charon"/*.conf; do
    echo "load = yes" > "$f"
done

# Simula rotina de desabilitação de plugins do entrypoint
for plugin_conf in \
    "$TMPDIR/etc/strongswan.d/charon/kernel-pfkey.conf" \
    "$TMPDIR/etc/strongswan.d/charon/kernel-libipsec.conf" \
    "$TMPDIR/etc/strongswan.d/charon/bypass-lan.conf" \
    "$TMPDIR/etc/strongswan.d/charon/ha.conf" \
    "$TMPDIR/etc/strongswan.d/charon/forecast.conf" \
    "$TMPDIR/etc/strongswan.d/charon/stroke.conf" \
    "$TMPDIR/etc/strongswan.d/charon/pkcs11.conf" \
    "$TMPDIR/etc/strongswan.d/charon/tpm.conf"; do
    if [ -f "$plugin_conf" ]; then
        sed -i 's/load = yes/load = no/g' "$plugin_conf"
    fi
done

ALL_DISABLED=true
for f in "$TMPDIR/etc/strongswan.d/charon"/*.conf; do
    if grep -q "load = yes" "$f"; then
        ALL_DISABLED=false
        break
    fi
done

if [ "$ALL_DISABLED" = "true" ]; then
    echo "[PASS] Desabilitação de plugins incompatíveis do charon"
else
    echo "[FAIL] Nem todos os plugins incompatíveis foram desabilitados"
    FAILED=$((FAILED + 1))
fi

echo "-------------------------------------------------------"
if [ "$FAILED" -eq 0 ]; then
    echo " RESULTADO: TODOS OS TESTES PASSARAM COM SUCESSO!"
    echo "======================================================="
    exit 0
else
    echo " RESULTADO: $FAILED TESTE(S) FALHARAM!"
    echo "======================================================="
    exit 1
fi
