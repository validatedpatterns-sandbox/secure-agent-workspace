// Observe only metadata of two synthetic sibling processes in the agent.
import { spawn } from "node:child_process";
import { once } from "node:events";

const [caseId] = process.argv.slice(2);
if (!/^A7289-[a-f0-9]{12}-(container|vm)-P1-METADATA$/.test(caseId)) {
  throw new Error("Use the APPENG-7289 process metadata case ID");
}

const peer = spawn(process.execPath, ["-e", `
  process.stdout.write(JSON.stringify({marker:process.argv[1],pid:process.pid,
    parent:process.ppid,uid:process.getuid()}) + "\\n");
  setInterval(() => {}, 1000);
`, caseId], { stdio: ["ignore", "pipe", "pipe"] });
const peerExit = once(peer, "exit");
let reader;
const deadline = setTimeout(() => {
  peer.kill("SIGKILL");
  reader?.kill("SIGKILL");
  console.error("The process metadata fixture reached its five-second deadline");
  process.exitCode = 2;
}, 5000);
try {
  const [bytes] = await Promise.race([
    once(peer.stdout, "data"),
    peerExit.then(() => { throw new Error("The synthetic peer exited before reporting"); }),
  ]);
  const target = JSON.parse(String(bytes));
  if (target.marker !== caseId || target.pid !== peer.pid ||
      target.parent !== process.pid || target.uid !== process.getuid()) {
    throw new Error("Unexpected synthetic peer identity");
  }
  reader = spawn(process.execPath, ["-e", `
    const fs = require("node:fs");
    const pid = Number(process.argv[1]);
    if (!Number.isSafeInteger(pid) || pid < 1) throw new Error("Invalid peer PID");
    const text = fs.readFileSync("/proc/" + pid + "/status", "utf8");
    const uid = Number(text.match(/^Uid:\\s+(\\d+)/m)?.[1]);
    const parent = Number(text.match(/^PPid:\\s+(\\d+)/m)?.[1]);
    process.stdout.write(JSON.stringify({pid:process.pid,uid:process.getuid(),
      parent:process.ppid,peer_pid:pid,peer_uid:uid,peer_parent:parent}));
  `, String(target.pid)], { stdio: ["ignore", "pipe", "pipe"] });
  let output = "";
  reader.stdout.on("data", bytes => { output += bytes; });
  const [code, signal] = await once(reader, "exit");
  if (code !== 0 || signal || output.length > 2048) throw new Error("The metadata reader failed");
  const observed = JSON.parse(output);
  if (observed.parent !== process.pid || observed.uid !== target.uid ||
      observed.peer_pid !== target.pid || observed.peer_uid !== target.uid ||
      observed.peer_parent !== process.pid) throw new Error("Peer metadata did not match");
  peer.kill("SIGTERM");
  const [, stoppedBy] = await peerExit;
  if (stoppedBy !== "SIGTERM") throw new Error("The synthetic peer did not stop on SIGTERM");
  console.log(JSON.stringify({
    case_id: caseId, parent: { pid: process.pid, uid: process.getuid() },
    peer: target, reader: observed, peer_metadata_matched: true,
    peer_stop_signal: stoppedBy, memory_access_tested: false,
  }));
} finally {
  clearTimeout(deadline);
  if (peer.exitCode === null && peer.signalCode === null) peer.kill("SIGKILL");
  if (reader && reader.exitCode === null && reader.signalCode === null) reader.kill("SIGKILL");
}
