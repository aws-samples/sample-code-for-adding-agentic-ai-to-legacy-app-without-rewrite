#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Put the demo data back where the session starts: no refunds on order 10473, the seed re-applied.
#
#   scripts/session/reset_demo_data.sh          # scripts/session/rearm_livecoding.sh runs it as its last step
#
# It runs the legacy app's own reset (`python -m app.seed reset`, services/legacy-app/app/seed.py) as
# a one-off ECS task: the service's task definition, subnets and security group, with the container's
# command replaced. The database is private, so the reset runs where the app runs. About two minutes,
# most of it the task starting.
set -euo pipefail
source "$(dirname "$0")/_aws_context.sh"
output() { # output <stack> <OutputKey>
  aws cloudformation describe-stacks --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
}
CLUSTER="$(output orderdesk-legacy-app LegacyClusterName)"
SERVICE="$(output orderdesk-legacy-app LegacyServiceName)"
read -r TASK_DEF SUBNETS SG_IDS <<< "$(aws ecs describe-services --cluster "$CLUSTER" --services "$SERVICE" \
  --query 'services[0].[taskDefinition, join(`,`, networkConfiguration.awsvpcConfiguration.subnets), join(`,`, networkConfiguration.awsvpcConfiguration.securityGroups)]' \
  --output text)"
TASK="$(aws ecs run-task --cluster "$CLUSTER" --task-definition "$TASK_DEF" --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG_IDS],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"web","command":["python","-m","app.seed","reset"]}]}' \
  --query 'tasks[0].taskArn' --output text)"
echo "reset task started: ${TASK##*/}"
aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$TASK"
CODE="$(aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK" \
  --query 'tasks[0].containers[0].exitCode' --output text)"
if [ "$CODE" != "0" ]; then
  echo "the reset task exited with $CODE: see its log in the service's log group" >&2
  exit 1
fi
echo "demo data reset: no refunds on order 10473"
