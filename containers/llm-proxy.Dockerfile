FROM python:3.14-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE /app/
COPY src /app/src
RUN pip install --no-cache-dir . && chmod -R a+rX /app

USER nobody
EXPOSE 8080
ENTRYPOINT ["puppy-bench", "proxy", "--host", "0.0.0.0", "--port", "8080"]
