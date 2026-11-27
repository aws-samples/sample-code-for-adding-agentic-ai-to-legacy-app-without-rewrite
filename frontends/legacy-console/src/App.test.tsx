// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent, { type UserEvent } from '@testing-library/user-event';
import App, { type AppProps } from './App';
import { SESSION_KEYS } from './auth';
import type { BootResult } from './boot';
import type { Delay, Wait } from './latency';
import indexHtml from '../index.html?raw';
import indexCss from './index.css?raw';

const cfg = {
  clientId: 'client123',
  cognitoDomain: 'https://orderdesk-1.auth.us-west-2.amazoncognito.com',
  legacyApplicationUrl: '/api',
};
const USER = '68819350-6081-4c3a-9d1e-2f0b7a6c5d4e';
const CUSTOMER = '3f2c9e4a-8b1d-4c7e-9a6f-5d2b8e1c0a47';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const SHIPPING = 'shipping — Expedited shipping ($12.00 USD)';
const REASON = 'Expedited shipping not delivered on time';

// The legacy application's shapes: money as decimal strings, a raw customer_id beside the customer.
const ORDER = {
  id: 10473,
  customer_id: CUSTOMER,
  customer: {
    id: CUSTOMER,
    name: 'Martha Rivera',
    email: 'martha@example.com',
    phone: '+1-555-0100',
    street_address: '100 Main Street',
  },
  status: 'shipped',
  total_amount: '91.00',
  currency: 'USD',
  items: [
    {
      id: 'i-1',
      kind: 'product',
      description: 'Wireless noise-cancelling headphones',
      amount: '79.00',
      currency: 'USD',
    },
    {
      id: 'i-2',
      kind: 'shipping',
      description: 'Expedited shipping',
      amount: '12.00',
      currency: 'USD',
    },
  ],
};
const REFUND = {
  id: '0b7e2c1a-5f3d-4e8b-a9c6-1d2e3f4a5b6c',
  order_id: 10473,
  amount: '12.00',
  currency: 'USD',
  reason: REASON,
  status: 'issued',
  created_by: USER,
};

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

/** The legacy application behind /api: order 10473, and whatever `refund` answers to the POST. */
function stubLegacyApp(refund: () => Response = () => json(201, REFUND)) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    if (url === '/api/orders/10473' && !init.method) return json(200, ORDER);
    if (url === '/api/orders/10473/refunds' && init.method === 'POST') return refund();
    return json(404, { error: { code: 'not_found', message: 'Order not found' } });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function refundPosts(fetchMock: ReturnType<typeof stubLegacyApp>) {
  return fetchMock.mock.calls
    .filter(([, init]) => init?.method === 'POST')
    .map(([url, init]) => ({
      url: String(url),
      headers: (init?.headers ?? {}) as Record<string, string>,
      body: JSON.parse(String(init?.body)) as unknown,
    }));
}

const signedIn: BootResult = { kind: 'signed-in', cfg, user: USER };
const instant: Wait = () => Promise.resolve();

function renderApp(props: Partial<AppProps> = {}) {
  const navigate = vi.fn();
  render(<App boot={signedIn} wait={instant} navigate={navigate} {...props} />);
  return { navigate, user: userEvent.setup() };
}

/** The path the session walks, from the signed-in console to the confirm step. */
async function toConfirmStep(user: UserEvent) {
  await user.click(screen.getByRole('button', { name: 'Refund Wizard (5 steps)' }));
  await user.type(await screen.findByLabelText('Order ID'), '10473');
  await user.click(screen.getByRole('button', { name: 'Look up order' }));
  await user.click(await screen.findByRole('radio', { name: SHIPPING }));
  await user.click(screen.getByRole('button', { name: 'Select' }));
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await user.selectOptions(
    await screen.findByLabelText('Refund reason code'),
    'RC-07 SHIP-SVC-FAIL',
  );
  await user.type(screen.getByLabelText('Reason (required)'), REASON);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await screen.findByRole('heading', { name: 'Step 4 of 5: Confirm' });
}

/** From the confirm step to the result. */
async function confirmAndSubmit(user: UserEvent) {
  await user.type(screen.getByLabelText('Re-type the Order ID to confirm'), '10473');
  await user.click(
    screen.getByLabelText('I have read and understood the Refund Policy (Rev. 4, 47 pages)'),
  );
  await user.click(screen.getByRole('button', { name: 'Submit refund' }));
  await screen.findByRole('heading', { name: 'Step 5 of 5: Result' });
}

beforeEach(() => {
  sessionStorage.clear();
  sessionStorage.setItem(SESSION_KEYS.accessToken, 'AT-123');
  sessionStorage.setItem(SESSION_KEYS.user, USER);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('the classic console', () => {
  it('keeps its dated window title', () => {
    expect(indexHtml).toContain('<title>AnyCompany OrderDesk (Classic)</title>');
  });

  it('shows the signed-in user as the token username, a Sign out button, and the menu', () => {
    stubLegacyApp();
    renderApp();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'AnyCompany OrderDesk (Classic)',
    );
    expect(screen.getByText(USER)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refund Wizard (5 steps)' })).toBeInTheDocument();
    expect(screen.getByText('NEW!')).toBeInTheDocument();
    expect(
      screen.getByText('Best viewed in Internet Explorer 6.0 at 1024x768'),
    ).toBeInTheDocument();
    expect(screen.getByRole('timer')).toHaveTextContent(/^Session expires in \d\d:\d\d$/);
  });

  it('sign out forgets the token and goes to the Cognito logout URL', async () => {
    stubLegacyApp();
    const { navigate, user } = renderApp();
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(navigate).toHaveBeenCalledWith(
      `${cfg.cognitoDomain}/logout?client_id=client123&logout_uri=` +
        encodeURIComponent(`${window.location.origin}/`),
    );
    expect(sessionStorage.getItem(SESSION_KEYS.accessToken)).toBeNull();
  });

  it('signed out, "Sign in" goes to Cognito with a PKCE S256 authorize request', async () => {
    const { navigate, user } = renderApp({ boot: { kind: 'signed-out', cfg } });
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    const url = new URL(navigate.mock.calls[0][0] as string);
    expect(`${url.origin}${url.pathname}`).toBe(`${cfg.cognitoDomain}/oauth2/authorize`);
    expect(url.searchParams.get('response_type')).toBe('code');
    expect(url.searchParams.get('code_challenge_method')).toBe('S256');
    expect(url.searchParams.get('state')).toBe(sessionStorage.getItem(SESSION_KEYS.state));
  });

  it('shows why it could not start', () => {
    renderApp({ boot: { kind: 'fatal', message: 'State mismatch — please sign in again.' } });
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Something went wrong: State mismatch — please sign in again.',
    );
  });

  it('has mostly dead links', async () => {
    stubLegacyApp();
    const { user } = renderApp();
    await user.click(screen.getByRole('button', { name: 'Reports' }));
    expect(
      await screen.findByRole('heading', { name: 'Access denied (error 0x80070005)' }),
    ).toHaveFocus();
    await user.click(screen.getByRole('button', { name: 'Admin' }));
    expect(
      await screen.findByRole('heading', { name: 'Access denied (error 0x80070005)' }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Help' }));
    expect(await screen.findByText(/Help is currently unavailable/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Order Search' }));
    expect(await screen.findByText(/error 0x800A01AD/)).toBeInTheDocument();
  });

  it('can pause its animations, and stops them all under prefers-reduced-motion', async () => {
    stubLegacyApp();
    const { user } = renderApp();
    const pause = screen.getByRole('button', { name: 'Pause animations' });
    expect(pause).toHaveAttribute('aria-pressed', 'false');
    await user.click(pause);
    expect(pause).toHaveAttribute('aria-pressed', 'true');
    expect(document.querySelector('.page')).toHaveClass('motion-off');
    expect(indexCss).toContain('@media (prefers-reduced-motion: reduce)');
    const reduced = indexCss.slice(indexCss.indexOf('@media (prefers-reduced-motion: reduce)'));
    expect(reduced).toMatch(/\.marquee-text,\s*\.blink,\s*\.hourglass\s*\{\s*animation: none;/);
  });
});

describe('the Refund Wizard (5 steps)', () => {
  it('looks the order up the slow way: "Looking up…" and the grey interstitial, then step 2', async () => {
    const fetchMock = stubLegacyApp();
    const waits: Delay[] = [];
    let release: () => void = () => undefined;
    const wait: Wait = (delay) => {
      waits.push(delay);
      return delay === 'lookup' ? new Promise<void>((r) => (release = r)) : Promise.resolve();
    };
    const { user } = renderApp({ wait });

    await user.click(screen.getByRole('button', { name: 'Refund Wizard (5 steps)' }));
    expect(
      await screen.findByRole('heading', { name: 'Refund Wizard (5 steps)' }),
    ).toBeInTheDocument();
    await user.type(screen.getByLabelText('Order ID'), '10473');
    await user.click(screen.getByRole('button', { name: 'Look up order' }));

    expect(await screen.findByRole('button', { name: 'Looking up…' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Processing your request. Please do not press Back or Refresh.',
    );
    expect(screen.getByText('Connecting to ORDERSRV01…')).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled(); // the wait comes first, then the real call

    release();
    expect(await screen.findByRole('heading', { name: 'Step 2 of 5: Verify' })).toHaveFocus();
    expect(screen.getByText('Done')).toBeInTheDocument();
    expect(waits).toEqual(['step', 'lookup']);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/orders/10473');
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer AT-123');

    // Step 2: the order as the database has it, the customer included.
    expect(screen.getByRole('row', { name: 'Order ID 10473' })).toBeInTheDocument();
    expect(screen.getByRole('row', { name: 'Status shipped' })).toBeInTheDocument();
    expect(screen.getByRole('row', { name: 'Order total $91.00 USD' })).toBeInTheDocument();
    expect(
      screen.getByRole('row', { name: `Customer ${CUSTOMER} Customer details…` }),
    ).toBeInTheDocument();
    // The contact details are one more click away, the way the old console showed them.
    expect(screen.queryByText('martha@example.com')).not.toBeInTheDocument();
    const details = screen.getByRole('button', { name: 'Customer details…' });
    expect(details).toHaveAttribute('aria-expanded', 'false');
    await user.click(details);
    expect(details).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('row', { name: 'E-mail martha@example.com' })).toBeInTheDocument();
    expect(screen.getByRole('row', { name: 'Address 100 Main Street' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: SHIPPING })).toBeInTheDocument();
    expect(
      screen.getByRole('radio', {
        name: 'product — Wireless noise-cancelling headphones ($79.00 USD)',
      }),
    ).toBeInTheDocument();
  });

  it('nags its way to "Refund issued", and posts the refund with a fresh UUID Idempotency-Key', async () => {
    const fetchMock = stubLegacyApp();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { user } = renderApp();
    // A nag is its own alert; matched by its text, since the interstitial is an alert too.
    const nag = async (message: string) =>
      expect(await screen.findByText(message)).toHaveAttribute('role', 'alert');

    await user.click(screen.getByRole('button', { name: 'Refund Wizard (5 steps)' }));
    await user.click(await screen.findByRole('button', { name: 'Look up order' }));
    await nag('Enter a numeric order id.');
    await user.type(screen.getByLabelText('Order ID'), '10473');
    await user.click(screen.getByRole('button', { name: 'Look up order' }));

    // Step 2: a radio, then "Select", then Next.
    await user.click(await screen.findByRole('button', { name: 'Next' }));
    await nag('Select a line item to continue.');
    await user.click(screen.getByRole('radio', { name: SHIPPING }));
    await user.click(screen.getByRole('button', { name: 'Next' }));
    await nag('Press "Select" to confirm the line item before you continue.');
    await user.click(screen.getByRole('button', { name: 'Select' }));
    expect(
      await screen.findByText(`Line item selected: ${SHIPPING}. Press Next to continue.`),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Next' }));

    // Step 3: the amount comes prefilled from the line item; everything else is nagged for.
    await screen.findByRole('heading', { name: 'Step 3 of 5: Details' });
    const amount = screen.getByLabelText('Refund amount');
    expect(amount).toHaveValue('12.00');
    expect(screen.getByLabelText('Currency')).toHaveValue('USD');
    await user.clear(amount);
    await user.type(amount, '12');
    await user.click(screen.getByRole('button', { name: 'Next' }));
    await nag('Amount must be entered with two decimal places, e.g. 12.00.');
    await user.type(screen.getByLabelText('Refund amount'), '.00');
    await user.click(screen.getByRole('button', { name: 'Next' }));
    await nag('Select a refund reason code.');
    await user.selectOptions(screen.getByLabelText('Refund reason code'), 'RC-07 SHIP-SVC-FAIL');
    await user.click(screen.getByRole('button', { name: 'Next' }));
    await nag('A reason is required.');
    await user.type(screen.getByLabelText('Reason (required)'), REASON);
    await user.click(screen.getByRole('button', { name: 'Next' }));

    // Step 4: review, re-type the order number, read 47 pages, confirm.
    await screen.findByRole('heading', { name: 'Step 4 of 5: Confirm' });
    expect(screen.getByRole('row', { name: 'Line item Expedited shipping' })).toBeInTheDocument();
    expect(screen.getByRole('row', { name: 'Amount $12.00 USD' })).toBeInTheDocument();
    expect(
      screen.getByRole('row', { name: 'Refund reason code RC-07 SHIP-SVC-FAIL' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('row', { name: `Reason ${REASON}` })).toBeInTheDocument();
    const submit = screen.getByRole('button', { name: 'Submit refund' });
    expect(submit).toBeDisabled();
    await user.click(
      screen.getByLabelText('I have read and understood the Refund Policy (Rev. 4, 47 pages)'),
    );
    expect(submit).toBeEnabled();
    await user.click(submit);
    await nag('The Order ID you re-typed does not match the order being refunded.');
    expect(confirm).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText('Re-type the Order ID to confirm'), '10473');
    await user.click(screen.getByRole('button', { name: 'Submit refund' }));

    expect(confirm).toHaveBeenCalledWith(
      'Are you sure you want to issue this refund? This action cannot be undone.',
    );
    expect(await screen.findByText('Refund issued')).toBeInTheDocument();
    expect(screen.getByRole('row', { name: `Refund ID ${REFUND.id}` })).toBeInTheDocument();
    expect(screen.getByRole('row', { name: 'Status issued' })).toBeInTheDocument();

    // One POST: the same body shape as ever (no reason code: the API has no field for it).
    const posts = refundPosts(fetchMock);
    expect(posts).toHaveLength(1);
    expect(posts[0].url).toBe('/api/orders/10473/refunds');
    expect(posts[0].headers.Authorization).toBe('Bearer AT-123');
    expect(posts[0].headers['content-type']).toBe('application/json');
    expect(posts[0].headers['Idempotency-Key']).toMatch(UUID);
    expect(posts[0].body).toEqual({ amount: 12, currency: 'USD', reason: REASON });

    await user.click(screen.getByRole('button', { name: 'Start over' }));
    expect(await screen.findByRole('heading', { name: 'Step 1 of 5: Order' })).toHaveFocus();
    expect(screen.getByLabelText('Order ID')).toHaveValue('');
  });

  it("shows the app's own refusal verbatim: a 403 'Requires refund capability'", async () => {
    stubLegacyApp(() =>
      json(403, { error: { code: 'forbidden', message: 'Requires refund capability' } }),
    );
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { user } = renderApp();
    await toConfirmStep(user);
    await confirmAndSubmit(user);
    const failure = screen.getByRole('alert');
    expect(failure).toHaveTextContent('Refund failed');
    expect(screen.getByText('HTTP 403 — Requires refund capability')).toBeInTheDocument();
    expect(failure).toContainElement(screen.getByText('HTTP 403 — Requires refund capability'));
    expect(screen.queryByText('Refund issued')).not.toBeInTheDocument();
  });

  it('sends nothing when the confirmation is cancelled', async () => {
    const fetchMock = stubLegacyApp();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const { user } = renderApp();
    await toConfirmStep(user);
    await user.type(screen.getByLabelText('Re-type the Order ID to confirm'), '10473');
    await user.click(
      screen.getByLabelText('I have read and understood the Refund Policy (Rev. 4, 47 pages)'),
    );
    await user.click(screen.getByRole('button', { name: 'Submit refund' }));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('Refund not submitted.')).toHaveAttribute('role', 'alert');
    expect(refundPosts(fetchMock)).toHaveLength(0);
    expect(screen.getByRole('heading', { name: 'Step 4 of 5: Confirm' })).toBeInTheDocument();
  });

  it('mints a fresh Idempotency-Key for every submit', async () => {
    const fetchMock = stubLegacyApp();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { user } = renderApp();
    await toConfirmStep(user);
    await confirmAndSubmit(user);
    await user.click(screen.getByRole('button', { name: 'Start over' }));
    await toConfirmStep(user);
    await confirmAndSubmit(user);
    const [first, second] = refundPosts(fetchMock).map((p) => p.headers['Idempotency-Key']);
    expect(first).toMatch(UUID);
    expect(second).toMatch(UUID);
    expect(second).not.toBe(first);
  });

  it("shows the app's own message when the order cannot be loaded", async () => {
    stubLegacyApp();
    const { user } = renderApp();
    await user.click(screen.getByRole('button', { name: 'Refund Wizard (5 steps)' }));
    await user.type(await screen.findByLabelText('Order ID'), '99999');
    await user.click(screen.getByRole('button', { name: 'Look up order' }));
    expect(
      await screen.findByText('Could not load order (HTTP 404). Order not found'),
    ).toHaveAttribute('role', 'alert');
  });

  it('works from the keyboard: each postback lands on the step heading', async () => {
    stubLegacyApp();
    const { user } = renderApp();
    screen.getByRole('button', { name: 'Refund Wizard (5 steps)' }).focus();
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('heading', { name: 'Step 1 of 5: Order' })).toHaveFocus();
    await user.tab();
    expect(screen.getByLabelText('Order ID')).toHaveFocus();
    await user.keyboard('10473');
    await user.tab();
    expect(screen.getByRole('button', { name: 'Look up order' })).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('heading', { name: 'Step 2 of 5: Verify' })).toHaveFocus();
  });
});
