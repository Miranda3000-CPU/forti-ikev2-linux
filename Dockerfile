# syntax=docker/dockerfile:1.7
# Update the manifest digest and the dependency locks together after validation.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 vpnmanager \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin vpnmanager \
    && install -d -o root -g vpnmanager -m 2770 /run/vpn-control

FROM runtime AS web
COPY LICENSE NOTICE ./
COPY vpn_manager ./vpn_manager
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import httpx; httpx.get('http://127.0.0.1:8080/healthz',timeout=3,trust_env=False).raise_for_status()"]
CMD ["python", "-m", "vpn_manager.web"]

FROM runtime AS proxy-build
WORKDIR /src
ADD --checksum=sha256:a3ffd3f977306f9d35b4e09eefa35134355e35c7b91650e154336aaa0173c913 https://codeload.github.com/3proxy/3proxy/tar.gz/refs/tags/1.0.5 /tmp/3proxy.tar.gz
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends gcc make libc6-dev \
    && tar xzf /tmp/3proxy.tar.gz --strip-components=1 \
    && cp Makefile.Linux src/Makefile.var \
    && make -C src -j2 ../bin/3proxy HTTPSRV=false OPENSSL_CHECK=false WOLFSSL_CHECK=false PAM_CHECK=false PCRE_CHECK=false \
    && strip bin/3proxy

FROM runtime AS proxy-package-amd64
ADD --checksum=sha256:40c7a0b1c96787585a87212ab9d3bd6903aae3cfb01b9522aec43d8e9dad2da9 https://github.com/3proxy/3proxy/releases/download/1.0.5/3proxy-1.0.5.x86_64.deb /tmp/3proxy.deb

FROM runtime AS proxy-package-arm64
ADD --checksum=sha256:94185a8ca01d5536e3e569b64b51145dd3f4535f400b38e7b1bd85aa942c0ea2 https://github.com/3proxy/3proxy/releases/download/1.0.5/3proxy-1.0.5.arm64.deb /tmp/3proxy.deb

FROM proxy-package-${TARGETARCH} AS proxy-package
RUN dpkg-deb -x /tmp/3proxy.deb /opt/3proxy
ADD --checksum=sha256:f5e721e29a4d208084ed44fb5df14eab3e44374fbd8d5ad92d733ffa397cb9dd https://raw.githubusercontent.com/3proxy/3proxy/1.0.5/copying /opt/3proxy/copying

FROM runtime AS gateway-deps
ENV DEBIAN_FRONTEND=noninteractive \
    CONTROL_SOCKET=/run/vpn-control/control.sock \
    STATE_DIR=/var/lib/vpn-manager
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates dnsmasq-base iproute2 iptables \
        libcharon-extauth-plugins libcharon-extra-plugins libstrongswan-extra-plugins libstrongswan-standard-plugins \
        strongswan-charon strongswan-swanctl \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 0700 /var/lib/vpn-manager /run/vpn-manager \
    && install -d -m 0755 /etc/swanctl/conf.d
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends conntrack wireguard-go wireguard-tools \
    && rm -rf /var/lib/apt/lists/*
COPY --from=proxy-package /opt/3proxy/bin/3proxy /usr/local/bin/3proxy
COPY --from=proxy-package /opt/3proxy/usr/share/doc/3proxy/copyright /usr/share/doc/3proxy/package-copyright
COPY --from=proxy-package --chmod=644 /opt/3proxy/copying /usr/share/doc/3proxy/copyright
COPY docker/strongswan.conf /etc/strongswan.conf
COPY --chmod=755 docker/healthcheck.sh /usr/local/bin/vpn-healthcheck

FROM gateway-deps AS gateway
COPY LICENSE NOTICE ./
COPY vpn_manager ./vpn_manager
EXPOSE 8888/tcp 51820/udp
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD ["/usr/local/bin/vpn-healthcheck"]
CMD ["python", "-m", "vpn_manager.gateway"]

FROM gateway-deps AS test
COPY LICENSE NOTICE ./
COPY requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY vpn_manager ./vpn_manager
COPY tests ./tests
COPY pytest.ini ./
CMD ["python", "-m", "pytest", "-q", "tests", "--ignore=tests/integration"]
