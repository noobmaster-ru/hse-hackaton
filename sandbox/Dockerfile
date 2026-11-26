FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends g++ python3 libc6-dev && rm -rf /var/lib/apt/lists/*
COPY monitor.cpp /build/monitor.cpp
RUN g++ -std=c++17 -O2 -Wall -Wextra -Werror /build/monitor.cpp -o /usr/local/bin/monitor && rm -rf /build
COPY validate.py /usr/local/lib/v2_validate.py
COPY materialize.py /usr/local/lib/v2_materialize.py
USER 65534:65534
WORKDIR /tmp
ENTRYPOINT ["/usr/local/bin/monitor"]
