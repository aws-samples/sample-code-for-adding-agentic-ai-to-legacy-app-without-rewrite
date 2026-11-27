#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { buildApp } from '../lib/build-app';
import { applyCdkNag } from '../lib/nag';

// The app definition lives in `lib/build-app.ts` so the CLI entrypoint and the unit tests build the
// stacks identically. It deploys the session's starting point; `scripts/steps/finalize.sh` takes it to the
// end state the session builds live.
const app = new cdk.App();
const built = buildApp(app);
// cdk-nag's AWS Solutions rules run on every synth, deploy included: an unsuppressed finding fails it.
applyCdkNag(app, built);
app.synth();
