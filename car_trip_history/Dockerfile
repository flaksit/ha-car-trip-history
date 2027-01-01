ARG BUILD_FROM=ghcr.io/home-assistant/base-python:3.14-alpine3.24-2026.12.0
FROM ${BUILD_FROM}

WORKDIR /app
COPY requirements.txt .
RUN pip3 install --no-cache-dir --only-binary :all: -r requirements.txt
COPY trip_history trip_history

# The Supervisor gives the version in config.yaml.
ARG BUILD_VERSION=dev
ENV APP_VERSION=${BUILD_VERSION} PYTHONUNBUFFERED=1

# One process: the service manager of the base image is not needed, Docker's own init reaps what ends.
ENTRYPOINT ["python3", "-m", "trip_history"]
