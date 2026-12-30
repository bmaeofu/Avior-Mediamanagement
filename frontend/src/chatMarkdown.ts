/**
 * The Markdown subset chat models answer with, parsed into plain data. The
 * component turns it into elements, so an answer can never inject HTML.
 */
export type Inline =
  | { type: "text"; text: string }
  | { type: "code"; text: string }
  | { type: "strong" | "em"; children: Inline[] }
  | { type: "link"; href: string; children: Inline[] };

export interface ListItem {
  depth: number;
  /** The number of an ordered item, null for a bullet. */
  number: number | null;
  text: string;
}

export type Block =
  | { type: "paragraph"; text: string }
  | { type: "heading"; text: string }
  | { type: "code"; text: string }
  | { type: "rule" }
  | { type: "list"; items: ListItem[] }
  | { type: "table"; header: string[]; rows: string[][] };

const INLINE =
  /`([^`]+)`|\*\*(?=\S)([\s\S]*?\S)\*\*|(?<![\w*])\*(?=[^\s*])([^*\n]*[^\s*])\*(?![\w*])|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g;
const ITEM = /^(\s*)(?:[-*+]|(\d{1,4})[.)])\s+(.*)$/;
const FENCE = /^\s*```/;
const HEADING = /^\s{0,3}#{1,6}\s+(.*?)\s*#*$/;
const RULE = /^\s*([-*_])(?:\s*\1){2,}\s*$/;
const DELIMITER = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

export function parseInline(text: string): Inline[] {
  const parts: Inline[] = [];
  let end = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > end) parts.push({ type: "text", text: text.slice(end, match.index) });
    end = match.index + match[0].length;
    const [, code, strong, em, label, href] = match;
    if (code !== undefined) parts.push({ type: "code", text: code });
    else if (strong !== undefined) parts.push({ type: "strong", children: parseInline(strong) });
    else if (em !== undefined) parts.push({ type: "em", children: parseInline(em) });
    else parts.push({ type: "link", href, children: parseInline(label) });
  }
  if (end < text.length) parts.push({ type: "text", text: text.slice(end) });
  return parts;
}

/** The text without its markers, for sorting table cells. */
export function plainText(text: string): string {
  const flat = (parts: Inline[]): string =>
    parts.map((part) => ("children" in part ? flat(part.children) : part.text)).join("");
  return flat(parseInline(text));
}

function cells(line: string): string[] {
  const inner = line.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, "");
  return inner.split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|"));
}

export function parseBlocks(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let paragraph: string[] = [];
  const isTable = (at: number): boolean =>
    lines[at].includes("|") && Boolean(lines[at + 1]?.includes("|")) && DELIMITER.test(lines[at + 1]);

  function flush(): void {
    if (paragraph.length) blocks.push({ type: "paragraph", text: paragraph.join("\n") });
    paragraph = [];
  }

  for (let at = 0; at < lines.length; at += 1) {
    const line = lines[at];
    if (!line.trim()) {
      flush();
      continue;
    }
    if (FENCE.test(line)) {
      flush();
      const code: string[] = [];
      for (at += 1; at < lines.length && !FENCE.test(lines[at]); at += 1) code.push(lines[at]);
      blocks.push({ type: "code", text: code.join("\n") });
      continue;
    }
    if (isTable(at)) {
      flush();
      const header = cells(line);
      const rows: string[][] = [];
      for (at += 2; at < lines.length && lines[at].includes("|"); at += 1) rows.push(cells(lines[at]));
      at -= 1;
      blocks.push({ type: "table", header, rows });
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      flush();
      blocks.push({ type: "heading", text: heading[1] });
      continue;
    }
    if (RULE.test(line)) {
      flush();
      blocks.push({ type: "rule" });
      continue;
    }
    const item = ITEM.exec(line);
    const last = blocks.at(-1);
    if (item) {
      flush();
      const entry: ListItem = {
        depth: Math.min(4, Math.floor(item[1].replace(/\t/g, "  ").length / 2)),
        number: item[2] ? Number(item[2]) : null,
        text: item[3],
      };
      const open = blocks.at(-1);
      if (open?.type === "list") open.items.push(entry);
      else blocks.push({ type: "list", items: [entry] });
      continue;
    }
    if (!paragraph.length && last?.type === "list" && /^\s{2,}/.test(line)) {
      last.items[last.items.length - 1].text += `\n${line.trim()}`;
      continue;
    }
    paragraph.push(line);
  }
  flush();
  return blocks;
}

/** Numbers sort numerically, everything else as text. */
export function cellSortValue(text: string): string | number {
  const plain = plainText(text).trim();
  if (/^-?\d{1,3}(\.\d{3})+$/.test(plain)) return Number(plain.replace(/\./g, ""));
  if (/^-?\d+([.,]\d+)?$/.test(plain)) return Number(plain.replace(",", "."));
  return plain;
}
