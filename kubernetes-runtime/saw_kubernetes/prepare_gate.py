"""Publish the shared tool-gate tree on its dedicated PVC before workspace startup."""
import argparse
import fcntl
import json
import re
import os
from pathlib import Path
import tempfile

from .core import shared

# Superseded trees are kept beside the live one and never removed here: a
# running sandbox's subPath mount stays on the tree it started with, and a
# policy update does not restart it. Each tree is a few KB.


def verify(directory, files, model_selector=False, browser=False):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("invalid gate directory")
    dirs = {p for item in files for p in Path(item).parents} - {Path(".")}
    for path in directory.rglob("*"):
        rel = path.relative_to(directory)
        if browser and rel.as_posix() == "relay-proof" and not path.is_symlink() and path.is_file():
            continue
        if model_selector and rel.as_posix()=="model.json" and path.is_file() and not path.is_symlink():
            continue
        if path.is_symlink() or (rel not in dirs if path.is_dir() else rel.as_posix() not in files):
            raise ValueError("unexpected entry in the trusted gate")
    for rel, (data, _) in files.items():
        path = directory / rel
        if not path.is_file() or path.read_bytes() != data:
            raise ValueError("existing gate differs from the requested policy or owner")


def publish(root, identity, receipt_key=None, *, model=None, generation=None, browser=False, harness_rules=(),
            model_settings=None, allow_model_selector=False):
    assets = Path(shared.__file__).parent
    files, _, digest, _ = shared.tool_gate_bundle(assets, identity, receipt_key, harness_rules)
    target = root / "bundle"
    publish_tree(root, target, files, model_selector=model is not None or allow_model_selector,
                 browser=browser, replace=True)
    if model is not None:
        publish_model(root, target, model, generation, model_settings)
    return digest


def _write_tree(scratch, files):
    tmp = Path(scratch) / "bundle"
    tmp.mkdir(mode=0o755)
    for rel, (data, _) in files.items():
        path = tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o444)
    return tmp


def publish_tree(root, target, files, *, model_selector=False, browser=False, replace=False):
    """Publish `files` at `target`, write-once unless `replace` allows an update.

    A content-addressed tree (a harness) is never replaced. The gate tree
    is: a policy update for the same owner installs the new tree atomically
    and keeps every previous one for sandboxes still running on it. A tree
    for another owner, or one that is not a plain directory, is refused.
    """
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            tmp = _write_tree(scratch, files)
            try:
                tmp.rename(target)
            except FileExistsError:
                pass
            except OSError:
                if not target.is_dir():
                    raise
    try:
        verify(target, files, model_selector=model_selector, browser=browser)
        return
    except ValueError:
        if not replace:
            raise
    with (root / ".bundle-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:  # A concurrent publisher of the same tree may have won.
            verify(target, files, model_selector=model_selector, browser=browser)
            return
        except ValueError:
            pass
        if target.is_symlink() or not target.is_dir():
            raise ValueError("invalid gate directory")
        identity = target / "identity.json"
        if (not identity.is_file() or identity.is_symlink()
                or identity.read_bytes() != files["identity.json"][0]):
            raise ValueError("existing gate belongs to another owner or workspace")
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            tmp = _write_tree(scratch, files)
            previous = Path(tempfile.mkdtemp(prefix="superseded-", dir=root))
            target.rename(previous / "bundle")
            tmp.rename(target)
    verify(target, files, model_selector=model_selector, browser=browser)


def publish_harness(root, bom, name, expected_digest):
    from .harness import bundle_tree, read_bundles
    _, raw, index = shared.read_profile_files(bom)
    bundle = read_bundles(raw, index).get(name)
    if not bundle or bundle.name != name or bundle.digest != expected_digest:
        raise ValueError("mounted BOM does not match enrolled harness")
    publish_tree(root, root / ("harness-" + bundle.digest.removeprefix("sha256:")), bundle_tree(bundle))
    return bundle


def model_settings(raw):
    """The owner's model settings (text from the inference Secret's public
    fields) as typed values, checked with the same rules as compilation."""
    if not isinstance(raw, dict) or not set(raw) <= set(shared.MODEL_SETTING_KEYS):
        raise ValueError("invalid model settings")
    settings = {}
    for key, text in raw.items():
        if not isinstance(text, str):
            raise ValueError("invalid model settings")
        if not text.strip():
            continue
        try:
            settings[key] = shared.parse_model_setting(key, text, key)
        except shared.InstallerError:
            raise ValueError("invalid model setting " + key) from None
    return settings


def publish_model(root, target, model, generation, settings=None, *, before_write=None):
    """Fence concurrent or replayed GitOps Jobs on the per-sandbox gate volume.

    `settings` (a profile that reads model settings) is published with the
    model, as {} when none is set, so the startup never falls back to the
    values compiled at enrollment."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", model) or type(generation) is not int or generation < 1:
        raise ValueError("invalid model selection")
    selected = {"generation":generation, "model":model}
    if settings is not None:
        selected["settings"] = model_settings(settings)
    path = target / "model.json"
    with (root / ".model-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            previous = json.loads(path.read_text())
            if previous["generation"] > generation:
                return  # A newer publication already won.
            if previous["generation"] == generation:
                # A publication from before settings were published may gain them.
                upgrade = "settings" not in previous and previous == {k: v for k, v in selected.items() if k != "settings"}
                if previous != selected and not upgrade:
                    raise ValueError("conflicting model at the same generation")
                if not upgrade:
                    return
        if before_write is not None:
            before_write()
        with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as tmp:
            try:
                json.dump(selected, tmp)
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o444)
                os.fsync(tmp.fileno())
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def publish_browser_proof(directory, proof):
    if not re.fullmatch(rb"[a-f0-9]{64}", proof):
        raise ValueError("invalid browser proof")
    path = directory / "relay-proof"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
        try:
            tmp.write(proof)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o444)
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                if path.is_symlink() or path.read_bytes() != proof:
                    raise ValueError("existing browser proof differs")
        finally:
            Path(tmp.name).unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("owner", "subject", "workspace", "sandbox"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--harness", nargs=2, metavar=("NAME", "DIGEST"))
    parser.add_argument("--browser-proof")
    parser.add_argument("--model")
    parser.add_argument("--model-generation",type=int)
    parser.add_argument("--model-settings", type=json.loads)
    parser.add_argument("--allow-model-selector", action="store_true")
    receipt = parser.add_mutually_exclusive_group()
    receipt.add_argument("--receipt-key")
    receipt.add_argument("--writer-service")
    parser.add_argument("--writer-namespace")
    parser.add_argument("--writer-ca")
    args = parser.parse_args()
    if args.writer_service:
        from .receipt import receipt_key
        args.receipt_key = receipt_key(args.writer_service, args.writer_namespace, args.writer_ca)
    os.umask(0o022)
    rules = []
    if args.harness:
        from .harness import tool_rules
        rules = tool_rules(publish_harness(Path("/volume"), Path("/bom"), *args.harness))
    result = publish(Path("/volume"), shared.tool_gate_identity(args.owner, args.subject, args.workspace, args.sandbox),
                     args.receipt_key, model=args.model, generation=args.model_generation, browser=bool(args.browser_proof),
                     harness_rules=rules, model_settings=args.model_settings, allow_model_selector=args.allow_model_selector)
    if args.browser_proof:
        publish_browser_proof(Path("/volume/bundle"), Path(args.browser_proof).read_bytes())
    print(result)
