# Integração de WireGuard, proxy e IPsec

O cenário cria seis containers em duas redes Docker descartáveis. Um deles representa o computador do usuário e importa o perfil WireGuard exportado pelo gateway. Nele, aplicações acessam os serviços com sockets comuns ou pelo proxy dedicado.

| Serviço | Endereço | Função |
| --- | --- | --- |
| server | 198.18.0.10 e 198.19.0.10 | Responder IKEv2 com PSK, EAP e pool de endereços virtuais |
| vpn | 198.18.0.20 | Gateway com WireGuard em UDP 51820 e proxy HTTP em TCP 8888 |
| check | 198.18.0.30 | Computador com wg-quick, cliente HTTP do proxy e controle via socket Unix |
| resource | 198.19.0.20 | Dashboard HTTP na porta 8080 e DNS corporativo |
| internet | 198.18.0.25 | Serviço externo simulado, alcançável originalmente sem VPN, com HTTP e UDP |
| dashboard | 198.19.0.21 | Segundo dashboard, com HTTPS e WebSocket na porta 6464 |

O computador simulado pertence apenas à rede externa. O endpoint de transporte do perfil aponta para a bridge do gateway na fixture. O DNS do perfil é aplicado em seu resolv.conf privado e wg-quick instala as rotas no namespace do teste. O primeiro dashboard redireciona para `https://dashboard.internal.test:6464/login?redir=%2F`. O nome só pode ser resolvido pelo DNS de teste, que exige que a consulta venha de um endereço virtual negociado. A resposta do dashboard permite conferir também o IP de origem do tráfego HTTP, o caminho e o cookie da sessão. O certificado autoassinado é gerado no início do teste. Todas as credenciais são exclusivas das fixtures.

```sh
docker compose -p fortivpn-integration -f tests/integration/compose.yml up --build --abort-on-container-exit --exit-code-from check check
docker compose -p fortivpn-integration -f tests/integration/compose.yml down --volumes --remove-orphans
```

O teste exige HTTP 407 sem credencial válida e HTTP 200 nos dois dashboards com a credencial do proxy. Confere uma conexão WebSocket dentro de CONNECT e interrompe a VPN enquanto o cliente continua em execução. As requisições pelo proxy devem falhar, inclusive para um destino que aceita conexão direta. Em seguida, a reconexão com outro endereço virtual deve restabelecer os dois dashboards. Uma queda do responder também deve bloquear o acesso.

O tráfego TCP, UDP e DNS do computador com perfil ativo deve sair pelo VIP negociado. Ao desligar o IPsec, a interface WireGuard permanece ativa e o serviço de internet simulado deve ficar inacessível, inclusive por UDP. O teste também confere a rota IPv6 do perfil, as exceções para loopback e transporte, a troca de VIP e a restauração da saída comum ao desativar o perfil local.

O engine Docker precisa oferecer XFRM, /dev/net/tun e permitir NET_ADMIN no gateway e nas fixtures de rede. O cenário usa apenas as redes Docker 198.18.0.0/24 e 198.19.0.0/24, sem publicar portas no computador.
