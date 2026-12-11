"""Perfis criptográficos migrados da interface desktop GPL-3.0-or-later.

Copyright (C) 2026 Jeiel Miranda.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

CRYPTO_PROFILES = {'auto': {'name': 'Automático (Padrão FortiGate)',
          'desc': 'Negociação flexível com cifras FortiGate recomendadas',
          'ike': 'aes256-sha256-modp2048, aes128-sha256-modp2048, aes256-sha256-modp8192, '
                 'aes256-sha256-modp4096, aes128-sha256-modp4096, aes256-sha1-modp2048, '
                 'aes128-sha1-modp2048',
          'esp': 'aes256-sha256-modp2048, aes128-sha256-modp2048, aes256-sha256-modp8192, '
                 'aes256-sha1-modp8192, aes128-sha256-modp8192, aes256-sha256, aes128-sha256, '
                 'aes256-sha1, aes128-sha1'},
 'high': {'name': 'Alta Segurança (MODP 8192 / 4096)',
          'desc': 'Criptografia reforçada (DH Groups 18 e 16)',
          'ike': 'aes256-sha256-modp8192, aes256-sha256-modp4096, aes128-sha256-modp4096, '
                 'aes256-sha256-modp2048',
          'esp': 'aes256-sha256-modp8192, aes256-sha1-modp8192, aes256-sha256'},
 'standard': {'name': 'Padrão Corporativo (DH Group 14 - MODP 2048)',
              'desc': 'Configuração mais comum em FortiGate corporativo',
              'ike': 'aes256-sha256-modp2048, aes128-sha256-modp2048',
              'esp': 'aes256-sha256-modp2048, aes256-sha256, aes128-sha256'},
 'modern': {'name': 'Moderno (Curvas Elípticas ECP / GCM)',
            'desc': 'Desempenho com AES-GCM e ECP256/ECP384',
            'ike': 'aes256gcm128-ecp256, aes128gcm128-ecp256, aes256-sha384-ecp384, '
                   'aes256-sha256-ecp256, aes256-sha256-modp2048',
            'esp': 'aes256gcm128, aes128gcm128, aes256-sha256, aes128-sha256'},
 'legacy': {'name': 'Compatibilidade Ampla (Legado DH2/DH5/SHA-1)',
            'desc': 'Para FortiOS com suporte a túneis legados',
            'ike': 'aes256-sha256-modp2048, aes256-sha1-modp2048, aes128-sha1-modp2048, '
                   'aes256-sha1-modp1536, aes256-sha1-modp1024, 3des-sha1-modp1024',
            'esp': 'aes256-sha256, aes256-sha1, aes128-sha1, 3des-sha1'}}

PROBE_CANDIDATES = [('DH Group 14 (MODP2048 - Padrão FortiOS)',
  'aes256-sha256-modp2048, aes128-sha256-modp2048',
  'aes256-sha256-modp2048, aes256-sha256'),
 ('DH Group 18 (MODP8192 - Alta Segurança)',
  'aes256-sha256-modp8192',
  'aes256-sha256-modp8192, aes256-sha256'),
 ('DH Group 14 SHA-1 (Compatibilidade FortiOS)',
  'aes256-sha1-modp2048',
  'aes256-sha1, aes256-sha256'),
 ('DH Group 16 (MODP4096)', 'aes256-sha256-modp4096', 'aes256-sha256-modp4096, aes256-sha256'),
 ('Curvas Elípticas ECP256 / GCM',
  'aes256gcm128-ecp256, aes256-sha256-ecp256',
  'aes256gcm128, aes256-sha256'),
 ('DH Group 5 (MODP1536 Legado)', 'aes256-sha1-modp1536', 'aes256-sha1'),
 ('DH Group 2 (MODP1024 / 3DES Legado)', '3des-sha1-modp1024', '3des-sha1')]


def split_proposals(value: str) -> list[str]:
    """Preserva cada proposta completa; não reaplica grupos DH."""
    return [item.strip() for item in value.split(",") if item.strip()]


def scrub_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Redige valores conhecidos e linhas de configuração com segredos."""
    result = str(text or "")
    for secret in sorted({str(value) for value in secrets if value}, key=len, reverse=True):
        result = result.replace(secret, "***REDACTED***")
    return re.sub(
        r'(?im)(\b(?:password|psk|secret|private[_-]?key)\b\s*[=:]\s*)([^\r\n]+)',
        r'\1***REDACTED***', result,
    )


def map_engine_error(output: str) -> str:
    """Traduz erros sem repetir saída bruta, que pode conter credenciais."""
    lower = str(output or "").lower()
    if any(item in lower for item in (
        "authentication_failure", "authentication_failed", "authentication failed",
        "eap_mschapv2 method failed", "auth_failed",
    )):
        return "Falha de autenticação. Verifique usuário, senha, PSK e permissões no FortiGate."
    if "no_proposal_chosen" in lower or "no acceptable proposal" in lower:
        return "Propostas criptográficas incompatíveis. Selecione outro perfil ou sonde a negociação IKE."
    if "no shared key found" in lower or ("psk" in lower and any(
        item in lower for item in ("missing", "no secret", "found no")
    )):
        return "PSK ausente ou indisponível no motor VPN."
    if any(item in lower for item in ("retransmit", "timed out", "timeout")):
        return "Tempo esgotado: verifique o gateway e a liberação de UDP 500/4500."
    if "vip" in lower and any(item in lower for item in ("not supported", "failed to install")):
        return "Não foi possível instalar o IP virtual atribuído pelo FortiGate."
    if any(item in lower for item in ("permission denied", "operation not permitted", "access is denied")):
        return "O container não possui as permissões de rede necessárias. Verifique NET_ADMIN e XFRM."
    if any(item in lower for item in ("connection refused", "no such file", "vici")):
        return "O motor VPN não está disponível. Verifique os logs do serviço vpn."
    return "Falha na conexão VPN. Consulte o diagnóstico sem credenciais para identificar o motivo."
