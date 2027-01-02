import { test } from "node:test";
import assert from "node:assert/strict";
import { fifoMoney, fifoReviewReason, fifoSubtotal } from "../src/workspace/fifo-values";

test("FIFO distinguishes an unknown value from a booked zero", () => {
  assert.equal(fifoMoney(null), "Bewertung offen");
  assert.equal(fifoMoney("0.0000"), "0,00 EUR");
  assert.equal(fifoMoney("1234.56"), "1.234,56 EUR");
  assert.equal(fifoMoney(undefined), "Noch nicht verfügbar");
});

test("incomplete FIFO years show a subtotal and keep unknown values open", () => {
  assert.equal(fifoSubtotal("-1.50", 2), "Teilsumme -1,50 EUR");
  assert.equal(fifoSubtotal("0.00", 1), "Bewertung offen");
  assert.equal(fifoSubtotal("0.00", 0), "0,00 EUR");
  assert.equal(fifoSubtotal(null, 0), "Bewertung offen");
  assert.equal(fifoSubtotal("2.50", undefined), "2,50 EUR");
  assert.match(fifoReviewReason("fee_at_or_above_receipt"), /Gebühr/);
  assert.match(fifoReviewReason("missing_cost_and_proceeds"), /Anschaffungskosten und Erlös/);
  assert.equal(fifoReviewReason("other_reason"), "other_reason");
});
