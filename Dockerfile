FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY crawlkit ./crawlkit
RUN pip install --no-cache-dir ".[analytics]"

# Mount your project (crawlkit.yaml + adapters/ + data/) at /work
WORKDIR /work
VOLUME ["/work"]
ENTRYPOINT ["crawlkit"]
CMD ["--help"]
