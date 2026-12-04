FROM apify/actor-python:3.12

COPY pyproject.toml README.md ./
COPY crawlkit ./crawlkit
RUN pip install --no-cache-dir ".[apify]" \
    && python3 --version && pip --version

COPY . ./
CMD ["python3", "-m", "crawlkit.apify_actor"]
