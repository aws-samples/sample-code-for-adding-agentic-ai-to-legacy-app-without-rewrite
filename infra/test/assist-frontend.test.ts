// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { Template, Match } from 'aws-cdk-lib/assertions';
import { NetworkStack } from '../lib/network-stack';
import { DataStack } from '../lib/data-stack';
import { AuthStack } from '../lib/auth-stack';
import { LegacyAppStack } from '../lib/legacy-app-stack';
import { AgentCoreStack } from '../lib/agentcore-stack';
import { AssistFrontendStack } from '../lib/assist-frontend-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

function buildAssist(): { stack: AssistFrontendStack; template: Template } {
  const app = new cdk.App({ outdir: fs.mkdtempSync(path.join(os.tmpdir(), 'odk-assist-')) });
  const network = new NetworkStack(app, 'orderdesk-network', common);
  const data = new DataStack(app, 'orderdesk-data', { ...common, vpc: network.vpc });
  const auth = new AuthStack(app, 'orderdesk-auth', common);
  const legacyApp = new LegacyAppStack(app, 'orderdesk-legacy-app', {
    ...common,
    vpc: network.vpc,
    database: data,
    auth,
  });
  const agentcore = new AgentCoreStack(app, 'orderdesk-agentcore', { ...common, auth, legacyApp });
  const stack = new AssistFrontendStack(app, 'orderdesk-assist-frontend', {
    ...common,
    auth,
    agentcore,
  });
  return { stack, template: Template.fromStack(stack) };
}

describe('AssistFrontendStack', () => {
  const { template } = buildAssist();

  test('origin bucket blocks ALL public access (private origin)', () => {
    template.hasResourceProperties('AWS::S3::Bucket', {
      PublicAccessBlockConfiguration: {
        BlockPublicAcls: true,
        BlockPublicPolicy: true,
        IgnorePublicAcls: true,
        RestrictPublicBuckets: true,
      },
    });
  });

  test('bucket policy only allows CloudFront (OAC service principal)', () => {
    template.hasResourceProperties('AWS::S3::BucketPolicy', {
      PolicyDocument: Match.objectLike({
        Statement: Match.arrayWith([
          Match.objectLike({ Principal: { Service: 'cloudfront.amazonaws.com' } }),
        ]),
      }),
    });
  });

  test('distribution uses Origin Access Control (not legacy OAI)', () => {
    template.resourceCountIs('AWS::CloudFront::OriginAccessControl', 1);
    template.resourceCountIs('AWS::CloudFront::CloudFrontOriginAccessIdentity', 0);
  });

  test('distribution redirects to HTTPS with a caching-disabled config.json behavior', () => {
    template.hasResourceProperties('AWS::CloudFront::Distribution', {
      DistributionConfig: Match.objectLike({
        DefaultRootObject: 'index.html',
        DefaultCacheBehavior: Match.objectLike({ ViewerProtocolPolicy: 'redirect-to-https' }),
        CacheBehaviors: Match.arrayWith([Match.objectLike({ PathPattern: '/config.json' })]),
      }),
    });
    const dists = template.findResources('AWS::CloudFront::Distribution');
    const cfg = (
      Object.values(dists)[0].Properties as {
        DistributionConfig: { CacheBehaviors?: { PathPattern: string; CachePolicyId: string }[] };
      }
    ).DistributionConfig;
    const behavior = (cfg.CacheBehaviors ?? []).find((b) => b.PathPattern === '/config.json');
    expect(behavior?.CachePolicyId).toBe('4135ea2d-6df8-44a3-9df3-4b5a84be39ad'); // CachingDisabled
  });

  test('applies managed security headers to every CloudFront behavior', () => {
    const distributions = template.findResources('AWS::CloudFront::Distribution');
    const config = (
      Object.values(distributions)[0].Properties as {
        DistributionConfig: {
          DefaultCacheBehavior: { ResponseHeadersPolicyId?: string };
          CacheBehaviors?: { ResponseHeadersPolicyId?: string }[];
        };
      }
    ).DistributionConfig;
    const securityHeadersPolicyId = '67f7725c-6f97-4210-82d7-5512b31e9d03';
    expect(config.DefaultCacheBehavior.ResponseHeadersPolicyId).toBe(securityHeadersPolicyId);
    for (const behavior of config.CacheBehaviors ?? []) {
      expect(behavior.ResponseHeadersPolicyId).toBe(securityHeadersPolicyId);
    }
  });

  test('has NO /api proxy behavior (the assist never calls the legacy application from the browser)', () => {
    const dists = template.findResources('AWS::CloudFront::Distribution');
    const cfg = (
      Object.values(dists)[0].Properties as {
        DistributionConfig: { CacheBehaviors?: { PathPattern: string }[] };
      }
    ).DistributionConfig;
    const api = (cfg.CacheBehaviors ?? []).find((b) => b.PathPattern === '/api/*');
    expect(api).toBeUndefined();
  });

  test('uses no CloudFront functions (the app has no client-side deep routes or API proxy)', () => {
    template.resourceCountIs('AWS::CloudFront::Function', 0);
  });

  test('registers exactly ONE Cognito callback URL (its own root)', () => {
    const crs = template.findResources('AWS::CloudFormation::CustomResource');
    const cb = Object.values(crs).find(
      (r) => (r.Properties as { Urls?: unknown }).Urls !== undefined,
    );
    expect(cb).toBeDefined();
    const urls = (cb!.Properties as { Urls: unknown[] }).Urls;
    expect(urls).toHaveLength(1);
  });

  test('exactly ONE bucket deployment (no prefix / no exclude juggling)', () => {
    template.resourceCountIs('Custom::CDKBucketDeployment', 1);
    const dep = Object.values(template.findResources('Custom::CDKBucketDeployment'))[0]
      .Properties as Record<string, unknown>;
    expect(dep.DestinationBucketKeyPrefix).toBeUndefined();
    expect((dep as { DistributionPaths?: string[] }).DistributionPaths).toContain('/*');
  });

  test('exports the assist URL', () => {
    template.hasOutput('AssistUrl', { Export: { Name: 'orderdesk-assist-url' } });
  });

  test('config.json carries the Invoke API and browser WebSocket URLs and the Cognito wiring', () => {
    const cfg = buildAssist().stack.siteConfig;
    expect(Object.keys(cfg).sort()).toEqual([
      'answerWebSocketUrl',
      'clientId',
      'cognitoDomain',
      'invokeApiUrl',
      'region',
      'userPoolId',
    ]);
  });
});
