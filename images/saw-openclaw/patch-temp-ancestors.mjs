// SAW carry (OpenClaw 2026.11.8): accept the Kubernetes fsGroup volume root as
// a safe temp-path ancestor.
//
// OpenClaw's secure temp roots walk every ancestor of a temp path and refuse
// one that is group- or world-writable without the sticky bit. Container and
// Kata workspaces keep OpenClaw's state on a PersistentVolume whose root
// Kubernetes prepares for the pod's fsGroup: owned by root, group = fsGroup,
// setgid, group-writable (drwxrwsr-x). The pod cannot change it, so the gateway
// stopped at startup ("No safe OpenClaw temp root is available").
//
// Only that exact shape is exempted: owned by root, setgid, not
// world-writable, and its group is this process's effective group, i.e. the
// pod's fsGroup (OpenShift runs workspaces with gid = fsGroup). Nobody outside the pod's own
// group can write there, which is what the check protects against. Every other
// group/world-writable ancestor is still refused.
//
// The bundles inline the check, so this rewrites each site that precedes the
// "Temp workspace ancestor" error, and fails if any such site is left
// unpatched or a pattern changes. Drop with the upstream fix.
import fs from "node:fs";
import path from "node:path";

const root = process.argv[2] ?? "/opt/openclaw/node_modules";
const MARK = "Temp workspace ancestor";
const exempt = (v) =>
  `!(${v}.uid===0&&(${v}.mode&1024)!==0&&(${v}.mode&2)===0&&typeof process.getegid==="function"&&` +
  `${v}.gid===process.getegid())`;
// Minified: t.mode!==void 0&&t.mode&18&&!(t.mode&512)
const minified = /([A-Za-z_$][\w$]*)\.mode!==void 0&&\1\.mode&18&&!\(\1\.mode&512\)/g;
// Readable: (stat.mode & 18) !== 0 && (stat.mode & 512) === 0
const readable = /\(([A-Za-z_$][\w$]*)\.mode & 18\) !== 0 && \(\1\.mode & 512\) === 0/g;
const WINDOW = 400; // the throw follows its condition within a few hundred chars

function* files(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) yield* files(p);
    else if (entry.isFile() && /\.(m?js|cjs)$/.test(entry.name)) yield p;
  }
}

let patched = 0;
let throwSites = 0;
for (const file of files(root)) {
  const text = fs.readFileSync(file, "utf8");
  if (!text.includes(MARK)) continue;
  throwSites += (text.match(/(?:throw (?:new )?Error)\(`Temp workspace ancestor/g) ?? []).length;
  let out = text;
  for (const re of [minified, readable]) {
    out = out.replace(re, (match, v, offset, whole) => {
      const after = whole.slice(offset, offset + match.length + WINDOW);
      if (!after.includes(MARK)) return match; // some other mode check
      patched += 1;
      return `${match}&&${exempt(v)}`;
    });
  }
  if (out !== text) fs.writeFileSync(file, out);
}
if (throwSites === 0 || patched !== throwSites) {
  console.error(`temp-ancestor carry: patched ${patched} of ${throwSites} throw sites; the OpenClaw sources changed`);
  process.exit(1);
}
console.log(`temp-ancestor carry: patched ${patched} throw sites`);
