// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { useEffect, useRef, useState } from 'react';
import { useAuth } from 'react-oidc-context';
import { useConfig } from '../config';
import { sendChat, summariseResult, toolResultLooksLikeError, type ToolCall } from '../api';
import { AnswerSocket } from '../socket';
import { RichText } from './richText';

interface ChatMessage {
  role: 'user' | 'assistant';
  text: string;
  toolCalls?: ToolCall[];
  latencyMs?: number;
  isError?: boolean;
}

// Kept generic on purpose: the starter chips shouldn't pre-reveal a specific order number or
// refund amount. They advertise the capability; the rep supplies the details.
const SUGGESTIONS = [
  'Look up an order and explain its status.',
  'Has this customer complained before?',
  'Help me issue a refund.',
];

function operationLabelFromQualifiedToolName(name: string): string {
  return name.includes('___') ? (name.split('___').pop() ?? name) : name;
}

export default function Chat() {
  const auth = useAuth();
  const cfg = useConfig();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  const accessToken = auth.user?.access_token;
  // One Assist answer WebSocket while the chat is on screen; each turn's answer is pushed down it.
  const [socket] = useState(() => new AnswerSocket(cfg.answerWebSocketUrl));
  useEffect(() => () => socket.close(), [socket]);
  // Open it as soon as there is a token, so the first Send doesn't wait on the connect (its
  // authorizer's cold start is a few seconds). A failure here is retried at Send.
  useEffect(() => {
    if (accessToken) socket.ready(accessToken).catch(() => undefined);
  }, [socket, accessToken]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, sending]);

  async function send(userMessage: string) {
    const trimmedUserMessage = userMessage.trim();
    if (!trimmedUserMessage || sending || !accessToken) return;
    setInput('');
    setMessages((m) => [...m, { role: 'user', text: trimmedUserMessage }]);
    setSending(true);
    const t0 = performance.now();
    try {
      const res = await sendChat(cfg, accessToken, trimmedUserMessage, conversationId, socket);
      setConversationId(res.conversationId || conversationId);
      setMessages((m) => [
        ...m,
        {
          role: 'assistant',
          text: res.reply || '(no reply)',
          toolCalls: res.toolCalls,
          latencyMs: Math.round(performance.now() - t0),
        },
      ]);
    } catch (err) {
      setMessages((m) => [
        ...m,
        {
          role: 'assistant',
          text: err instanceof Error ? err.message : String(err),
          isError: true,
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="chat">
      <div className="messages" role="log" aria-live="polite">
        {messages.length === 0 && (
          <div className="suggestions">
            <div className="suggestions-title">Try asking…</div>
            {SUGGESTIONS.map((s) => (
              <button key={s} className="chip" onClick={() => void send(s)} disabled={!accessToken}>
                {s}
              </button>
            ))}
          </div>
        )}
        {messages.map((m, i) => (
          <MessageView key={i} m={m} />
        ))}
        {sending && <div className="typing">AnyCompany OrderDesk Assist is thinking…</div>}
        <div ref={endRef} />
      </div>

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          void send(input);
        }}
      >
        <input
          className="composer-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask about an order, shipment, ticket, or refund…"
          aria-label="Message"
          disabled={sending}
        />
        <button className="primary" type="submit" disabled={sending || !input.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}

function MessageView({ m }: { m: ChatMessage }) {
  const latency = m.latencyMs != null ? ` · ${(m.latencyMs / 1000).toFixed(1)}s` : '';
  return (
    <div className={`msg ${m.role}${m.isError ? ' error' : ''}`}>
      <div className="msg-role">
        {m.role === 'user' ? 'You' : 'Assist'}
        {latency}
      </div>
      <div className="msg-body">{m.role === 'assistant' ? <RichText text={m.text} /> : m.text}</div>
      {m.toolCalls && m.toolCalls.length > 0 && <ToolTrace calls={m.toolCalls} />}
    </div>
  );
}

function ToolTrace({ calls }: { calls: ToolCall[] }) {
  return (
    <details className="tools">
      <summary>
        {calls.length} model-reported tool call{calls.length > 1 ? 's' : ''} — not an audit log
      </summary>
      {calls.map((c, i) => {
        const err = toolResultLooksLikeError(c.result);
        return (
          <div className={`tool${err ? ' tool-error' : ''}`} key={i}>
            <div className="tool-name">
              {operationLabelFromQualifiedToolName(c.tool)}
              {err ? ' — error' : ''}
            </div>
            <div className="tool-kv">
              <span>input</span>
              <code>{JSON.stringify(c.input)}</code>
            </div>
            <div className="tool-kv">
              <span>result</span>
              <code>{summariseResult(c.result)}</code>
            </div>
          </div>
        );
      })}
    </details>
  );
}
