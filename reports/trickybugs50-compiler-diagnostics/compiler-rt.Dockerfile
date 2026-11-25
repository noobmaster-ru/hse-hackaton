FROM hackathon-v2-diagnostics:1
USER root
RUN apt-get update && apt-get install -y --no-install-recommends libclang-rt-14-dev && rm -rf /var/lib/apt/lists/*
USER 65534:65534
