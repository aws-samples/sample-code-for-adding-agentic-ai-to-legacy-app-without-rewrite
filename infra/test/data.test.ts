// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { Template, Match } from 'aws-cdk-lib/assertions';
import { NetworkStack } from '../lib/network-stack';
import { DataStack } from '../lib/data-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

describe('DataStack', () => {
  const app = new cdk.App();
  const network = new NetworkStack(app, 'orderdesk-network', common);
  const data = new DataStack(app, 'orderdesk-data', { ...common, vpc: network.vpc });
  const template = Template.fromStack(data);

  test('provisions an Aurora PostgreSQL cluster', () => {
    template.hasResourceProperties('AWS::RDS::DBCluster', {
      Engine: 'aurora-postgresql',
    });
  });

  test('cluster storage is encrypted at rest and requires TLS in transit', () => {
    template.hasResourceProperties('AWS::RDS::DBCluster', {
      StorageEncrypted: true,
      DBClusterParameterGroupName: Match.anyValue(),
    });
    template.hasResourceProperties('AWS::RDS::DBClusterParameterGroup', {
      Parameters: { 'rds.force_ssl': '1' },
    });
  });

  test('database subnet group uses only the dedicated isolated database tier', () => {
    const groups = template.findResources('AWS::RDS::DBSubnetGroup');
    const [group] = Object.values(groups);
    const subnetIds = JSON.stringify(group.Properties?.SubnetIds);
    expect(subnetIds).toMatch(/VpcisolatedSubnet1/i);
    expect(subnetIds).toMatch(/VpcisolatedSubnet2/i);
    expect(subnetIds).not.toMatch(/VpcoriginSubnet/i);
  });

  test('serverless v2 capacity is configured', () => {
    template.hasResourceProperties('AWS::RDS::DBCluster', {
      ServerlessV2ScalingConfiguration: {
        MinCapacity: 0.5,
        MaxCapacity: 2,
      },
    });
  });

  test('DB instance is NOT publicly accessible', () => {
    template.hasResourceProperties('AWS::RDS::DBInstance', {
      PubliclyAccessible: false,
    });
  });

  test('admin credentials are generated into Secrets Manager, not hardcoded', () => {
    template.resourceCountIs('AWS::SecretsManager::Secret', 1);
    // The cluster must reference the secret dynamically, never a literal password.
    template.hasResourceProperties('AWS::RDS::DBCluster', {
      MasterUserPassword: Match.objectLike({ 'Fn::Join': Match.anyValue() }),
    });
  });

  test('a dedicated DB security group exists with no ingress by default', () => {
    const sgs = template.findResources('AWS::EC2::SecurityGroup');
    const dbSg = Object.values(sgs).find((sg) =>
      ((sg.Properties as { GroupDescription?: string }).GroupDescription ?? '').includes('Aurora'),
    );
    expect(dbSg).toBeDefined();
    const ingress = (dbSg?.Properties as { SecurityGroupIngress?: unknown[] }).SecurityGroupIngress;
    expect(ingress === undefined || ingress.length === 0).toBe(true);
  });

  test('exports the secret ARN and cluster endpoint', () => {
    template.hasOutput('DbSecretArn', { Export: { Name: 'orderdesk-db-secret-arn' } });
    template.hasOutput('DbClusterEndpoint', { Export: { Name: 'orderdesk-db-endpoint' } });
  });
});
