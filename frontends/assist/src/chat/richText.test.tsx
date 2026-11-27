// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { RichText } from './richText';

describe('RichText', () => {
  it('renders **bold** as a <strong> element', () => {
    const { container } = render(<RichText text="Refund of **$12.00** issued." />);
    const strong = container.querySelector('strong');
    expect(strong).not.toBeNull();
    expect(strong?.textContent).toBe('$12.00');
  });

  it('renders -/*/• lines as list items in a single list', () => {
    const { container } = render(<RichText text={'Findings:\n- one\n* two\n• three'} />);
    const lists = container.querySelectorAll('ul.rt-list');
    expect(lists).toHaveLength(1);
    expect(lists[0].querySelectorAll('li')).toHaveLength(3);
  });

  it('renders a pipe table as a table: header cells, body rows, bold inside a cell', () => {
    const text = [
      'The refund has been issued:',
      '| Field | Value |',
      '|---|---|',
      '| **Order** | 10473 |',
      '| **Amount** | $12.00 USD |',
      'Anything else?',
    ].join('\n');
    const { container } = render(<RichText text={text} />);
    const table = container.querySelector('table.rt-table');
    expect(table).not.toBeNull();
    expect([...table!.querySelectorAll('th')].map((th) => th.textContent)).toEqual([
      'Field',
      'Value',
    ]);
    const rows = table!.querySelectorAll('tbody tr');
    expect(rows).toHaveLength(2);
    expect(rows[0].querySelector('td strong')?.textContent).toBe('Order');
    expect(rows[1].querySelectorAll('td')[1].textContent).toBe('$12.00 USD');
    // No pipe or separator row is left as text.
    expect(container.textContent).not.toContain('|');
    expect(container.textContent).toContain('Anything else?');
  });

  it('keeps a line with pipes but no separator row as a paragraph', () => {
    const { container } = render(<RichText text={'| not | a table |\nplain'} />);
    expect(container.querySelector('table')).toBeNull();
    expect(container.textContent).toContain('| not | a table |');
  });

  it('pads a short body row to the header width', () => {
    const { container } = render(<RichText text={'| a | b |\n| --- | :-: |\n| only |'} />);
    const cellsInRow = container.querySelectorAll('tbody tr td');
    expect(cellsInRow).toHaveLength(2);
    expect(cellsInRow[1].textContent).toBe('');
  });

  it('renders a heading as a bold line without its hashes, and a rule as a rule', () => {
    const { container } = render(<RichText text={'### Refund issued\ndone\n---\nafter'} />);
    expect(container.querySelector('p.rt-h strong')?.textContent).toBe('Refund issued');
    expect(container.textContent).not.toContain('#');
    expect(container.querySelector('hr.rt-hr')).not.toBeNull();
    expect(container.querySelector('ul')).toBeNull();
  });

  it('keeps table cells as text, never HTML', () => {
    const { container } = render(
      <RichText text={'| a | b |\n|---|---|\n| <img src=x onerror="alert(1)"> | <b>hi</b> |'} />,
    );
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('td b')).toBeNull();
    expect(container.textContent).toContain('<img src=x onerror="alert(1)">');
  });

  it('renders `code` spans as <code>, text only, also inside bold-free bullets', () => {
    const { container } = render(
      <RichText text={'Refund ID: `94a6-0bcb` issued.\n- id `x**y**z` stays literal'} />,
    );
    const codes = [...container.querySelectorAll('code.rt-code')].map((c) => c.textContent);
    expect(codes).toEqual(['94a6-0bcb', 'x**y**z']);
    expect(container.textContent).not.toContain('`');
    expect(container.querySelector('code strong')).toBeNull();
  });
  it('leaves an unclosed backtick as literal text', () => {
    const { container } = render(<RichText text={'a `b and **c**'} />);
    expect(container.querySelector('code')).toBeNull();
    expect(container.textContent).toBe('a `b and c');
  });
  it('renders a long run of interior whitespace in linear time', () => {
    const text = [
      `a${' '.repeat(50000)}b`,
      `| x${' '.repeat(50000)}y |`,
      `**${'z'.repeat(50000)}`,
      `\`${'z'.repeat(50000)}`,
      `**${'a'.repeat(50000)}*`,
      '`'.repeat(50000),
      `- ${' '.repeat(50000)}x\ry`,
      `- ${' '.repeat(50000)}x\u2028y`,
    ].join('\n');
    const started = performance.now();
    const { container } = render(<RichText text={text} />);
    expect(performance.now() - started).toBeLessThan(1000);
    expect(container.textContent).toContain('b');
  });

  it('never emits HTML from the untrusted string (no injection)', () => {
    const { container } = render(
      <RichText text={'<img src=x onerror="alert(1)"> and <b>hi</b>'} />,
    );
    // The angle-bracket content must be literal text, not parsed into elements.
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('b')).toBeNull();
    expect(container.textContent).toContain('<img src=x onerror="alert(1)">');
    expect(container.textContent).toContain('<b>hi</b>');
  });
});
