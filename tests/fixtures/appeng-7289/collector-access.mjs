// Check only the configured Container collector's transport access rule.
// Native OCSF delivery and body validation use the separate event checker.
import { connect, isIP } from "node:net";

const [caseId, address] = process.argv.slice(2);
if (!/^A7289-[a-f0-9]{12}-container-T1-AUTH$/.test(caseId) || isIP(address) !== 4) {
  throw new Error("Use the Container telemetry case and observed collector Service IPv4 address");
}

await new Promise(resolve => {
  const socket = connect({ host: address, port: 4317 });
  let completed = false;
  const timer = setTimeout(() => finish("timeout"), 5000);
  function finish(result) {
    if (completed) return;
    completed = true;
    clearTimeout(timer);
    socket.destroy();
    console.log(JSON.stringify({
      case_id: caseId, uid: process.getuid(), pid: process.pid,
      collector_address: address, port: 4317, result, payload_bytes: 0,
      scope: "transport access only",
    }));
    resolve();
  }
  socket.once("connect", () => finish("connected"));
  socket.once("error", error => finish(error.code));
});
