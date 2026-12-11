#!/bin/sh
# Liveness is independent of an established FortiGate connection.
set -eu
exec python -c 'import os,httpx; path=os.environ.get("CONTROL_SOCKET","/run/vpn-control/control.sock"); c=httpx.Client(transport=httpx.HTTPTransport(uds=path),base_url="http://gateway",timeout=3,trust_env=False); r=c.get("/healthz"); r.raise_for_status()'
