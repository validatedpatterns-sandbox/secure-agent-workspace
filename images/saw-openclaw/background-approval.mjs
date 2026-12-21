import { randomUUID } from "node:crypto";
import { isDeepStrictEqual } from "node:util";

const PLUGIN = "saw-tool-gate";
const ID_PREFIX = "plugin:saw-background:";
const pending = new Map();
const operations = new WeakMap();
const cronOutcomes = new Map();

export function backgroundSource(context, run) {
  if ((context?.trigger !== "cron" && context?.trigger !== "event") ||
      !context.runId || run?.runId !== context.runId) return;
  return { trigger: context.trigger, runId: context.runId, jobId: context.sawJobId };
}

function configuredOwner(config, owner) {
  const gateway = config?.gateway;
  const proxy = gateway?.auth?.trustedProxy;
  if (gateway?.auth?.mode !== "trusted-proxy" || gateway.controlUi?.enabled === false) return;
  const users = proxy?.allowUsers;
  if (!Array.isArray(users)) return;
  if (proxy.userHeader === "x-forwarded-email" && users?.includes(owner.username)) {
    return owner.username;
  }
  if (proxy.userHeader === "x-saw-relay-identity") {
    return users?.find(user => user.startsWith(`${owner.subject}.`) &&
      /^[a-f0-9]{64}$/.test(user.slice(owner.subject.length + 1)));
  }
}

export function backgroundApprovalVisible(record, client) {
  if (!record.id.startsWith(ID_PREFIX)) return undefined;
  const binding = pending.get(record.id);
  if (!binding || !client || client.invalidated || client.internal?.syntheticClient ||
      client.authPolicy?.authMethod !== "trusted-proxy" || !client.browserOrigin ||
      client.connect?.client?.id !== "openclaw-control-ui" || !client.connect.device?.id ||
      !client.connect.scopes?.includes("operator.approvals")) return false;
  try {
    binding.assertCurrent();
    return binding.ownerRoute === client.authenticatedUserId &&
      configuredOwner(binding.getConfig(), binding.owner) === binding.ownerRoute;
  } catch {
    return false;
  }
}

export function takeBackgroundApprovalOutcome(jobId, sessionId) {
  const key = JSON.stringify([jobId, sessionId]);
  const outcome = cronOutcomes.get(key);
  cronOutcomes.delete(key);
  return outcome;
}

function rememberOutcome(jobId, sessionId, outcome) {
  if (!jobId || !sessionId) return;
  const key = JSON.stringify([jobId, sessionId]);
  if (cronOutcomes.get(key)?.blocked && !outcome.blocked) return;
  cronOutcomes.set(key, outcome);
  // Some scheduler exit paths do not finalize a session.
  setTimeout(() => {
    if (cronOutcomes.get(key) === outcome) cronOutcomes.delete(key);
  }, 300_000).unref();
}

function sourceLabel(source, name) {
  if (!source.jobId || (source.trigger === "event" && !name)) return `Event run ${source.runId}`;
  const title = typeof name === "string" ? name.replace(/[\p{C}]/gu, " ").slice(0, 60).trim() : "";
  return title ? `Job ${title} (${source.jobId})` : `Job ${source.jobId}`;
}

function failed(reason, message, params) {
  return { blocked: true, kind: "veto", deniedReason: reason, reason: message, params };
}

export async function requestBackgroundApproval(options, { run, assertRun, getContext, deliver }) {
  const { approval, baseParams, toolName, toolCallId, signal, ctx } = options;
  const source = backgroundSource(ctx, run);
  if (approval.pluginId !== PLUGIN || !approval.sawBackground || !source) return;
  const { owner, operation, isCurrent, recordRelease } = approval.sawBackground;
  const context = getContext?.();
  const getConfig = () => getContext?.()?.getRuntimeConfig();
  const manager = context?.pluginApprovalManager;
  const ownerRoute = configuredOwner(context?.getRuntimeConfig(), owner);
  const job = source.jobId ? context?.cron?.getJob(source.jobId) : undefined;
  const label = sourceLabel(source, job?.name);
  const expires = Math.min(Date.now() + 120_000, ctx.getRunAbortDeadlineAtMs?.() ?? Infinity);
  const deadline = performance.now() + Math.max(0, expires - Date.now());
  const fallback = `${label} needs approval for ${operation}. Open the workspace Control UI and request the operation in an interactive turn.`;
  const settle = (resolution, message, reason = "plugin-approval") => {
    if (approval.onResolution(resolution) !== true) {
      message = `${label} could not record the approval outcome. The operation was blocked.`;
      reason = "approval-audit-unavailable";
    }
    if (resolution !== "duplicate") rememberOutcome(source.jobId, ctx.sessionId, { summary: message, blocked: true });
    return failed(reason, message, baseParams);
  };
  if (ctx.sawCanCommit !== true || !manager || context.localEmbedded || !assertRun ||
      !toolCallId || !signal || !ownerRoute || typeof recordRelease !== "function") {
    return settle("unavailable", fallback, "plugin-approval-unavailable");
  }

  const params = structuredClone(baseParams);
  let prior = operations.get(run);
  if (!prior) {
    prior = [];
    operations.set(run, prior);
  }
  const duplicate = prior.find(entry => entry.toolName === toolName && isDeepStrictEqual(entry.params, params));
  if (duplicate) {
    return settle("duplicate", `${sourceLabel(source)} already requested ${operation}. ${duplicate.status}`);
  }
  const entry = { toolName, params, status: "Review the pending request in Approvals." };
  prior.push(entry);
  const assertCurrent = () => {
    signal.throwIfAborted();
    assertRun();
    if (!isCurrent() || getContext()?.pluginApprovalManager !== manager || configuredOwner(getConfig(), owner) !== ownerRoute) {
      throw new Error("Tool approval policy or owner changed");
    }
  };
  const complete = (resolution, status) => {
    entry.status = status;
    return settle(resolution, `${label}. ${operation}. ${status}`);
  };

  let record;
  const close = () => manager.forceDenyDetailed(record.id, "run-aborted", { kind: "system", id: null }, "cancelled");
  const closeOnAbort = () => {
    // The decision wait or timeout also observes a closed runtime.
    void close().catch(() => context.logGateway?.warn?.("Could not withdraw a background tool approval."));
  };
  try {
    assertCurrent();
    if (performance.now() >= deadline) return complete("timeout", "The approval expired. Start a new interactive request if the action is still needed.");
    const timeoutMs = Math.max(1, Math.floor(deadline - performance.now()));
    record = manager.create({
      pluginId: PLUGIN,
      title: "Approve a background operation",
      description: `${label}. ${operation}. Review in Approvals before ${new Date(expires).toISOString()}.`,
      severity: "warning",
      toolName,
      toolCallId,
      sessionKey: ctx.sessionKey,
      agentId: ctx.agentId,
      runId: source.runId,
      allowedDecisions: ["allow-once", "deny"],
    }, timeoutMs, `${ID_PREFIX}${randomUUID()}`);
    record.approvalSignals = [signal];
    record.approvalAuthority = () => {
      try {
        assertCurrent();
        return performance.now() < deadline;
      } catch {
        return false;
      }
    };
    pending.set(record.id, { owner, ownerRoute, getConfig, assertCurrent });
    await manager.register(record, timeoutMs);
    signal.addEventListener("abort", closeOnAbort, { once: true });
    if (signal.aborted) await close();
    let reply;
    await deliver({
      approvalKind: "plugin",
      manager,
      record,
      context,
      respond: (ok, result) => { if (ok) reply = result; },
      requireDeliveryRoute: false,
      deliverToApprovalClientsOnly: true,
      suppressDelivery: !context.getApprovalClientConnIds,
      getIosPushDelivery: () => undefined,
      twoPhase: false,
    });
    if (signal.aborted) return complete("cancelled", "The run was cancelled. The operation was blocked.");
    if (reply?.decision === "deny") return complete("deny", "The owner denied the request. The operation was blocked.");
    if (reply?.decision === null) return complete("timeout", "The approval expired. Start a new interactive request if the action is still needed.");
    if (reply?.decision !== "allow-once") {
      return complete("unavailable", fallback);
    }
    entry.status = "The owner approved the original call. Its execution is pending.";
    let used = false;
    const reportRelease = (outcome, reason) => {
      if (!recordRelease(outcome, reason)) {
        context.logGateway?.warn?.("Could not record a background tool release outcome.");
      }
    };
    const blockRelease = (reason, status) => {
      entry.status = status;
      rememberOutcome(source.jobId, ctx.sessionId, { summary: `${label}. ${operation}. ${status}`, blocked: true });
      reportRelease("blocked", reason);
    };
    return {
      blocked: false,
      params: structuredClone(params),
      approvalResolution: "allow-once",
      sawApproval: {
        dispatch(finalParams, invoke) {
          if (used) throw new Error("The background approval was already used");
          used = true;
          try {
            assertCurrent();
            if (!isDeepStrictEqual(params, finalParams)) {
              throw new Error("The approved operation or owner route changed");
            }
          } catch (error) {
            complete("cancelled", "The operation changed or the run ended. The operation was blocked.");
            throw error;
          }
          if (performance.now() >= deadline) {
            complete("timeout", "The approval expired before execution.");
            throw new Error("The background approval expired before execution");
          }
          if (approval.onResolution("allow-once") !== true) {
            blockRelease("approval-audit-unavailable", "The approval audit could not be written. The operation was blocked.");
            throw new Error(entry.status);
          }
          try {
            assertCurrent();
          } catch (error) {
            blockRelease(signal.aborted ? "cancelled" : "authority-changed",
              "The approval authority changed or the run ended. The operation was blocked.");
            throw error;
          }
          if (performance.now() >= deadline) {
            blockRelease("timeout", "The approval expired before execution.");
            throw new Error("The background approval expired before execution");
          }
          try {
            return invoke();
          } finally {
            entry.status = "The original call was released and cannot run again in this turn.";
            rememberOutcome(source.jobId, ctx.sessionId, { summary: `${label}. ${operation}. The owner allowed this call once.`, blocked: false });
            reportRelease("released");
          }
        },
        annotate(result) {
          if (!result || typeof result !== "object" || !Array.isArray(result.content)) return result;
          return { ...result, details: { ...result.details, sawApproval: "The owner allowed this call once." } };
        },
        cancel() {
          if (!used) {
            used = true;
            complete("cancelled", "The run stopped before the approved operation could execute.");
          }
        },
      },
    };
  } catch {
    return signal.aborted
      ? complete("cancelled", "The run was cancelled. The operation was blocked.")
      : complete("unavailable", fallback);
  } finally {
    signal.removeEventListener("abort", closeOnAbort);
    if (record) {
      pending.delete(record.id);
      if (record.resolvedAtMs === undefined) closeOnAbort();
    }
  }
}
