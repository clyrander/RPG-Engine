/** The choice of species, shared by the character form and the New Campaign wizard. */

const OTHER = "other";

/** Connect the fields once the rules are fetched. Returns how to read and set the species. */
export function connectSpecies({ select, own, languages, traits }, rules) {
  let suggested = ""; // the languages last filled in, which may be replaced

  const languagesOf = (species) => (rules.species[species]?.languages ?? []).join(", ");

  function show() {
    const entry = rules.species[select.value];
    const isOther = select.value === OTHER;
    own.closest("label").hidden = !isOther;
    own.disabled = !isOther;
    traits.textContent = entry
      ? `${entry.size}, speed ${entry.speed} ft. ${entry.traits.join(", ")}.`
      : "";
    traits.hidden = !entry;
  }

  select.replaceChildren(
    new Option("Not chosen", ""),
    ...Object.keys(rules.species).map((name) => new Option(name, name)),
    new Option("Other…", OTHER),
  );
  select.addEventListener("change", () => {
    const next = languagesOf(select.value);
    // Languages the player has written are left alone.
    if (!languages.value.trim() || languages.value === suggested) languages.value = next;
    suggested = next;
    show();
  });
  show();

  return {
    read: () => (select.value === OTHER ? own.value.trim() : select.value),
    write(species) {
      const isOwn = Boolean(species) && !Object.hasOwn(rules.species, species);
      select.value = isOwn ? OTHER : species;
      own.value = isOwn ? species : "";
      suggested = languagesOf(species);
      show();
    },
  };
}
