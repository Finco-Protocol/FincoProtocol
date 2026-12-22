// B1a: the one number in the header (pure). Every change is counted once, wherever its editor is.
//
// Most editors stage into the shared pending changes AND report their own dirty count to the leave guard. The number is the
// shared list plus what lies outside it: editors with their own server writer, and forms that are finished on their own page.

const OUTSIDE_LIST = new Set(["workspace-drafts", "run"]);

/** True for a dirty key whose changes are already in the shared list. `profileStaged` / `contractsStaged`: the list holds their document. */
export function inSharedList(key: string, staged: { profile: boolean; contracts: boolean }): boolean {
  if (key === "sheet-debt-investors") return false;
  if (key === "capex-profile") return staged.profile;
  if (key === "revenue-ppa") return staged.contracts;
  return key === "input-grid" || key === "opex-base" || key === "sheet-revenue" || key.startsWith("sheet-project_setup")
    || key.startsWith("sheet-debt") || key.startsWith("cost-lines-");
}

/** Changes outside the shared list, by dirty key. */
export function outsideList(breakdown: Readonly<Record<string, number>>, staged: { profile: boolean; contracts: boolean }): Array<{ key: string; count: number }> {
  return Object.entries(breakdown).filter(([key, count]) => count > 0 && !OUTSIDE_LIST.has(key) && !inSharedList(key, staged))
    .map(([key, count]) => ({ key, count }));
}

export const changeCount = (listed: number, breakdown: Readonly<Record<string, number>>, staged: { profile: boolean; contracts: boolean }): number =>
  outsideList(breakdown, staged).reduce((sum, e) => sum + e.count, listed);

/** Staged changes that no open editor reports (its page is closed). */
export function missingFromSections(listed: number, breakdown: Readonly<Record<string, number>>): number {
  const reported = Object.entries(breakdown).reduce((sum, [key, count]) => sum + (key !== "workspace-drafts" && inSharedList(key, { profile: true, contracts: true }) ? count : 0), 0);
  return Math.max(0, listed - reported);
}
