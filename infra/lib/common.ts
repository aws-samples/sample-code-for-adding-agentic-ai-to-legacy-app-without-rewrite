// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';

/**
 * Base props shared by every OrderDesk stack. Individual stacks extend this
 * with the cross-stack resource references they consume.
 */
export interface OrderDeskStackProps extends cdk.StackProps {
  /** Logical application name used to prefix resource names and exports. */
  readonly appName: string;
}
