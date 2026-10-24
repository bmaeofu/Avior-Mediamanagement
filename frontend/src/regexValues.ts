/**
 * Editing a regex made of alternatives as a list of values.
 *
 * A rule value such as `(?:doku|reportage|artenvielfalt)` is a list of words in
 * disguise; adding one should not require touching the pattern. The functions
 * here split an alternation into its top-level branches and join them back,
 * treating every branch as an opaque string so existing patterns survive
 * unchanged.
 */

/** Split on `|` at depth zero, respecting groups, classes and escapes. */
function splitTopLevel(value: string): string[] | null {
  const parts: string[] = [];
  let depth = 0;
  let inClass = false;
  let current = "";
  for (let index = 0; index < value.length; index += 1) {
    const character = value[index];
    if (character === "\\") {
      current += character + (value[index + 1] ?? "");
      index += 1;
      continue;
    }
    if (inClass) {
      if (character === "]") inClass = false;
      current += character;
      continue;
    }
    if (character === "[") {
      inClass = true;
      current += character;
      continue;
    }
    if (character === "(") depth += 1;
    if (character === ")") {
      depth -= 1;
      if (depth < 0) return null;
    }
    if (character === "|" && depth === 0) {
      parts.push(current);
      current = "";
      continue;
    }
    current += character;
  }
  if (depth !== 0 || inClass) return null;
  parts.push(current);
  return parts;
}

const WRAPPED = /^\(\?:([\s\S]*)\)$/;

/** The alternatives of a value, or null when it is not a plain alternation. */
export function regexAlternatives(value: string): string[] | null {
  const trimmed = value.trim();
  if (!trimmed) return [];
  const inner = WRAPPED.test(trimmed) ? trimmed.replace(WRAPPED, "$1") : trimmed;
  const parts = splitTopLevel(inner);
  if (parts === null) return null;
  // An empty branch matches everything; the editor must not create one.
  if (parts.some((part) => part.trim() === "")) return null;
  const trimmedParts = parts.map((part) => part.trim());
  // A single branch that already carries pattern syntax is a real expression,
  // not a list; rewriting it as "(?:...)" would hide what it does.
  if (trimmedParts.length === 1 && /[\\^$[\](){}*+?]/.test(trimmedParts[0])) return null;
  return trimmedParts;
}

export function joinRegexAlternatives(alternatives: string[]): string {
  const cleaned = alternatives.map((value) => value.trim()).filter(Boolean);
  if (!cleaned.length) return "";
  return `(?:${cleaned.join("|")})`;
}

/** Escape a literal so it can sit inside a pattern. */
export function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** A literal value as one alternative: optional word start, optional compounds. */
export function literalAlternative(value: string, wordStart: boolean, allowSuffix: boolean): string {
  const escaped = escapeRegex(value.trim());
  if (!escaped) return "";
  const start = wordStart ? "\\b" : "";
  const suffix = allowSuffix ? "\\w*" : "";
  return `${start}${escaped}${suffix}`;
}

/** Whether the pattern compiles; the reason when it does not. */
export function regexError(pattern: string): string | null {
  try {
    new RegExp(pattern, "i");
    return null;
  } catch (error) {
    return error instanceof Error ? error.message : String(error);
  }
}
