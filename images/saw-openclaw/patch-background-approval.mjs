// This carry targets the published 2026.11.8 npm artifact. The checksums pin
// the generated modules and the anchors identify the original source seams.
import { createHash } from "node:crypto";
import { copyFileSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = process.argv[2] ?? "/opt/openclaw/node_modules/openclaw";
const dist = join(root, "dist");
if (JSON.parse(readFileSync(join(root, "package.json"), "utf8")).version !== "2026.11.8") {
  throw new Error("The SAW background approval carry requires OpenClaw 2026.11.8");
}

const changes = new Map();
function patch(file, expected, replacements, imports = "") {
  const path = join(dist, file);
  let source = readFileSync(path, "utf8");
  if (createHash("sha256").update(source).digest("hex") !== expected) {
    throw new Error(`Unexpected OpenClaw artifact for the SAW approval carry: ${file}`);
  }
  for (const [before, after] of replacements) {
    const offset = source.indexOf(before);
    if (offset < 0 || source.indexOf(before, offset + before.length) >= 0) {
      throw new Error(`Expected one SAW approval patch site in ${file}`);
    }
    source = source.slice(0, offset) + after + source.slice(offset + before.length);
  }
  changes.set(path, imports + source);
}

// src/agents/agent-tools.assembly.ts
patch("agent-tools.async-b-kGzZ4n.mjs", "496629926de13b94964a8bd7a9ed31d6fef4eaae3668ae6201e8101ff974387c", [[
  "\t\ttrigger: e?.trigger,\n\t\tapprovalReviewerDeviceId: e?.approvalReviewerDeviceId,",
  "\t\ttrigger: e?.trigger,\n\t\tsawJobId: e?.jobId,\n\t\tapprovalReviewerDeviceId: e?.approvalReviewerDeviceId,",
]]);

// The approval policy sees host-owned run metadata. The wrapper consumes the
// approval after parameter finalization and all pre-dispatch guards.
patch("agent-tools.before-tool-call.wrapper-Dh3maIc2.mjs", "de74aaa6dfba2a259e59b1bf8abd522b2e68fe94b6d4edbae729f2cf59e1fd92", [
  ["\t\tconst buildToolContext = (n) => ({", `\t\tconst sawBackgroundSource = backgroundSource(e.ctx, getGatewayToolCallerIdentity()?.operationalRunInstance);
\t\tconst buildToolContext = (n) => ({
\t\t\t...(sawBackgroundSource ? { sawBackgroundSource } : {}),`],
  ["async function requestPluginToolApprovalDecision(e, t) {\n\tconst n = e.approval;", `async function requestPluginToolApprovalDecision(e, t) {
\tconst n = e.approval;
\tif (n.pluginId === "saw-tool-gate" && n.sawBackground) {
\t\tconst caller = getGatewayToolCallerIdentity();
\t\tconst result = await requestBackgroundApproval(e, {
\t\t\trun: caller?.operationalRunInstance,
\t\t\tassertRun: captureGatewayToolCallerAssertion(),
\t\t\tgetContext: caller?.gatewayContextResolver,
\t\t\tdeliver: handlePendingApprovalRequestWithDelivery,
\t\t});
\t\tif (result) {
\t\t\tif (result.approvalResolution) t();
\t\t\treturn result;
\t\t}
\t}`],
  ["\tif (e.approvalMode === \"defer\") return {", `\tif (t.pluginId === "saw-tool-gate" && t.sawBackground && e.approvalMode && e.approvalMode !== "request") {
\t\tnotifyPluginApprovalResolution(t, "unavailable");
\t\treturn pluginApprovalFailure(n, "This tool cannot wait for background approval. Ask the workspace owner to request it in the Control UI.", "blocked");
\t}
\tif (e.approvalMode === "defer") return {`],
  ["\t\tlet T = g;\n\t\tlet E = false;", "\t\tlet T = g;\n\t\tlet E = false;\n\t\tlet sawApproval;"],
  ["\t\t\t\t\tT = n.approvalResolution ?? T;", "\t\t\t\t\tT = n.approvalResolution ?? T;\n\t\t\t\t\tsawApproval = n.sawApproval;"],
  ["\t\tif (T) D.approvalResolution = T;", "\t\tif (T) D.approvalResolution = T;\n\t\tif (sawApproval) D.sawApproval = sawApproval;"],
  ["\t\t\t\t\t\ttoolOwnerPluginId: c\n\t\t\t\t\t} : c ? { toolOwnerPluginId: c } : void 0,",
    "\t\t\t\t\t\ttoolOwnerPluginId: c,\n\t\t\t\t\t\tsawCanCommit: true\n\t\t\t\t\t} : c ? { toolOwnerPluginId: c } : void 0,"],
  ["\t\t\tlet D;\n\t\t\ttry {\n\t\t\t\tp?.throwIfAborted();", `\t\t\ttry {
\t\t\tlet D;
\t\t\ttry {
\t\t\t\tp?.throwIfAborted();`],
  ["\t\t\t\t\t\t\treturn r(...a);", "\t\t\t\t\t\t\tif (E.sawApproval) return E.sawApproval.dispatch(D, () => r(...a));\n\t\t\t\t\t\t\treturn r(...a);"],
  ["\t\t\t\treturn E.loopWarning ? appendToolLoopWarning(t, E.loopWarning) : t;", `\t\t\t\tconst result = E.sawApproval ? E.sawApproval.annotate(t) : t;
\t\t\t\treturn E.loopWarning ? appendToolLoopWarning(result, E.loopWarning) : result;`],
  ["\t\t\t\tj?.close(N);\n\t\t\t}\n\t\t}\n\t};", `\t\t\t\tj?.close(N);
\t\t\t}
\t\t\t} finally {
\t\t\t\tE.sawApproval?.cancel();
\t\t\t}
\t\t}
\t};`],
], `import { backgroundSource, requestBackgroundApproval } from "./saw-background-approval.mjs";
import { t as handlePendingApprovalRequestWithDelivery } from "./approval-request-delivery-2N7Slhd-.mjs";
`);

// This is the common guard for approval broadcasts, list, and resolve. Put
// the narrower owner binding before the normal administrator and device rules.
patch("approval-record-lookup-mkMfll81.mjs", "0b127752db741b95bf425c2f2e6427634b80147bd232d83966715c4e58ec5536", [[
  "function isApprovalRecordVisibleToClient(e) {",
  `function isApprovalRecordVisibleToClient(e) {
\tconst sawVisible = backgroundApprovalVisible(e.record, e.client);
\tif (sawVisible !== void 0) return sawVisible;`,
]], 'import { backgroundApprovalVisible } from "./saw-background-approval.mjs";\n');

// Keep model text from masking the approval outcome in scheduled run history.
patch("isolated-agent-D2zUISxk.mjs", "b912fc1b27d5a1d563908801aad72d34c2297072131e88ff3577abaabb3af646", [
  ["\tconst r = n.runResult;\n\tconst i = r.meta?.terminalReply?.disposition", `\tconst r = n.runResult;
\tconst sawOutcome = takeBackgroundApprovalOutcome(t.input.job.id, t.currentRunSessionId());
\tconst i = r.meta?.terminalReply?.disposition`],
  ["\t\t\treplyDisposition: i,\n\t\t\tdeliveryState: n?.deliveryState,", `\t\t\t...(sawOutcome ? { summary: sawOutcome.summary } : {}),
\t\t\t...(sawOutcome?.blocked ? { status: "error", error: sawOutcome.summary } : {}),
\t\t\treplyDisposition: i,
\t\t\tdeliveryState: n?.deliveryState,`],
], 'import { takeBackgroundApprovalOutcome } from "./saw-background-approval.mjs";\n');

// Verify every site before changing any file.
copyFileSync(new URL("./background-approval.mjs", import.meta.url), join(dist, "saw-background-approval.mjs"));
for (const [path, source] of changes) writeFileSync(path, source);
