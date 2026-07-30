#!/bin/bash
# deploy-production.sh — Envia configuracao de producao e reinicia o container VPN.
#
# Uso: ./deploy-production.sh
#
# Pre-requisitos:
#   - Arquivo .env.production preenchido com as credenciais reais
#   - Acesso SSH sem senha ao servidor de producao (ou com chave configurada)

set -euo pipefail

PROD_HOST="${PROD_HOST:-root@177.74.2.190}"
PROD_DIR="${PROD_DIR:-/home/jeiel/forticlient-vpn}"

# Verifica se o arquivo de producao existe
if [ ! -f ".env.production" ]; then
  echo "ERRO: Arquivo .env.production nao encontrado." >&2
  echo "      Crie-o a partir do template: cp .env.production.example .env.production" >&2
  exit 1
fi

echo "==> [1/4] Enviando .env.production para $PROD_HOST:$PROD_DIR/.env ..."
scp .env.production "$PROD_HOST:$PROD_DIR/.env"

echo "==> [2/4] Parando container VPN em producao ..."
ssh "$PROD_HOST" "cd $PROD_DIR && docker compose down"

echo "==> [3/4] Subindo container VPN em producao (rebuild) ..."
ssh "$PROD_HOST" "cd $PROD_DIR && docker compose up -d --build"

echo "==> [4/4] Aguardando healthcheck (30s) ..."
sleep 30

echo ""
echo "==> Status da VPN em producao:"
ssh "$PROD_HOST" "cd $PROD_DIR && docker compose exec vpn swanctl --list-sas" || {
  echo ""
  echo "ATENCAO: swanctl --list-sas falhou. Verifique os logs:"
  echo "  ssh $PROD_HOST 'cd $PROD_DIR && docker compose logs vpn'"
}

echo ""
echo "==> Deploy concluido."
