FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc
COPY packages.lock /opt/packages.lock
RUN apt-get update && xargs -a /opt/packages.lock apt-get install -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
# The worker and its mailbox stay outside the contestant's filesystem.
RUN mkdir -p /jail/work /jail/dev /control && cp -al /usr /jail/usr && \
    for d in /lib /lib64 /bin /sbin; do if test -e "$d"; then cp -a "$d" /jail/; fi; done && \
    ln -s /work/job /jail/tmp && touch /jail/dev/null
COPY worker.py /opt/worker.py
ENTRYPOINT ["/usr/bin/python3","-IB","/opt/worker.py"]
