// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { Template, Match } from 'aws-cdk-lib/assertions';
import { NetworkStack } from '../lib/network-stack';
import { DataStack } from '../lib/data-stack';
import { AuthStack } from '../lib/auth-stack';
import { LegacyAppStack } from '../lib/legacy-app-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

describe('LegacyAppStack', () => {
  const app = new cdk.App();
  const network = new NetworkStack(app, 'orderdesk-network', common);
  const data = new DataStack(app, 'orderdesk-data', { ...common, vpc: network.vpc });
  const auth = new AuthStack(app, 'orderdesk-auth', common);
  const legacyApp = new LegacyAppStack(app, 'orderdesk-legacy-app', {
    ...common,
    vpc: network.vpc,
    database: data,
    auth,
  });
  const template = Template.fromStack(legacyApp);

  test('runs a Fargate service without dropping the healthy task during deployment', () => {
    template.hasResourceProperties('AWS::ECS::Service', {
      LaunchType: 'FARGATE',
      DeploymentConfiguration: Match.objectLike({ MinimumHealthyPercent: 100 }),
    });
  });

  test('task injects DB credentials from Secrets Manager (no literal password)', () => {
    const taskDefs = template.findResources('AWS::ECS::TaskDefinition');
    const container = Object.values(taskDefs)[0].Properties as {
      ContainerDefinitions: { Secrets?: { Name: string }[]; Environment?: { Name: string }[] }[];
    };
    const secretNames = (container.ContainerDefinitions[0].Secrets ?? []).map(
      (secret) => secret.Name,
    );
    expect(secretNames).toEqual(
      expect.arrayContaining(['DB_HOST', 'DB_PORT', 'DB_USER', 'DB_PASSWORD']),
    );
    const envNames = (container.ContainerDefinitions[0].Environment ?? []).map(
      (entry) => entry.Name,
    );
    expect(envNames).not.toContain('DB_PASSWORD');
  });

  test('runs migrate and seed before serving without a Server header', () => {
    const taskDefs = template.findResources('AWS::ECS::TaskDefinition');
    const container = (
      Object.values(taskDefs)[0].Properties as {
        ContainerDefinitions: { Command?: string[] }[];
      }
    ).ContainerDefinitions[0];
    const command = (container.Command ?? []).join(' ');
    expect(command).toContain('app.bootstrap');
    expect(command).toContain('--no-server-header');
    expect(command).toContain('--no-access-log');
  });

  test('uses an isolated internal ALB through a CloudFront VPC origin', () => {
    template.hasResourceProperties('AWS::ElasticLoadBalancingV2::LoadBalancer', {
      Scheme: 'internal',
      LoadBalancerAttributes: Match.arrayWith([
        { Key: 'routing.http.drop_invalid_header_fields.enabled', Value: 'true' },
      ]),
      Subnets: Match.arrayWith([
        Match.objectLike({ 'Fn::ImportValue': Match.stringLikeRegexp('originSubnet1') }),
        Match.objectLike({ 'Fn::ImportValue': Match.stringLikeRegexp('originSubnet2') }),
      ]),
    });
    template.hasResourceProperties('AWS::CloudFront::VpcOrigin', {
      VpcOriginEndpointConfig: Match.objectLike({
        Arn: Match.anyValue(),
        HTTPPort: 80,
        OriginProtocolPolicy: 'http-only',
      }),
    });
    template.hasResourceProperties('AWS::CloudFront::Distribution', {
      DistributionConfig: Match.objectLike({
        DefaultCacheBehavior: Match.objectLike({
          AllowedMethods: ['GET', 'HEAD', 'OPTIONS', 'PUT', 'PATCH', 'POST', 'DELETE'],
          CachePolicyId: '4135ea2d-6df8-44a3-9df3-4b5a84be39ad',
          OriginRequestPolicyId: 'b689b0a8-53d0-40ab-baf2-68738e2966ac',
          ResponseHeadersPolicyId: '67f7725c-6f97-4210-82d7-5512b31e9d03',
          ViewerProtocolPolicy: 'redirect-to-https',
        }),
        Origins: Match.arrayWith([
          Match.objectLike({ VpcOriginConfig: { VpcOriginId: Match.anyValue() } }),
        ]),
      }),
    });
  });

  test('looks up only the CloudFront origin-facing managed prefix list', () => {
    const lookups = template.findResources('Custom::AWS');
    const payloads = Object.values(lookups).map((resource) =>
      String((resource.Properties as { Create?: string }).Create),
    );
    const lookup = payloads.find((payload) => payload.includes('describeManagedPrefixLists'));
    expect(lookup).toContain('com.amazonaws.global.cloudfront.origin-facing');
  });

  test('creates the VPC origin only after service, listener, ingress, and BPA exclusions', () => {
    const resources = template.toJSON().Resources as Record<
      string,
      { Type: string; Properties?: Record<string, unknown>; DependsOn?: string[] }
    >;
    const ingressId = Object.entries(resources).find(
      ([, resource]) =>
        resource.Type === 'AWS::EC2::SecurityGroupIngress' &&
        resource.Properties?.Description === 'CloudFront VPC origin to internal ALB',
    )?.[0];
    const listenerId = Object.entries(resources).find(
      ([, resource]) => resource.Type === 'AWS::ElasticLoadBalancingV2::Listener',
    )?.[0];
    const serviceId = Object.entries(resources).find(
      ([, resource]) => resource.Type === 'AWS::ECS::Service',
    )?.[0];
    const exclusionIds = Object.entries(resources)
      .filter(([, resource]) => resource.Type === 'AWS::EC2::VPCBlockPublicAccessExclusion')
      .map(([logicalId]) => logicalId);
    const vpcOrigin = Object.values(resources).find(
      (resource) => resource.Type === 'AWS::CloudFront::VpcOrigin',
    );
    expect(ingressId).toBeDefined();
    expect(listenerId).toBeDefined();
    expect(serviceId).toBeDefined();
    expect(exclusionIds).toHaveLength(2);
    expect(vpcOrigin?.DependsOn).toEqual(
      expect.arrayContaining([ingressId, listenerId, serviceId, ...exclusionIds]),
    );
  });

  test('adds no legacy API Gateway or public load balancer and scopes BPA exclusions to origins', () => {
    template.resourceCountIs('AWS::ApiGatewayV2::Api', 0);
    template.resourceCountIs('AWS::ApiGatewayV2::VpcLink', 0);
    template.resourceCountIs('AWS::ApiGatewayV2::Route', 0);
    template.resourceCountIs('AWS::CloudFront::Distribution', 1);
    template.resourceCountIs('AWS::CloudFront::VpcOrigin', 1);
    template.resourceCountIs('AWS::EC2::VPCBlockPublicAccessExclusion', 2);
    const exclusions = Object.values(
      template.findResources('AWS::EC2::VPCBlockPublicAccessExclusion'),
    );
    for (const exclusion of exclusions) {
      expect(exclusion.Properties).toMatchObject({
        InternetGatewayExclusionMode: 'allow-bidirectional',
        SubnetId: { 'Fn::ImportValue': expect.stringMatching(/originSubnet[12]/) },
        Tags: expect.arrayContaining([
          { Key: 'Purpose', Value: 'orderdesk-cloudfront-vpc-origin' },
        ]),
      });
      expect(exclusion.Properties?.VpcId).toBeUndefined();
    }
    expect(template.toJSON().Resources.Cdn9963B1AD).toMatchObject({
      Type: 'AWS::CloudFront::Distribution',
    });
  });

  test('security groups permit only CloudFront, load-balancer, and database paths', () => {
    const groups = template.findResources('AWS::EC2::SecurityGroup');
    for (const group of Object.values(groups)) {
      const properties = group.Properties as {
        SecurityGroupIngress?: { CidrIp?: string }[];
        SecurityGroupEgress?: { IpProtocol?: string }[];
      };
      for (const ingress of properties.SecurityGroupIngress ?? []) {
        expect(ingress.CidrIp).not.toBe('0.0.0.0/0');
      }
      for (const egress of properties.SecurityGroupEgress ?? []) {
        expect(egress.IpProtocol).not.toBe('-1');
      }
    }

    template.hasResourceProperties('AWS::EC2::SecurityGroupIngress', {
      Description: 'CloudFront VPC origin to internal ALB',
      IpProtocol: 'tcp',
      FromPort: 80,
      ToPort: 80,
      SourcePrefixListId: Match.anyValue(),
    });
    template.hasResourceProperties('AWS::EC2::SecurityGroupIngress', {
      Description: 'Load balancer to target',
      IpProtocol: 'tcp',
      FromPort: 8080,
      ToPort: 8080,
      SourceSecurityGroupId: Match.anyValue(),
    });
    template.hasResourceProperties('AWS::EC2::SecurityGroupEgress', {
      Description: 'Load balancer to target',
      IpProtocol: 'tcp',
      FromPort: 8080,
      ToPort: 8080,
      DestinationSecurityGroupId: Match.anyValue(),
    });
    template.hasResourceProperties('AWS::EC2::SecurityGroupEgress', {
      Description: 'OrderDesk legacy application task to Aurora PostgreSQL',
      IpProtocol: 'tcp',
      FromPort: 5432,
      ToPort: 5432,
      DestinationSecurityGroupId: Match.anyValue(),
    });
  });

  test('task runs privately with restricted outbound traffic', () => {
    template.hasResourceProperties('AWS::ECS::Service', {
      NetworkConfiguration: Match.objectLike({
        AwsvpcConfiguration: Match.objectLike({ AssignPublicIp: 'DISABLED' }),
      }),
    });
    template.hasResourceProperties('AWS::EC2::SecurityGroup', {
      GroupDescription: 'OrderDesk legacy application task - TLS egress and database only',
      SecurityGroupEgress: [
        {
          CidrIp: '0.0.0.0/0',
          Description: 'HTTPS egress',
          FromPort: 443,
          IpProtocol: 'tcp',
          ToPort: 443,
        },
      ],
    });
  });

  test('task and image target ARM64', () => {
    template.hasResourceProperties('AWS::ECS::TaskDefinition', {
      RuntimePlatform: Match.objectLike({ CpuArchitecture: 'ARM64' }),
    });
  });

  test('exports the CloudFront application and OpenAPI URLs', () => {
    template.hasOutput('LegacyApplicationUrl', {
      Export: { Name: 'orderdesk-legacy-application-url' },
    });
    template.hasOutput('LegacyApplicationOpenApiUrl', {
      Export: { Name: 'orderdesk-legacy-application-openapi-url' },
    });
  });
});
