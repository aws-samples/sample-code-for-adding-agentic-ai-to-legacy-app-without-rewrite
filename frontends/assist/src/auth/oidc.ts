// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { WebStorageStateStore } from 'oidc-client-ts';
import type { AuthProviderProps } from 'react-oidc-context';
import type { AppConfig } from '../config';

/**
 * Build the OIDC (authorization-code + PKCE) configuration for Cognito from runtime config.
 *
 * We provide **explicit** endpoint metadata rather than relying on OIDC discovery: Cognito serves
 * the login/token endpoints on the hosted-UI domain, while the issuer/JWKS live on the
 * `cognito-idp` host — mixing them via discovery is error-prone, so we pin both. No client secret
 * is used (public SPA client, PKCE).
 */
export function buildOidcConfig(cfg: AppConfig): AuthProviderProps {
  const issuer = `https://cognito-idp.${cfg.region}.amazonaws.com/${cfg.userPoolId}`;
  const redirectUri = `${window.location.origin}/`;
  return {
    authority: issuer,
    client_id: cfg.clientId,
    redirect_uri: redirectUri,
    response_type: 'code',
    scope: 'openid email profile',
    // Explicit metadata (see docstring). We deliberately omit `end_session_endpoint`: logout is done
    // manually via `cognitoLogoutUrl()` because Cognito's /logout is non-standard, so the OIDC
    // end-session flow (`signoutRedirect`) would silently fail against it.
    metadata: {
      issuer,
      authorization_endpoint: `${cfg.cognitoDomain}/oauth2/authorize`,
      token_endpoint: `${cfg.cognitoDomain}/oauth2/token`,
      userinfo_endpoint: `${cfg.cognitoDomain}/oauth2/userInfo`,
      jwks_uri: `${issuer}/.well-known/jwks.json`,
    },
    automaticSilentRenew: true,
    // Persist across reloads so a refresh doesn't force re-login.
    userStore: new WebStorageStateStore({ store: window.localStorage }),
    // Strip the ?code=...&state=... from the URL after a successful sign-in.
    onSigninCallback: () => {
      window.history.replaceState({}, document.title, window.location.pathname);
    },
  };
}

/**
 * Cognito's `/logout` is non-standard (expects `client_id` + `logout_uri`), so we build the URL
 * ourselves rather than use the OIDC end-session flow.
 */
export function cognitoLogoutUrl(cfg: AppConfig): string {
  const logoutUri = encodeURIComponent(`${window.location.origin}/`);
  return `${cfg.cognitoDomain}/logout?client_id=${cfg.clientId}&logout_uri=${logoutUri}`;
}
