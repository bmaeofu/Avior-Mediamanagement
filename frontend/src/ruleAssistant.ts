import { previewRules, request } from "./api";
import type { FilmRule } from "./config";
import { t } from "./i18n";

export async function previewProposal(description: string) {
  const { rule } = await request<{ rule: FilmRule }>("/api/rules/suggest", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ description }),
  });
  const { events, rules } = await previewRules([{ ...rule, enabled: true }]);
  const result = rules[0];
  if (result?.error || result?.matches == null) {
    throw new Error(result?.error || t("Could not check the rule against the EPG."));
  }
  return { rule, events, matches: result.matches, examples: result.examples ?? [] };
}

// The current editor can contain unsaved IDs that the server has never seen.
export function draftRule(rule: FilmRule, existing: FilmRule[]): FilmRule {
  const ids = new Set(existing.map((entry) => entry.id));
  let id = rule.id;
  for (let suffix = 2; ids.has(id); suffix++) id = `${rule.id}-${suffix}`;
  return { ...rule, id, enabled: false };
}
