// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// `public/config.json` points local development at `/api`, so this proxy forwards those requests to
// the deployed legacy application when LEGACY_APPLICATION_URL is set. The deployed console uses its
// own CloudFront `/api/*` behavior for the same path; the FastAPI application needs no CORS change.
const legacyApplicationUrl = process.env.LEGACY_APPLICATION_URL;

export default defineConfig({
  plugins: [react()],
  server: legacyApplicationUrl
    ? {
        proxy: {
          '/api/': {
            target: legacyApplicationUrl,
            changeOrigin: true,
            rewrite: (p) => p.replace(/^\/api/, ''),
          },
        },
      }
    : undefined,
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/setupTests.ts',
    // No stylesheet is processed, except one a test reads as text (`?raw`): the reduced-motion guard.
    css: { include: [/\.css\?raw$/] },
  },
});
