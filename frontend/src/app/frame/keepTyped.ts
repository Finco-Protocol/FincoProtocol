// B1a: the saved values moved while a form has typed ones (pure). Every typed value stays; a value that was not touched follows the
// saved one. `clashes` are the entries changed on both sides to different values: the user has to look at those before saving.
export type Values = Readonly<Record<string, string>>;

export function keepTyped(before: Values, typed: Values, saved: Values, same: (a: string, b: string) => boolean = (a, b) => a === b):
  { values: Record<string, string>; clashes: string[] } {
  const values: Record<string, string> = {};
  const clashes: string[] = [];
  for (const key of new Set([...Object.keys(saved), ...Object.keys(typed)])) {
    const mine = typed[key] ?? "", was = before[key] ?? "", now = saved[key] ?? "";
    if (mine === was) { if (key in saved) values[key] = now; continue; }
    values[key] = same(mine, now) ? now : mine;
    if (!same(now, was) && !same(mine, now)) clashes.push(key);
  }
  return { values, clashes };
}
