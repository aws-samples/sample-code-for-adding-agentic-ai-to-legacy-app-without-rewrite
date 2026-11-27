# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""List the MCP tools a Gateway exposes. Read-only on the Gateway: it calls none of them.

Exists because the question worth asking of any Gateway is *what did pointing it at an OpenAPI document
actually grant?* — and the answer is a list worth reading line by line. In the session, Step 2b's
normalizer prints the same decision before the ingest; this reads what the Gateway then exposes.

Deliberately does **nothing but list**. `verify_gateway_relay.py` also prints the tool list, but on the way
it issues a real refund. Use this one before a session, or whenever you want the list without a side
effect:

    services/agent/.venv/bin/python scripts/verify/list_gateway_tools.py

Run under the agent venv (it has the `mcp` client):

    env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION AWS_REGION=us-west-2 \
        services/agent/.venv/bin/python scripts/verify/list_gateway_tools.py [agentcore_gateway_mcp_url]

The Gateway URL and the credentials resolve from the deploy (see _demo_env.py).
"""

import asyncio
import sys

import _demo_env as env
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

# Operations that are *writes*, flagged in the output. The point of the listing is that a write tool can
# arrive without anyone deciding to grant it, so the ones that can change data are worth marking.
_WRITE_METHODS = ("post_", "patch_", "put_", "delete_")


def _operation(tool_name: str) -> str:
    """The operationId half of `<targetName>___<operationId>`."""
    return tool_name.split("___", 1)[-1]


async def main(url: str) -> int:
    with env.admin_password_auth_enabled():
        token = env.access_token(env.refund_secret_name())

    print(f"[gateway] {url}\n")
    async with (
        create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http,
        # MCP 1.x also yields a session-ID getter; MCP 2.x yields only the two streams.
        streamable_http_client(url, http_client=http) as (read, write, *_),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        tools = (await session.list_tools()).tools

    writes = []
    for tool in sorted(tools, key=lambda t: t.name):
        operation = _operation(tool.name)
        is_write = operation.startswith(_WRITE_METHODS)
        if is_write:
            writes.append(operation)
        print(f"  {'WRITE ' if is_write else '      '} {tool.name}")

    print(f"\n{len(tools)} tool(s), {len(writes)} of them writes: {', '.join(writes) or 'none'}")
    # Not an assertion — this script reports, it does not judge. You decide whether the list is the
    # one you intended, which is exactly the judgement the demo is about.
    return 0


if __name__ == "__main__":
    sys.exit(
        asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else env.agentcore_gateway_mcp_url()))
    )
