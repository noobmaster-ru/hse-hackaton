FROM debian:bookworm-slim
ARG TESTLIB_REV=b0f7477019d79ba900a57c1cda30f262065c01f6
RUN apt-get update && apt-get install -y --no-install-recommends g++ python3 ca-certificates curl \
 && curl -fsSL --retry 3 "https://raw.githubusercontent.com/MikeMirzayanov/testlib/${TESTLIB_REV}/testlib.h" -o /usr/local/include/testlib.h \
 && rm -rf /var/lib/apt/lists/*
COPY worker.py /usr/local/lib/codehacker-worker.py
WORKDIR /work
USER 65534:65534
ENTRYPOINT ["/usr/bin/python3","-I","/usr/local/lib/codehacker-worker.py"]
