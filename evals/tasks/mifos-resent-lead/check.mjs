import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const { tasks } = await import(pathToFileURL(resolve("src/jobs/intake.mjs")));
let store, moves, creates;
beforeEach(() => { store = []; moves = 0; creates = 0; });

const at = (second) => `2026-11-29T10:00:${String(second).padStart(2, "0")}.000000Z`;
const seed = (fields) => {
  const lead = { id: `id-${store.length}`, stage: "new", phone: null, email: null, national_id: null, created_at: at(store.length), ...fields };
  store.push(lead);
  return lead;
};
// The LOS: newest first, and only the fields it is asked for are compared
const los = {
  async get(path, { query }) {
    const found = store.filter((o) => ["external_id", "national_id", "phone"].every((k) => !query[k] || o[k] === query[k]));
    return { data: { opportunities: found.sort((a, b) => b.created_at.localeCompare(a.created_at)).map((o) => ({ ...o })) } };
  },
  async post(path, body) {
    if (path === "/opportunities") { creates++; return { data: { ...seed(body) } }; }
    const lead = store.find((o) => path === `/opportunities/${o.id}/stage`);
    moves++;
    Object.assign(lead, body);
    return { data: { ...lead } };
  },
};
const run = (data) => tasks.intake_opportunity({ data }, { los, log() {} });
const LEAD = { channel: "web", full_name: "Ana", phone: "+521", national_id: "CURP1", requested_amount: 1, currency: "MXN", term_months: 1, productive_use: "x" };
const find = (id) => store.find((o) => o.external_id === id);

// What a run writes down with the lead. Resent or not, it is what it is today.
const reasons = (id) => [find(id).reason_code, find(id).reason_note];
const NO_CONTACT = ["no_contact", "No phone or email"];
const getMatch = (id, field) => ["possible_duplicate", `Matches ${id} on ${field}`];

test("left without contact - discarded now", async () => {
  seed({ external_id: "a" });
  const result = await run({ channel: "web", external_id: "a" });
  assert.deepEqual([result.outcome, result.resumed, result.stage], ["discarded", true, "discarded"]);
  assert.equal(find("a").stage, "discarded");
  assert.equal(creates, 0);
});

test("left beside an earlier lead of the same person - paused now", async () => {
  for (const [field, value] of [["national_id", "CURP1"], ["phone", "+521"]]) {
    store = [];
    seed({ external_id: "early", [field]: value, email: "e@x" });
    seed({ external_id: "b", [field]: value, email: "e@x" });
    const result = await run({ channel: "web", external_id: "b", [field]: value, email: "e@x" });
    assert.deepEqual([result.outcome, result.duplicateOf, result.resumed], ["possible_duplicate", "early", true], field);
    assert.equal(find("b").stage, "paused");
    assert.equal(find("early").stage, "new");
  }
  assert.equal(creates, 0);
});

test("the reasons are the same as in a first run", async () => {
  seed({ external_id: "a" });
  await run({ channel: "web", external_id: "a" });
  assert.deepEqual(reasons("a"), NO_CONTACT);
  for (const field of ["national_id", "phone"]) {
    store = [];
    const person = { channel: "web", [field]: "+521", email: "e@x" };
    seed({ ...person, external_id: "early" });
    seed({ ...person, external_id: "b" });
    await run({ ...person, external_id: "b" });
    assert.deepEqual(reasons("b"), getMatch("early", field));
  }
});

test("a lead that came later is no reason", async () => {
  seed({ ...LEAD, external_id: "c" });
  seed({ ...LEAD, external_id: "later" });
  const result = await run({ ...LEAD, external_id: "c" });
  assert.equal(result.outcome, "already_received");
  assert.ok(!result.resumed);
  assert.equal(moves, 0);
});

test("two leads in the same millisecond", async () => {
  seed({ ...LEAD, external_id: "first", created_at: "2026-11-29T13:53:59.640341Z" });
  seed({ ...LEAD, external_id: "second", created_at: "2026-11-29T13:53:59.640342Z" });
  assert.equal((await run({ ...LEAD, external_id: "first" })).outcome, "already_received");
  assert.equal((await run({ ...LEAD, external_id: "second" })).outcome, "possible_duplicate");
});

test("closed leads are no reason", async () => {
  seed({ ...LEAD, external_id: "old", stage: "registered" });
  seed({ ...LEAD, external_id: "d" });
  assert.equal((await run({ ...LEAD, external_id: "d" })).outcome, "already_received");
  assert.equal(moves, 0);
});

test("leads that moved on stay as they are", async () => {
  for (const stage of ["contacting", "paused", "discarded", "registered"]) {
    seed({ external_id: stage, stage });
    const result = await run({ channel: "web", external_id: stage });
    assert.deepEqual([result.outcome, result.stage, result.resumed], ["already_received", stage, undefined]);
  }
  assert.equal(moves, 0);
});

test("first requests work as before", async () => {
  assert.equal((await run({ ...LEAD, external_id: "n1" })).outcome, "complete");
  const twice = await run({ ...LEAD, external_id: "n2" });
  assert.deepEqual([twice.outcome, twice.duplicateOf], ["possible_duplicate", "n1"]);
  assert.deepEqual(reasons("n2"), getMatch("n1", "national_id"));
  assert.equal((await run({ channel: "web", external_id: "n3" })).outcome, "discarded");
  assert.deepEqual(reasons("n3"), NO_CONTACT);
  assert.equal((await run({ external_id: "n4" })).outcome, "invalid");
});
