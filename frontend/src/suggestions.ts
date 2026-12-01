// Suggestion lists must see every value: cutting them by alphabet before the
// operator types drops everything past the first screenful. On the decisions
// filter "Watzmann" sat at position 10 231 of 11 360 sorted values, so typing
// it offered nothing. The list is narrowed by the typed text instead, and an
// empty field offers nothing - clicking into a filled field must resume
// editing, not pop open the whole snapshot.
export function matchingSuggestions(
  values: readonly string[],
  needle: string,
  limit = 50,
): string[] {
  const text = needle.trim().toLowerCase();
  if (!text) return [];
  return values
    .filter((value) => value.toLowerCase().includes(text))
    .slice(0, limit);
}
