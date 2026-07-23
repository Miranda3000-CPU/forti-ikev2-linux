#!/bin/sh
set -eu

VPN_NAME="${VPN_NAME:-forticlient}"

ipsec status "$VPN_NAME" 2>/dev/null | grep -q 'ESTABLISHED'
