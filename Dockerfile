# 作者：AGI|林溪
# 时间：2026-12-09
# 描述：Agent Harness 后端独立部署镜像，不包含任何前端文件。

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
COPY skills ./skills
COPY data/.gitkeep ./data/.gitkeep

RUN pip install --no-cache-dir .

EXPOSE 8090

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${APP_PORT:-8090}"]

