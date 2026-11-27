// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import '@testing-library/jest-dom/vitest';

// jsdom doesn't implement scrollIntoView; the chat auto-scroll effect calls it.
if (!window.HTMLElement.prototype.scrollIntoView) {
  window.HTMLElement.prototype.scrollIntoView = () => {};
}
