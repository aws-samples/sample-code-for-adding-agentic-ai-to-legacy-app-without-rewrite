// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * A stand-in WebSocket for tests: opens on the next tick (unless told to refuse), records what it
 * was opened with, and lets a test push a message or drop the connection.
 */
export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  static refuse = false;

  readyState = 0;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;

  constructor(
    readonly url: string,
    readonly protocols: string[],
  ) {
    FakeWebSocket.instances.push(this);
    setTimeout(() => {
      if (this.readyState === 3) return; // closed while connecting: a browser never opens it
      if (FakeWebSocket.refuse) {
        this.readyState = 3;
        this.onclose?.();
      } else {
        this.readyState = 1;
        this.onopen?.();
      }
    }, 0);
  }

  push(message: unknown): void {
    this.onmessage?.({ data: JSON.stringify(message) });
  }

  drop(): void {
    this.readyState = 3;
    this.onclose?.();
  }

  /** As in a browser: the `close` event follows asynchronously, even if the socket never opened. */
  close(): void {
    if (this.readyState === 3) return;
    this.readyState = 3;
    setTimeout(() => this.onclose?.(), 0);
  }

  static latest(): FakeWebSocket {
    return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  }

  static reset(): void {
    FakeWebSocket.instances = [];
    FakeWebSocket.refuse = false;
  }
}

/** A factory for AnswerSocket that builds FakeWebSockets. */
export const fakeSocketFactory = (url: string, protocols: string[]) =>
  new FakeWebSocket(url, protocols) as unknown as WebSocket;
