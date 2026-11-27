// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'fs';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Provider } from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { OrderDeskStackProps } from './common';
import { PYTHON_ASSET_EXCLUDE } from './bundling';

/**
 * AuthStack — Cognito identity for OrderDesk.
 *
 * Authorization model:
 *   The refund capability is carried by **Cognito group membership** (`cognito:groups`
 *   contains `refund`). This is the real per-user control: Mary Major is in `refund`, John Stiles
 *   is in `standard`. We deliberately do NOT gate refunds on the `orders/refund` OAuth scope, because
 *   Cognito grants custom scopes per app-client (to every user of the client), so a scope cannot
 *   distinguish Mary from John. The `orders` resource server + `orders/refund` scope are still
 *   defined to model the API surface in OAuth terms.
 *
 * SPA client uses authorization-code + PKCE with NO client secret.
 */
export class AuthStack extends cdk.Stack {
  public readonly userPool: cognito.UserPool;
  public readonly userPoolClient: cognito.UserPoolClient;
  public readonly userPoolDomain: cognito.UserPoolDomain;
  public readonly refundGroupName = 'refund';
  public readonly standardGroupName = 'standard';
  /** OAuth scope string that models the refund API operation. */
  public readonly refundScope = 'orders/refund';

  constructor(scope: Construct, id: string, props: OrderDeskStackProps) {
    super(scope, id, props);
    cdk.Tags.of(this).add('stack', 'auth');

    this.userPool = new cognito.UserPool(this, 'UserPool', {
      userPoolName: `${props.appName}-users`,
      selfSignUpEnabled: false, // demo users are seeded by a custom resource
      signInCaseSensitive: false,
      signInAliases: { email: true },
      standardAttributes: {
        email: { required: true, mutable: true },
        fullname: { required: false, mutable: true },
      },
      passwordPolicy: {
        minLength: 12,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: true,
      },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      removalPolicy: cdk.RemovalPolicy.DESTROY, // demo teardown, not a production default
    });

    // Resource server models the refund operation as an OAuth scope (orders/refund).
    this.userPool.addResourceServer('OrdersResourceServer', {
      identifier: 'orders',
      userPoolResourceServerName: 'OrderDesk Orders API',
      scopes: [
        new cognito.ResourceServerScope({
          scopeName: 'refund',
          scopeDescription: 'Issue refunds against orders',
        }),
      ],
    });

    // Capability groups. Membership drives the real refund authorization decision.
    const refundGroup = new cognito.CfnUserPoolGroup(this, 'RefundGroup', {
      userPoolId: this.userPool.userPoolId,
      groupName: this.refundGroupName,
      description: 'Support reps permitted to issue refunds',
      precedence: 1,
    });
    const standardGroup = new cognito.CfnUserPoolGroup(this, 'StandardGroup', {
      userPoolId: this.userPool.userPoolId,
      groupName: this.standardGroupName,
      description: 'Support reps without refund capability',
      precedence: 10,
    });

    // SPA callback/logout URLs. Local dev by default; each deployed CloudFront URL is appended
    // by a custom resource in the assist and legacy frontend stacks, since those URLs are not
    // known until then. Both frontends share this one PKCE app client.
    const ctxUrls = this.node.tryGetContext('spaUrls') as string | undefined;
    const callbackUrls = (ctxUrls ? ctxUrls.split(',') : ['http://localhost:5173/']).map((u) =>
      u.trim(),
    );

    this.userPoolClient = this.userPool.addClient('SpaClient', {
      userPoolClientName: `${props.appName}-spa`,
      generateSecret: false, // PKCE public client — no secret in the SPA
      authFlows: { userSrp: false, userPassword: false },
      oAuth: {
        flows: { authorizationCodeGrant: true, implicitCodeGrant: false },
        scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
        callbackUrls,
        logoutUrls: callbackUrls,
      },
      supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.COGNITO],
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
      accessTokenValidity: cdk.Duration.hours(1),
      idTokenValidity: cdk.Duration.hours(1),
      refreshTokenValidity: cdk.Duration.hours(8),
    });

    this.userPoolDomain = this.userPool.addDomain('HostedUiDomain', {
      cognitoDomain: {
        // Globally-unique within the region; account id keeps it collision-free.
        domainPrefix: `${props.appName}-${this.account}`,
      },
      // Managed login, not the classic hosted UI: the sign-in page both frontends redirect to, styled
      // below. Needs the Essentials feature plan, the default for a new pool.
      managedLoginVersion: cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
    });
    // The one app client's managed login style, so both apps sign in on it: Cognito's default
    // settings restyled as the classic console. An API-made client has none, and gets no page.
    const brandingDir = path.join(__dirname, 'login-branding');
    const svg = { colorMode: 'LIGHT', extension: 'SVG' };
    // this folder's own files
    const b64 = (file: string) => fs.readFileSync(path.join(brandingDir, file)).toString('base64');
    new cognito.CfnManagedLoginBranding(this, 'LoginBranding', {
      userPoolId: this.userPool.userPoolId,
      clientId: this.userPoolClient.userPoolClientId,
      useCognitoProvidedValues: false,
      settings: JSON.parse(fs.readFileSync(path.join(brandingDir, 'settings.json'), 'utf8')),
      assets: [
        { ...svg, category: 'PAGE_HEADER_LOGO', bytes: b64('spacer.svg') },
        { ...svg, category: 'PAGE_HEADER_BACKGROUND', bytes: b64('header-background.svg') },
        { ...svg, category: 'FORM_LOGO', bytes: b64('form-logo.svg') },
        { ...svg, category: 'PAGE_FOOTER_LOGO', bytes: b64('spacer.svg') },
        { ...svg, category: 'PAGE_FOOTER_BACKGROUND', bytes: b64('footer-background.svg') },
        { ...svg, category: 'PAGE_BACKGROUND', bytes: b64('page-background.svg') },
      ],
    });

    // --- Demo user seeding ---
    // Passwords are GENERATED by these Secrets Manager secrets (never hardcoded). The
    // seeder Lambda only reads them and syncs into Cognito. Excludes chars that would break
    // JSON/shell handling while staying within Cognito's allowed symbol set.
    const excludeChars = '"\'\\/@$';
    const makeUserSecret = (key: string, email: string): secretsmanager.Secret =>
      new secretsmanager.Secret(this, `Secret-${key}`, {
        secretName: `${props.appName}/demo-users/${key}`,
        description: `OrderDesk demo user ${email} credentials`,
        generateSecretString: {
          secretStringTemplate: JSON.stringify({ username: email }),
          generateStringKey: 'password',
          passwordLength: 20,
          requireEachIncludedType: true,
          excludeCharacters: excludeChars,
        },
        removalPolicy: cdk.RemovalPolicy.DESTROY, // demo teardown
      });
    const marySecret = makeUserSecret('mary', 'mary_major@example.com');
    const johnSecret = makeUserSecret('john', 'john_stiles@example.com');

    // Dedicated log group (explicit retention, avoids the broad-permission logRetention helper).
    const seederLogGroup = new logs.LogGroup(this, 'UserSeederLogs', {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    const seederFn = new lambda.Function(this, 'UserSeederFn', {
      runtime: lambda.Runtime.PYTHON_3_14,
      handler: 'index.on_event',
      code: lambda.Code.fromAsset(
        path.join(__dirname, '..', 'lambdas', 'deployment', 'user_seeder'),
        { exclude: PYTHON_ASSET_EXCLUDE },
      ),
      timeout: cdk.Duration.minutes(2),
      memorySize: 256,
      logGroup: seederLogGroup,
      description: 'Seeds OrderDesk demo Cognito users from Secrets Manager (create/update/delete)',
    });

    // Least-privilege: only the admin actions this handler needs, scoped to THIS user pool.
    seederFn.addToRolePolicy(
      new iam.PolicyStatement({
        actions: [
          'cognito-idp:AdminCreateUser',
          'cognito-idp:AdminSetUserPassword',
          'cognito-idp:AdminAddUserToGroup',
          'cognito-idp:AdminListGroupsForUser',
          'cognito-idp:AdminRemoveUserFromGroup',
          'cognito-idp:AdminDeleteUser',
        ],
        resources: [this.userPool.userPoolArn],
      }),
    );
    // Read only the two demo-user secrets (scoped by grantRead to each secret ARN).
    marySecret.grantRead(seederFn);
    johnSecret.grantRead(seederFn);

    const seederProvider = new Provider(this, 'UserSeederProvider', {
      onEventHandler: seederFn,
      logGroup: new logs.LogGroup(this, 'UserSeederProviderLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
    });

    const seeder = new cdk.CustomResource(this, 'UserSeeder', {
      serviceToken: seederProvider.serviceToken,
      properties: {
        UserPoolId: this.userPool.userPoolId,
        ManagedGroups: [this.refundGroupName, this.standardGroupName],
        Users: [
          {
            Username: 'mary_major@example.com',
            Group: this.refundGroupName,
            SecretArn: marySecret.secretArn,
          },
          {
            Username: 'john_stiles@example.com',
            Group: this.standardGroupName,
            SecretArn: johnSecret.secretArn,
          },
        ],
      },
    });
    // Users can only be added to groups once the groups exist.
    seeder.node.addDependency(refundGroup);
    seeder.node.addDependency(standardGroup);

    const issuer = `https://cognito-idp.${this.region}.amazonaws.com/${this.userPool.userPoolId}`;

    new cdk.CfnOutput(this, 'UserPoolId', {
      value: this.userPool.userPoolId,
      exportName: `${props.appName}-user-pool-id`,
    });
    new cdk.CfnOutput(this, 'UserPoolClientId', {
      value: this.userPoolClient.userPoolClientId,
      exportName: `${props.appName}-user-pool-client-id`,
    });
    new cdk.CfnOutput(this, 'HostedUiDomain', {
      value: this.userPoolDomain.domainName,
      description: 'Cognito hosted-UI domain prefix',
      exportName: `${props.appName}-hosted-ui-domain`,
    });
    new cdk.CfnOutput(this, 'Issuer', {
      value: issuer,
      description: 'OIDC issuer URL (for JWT validation)',
      exportName: `${props.appName}-issuer`,
    });
    // These outputs expose the secret LOCATIONS, never the password values.
    new cdk.CfnOutput(this, 'MarySecretName', {
      value: marySecret.secretName,
      description: 'Secrets Manager secret holding mary_major@example.com credentials',
    });
    new cdk.CfnOutput(this, 'JohnSecretName', {
      value: johnSecret.secretName,
      description: 'Secrets Manager secret holding john_stiles@example.com credentials',
    });
  }
}
