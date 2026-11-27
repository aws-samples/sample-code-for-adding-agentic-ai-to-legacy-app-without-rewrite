// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { boot } from './boot';
import './index.css';

const container = document.getElementById('root');
if (!container) {
  throw new Error('#root not found');
}
// Sign-in is settled before the first render (see boot.ts); the page shows "Loading…" until then.
void boot().then((result) => {
  createRoot(container).render(
    <StrictMode>
      <App boot={result} />
    </StrictMode>,
  );
});
