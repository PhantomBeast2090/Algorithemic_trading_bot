FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY backend ./backend
COPY broker ./broker
COPY strategies ./strategies
COPY risk ./risk
COPY backtesting ./backtesting
COPY ml ./ml
COPY database ./database
COPY configs ./configs

RUN pip install --upgrade pip && pip install -e .

ENTRYPOINT ["upshot"]
CMD ["check"]
