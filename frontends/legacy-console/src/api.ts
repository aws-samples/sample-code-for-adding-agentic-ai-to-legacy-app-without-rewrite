// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { accessToken } from './auth';

/**
 * The legacy application, called through this distribution's same-origin `/api/*` behavior. Every
 * call carries the signed-in rep's access token; the untouched application validates it and enforces
 * `cognito:groups` itself.
 */

/** Money arrives as a decimal string ("12.00"), the way the application serialises it. */
type Amount = string | number;

export interface LineItem {
  id: string;
  kind: string;
  description: string;
  amount: Amount;
  currency: string;
}

/** The customer record the order endpoint embeds: contact details included, as it always has. */
export interface Customer {
  id: string;
  name: string;
  email?: string | null;
  phone?: string | null;
  street_address?: string | null;
}

export interface Order {
  id: number;
  customer_id: string;
  customer?: Customer;
  status: string;
  total_amount: Amount;
  currency: string;
  items: LineItem[];
}

export interface Refund {
  id: string;
  order_id: number;
  amount: Amount;
  currency: string;
  status: string;
}

export type ApiResult<T> =
  { ok: true; status: number; data: T } | { ok: false; status: number; data: unknown };

async function call<T>(
  apiBaseUrl: string,
  path: string,
  init: { method?: string; headers?: Record<string, string>; body?: string } = {},
): Promise<ApiResult<T>> {
  const resp = await fetch(`${apiBaseUrl}${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${accessToken() ?? ''}`, ...init.headers },
  });
  const text = await resp.text();
  let data: unknown;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { raw: text };
  }
  return resp.ok
    ? { ok: true, status: resp.status, data: data as T }
    : { ok: false, status: resp.status, data };
}

export function getOrder(apiBaseUrl: string, orderId: string): Promise<ApiResult<Order>> {
  return call<Order>(apiBaseUrl, `/orders/${encodeURIComponent(orderId)}`);
}

/** One submit, one refund: a fresh random Idempotency-Key every time, as the application requires. */
export function issueRefund(
  apiBaseUrl: string,
  orderId: number,
  refund: { amount: number; currency: string; reason: string },
): Promise<ApiResult<Refund>> {
  return call<Refund>(apiBaseUrl, `/orders/${orderId}/refunds`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'Idempotency-Key': crypto.randomUUID() },
    body: JSON.stringify({
      amount: refund.amount,
      currency: refund.currency,
      reason: refund.reason,
    }),
  });
}

function field(obj: unknown, key: string): unknown {
  return obj && typeof obj === 'object' ? (obj as Record<string, unknown>)[key] : undefined;
}

/**
 * The application's own error message, verbatim ("Requires refund capability"): the console shows the
 * raw system response and leaves the rep to interpret it.
 */
export function rawMsg(data: unknown): string {
  const errorMessage = field(field(data, 'error'), 'message');
  if (typeof errorMessage === 'string' && errorMessage) return errorMessage;
  const detail = field(data, 'detail');
  const detailMessage = field(detail, 'message');
  if (typeof detailMessage === 'string' && detailMessage) return detailMessage;
  if (typeof detail === 'string') return detail;
  return '';
}
