/** The rules tables from the server, fetched once, and reading spells with their help. */

import { api } from "./api.js";

let rules = null;

export async function fetchRules() {
  rules ??= await api("GET", "/api/rules/dnd5e");
  return rules;
}

/** Read "3 Fireball". The level may be left out for spells in the rules. */
function parseSpell(line) {
  const match = line.match(/^([0-9])[\s:.]+(.+)$/);
  if (match) return { name: match[2], level: Number(match[1]) };
  for (const { spellcasting } of Object.values(rules.classes)) {
    for (const [level, names] of (spellcasting?.spells ?? []).entries()) {
      const name = names.find((item) => item.toLowerCase() === line.toLowerCase());
      if (name) return { name, level };
    }
  }
  throw new Error(`Write the spell level first, such as “3 ${line}”. Cantrips are level 0.`);
}

/** The lines of a text field, without empty ones. */
export function toLines(text) {
  return text.split("\n").map((line) => line.trim()).filter(Boolean);
}

/** Read one spell per line. Call fetchRules first. */
export function parseSpells(text) {
  return toLines(text).map(parseSpell);
}
