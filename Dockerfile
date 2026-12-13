# Poker Hand Lab in server mode (invite-only accounts). CPU only: the solvers use NumPy here, not a graphics card.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir pokerkit==0.7.7 numpy \
 && useradd --create-home --uid 10001 lab && mkdir /data && chown lab:lab /data
WORKDIR /app
COPY --chown=lab:lab poker_lab ./poker_lab
COPY --chown=lab:lab pyproject.toml ./
USER lab
VOLUME /data
EXPOSE 8765
# Inside the container the lab must listen on every address so the web-server container can reach it. Its port is never published to
# the host or the internet (see docker-compose.yml): only the Caddy container talks to it, which is why --trust-proxy is right here.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/login', timeout=4).status == 200 else 1)"
CMD ["python", "-m", "poker_lab.web", "--server", "--data-dir", "/data", "--host", "0.0.0.0", "--port", "8765", "--trust-proxy"]
