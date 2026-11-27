// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { NetworkStack } from '../lib/network-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

describe('NetworkStack', () => {
  const app = new cdk.App();
  const stack = new NetworkStack(app, 'orderdesk-network', common);
  const template = Template.fromStack(stack);

  test('creates a VPC across 2 AZs with a single NAT gateway', () => {
    template.resourceCountIs('AWS::EC2::VPC', 1);
    template.resourceCountIs('AWS::EC2::NatGateway', 1);
  });

  test('provisions four subnet tiers across two AZs (8 subnets)', () => {
    template.resourceCountIs('AWS::EC2::Subnet', 8);
  });

  test('private-egress tier has NAT default routes (outbound works)', () => {
    const routes = template.findResources('AWS::EC2::Route');
    const natRoutes = Object.values(routes).filter(
      (r) => (r.Properties as { NatGatewayId?: unknown }).NatGatewayId,
    );
    expect(natRoutes.length).toBeGreaterThanOrEqual(1);
  });

  test.each(['isolated', 'origin'])('%s subnets have NO default route to IGW/NAT', (subnetName) => {
    const subnets = template.findResources('AWS::EC2::Subnet');
    const assocs = template.findResources('AWS::EC2::SubnetRouteTableAssociation');
    const routes = template.findResources('AWS::EC2::Route');

    const subnetIds = Object.entries(subnets)
      .filter(([, resource]) => {
        const tags =
          (resource.Properties as { Tags?: { Key: string; Value: string }[] }).Tags ?? [];
        return tags.some((tag) => tag.Key === 'aws-cdk:subnet-name' && tag.Value === subnetName);
      })
      .map(([logicalId]) => logicalId);
    expect(subnetIds).toHaveLength(2);

    const routeTableIds = Object.values(assocs)
      .filter((association) => {
        const subnetRef = (association.Properties as { SubnetId?: { Ref?: string } }).SubnetId?.Ref;
        return subnetRef !== undefined && subnetIds.includes(subnetRef);
      })
      .map(
        (association) =>
          (association.Properties as { RouteTableId?: { Ref?: string } }).RouteTableId?.Ref,
      );
    expect(routeTableIds).toHaveLength(2);

    const defaultRoutes = Object.values(routes).filter((route) => {
      const properties = route.Properties as {
        RouteTableId?: { Ref?: string };
        DestinationCidrBlock?: string;
      };
      return (
        properties.DestinationCidrBlock === '0.0.0.0/0' &&
        properties.RouteTableId?.Ref !== undefined &&
        routeTableIds.includes(properties.RouteTableId.Ref)
      );
    });
    expect(defaultRoutes).toHaveLength(0);
  });

  test('exports the VPC id under the expected export name', () => {
    template.hasOutput('VpcId', { Export: { Name: 'orderdesk-vpc-id' } });
  });
});
