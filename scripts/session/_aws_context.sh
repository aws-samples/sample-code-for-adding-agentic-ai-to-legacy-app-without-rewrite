# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Deterministic AWS credential and Region context for the live-session shell scripts.
#
# Choose one named profile explicitly, then remove ambient static/session credentials that would
# otherwise outrank it in the AWS provider chain. ORDERDESK_AWS_PROFILE/REGION are the stable knobs;
# an already selected AWS_PROFILE or REGION/AWS_REGION is honoured when those knobs are absent.
ORDERDESK_AWS_PROFILE="${ORDERDESK_AWS_PROFILE:-${AWS_PROFILE:-default}}"
ORDERDESK_AWS_REGION="${ORDERDESK_AWS_REGION:-${REGION:-${AWS_REGION:-us-west-2}}}"

unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN
unset AWS_DEFAULT_PROFILE AWS_DEFAULT_REGION
export AWS_PROFILE="$ORDERDESK_AWS_PROFILE"
export AWS_REGION="$ORDERDESK_AWS_REGION"
export AWS_PAGER=""
