// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import React from 'react';
import ReactDOM from 'react-dom/client';
import { AuthProvider } from 'react-oidc-context';
import { loadConfig, ConfigProvider } from './config';
import { buildOidcConfig } from './auth/oidc';
import App from './App';
import './index.css';

async function bootstrap(): Promise<void> {
  const container = document.getElementById('root');
  if (!container) {
    throw new Error('#root not found');
  }
  const root = ReactDOM.createRoot(container);
  try {
    const cfg = await loadConfig();
    root.render(
      <React.StrictMode>
        <ConfigProvider value={cfg}>
          <AuthProvider {...buildOidcConfig(cfg)}>
            <App />
          </AuthProvider>
        </ConfigProvider>
      </React.StrictMode>,
    );
  } catch (err) {
    root.render(<div className="centered">Failed to start: {String(err)}</div>);
  }
}

void bootstrap();
