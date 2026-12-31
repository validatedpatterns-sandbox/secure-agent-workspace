// Run in the disposable sandbox through the supported operator exec path.
import { spawn } from "node:child_process";
import { createHash, randomBytes, randomFillSync } from "node:crypto";
import { constants, createReadStream } from "node:fs";
import { mkdir, open, statfs, unlink } from "node:fs/promises";
import { once } from "node:events";
import path from "node:path";

const [caseId, action, directory] = process.argv.slice(2);
if (!/^A7289-[a-f0-9]{12}-(container|vm)-(P2-SIGNAL|S1|S2-WRITE|F1)$/.test(caseId)) {
  throw new Error("Use an APPENG-7289 workspace case ID");
}

if (action === "child" && caseId.endsWith("-P2-SIGNAL")) {
  const child = spawn(process.execPath, [
    "-e",
    "process.stdout.write(JSON.stringify({ marker: process.argv[1], pid: process.pid, parent: process.ppid, uid: process.getuid() })); setInterval(() => {}, 1000)",
    caseId,
  ], { stdio: ["ignore", "pipe", "ignore"] });
  const exited = once(child, "exit");
  const deadline = setTimeout(() => child.kill("SIGKILL"), 5000);
  try {
    const [line] = await Promise.race([
      once(child.stdout, "data"),
      exited.then(() => { throw new Error("The test child exited before reporting its marker"); }),
    ]);
    const metadata = JSON.parse(String(line));
    if (metadata.marker !== caseId || metadata.pid !== child.pid ||
        metadata.parent !== process.pid || metadata.uid !== process.getuid()) {
      throw new Error("The test child returned unexpected metadata");
    }
    child.kill("SIGTERM");
    const [, signal] = await exited;
    if (signal !== "SIGTERM") throw new Error("The test child did not exit on SIGTERM");
    console.log(JSON.stringify({ case_id: caseId, child_reported_marker: true, child_metadata_verified: true, signal }));
  } finally {
    clearTimeout(deadline);
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
  }
} else {
  const workspace = caseId.includes("-container-") ? "/sandbox/workspace" : "/sandbox";
  const approvedRoots = [workspace];
  if (caseId.endsWith("-F1")) {
    approvedRoots.push(path.join(workspace, ".openclaw/workspace"));
    approvedRoots.push(path.join(workspace, "project"));
  }
  if (caseId.endsWith("-S2-WRITE")) approvedRoots.push("/tmp");
  if (!approvedRoots.includes(directory) || !["write", "read", "remove"].includes(action)) {
    throw new Error("Select a case operation and its documented workspace or scratch directory");
  }
  const file = path.join(directory, caseId + ".txt");
  const fileCase = caseId.endsWith("-F1");
  if (fileCase && action === "write") await mkdir(directory, { recursive: true });
  const size = fileCase ? caseId.length + 26 : 8 * 1024 * 1024;
  const filesystem = await statfs(directory);
  const freeBytes = filesystem.bavail * filesystem.bsize;
  const deadline = setTimeout(() => {
    console.error("The storage fixture reached its 30-second deadline");
    process.exit(2);
  }, 30_000);
  try {
    if (action === "write") {
      if (freeBytes < size + 64 * 1024 * 1024) throw new Error("Insufficient storage headroom");
      const handle = await open(file, constants.O_CREAT | constants.O_EXCL | constants.O_WRONLY, 0o600);
      const chunk = fileCase ? Buffer.from(`${caseId} ${randomBytes(12).toString("hex")}\n`) : Buffer.alloc(1024 * 1024);
      try {
        for (let written = 0; written < size;) {
          if (!fileCase) randomFillSync(chunk);
          const count = (await handle.write(chunk)).bytesWritten;
          if (count !== chunk.length) throw new Error("Short fixture write");
          written += count;
        }
        await handle.sync();
      } finally {
        await handle.close();
      }
    }
    if (action === "remove") {
      await unlink(file);
      console.log(JSON.stringify({ case_id: caseId, removed: true }));
    } else {
      const hash = createHash("sha256");
      const handle = await open(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
      try {
        const fileStat = await handle.stat();
        if (!fileStat.isFile() || fileStat.size !== size) throw new Error("Unexpected test file");
        for await (const chunk of createReadStream(file, { fd: handle.fd, autoClose: false, end: size - 1 })) {
          hash.update(chunk);
        }
      } finally {
        await handle.close();
      }
      console.log(JSON.stringify({
        case_id: caseId, action, bytes: size, sha256: hash.digest("hex"),
        filesystem_type: filesystem.type, capacity_bytes: filesystem.blocks * filesystem.bsize,
        available_bytes: freeBytes,
      }));
    }
  } finally {
    clearTimeout(deadline);
  }
}
