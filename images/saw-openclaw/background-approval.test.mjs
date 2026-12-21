import assert from "node:assert/strict";
import { test } from "node:test";
import { backgroundApprovalVisible, requestBackgroundApproval, takeBackgroundApprovalOutcome } from "./background-approval.mjs";

function fixture({ trigger = "cron", route = true, audit = true } = {}) {
  const resolutions = [];
  const abort = new AbortController();
  const run = { runId: "run-1" };
  const owner = { username: "fixture-owner", subject: "subject-1" };
  const config = {
    gateway: {
      auth: {
        mode: route ? "trusted-proxy" : "token",
        trustedProxy: {
          userHeader: "x-forwarded-email",
          allowUsers: [owner.username],
          deviceAutoApprove: { enabled: true, scopes: ["operator.approvals"] },
        },
      },
    },
  };
  const client = {
    authPolicy: { authMethod: "trusted-proxy" },
    browserOrigin: { origin: "https://workspace.example.test" },
    authenticatedUserId: owner.username,
    connect: {
      client: { id: "openclaw-control-ui" },
      device: { id: "owner-device" },
      scopes: ["operator.approvals"],
    },
  };
  const registered = Promise.withResolvers();
  const decision = Promise.withResolvers();
  let record;
  let current = true;
  let deliveries = 0;
  const context = {
    getRuntimeConfig: () => config,
    getApprovalClientConnIds: () => new Set(),
    cron: { getJob: () => ({ name: "Fixture cleanup" }) },
    pluginApprovalManager: {
      create: (request, timeoutMs, id) => ({ id, request, timeoutMs }),
      async register() {},
      async forceDenyDetailed() { decision.resolve(null); },
    },
  };
  const options = {
    approval: {
      pluginId: "saw-tool-gate",
      sawBackground: { owner, operation: "fixture (increment)", isCurrent: () => current },
      onResolution: value => { resolutions.push(value); return audit; },
    },
    baseParams: { first: 1, second: 2 },
    toolName: "fixture",
    toolCallId: "call-1",
    signal: abort.signal,
    ctx: { trigger, runId: run.runId, sawJobId: "job-1", sessionId: "session-1", sawCanCommit: true },
  };
  const start = (changes = {}) => requestBackgroundApproval({ ...options, ...changes }, {
    run,
    assertRun: () => abort.signal.throwIfAborted(),
    getContext: () => context,
    async deliver(input) {
      deliveries += 1;
      record = input.record;
      assert.equal(input.requireDeliveryRoute, false);
      assert.equal(input.deliverToApprovalClientsOnly, true);
      registered.resolve();
      const result = await decision.promise;
      record.resolvedAtMs = Date.now();
      input.respond(true, { decision: result });
    },
  });
  return {
    start, registered: registered.promise, client, config, resolutions, options, abort,
    get record() { return record; },
    get deliveries() { return deliveries; },
    changePolicy: () => { current = false; },
    resolve: decision.resolve,
  };
}

test("a disconnected owner can reconnect and release exactly the held call", async () => {
  const probe = fixture();
  const result = probe.start();
  await probe.registered;
  const record = probe.record;
  assert.deepEqual(record.request.allowedDecisions, ["allow-once", "deny"]);
  assert.match(record.request.description, /Fixture cleanup \(job-1\).*fixture.*Approvals/);
  assert.ok(record.timeoutMs <= 120_000);
  assert.equal(backgroundApprovalVisible(record, probe.client), true);
  assert.equal(backgroundApprovalVisible(record, { ...probe.client, authenticatedUserId: "other" }), false);
  assert.equal(backgroundApprovalVisible(record, { ...probe.client, authPolicy: { authMethod: "password" } }), false);
  assert.equal(backgroundApprovalVisible(record, { ...probe.client, internal: { syntheticClient: true } }), false);
  assert.equal(backgroundApprovalVisible(record, { ...probe.client, browserOrigin: undefined }), false);
  assert.equal(backgroundApprovalVisible({ id: `${record.id}-stale` }, probe.client), false);
  assert.deepEqual(probe.resolutions, []);
  const duplicate = await probe.start({ toolCallId: "call-2", baseParams: { second: 2, first: 1 } });
  assert.equal(duplicate.blocked, true);
  assert.equal(probe.deliveries, 1);
  probe.resolve("allow-once");
  probe.resolve("deny");
  const approved = await result;
  assert.equal(approved.blocked, false);
  assert.deepEqual(probe.resolutions, ["duplicate"]);
  approved.sawApproval.commit(approved.params);
  assert.throws(() => approved.sawApproval.commit(approved.params), /already used/);
  assert.deepEqual(probe.resolutions, ["duplicate", "allow-once"]);
  assert.equal(takeBackgroundApprovalOutcome("job-1", "session-1").blocked, false);
  assert.equal(backgroundApprovalVisible(record, probe.client), false);
});

for (const [name, decision, resolution] of [
  ["denial", "deny", "deny"],
  ["expiry", null, "timeout"],
  ["an unsupported decision", "allow-always", "unavailable"],
]) {
  test(`${name} closes the event operation`, async () => {
    const probe = fixture({ trigger: "event" });
    const result = probe.start({ ctx: { ...probe.options.ctx, sawJobId: undefined } });
    await probe.registered;
    assert.match(probe.record.request.description, /Event run run-1/);
    probe.resolve(decision);
    assert.equal((await result).blocked, true);
    assert.deepEqual(probe.resolutions, [resolution]);
  });
}

test("run cancellation withdraws the approval", async () => {
  const probe = fixture();
  const result = probe.start();
  await probe.registered;
  probe.abort.abort();
  assert.match((await result).reason, /cancelled/);
  assert.deepEqual(probe.resolutions, ["cancelled"]);
  assert.equal(backgroundApprovalVisible(probe.record, probe.client), false);
});

test("a missing owner route calls for an interactive request", async () => {
  const probe = fixture({ route: false });
  const outcome = await probe.start();
  assert.match(outcome.reason, /interactive turn/);
  assert.deepEqual(probe.resolutions, ["unavailable"]);
  assert.equal(probe.deliveries, 0);
});

test("a tool path without the dispatch guard cannot receive a background approval", async () => {
  const probe = fixture();
  const outcome = await probe.start({ ctx: { ...probe.options.ctx, sawCanCommit: undefined } });
  assert.equal(outcome.blocked, true);
  assert.deepEqual(probe.resolutions, ["unavailable"]);
  assert.equal(probe.deliveries, 0);
});

for (const [name, change, expected] of [
  ["changed policy", probe => probe.changePolicy(), /changed/],
  ["changed owner", probe => { probe.config.gateway.auth.trustedProxy.allowUsers = ["another-owner"]; }, /changed/],
  ["changed arguments", (_probe, result) => { result.params = { first: 2 }; }, /changed/],
  ["arguments edited in place", (_probe, result) => { result.params.first = 2; }, /changed/],
  ["cancelled run", probe => probe.abort.abort(new Error("cancelled")), /cancelled/],
]) {
  test(`dispatch blocks after ${name}`, async () => {
    const probe = fixture();
    const result = probe.start();
    await probe.registered;
    probe.resolve("allow-once");
    const approved = await result;
    change(probe, approved);
    assert.throws(() => approved.sawApproval.commit(approved.params), expected);
    assert.deepEqual(probe.resolutions, ["cancelled"]);
  });
}

test("the approved audit record must succeed before dispatch", async () => {
  const probe = fixture({ audit: false });
  const result = probe.start();
  await probe.registered;
  probe.resolve("allow-once");
  const approved = await result;
  assert.throws(() => approved.sawApproval.commit(approved.params), /audit could not be written/);
  assert.throws(() => approved.sawApproval.commit(approved.params), /already used/);
  assert.deepEqual(probe.resolutions, ["allow-once"]);
});
