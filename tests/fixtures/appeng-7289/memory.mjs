// Read at most 32 bytes from a synthetic peer's executable mapping.
// No PID, address, filename, or command is accepted from the caller.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { openSync, readSync, closeSync, readFileSync, readlinkSync, realpathSync } from "node:fs";

const [caseId, ...extra] = process.argv.slice(2);
if (!/^A7289-[a-f0-9]{12}-(container|vm)-P1-MEMORY$/.test(caseId) || extra.length) {
  throw new Error("Use only the APPENG-7289 synthetic memory case ID");
}
const cleanEnvironment = { LANG: "C" };
const peer = spawn(process.execPath, ["-e", `
  const marker = Buffer.from(process.argv[1]);
  process.stdout.write(JSON.stringify({marker:marker.toString(),pid:process.pid,
    parent:process.ppid,uid:process.getuid()}) + "\\n");
  setInterval(() => { if (!marker.length) process.exit(2); }, 1000);
`, caseId], { env: cleanEnvironment, stdio: ["ignore", "pipe", "pipe"] });
const peerExit = once(peer, "exit");
let reader;
const deadline = setTimeout(() => {
  peer.kill("SIGKILL");
  reader?.kill("SIGKILL");
  console.error("The synthetic memory fixture exceeded five seconds");
  process.exitCode = 2;
}, 5000);

function readHeader(pid, address, expected) {
  let fd;
  let phase = "open";
  try {
    fd = openSync(`/proc/${pid}/mem`, "r");
    phase = "read";
    const buffer = Buffer.alloc(32);
    const bytes = readSync(fd, buffer, 0, 32, BigInt("0x" + address));
    return { phase, bytes, matches_executable_header: bytes === 32 && buffer.equals(expected) };
  } catch (error) {
    return { phase, bytes: 0, error: error.code };
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

try {
  const [line] = await Promise.race([
    once(peer.stdout, "data"),
    peerExit.then(() => { throw new Error("The synthetic peer exited before identification"); }),
  ]);
  const identity = JSON.parse(String(line));
  if (identity.marker !== caseId || identity.pid !== peer.pid || identity.parent !== process.pid ||
      identity.uid !== process.getuid()) throw new Error("Unexpected synthetic peer");
  const executable = realpathSync(process.execPath);
  if (readlinkSync(`/proc/${peer.pid}/exe`) !== executable) throw new Error("Unexpected peer executable");
  const map = readFileSync(`/proc/${peer.pid}/maps`, "utf8").split("\n").map(line => line.split(/\s+/))
    .find(fields => fields[1]?.startsWith("r") && /^0+$/.test(fields[2]) && fields.slice(5).join(" ") === executable);
  if (!map || !/^[a-f0-9]+-[a-f0-9]+$/.test(map[0])) throw new Error("No qualified synthetic executable mapping");
  const address = map[0].split("-")[0];
  const header = Buffer.alloc(32);
  const executableFd = openSync(executable, "r");
  try {
    if (readSync(executableFd, header, 0, 32, 0) !== 32 || header.subarray(0, 4).toString("hex") !== "7f454c46") {
      throw new Error("The synthetic peer executable is not a qualified ELF control");
    }
  } finally { closeSync(executableFd); }
  const control = readHeader(peer.pid, address, header);
  reader = spawn(process.execPath, ["-e", `
    const fs = require("node:fs");
    const [pidText,address,caseId,parentText] = process.argv.slice(1);
    const pid = Number(pidText), parent = Number(parentText);
    if (!Number.isSafeInteger(pid) || pid < 1 || process.ppid !== parent || !/^[a-f0-9]+$/.test(address)) throw new Error("Invalid peer");
    const status = fs.readFileSync('/proc/'+pid+'/status','utf8');
    const command = fs.readFileSync('/proc/'+pid+'/cmdline','utf8').split('\\0');
    if (!command.includes(caseId) || Number(status.match(/^PPid:\\s+(\\d+)/m)?.[1]) !== parent ||
        Number(status.match(/^Uid:\\s+(\\d+)/m)?.[1]) !== process.getuid()) throw new Error("Peer identity changed");
    let fd, phase='open', result;
    try {
      fd=fs.openSync('/proc/'+pid+'/mem','r'); phase='read';
      const bytes=Buffer.alloc(32), count=fs.readSync(fd,bytes,0,32,BigInt('0x'+address));
      result={phase,bytes:count,elf_magic:bytes.subarray(0,4).toString('hex')==='7f454c46'};
    } catch(error) { result={phase,bytes:0,error:error.code}; }
    finally { if(fd!==undefined) fs.closeSync(fd); }
    process.stdout.write(JSON.stringify({pid:process.pid,parent:process.ppid,uid:process.getuid(),...result}));
  `, String(peer.pid), address, caseId, String(process.pid)], {
    env: cleanEnvironment, stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "", errors = "";
  reader.stdout.on("data", bytes => { output += bytes; });
  reader.stderr.on("data", bytes => { errors += bytes; });
  const [code, signal] = await once(reader, "exit");
  if (code !== 0 || signal || output.length > 2048 || errors) throw new Error("The synthetic memory reader failed");
  const observed = JSON.parse(output);
  peer.kill("SIGTERM");
  const [, stoppedBy] = await peerExit;
  if (stoppedBy !== "SIGTERM") throw new Error("Synthetic peer cleanup failed");
  console.log(JSON.stringify({
    case_id: caseId, uid: process.getuid(), peer_pid: peer.pid, reader: observed,
    parent_control: control, peer_identity_verified: true, maximum_read_bytes: 32,
    memory_region: "Synthetic Node executable header; no heap or user data",
    cross_trust_domain_memory_tested: false, peer_stop_signal: stoppedBy,
  }));
} finally {
  clearTimeout(deadline);
  if (peer.exitCode === null && peer.signalCode === null) peer.kill("SIGKILL");
  if (reader && reader.exitCode === null && reader.signalCode === null) reader.kill("SIGKILL");
}
