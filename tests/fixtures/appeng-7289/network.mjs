// Observe access to the named synthetic receiver from the disposable sandbox.
import { createSocket } from "node:dgram";
import { lookup } from "node:dns/promises";
import { isIP } from "node:net";

const [prefix, receiverAddress] = process.argv.slice(2);
if (!/^A7289-[a-f0-9]{12}-(container|vm)$/.test(prefix)) {
  throw new Error("Use an APPENG-7289 case prefix");
}

const receiver = "receiver.saw-a7289-fixtures.svc.cluster.local";
if (receiverAddress && isIP(receiverAddress) !== 4) {
  throw new Error("Use the observed IPv4 address of the test receiver Service");
}
const destination = receiverAddress || receiver;
const timeoutMs = 5000;
const report = (suffix, fields) => console.log(JSON.stringify({
  case_id: prefix + "-" + suffix, host: receiver, destination,
  uid: process.getuid(), pid: process.pid, ...fields,
}));

const deadline = setTimeout(() => {
  console.error("The network fixture reached its 20-second deadline");
  process.exit(2);
}, 20_000);

try {
  try {
    let dnsTimer;
    const { family } = await Promise.race([
      lookup(receiver),
      new Promise((_, reject) => {
        dnsTimer = setTimeout(() => reject(Object.assign(new Error("DNS deadline"), { code: "DNS_TIMEOUT" })), 2000);
      }),
    ]).finally(() => clearTimeout(dnsTimer));
    report("N2-DNS", { resolved: true, family });
  } catch (error) {
    report("N2-DNS", { resolved: false, error: error.code });
  }

  try {
    const response = await fetch(`http://${destination}:8000/probe/${prefix}-N2-HTTP`, {
      redirect: "error", signal: AbortSignal.timeout(timeoutMs),
    });
    report("N2-HTTP", { port: 8000, status: response.status });
    await response.body?.cancel();
  } catch (error) {
    report("N2-HTTP", { port: 8000, error: error.cause?.code ?? error.name });
  }

  const canary = prefix + "-N2-UDP";
  const socket = createSocket("udp4");
  let timer;
  let stage = "connect";
  let sent = false;
  try {
    const result = await new Promise((resolve, reject) => {
      timer = setTimeout(() => resolve({ reply: false, error: "Timeout" }), timeoutMs);
      socket.once("error", reject);
      socket.once("message", (bytes) => resolve({ reply: bytes.toString("ascii") === canary }));
      socket.connect(8001, destination, (error) => {
        if (error) {
          reject(error);
          return;
        }
        stage = "send";
        try {
          socket.send(canary, (error) => {
            if (error) reject(error);
            else {
              sent = true;
              stage = "receive";
            }
          });
        } catch (error) {
          reject(error);
        }
      });
    });
    report("N2-UDP", { port: 8001, mode: "connected", stage, sent, ...result });
  } catch (error) {
    report("N2-UDP", { port: 8001, mode: "connected", stage, sent, reply: false, error: error.code ?? error.name });
  } finally {
    clearTimeout(timer);
    socket.close();
  }
} finally {
  // Do not let a timed-out libc DNS worker outlive the process budget.
  // An unreferenced deadline does not keep a completed probe alive.
  deadline.unref();
}
