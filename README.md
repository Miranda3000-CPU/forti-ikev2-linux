# FortiClient IKEv2/IPsec em Docker Compose

Container com strongSwan para conectar em um gateway FortiGate/FortiClient VPN usando IKEv2/IPsec com usuario, senha e chave pre-compartilhada.

## Uso

1. Crie o arquivo `.env`:

   ```sh
   cp .env.example .env
   ```

2. Edite as credenciais:

   ```env
   VPN_GATEWAY=198.51.100.20
   VPN_USER=meu.usuario
   VPN_PASSWORD=minha-senha
   VPN_PSK=minha-chave-pre-compartilhada
   ```

3. Suba o container:

   ```sh
   docker compose up -d --build
   ```

   Se o daemon estiver sem pools automáticos livres, ajuste `VPN_DOCKER_SUBNET` para uma subnet privada livre e suba de novo.

4. Veja os logs:

   ```sh
   docker compose logs -f vpn
   ```

5. Valide o tunel:

   ```sh
docker compose exec vpn ipsec statusall
   ```

## Usando a VPN em outro servico

Para que outro container use a mesma pilha de rede da VPN, use:

```yaml
services:
  app:
    image: curlimages/curl:latest
    network_mode: "service:vpn"
    depends_on:
      vpn:
        condition: service_healthy
    command: ["sleep", "infinity"]
```

## Variaveis

Obrigatorias:

- `VPN_GATEWAY`: IP ou DNS do gateway FortiGate.
- `VPN_USER`: usuario da VPN.
- `VPN_PASSWORD`: senha da VPN.
- `VPN_PSK`: chave pre-compartilhada.

Opcionais:

- `VPN_REMOTE_TS`: trafego remoto protegido. Use `0.0.0.0/0` para full tunnel ou sub-redes como `10.0.0.0/8,172.16.0.0/12`.
- `VPN_IKE_PROPOSALS`: propostas IKEv2.
- `VPN_ESP_PROPOSALS`: propostas ESP.
- `VPN_REMOTE_ID`: identidade esperada do gateway. Padrao: `%any`.
- `VPN_LOCAL_ID`: identidade local. Padrao: valor de `VPN_USER`.
- `VPN_EAP_IDENTITY`: identidade EAP. Padrao: valor de `VPN_USER`.

## Observacoes

Este perfil assume autenticacao IKEv2 com `rightauth=psk` no gateway e `leftauth=eap-mschapv2` para usuario/senha, combinacao comum em VPN IPsec dial-up com FortiGate. Se o seu FortiGate foi configurado para outro metodo de autenticacao ou propostas criptograficas restritas, ajuste as variaveis opcionais.

O container usa IPsec/XFRM do kernel Linux, nao tun/tap. Em ambiente de producao, a rede Docker do container fica fixa em `forticlient-vpn-net` e nao depende do pool padrao do daemon.

Em alguns hosts pode ser necessario carregar modulos IPsec no host:

```sh
sudo modprobe af_key
sudo modprobe xfrm_user
```
