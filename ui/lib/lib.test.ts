import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { ageOn, day } from "./format.ts";
import { brokenCitations, citedIds, malformedCitations, parseLetter, uncitedEdits } from "./letter.ts";
import { segment } from "./marks.ts";

test("parseLetter keeps text and tags in order", () => {
  assert.deepEqual(parseLetter("Pain since Nov [F1], PT failed [F12]."), [
    { kind: "text", text: "Pain since Nov " },
    { kind: "cite", factId: "F1" },
    { kind: "text", text: ", PT failed " },
    { kind: "cite", factId: "F12" },
    { kind: "text", text: "." },
  ]);
  assert.deepEqual(parseLetter("no tags"), [{ kind: "text", text: "no tags" }]);
  assert.deepEqual(parseLetter(""), []);
});

test("citedIds lists each fact once, in first-mention order", () => {
  assert.deepEqual(citedIds("a [F2] b [F1] c [F2]"), ["F2", "F1"]);
});

// The same cases the API's parser is tested against (tests/test_nurse_api.py), so the screen and
// the API read every letter the same way.
const TAG_CASES: { text: string; cited: string[]; malformed: string[] }[] = JSON.parse(
  readFileSync(new URL("../../tests/fixtures/citation_tags.json", import.meta.url), "utf-8"),
).cases;

test("citation tags are read as the API reads them: one fact per tag", () => {
  assert.ok(TAG_CASES.length >= 20);
  for (const c of TAG_CASES) {
    assert.deepEqual(citedIds(c.text), c.cited, c.text);
    assert.deepEqual(malformedCitations(c.text), c.malformed, c.text);
    // nothing is lost or reordered when the letter is cut into parts
    const rebuilt = parseLetter(c.text)
      .map((p) => (p.kind === "cite" ? `[${p.factId}]` : p.text))
      .join("");
    assert.equal(rebuilt, c.text, c.text);
  }
});

test("a grouped tag is shown as written, not as a citation", () => {
  assert.deepEqual(parseLetter("Pain [F1, F999]. PT [F3] and [F6 more"), [
    { kind: "text", text: "Pain " },
    { kind: "malformed", text: "[F1, F999]" },
    { kind: "text", text: ". PT " },
    { kind: "cite", factId: "F3" },
    { kind: "text", text: " and " },
    { kind: "malformed", text: "[F6" },
    { kind: "text", text: " more" },
  ]);
});

test("brokenCitations names unknown and unverified facts", () => {
  const states = { F1: "verified", F2: "quote_mismatch" };
  assert.deepEqual(brokenCitations("x [F1] y [F2] z [F9]", states), ["F2", "F9"]);
});

test("segment cuts a note by fact spans and joins plain text", () => {
  const text = "ibuprofen 400 mg, no relief. Pain 7/10.";
  const segs = segment(text, [
    { factId: "F1", start: 0, end: 16 },
    { factId: "F2", start: 0, end: 27 },
    { factId: "F3", start: 34, end: 38 },
  ]);
  assert.deepEqual(segs.map((s) => [s.text, s.factIds]), [
    ["ibuprofen 400 mg", ["F1", "F2"]],
    [", no relief", ["F2"]],
    [". Pain ", []],
    ["7/10", ["F3"]],
    [".", []],
  ]);
  assert.equal(segs.map((s) => s.text).join(""), text);
});

test("segment ignores spans outside the text", () => {
  const segs = segment("short", [{ factId: "F1", start: 2, end: 99 }, { factId: "F2", start: 3, end: 3 }]);
  assert.deepEqual(segs.map((s) => s.text), ["short"]);
});

test("dates", () => {
  assert.equal(day("2026-02-23"), "23 Feb 2026");
  assert.equal(ageOn("1980-10-12", "2026-02-23"), 45);
  assert.equal(ageOn("1980-10-12", "2026-10-12"), 46);
});

test("uncitedEdits finds edited lines that cite nothing, not the drafted letter's own", () => {
  const original = "Request: MRI lumbar spine.\nPain since 11/24/25 [F1].\n";
  assert.deepEqual(uncitedEdits(original, original), []);
  assert.deepEqual(uncitedEdits(original, "Request: MRI lumbar spine.\nPain since 11/24/25.\n"),
    ["Pain since 11/24/25."]);
  assert.deepEqual(uncitedEdits(original, original + "\nShe saw a chiropractor [F2].\n"), []);
});
