# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# OrderDesk agent — Bedrock AgentCore Runtime container.
# AgentCore Runtime requires linux/arm64 images; CDK builds this for arm64.
# Multi-architecture digest for the approved Amazon Linux 2023 public ECR image.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal@sha256:158a9044f9dc0777f098b76c8b54346f6ed4560b9a6a416dec7a5ba3bc483af4

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN dnf install -y python3.14 python3.14-pip shadow-utils \
    && dnf clean all \
    && rm -rf /var/cache/dnf \
    && ln -s /usr/bin/python3.14 /usr/local/bin/python

WORKDIR /app

# Install the complete hash-locked runtime graph, then copy the application source.
COPY requirements.lock ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock
COPY app ./app

RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser

# AgentCore Runtime contract: HTTP server on 8080 exposing /invocations and /ping.
EXPOSE 8080

# No HEALTHCHECK: AgentCore Runtime checks the container's health itself, through GET /ping.
# checkov:skip=CKV_DOCKER_2: the platform health-checks this container, through /ping

# Tracing copies the conversation three ways, each with its own switch, and all three are off here.
# Spans keep their structure (which call, how long, token counts, tool names) and lose the
# conversation, so telemetry does not become another copy of what the model saw. The cost is
# deliberate: an evaluator that scores a turn needs that content. Verified live after a demo run: the
# Runtime's log group held no customer name, contact, order line, ticket, user message, reply, model
# input, or standing system instructions. It does hold a failed tool call's error text (in that span's
# status) and the rep's id (the Memory SDK logs the namespace it searched).
#  - Strands puts standing system instructions, model inputs, tool inputs/results, and replies in its
#    spans unless redaction is opted into; an EMPTY unredacted list redacts all of them
#    (strands/telemetry/tracer.py).
#  - ADOT turns on GenAI message capture for the Bedrock client under AgentCore
#    (aws_opentelemetry_distro.py: setdefault ...CAPTURE_MESSAGE_CONTENT "true"); setting it first wins.
#  - ADOT's own MCP instrumentation records every tool call's arguments and result, with no switch of
#    its own; AWS_GENAI_INSTRUMENTATION=disabled skips ADOT's aws_* instrumentors (Strands' spans stay).
# A fourth copy is not tracing at all: Strands' default callback handler prints every reply to stdout,
# which lands in the same log group, so the agent passes callback_handler=None (app/agent.py).
ENV OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_unredacted_attributes= \
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false \
    AWS_GENAI_INSTRUMENTATION=disabled
# Run under the AWS Distro for OpenTelemetry. Without this wrapper the agent emits no spans at all:
# AgentCore's service metrics still arrive, but nothing from inside the turn does.
CMD ["opentelemetry-instrument", "python", "-m", "app.runtime"]
