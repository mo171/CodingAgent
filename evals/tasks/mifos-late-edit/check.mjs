import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { resolve } from "node:path";
import { beforeEach, test } from "node:test";
import { pathToFileURL } from "node:url";

// The project's own HTTP client, but its library is not installed here: requests are
// answered by the stand-ins below.
const library = `export class Agent {}; export const fetch = (url, init) => globalThis.answer(url, init);`;
register(`data:text/javascript,${encodeURIComponent(`export const resolve = (name, context, next) =>
  name === "undici" ? { url: ${JSON.stringify(`data:text/javascript,${encodeURIComponent(library)}`)}, shortCircuit: true } : next(name, context);`)}`);
const load = (file) => import(pathToFileURL(resolve(file)));
const { bearerClient, fineractClient } = await load("src/http.mjs");
const { tasks } = await load("src/jobs/eligibility.mjs");

const READ = ["stage", "national_id", "full_name", "phone", "requested_amount", "currency", "term_months", "productive_use"];
const PRODUCT = { id: 7, shortName: "AGPL", currency: { code: "USD" }, minPrincipal: 1000, maxPrincipal: 100000,
  minNumberOfRepayments: 1, maxNumberOfRepayments: 60, repaymentFrequencyType: { id: 2 }, repaymentEvery: 1 };
let lead, moves, meanwhile, refusal;
beforeEach(() => {
  lead = { id: randomUUID(), external_id: "opp-1", stage: "qualifying", full_name: "Ana López García", phone: "+525512345678",
    national_id: "LOPA800101MDFRRN09", requested_amount: "5000.00", currency: "USD", term_months: 12, productive_use: "A sewing machine" };
  moves = [];
  meanwhile = () => {};
  refusal = null;
});

/** The LOS and Fineract. What happens meanwhile happens while Fineract is asked. */
function answer(method, path, body) {
  if (path === "/loanproducts") return [200, [PRODUCT]];
  if (path === "/loanproducts/7") { meanwhile(); return [200, PRODUCT]; }
  if (path.startsWith("/clients/external-id/")) return [404, {}];
  if (!path.startsWith(`/opportunities/${lead.id}`)) return [404, { detail: "not found" }];
  if (method === "GET") return [200, lead];
  moves.push(structuredClone(body));
  if (refusal) return [refusal, { detail: "refused" }];
  const changed = Object.entries(body.compared || {}).filter(([key, value]) => (lead[key] ?? null) !== value).map(([key]) => key);
  if (changed.length) return [409, { detail: `the opportunity's ${changed.join(" and ")} changed since it was read` }];
  Object.assign(lead, { stage: body.stage, reason_code: body.reason_code ?? null, reason_note: body.reason_note ?? null });
  return [200, lead];
}

globalThis.answer = async (address, { method = "GET", body } = {}) => {
  const [status, reply] = answer(method, new URL(address).pathname, body && JSON.parse(body));
  return new Response(JSON.stringify(reply), { status });
};

async function runConductor(input) {
  const context = { los: bearerClient("http://los", "token"), log() {},
    fineract: fineractClient("http://fineract", { username: "u", password: "p" }) };
  let state = { data: input };
  for (const task of Object.values(tasks)) state = JSON.parse(JSON.stringify(await task(state, context)));
  return state;
}

/** The code of the jobs of a workflow, in their order. */
function readJobs(workflow) {
  const lines = readFileSync("../agentic-banking-openfn/openfn/project.yaml", "utf8").split(/\r?\n/);
  const start = lines.indexOf(`  ${workflow}:`);
  const end = lines.findIndex((line, at) => at > start && /^ {0,2}\S/.test(line));
  const jobs = [];
  let inside = false;
  for (const line of lines.slice(start + 1, end)) {
    if (/^ {8}body: \|/.test(line)) { jobs.push([]); inside = true; }
    else if (inside && (line.trim() === "" || line.startsWith(" ".repeat(10)))) jobs.at(-1).push(line.slice(10));
    else inside = false;
  }
  return jobs.map((job) => job.join("\n"));
}

/** The jobs as OpenFn runs them: each is a list of operations, and a request is one of them. */
async function runOpenFn(input) {
  const send = (method, path, body) => async (state) => {
    const [status, reply] = answer(method, new URL(path, "http://any").pathname, body && JSON.parse(JSON.stringify(body)));
    const data = structuredClone(reply);
    if (status >= 400) throw Object.assign(new Error(`${method} ${path} answered ${status}`), { statusCode: status, body: data });
    return { ...state, data, response: { statusCode: status } };
  };
  let state = { data: input };
  for (const job of readJobs("opportunity-eligibility")) {
    const operations = [];
    const tools = { fn: (operation) => { operations.push(operation); }, get: (path) => send("GET", path),
      post: (path, body) => send("POST", path, body), console: { log() {}, error() {}, warn() {} } };
    new Function(...Object.keys(tools), job)(...Object.values(tools));
    state = { ...state, configuration: { tenantId: "default", productId: 7, officeId: 1 } };
    for (const operation of operations) state = JSON.parse(JSON.stringify(await operation(state)));
  }
  return state;
}

for (const [engine, runIt] of [["conductor", runConductor], ["openfn", runOpenFn]]) {
  const run = () => runIt({ opportunity_id: lead.id });
  const isChanged = (result, stage, what) => {
    assert.deepEqual([result.decision, result.stage, result.opportunityId, result.externalId], ["changed", stage, lead.id, "opp-1"]);
    assert.deepEqual(result.reasons, [{ code: "changed", detail: `the opportunity's ${what} changed since it was read` }]);
    assert.equal(moves.length, 1, "asked once, and nothing else is tried");
  };

  test(`${engine}: every move carries what was read`, async () => {
    const read = Object.fromEntries(READ.map((key) => [key, lead[key]]));
    assert.equal((await run()).decision, "advance");
    assert.deepEqual(moves[0].compared, read);
    Object.assign(lead, { stage: "qualifying" });
    delete lead.currency; // empty, and not even mentioned
    assert.equal((await run()).decision, "not_eligible");
    assert.deepEqual([moves[1].stage, moves[1].compared], ["paused", { ...read, currency: null }]);
  });

  test(`${engine}: a late edit ends it as changed`, async () => {
    meanwhile = () => { lead.requested_amount = "150000.00"; };
    isChanged(await run(), "qualifying", "requested_amount");
    assert.equal(lead.stage, "qualifying");
    moves = [];
    Object.assign(lead, { requested_amount: "5000.00", currency: "EUR" }); // on its way to paused
    meanwhile = () => { lead.phone = "+525500000000"; };
    isChanged(await run(), "qualifying", "phone");
    assert.equal(lead.stage, "qualifying");
  });

  test(`${engine}: another run was faster`, async () => {
    meanwhile = () => { lead.stage = "documents"; };
    isChanged(await run(), "documents", "stage");
  });

  test(`${engine}: other errors still fail`, async () => {
    for (refusal of [403, 422, 500]) await assert.rejects(run(), new RegExp(`answered ${refusal}`));
    assert.equal(lead.stage, "qualifying");
  });

  test(`${engine}: other decisions stay`, async () => {
    const result = await run();
    assert.deepEqual([result.decision, result.stage, result.reasons, result.missing], ["advance", "documents", [], []]);
    assert.equal((await run()).decision, "not_qualifying");
    Object.assign(lead, { stage: "qualifying", requested_amount: "150000.00", term_months: 90 });
    const paused = await run();
    assert.deepEqual([paused.decision, paused.stage, lead.reason_code], ["not_eligible", "paused", "amount_out_of_range"]);
    assert.deepEqual(paused.reasons.map((one) => one.code), ["amount_out_of_range", "term_out_of_range"]);
    Object.assign(lead, { stage: "qualifying", phone: null });
    const open = await run();
    assert.deepEqual([open.decision, open.missing, lead.stage, moves.length], ["request_data", ["phone"], "qualifying", 2]);
    assert.equal((await runIt({ opportunity_id: "nonsense" })).decision, "invalid");
  });
}
