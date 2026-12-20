# Build with --network=none and artifacts/dist as the only context.
FROM python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0
WORKDIR /opt/yodel
COPY yodel-1.0.0-linux-x86_64.tar.gz SHA256SUMS ./
RUN grep '  yodel-1.0.0-linux-x86_64.tar.gz$' SHA256SUMS | sha256sum -c - && \
    tar xzf yodel-1.0.0-linux-x86_64.tar.gz && \
    python -I tools/install.py --host && \
    useradd --no-create-home --uid 10001 --home-dir /tmp --shell /usr/sbin/nologin yodel
ENV PATH="/opt/yodel/.venv/bin:/opt/yodel/.venv/pgserver/pginstall/bin:$PATH" HOME=/tmp
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["python","-I","-m","host"]
CMD ["dinner","--case","DIN06","--variant","lost"]
