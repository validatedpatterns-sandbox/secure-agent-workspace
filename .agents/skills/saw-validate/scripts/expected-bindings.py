#!/usr/bin/env python3
"""Expected `interceptors initialized bindings=N` for the interceptor engine,
read from the charts (one binding per RPC phase):

  vm         charts/openshell-saw/values.yaml governance.bindings.interceptor
  container  the binding dict in charts/openshell-saw-kubernetes/templates/gateway-config.yaml

Prints VM=<n> CONTAINER=<n>.
"""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
vals = yaml.safe_load((ROOT / "charts/openshell-saw/values.yaml").read_text())
vm = sum(len(b.get("phases") or [1]) for b in vals["governance"]["bindings"]["interceptor"])
tpl = (ROOT / "charts/openshell-saw-kubernetes/templates/gateway-config.yaml").read_text()
m = re.search(r"range \$rpc, \$phases := dict (.*?) \}\}", tpl)
container = sum(len(re.findall(r'"[a-z_]+"', lst)) for lst in re.findall(r"\(list ([^)]*)\)", m.group(1))) if m else 0
print(f"VM={vm} CONTAINER={container}")
