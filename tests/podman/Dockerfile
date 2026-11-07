# Test bench: rootless Podman inside a Docker container, to try openjail on Podman without installing it on the host.
# Built and run by tests/podman/run.sh (needs `docker run --privileged`: a throwaway test box, not for daily use).
ARG DEBIAN=13
FROM debian:${DEBIAN}-slim
# podman, its rootless helpers (uidmap: newuidmap/newgidmap; slirp4netns or passt for networking; fuse-overlayfs for
# storage when the kernel cannot do rootless overlay), catatonit for --init, crun (keep-groups), python3 for openjail.
RUN apt-get update \
    && apt-get install -y --no-install-recommends podman uidmap catatonit slirp4netns fuse-overlayfs crun \
        ca-certificates python3 procps iptables \
        $(apt-cache show passt >/dev/null 2>&1 && echo passt) \
    && rm -rf /var/lib/apt/lists/*
# a normal user with a subordinate id range, as a desktop install would have
RUN useradd -m -u 1000 -s /bin/bash tester \
    && echo tester:100000:65536 > /etc/subuid && echo tester:100000:65536 > /etc/subgid
# no systemd in the box: cgroupfs manager and file-based events (Podman's defaults expect systemd)
RUN mkdir -p /home/tester/.config/containers \
    && printf '[engine]\ncgroup_manager = "cgroupfs"\nevents_logger = "file"\n' > /home/tester/.config/containers/containers.conf \
    && chown -R tester: /home/tester/.config
USER tester
WORKDIR /home/tester
CMD ["sleep", "infinity"]
