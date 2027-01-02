import { test } from "node:test";
import assert from "node:assert/strict";
import { priorFilingYears } from "../src/workspace/prior-filing-years";

test("prior filings retain existing years outside the current comparison", () => {
  const saved = [{ year: 2019 }, { year: 2025 }, { year: 2028 }];
  assert.deepEqual(priorFilingYears([2027, 2025, 2027], saved), [2019, 2025, 2027, 2028]);
  assert.deepEqual(priorFilingYears([], saved), [2019, 2025, 2028]);
  assert.deepEqual(priorFilingYears([2026, 2027], []), [2026, 2027]);
});

test("incomplete or ambiguous input offers no replacement for saved values", () => {
  assert.deepEqual(priorFilingYears([2027], undefined), []);
  assert.deepEqual(priorFilingYears(undefined, [{ year: 2021 }]), []);
  assert.deepEqual(priorFilingYears([2027], [{ year: 2021 }, { year: 2021 }]), []);
  assert.deepEqual(priorFilingYears([2027], [{}]), []);
  assert.deepEqual(priorFilingYears([], []), []);
});
