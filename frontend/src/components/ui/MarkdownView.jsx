import React from 'react';

const TABLE_ROW_RE = /^\s*\|.*\|\s*$/;
const TABLE_DELIM_RE = /^\s*\|(?=.*-)[\s:|-]+\|\s*$/;

function isTableStart(lines, idx) {
  return (
    idx + 1 < lines.length &&
    TABLE_ROW_RE.test(lines[idx]) &&
    TABLE_DELIM_RE.test(lines[idx + 1])
  );
}

function renderInline(text, keyPrefix = '') {
  if (!text) return null;
  const parts = [];
  const tokenRe = /(`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)]+\)|\[Doc:\s*[^\]]+\]|\*\*[^*]+\*\*)/g;
  let lastIndex = 0;
  let match;
  let idx = 0;

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith('`') && token.endsWith('`')) {
      parts.push(<code key={`${keyPrefix}-c-${idx++}`}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith('**') && token.endsWith('**')) {
      parts.push(<strong key={`${keyPrefix}-b-${idx++}`}>{token.slice(2, -2)}</strong>);
    } else if (/^\[Doc:\s*/i.test(token)) {
      parts.push(
        <span key={`${keyPrefix}-doc-${idx++}`} className="md-doc-cite">
          {token.slice(1, -1)}
        </span>
      );
    } else if (token.startsWith('[')) {
      const m = /^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/.exec(token);
      if (m) {
        parts.push(
          <a key={`${keyPrefix}-a-${idx++}`} href={m[2]} target="_blank" rel="noreferrer">
            {m[1]}
          </a>
        );
      } else {
        parts.push(token);
      }
    }
    lastIndex = match.index + token.length;
  }

  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }
  return parts;
}

export const MarkdownView = React.memo(function MarkdownView({ content = '' }) {
  if (!content) return null;
  const lines = String(content).replace(/\r\n/g, '\n').split('\n');
  const blocks = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (line.trim().startsWith('```')) {
      const lang = line.trim().slice(3).trim();
      const codeLines = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i++;
      }
      blocks.push(
        <pre key={`pre-${i}`} data-lang={lang || undefined}>
          <code>{codeLines.join('\n')}</code>
        </pre>
      );
      i++;
      continue;
    }

    if (!line.trim()) {
      i++;
      continue;
    }

    if (line.startsWith('### ')) {
      blocks.push(<h3 key={`h3-${i}`}>{renderInline(line.slice(4), `h3-${i}`)}</h3>);
      i++;
      continue;
    }
    if (line.startsWith('## ')) {
      blocks.push(<h2 key={`h2-${i}`}>{renderInline(line.slice(3), `h2-${i}`)}</h2>);
      i++;
      continue;
    }
    if (line.startsWith('# ')) {
      blocks.push(<h1 key={`h1-${i}`}>{renderInline(line.slice(2), `h1-${i}`)}</h1>);
      i++;
      continue;
    }
    if (line.startsWith('> ')) {
      blocks.push(<blockquote key={`bq-${i}`}>{renderInline(line.slice(2), `bq-${i}`)}</blockquote>);
      i++;
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      const start = i;
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(
          <li key={`ul-${i}`}>{renderInline(lines[i].replace(/^\s*[-*]\s+/, ''), `ul-${i}`)}</li>
        );
        i++;
      }
      blocks.push(<ul key={`ulist-${start}`}>{items}</ul>);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      const start = i;
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(
          <li key={`ol-${i}`}>{renderInline(lines[i].replace(/^\s*\d+\.\s+/, ''), `ol-${i}`)}</li>
        );
        i++;
      }
      blocks.push(<ol key={`olist-${start}`}>{items}</ol>);
      continue;
    }

    if (isTableStart(lines, i)) {
      const splitRow = (row) =>
        row
          .trim()
          .replace(/^\|/, '')
          .replace(/\|$/, '')
          .split('|')
          .map((cell) => cell.trim());
      const headers = splitRow(line);
      const start = i;
      i += 2; // skip header + separator
      const rows = [];
      while (i < lines.length && TABLE_ROW_RE.test(lines[i])) {
        rows.push(splitRow(lines[i]));
        i++;
      }
      blocks.push(
        <div key={`tbl-wrap-${start}`} className="md-table-wrap">
          <table className="md-table">
            <thead>
              <tr>
                {headers.map((h, hIdx) => (
                  <th key={`th-${start}-${hIdx}`}>{renderInline(h, `th-${start}-${hIdx}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, rIdx) => (
                <tr key={`tr-${start}-${rIdx}`}>
                  {headers.map((_, cIdx) => (
                    <td key={`td-${start}-${rIdx}-${cIdx}`}>
                      {renderInline(r[cIdx] || '', `td-${start}-${rIdx}-${cIdx}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    const paraLines = [line];
    const start = i;
    i++;
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].startsWith('#') &&
      !lines[i].startsWith('>') &&
      !lines[i].trim().startsWith('```') &&
      !/^\s*([-*]|\d+\.)\s+/.test(lines[i]) &&
      !isTableStart(lines, i)
    ) {
      paraLines.push(lines[i]);
      i++;
    }
    blocks.push(<p key={`p-${start}`}>{renderInline(paraLines.join(' '), `p-${start}`)}</p>);
  }

  return <div className="md-body">{blocks}</div>;
});
