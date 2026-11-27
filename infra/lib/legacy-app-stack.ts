// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ecsPatterns from 'aws-cdk-lib/aws-ecs-patterns';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as elbv2 from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Platform } from 'aws-cdk-lib/aws-ecr-assets';
import {
  AwsCustomResource,
  AwsCustomResourcePolicy,
  PhysicalResourceId,
} from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { OrderDeskStackProps } from './common';
import { DataStack } from './data-stack';
import { AuthStack } from './auth-stack';

export interface LegacyAppStackProps extends OrderDeskStackProps {
  readonly vpc: ec2.IVpc;
  readonly database: DataStack;
  readonly auth: AuthStack;
}

/**
 * LegacyAppStack — the untouched OrderDesk FastAPI service on ECS Fargate, behind an internal ALB
 * that CloudFront reaches privately through a VPC origin. CloudFront supplies the public HTTPS
 * endpoint used by the legacy console proxy and AgentCore Gateway without introducing an API facade.
 *
 * Security posture:
 *  - Tasks run in PRIVATE_WITH_EGRESS subnets and receive no public IP.
 *  - The internal ALB uses a dedicated isolated subnet tier with no internet or NAT route.
 *  - Its listener accepts only the AWS-managed CloudFront origin-facing prefix list; because the ALB
 *    is internal, callers also need a VPC origin associated with this account.
 *  - The application independently validates every business request's Cognito access token and
 *    applies its group authorization. CloudFront adds no second application authorization layer.
 *  - Aurora requires certificate-verified TLS; credentials come from Secrets Manager.
 *
 * Migrations and seed run at container start via `app.bootstrap` (idempotent), so the schema and
 * demo data are present before the service becomes healthy.
 */
export class LegacyAppStack extends cdk.Stack {
  /** Public HTTPS base URL of the legacy application through CloudFront. */
  public readonly serviceUrl: string;
  /** Runtime OpenAPI document URL, ingested by AgentCore Gateway. */
  public readonly openApiUrl: string;
  /** CloudFront domain used as the legacy console's same-origin API proxy target. */
  public readonly cloudFrontDomainName: string;

  constructor(scope: Construct, id: string, props: LegacyAppStackProps) {
    super(scope, id, props);
    cdk.Tags.of(this).add('stack', 'legacy-app');

    const cluster = new ecs.Cluster(this, 'Cluster', {
      vpc: props.vpc,
      containerInsightsV2: ecs.ContainerInsights.ENABLED,
    });

    const issuer = `https://cognito-idp.${this.region}.amazonaws.com/${props.auth.userPool.userPoolId}`;
    const clientId = props.auth.userPoolClient.userPoolClientId;
    const image = ecs.ContainerImage.fromAsset(
      path.join(__dirname, '..', '..', 'services', 'legacy-app'),
      { platform: Platform.LINUX_ARM64 },
    );

    const loadBalancerSg = new ec2.SecurityGroup(this, 'LoadBalancerSecurityGroup', {
      vpc: props.vpc,
      description: 'OrderDesk internal ALB - CloudFront VPC origin to legacy task only',
      allowAllOutbound: false,
    });
    const loadBalancer = new elbv2.ApplicationLoadBalancer(this, 'OriginLoadBalancer', {
      vpc: props.vpc,
      internetFacing: false,
      vpcSubnets: { subnetGroupName: 'origin' },
      securityGroup: loadBalancerSg,
    });
    loadBalancer.setAttribute('routing.http.drop_invalid_header_fields.enabled', 'true');

    const taskSg = new ec2.SecurityGroup(this, 'TaskSecurityGroup', {
      vpc: props.vpc,
      description: 'OrderDesk legacy application task - TLS egress and database only',
      allowAllOutbound: false,
    });
    // The task pulls images and secrets, writes logs, and fetches Cognito JWKS over HTTPS. Those
    // service-managed addresses change, so this demo restricts protocol and port but not destination;
    // production should use VPC endpoints or inspected egress where its threat model requires them.
    taskSg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), 'HTTPS egress');

    const service = new ecsPatterns.ApplicationLoadBalancedFargateService(this, 'Service', {
      cluster,
      loadBalancer,
      securityGroups: [taskSg],
      cpu: 512,
      memoryLimitMiB: 1024,
      desiredCount: 1,
      minHealthyPercent: 100,
      runtimePlatform: {
        cpuArchitecture: ecs.CpuArchitecture.ARM64,
        operatingSystemFamily: ecs.OperatingSystemFamily.LINUX,
      },
      publicLoadBalancer: false,
      openListener: false,
      taskSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      healthCheckGracePeriod: cdk.Duration.seconds(120),
      circuitBreaker: { rollback: true },
      taskImageOptions: {
        image,
        containerPort: 8080,
        command: [
          'sh',
          '-c',
          'python -m app.bootstrap && exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --no-server-header --no-access-log',
        ],
        environment: {
          COGNITO_ISSUER: issuer,
          COGNITO_CLIENT_ID: clientId,
          COGNITO_REGION: this.region,
          DB_NAME: props.database.databaseName,
        },
        secrets: {
          DB_HOST: ecs.Secret.fromSecretsManager(props.database.secret, 'host'),
          DB_PORT: ecs.Secret.fromSecretsManager(props.database.secret, 'port'),
          DB_USER: ecs.Secret.fromSecretsManager(props.database.secret, 'username'),
          DB_PASSWORD: ecs.Secret.fromSecretsManager(props.database.secret, 'password'),
        },
        logDriver: ecs.LogDrivers.awsLogs({
          streamPrefix: 'legacy-app',
          logRetention: logs.RetentionDays.ONE_WEEK,
        }),
      },
    });

    service.targetGroup.configureHealthCheck({
      path: '/healthz',
      healthyHttpCodes: '200',
      interval: cdk.Duration.seconds(30),
      timeout: cdk.Duration.seconds(5),
    });

    // The DB rules are owned here so the dependency remains one-way: legacy application -> data.
    new ec2.CfnSecurityGroupIngress(this, 'AuroraIngressFromLegacyApplication', {
      groupId: props.database.securityGroup.securityGroupId,
      ipProtocol: 'tcp',
      fromPort: 5432,
      toPort: 5432,
      sourceSecurityGroupId: taskSg.securityGroupId,
      description: 'OrderDesk legacy application task to Aurora PostgreSQL',
    });
    new ec2.CfnSecurityGroupEgress(this, 'AuroraEgressFromLegacyApplication', {
      groupId: taskSg.securityGroupId,
      ipProtocol: 'tcp',
      fromPort: 5432,
      toPort: 5432,
      destinationSecurityGroupId: props.database.securityGroup.securityGroupId,
      description: 'OrderDesk legacy application task to Aurora PostgreSQL',
    });

    // A CloudFront VPC origin reaches the internal ALB through service-managed ENIs. Before the VPC
    // origin exists, AWS requires the ALB security group to admit the CloudFront origin-facing
    // managed prefix list. The ALB has no public address or route, so the prefix-list rule alone
    // cannot make it reachable from the internet.
    const cloudFrontPrefixList = new AwsCustomResource(this, 'CloudFrontOriginPrefixList', {
      onUpdate: {
        service: 'EC2',
        action: 'describeManagedPrefixLists',
        parameters: {
          Filters: [
            {
              Name: 'prefix-list-name',
              Values: ['com.amazonaws.global.cloudfront.origin-facing'],
            },
          ],
        },
        physicalResourceId: PhysicalResourceId.of('orderdesk-cloudfront-origin-prefix-list'),
      },
      policy: AwsCustomResourcePolicy.fromStatements([
        new iam.PolicyStatement({
          actions: ['ec2:DescribeManagedPrefixLists'],
          resources: ['*'], // This read-only Describe API has no resource-level ARN.
        }),
      ]),
    });
    const cloudFrontIngress = new ec2.CfnSecurityGroupIngress(this, 'CloudFrontToOriginAlb', {
      groupId: loadBalancerSg.securityGroupId,
      ipProtocol: 'tcp',
      fromPort: 80,
      toPort: 80,
      sourcePrefixListId: cloudFrontPrefixList.getResponseField('PrefixLists.0.PrefixListId'),
      description: 'CloudFront VPC origin to internal ALB',
    });

    // This account's ingress-mode VPC Block Public Access also blocks CloudFront VPC origins. The
    // owner explicitly approved bidirectional exclusions for only the two isolated origin subnets.
    // They add no route and expose no public address; CloudFormation removes them with this stack.
    const originSubnetIds = props.vpc.selectSubnets({ subnetGroupName: 'origin' }).subnetIds;
    if (originSubnetIds.length !== 2) {
      throw new Error(
        `Expected exactly two CloudFront origin subnets, found ${originSubnetIds.length}`,
      );
    }
    const vpcBpaExclusions = originSubnetIds.map(
      (subnetId, index) =>
        new ec2.CfnVPCBlockPublicAccessExclusion(
          this,
          `CloudFrontVpcOriginBpaExclusion${index + 1}`,
          {
            internetGatewayExclusionMode: 'allow-bidirectional',
            subnetId,
            tags: [{ key: 'Purpose', value: 'orderdesk-cloudfront-vpc-origin' }],
          },
        ),
    );

    const vpcOrigin = new cloudfront.VpcOrigin(this, 'LegacyApiVpcOrigin', {
      endpoint: cloudfront.VpcOriginEndpoint.applicationLoadBalancer(service.loadBalancer),
      httpPort: 80,
      protocolPolicy: cloudfront.OriginProtocolPolicy.HTTP_ONLY,
    });
    // The endpoint must be active, listening, reachable, and backed by a healthy service before
    // CloudFront creates the VPC origin and distribution.
    vpcOrigin.node.addDependency(service.service);
    vpcOrigin.node.addDependency(service.listener);
    vpcOrigin.node.addDependency(cloudFrontIngress);
    for (const exclusion of vpcBpaExclusions) vpcOrigin.node.addDependency(exclusion);

    const distribution = new cloudfront.Distribution(this, 'Cdn', {
      comment: 'OrderDesk legacy application HTTPS front',
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      defaultBehavior: {
        origin: origins.VpcOrigin.withVpcOrigin(vpcOrigin, {
          readTimeout: cdk.Duration.seconds(30),
          keepaliveTimeout: cdk.Duration.seconds(5),
        }),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
        responseHeadersPolicy: cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
      },
    });

    this.serviceUrl = `https://${distribution.distributionDomainName}`;
    this.openApiUrl = `${this.serviceUrl}/openapi.json`;
    this.cloudFrontDomainName = distribution.distributionDomainName;

    new cdk.CfnOutput(this, 'LegacyApplicationUrl', {
      value: this.serviceUrl,
      description: 'OrderDesk legacy application HTTPS endpoint through a CloudFront VPC origin',
      exportName: `${props.appName}-legacy-application-url`,
    });
    new cdk.CfnOutput(this, 'LegacyApplicationOpenApiUrl', {
      value: this.openApiUrl,
      description: 'OrderDesk runtime OpenAPI document URL',
      exportName: `${props.appName}-legacy-application-openapi-url`,
    });
    new cdk.CfnOutput(this, 'LegacyClusterName', {
      value: cluster.clusterName,
      description: 'ECS cluster of the legacy application',
    });
    new cdk.CfnOutput(this, 'LegacyServiceName', {
      value: service.service.serviceName,
      description: 'ECS service of the legacy application',
    });
  }
}
