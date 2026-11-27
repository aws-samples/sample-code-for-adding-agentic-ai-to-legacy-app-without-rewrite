// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as rds from 'aws-cdk-lib/aws-rds';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { Construct } from 'constructs';
import { OrderDeskStackProps } from './common';

export interface DataStackProps extends OrderDeskStackProps {
  /** VPC from NetworkStack; the cluster lives in its isolated subnets. */
  readonly vpc: ec2.IVpc;
}

/**
 * DataStack — Aurora Serverless v2 PostgreSQL for OrderDesk.
 *
 * Security posture:
 *  - placed in PRIVATE_ISOLATED subnets (no internet route),
 *  - not publicly accessible,
 *  - storage encrypted at rest and PostgreSQL TLS required in transit,
 *  - admin credentials generated into Secrets Manager (never hardcoded).
 *
 * Demo teardown: removalPolicy DESTROY + no deletion protection so `cdk destroy`
 * removes the billable cluster. This is a deliberate demo choice, NOT a production default.
 */
export class DataStack extends cdk.Stack {
  public readonly cluster: rds.DatabaseCluster;
  public readonly secret: secretsmanager.ISecret;
  public readonly securityGroup: ec2.SecurityGroup;
  public readonly databaseName = 'orderdesk';

  constructor(scope: Construct, id: string, props: DataStackProps) {
    super(scope, id, props);
    cdk.Tags.of(this).add('stack', 'data');

    // DB security group: no ingress here. The legacy application task SG is granted ingress by the legacy application
    // stack (least-privilege — only the app may reach the DB). No egress needed by the DB itself.
    this.securityGroup = new ec2.SecurityGroup(this, 'DbSecurityGroup', {
      vpc: props.vpc,
      description: 'OrderDesk Aurora PostgreSQL - ingress added per-consumer',
      allowAllOutbound: false,
    });

    const engine = rds.DatabaseClusterEngine.auroraPostgres({
      // 16.8 is offered for standard Aurora PostgreSQL in us-west-2 (plain 16.6 is only
      // available as "16.6-limitless"); verified via `aws rds describe-db-engine-versions`.
      version: rds.AuroraPostgresEngineVersion.VER_16_8,
    });
    const parameterGroup = new rds.ParameterGroup(this, 'AuroraParameters', {
      engine,
      description: 'OrderDesk Aurora PostgreSQL - TLS required',
      parameters: { 'rds.force_ssl': '1' },
    });

    this.cluster = new rds.DatabaseCluster(this, 'Aurora', {
      engine,
      parameterGroup,
      vpc: props.vpc,
      vpcSubnets: { subnetGroupName: 'isolated' },
      securityGroups: [this.securityGroup],
      writer: rds.ClusterInstance.serverlessV2('Writer', {
        autoMinorVersionUpgrade: true,
      }),
      serverlessV2MinCapacity: 0.5,
      serverlessV2MaxCapacity: 2,
      defaultDatabaseName: this.databaseName,
      storageEncrypted: true,
      credentials: rds.Credentials.fromGeneratedSecret('orderdesk_admin', {
        secretName: `${props.appName}/db/credentials`,
      }),
      backup: { retention: cdk.Duration.days(1) },
      // Demo-only: allow `cdk destroy` to remove the cluster. Not a production setting.
      deletionProtection: false,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    // fromGeneratedSecret always attaches a secret; assert for the type system.
    if (!this.cluster.secret) {
      throw new Error('Expected Aurora cluster to have a generated credentials secret');
    }
    this.secret = this.cluster.secret;

    new cdk.CfnOutput(this, 'DbSecretArn', {
      value: this.secret.secretArn,
      description: 'Secrets Manager ARN for the OrderDesk DB admin credentials',
      exportName: `${props.appName}-db-secret-arn`,
    });
    new cdk.CfnOutput(this, 'DbClusterEndpoint', {
      value: this.cluster.clusterEndpoint.hostname,
      description: 'Aurora cluster writer endpoint (private)',
      exportName: `${props.appName}-db-endpoint`,
    });
  }
}
