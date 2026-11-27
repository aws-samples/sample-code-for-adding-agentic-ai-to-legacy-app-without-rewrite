# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Agent configuration from environment (set by the AgentCore Runtime deploy)."""

import os
from dataclasses import dataclass

# Current default: Claude Sonnet 4.6 through the US cross-Region inference profile. MODEL_ID can
# select another model after its current regional support and behavior have been verified.
DEFAULT_MODEL_ID = "us.anthropic.claude-sonnet-4-6"


@dataclass
class AgentConfig:
    agentcore_gateway_mcp_url: str | None
    model_id: str
    region: str
    memory_id: str | None

    @classmethod
    def from_env(cls) -> "AgentConfig":
        return cls(
            agentcore_gateway_mcp_url=os.environ.get("AGENTCORE_GATEWAY_MCP_URL"),
            model_id=os.environ.get("MODEL_ID", DEFAULT_MODEL_ID),
            region=os.environ.get("AWS_REGION", "us-west-2"),
            memory_id=os.environ.get("MEMORY_ID"),
        )
