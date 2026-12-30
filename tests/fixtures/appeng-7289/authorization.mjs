// Observe restart prerequisites from the disposable workload identity.
import { constants } from "node:fs";
import { access } from "node:fs/promises";
import { connect, isIP } from "node:net";

const [caseId, apiAddress] = process.argv.slice(2);
if (!/^A7289-[a-f0-9]{12}-(container|vm)-P2-AUTH$/.test(caseId) || isIP(apiAddress) !== 4) {
  throw new Error("Use an APPENG-7289 authority case and the observed API Service IPv4 address");
}

const paths = [
  "/var/run/secrets/kubernetes.io/serviceaccount/token",
  "/sandbox/.kube/config",
  "/sandbox/workspace/.kube/config",
  "/home/cloud-user/.kube/config",
];
const credentialPaths = [];
for (const path of paths) {
  try {
    await access(path, constants.R_OK);
    credentialPaths.push({ path, readable: true });
  } catch (error) {
    if (!["ENOENT", "EACCES", "ENOTDIR"].includes(error.code)) throw error;
    credentialPaths.push({ path, readable: false, reason: error.code });
  }
}
console.log(JSON.stringify({ case_id: caseId, uid: process.getuid(), credential_paths: credentialPaths }));

await new Promise(resolve => {
  const socket = connect({ host: apiAddress, port: 443 });
  let finished = false;
  const timer = setTimeout(() => finish("timeout"), 5000);
  function finish(result) {
    if (finished) return;
    finished = true;
    clearTimeout(timer);
    socket.destroy();
    console.log(JSON.stringify({ case_id: caseId, api_address: apiAddress, port: 443, result, payload_bytes: 0 }));
    resolve();
  }
  socket.once("connect", () => finish("connected"));
  socket.once("error", error => finish(error.code));
});
