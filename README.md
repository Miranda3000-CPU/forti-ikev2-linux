![FortiClient VPN Manager — IKEv2/IPsec em containers](docs/imagens/github-social-preview.jpg)

# FortiClient VPN Manager em containers

Painel local para conectar uma VPN FortiGate **IKEv2/IPsec** com autenticação EAP + PSK. O container faz a autenticação no FortiGate. O modo **Computador inteiro** encaminha o tráfego IPv4 dos aplicativos e o DNS do sistema por uma interface WireGuard local. O modo **Navegador VPN** oferece um proxy para um perfil separado do navegador.

## Comece aqui

**Se os containers já estão rodando**, abra o [painel local](http://localhost:8080). Ele abre sem senha. O botão **Tutorial** mostra os controles na própria tela. A [wiki de Miranda3000-CPU/forti-ikev2-linux](https://github.com/Miranda3000-CPU/forti-ikev2-linux/wiki) reúne os guias de uso.

![Ilustração do painel e do destaque de um controle durante o tutorial](docs/imagens/guia-painel.svg)

**Na primeira instalação**, use Docker Engine com Compose no Linux ou Docker Desktop em modo de containers Linux no Windows e macOS. Baixe o [repositório Miranda3000-CPU/forti-ikev2-linux](https://github.com/Miranda3000-CPU/forti-ikev2-linux), abra um terminal na pasta que contém `docker-compose.yml` e execute:

```sh
docker compose up -d --build
```

O comando usa as portas padrão. Copie `.env.example` para `.env` apenas para personalizá-las. O runtime Linux do Docker precisa oferecer XFRM/IPsec e `/dev/net/tun`.

### 1. Conecte o container

1. No [painel](http://localhost:8080), informe o gateway FortiGate, o usuário, a senha e a chave compartilhada (PSK) fornecidos pela sua organização.
2. Clique em **Conectar FortiGate** e aguarde a indicação de conexão. Se já estiver conectado, siga para o próximo passo.
3. Em **Computador inteiro → Configurar computador**, clique em **Baixar perfil WireGuard (.conf)**. Guarde `fortivpn.conf` neste computador: contém uma chave privada. Cada usuário deve usar o perfil do seu próprio container.

### 2. Ligue o perfil no seu sistema

O container mantém a sessão corporativa. O perfil **fortivpn** direciona os aplicativos do computador para esse container. Para instalar o cliente, use as [distribuições oficiais do WireGuard](https://www.wireguard.com/install/).

| Sistema | Primeira configuração | Ativar ou desativar |
| --- | --- | --- |
| Linux com GNOME / NetworkManager | Se **fortivpn** já aparece em **Configurações → Rede**, o perfil já existe. Se estiver editando o perfil importado, preserve a chave, o par e **Adicionar rotas para o par**. Clique em **Aplicar** se fez alterações e volte para **Rede**. Se o perfil ainda não existir e houver **Importar de arquivo** na seção VPN, selecione `fortivpn.conf`. | Na lista de conexões, ligue a chave ao lado de **fortivpn**. Desligue a mesma chave para voltar à conexão comum. Você pode fazer isso pela interface gráfica, sem usar `nmcli`. |
| Windows | Abra o aplicativo WireGuard, escolha **Importar túnel de arquivo** (*Import tunnel(s) from file*) e selecione `fortivpn.conf`. | Selecione **fortivpn** e clique em **Ativar** (*Activate*) ou **Desativar** (*Deactivate*). |
| macOS | Abra WireGuard, escolha **Importar túnel de arquivo**, selecione `fortivpn.conf` e permita adicionar a configuração VPN quando o sistema solicitar. | Selecione **fortivpn** no WireGuard e use **Ativar** ou **Desativar**. |

![Editor WireGuard do GNOME com o perfil fortivpn e o endereço do par local](docs/imagens/wireguard-gnome.png)

No editor do GNOME, **Porta de escuta** pertence ao computador. Deixe-a em automático (`0`) no perfil importado. O endereço `127.0.0.1:51820` em **Pares** identifica o container e usa a porta publicada pelo Docker.

<details>
<summary>Meu Linux não oferece importação de WireGuard pela interface gráfica</summary>

Com NetworkManager, importe uma vez na pasta do download:

```sh
nmcli connection import type wireguard file ./fortivpn.conf
```

Depois, use o controle de **Rede** para ligar e desligar. Como alternativa em distribuições com `wg-quick` e `resolvconf`, execute `chmod 600 fortivpn.conf` e `sudo wg-quick up ./fortivpn.conf`; para desligar, use `sudo wg-quick down ./fortivpn.conf`. Escolha um gerenciador por perfil.

</details>

### 3. Confirme o acesso

Abra, no navegador habitual, um endereço permitido pelo FortiGate. Exemplos desta rede: `http://10.64.11.2/` e `https://10.64.10.1:6464/`. Para outro serviço, use o endereço e a porta dele. Quando o painel mostrar **Contato recente** em **Computador inteiro**, houve comunicação WireGuard com o container. O tráfego de internet IPv4 depende das permissões do FortiGate. Aplicativos mantêm suas próprias regras para certificados HTTPS.

![Login do dashboard FortiGate aberto pelo endereço interno 10.64.10.1 na porta 6464](docs/imagens/dashboard-fortigate.png)

A tela acima pede as credenciais do **serviço acessado**. O painel local do container abre sem senha.

| O que aparece | O que fazer |
| --- | --- |
| O painel não abre | Verifique `docker compose ps` na pasta do projeto e se a porta do painel é a indicada em `WEB_PORT` (padrão 8080). |
| O painel aguarda o computador | Confirme que o FortiGate está conectado e ligue o perfil WireGuard importado neste computador. **Aplicar** no editor apenas salva os campos. |
| O IP abre, mas o nome do serviço falha | Confira o DNS recebido pelo FortiGate e o DNS selecionado pelo sistema. Veja a [verificação de DNS por plataforma](docs/SYSTEM.md#dns-do-sistema-em-um-windows-com-vários-adaptadores). |
| A conexão comum parou após a queda da VPN | Desative **fortivpn** no sistema. Reconecte o FortiGate pelo painel e depois reative **fortivpn**. |

Se mudar a porta WireGuard, o IP de transporte do FortiGate, a sub-rede ou as chaves desta instalação, baixe e importe o perfil atualizado. A execução e o acesso foram validados em Linux; a homologação nativa em Windows e macOS continua pendente.

## Usar a VPN em um perfil separado do navegador

1. Abra **Configurar navegador VPN**, clique em **Baixar lançadores (.zip)** e extraia o arquivo. Abra `Navegador-VPN-Windows.cmd` no Windows, execute `sh Navegador-VPN-Linux.sh` no Linux ou abra `Navegador-VPN-macOS.command` no macOS. No macOS, também é possível executar `sh Navegador-VPN-macOS.command` no Terminal.
2. Na nova janela, digite a URL original do serviço, incluindo protocolo e porta. Por exemplo, `https://10.64.10.1:6464/login?redir=%2F`. Para outro dashboard, abra outra aba e digite seu endereço.
3. Se o navegador pedir autenticação para o proxy `127.0.0.1:8888`, use **Mostrar credenciais do proxy** no painel. Para entrar no dashboard, use o login do próprio serviço.

Abra o perfil sempre pelo lançador. Toda a navegação HTTP/HTTPS desse perfil passa pelo proxy, exceto o acesso local ao painel. Nomes internos são resolvidos usando o DNS da VPN. A exceção para certificados HTTPS não confiáveis vale para **todos os sites visitados nesse perfil**. Com o WireGuard do computador desativado, os demais aplicativos usam a conexão comum.

O painel e o proxy são publicados em loopback, por padrão nas portas `8080` e `8888`. Para usar outras portas, configure `WEB_PORT` e `PROXY_PORT` no `.env`, recrie os serviços e baixe os lançadores atualizados. Cada usuário executa a própria instalação Docker. O ZIP só contém scripts e instruções, sem senhas.

## Quando a VPN cair

O container bloqueia o encaminhamento e o proxy interrompe suas conexões. Enquanto o WireGuard do computador estiver ativo, os destinos roteados pelo perfil deixam de responder. Reconecte o FortiGate pelo painel local ou desative o WireGuard no computador para recuperar a conexão comum.

## Configuração e privacidade

- As preferências e a credencial própria do proxy ficam no volume Docker `state` com permissões restritas. A opção **Salvar credenciais** controla a persistência de senha e PSK da VPN.
- O FortiGate atribui o endereço de origem (VIP). Por padrão, `0.0.0.0` solicita um VIP dinâmico. Se o gateway não fornecer servidores DNS corporativos, informe-os nas opções avançadas.
- A **URL para diagnóstico HTTP** e a opção **Validar certificado HTTPS no teste** servem ao teste do painel. O usuário escolhe livremente os endereços ao navegar.
- Logs e diagnósticos ocultam segredos conhecidos. Revise endereços e identificadores antes de compartilhar diagnósticos.

## Migrar da interface desktop

O painel substitui a antiga interface Tk. A lógica de configuração, perfis criptográficos, métodos EAP, sondagem, interpretação de erros e diagnóstico foi consolidada no pacote `vpn_manager`.

Use a importação explícita no painel para carregar um `config.json` da interface antiga ou as variáveis `VPN_*` de um `.env` anterior. O importador trata os dados como texto/JSON; não executa scripts nem procura credenciais no computador. Credenciais protegidas por DPAPI precisam ser informadas novamente. Campos de serviços, permissões, interfaces físicas e integração com o sistema operacional não são migrados.

Não é necessário instalar strongSwan, Python, Tkinter ou auxiliares administrativos no host. Os instaladores próprios, a pasta `fortclient-GUI/` e o script de deploy com dados pessoais foram removidos. A licença e os avisos de autoria foram preservados na raiz.

## Operação

```sh
# Estado dos serviços e logs
docker compose ps
docker compose logs -f vpn web

# Verificar somente a disponibilidade do serviço VPN
docker compose exec vpn vpn-healthcheck

# SAs e políticas, sem expor credenciais
docker compose exec vpn swanctl --list-sas --uri unix:///run/charon.vici
docker compose exec vpn ip xfrm policy

# Parar sem apagar configurações
docker compose down
```

O comando `docker compose down` preserva o volume de configuração. A opção `--volumes` apaga também as credenciais salvas.

## Testes

Toda a validação automatizada pode ser executada em containers:

```sh
docker compose --env-file .env.example --profile test run --rm --build tests

# Cria redes e credenciais descartáveis, sem conectar ao FortiGate real.
docker compose -p fortivpn-integration -f tests/integration/compose.yml up --build --abort-on-container-exit --exit-code-from check check
docker compose -p fortivpn-integration -f tests/integration/compose.yml down --volumes --remove-orphans
```

A integração usa serviços de teste isolados para verificar o encaminhamento pelo WireGuard e pelo proxy até o IPsec. A CI também constrói imagens OCI para amd64 e arm64.

## Limites de rede

O perfil WireGuard oferece rotas para a internet IPv4 e usa o DNS do container. O loopback e o transporte até o FortiGate precisam continuar acessíveis localmente. Rotas locais mais específicas, como uma LAN sobreposta à rede corporativa, podem prevalecer sobre as rotas do perfil. O túnel FortiGate negocia IPv4. O perfil direciona IPv6 ao container para descarte. O proxy do navegador atende HTTP, HTTPS e WebSocket.

Veja [a documentação do sistema](docs/SYSTEM.md) para arquitetura, API e validação. Licença GPLv3 ou superior: [LICENSE](LICENSE). Componentes e autoria: [NOTICE](NOTICE).
