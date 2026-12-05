# Optional: the API service itself in a container.
#
# SECURITY: this container needs the host's Docker socket to create sandboxes.
# Access to the Docker socket is ROOT-EQUIVALENT on the host: anyone who controls
# this process can start a privileged container. Run it only on a host you would
# trust it with, publish it on 127.0.0.1, and never expose it to the internet
# without authentication. See README "Deployment".
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
RUN pip install --no-cache-dir uv==0.13.13
# Build at the same path the venv runs from: venv scripts hard-code that path.
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# Exact locked dependencies + the project, into a self-contained venv.
RUN uv sync --frozen --no-dev --no-editable --compile-bytecode

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
# Unprivileged user; it is given the Docker socket's group at run time (compose).
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["uvicorn", "--factory", "sandbox_runner.api:app_from_env", "--host", "0.0.0.0", "--port", "8000"]
