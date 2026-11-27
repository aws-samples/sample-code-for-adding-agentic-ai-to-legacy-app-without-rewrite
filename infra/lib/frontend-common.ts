// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Provider } from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { AuthStack } from './auth-stack';
import { PYTHON_ASSET_EXCLUDE } from './bundling';

/**
 * Shared building blocks for the two independent frontend stacks (assist + legacy console).
 *
 * The frontends are split into **separate stacks** on purpose: in a real modernization you host the
 * modern app and the legacy app independently so a deploy to one can't affect the other (isolated
 * blast radius). Each stack owns its own private S3 bucket, CloudFront distribution (OAC), and its
 * own Cognito callback-URL registration. These helpers keep the two stacks DRY without coupling them.
 */

/** A private origin bucket (no public access; CloudFront reads it via OAC). */
export function createPrivateSiteBucket(scope: Construct, id: string): s3.Bucket {
  return new s3.Bucket(scope, id, {
    blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
    encryption: s3.BucketEncryption.S3_MANAGED,
    enforceSSL: true,
    removalPolicy: cdk.RemovalPolicy.DESTROY, // demo teardown
    autoDeleteObjects: true, // empty the bucket on destroy so the stack deletes cleanly
  });
}

/**
 * Register `urls` as Cognito app-client **callback + logout** URLs via a custom resource.
 *
 * The CloudFront domain isn't known until the frontend stack deploys, and the app client is created
 * earlier in AuthStack with only the localhost dev URL. The handler does a describe → append → full
 * update (preserving every other field), so each frontend stack can register **its own** URL
 * independently and idempotently. (The two frontend stacks share one Cognito app client — see
 * build-app for why — so their callback updates are serialized by a deploy-ordering edge.)
 */
export function registerCognitoCallback(
  scope: Construct,
  idPrefix: string,
  auth: AuthStack,
  urls: string[],
): void {
  const callbackFn = new lambda.Function(scope, `${idPrefix}Fn`, {
    runtime: lambda.Runtime.PYTHON_3_14,
    handler: 'index.on_event',
    code: lambda.Code.fromAsset(
      path.join(__dirname, '..', 'lambdas', 'deployment', 'cognito_callback'),
      { exclude: PYTHON_ASSET_EXCLUDE },
    ),
    timeout: cdk.Duration.minutes(2),
    memorySize: 128,
    logGroup: new logs.LogGroup(scope, `${idPrefix}Logs`, {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    }),
    description: 'Appends this frontend CloudFront URL to the Cognito client callback/logout URLs',
  });
  callbackFn.addToRolePolicy(
    new iam.PolicyStatement({
      actions: ['cognito-idp:DescribeUserPoolClient', 'cognito-idp:UpdateUserPoolClient'],
      resources: [auth.userPool.userPoolArn],
    }),
  );

  const provider = new Provider(scope, `${idPrefix}Provider`, {
    onEventHandler: callbackFn,
    logGroup: new logs.LogGroup(scope, `${idPrefix}ProviderLogs`, {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    }),
  });

  new cdk.CustomResource(scope, idPrefix, {
    serviceToken: provider.serviceToken,
    properties: {
      UserPoolId: auth.userPool.userPoolId,
      ClientId: auth.userPoolClient.userPoolClientId,
      Urls: urls,
    },
  });
}

/** Build the public `config.json` map the SPA fetches at startup (no secrets). */
export function buildSiteConfig(
  region: string,
  auth: AuthStack,
  extra: Record<string, string> = {},
): Record<string, string> {
  return {
    region,
    userPoolId: auth.userPool.userPoolId,
    clientId: auth.userPoolClient.userPoolClientId,
    cognitoDomain: auth.userPoolDomain.baseUrl(),
    ...extra,
  };
}
