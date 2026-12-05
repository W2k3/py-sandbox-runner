# Sandbox image for py-sandbox-runner: runs ONE untrusted snippet, then is destroyed.
# Build:  docker build -t sandbox-runner/python:0.1.0 sandbox-image/
#
# Base pinned by digest (not just tag) so every build uses identical bytes.
# To patch: `docker pull python:3.12-slim`, take the new digest, bump the tag.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# 1. Apply Debian security updates (the pinned base can lag behind fixes; CI's
#    trivy scan fails on fixable HIGH/CRITICAL CVEs). Base pinned, patches dated.
# 2. Strip setuid/setgid bits (su, mount, passwd, ...): no binary may gain root.
# 3. Remove package managers and su: nothing to install or escalate with
#    (the network is off anyway; this is defence in depth).
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} + \
 && rm -rf /usr/bin/apt* /usr/bin/dpkg* /usr/sbin/dpkg* /usr/bin/su \
           /var/lib/apt/lists/* /var/cache/apt /var/cache/debconf

# Unbuffered output: if the run is killed at the deadline, what it already
# printed still reaches the logs. No .pyc writes (the root FS is read-only).
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp

# nobody:nogroup. The executor also sets user=65534:65534 at run time.
USER 65534:65534
WORKDIR /tmp

# No ENTRYPOINT/CMD tricks: the executor always supplies the command.
