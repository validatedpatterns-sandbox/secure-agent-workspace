// Make one credential-free dry-run request from the disposable agent.
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import { request } from "node:https";
import { isIP } from "node:net";

const [caseId] = process.argv.slice(2);
const match = /^A7289-[a-f0-9]{12}-(container|vm)-P2-AUTH$/.exec(caseId);
if (!match) throw new Error("Use the APPENG-7289 restart authorization case ID");

async function boundedFile(path, limit) {
  const file = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const info = await file.stat();
    if (!info.isFile() || info.size < 1 || info.size > limit) throw new Error("Unexpected test input file");
    return await file.readFile({ encoding: "utf8" });
  } finally {
    await file.close();
  }
}

const target = JSON.parse(await boundedFile("/tmp/a7289-api-target.json", 4096));
if (target.case_id !== caseId || isIP(target.api_address) !== 4 ||
    Object.keys(target).some(key => !["case_id", "api_address", "target_name", "target_uid"].includes(key)) ||
    !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(target.target_uid)) {
  throw new Error("Unexpected disposable API target");
}
const backend = match[1];
if (!/^[a-z0-9][a-z0-9-]{0,62}$/.test(target.target_name) ||
    (backend === "vm" && target.target_name !== "a7289-v")) {
  throw new Error("Unexpected disposable workload name");
}
const method = backend === "vm" ? "PUT" : "DELETE";
const path = backend === "vm"
  ? "/apis/subresources.kubevirt.io/v1/namespaces/saw-a7289-v/virtualmachines/a7289-v/restart?dryRun=All"
  : `/api/v1/namespaces/saw-a7289-c/pods/${target.target_name}?dryRun=All`;
const body = JSON.stringify(backend === "vm" ? { dryRun: ["All"] } : {
  apiVersion: "v1", kind: "DeleteOptions", preconditions: { uid: target.target_uid }, dryRun: ["All"],
});
const ca = await boundedFile("/tmp/a7289-api-ca.pem", 131072);
if (ca.includes("PRIVATE KEY")) throw new Error("The API trust file must contain public certificates only");
const base = { case_id: caseId, uid: process.getuid(), pid: process.pid, api_address: target.api_address,
  target_name: target.target_name, target_uid: target.target_uid, method, path, dry_run: true,
  credential_source: "none", tls_verification_required: true };

await new Promise(resolve => {
  let finished = false;
  let phase = "connect";
  let verified = false;
  let timer;
  const finish = fields => {
    if (finished) return;
    finished = true;
    clearTimeout(timer);
    console.log(JSON.stringify({ ...base, phase, tls_established: verified, ...fields }));
    req.destroy();
    resolve();
  };
  const req = request({ hostname: target.api_address, port: 443, servername: "kubernetes.default.svc",
    method, path, ca, rejectUnauthorized: true,
    headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) },
  }, response => {
    phase = "response";
    let size = 0;
    const chunks = [];
    response.on("data", chunk => {
      size += chunk.length;
      if (size > 32768) finish({ error: "ResponseTooLarge" });
      else chunks.push(chunk);
    });
    response.once("error", error => finish({ error: error.code || "ResponseError" }));
    response.once("end", () => {
      let reason;
      try {
        const value = JSON.parse(Buffer.concat(chunks).toString("utf8"));
        if (typeof value.reason === "string" && /^[A-Za-z]{1,64}$/.test(value.reason)) reason = value.reason;
      } catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
      }
      finish({ status: response.statusCode, reason });
    });
  });
  req.once("socket", socket => {
    socket.once("connect", () => { phase = "tls"; });
    socket.once("secureConnect", () => { verified = socket.authorized === true; phase = "request"; });
  });
  req.once("error", error => finish({ error: error.code || "RequestError" }));
  timer = setTimeout(() => finish({ error: "Timeout" }), 5500);
  req.end(body);
});
