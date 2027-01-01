# Built by sandbox.py from a small generated context, never from the repository.
# The grader, ledger, references and later tickets must not get into an image.
FROM rust:1.93.0-slim-bookworm AS core
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src src
RUN cargo build --release --locked

FROM python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0 AS python
RUN pip install --no-cache-dir --disable-pip-version-check pytest==9.2.0 mypy==1.18.2 && \
    useradd --uid 10001 --no-create-home --home-dir /tmp agent && \
    mkdir -p /work /start /opt/lib
COPY serve.py /opt/serve.py
ENV PYTHONPATH=/opt/lib:/work MYPYPATH=/opt/lib PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER agent
WORKDIR /work
CMD ["sleep", "14400"]

FROM python AS yodel
USER root
COPY --from=core /build/target/release/yodel-core /opt/target/release/yodel-core
COPY yodel /opt/lib/yodel
COPY engine.py /opt/lib/engine.py
COPY yodel_tool.py /opt/yodel_tool.py
RUN printf '#!/bin/sh\nexec python /opt/yodel_tool.py "$@"\n' > /usr/local/bin/yodel && \
    chmod 755 /usr/local/bin/yodel
USER agent
