# Reverse proxy

luxtokens speaks plain HTTP on a Docker network and needs an HTTPS proxy in front of it. Use the proxy you already run; this page says what it must do and shows nginx and Caddy.

## What the proxy must do

- **Serve HTTPS for the server's name.** The sign-in cookie is `Secure`, so nobody can sign in over plain HTTP. Desk displays and the telemetry script accept only `https://` addresses.
- **Send requests to `http://172.30.1.35:8000`**, the app's address on `prod-edge`.
- **Keep the `Host` header.** The app refuses any name not in `ALLOWED_HOSTS`.
- **Set `X-Forwarded-For` and `X-Forwarded-Proto`.** Rate limits count per client address, and without them every client looks like the proxy.
- **Allow request bodies of 4 MB.** That is the most the intake accepts, and nginx refuses anything over 1 MB unless told otherwise.
- **Come from `172.30.1.2`**, the address `compose.yml` trusts (`FORWARDED_ALLOW_IPS`). Forwarded headers from anywhere else are ignored.

There are no WebSockets and no long-lived responses to configure.

Every machine running Claude Code, and every desk display, must trust the certificate. One from a public authority such as Let's Encrypt works everywhere. It can be had for a private server with a DNS challenge.

## Joining the network

A proxy run by Compose joins `prod-edge` in its own compose file:

```yaml
services:
  proxy:
    networks:
      default:
      prod-edge:
        ipv4_address: 172.30.1.2

networks:
  prod-edge:
    external: true
```

A proxy started with `docker run` joins with `docker network connect --ip 172.30.1.2 prod-edge <container>`. Do this again if the container is recreated.

## nginx

```nginx
server {
    listen 443 ssl;
    server_name luxtokens.example.net;

    ssl_certificate     /etc/nginx/certs/luxtokens.crt;
    ssl_certificate_key /etc/nginx/certs/luxtokens.key;

    client_max_body_size 4m;

    location / {
        proxy_pass http://172.30.1.35:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

If you raise `OTLP__MAX_BODY_BYTES`, raise `client_max_body_size` with it.

## Caddy

```caddy
luxtokens.example.net {
    reverse_proxy 172.30.1.35:8000
}
```

Caddy keeps `Host` and sets the forwarded headers by itself, and has no body limit by default.

## Check it

```sh
curl -i https://luxtokens.example.net/health/live
```

| Answer            | Means                                                                           |
| ----------------- | ------------------------------------------------------------------------------- |
| `200`             | the proxy and the app are both working                                          |
| `400`             | the `Host` header is not in `ALLOWED_HOSTS`, or the proxy rewrites it           |
| `502`             | the proxy cannot reach `172.30.1.35:8000`: is it on `prod-edge`, is the app up? |
| certificate error | the machine does not trust the certificate                                      |

## Keep it private

The pages are behind a sign-in, but luxtokens is built for one person or a small team on a trusted network. Limit the proxy's listener to your LAN or VPN. [Security](../../SECURITY.md) has the full model.
