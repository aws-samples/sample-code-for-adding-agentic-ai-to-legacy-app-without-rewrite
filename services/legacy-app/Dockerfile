# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# OrderDesk legacy application — long-running FastAPI service (ECS Fargate).
# Multi-architecture digest for the approved Amazon Linux 2023 public ECR image.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal@sha256:158a9044f9dc0777f098b76c8b54346f6ed4560b9a6a416dec7a5ba3bc483af4 AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN dnf install -y python3.14 python3.14-pip shadow-utils \
    && dnf clean all \
    && rm -rf /var/cache/dnf \
    && ln -s /usr/bin/python3.14 /usr/local/bin/python

WORKDIR /app

# Install the complete hash-locked runtime graph, then copy the application and AWS-published RDS
# trust bundle used by psycopg's `sslmode=verify-full` connection.
COPY requirements.lock ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock
COPY app ./app
COPY certs/global-bundle.pem ./certs/global-bundle.pem
RUN echo "90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b  ./certs/global-bundle.pem" \
    | sha256sum --check --strict

# Run as a non-root user.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser

EXPOSE 8080

# No HEALTHCHECK: ECS ignores one in the image. The load balancer's target group probes /healthz, and
# ECS replaces a task that fails it (infra/lib/legacy-app-stack.ts).
# checkov:skip=CKV_DOCKER_2: the platform health-checks this container, through /healthz

# Default command serves the API. The ECS service runs `python -m app.bootstrap` (migrate + seed)
# first; scripts/session/reset_demo_data.sh runs `python -m app.seed reset` as a one-off task.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--no-access-log"]
