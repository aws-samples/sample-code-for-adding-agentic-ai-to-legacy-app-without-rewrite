// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import type { ReactNode } from 'react';

/**
 * Render assistant text as safe React nodes — NOT HTML. The agent's output is untrusted, so we never
 * use dangerouslySetInnerHTML. We support only a small, safe subset of Markdown: **bold**, `code`,
 * `-`/`*`/`•` bullets, `#` headings (shown as bold lines), `---`/`***`/`___` rules, pipe tables,
 * and line breaks. Anything else renders as literal text.
 */
// One pass over the line: a bold run or a code span. Each alternative is a delimiter, a run of
// characters that can't be that delimiter, and the delimiter again, so a failed match stops at the
// next delimiter instead of backtracking.
const INLINE = /(\*\*[^*]+\*\*|`[^`]+`)/g;

function renderInline(line: string, keyBase: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  // split() with one capturing group puts every match at an odd index, and only matches there.
  line.split(INLINE).forEach((part, i) => {
    if (i % 2 === 1 && part.startsWith('**')) {
      nodes.push(<strong key={`${keyBase}-b${i}`}>{part.slice(2, -2)}</strong>);
    } else if (i % 2 === 1) {
      nodes.push(
        <code className="rt-code" key={`${keyBase}-c${i}`}>
          {part.slice(1, -1)}
        </code>,
      );
    } else if (part) {
      nodes.push(<span key={`${keyBase}-t${i}`}>{part}</span>);
    }
  });
  return nodes;
}

// The `s` flag lets `.` match \r and \u2028 too: without it `(.*)$` fails on them and the engine
// retries every split of the whitespace before it, which is quadratic.
const BULLET = /^\s*[-*•]\s+(.*)$/s;
const HEADING = /^\s{0,3}#{1,6}\s+/;
const RULE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
const SEPARATOR_CELL = /^:?-+:?$/;

// A table is a row of pipe-separated cells, a separator row (`|---|:--:|`), then its body rows. These
// are string checks, not one large regex: the text is untrusted, so nothing here may backtrack.
function isTableRow(row: string): boolean {
  const t = row.trim();
  return t.length > 1 && t.startsWith('|') && t.endsWith('|');
}

function cells(row: string): string[] {
  let t = row.trim();
  if (t.startsWith('|')) t = t.slice(1);
  if (t.endsWith('|')) t = t.slice(0, -1);
  return t.split('|').map((c) => c.trim());
}

function isSeparator(row: string): boolean {
  return row.includes('|') && cells(row).every((c) => SEPARATOR_CELL.test(c));
}

export function RichText({ text }: { text: string }) {
  // trimEnd, not /\s+$/: that regex is quadratic on a long run of interior whitespace.
  const lines = text.split('\n').map((raw) => raw.trimEnd());
  const out: ReactNode[] = [];
  let bullets: ReactNode[] = [];

  const flushBullets = (key: string) => {
    if (bullets.length > 0) {
      out.push(
        <ul className="rt-list" key={key}>
          {bullets}
        </ul>,
      );
      bullets = [];
    }
  };

  for (let idx = 0; idx < lines.length; idx++) {
    const line = lines[idx];
    const bullet = BULLET.exec(line);
    if (bullet && !RULE.test(line)) {
      bullets.push(<li key={`li-${idx}`}>{renderInline(bullet[1], `li-${idx}`)}</li>);
      continue;
    }
    flushBullets(`ul-${idx}`);

    if (isTableRow(line) && idx + 1 < lines.length && isSeparator(lines[idx + 1])) {
      const header = cells(line);
      const body: string[][] = [];
      let next = idx + 2;
      while (next < lines.length && isTableRow(lines[next])) {
        body.push(cells(lines[next]));
        next += 1;
      }
      out.push(
        <div className="rt-table-wrap" key={`table-${idx}`}>
          <table className="rt-table">
            <thead>
              <tr>
                {header.map((cell, c) => (
                  <th scope="col" key={`th-${idx}-${c}`}>
                    {renderInline(cell, `th-${idx}-${c}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {body.map((row, r) => (
                <tr key={`tr-${idx}-${r}`}>
                  {header.map((_, c) => (
                    <td key={`td-${idx}-${r}-${c}`}>
                      {renderInline(row[c] ?? '', `td-${idx}-${r}-${c}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      idx = next - 1;
      continue;
    }

    const heading = HEADING.exec(line);
    if (RULE.test(line)) {
      out.push(<hr className="rt-hr" key={`hr-${idx}`} />);
    } else if (heading) {
      out.push(
        <p className="rt-p rt-h" key={`h-${idx}`}>
          <strong>{renderInline(line.slice(heading[0].length).trim(), `h-${idx}`)}</strong>
        </p>,
      );
    } else if (line.trim() === '') {
      out.push(<div className="rt-gap" key={`gap-${idx}`} />);
    } else {
      out.push(
        <p className="rt-p" key={`p-${idx}`}>
          {renderInline(line, `p-${idx}`)}
        </p>,
      );
    }
  }
  flushBullets('ul-end');
  return <div className="rt">{out}</div>;
}
