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
import { LegacyAppStack } from './legacy-app-stack';
import {
  buildSiteConfig,
  createPrivateSiteBucket,
  registerCognitoCallback,
} from './frontend-common';

export interface LegacyFrontendStackProps extends OrderDeskStackProps {
  readonly auth: AuthStack;
  readonly legacyApp: LegacyAppStack;
}

/**
 * LegacyFrontendStack — hosts the intentionally clunky **"before" console** on its own private S3
 * bucket behind its own CloudFront distribution (OAC). Deployed at the distribution **root** `/`
 * (there is no `/legacy` path any more — it's a separate site entirely).
 *
 * Independent of the assist (separate stack/bucket/distribution) so the legacy and modern tracks
 * have isolated blast radius, as in a real modernization.
 *
 * The legacy console calls its own CloudFront distribution's same-origin `/api/*` behavior. A small
 * viewer-request function removes `/api`, then CloudFront forwards the request through the legacy
 * application's CloudFront VPC origin to its internal ALB. The console sends the signed-in user's
 * access token, and the untouched application validates it and applies group authorization. Its
 * config has no agent URL; it never uses the agent.
 */
export class LegacyFrontendStack extends cdk.Stack {
  public readonly siteUrl: string;
  /** The public `config.json` map injected for the console (no secrets; no `invokeApiUrl`). */
  public readonly siteConfig: Record<string, string>;

  constructor(scope: Construct, id: string, props: LegacyFrontendStackProps) {
    super(scope, id, props);
    cdk.Tags.of(this).add('stack', 'legacy-frontend');

    const bucket = createPrivateSiteBucket(this, 'SiteBucket');
    const s3Origin = origins.S3BucketOrigin.withOriginAccessControl(bucket);
    const behaviorBase: cloudfront.BehaviorOptions = {
      origin: s3Origin,
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD_OPTIONS,
      responseHeadersPolicy: cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
    };

    // Keep the old console same-origin and the FastAPI application untouched. CloudFront strips the
    // UI-only prefix before forwarding the request to the legacy application's HTTPS distribution.
    const stripApiPrefix = new cloudfront.Function(this, 'StripApiPrefix', {
      comment: 'Strip /api before forwarding to the OrderDesk legacy application',
      code: cloudfront.FunctionCode.fromInline(`
function handler(event) {
  var request = event.request;
  request.uri = request.uri.replace(/^\\/api/, '');
  if (request.uri === '') { request.uri = '/'; }
  return request;
}
`),
    });
    const legacyApiOrigin = new origins.HttpOrigin(props.legacyApp.cloudFrontDomainName, {
      protocolPolicy: cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
    });

    const distribution = new cloudfront.Distribution(this, 'Cdn', {
      comment: 'AnyCompany OrderDesk legacy console',
      defaultRootObject: 'index.html',
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      defaultBehavior: { ...behaviorBase, cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED },
      additionalBehaviors: {
        '/config.json': { ...behaviorBase, cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED },
        '/api/*': {
          origin: legacyApiOrigin,
          viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
          allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
          cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
          originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
          responseHeadersPolicy: cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
          functionAssociations: [
            {
              function: stripApiPrefix,
              eventType: cloudfront.FunctionEventType.VIEWER_REQUEST,
            },
          ],
        },
      },
    });

    this.siteUrl = `https://${distribution.distributionDomainName}`;

    // Public runtime configuration: identity-provider values and the same-origin API prefix. The
    // console never uses the agent, so it has no invokeApiUrl.
    this.siteConfig = buildSiteConfig(this.region, props.auth, {
      legacyApplicationUrl: '/api',
    });

    new s3deploy.BucketDeployment(this, 'DeployConsole', {
      sources: [
        // The Vite build of the React console (`npm run build`, which `npm run deploy` runs first).
        s3deploy.Source.asset(
          path.join(__dirname, '..', '..', 'frontends', 'legacy-console', 'dist'),
        ),
        s3deploy.Source.jsonData('config.json', this.siteConfig),
      ],
      destinationBucket: bucket,
      distribution,
      distributionPaths: ['/*'],
    });

    // Register this distribution's root as a Cognito callback + logout URL for the console's PKCE flow.
    registerCognitoCallback(this, 'CognitoCallback', props.auth, [`${this.siteUrl}/`]);

    new cdk.CfnOutput(this, 'LegacyConsoleUrl', {
      value: this.siteUrl,
      description: 'AnyCompany OrderDesk legacy "before" console URL (CloudFront)',
      exportName: `${props.appName}-legacy-console-url`,
    });
    new cdk.CfnOutput(this, 'LegacyBucketName', {
      value: bucket.bucketName,
      description: 'Private origin bucket for the legacy console',
    });
    new cdk.CfnOutput(this, 'LegacyDistributionId', {
      value: distribution.distributionId,
      description: 'Legacy console CloudFront distribution id',
    });
  }
}
