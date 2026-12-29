import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { register } from "node:module";
import { resolve } from "node:path";
import { beforeEach, test } from "node:test";
import { pathToFileURL } from "node:url";

// The project's own HTTP client, but its library is not installed here: requests are
// answered by the stand-ins below, whichever method of the client sends them.
const library = `export class Agent {}; export const fetch = (url, init) => globalThis.answer(url, init);`;
register(`data:text/javascript,${encodeURIComponent(`export const resolve = (name, context, next) =>
  name === "undici" ? { url: ${JSON.stringify(`data:text/javascript,${encodeURIComponent(library)}`)}, shortCircuit: true } : next(name, context);`)}`);
const load = (file) => import(pathToFileURL(resolve(file)));
const { bearerClient, fineractClient } = await load("src/http.mjs");
const { tasks } = await load("src/jobs/registration.mjs");

const CURP = "LOPA800101MDFRRN09";
let lead, document, claims, writes, recorded, clients, before, broken, others;

beforeEach(() => {
  lead = { id: randomUUID(), external_id: "opp-1", channel: "web", stage: "qualified", full_name: "Ana López García",
    phone: "+525512345678", email: null, national_id: CURP, requested_amount: "5000.00", currency: "USD", term_months: 12,
    productive_use: "A sewing machine" };
  document = { id: randomUUID(), kind: "curp", content_type: "image/png", check_result: "valid", checked_at: "2026-11-21T09:00:00Z",
    extracted: { curpClave: CURP, fullName: "Ana López García", issueDate: "2026-11-15" } };
  claims = [];
  writes = [];
  recorded = [];
  clients = [];
  others = null;
  before = () => {};
  broken = () => false;
});

const PRODUCT = { id: 7, shortName: "AGPL", currency: { code: "USD" }, minPrincipal: 1000, maxPrincipal: 100000,
  minNumberOfRepayments: 1, maxNumberOfRepayments: 60, repaymentFrequencyType: { id: 2 }, repaymentEvery: 1, interestRatePerPeriod: 2 };
const isHeld = () => claims.some((claim) => claim.held && claim !== others);

function los(method, path, body) {
  const [, id, rest = ""] = /^\/opportunities\/([^/]+)(.*)$/.exec(path) || [];
  if (id !== lead.id) return [404, { detail: "not found" }];
  if (method === "GET" && rest === "") return [200, lead];
  if (method === "GET" && rest === "/documents") return [200, { documents: document ? [document] : [] }];
  if (method === "GET" && rest === "/events") return [200, { events: [] }];
  if (method === "GET" && rest.endsWith("/content")) return [200, "an image"];
  if (method === "POST" && rest === "/registration/claim") {
    before();
    if (lead.stage !== "qualified") return [409, { detail: `this one is ${lead.stage}` }];
    claims.push({ id: randomUUID(), held: true });
    return [200, { claim_id: claims.at(-1).id, opportunity: lead }];
  }
  if (method === "DELETE" && rest.startsWith("/registration/claim/")) {
    const claim = claims.find((one) => rest.endsWith(`/${one.id}`));
    if (!claim) return [404, { detail: "no such claim" }];
    claim.held = false;
    return [200, lead];
  }
  if (method === "POST" && rest === "/registration") {
    recorded.push({ ...body, held: isHeld() });
    claims.forEach((claim) => { claim.held = false; });
    lead.stage = "registered";
    return [200, lead];
  }
  return [404, { detail: `unexpected ${method} ${path}` }];
}

function fineract(method, path, body) {
  if (method !== "GET") writes.push({ path, body, held: isHeld() });
  if (path === "/loanproducts") return [200, [PRODUCT]];
  if (path === "/loanproducts/7") return [200, PRODUCT];
  if (path.startsWith("/clients/external-id/")) return clients.length ? [200, clients[0]] : [404, {}];
  if (method === "POST" && path === "/clients") return [200, { clientId: 101 }];
  if (method === "POST" && path === "/loans") return [200, { loanId: 202 }];
  if (path.startsWith("/loans/external-id/")) return [404, {}];
  return [200, method === "GET" ? [] : { resourceId: 1 }];
}

globalThis.answer = async (address, { method = "GET", body } = {}) => {
  const { hostname, pathname } = new URL(address);
  let sent;
  try { sent = JSON.parse(body); } catch { sent = undefined; }
  const known = hostname === "los" ? los : fineract;
  const [status, reply] = broken(method, pathname, hostname) ? [500, { detail: "out of order" }] : known(method, pathname, sent);
  return new Response(JSON.stringify(structuredClone(reply)), { status });
};

/** The tasks as Conductor runs them: only JSON goes from one to the next, and an error ends the run. */
async function run(id = lead.id) {
  const context = { los: bearerClient("http://los", "token"), log() {},
    fineract: fineractClient("http://fineract", { username: "u", password: "p" }) };
  let state = { data: { opportunity_id: id } };
  for (const task of Object.values(tasks)) state = JSON.parse(JSON.stringify(await task(state, context)));
  return state;
}
const isGivenBack = () => assert.deepEqual([claims.length > 0, isHeld()], [true, false], "reserved, and given back");

test("reserved before anything is written", async () => {
  assert.equal((await run()).decision, "registered");
  assert.ok(writes.length >= 3);
  assert.deepEqual(writes.filter((one) => !one.held).map((one) => one.path), []);
  assert.deepEqual(recorded.map((one) => one.held), [true]);
});

test("an edit just before the reservation counts", async () => {
  before = () => { lead.requested_amount = "7000.00"; };
  assert.equal((await run()).decision, "registered");
  assert.equal(writes.find((one) => one.path === "/loans").body.principal, 7000);
  assert.equal(recorded[0].compared.requested_amount, "7000.00");
});

test("given back when the checks stop it", async () => {
  document.check_result = null;
  assert.equal((await run()).decision, "identity_not_checked");
  isGivenBack();
  document.check_result = "valid";
  lead.term_months = null;
  assert.equal((await run()).decision, "invalid");
  isGivenBack();
  assert.deepEqual(writes, []);
});

test("given back when Fineract does not fit", async () => {
  lead.currency = "MXN";
  assert.equal((await run()).decision, "invalid");
  isGivenBack();
  lead.currency = "USD";
  clients = [{ id: 9, accountNo: "C9", displayName: "Eva Ruiz", status: { code: "clientStatusType.active", value: "Active" } }];
  assert.equal((await run()).decision, "needs_review");
  isGivenBack();
  assert.deepEqual(writes, []);
});

test("given back when a read from the LOS fails", async () => {
  for (const end of ["/documents", "/events", "/content"]) {
    broken = (method, path) => method === "GET" && path.endsWith(end);
    await assert.rejects(run(), /answered 500/, end);
    isGivenBack();
  }
});

test("given back when Fineract fails", async () => {
  for (const failing of ["GET /loanproducts/7", "POST /clients", "POST /loans", "POST /loans/202/notes"]) {
    broken = (method, path, host) => host === "fineract" && `${method} ${path}` === failing;
    await assert.rejects(run(), /answered 500/, failing);
    isGivenBack();
  }
});

test("given back when it cannot be recorded", async () => {
  broken = (method, path) => method === "POST" && path.endsWith("/registration");
  await assert.rejects(run(), /answered 500/);
  isGivenBack();
});

test("the reservation of another run stays", async () => {
  others = { id: randomUUID(), held: true };
  claims.push(others);
  broken = (method, path) => method === "POST" && path === "/loans";
  await assert.rejects(run());
  assert.deepEqual([claims.length, isHeld(), others.held], [2, false, true]);
});

test("giving back fails", async () => {
  const gives = (method) => method === "DELETE";
  broken = gives;
  lead.currency = "MXN";
  const result = await run();
  assert.deepEqual([result.decision, result.reasons[0].code], ["invalid", "currency_not_offered"]);
  lead.currency = "USD";
  document.check_result = null;
  assert.equal((await run()).decision, "identity_not_checked");
  document.check_result = "valid";
  broken = (method, path) => gives(method) || (method === "POST" && path === "/loans");
  await assert.rejects(run(), /POST \/loans answered 500/);
  broken = (method, path) => gives(method) || path.endsWith("/events");
  await assert.rejects(run(), /events answered 500/);
});

test("refused opportunities are answered as before", async () => {
  lead.stage = "discarded";
  const early = await run();
  assert.deepEqual([early.decision, early.stage, early.externalId, early.reasons], ["not_qualified", "discarded", "opp-1", []]);
  lead.stage = "qualified";
  before = () => { lead.stage = "discarded"; }; // by the officer, a moment before
  const late = await run();
  assert.deepEqual([late.decision, late.stage, late.reasons], ["not_qualified", "discarded", []]);
  for (const id of [randomUUID(), "nonsense"]) {
    const unknown = await run(id);
    assert.deepEqual([unknown.decision, unknown.reasons[0].code], ["invalid", "unknown_opportunity"]);
  }
  assert.deepEqual([claims, writes, recorded], [[], [], []]);
});

test("a registration is the same as before", async () => {
  const result = await run();
  assert.deepEqual([result.decision, result.stage, result.externalId, result.clientId, result.loanId, result.reasons],
    ["registered", "registered", "opp-1", 101, 202, []]);
  assert.deepEqual([recorded[0].fineract_client_id, recorded[0].fineract_loan_id], [101, 202]);
  assert.deepEqual(recorded[0].compared, { national_id: CURP, full_name: "Ana López García", requested_amount: "5000.00",
    currency: "USD", term_months: 12 });
});
