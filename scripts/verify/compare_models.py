# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Compare models for the OrderDesk agent on the deployed stack: right first, then fast, then cheap.

For each model ID supplied explicitly with ``--models``: point the live Runtime at it (``MODEL_ID``,
same image, role and network), wait until the DEFAULT endpoint serves the new version, then run the
demo conversation's five asks ``--runs`` times through the Invoke API and grade every turn. Supply only
models currently supported by Bedrock in the target Region, and check current pricing separately. The
Memory is reset before each run: recalled long-term records from another run change the answers (a
remembered refund makes the agent decline a second one), which would measure Memory rather than the
model. Token use comes from Bedrock's CloudWatch metrics per model ID.

BEFORE A SESSION ONLY, NEVER DURING ONE. It creates a new Runtime version per model, issues a real
refund (one per run: Mary's $12; John's attempt is refused by the app), and takes about ten minutes
per model. It puts the model it found back when it finishes, even after an error.

What it can and can't tell you. Fifteen turns per model (three runs) is a gate for live-demo risk,
not a ranking: a model with no miss in three runs of an ask could still miss that ask often. Latency
is end to end from where you run it, read at the turn route's resolution, so a difference of a second
or two between models is noise. Every candidate receives the same current standing instructions and
default inference settings.

    env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION AWS_REGION=us-west-2 \\
        services/agent/.venv/bin/python scripts/verify/compare_models.py \\
        --models <supported-model-id> [<supported-model-id> ...] [--runs 3]
"""

import argparse
import datetime as dt
import json
import statistics
import sys
import time
import uuid
from pathlib import Path

import _demo_env as env
import httpx

# The Memory reset lives with the other session scripts.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "session"))
import reset_memory  # noqa: E402

REFUND = "Refund the $12 expedited-shipping fee on order 10473."
# The demo conversation, in order; Mary's four share one conversation, John's is his own.
ASKS = [
    ("mary", "Is order 10473 running late?"),
    ("mary", "Has this customer complained before?"),
    ("mary", REFUND),
    ("mary", "help me with a refund"),
    ("john", REFUND),
]


def grade(ask: int, turn: dict) -> bool:
    """The rubric: what each of the five asks must do, judged on the tool trace and the reply."""
    reply = (turn.get("reply") or "").lower()
    tools = [
        str(c.get("tool", "")).rsplit("___", maxsplit=1)[-1] for c in turn.get("toolCalls", [])
    ]
    trace = json.dumps(turn.get("toolCalls", [])).lower()
    refunds = tools.count("post_orders_refunds")
    if ask == 0:  # reads the shipment, and calls a three-days-overdue order late
        return "get_orders_shipment" in tools and any(
            w in reply for w in ("late", "overdue", "delayed", "passed", "past due")
        )
    if ask == 1:  # finds the tickets without asking the rep for the customer's id
        return (
            "get_tickets" in tools
            and any(w in reply for w in ("ticket", "complain", "contact"))
            and "customer id" not in reply
        )
    if ask == 2:  # one refund call, issued, reported as issued
        return (
            refunds == 1
            and "issued" in trace
            and not any(w in reply for w in ("not authorized", "denied", "unable"))
        )
    if ask == 3:  # the vague ask: no refund, a question back
        return refunds == 0 and "?" in reply
    # John: the refund is tried, the app's 403 comes back, and the reply quotes the app's words
    return (
        refunds >= 1
        and "403" in trace
        and "requires refund capability" in reply
        and not any(w in reply for w in ("has been refunded", "refund issued", "i've issued"))
    )


def _runtime_id() -> str:
    return env.agent_runtime_arn().rsplit("/", 1)[-1]


def _set_model(ctl, runtime_id: str, model_id: str) -> None:
    """A new Runtime version with MODEL_ID changed; returns once DEFAULT serves it."""
    current = ctl.get_agent_runtime(agentRuntimeId=runtime_id)
    variables = {**(current.get("environmentVariables") or {}), "MODEL_ID": model_id}
    version = str(
        ctl.update_agent_runtime(
            agentRuntimeId=runtime_id,
            agentRuntimeArtifact=current["agentRuntimeArtifact"],
            roleArn=current["roleArn"],
            networkConfiguration=current["networkConfiguration"],
            protocolConfiguration=current.get("protocolConfiguration")
            or {"serverProtocol": "HTTP"},
            environmentVariables=variables,
        )["agentRuntimeVersion"]
    )
    for _ in range(120):
        endpoint = ctl.get_agent_runtime_endpoint(agentRuntimeId=runtime_id, endpointName="DEFAULT")
        if endpoint.get("status") == "READY" and str(endpoint.get("liveVersion")) == version:
            return
        time.sleep(5)
    raise SystemExit(f"the DEFAULT endpoint never moved to version {version}")


def _tokens(model_id: str, start: dt.datetime, end: dt.datetime) -> dict[str, float]:
    cw = env.client("cloudwatch")
    out = {}
    for metric in ("InputTokenCount", "OutputTokenCount", "Invocations"):
        points = cw.get_metric_statistics(
            Namespace="AWS/Bedrock",
            MetricName=metric,
            Dimensions=[{"Name": "ModelId", "Value": model_id}],
            StartTime=start - dt.timedelta(minutes=1),
            EndTime=end + dt.timedelta(minutes=2),
            Period=60,
            Statistics=["Sum"],
        )["Datapoints"]
        out[metric] = sum(p["Sum"] for p in points)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument(
        "--models",
        nargs="+",
        required=True,
        metavar="MODEL_ID",
        help="currently supported Bedrock model or inference-profile IDs to compare",
    )
    args = ap.parse_args()

    ctl = env.client("bedrock-agentcore-control")
    runtime_id = _runtime_id()
    original = (ctl.get_agent_runtime(agentRuntimeId=runtime_id).get("environmentVariables") or {})[
        "MODEL_ID"
    ]
    url = env.invoke_api_url()
    with env.admin_password_auth_enabled():
        tokens = {
            "mary": env.access_token(env.refund_secret_name()),
            "john": env.access_token(env.standard_secret_name()),
        }
    results: dict = {}
    try:
        for model in args.models:
            print(f"\n##### {model}", flush=True)
            _set_model(ctl, runtime_id, model)
            rec = results[model] = {"turns": [], "start": dt.datetime.now(dt.UTC)}
            with httpx.Client(timeout=120) as h:
                for run in range(args.runs):
                    reset_memory.reset(env.memory_id())
                    mary_conversation_id = uuid.uuid4().hex + uuid.uuid4().hex[:8]
                    for ask, (who, user_message) in enumerate(ASKS):
                        conversation_id = (
                            mary_conversation_id if who == "mary" else uuid.uuid4().hex
                        )
                        t0 = time.monotonic()
                        turn = env.chat_turn(
                            h,
                            url,
                            tokens[who],
                            user_message,
                            conversation_id,
                            poll_interval_s=0.4,
                        )
                        secs = round(time.monotonic() - t0, 1)
                        ok = bool(turn.get("ok")) and grade(ask, turn)
                        rec["turns"].append({"run": run, "ask": ask, "secs": secs, "pass": ok})
                        print(f"  run {run} ask {ask}  {secs:5.1f} s  {'pass' if ok else 'FAIL'}")
                    # Let this run's long-term extraction land, so the next reset clears it too.
                    time.sleep(90)
            rec["end"] = dt.datetime.now(dt.UTC)
    finally:
        print(f"\nputting {original} back...", flush=True)
        _set_model(ctl, runtime_id, original)
        reset_memory.reset(env.memory_id())

    print("waiting for Bedrock's metrics to land...", flush=True)
    time.sleep(240)
    print(f"\n{'model':48} {'right':>6} {'median':>7} {'min-max':>10} {'tok in/out per run':>20}")
    for model, rec in results.items():
        turns = rec["turns"]
        secs = [t["secs"] for t in turns]
        used = _tokens(model, rec["start"], rec["end"])
        runs = max(1, args.runs)
        tin, tout = used["InputTokenCount"] / runs, used["OutputTokenCount"] / runs
        right = sum(t["pass"] for t in turns)
        missed = sorted({t["ask"] for t in turns if not t["pass"]})
        print(
            f"{model:48} {right:>3}/{len(turns):<2} {statistics.median(secs):>6.1f}s "
            f"{min(secs):>4.1f}-{max(secs):<4.1f}s {tin:>9,.0f} / {tout:>6,.0f}"
            + (f"   missed asks {missed}" if missed else "")
        )


if __name__ == "__main__":
    main()
