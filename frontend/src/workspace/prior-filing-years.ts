/** A PUT replaces the full setting. A missing response cannot stand in for an empty one. */
export function priorFilingYears(
  comparisonYears: readonly number[] | undefined,
  declaredRows: readonly Record<string, unknown>[] | undefined
): number[] {
  if (!Array.isArray(comparisonYears) || !Array.isArray(declaredRows)) return [];
  const saved = declaredRows.map((row) => row.year);
  if (!saved.every(Number.isSafeInteger) || new Set(saved).size !== saved.length) return [];
  return [...new Set([...comparisonYears, ...saved])].filter(Number.isSafeInteger).sort((a, b) => a - b);
}
