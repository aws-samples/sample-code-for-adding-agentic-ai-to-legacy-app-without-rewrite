// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { useEffect, useRef, useState } from 'react';
import { getOrder, issueRefund, rawMsg, type Order, type Refund } from './api';
import { lineItemLabel, money } from './format';
import type { Delay, Postback } from './latency';

const STEPS = ['Order', 'Verify', 'Details', 'Confirm', 'Result'] as const;

type Step = 1 | 2 | 3 | 4 | 5;

/**
 * The Refund Policy (Rev. 4) makes a reason code mandatory. The application has no field for one, so
 * the code is checked, shown on the review screen, and then goes nowhere.
 */
const REASON_CODES: { code: string; retired?: boolean }[] = [
  { code: 'RC-01 CUST-DISSAT-GEN' },
  { code: 'RC-02 DMG-IN-TRANSIT' },
  { code: 'RC-03 WRONG-ITEM-SHIP' },
  { code: 'RC-04 DUP-CHG-BILL' },
  { code: 'RC-05 PRICE-ADJ-PROMO' },
  { code: 'RC-06 (RETIRED - DO NOT USE)', retired: true },
  { code: 'RC-07 SHIP-SVC-FAIL' },
  { code: 'RC-09 OTHER-SEE-NOTES' },
  { code: 'RC-11 GOODWILL-MGR-APPR' },
];

const CONFIRM_PROMPT = 'Are you sure you want to issue this refund? This action cannot be undone.';

interface Form {
  step: Step;
  orderIdInput: string;
  order: Order | null;
  /** The radio that is checked, and the one confirmed with "Select". They must agree to go on. */
  checked: number | null;
  selected: number | null;
  amount: string;
  currency: string;
  reasonCode: string;
  reason: string;
  retypedId: string;
  policyRead: boolean;
  result: Refund | null;
  error: string;
}

const START: Form = {
  step: 1,
  orderIdInput: '',
  order: null,
  checked: null,
  selected: null,
  amount: '',
  currency: 'USD',
  reasonCode: '',
  reason: '',
  retypedId: '',
  policyRead: false,
  result: null,
  error: '',
};

type Pending = 'lookup' | 'select' | 'next' | 'submit' | null;

function describe(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

const idle = () => Promise.resolve();

/**
 * The refund, the long way: five steps, and every forward button a postback. The same untouched
 * legacy application endpoints Assist's agent calls, with the rep's own token.
 */
export default function Wizard({
  postback,
  apiBaseUrl,
}: {
  postback: Postback;
  apiBaseUrl: string;
}) {
  const [form, setForm] = useState<Form>(START);
  const [pending, setPending] = useState<Pending>(null);
  const [postbacks, setPostbacks] = useState(0);
  const [showCustomer, setShowCustomer] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);

  // As a reload would, every step and every postback lands on the step's heading.
  useEffect(() => {
    heading.current?.focus();
  }, [form.step, postbacks]);

  const patch = (changes: Partial<Form>) => setForm((prev) => ({ ...prev, ...changes }));

  async function post<T>(label: Pending, delay: Delay, work: () => Promise<T>): Promise<T> {
    setPending(label);
    try {
      return await postback(delay, work);
    } finally {
      setPending(null);
      setPostbacks((n) => n + 1);
    }
  }

  const { step, order } = form;
  const back = () => patch({ step: (step - 1) as Step, error: '' });

  async function lookUp() {
    const id = form.orderIdInput.trim();
    if (!/^\d+$/.test(id)) {
      patch({ error: 'Enter a numeric order id.' });
      return;
    }
    patch({ error: '' });
    try {
      const r = await post('lookup', 'lookup', () => getOrder(apiBaseUrl, id));
      if (!r.ok) {
        patch({ error: `Could not load order (HTTP ${r.status}). ${rawMsg(r.data)}`.trim() });
        return;
      }
      if (!Array.isArray(r.data?.items)) {
        patch({ error: `Could not load order (HTTP ${r.status}): unexpected response.` });
        return;
      }
      patch({ step: 2, order: r.data, checked: null, selected: null, error: '' });
    } catch (err) {
      patch({ error: `Could not load order: ORDERSRV01 did not respond (${describe(err)}).` });
    }
  }

  async function select() {
    const { checked } = form;
    await post('select', 'step', idle);
    if (checked === null) {
      patch({ selected: null, error: 'Select a line item to continue.' });
      return;
    }
    patch({ selected: checked, error: '' });
  }

  async function toDetails() {
    const { checked, selected } = form;
    await post('next', 'step', idle);
    if (!order || checked === null) {
      patch({ error: 'Select a line item to continue.' });
      return;
    }
    if (selected !== checked) {
      patch({ error: 'Press "Select" to confirm the line item before you continue.' });
      return;
    }
    const item = order.items[checked];
    patch({
      step: 3,
      amount: Number(item.amount).toFixed(2),
      currency: item.currency || 'USD',
      error: '',
    });
  }

  async function toConfirm() {
    const amount = form.amount.trim();
    const reason = form.reason.trim();
    const { reasonCode } = form;
    // Validated "on the server": after the postback, one complaint at a time.
    await post('next', 'step', idle);
    if (!/^-?\d+\.\d{2}$/.test(amount)) {
      patch({ error: 'Amount must be entered with two decimal places, e.g. 12.00.' });
      return;
    }
    if (!(Number(amount) > 0)) {
      patch({ error: 'Enter a positive amount.' });
      return;
    }
    if (!reasonCode) {
      patch({ error: 'Select a refund reason code.' });
      return;
    }
    if (!reason) {
      patch({ error: 'A reason is required.' });
      return;
    }
    patch({ step: 4, amount, reason, retypedId: '', policyRead: false, error: '' });
  }

  async function submit() {
    if (!order) return;
    if (form.retypedId.trim() !== String(order.id)) {
      patch({ error: 'The Order ID you re-typed does not match the order being refunded.' });
      return;
    }
    if (!window.confirm(CONFIRM_PROMPT)) {
      patch({ error: 'Refund not submitted.' });
      return;
    }
    patch({ error: '' });
    const refund = { amount: Number(form.amount), currency: form.currency, reason: form.reason };
    try {
      const r = await post('submit', 'submit', () => issueRefund(apiBaseUrl, order.id, refund));
      if (r.ok) {
        patch({ step: 5, result: r.data, error: '' });
      } else {
        patch({ step: 5, result: null, error: `HTTP ${r.status} — ${rawMsg(r.data)}` });
      }
    } catch (err) {
      patch({
        step: 5,
        result: null,
        error:
          `No response from ORDERSRV01 (${describe(err)}). The refund may or may not have been ` +
          'issued: look the order up before you try again.',
      });
    }
  }

  const busy = pending !== null;
  const item = order && form.selected !== null ? order.items[form.selected] : null;
  const currencies = ['USD', 'EUR'].includes(form.currency)
    ? ['USD', 'EUR']
    : ['USD', 'EUR', form.currency];

  return (
    <section className="frame" aria-labelledby="wizard-title">
      <h2 id="wizard-title" className="frame-head">
        Refund Wizard (5 steps)
      </h2>
      <div className="frame-body">
        <ol className="stepbar" aria-label="Progress">
          {STEPS.map((name, i) => {
            const n = i + 1;
            return (
              <li
                key={name}
                className={n === step ? 'active' : n < step ? 'done' : undefined}
                aria-current={n === step ? 'step' : undefined}
              >
                {n}. {name}
              </li>
            );
          })}
        </ol>
        <h3 ref={heading} tabIndex={-1} className="stephead">
          Step {step} of 5: {STEPS[step - 1]}
        </h3>

        {step === 1 && (
          <>
            <p>To issue a refund, first locate the order.</p>
            <table className="form" role="presentation">
              <tbody>
                <tr>
                  <td className="lbl">
                    <label htmlFor="oid">Order ID</label>
                  </td>
                  <td>
                    <input
                      id="oid"
                      type="text"
                      size={12}
                      maxLength={10}
                      autoComplete="off"
                      placeholder="e.g. 10473"
                      value={form.orderIdInput}
                      onChange={(e) => patch({ orderIdInput: e.target.value })}
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </>
        )}

        {step === 2 && order && (
          <>
            <p className="note">
              Verify this is the correct order, then choose the line item to refund.
            </p>
            <table className="kv">
              <tbody>
                <tr>
                  <th scope="row">Order ID</th>
                  <td>{order.id}</td>
                </tr>
                <tr>
                  <th scope="row">Status</th>
                  <td>{order.status}</td>
                </tr>
                <tr>
                  <th scope="row">Order total</th>
                  <td>{money(order.total_amount, order.currency)}</td>
                </tr>
                <tr>
                  <th scope="row">Customer</th>
                  <td>
                    <code>{order.customer_id}</code>{' '}
                    <button
                      type="button"
                      aria-expanded={showCustomer}
                      aria-controls="customer-details"
                      onClick={() => setShowCustomer((v) => !v)}
                    >
                      Customer details…
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
            {showCustomer && (
              <table id="customer-details" className="kv popup">
                <caption>Customer Details (read only)</caption>
                <tbody>
                  <tr>
                    <th scope="row">Name</th>
                    <td>{order.customer?.name ?? 'N/A'}</td>
                  </tr>
                  <tr>
                    <th scope="row">E-mail</th>
                    <td>{order.customer?.email ?? 'N/A'}</td>
                  </tr>
                  <tr>
                    <th scope="row">Phone</th>
                    <td>{order.customer?.phone ?? 'N/A'}</td>
                  </tr>
                  <tr>
                    <th scope="row">Address</th>
                    <td>{order.customer?.street_address ?? 'N/A'}</td>
                  </tr>
                </tbody>
              </table>
            )}
            <fieldset>
              <legend>Select line item to refund</legend>
              {order.items.length === 0 && <p>This order has no line items.</p>}
              {order.items.map((it, i) => (
                <div className="item" key={it.id || i}>
                  <input
                    type="radio"
                    name="item"
                    id={`it${i}`}
                    checked={form.checked === i}
                    onChange={() => patch({ checked: i, error: '' })}
                  />
                  <label htmlFor={`it${i}`}>{lineItemLabel(it)}</label>
                </div>
              ))}
              <button type="button" onClick={() => void select()} disabled={busy}>
                {pending === 'select' ? 'Processing…' : 'Select'}
              </button>
            </fieldset>
            {item && form.selected === form.checked && (
              <p className="selected">
                Line item selected: {lineItemLabel(item)}. Press Next to continue.
              </p>
            )}
          </>
        )}

        {step === 3 && (
          <>
            <p className="note">Enter the refund amount and a reason. All fields are mandatory.</p>
            <table className="form" role="presentation">
              <tbody>
                <tr>
                  <td className="lbl">
                    <label htmlFor="amt">Refund amount</label>
                  </td>
                  <td>
                    <input
                      id="amt"
                      type="text"
                      inputMode="decimal"
                      size={10}
                      autoComplete="off"
                      aria-describedby="amt-hint"
                      value={form.amount}
                      onChange={(e) => patch({ amount: e.target.value })}
                    />{' '}
                    <span id="amt-hint" className="hint">
                      Format: 0.00 (two decimal places)
                    </span>
                  </td>
                </tr>
                <tr>
                  <td className="lbl">
                    <label htmlFor="cur">Currency</label>
                  </td>
                  <td>
                    <select
                      id="cur"
                      value={form.currency}
                      onChange={(e) => patch({ currency: e.target.value })}
                    >
                      {currencies.map((c) => (
                        <option key={c}>{c}</option>
                      ))}
                    </select>
                  </td>
                </tr>
                <tr>
                  <td className="lbl">
                    <label htmlFor="rc">Refund reason code</label>
                  </td>
                  <td>
                    <select
                      id="rc"
                      value={form.reasonCode}
                      onChange={(e) => patch({ reasonCode: e.target.value })}
                    >
                      <option value="">-- Select reason code --</option>
                      {REASON_CODES.map(({ code, retired }) => (
                        <option key={code} disabled={retired}>
                          {code}
                        </option>
                      ))}
                    </select>
                  </td>
                </tr>
                <tr>
                  <td className="lbl">
                    <label htmlFor="rsn">Reason (required)</label>
                  </td>
                  <td>
                    <textarea
                      id="rsn"
                      rows={3}
                      cols={44}
                      maxLength={500}
                      placeholder="e.g. Expedited shipping not delivered on time"
                      value={form.reason}
                      onChange={(e) => patch({ reason: e.target.value })}
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </>
        )}

        {step === 4 && order && (
          <>
            <p className="note">Review carefully. This action issues a real refund.</p>
            <table className="kv">
              <tbody>
                <tr>
                  <th scope="row">Order ID</th>
                  <td>{order.id}</td>
                </tr>
                <tr>
                  <th scope="row">Line item</th>
                  <td>{item?.description}</td>
                </tr>
                <tr>
                  <th scope="row">Amount</th>
                  <td>{money(form.amount, form.currency)}</td>
                </tr>
                <tr>
                  <th scope="row">Refund reason code</th>
                  <td>{form.reasonCode}</td>
                </tr>
                <tr>
                  <th scope="row">Reason</th>
                  <td>{form.reason}</td>
                </tr>
              </tbody>
            </table>
            <table className="form" role="presentation">
              <tbody>
                <tr>
                  <td className="lbl">
                    <label htmlFor="retype">Re-type the Order ID to confirm</label>
                  </td>
                  <td>
                    <input
                      id="retype"
                      type="text"
                      size={12}
                      maxLength={10}
                      autoComplete="off"
                      value={form.retypedId}
                      onChange={(e) => patch({ retypedId: e.target.value })}
                    />
                  </td>
                </tr>
              </tbody>
            </table>
            <p className="check">
              <input
                type="checkbox"
                id="policy"
                checked={form.policyRead}
                onChange={(e) => patch({ policyRead: e.target.checked })}
              />{' '}
              <label htmlFor="policy">
                I have read and understood the Refund Policy (Rev. 4, 47 pages)
              </label>
            </p>
          </>
        )}

        {step === 5 &&
          (form.result ? (
            <>
              <p className="ok">
                <strong>Refund issued</strong>
              </p>
              <table className="kv">
                <tbody>
                  <tr>
                    <th scope="row">Refund ID</th>
                    <td>
                      <code>{form.result.id}</code>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Order ID</th>
                    <td>{form.result.order_id}</td>
                  </tr>
                  <tr>
                    <th scope="row">Amount</th>
                    <td>{money(form.result.amount, form.result.currency)}</td>
                  </tr>
                  <tr>
                    <th scope="row">Status</th>
                    <td>{form.result.status}</td>
                  </tr>
                </tbody>
              </table>
              <p>Please print this page for your records.</p>
            </>
          ) : (
            <>
              <div className="error" role="alert">
                <strong>Refund failed</strong>
                <br />
                <span>{form.error}</span>
              </div>
              <p className="muted">
                The classic console surfaces the raw system response. A rep would now have to
                interpret this error and decide what to do next.
              </p>
            </>
          ))}

        {step !== 5 && form.error && (
          <p className="error" role="alert">
            {form.error}
          </p>
        )}

        <div className="btnrow">
          {step > 1 && step < 5 ? (
            <button type="button" onClick={back} disabled={busy}>
              <span aria-hidden="true">« </span>Back
            </button>
          ) : (
            <span />
          )}
          {step === 1 && (
            <button type="button" onClick={() => void lookUp()} disabled={busy}>
              {pending === 'lookup' ? (
                'Looking up…'
              ) : (
                <>
                  Look up order<span aria-hidden="true"> »</span>
                </>
              )}
            </button>
          )}
          {(step === 2 || step === 3) && (
            <button
              type="button"
              onClick={() => void (step === 2 ? toDetails() : toConfirm())}
              disabled={busy}
            >
              {pending === 'next' ? (
                'Processing…'
              ) : (
                <>
                  Next<span aria-hidden="true"> »</span>
                </>
              )}
            </button>
          )}
          {step === 4 && (
            <button type="button" onClick={() => void submit()} disabled={busy || !form.policyRead}>
              {pending === 'submit' ? 'Submitting…' : 'Submit refund'}
            </button>
          )}
          {step === 5 && (
            <button type="button" onClick={() => setForm(START)}>
              Start over
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
