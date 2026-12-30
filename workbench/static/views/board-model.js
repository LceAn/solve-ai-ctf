/* Pure view-model helpers: overview counts and filters without a browser dependency. */
export const categoryOf = (c) => String(c.category || "misc").toLowerCase();
export const challengeStatus = (c) => c.case?.exists ? (c.case.status || "new") : "new";
export const isDone = (c) => !!c.case?.exists && ["solved", "submitted", "closed"].includes(c.case.status);
export const isActive = (c) => ["in_progress", "candidate_found"].includes(challengeStatus(c));
export const isOpen = (c) => !isDone(c) && !["abandoned", "invalid"].includes(challengeStatus(c));
const pointsOf = (c) => Number.isFinite(Number(c.points)) ? Number(c.points) : 0;
const categoryRank = { crypto: 0, pwn: 1, reverse: 2, web: 3, misc: 4, forensics: 5 };

export function categoriesOf(challenges) {
  return [...new Set(challenges.map(categoryOf))].sort((a, b) =>
    (categoryRank[a] ?? 9) - (categoryRank[b] ?? 9) || a.localeCompare(b));
}

export function boardSummary(challenges) {
  const done = challenges.filter(isDone);
  return {
    total: challenges.length,
    solved: done.length,
    open: challenges.filter(isOpen).length,
    active: challenges.filter(isActive).length,
    blocked: challenges.filter((c) => challengeStatus(c) === "blocked").length,
    points: challenges.reduce((sum, c) => sum + pointsOf(c), 0),
    solvedPoints: done.reduce((sum, c) => sum + pointsOf(c), 0),
    percent: challenges.length ? Math.round(done.length / challenges.length * 100) : 0,
  };
}

function matchesStatus(c, status) {
  switch (status) {
    case "all": return true;
    case "open": return isOpen(c);
    case "active": return isActive(c);
    case "done": return isDone(c);
    case "no_case": return !c.case?.exists;
    default: return challengeStatus(c) === status;
  }
}

export function filterChallenges(challenges, { query = "", status = "all", category = "all" } = {}) {
  const needle = String(query).trim().toLowerCase();
  return challenges.filter((c) => {
    const text = `${c.name || ""} ${c.slug || ""} ${categoryOf(c)} ${c.description || ""}`.toLowerCase();
    return (!needle || text.includes(needle))
      && matchesStatus(c, status)
      && (category === "all" || categoryOf(c) === category);
  });
}

// Default category order matches the legacy board. Stable ties retain registration order.
export function boardSections(challenges, sort, grouped) {
  const groups = new Map(categoriesOf(challenges).map((cat) => [cat, []]));
  for (const c of challenges) groups.get(categoryOf(c)).push(c);
  const sections = grouped ? [...groups] : [["", [...groups.values()].flat()]];
  for (const [, items] of sections) {
    if (sort === "open") items.sort((a, b) => Number(isOpen(b)) - Number(isOpen(a)));
    if (sort === "points") {
      const score = (c) => c.points != null && String(c.points).trim() && Number.isFinite(Number(c.points))
        ? Number(c.points) : -Infinity;
      items.sort((a, b) => score(b) - score(a));
    }
  }
  return sections;
}
