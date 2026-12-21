# openjail/net: the companion of a jail whose openjail.toml has a [network] table. It owns the jail's network
# namespace and holds the nftables rules that close its outbound traffic. Its main process is `sleep`, or, with the
# connection log on (the default), the listener that writes what the rules hand it (openjail-netlog, net/netlog.py).
# Built by `openjail build`; same Debian base as the agents' image, so it adds one layer. python3 and not
# python3-minimal: the listener needs the socket module, which the minimal package is not sure to carry.
FROM debian:13-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends nftables python3 \
    && rm -rf /var/lib/apt/lists/*
COPY netlog.py /usr/local/bin/openjail-netlog
RUN chmod 755 /usr/local/bin/openjail-netlog
LABEL openjail.net=2
