/** The rules tables from the server, fetched once, and reading spells with their help. */

import { api } from "./api.js";

let rules = null;

export async function fetchRules() {
  rules ??= await api("GET", "/api/rules/dnd5e");
  return rules;
}

export const ABILITIES = ["STR", "DEX", "CON", "INT", "WIS", "CHA"];
const STANDARD_ARRAY = [15, 14, 13, 12, 10, 8];
const BACKGROUND_SKILLS = 2;
export const POINT_BUY = { points: 27, min: 8, max: 15 };
const POINT_COSTS = { 8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 13: 5, 14: 7, 15: 9 };

/** The Standard Array for a class. The highest scores go to its main abilities and then
 *  Constitution. Call fetchRules first, here and below. */
export function standardArray(className) {
  const main = rules.classes[className].primary_abilities;
  const order = [...new Set([...main, "CON", "DEX", "WIS", "CHA", "INT", "STR"])];
  return Object.fromEntries(order.map((ability, index) => [ability, STANDARD_ARRAY[index]]));
}

/** As many of the class's skills as it may choose, those with the best abilities first. */
export function suggestSkills(className, abilities) {
  const { skill_count: count, skill_choices: choices } = rules.classes[className];
  const score = (skill) => abilities[rules.skills[skill]];
  return [...choices].sort((a, b) => score(b) - score(a)).slice(0, count);
}

export function skillHint(className) {
  const { skill_count: count, skill_choices: choices } = rules.classes[className];
  const all = choices.length === Object.keys(rules.skills).length;
  return `${className}: ${count} of ${all ? "any skills" : choices.join(", ")}, plus ${BACKGROUND_SKILLS} from your background.`;
}

/** How many of the chosen skills count as from the class, the species and the background. */
export function skillCount(className, species, chosen) {
  const { skill_count: count, skill_choices: choices } = rules.classes[className];
  const extra = rules.species[species]?.extra_skill ?? [];
  // Those the species could also give come last, so that they are the first left over.
  const fromClass = chosen
    .filter((skill) => choices.includes(skill))
    .sort((a, b) => extra.includes(a) - extra.includes(b));
  const left = [
    ...chosen.filter((skill) => !choices.includes(skill)),
    ...fromClass.slice(count),
  ];
  const fromSpecies = left.some((skill) => extra.includes(skill)) ? 1 : 0;
  const parts = [`Class ${Math.min(fromClass.length, count)}/${count}`];
  if (extra.length > 0) parts.push(`${species} ${fromSpecies}/1`);
  const background = left.length - fromSpecies;
  parts.push(`Background ${background}/${BACKGROUND_SKILLS}`);
  const isOver = background > BACKGROUND_SKILLS;
  return `Skills: ${parts.join(" · ")}${isOver ? " (more than the rules give)" : ""}`;
}

/** What the scores cost with Point Buy. Scores outside 8 to 15 cannot be bought. */
export function pointsSpent(scores) {
  return scores.reduce((sum, score) => sum + (POINT_COSTS[score] ?? 0), 0);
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
