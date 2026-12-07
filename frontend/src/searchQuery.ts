/// The search syntax the backend uses, for the filters that run in the browser.
///
/// Everything's field is the model: whitespace separates terms that must all
/// match, `|` is an alternation, `!` excludes, quotes keep a phrase. The lists
/// filtered here (timers, timer plan) have no path, file time, or file name,
/// so `path:`, `dm:`, and `ext:` terms are ignored.
export interface SearchTerm {
  negate: boolean;
  alternatives: string[];
}
function searchForms(value: string): [string, string] {
  const lowered = value.toLowerCase();
  const short = lowered
    .replace(/ä/g, "a")
    .replace(/ö/g, "o")
    .replace(/ü/g, "u")
    .replace(/ß/g, "ss");
  const long = lowered
    .replace(/ä/g, "ae")
    .replace(/ö/g, "oe")
    .replace(/ü/g, "ue")
    .replace(/ß/g, "ss");
  return [short, long];
}

export function parseQuery(query: string): SearchTerm[] {
  const tokens: (string | null)[] = [];
  let current = "";
  let quoted = false;
  const push = () => {
    if (current) tokens.push(current);
    current = "";
  };
  for (const character of query) {
    if (character === '"') {
      quoted = !quoted;
      continue;
    }
    if (!quoted && character === "|") {
      push();
      tokens.push(null);
      continue;
    }
    if (/\s/.test(character) && !quoted) {
      push();
      continue;
    }
    current += character;
  }
  push();

  const groups: string[][] = [];
  let group: string[] = [];
  let pendingOr = false;
  for (const token of tokens) {
    if (token === null) {
      if (group.length) pendingOr = true;
      continue;
    }
    if (pendingOr && group.length) {
      group.push(token);
    } else {
      if (group.length) groups.push(group);
      group = [token];
    }
    pendingOr = false;
  }
  if (group.length) groups.push(group);

  return groups.flatMap((alternatives) => {
    const negate = alternatives[0].startsWith("!");
    const bodies = alternatives.map((part, index) =>
      index === 0 && negate ? part.slice(1) : part,
    );
    const usable = bodies
      .map((part) => part.trim().toLowerCase())
      .filter((part) =>
        part && !/^(?:path:|dm:|ext:|series:)/.test(part) && !part.startsWith("*."),
      );
    if (!usable.length) {
      return negate && bodies.every((part) => !part.trim())
        ? [{ negate, alternatives: [] }]
        : [];
    }
    return [{ negate, alternatives: usable }];
  });
}

const wildcardRegexes = new Map<string, RegExp>();

function wildcardRegex(term: string): RegExp {
  const cached = wildcardRegexes.get(term);
  if (cached) return cached;

  const characters = [...term];
  let pattern = "";
  for (let index = 0; index < characters.length; index += 1) {
    const character = characters[index];
    if (character === "*") {
      if (characters[index + 1] === "*") {
        pattern += ".*";
        index += 1;
      } else {
        pattern += "[^/\\\\]*";
      }
    } else if (character === "?") {
      pattern += "[^/\\\\]";
    } else {
      pattern += character.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }
  }

  if (wildcardRegexes.size >= 128) wildcardRegexes.clear();
  const regex = new RegExp(`^${pattern}$`, "u");
  wildcardRegexes.set(term, regex);
  return regex;
}

export function matchesParsedQuery(text: string, terms: SearchTerm[]): boolean {
  if (!terms.length) return true;
  const haystackForms = searchForms(text);
  return terms.every((term) => {
    const hit = term.alternatives.some((alternative) =>
      searchForms(alternative).some((form) =>
        form.includes("*") || form.includes("?")
          ? haystackForms.some((value) => wildcardRegex(form).test(value))
          : haystackForms.some((value) => value.includes(form)),
      ),
    );
    return hit !== term.negate;
  });
}

export function matchesQuery(text: string, query: string): boolean {
  return matchesParsedQuery(text, parseQuery(query));
}
