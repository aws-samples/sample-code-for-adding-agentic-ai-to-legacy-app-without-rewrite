// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, describe, expect, it } from 'vitest';
import { AnswerSocket } from './socket';
import { FakeWebSocket, fakeSocketFactory } from './tests/fakeSocket';

const URL = 'wss://socket.example.com/live';

afterEach(() => FakeWebSocket.reset());

describe('AnswerSocket.ready', () => {
  it('shares one connect between callers with the same token', async () => {
    const socket = new AnswerSocket(URL, fakeSocketFactory);
    const first = socket.ready('A');
    expect(socket.ready('A')).toBe(first);
    await first;
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it('reopens with a renewed token, and a Send waiting on the old connect waits on the new one', async () => {
    const socket = new AnswerSocket(URL, fakeSocketFactory);
    // A Send starts a connect with token A; the token is renewed before that socket opens.
    const send = socket.ready('A');
    const renewed = socket.ready('B');
    await expect(renewed).resolves.toBeUndefined();
    await expect(send).resolves.toBeUndefined();
    const [old, current] = FakeWebSocket.instances;
    expect([old.protocols[1], current.protocols[1]]).toEqual(['bearer.A', 'bearer.B']);
    expect(old.readyState).toBe(3);
    expect(current.readyState).toBe(1);
  });

  it('fails a waiting Send too when the replacement is refused', async () => {
    const socket = new AnswerSocket(URL, fakeSocketFactory);
    const send = socket.ready('A');
    FakeWebSocket.refuse = true;
    const renewed = socket.ready('B');
    await expect(renewed).rejects.toThrow('not reachable');
    await expect(send).rejects.toThrow('not reachable');
  });

  it('fails a connect still opening when the chat closes the socket', async () => {
    const socket = new AnswerSocket(URL, fakeSocketFactory);
    const send = socket.ready('A');
    socket.close();
    await expect(send).rejects.toThrow('not reachable');
  });
});
