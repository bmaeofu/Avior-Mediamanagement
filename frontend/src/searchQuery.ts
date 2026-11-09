/// The search syntax the backend uses, for the filters that run in the browser.
///
/// Everything's field is the model: whitespace separates terms that must all
/// match, `|` is an alternation, `!` excludes, quotes keep a phrase. The lists
/// filtered here (timers, timer plan) carry no path, no file time and no file
/// name, so `path:`, `dm:` and `ext:` have nothing to match against - they are
/// ignored rather than silently matching everything.
export interface SearchTerm {
  negate: boolean;
  alternatives: string[];
}

export function parseQuery(query: string): SearchTerm[] {
  const terms: SearchTerm[] = [];
  let current = "";
  let quoted = false;
  const push = () => {
    if (!current) return;
    const negate = current.startsWith("!");
    const body = negate ? current.slice(1) : current;
    const alternatives = body
      .split("|")
      .map((part) => part.trim().toLowerCase())
      .filter(Boolean);
    if (negate || alternatives.length) {
      terms.push({ negate, alternatives });
    }
    current = "";
  };
  for (const character of query) {
    if (character === '"') {
      quoted = !quoted;
      continue;
    }
    if (/\s/.test(character) && !quoted) {
      push();
      continue;
    }
    current += character;
  }
  push();
  return terms;
}

export function matchesQuery(text: string, query: string): boolean {
  const terms = parseQuery(query);
  if (!terms.length) return true;
  const haystack = text.toLowerCase();
  return terms.every((term) => {
    const hit = term.alternatives.some((alternative) => haystack.includes(alternative));
    return hit !== term.negate;
  });
}
