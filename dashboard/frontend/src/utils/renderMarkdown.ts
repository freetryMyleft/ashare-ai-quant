/**
 * 纯 DOM 安全 Markdown 渲染器（零 innerHTML、零第三方依赖、防 XSS）。
 *
 * 支持：
 * - 块级：标题 (#~####)、GFM 表格（含对齐）、无序/有序列表、引用块、围栏代码块、分割线、段落
 * - 行内：行内代码、加粗 (**)、斜体 (*)、http/https 链接
 */

const HEADING_RE = /^(#{1,6})\s+(.+?)\s*#*\s*$/;
const HR_RE = /^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$/;
const FENCE_RE = /^\s*```([\w+-]*)\s*$/;
const BLOCKQUOTE_RE = /^\s*>\s?(.*)$/;
const UL_ITEM_RE = /^\s*[-*+]\s+(.*)$/;
const OL_ITEM_RE = /^\s*\d+\.\s+(.*)$/;
const TABLE_SEP_CELL_RE = /^:?-{2,}:?$/;
const SAFE_URL_RE = /^https?:\/\/[^\s<>"']+$/i;

type TextAlign = "left" | "center" | "right" | "";

function splitTableRow(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);

  const cells: string[] = [];
  let buf = "";
  let inCode = false;
  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i] ?? "";
    if (ch === "\\" && trimmed[i + 1] === "|") {
      buf += "|";
      i += 1;
      continue;
    }
    if (ch === "`") {
      inCode = !inCode;
      buf += ch;
      continue;
    }
    if (ch === "|" && !inCode) {
      cells.push(buf.trim());
      buf = "";
      continue;
    }
    buf += ch;
  }
  cells.push(buf.trim());
  return cells;
}

function parseTableAlignments(line: string): TextAlign[] | null {
  if (!line.includes("|") && !line.trim().startsWith("-")) return null;
  const cells = splitTableRow(line);
  if (cells.length === 0) return null;
  const aligns: TextAlign[] = [];
  for (const raw of cells) {
    const cell = raw.replace(/\s+/g, "");
    if (!TABLE_SEP_CELL_RE.test(cell)) return null;
    if (cell.startsWith(":") && cell.endsWith(":")) aligns.push("center");
    else if (cell.endsWith(":")) aligns.push("right");
    else aligns.push("left");
  }
  return aligns;
}

function isBlockStart(lines: readonly string[], index: number): boolean {
  const line = lines[index] ?? "";
  if (!line.trim()) return true;
  if (FENCE_RE.test(line)) return true;
  if (HEADING_RE.test(line)) return true;
  if (HR_RE.test(line)) return true;
  if (BLOCKQUOTE_RE.test(line)) return true;
  if (UL_ITEM_RE.test(line)) return true;
  if (OL_ITEM_RE.test(line)) return true;
  if (
    line.includes("|") &&
    index + 1 < lines.length &&
    parseTableAlignments(lines[index + 1] ?? "") !== null
  ) {
    return true;
  }
  return false;
}

function appendInline(parent: Node, text: string): void {
  let cursor = 0;
  const len = text.length;

  const pushPlain = (segment: string): void => {
    if (segment) parent.appendChild(document.createTextNode(segment));
  };

  while (cursor < len) {
    const ch = text[cursor] ?? "";

    // 行内代码 `...`
    if (ch === "`") {
      const end = text.indexOf("`", cursor + 1);
      if (end > cursor + 1) {
        const code = document.createElement("code");
        code.className = "ai-md-code";
        code.textContent = text.slice(cursor + 1, end);
        parent.appendChild(code);
        cursor = end + 1;
        continue;
      }
    }

    // 链接 [label](url)（仅放行 http/https）
    if (ch === "[") {
      const closeBracket = text.indexOf("]", cursor + 1);
      if (closeBracket > cursor + 1 && text[closeBracket + 1] === "(") {
        const closeParen = text.indexOf(")", closeBracket + 2);
        if (closeParen > closeBracket + 2) {
          const label = text.slice(cursor + 1, closeBracket);
          const url = text.slice(closeBracket + 2, closeParen).trim();
          if (SAFE_URL_RE.test(url)) {
            const link = document.createElement("a");
            link.className = "ai-md-link";
            link.href = url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            appendInline(link, label);
            parent.appendChild(link);
            cursor = closeParen + 1;
            continue;
          }
        }
      }
    }

    // 加粗 **...**
    if (ch === "*" && text[cursor + 1] === "*") {
      const end = text.indexOf("**", cursor + 2);
      if (end > cursor + 2) {
        const strong = document.createElement("strong");
        strong.className = "ai-md-strong";
        appendInline(strong, text.slice(cursor + 2, end));
        parent.appendChild(strong);
        cursor = end + 2;
        continue;
      }
    }

    // 加粗 __...__
    if (ch === "_" && text[cursor + 1] === "_") {
      const end = text.indexOf("__", cursor + 2);
      if (end > cursor + 2) {
        const strong = document.createElement("strong");
        strong.className = "ai-md-strong";
        appendInline(strong, text.slice(cursor + 2, end));
        parent.appendChild(strong);
        cursor = end + 2;
        continue;
      }
    }

    // 斜体 *...*（避免与加粗冲突）
    if (ch === "*" && text[cursor + 1] !== "*" && text[cursor + 1] !== " ") {
      const end = text.indexOf("*", cursor + 1);
      if (end > cursor + 1 && text[end - 1] !== " ") {
        const em = document.createElement("em");
        em.className = "ai-md-em";
        appendInline(em, text.slice(cursor + 1, end));
        parent.appendChild(em);
        cursor = end + 1;
        continue;
      }
    }

    // 扫描到下一个可能触发行内语法的字符
    let next = cursor + 1;
    while (next < len) {
      const nc = text[next] ?? "";
      if (nc === "`" || nc === "[" || nc === "*" || nc === "_") break;
      next += 1;
    }
    pushPlain(text.slice(cursor, next));
    cursor = next;
  }
}

export function renderMarkdownToFragment(markdown: string): DocumentFragment {
  const frag = document.createDocumentFragment();
  const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
  let i = 0;

  while (i < lines.length) {
    const line = lines[i] ?? "";

    // 空行跳过
    if (!line.trim()) {
      i += 1;
      continue;
    }

    // 围栏代码块
    const fenceMatch = FENCE_RE.exec(line);
    if (fenceMatch) {
      const lang = (fenceMatch[1] ?? "").trim();
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i] ?? "")) {
        codeLines.push(lines[i] ?? "");
        i += 1;
      }
      if (i < lines.length) i += 1;
      const pre = document.createElement("pre");
      pre.className = "ai-md-pre";
      const code = document.createElement("code");
      if (lang) code.dataset.lang = lang;
      code.textContent = codeLines.join("\n");
      pre.appendChild(code);
      frag.appendChild(pre);
      continue;
    }

    // 分割线
    if (HR_RE.test(line)) {
      const hr = document.createElement("hr");
      hr.className = "ai-md-hr";
      frag.appendChild(hr);
      i += 1;
      continue;
    }

    // 标题
    const headingMatch = HEADING_RE.exec(line);
    if (headingMatch) {
      const level = (headingMatch[1] ?? "##").length;
      const text = (headingMatch[2] ?? "").trim();
      const tag = level <= 2 ? "h3" : level === 3 ? "h4" : "h5";
      const cls = level <= 2 ? "ai-md-h2" : level === 3 ? "ai-md-h3" : "ai-md-h4";
      const el = document.createElement(tag);
      el.className = cls;
      appendInline(el, text);
      frag.appendChild(el);
      i += 1;
      continue;
    }

    // GFM 表格
    if (line.includes("|") && i + 1 < lines.length) {
      const aligns = parseTableAlignments(lines[i + 1] ?? "");
      if (aligns !== null) {
        const headerCells = splitTableRow(line);
        const colCount = Math.max(headerCells.length, aligns.length);
        const wrap = document.createElement("div");
        wrap.className = "ai-md-table-wrap";
        const table = document.createElement("table");
        table.className = "ai-md-table";

        const thead = document.createElement("thead");
        const headTr = document.createElement("tr");
        for (let c = 0; c < colCount; c += 1) {
          const th = document.createElement("th");
          const align = aligns[c] ?? "";
          if (align) th.style.textAlign = align;
          appendInline(th, headerCells[c] ?? "");
          headTr.appendChild(th);
        }
        thead.appendChild(headTr);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        i += 2;
        while (i < lines.length) {
          const rowLine = lines[i] ?? "";
          if (!rowLine.trim() || !rowLine.includes("|")) break;
          const rowCells = splitTableRow(rowLine);
          const tr = document.createElement("tr");
          for (let c = 0; c < colCount; c += 1) {
            const td = document.createElement("td");
            const align = aligns[c] ?? "";
            if (align) td.style.textAlign = align;
            appendInline(td, rowCells[c] ?? "");
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
          i += 1;
        }
        table.appendChild(tbody);
        wrap.appendChild(table);
        frag.appendChild(wrap);
        continue;
      }
    }

    // 引用块
    if (BLOCKQUOTE_RE.test(line)) {
      const quoteLines: string[] = [];
      while (i < lines.length) {
        const m = BLOCKQUOTE_RE.exec(lines[i] ?? "");
        if (!m) break;
        quoteLines.push(m[1] ?? "");
        i += 1;
      }
      const bq = document.createElement("blockquote");
      bq.className = "ai-md-quote";
      bq.appendChild(renderMarkdownToFragment(quoteLines.join("\n")));
      frag.appendChild(bq);
      continue;
    }

    // 无序列表
    if (UL_ITEM_RE.test(line)) {
      const ul = document.createElement("ul");
      ul.className = "ai-md-list";
      while (i < lines.length) {
        const m = UL_ITEM_RE.exec(lines[i] ?? "");
        if (!m) break;
        const li = document.createElement("li");
        appendInline(li, m[1] ?? "");
        ul.appendChild(li);
        i += 1;
      }
      frag.appendChild(ul);
      continue;
    }

    // 有序列表
    if (OL_ITEM_RE.test(line)) {
      const ol = document.createElement("ol");
      ol.className = "ai-md-list";
      while (i < lines.length) {
        const m = OL_ITEM_RE.exec(lines[i] ?? "");
        if (!m) break;
        const li = document.createElement("li");
        appendInline(li, m[1] ?? "");
        ol.appendChild(li);
        i += 1;
      }
      frag.appendChild(ol);
      continue;
    }

    // 普通段落
    const paraLines: string[] = [line];
    i += 1;
    while (i < lines.length && !isBlockStart(lines, i)) {
      paraLines.push(lines[i] ?? "");
      i += 1;
    }
    const p = document.createElement("p");
    p.className = "ai-md-p";
    paraLines.forEach((pLine, idx) => {
      if (idx > 0) p.appendChild(document.createElement("br"));
      appendInline(p, pLine);
    });
    frag.appendChild(p);
  }

  return frag;
}
