# Documentação do sistema

## Serviços e isolamento

```text
Computador → WireGuard local :51820/UDP → wg0 → SNAT para VIP ─┐
Perfil Chrome/Chromium → proxy local :8888/TCP → origem VIP ────┼→ ipsec0 → FortiGate
DNS do sistema via WireGuard ou do proxy → dnsmasq → origem VIP ─┘

Painel local :8080 → container web → socket Unix → controlador VPN → charon
```

`web` executa como UID/GID 10001, sem capabilities e com filesystem somente leitura. O serviço abre uma sessão local e encaminha apenas operações conhecidas à API interna por socket Unix. Não possui acesso à configuração persistente nem ao socket Docker.

`vpn` administra o IPsec com as capacidades `NET_ADMIN` e `NET_BIND_SERVICE` no namespace do container. A interface XFRM depende do kernel Linux do runtime.

A imagem do gateway inclui o executável oficial do 3proxy 1.0.5. O Docker verifica o SHA-256 do pacote AMD64 ou ARM64 e extrai o binário durante o build. A compilação da mesma versão a partir do código-fonte também está disponível com `docker build --target proxy-build .` e faz parte da CI.

O volume `control` contém o socket administrativo em diretório setgid de grupo 10001. O socket usa modo `0660`; o volume é montado somente para leitura no serviço web. O volume `state` pertence exclusivamente ao serviço VPN e guarda preferências e chaves. Dados transitórios e configurações efetivas ficam em `/run/vpn-manager`.

## Computador inteiro

O usuário conecta o FortiGate pelo painel e importa o perfil privado `fortivpn.conf` no cliente WireGuard do computador. O único peer é o container local, publicado em loopback, por padrão na porta UDP 51820. A sessão IPsec e a autenticação com o FortiGate continuam no container. Baixar o perfil e ativá-lo no sistema operacional são passos distintos.

O perfil encaminha a internet IPv4 à interface WireGuard e configura o DNS do sistema no endereço interno do container. A saída necessária para o transporte IPsec e o loopback ficam fora das rotas capturadas pelo perfil. Como a sessão FortiGate é IPv4, o container descarta o tráfego IPv6 roteado pela interface WireGuard. As tabelas de rotas e políticas de DNS do sistema operacional ainda se aplicam, inclusive rotas locais mais específicas.

O gateway aceita encaminhamento do peer WireGuard pela interface XFRM e traduz a origem para o VIP atribuído à sessão. Quando o túnel cai, bloqueia o encaminhamento até que uma nova sessão esteja pronta. O cliente pode desativar o perfil local para voltar à conexão comum. A configuração de confiança de certificados continua sob controle de cada aplicativo.

### DNS do sistema em um Windows com vários adaptadores

O perfil inclui o endereço do resolvedor na linha `DNS`, normalmente `10.250.1.1`. Com as rotas particionadas do perfil, o Windows pode também consultar o DNS do Wi-Fi ou da Ethernet. Para direcionar as consultas unicast feitas pela API DNS do Windows ao container, o administrador pode usar uma regra local da tabela NRPT para o namespace raiz (`.`). Aplicativos com resolvedor próprio, como um navegador com DNS sobre HTTPS personalizado, seguem suas próprias configurações. [Resolução de nomes em VPNs no Windows](https://learn.microsoft.com/en-us/windows/security/operating-system-security/network-security/vpn/vpn-name-resolution).

Após ativar o WireGuard, abra o PowerShell como administrador. Use o valor de `DNS` do perfil como `$vpnDns`. Confira se a rota para ele usa a interface WireGuard. Em máquinas gerenciadas, verifique as regras efetivas antes de criar a regra local. Uma GPO pode ignorar regras locais e um sufixo específico pode prevalecer sobre a raiz. Preserve as políticas existentes e peça ao responsável pelo domínio que faça a integração se houver conflito.

```powershell
$vpnDns = '10.250.1.1'
Find-NetRoute -RemoteIPAddress $vpnDns | Select-Object InterfaceAlias, InterfaceIndex
Get-DnsClientNrptPolicy -Effective | Select-Object Namespace, NameServers
```

Em uma máquina sem regras existentes, aplique após a ativação do túnel. O identificador exibido em `Name` permite remover apenas esta regra, inclusive em outra sessão do PowerShell. [Adicionar regra NRPT](https://learn.microsoft.com/en-us/powershell/module/dnsclient/add-dnsclientnrptrule).

```powershell
$wgRule = Add-DnsClientNrptRule -Namespace '.' -NameServers $vpnDns -DisplayName 'FortiVPN local - DNS WireGuard' -PassThru -ErrorAction Stop
$wgRule | Select-Object Name, DisplayName, Namespace, NameServers
Clear-DnsClientCache
Get-DnsClientNrptPolicy -Effective | Select-Object Namespace, NameServers
Resolve-DnsName example.org. -Type A -DnsOnly -NoHostsFile
```

A política efetiva deve mostrar `.` com o único servidor indicado no perfil. Repita a consulta com o nome completo de um serviço interno. Para verificar o caminho, capture a consulta nas interfaces WireGuard e física e procure o nome consultado na porta 53. Ele deve aparecer somente no túnel. Informar `-Server` no teste selecionaria o servidor manualmente e deixaria de testar a política.

A regra é persistente. Ao encerrar o modo **Computador inteiro**, desative o perfil e remova a regra para restaurar a resolução normal. Se a sessão do PowerShell foi encerrada, recupere o identificador com `Get-DnsClientNrptRule | Where-Object DisplayName -eq 'FortiVPN local - DNS WireGuard' | Select-Object Name, Namespace, NameServers` e use o valor de `Name` no lugar de `$wgRule.Name`. [Remover uma regra por identificador](https://learn.microsoft.com/en-us/powershell/module/dnsclient/remove-dnsclientnrptrule).

```powershell
Remove-DnsClientNrptRule -Name $wgRule.Name -Force
Clear-DnsClientCache
Get-DnsClientNrptPolicy -Effective | Select-Object Namespace, NameServers
```

### Verificar DNS e rotas no Linux e macOS

- **Linux com systemd-resolved:** execute `resolvectl status`. Na interface WireGuard, procure o DNS do perfil e o domínio de roteamento `~.`. Confira também se outra interface tem domínios mais específicos. Use `resolvectl query example.org` e repita com um nome interno. Observe a interface da resposta. Em sistemas com outro resolvedor, consulte os servidores configurados pelo gerenciador DNS local e teste com `getent ahostsv4` seguido do nome. [Manual do resolvectl](https://www.freedesktop.org/software/systemd/man/latest/resolvectl.html).
- **macOS:** execute `scutil --dns`. Confira o servidor para as consultas padrão e os resolvedores específicos de cada domínio. Use `route -n get 10.250.1.1` com o DNS do perfil e confira a interface WireGuard, normalmente `utunN`. Consulte o resolvedor do sistema com `dscacheutil -q host -a name example.org` e repita com um nome interno.
- Para confirmar o caminho de uma consulta sem cache, observe o DNS nas interfaces WireGuard e física ao mesmo tempo, com `sudo tcpdump -ni INTERFACE 'port 53'` em terminais separados. Use os nomes reais das interfaces. Uma resposta DNS em cache não gera pacotes. Essa verificação cobre DNS convencional, não tráfego HTTPS de resolvedores específicos de aplicativos.

Para conferir a rota de um serviço, use `ip route get 10.64.11.2` no Linux, `route -n get 10.64.11.2` no macOS ou `Find-NetRoute -RemoteIPAddress 10.64.11.2` no Windows. Uma rota da LAN com prefixo mais longo que a rota do perfil pode levar aquele destino pela interface física, mesmo com um handshake recente. Nesse caso, identifique a sobreposição e ajuste o endereçamento ou a política de rotas antes de distribuir o perfil.

## Perfil do navegador

O perfil usa um proxy HTTP publicado em `127.0.0.1:8888` (ajustável por `PROXY_PORT`). A cada conexão, o navegador informa o host e a porta ao proxy. Para HTTPS ele estabelece um túnel CONNECT. A negociação TLS, as origens, os cookies e os redirecionamentos pertencem ao navegador e ao serviço de destino.

O painel fornece lançadores para Chrome/Chromium em Windows, Linux e macOS. Cada lançador usa um diretório de perfil exclusivo, o proxy fixo e uma exceção de acesso direto apenas para o painel em `http://127.0.0.1:WEB_PORT`. A navegação usa o DNS do proxy. Os lançadores bloqueiam a resolução de nomes no host pelo perfil, desativam QUIC e restringem o UDP do WebRTC ao tráfego permitido pelo proxy. O perfil aceita certificados HTTPS não confiáveis em todos os sites abertos nele.

O ZIP contém os lançadores e instruções. A senha do proxy é gerada por instalação e consultada separadamente em uma sessão autenticada. O usuário a informa no diálogo de autenticação do navegador.

## Configuração e operação

As preferências têm uma única representação validada no backend. O formulário aceita configuração incompleta antes da primeira conexão; conectar exige gateway, usuário, senha e PSK válidos. Senha e PSK não aparecem nas respostas de leitura. Atualizações preservam os segredos omitidos, permitindo alterar preferências sem reenviá-los.

A configuração em disco é substituída atomicamente, com diretório restrito e arquivo `0600`. Quando salvar credenciais estiver desativado, senha e PSK não são persistidas. Configurações inválidas não são executadas. A importação de JSON ou variáveis de ambiente antigas é explícita e não executa comandos.

Os perfis `auto`, `high`, `standard`, `modern` e `legacy` preservam as propostas da interface anterior. As propostas ESP já podem conter grupo DH; o controlador não acrescenta um segundo sufixo. Métodos EAP disponíveis: MSCHAPv2, MD5 e GTC, conforme aceitação do FortiGate.

Conexão, desconexão e sondagem são operações serializadas com progresso e resultado consultáveis. Falhas de autenticação, proposta ou carregamento aparecem como erros de operação. O processo principal supervisiona charon e os serviços do proxy e do DNS e encerra seus filhos ao receber sinais do runtime.

O teste HTTP do painel usa `fortios_url` e `http_verify_tls` somente para o diagnóstico. A configuração do navegador permite vários destinos simultaneamente.

## Tráfego, DNS e queda do túnel

O proxy usa como origem o endereço IPv4 virtual efetivamente atribuído pelo FortiGate. A regra de origem seleciona `ipsec0` (interface XFRM com `if_id=42`). Um filtro de saída impede usar a interface Docker com esse endereço mesmo na remoção das rotas.

O DNS escuta em loopback para o proxy e no endereço WireGuard do container para o computador. Os servidores vêm do FortiGate ou da configuração explícita. As consultas aos servidores corporativos também usam o VIP. A porta 53 permanece interna.

O controlador só disponibiliza o proxy depois que a sessão IKE estiver estabelecida, a CHILD_SA estiver instalada e a rede estiver configurada. Na desconexão ou na troca de VIP, ele encerra as conexões do proxy e reconfigura o DNS e o roteamento. O perfil dedicado permanece configurado para usar o proxy durante a queda. O painel continua disponível para recuperar o túnel.

## Interface administrativa

A API pública fica sob `/api` e exige sessão local. O painel abre a sessão automaticamente, sem senha. Os cookies de sessão são `HttpOnly` e `SameSite=Strict`. Mutações exigem proteção CSRF e verificação de origem. Não há CORS aberto nem publicação do backend privilegiado por TCP.

Operações disponíveis:

| Recurso | Comportamento |
| --- | --- |
| Sessão | Iniciar, consultar e encerrar a sessão local |
| Configuração | Ler campos públicos, salvar, apagar e importar dados legados |
| Status | Estado FortiGate, VIP, seletores negociados, DNS, disponibilidade do proxy do navegador |
| Ações | Iniciar conexão, desconectar ou sondar propostas; retornam uma operação consultável |
| Logs | Consultar registros redigidos |
| Navegador VPN | `GET /api/browser-access` consulta o estado, `GET /api/browser-access/credentials` revela a credencial e `GET /api/browser-access/launchers` baixa o ZIP |
| Computador inteiro | `GET /api/wireguard/profile` baixa o perfil com a chave privada do peer local em uma sessão autenticada, com o túnel disponível |
| Diagnóstico | Download ZIP com informações úteis e segredos ocultados |

`GET /healthz` verifica disponibilidade do serviço. A API interna oferece também `GET /readyz` para disponibilidade do túnel. Um gateway desconectado pode estar saudável; isso permite configurar e corrigir a VPN pelo painel sem depender da conexão remota.

O objeto `browser_access` do status informa endereço local, porta e disponibilidade. O status e o ZIP de lançadores omitem a senha.

O objeto `wireguard` distingue disponibilidade do perfil e último handshake observado. Um handshake recente comprova contato entre o cliente e o container. O painel não pode inspecionar as rotas, o DNS ou o estado administrativo do host. Se o endereço do gateway, a porta local, as chaves ou a sub-rede mudarem, baixe e importe o perfil atualizado.

## Build, CI e atualização

O Dockerfile tem targets `web`, `gateway` e `test`. A imagem Python usa digest de manifesto multi-arquitetura e as dependências Python, incluindo transitivas, são fixadas em `requirements.txt`. Os pacotes Linux são obtidos dos repositórios Debian na construção. Para repetir uma implantação use a mesma imagem construída, identificada por digest; reconstruções podem incorporar atualizações desses pacotes.

A CI executa testes unitários/API e integração entre containers, depois produz imagens OCI para amd64 e arm64. Os artefatos não são instaladores nativos e não são publicados em registro automaticamente. Atualizações de base/dependências devem passar pela mesma validação.

As portas publicadas no loopback são TCP 8080 para o painel, TCP 8888 para o proxy e UDP 51820 para o WireGuard.

## Validação

Use os comandos no README para os testes de unidade/API e para a integração isolada com um responder strongSwan, DNS e serviços de teste. Para homologar a instalação real, abra o mesmo perfil com duas abas, digite URLs originais em hosts e portas diferentes, confirme os recursos da página e os redirecionamentos. Desconecte no painel e tente novas requisições nas duas abas. Reconecte e verifique o retorno do acesso. Valide separadamente os lançadores em cada plataforma oferecida.

Para o modo de computador inteiro, importe o perfil no cliente da plataforma e confirme um handshake recente no painel. Valide o acesso às URLs originais em um navegador habitual, um serviço TCP ou UDP por outro programa, nomes internos pelo DNS do túnel e a saída IPv4 para um destino público. Com o WireGuard ativo, desconecte o FortiGate e confira o bloqueio de novas conexões e consultas pelo túnel. Desative o WireGuard para testar a recuperação da conexão comum.

## Licença e migração

O código aproveitado da interface desktop permanece GPLv3 ou superior, com autoria e avisos na raiz. A oferta escrita histórica de fontes dos antigos artefatos Windows fica preservada em `docs/legacy-source-offer.txt`. Nenhum serviço nativo, instalador, executável vendorizado ou alteração de permissões do host faz parte da nova execução.
