// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import { Construct } from 'constructs';
import { OrderDeskStackProps } from './common';
import { AuthStack } from './auth-stack';
import { AgentCoreStack } from './agentcore-stack';
import {
  buildSiteConfig,
  createPrivateSiteBucket,
  registerCognitoCallback,
} from './frontend-common';

export interface AssistFrontendStackProps extends OrderDeskStackProps {
  readonly auth: AuthStack;
  /** The AgentCore layer: its Invoke API and browser answer WebSocket URLs go into `config.json`. */
  readonly agentcore: AgentCoreStack;
}

/**
 * AssistFrontendStack — hosts the **modern AI assist SPA** (the "after") on its own private S3
 * bucket behind its own CloudFront distribution (OAC). Deployed at the distribution **root** `/`.
 *
 * Independent of the legacy console (separate stack, separate bucket + distribution) so the two
 * modernization tracks can be deployed and rolled back without affecting each other.
 *
 * The assist talks to the **Invoke API** (handler → async worker → Runtime → Gateway → legacy application), never
 * to the legacy application from the browser — so this distribution has **no `/api/*` proxy**. Its
 * `config.json` always carries the Invoke API and answer-socket URLs; whether the agent is *online*
 * is asked of the Invoke API at load, so nothing here changes when the Runtime is built.
 */
export class AssistFrontendStack extends cdk.Stack {
  public readonly siteUrl: string;
  /**
   * The exact key/value map injected as `config.json` (public values only). Exposed so tests can
   * assert what the SPA reads. Values may be unresolved CFN tokens; assert on key presence, not
   * values.
   */
  public readonly siteConfig: Record<string, string>;

  constructor(scope: Construct, id: string, props: AssistFrontendStackProps) {
    super(scope, id, props);
    cdk.Tags.of(this).add('stack', 'assist-frontend');

    const bucket = createPrivateSiteBucket(this, 'SiteBucket');
    const s3Origin = origins.S3BucketOrigin.withOriginAccessControl(bucket);
    const behaviorBase: cloudfront.BehaviorOptions = {
      origin: s3Origin,
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD_OPTIONS,
      responseHeadersPolicy: cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
    };

    const distribution = new cloudfront.Distribution(this, 'Cdn', {
      comment: 'AnyCompany OrderDesk assist SPA',
      defaultRootObject: 'index.html',
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      defaultBehavior: { ...behaviorBase, cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED },
      additionalBehaviors: {
        // config.json changes between deploys — never edge-cache it, so a redeploy is seen at once.
        '/config.json': { ...behaviorBase, cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED },
      },
    });

    this.siteUrl = `https://${distribution.distributionDomainName}`;

    // Runtime config the SPA fetches (public values only).
    this.siteConfig = buildSiteConfig(this.region, props.auth, {
      invokeApiUrl: props.agentcore.invokeApiUrl,
      answerWebSocketUrl: props.agentcore.answerWebSocketUrl,
    });

    new s3deploy.BucketDeployment(this, 'DeploySite', {
      sources: [
        s3deploy.Source.asset(path.join(__dirname, '..', '..', 'frontends', 'assist', 'dist')),
        s3deploy.Source.jsonData('config.json', this.siteConfig),
      ],
      destinationBucket: bucket,
      distribution,
      distributionPaths: ['/*'],
    });

    // Register this distribution's root as a Cognito callback + logout URL for the assist's PKCE flow.
    registerCognitoCallback(this, 'CognitoCallback', props.auth, [`${this.siteUrl}/`]);

    new cdk.CfnOutput(this, 'AssistUrl', {
      value: this.siteUrl,
      description: 'AnyCompany OrderDesk Assist SPA URL (CloudFront)',
      exportName: `${props.appName}-assist-url`,
    });
    new cdk.CfnOutput(this, 'AssistBucketName', {
      value: bucket.bucketName,
      description: 'Private origin bucket for the assist SPA',
    });
    new cdk.CfnOutput(this, 'AssistDistributionId', {
      value: distribution.distributionId,
      description: 'Assist CloudFront distribution id',
    });
  }
}
