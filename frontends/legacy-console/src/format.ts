// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import type { LineItem } from './api';

/** "$12.00 USD": the console's one money format, with a dollar sign whatever the currency. */
export function money(amount: string | number, currency?: string): string {
  return `$${Number(amount).toFixed(2)} ${currency || 'USD'}`;
}

/** "shipping — Expedited shipping ($12.00 USD)" */
export function lineItemLabel(item: LineItem): string {
  return `${item.kind} — ${item.description} (${money(item.amount, item.currency)})`;
}
