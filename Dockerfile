FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md uv.lock ./
COPY src ./src
COPY experiments ./experiments
RUN pip install --no-cache-dir -e .
RUN mkdir /artifacts && chmod 1777 /artifacts
USER 65532:65532
ENTRYPOINT ["telos-experiment"]
CMD ["run", "/app/experiments/smoke/manifest.yaml", "--output-root", "/artifacts"]
