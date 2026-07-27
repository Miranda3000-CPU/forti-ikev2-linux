#!/bin/sh
# healthcheck.sh — verifica se o túnel IKEv2 está ESTABLISHED via swanctl/VICI
set -eu

VPN_NAME="${VPN_NAME:-forticlient}"

# swanctl usa VICI socket — sem dependência de af_key
swanctl --list-sas --ike "${VPN_NAME}" 2>/dev/null | grep -q 'ESTABLISHED'
