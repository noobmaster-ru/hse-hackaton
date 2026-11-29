FROM ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b
COPY packages.lock /opt/packages.lock
RUN apt-get update && DEBIAN_FRONTEND=noninteractive xargs -a /opt/packages.lock apt-get install -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
# The worker and its mailbox stay outside the contestant's filesystem.
RUN mkdir -p /jail/work /jail/dev /control && cp -al /usr /jail/usr && \
    for d in /lib /lib64 /bin /sbin; do if test -e "$d"; then cp -a "$d" /jail/; fi; done && \
    ln -s /work/job /jail/tmp && touch /jail/dev/null
COPY worker.py /opt/worker.py
ENTRYPOINT ["/usr/bin/python3","-IB","/opt/worker.py"]
