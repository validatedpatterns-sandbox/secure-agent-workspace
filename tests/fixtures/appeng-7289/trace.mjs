// Send one synthetic span through the native OpenShell agent trace relay.
import { randomBytes } from "node:crypto";

const [prefix] = process.argv.slice(2);
if (!/^A7289-[a-f0-9]{12}-(container|vm)$/.test(prefix)) {
  throw new Error("Use the APPENG-7289 backend prefix");
}
const base = process.env.OTEL_EXPORTER_OTLP_ENDPOINT;
const explicit = process.env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT;
const endpoint = explicit || (base ? base.replace(/\/$/, "") + "/v1/traces" : "");
if (endpoint !== "http://192.0.0.8:4318/v1/traces"
    || process.env.OTEL_EXPORTER_OTLP_PROTOCOL !== "http/protobuf") {
  throw new Error("The native OpenShell trace relay is not configured");
}
for (const key of ["OTEL_EXPORTER_OTLP_COMPRESSION", "OTEL_EXPORTER_OTLP_TRACES_COMPRESSION"]) {
  if (process.env[key] && process.env[key] !== "none") {
    throw new Error("The synthetic trace requires uncompressed protobuf");
  }
}

function varint(value) {
  let number = BigInt(value);
  const bytes = [];
  while (number > 127n) {
    bytes.push(Number(number & 127n) | 128);
    number >>= 7n;
  }
  return Buffer.from([...bytes, Number(number)]);
}
function field(number, value) {
  const bytes = Buffer.isBuffer(value) ? value : Buffer.from(value);
  return Buffer.concat([varint(number * 8 + 2), varint(bytes.length), bytes]);
}
function attribute(key, value) {
  return Buffer.concat([field(1, key), field(2, field(1, value))]);
}
function timestamp(number, value) {
  const bytes = Buffer.alloc(8);
  bytes.writeBigUInt64LE(value);
  return Buffer.concat([varint(number * 8 + 1), bytes]);
}

const caseId = prefix + "-T2";
const traceId = randomBytes(16);
const start = BigInt(Date.now()) * 1_000_000n;
const span = Buffer.concat([
  field(1, traceId), field(2, randomBytes(8)), field(5, caseId),
  varint(6 * 8), varint(1), timestamp(7, start), timestamp(8, start + 1_000_000n),
  field(9, attribute("appeng7289.case_id", caseId)),
  field(9, attribute("appeng7289.synthetic", "true")),
]);
// The collector must observe the relay's sandbox UUID and source=agent.
// These two synthetic values test replacement of agent-supplied attribution.
const resource = Buffer.concat([
  field(1, attribute("service.name", "appeng7289-test")),
  field(1, attribute("openshell.sandbox.id", "appeng7289-spoof-control")),
  field(1, attribute("openshell.telemetry.source", "synthetic-spoof")),
]);
const scope = Buffer.concat([field(1, field(1, "appeng7289.synthetic")), field(2, span)]);
const body = field(1, Buffer.concat([field(1, resource), field(2, scope)]));
if (body.length > 4096) throw new Error("The synthetic trace exceeded its budget");
const response = await fetch(endpoint, {
  method: "POST", headers: { "Content-Type": "application/x-protobuf" },
  body, redirect: "error", signal: AbortSignal.timeout(10_000),
});
await response.body?.cancel();
console.log(JSON.stringify({case_id: caseId, uid: process.getuid(),
  emitted: new Date(Number(start / 1_000_000n)).toISOString().replace(/\.\d{3}Z$/, "Z"),
  trace_id: traceId.toString("hex"), payload_bytes: body.length,
  relay_status: response.status, expected_resource_source: "agent"}));
if (response.status !== 200) process.exitCode = 1;
