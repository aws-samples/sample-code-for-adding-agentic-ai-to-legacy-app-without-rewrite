// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import * as cdk from 'aws-cdk-lib';
import { Template, Match } from 'aws-cdk-lib/assertions';
import { AuthStack } from '../lib/auth-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

describe('AuthStack', () => {
  const app = new cdk.App();
  const stack = new AuthStack(app, 'orderdesk-auth', common);
  const template = Template.fromStack(stack);

  test('creates a user pool with self sign-up disabled', () => {
    template.hasResourceProperties('AWS::Cognito::UserPool', {
      AdminCreateUserConfig: { AllowAdminCreateUserOnly: true },
    });
  });

  test('enforces a strong password policy (>=12, all classes)', () => {
    template.hasResourceProperties('AWS::Cognito::UserPool', {
      Policies: {
        PasswordPolicy: {
          MinimumLength: 12,
          RequireLowercase: true,
          RequireUppercase: true,
          RequireNumbers: true,
          RequireSymbols: true,
        },
      },
    });
  });

  test('SPA app client has NO client secret and uses authorization-code (PKCE) only', () => {
    const clients = template.findResources('AWS::Cognito::UserPoolClient');
    const client = Object.values(clients)[0];
    const props = client.Properties as {
      GenerateSecret?: boolean;
      AllowedOAuthFlows?: string[];
    };
    // No secret => PKCE public client.
    expect(props.GenerateSecret === undefined || props.GenerateSecret === false).toBe(true);
    expect(props.AllowedOAuthFlows).toEqual(['code']);
  });

  test('app client does not enable implicit grant', () => {
    const clients = template.findResources('AWS::Cognito::UserPoolClient');
    const props = Object.values(clients)[0].Properties as { AllowedOAuthFlows?: string[] };
    expect(props.AllowedOAuthFlows).not.toContain('implicit');
  });

  test('defines refund and standard groups', () => {
    template.resourceCountIs('AWS::Cognito::UserPoolGroup', 2);
    template.hasResourceProperties('AWS::Cognito::UserPoolGroup', { GroupName: 'refund' });
    template.hasResourceProperties('AWS::Cognito::UserPoolGroup', { GroupName: 'standard' });
  });

  test('defines the orders resource server with a refund scope', () => {
    template.hasResourceProperties('AWS::Cognito::UserPoolResourceServer', {
      Identifier: 'orders',
      Scopes: Match.arrayWith([Match.objectLike({ ScopeName: 'refund' })]),
    });
  });

  test('provisions one domain, on managed login rather than the classic hosted UI', () => {
    template.resourceCountIs('AWS::Cognito::UserPoolDomain', 1);
    template.hasResourceProperties('AWS::Cognito::UserPoolDomain', { ManagedLoginVersion: 2 });
  });

  test("gives the app client one light managed login style in the classic console's look", () => {
    template.resourceCountIs('AWS::Cognito::ManagedLoginBranding', 1);
    const slot = (category: string) =>
      Match.objectLike({ Category: category, ColorMode: 'LIGHT', Extension: 'SVG' });
    template.hasResourceProperties('AWS::Cognito::ManagedLoginBranding', {
      ClientId: Match.anyValue(),
      UseCognitoProvidedValues: false,
      Settings: Match.objectLike({
        categories: Match.objectLike({
          global: Match.objectLike({
            colorSchemeMode: 'LIGHT',
            pageHeader: { enabled: true },
            pageFooter: { enabled: true },
          }),
        }),
      }),
      Assets: [
        slot('PAGE_HEADER_LOGO'),
        slot('PAGE_HEADER_BACKGROUND'),
        slot('FORM_LOGO'),
        slot('PAGE_FOOTER_LOGO'),
        slot('PAGE_FOOTER_BACKGROUND'),
        slot('PAGE_BACKGROUND'),
      ],
    });
  });
  test('packages the user seeder without its tests or a test run’s caches', () => {
    // A cache in the package changes the asset hash, and the next deploy re-uploads unchanged code.
    const outdir = fs.mkdtempSync(path.join(os.tmpdir(), 'auth-assets-'));
    const assetApp = new cdk.App({ outdir, context: { 'aws:cdk:enable-asset-metadata': true } });
    const functions = Template.fromStack(
      new AuthStack(assetApp, 'orderdesk-auth', common),
    ).findResources('AWS::Lambda::Function');
    const seeder = Object.values(functions).find((r) =>
      String((r.Properties as { Description?: string }).Description).startsWith('Seeds OrderDesk'),
    );
    const staged = path.join(outdir, String(seeder?.Metadata?.['aws:asset:path']));
    // the temp dir this test made
    expect(fs.readdirSync(staged)).toEqual(['index.py']);
    fs.rmSync(outdir, { recursive: true, force: true });
  });
  test('keeps every login asset within the limits Cognito enforces', () => {
    // Logos must be 1:1 to 4:1 (width:height); backgrounds carry no size, so they paint 1:1.
    const dir = path.join(__dirname, '..', 'lib', 'login-branding');
    const size = (file: string) => {
      // the stack's own assets
      const root = fs.readFileSync(path.join(dir, file), 'utf8').match(/<svg[^>]*>/)?.[0] ?? '';
      return {
        width: Number(root.match(/\swidth="([\d.]+)"/)?.[1]),
        height: Number(root.match(/\sheight="([\d.]+)"/)?.[1]),
      };
    };
    for (const logo of ['spacer.svg', 'form-logo.svg']) {
      const { width, height } = size(logo);
      expect(width / height).toBeGreaterThanOrEqual(1);
      expect(width / height).toBeLessThanOrEqual(4);
    }
    for (const background of [
      'header-background.svg',
      'footer-background.svg',
      'page-background.svg',
    ]) {
      expect(size(background)).toEqual({ width: NaN, height: NaN });
    }
  });

  test('exports pool id, client id, hosted-ui domain and issuer', () => {
    template.hasOutput('UserPoolId', { Export: { Name: 'orderdesk-user-pool-id' } });
    template.hasOutput('UserPoolClientId', { Export: { Name: 'orderdesk-user-pool-client-id' } });
    template.hasOutput('HostedUiDomain', { Export: { Name: 'orderdesk-hosted-ui-domain' } });
    template.hasOutput('Issuer', { Export: { Name: 'orderdesk-issuer' } });
  });

  // --- demo user seeding ---

  test('generates two demo-user secrets in Secrets Manager (no hardcoded passwords)', () => {
    const secrets = template.findResources('AWS::SecretsManager::Secret');
    const demoUserSecrets = Object.values(secrets).filter((s) =>
      ((s.Properties as { Name?: string }).Name ?? '').includes('demo-users'),
    );
    expect(demoUserSecrets).toHaveLength(2);
    // Each must generate the password (GenerateSecretString), not carry a literal one.
    for (const s of demoUserSecrets) {
      expect(
        (s.Properties as { GenerateSecretString?: unknown }).GenerateSecretString,
      ).toBeDefined();
      expect((s.Properties as { SecretString?: unknown }).SecretString).toBeUndefined();
    }
  });

  test('provisions the user-seeder Lambda (python3.14)', () => {
    template.hasResourceProperties('AWS::Lambda::Function', {
      Handler: 'index.on_event',
      Runtime: 'python3.14',
    });
  });

  test('creates the user-seeding custom resource with both managed groups', () => {
    const resources = [
      ...Object.values(template.findResources('AWS::CloudFormation::CustomResource')),
      ...Object.values(template.findResources('Custom::AWS')),
    ];
    const seeder = resources.find(
      (resource) =>
        (resource.Properties as { ManagedGroups?: unknown }).ManagedGroups !== undefined,
    );
    expect((seeder?.Properties as { ManagedGroups?: string[] }).ManagedGroups).toEqual(
      expect.arrayContaining(['refund', 'standard']),
    );
  });

  test('seeder IAM policy scopes cognito admin actions to the pool ARN, never Resource "*"', () => {
    const policies = template.findResources('AWS::IAM::Policy');
    let sawCognitoStatement = false;
    for (const policy of Object.values(policies)) {
      const doc = (policy.Properties as { PolicyDocument?: { Statement?: unknown[] } })
        .PolicyDocument;
      for (const stmtRaw of doc?.Statement ?? []) {
        const stmt = stmtRaw as { Action?: string | string[]; Resource?: unknown };
        const actions = Array.isArray(stmt.Action) ? stmt.Action : [stmt.Action];
        if (actions.some((a) => typeof a === 'string' && a.startsWith('cognito-idp:Admin'))) {
          sawCognitoStatement = true;
          // Resource must be a specific ARN reference, not the "*" wildcard.
          expect(stmt.Resource).not.toBe('*');
          if (Array.isArray(stmt.Resource)) {
            expect(stmt.Resource).not.toContain('*');
          }
        }
      }
    }
    expect(sawCognitoStatement).toBe(true);
  });
});
