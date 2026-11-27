// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { NetworkStack } from '../lib/network-stack';
import { DataStack } from '../lib/data-stack';
import { AuthStack } from '../lib/auth-stack';
import { LegacyAppStack } from '../lib/legacy-app-stack';
import { LegacyFrontendStack } from '../lib/legacy-frontend-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

function buildLegacy(): { stack: LegacyFrontendStack; template: Template } {
  const app = new cdk.App({ outdir: fs.mkdtempSync(path.join(os.tmpdir(), 'odk-legacy-')) });
  const network = new NetworkStack(app, 'orderdesk-network', common);
  const data = new DataStack(app, 'orderdesk-data', { ...common, vpc: network.vpc });
  const auth = new AuthStack(app, 'orderdesk-auth', common);
  const legacyApp = new LegacyAppStack(app, 'orderdesk-legacy-app', {
    ...common,
    vpc: network.vpc,
    database: data,
    auth,
  });
  const stack = new LegacyFrontendStack(app, 'orderdesk-legacy-frontend', {
    ...common,
    auth,
    legacyApp,
  });
  return { stack, template: Template.fromStack(stack) };
}

describe('LegacyFrontendStack', () => {
  const { stack, template } = buildLegacy();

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

  test('distribution uses Origin Access Control (not legacy OAI)', () => {
    template.resourceCountIs('AWS::CloudFront::OriginAccessControl', 1);
    template.resourceCountIs('AWS::CloudFront::CloudFrontOriginAccessIdentity', 0);
  });

  test('serves static content and proxies /api through the legacy CloudFront endpoint', () => {
    const distributions = template.findResources('AWS::CloudFront::Distribution');
    const config = (
      Object.values(distributions)[0].Properties as {
        DistributionConfig: {
          CacheBehaviors?: {
            PathPattern: string;
            AllowedMethods?: string[];
            CachePolicyId?: string;
            OriginRequestPolicyId?: string;
            FunctionAssociations?: { EventType: string }[];
          }[];
        };
      }
    ).DistributionConfig;
    expect((config.CacheBehaviors ?? []).map((behavior) => behavior.PathPattern).sort()).toEqual([
      '/api/*',
      '/config.json',
    ]);
    const api = (config.CacheBehaviors ?? []).find((behavior) => behavior.PathPattern === '/api/*');
    expect(api).toMatchObject({
      AllowedMethods: ['GET', 'HEAD', 'OPTIONS', 'PUT', 'PATCH', 'POST', 'DELETE'],
      CachePolicyId: '4135ea2d-6df8-44a3-9df3-4b5a84be39ad',
      OriginRequestPolicyId: 'b689b0a8-53d0-40ab-baf2-68738e2966ac',
      FunctionAssociations: [{ EventType: 'viewer-request' }],
    });
    template.resourceCountIs('AWS::CloudFront::Function', 1);
    const fn = Object.values(template.findResources('AWS::CloudFront::Function'))[0].Properties as {
      FunctionCode: string;
    };
    expect(fn.FunctionCode).toContain("replace(/^\\/api/, '')");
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

  test('config.json is caching-disabled and points at the same-origin API proxy', () => {
    const dists = template.findResources('AWS::CloudFront::Distribution');
    const cfg = (
      Object.values(dists)[0].Properties as {
        DistributionConfig: { CacheBehaviors?: { PathPattern: string; CachePolicyId: string }[] };
      }
    ).DistributionConfig;
    const behavior = (cfg.CacheBehaviors ?? []).find((b) => b.PathPattern === '/config.json');
    expect(behavior?.CachePolicyId).toBe('4135ea2d-6df8-44a3-9df3-4b5a84be39ad');
    expect('invokeApiUrl' in stack.siteConfig).toBe(false);
    expect(stack.siteConfig).toHaveProperty('legacyApplicationUrl', '/api');
    expect(stack.siteConfig).toHaveProperty('userPoolId');
    expect(stack.siteConfig).toHaveProperty('clientId');
    expect(stack.siteConfig).toHaveProperty('cognitoDomain');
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

  test('exactly ONE bucket deployment at the root (no legacy/ prefix)', () => {
    template.resourceCountIs('Custom::CDKBucketDeployment', 1);
    const dep = Object.values(template.findResources('Custom::CDKBucketDeployment'))[0]
      .Properties as Record<string, unknown>;
    expect(dep.DestinationBucketKeyPrefix).toBeUndefined();
    expect((dep as { DistributionPaths?: string[] }).DistributionPaths).toContain('/*');
  });

  test('exports the legacy console URL', () => {
    template.hasOutput('LegacyConsoleUrl', { Export: { Name: 'orderdesk-legacy-console-url' } });
  });
});
