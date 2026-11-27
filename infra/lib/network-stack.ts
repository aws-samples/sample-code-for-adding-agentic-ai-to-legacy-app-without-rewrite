// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Construct } from 'constructs';
import { OrderDeskStackProps } from './common';

/**
 * NetworkStack — the single VPC that isolates the legacy application and data tier.
 *
 * Subnet tiers:
 *  - PUBLIC              : NAT gateway only.
 *  - PRIVATE_WITH_EGRESS : ECS Fargate tasks (outbound via NAT).
 *  - PRIVATE_ISOLATED    : dedicated CloudFront VPC-origin tier (service-managed ENIs + internal
 *                          ALB) and a separate Aurora tier; neither has an internet or NAT route.
 *
 * A single NAT gateway keeps demo cost low while still giving private tasks egress.
 */
export class NetworkStack extends cdk.Stack {
  public readonly vpc: ec2.Vpc;

  constructor(scope: Construct, id: string, props: OrderDeskStackProps) {
    super(scope, id, props);
    cdk.Tags.of(this).add('stack', 'network');

    this.vpc = new ec2.Vpc(this, 'Vpc', {
      maxAzs: 2,
      natGateways: 1,
      ipAddresses: ec2.IpAddresses.cidr('10.20.0.0/16'),
      subnetConfiguration: [
        {
          name: 'public',
          subnetType: ec2.SubnetType.PUBLIC,
          cidrMask: 24,
        },
        {
          name: 'private-egress',
          subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS,
          cidrMask: 22,
        },
        {
          name: 'isolated',
          subnetType: ec2.SubnetType.PRIVATE_ISOLATED,
          cidrMask: 24,
        },
        {
          // Dedicated to CloudFront VPC-origin service ENIs and the internal ALB. A /27 satisfies
          // the ALB free-address requirement without sharing database or application-task tiers.
          name: 'origin',
          subnetType: ec2.SubnetType.PRIVATE_ISOLATED,
          cidrMask: 27,
        },
      ],
    });

    new cdk.CfnOutput(this, 'VpcId', {
      value: this.vpc.vpcId,
      description: 'OrderDesk VPC id',
      exportName: `${props.appName}-vpc-id`,
    });
  }
}
