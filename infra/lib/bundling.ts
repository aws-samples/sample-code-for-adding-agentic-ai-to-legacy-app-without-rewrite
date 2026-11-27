// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { DockerImage } from 'aws-cdk-lib';
import * as lambda from 'aws-cdk-lib/aws-lambda';

const PYTHON_3_14_BUNDLING_IMAGE =
  'python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f';

/**
 * Never part of a Python Lambda package: a local test run's caches and test files, and docs. Left in,
 * a cache changes the asset hash, and the next deploy re-uploads unchanged code.
 */
export const PYTHON_ASSET_EXCLUDE = ['__pycache__', '.pytest_cache', 'test_*.py', '*.md'];

/**
 * Package a Python Lambda directory, installing its hash-locked `requirements.lock` (e.g. a recent
 * boto3 that includes the bedrock-agentcore-control APIs) into the asset on deploy. Every non-test `*.py` in the
 * directory is copied, because a handler may import sibling modules.
 *
 * Wheels are fetched for the Lambda's platform (x86_64, the CDK default for these functions), not the
 * build machine's: on an Apple-silicon laptop the bundling container is arm64, and a compiled
 * dependency such as `cryptography` installed for arm64 fails to import on an x86_64 Lambda.
 *
 * Under jest (`JEST_WORKER_ID` set) bundling is skipped so unit tests stay fast and hermetic — the
 * synthesized template still contains the Lambda for assertions; the real dependency bundling
 * happens at `cdk deploy` (which uses the container runtime, e.g. Finch via CDK_DOCKER).
 */
export function bundledPythonCode(dir: string): lambda.Code {
  if (process.env.JEST_WORKER_ID) {
    return lambda.Code.fromAsset(dir, { exclude: PYTHON_ASSET_EXCLUDE });
  }
  return lambda.Code.fromAsset(dir, {
    exclude: PYTHON_ASSET_EXCLUDE,
    bundling: {
      // Use the same digest-pinned multi-architecture Python image as the service containers. Pip
      // downloads x86_64 Lambda wheels explicitly below, so the host architecture cannot leak in.
      image: DockerImage.fromRegistry(PYTHON_3_14_BUNDLING_IMAGE),
      command: [
        'bash',
        '-c',
        'pip install --no-cache-dir --require-hashes -r requirements.lock -t /asset-output ' +
          '--platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 ' +
          '--implementation cp --python-version 3.14 ' +
          '--only-binary=:all: && ' +
          'find . -maxdepth 1 -name "*.py" ! -name "test_*" -exec cp -au {} /asset-output \\;',
      ],
    },
  });
}
