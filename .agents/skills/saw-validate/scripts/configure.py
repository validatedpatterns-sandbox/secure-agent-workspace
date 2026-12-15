#!/usr/bin/env python3
"""Interactive setup for a saw-validate run: asks the questions one at a time
in your terminal, checks the answers, and saves them for the agent.

  python3 .agents/skills/saw-validate/scripts/configure.py
  # then, in Claude Code:  /saw-validate answers=validation-results/saw-validate.answers
  # or in Codex:           use the saw-validate skill with answers=validation-results/saw-validate.answers

Choices are arrow-key menus (Up/Down or j/k, Enter; a digit picks directly);
Enter alone takes the default. Ctrl-C quits without saving. Run it in a
normal terminal tab, not inside the agent: agents have no interactive
terminal. Without a terminal (or with SAW_VALIDATE_PLAIN=1) it falls back to
numbered prompts. The answers file holds
choices and paths only, never a secret.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
OUT = ROOT / "validation-results" / "saw-validate.answers"
HERE = Path(__file__).resolve().parent


def run(*cmd, env=None):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, env=env)
    return r.returncode, r.stdout.strip()


def _menu(options, default):
    """Arrow-key menu (Up/Down or j/k, Enter; a digit picks directly).
    Returns the chosen index. Needs a real terminal."""
    import termios
    import tty
    idx = default
    n = len(options)
    out = sys.stdout

    def draw(first=False):
        if not first:
            out.write(f"\x1b[{n}A")
        for i, (_, label) in enumerate(options):
            mark = "  (default)" if i == default else ""
            if i == idx:
                out.write(f"\r\x1b[2K   \x1b[1;36m> {label}{mark}\x1b[0m\n")
            else:
                out.write(f"\r\x1b[2K     {label}{mark}\n")
        out.flush()

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    out.write("\x1b[?25l")          # hide the cursor while choosing
    draw(first=True)
    try:
        tty.setcbreak(fd)            # keys one by one, no echo; Ctrl-C still works
        while True:
            key = os.read(fd, 3)
            if key in (b"\x1b[A", b"k") and idx > 0:
                idx -= 1
            elif key in (b"\x1b[B", b"j") and idx < n - 1:
                idx += 1
            elif key in (b"\r", b"\n"):
                break
            elif key[:1].isdigit() and 1 <= int(key[:1]) <= n:
                idx = int(key[:1]) - 1
                draw()
                break
            elif key == b"\x03":
                raise KeyboardInterrupt
            else:
                continue
            draw()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        out.write("\x1b[?25h")
        out.flush()
    return idx


def choose(n, question, options, default):
    """options: list of (value, label). Returns a value. Arrow-key menu in a
    terminal; numbered prompt otherwise (pipes, or SAW_VALIDATE_PLAIN=1)."""
    values = [v for v, _ in options]
    d = values.index(default) if default in values else 0
    if sys.stdin.isatty() and sys.stdout.isatty() and not os.environ.get("SAW_VALIDATE_PLAIN"):
        print(f"\n[{n}] {question}   (Up/Down, Enter)")
        return values[_menu(options, d)]
    print(f"\n[{n}] {question}")
    for i, (value, label) in enumerate(options, 1):
        mark = "  (default)" if value == default else ""
        print(f"   {i}) {label}{mark}")
    while True:
        a = input("   > ").strip()
        if not a:
            return default
        if a.isdigit() and 1 <= int(a) <= len(options):
            return options[int(a) - 1][0]
        if a in values:
            return a
        print(f"   Pick 1-{len(options)}, or press Enter for the default.")


def ask_kubeconfig():
    print("\n[1] Kubeconfig of the TEST cluster: a file path, or Enter for your current"
          " oc login session (~/.kube/config).")
    while True:
        a = input("   > ").strip() or "~/.kube/config"
        path = Path(os.path.expanduser(a)).resolve()
        if not path.is_file() or path.stat().st_size == 0:
            print(f"   {path} not found or empty. Try again.")
            continue
        env = dict(os.environ, KUBECONFIG=str(path))
        rc, user = run("oc", "whoami", env=env)
        if rc != 0:
            print("   oc can't log in with it (expired token or wrong file). Try another.")
            continue
        _, server = run("oc", "whoami", "--show-server", env=env)
        _, contexts = run("oc", "config", "get-contexts", "-o", "name", env=env)
        _, current = run("oc", "config", "current-context", env=env)
        print(f"   OK: {user} on {server}")
        ctx = current
        names = [c for c in contexts.splitlines() if c]
        if len(names) > 1:
            ctx = choose("1b", "Which context is the test cluster?", [(c, c) for c in names], current)
        if not str(path).startswith(str(Path.home()) + os.sep):
            print("   Note: it is outside your home folder; the agent will copy it to"
                  " ~/.kube/saw-validate.kubeconfig so ./pattern.sh can see it.")
        return str(path), ctx, server


def main():
    print("saw-validate setup. Enter = default, Ctrl-C = quit without saving.")
    a = {}
    a["kubeconfig"], a["context"], server = ask_kubeconfig()
    a["method"] = choose(2, "Install method?", [
        ("pattern", "pattern: ./pattern.sh make install (GitOps users)"),
        ("manual", "manual: make saw-create (quickstart)"),
        ("both", "both")], "pattern")
    a["modes"] = choose(3, "Workspace modes?", [
        ("all", "all three: vm, container, kata"),
        ("vm", "vm"), ("container", "container (pod)"), ("kata", "kata"),
        ("vm,container", "vm + container"), ("container,kata", "container + kata")], "all")
    modes = a["modes"].split(",")
    if ("all" in modes or "kata" in modes) and a["method"] in ("pattern", "both"):
        env = dict(os.environ, KUBECONFIG=a["kubeconfig"])
        _, kata = run(str(HERE / "check-kata.sh"), env=env)
        _, app_state = run(sys.executable, str(HERE / "kata-enable.py"), "status")
        stage = next((l.split("=", 1)[1] for l in kata.splitlines() if l.startswith("KATA_STAGE=")), "unknown")
        single = "KATA_SINGLE_NODE=yes" in kata
        if stage == "selector-mismatch":
            a["kata"] = choose("3b", "Kata is installed on this single-node cluster, but the pattern's"
                               " saw-kata RuntimeClass\n    selects a worker label no node has. Point it"
                               " at the master node on the test branch? (no reboot)", [
                                   ("enable", "fix the selector and test Kata"), ("skip", "skip Kata")], "enable")
        elif stage in ("no-operator", "no-runtime") and "KATA_APP=off" in app_state and single:
            a["kata"] = choose("3b", "The Kata runtime is off. This is a SINGLE-NODE cluster: enabling it"
                               " reboots the only node,\n    so the API, Argo CD and Vault go down for"
                               " ~20 minutes. Enable it on the test branch?", [
                                   ("enable", "enable Kata (the cluster goes down for a while)"),
                                   ("skip", "skip Kata")], "skip")
        elif stage in ("no-operator", "no-runtime") and "KATA_APP=off" in app_state:
            a["kata"] = choose("3b", "The Kata runtime is off on this cluster (the pattern installs the"
                               " operator; the runtime is opt-in).\n    Enable the saw-kata app on the test"
                               " branch? It reboots the workers once, and again when the run\n"
                               "    restores the original branch (unless you keep the workspaces).", [
                                   ("enable", "enable Kata (workers reboot)"), ("skip", "skip Kata")], "skip")
        elif stage == "incomplete":
            print("\n   Kata runtime is present but incomplete; Kata will be skipped:")
            print("\n".join("     " + l.split("=", 1)[1] for l in kata.splitlines() if l.startswith("KATA_REASON=")))
            a["kata"] = "skip"
        else:
            print(f"\n   Kata: {stage} (no question needed)")
    a["engines"] = choose(4, "Governance engine?", [
        ("both", "both"), ("interceptor", "governance-interceptor"), ("apf", "APF")], "both")

    _, listing = run(sys.executable, str(HERE / "list-profiles.py"))
    profiles = [l.split()[0] for l in listing.splitlines() if l and not l.startswith(" ")]
    print("\n" + "\n".join("   " + l for l in listing.splitlines()))
    while True:
        a["profile"] = choose(5, "Profile to test? (sandboxes listed above)",
                              [(p, p) for p in profiles], "data-science")
        _, targets = run(sys.executable, str(HERE / "list-profiles.py"), "--targets", a["profile"])
        if targets:
            break
        print(f"   {a['profile']} has no agent sandbox for the end-to-end turn. Pick another.")

    if a["method"] in ("pattern", "both"):
        _, branch = run("git", "branch", "--show-current")
        _, status = run("git", "status", "-sb")
        a["branch"] = choose(6, f"Branch for Argo CD? (now on: {status.splitlines()[0][3:]})", [
            ("new", "new throwaway saw-validate/<timestamp> (recommended)"),
            ("current", f"current branch ({branch})"),
            ("existing", "an existing branch (type its name next)")], "new")
        if a["branch"] == "existing":
            a["branch"] = input("   branch name > ").strip() or "new"
        a["push"] = choose(7, "Push that branch and the test-user commits to origin?", [
            ("yes", "yes"), ("no", "no (pattern-path checks will be NOT_RUN)")], "yes")
    if a["modes"] in ("all",) or "vm" in a["modes"].split(","):
        a["logins"] = choose(8, "VM checks need you to sign in once per test VM in a browser.", [
            ("around", "I'll be around to sign in"), ("skip", "skip those checks")], "skip")
    a["cleanup"] = choose(9, "At the end:", [
        ("delete", "delete the test workspaces"), ("keep", "keep them")], "delete")

    print("\nSummary:")
    for k, v in a.items():
        print(f"   {k} = {v}")
    print(f"   cluster = {server}")
    if choose(10, "Save these answers?", [("yes", "yes"), ("no", "no, quit")], "yes") != "yes":
        sys.exit("Not saved.")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(f"{k}={v}\n" for k, v in a.items()))
    rel = OUT.relative_to(ROOT)
    print(f"\nSaved {rel}. Now start the agent:\n"
          f"   Claude Code: /saw-validate answers={rel}\n"
          f"   Codex:       use the saw-validate skill with answers={rel}")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nQuit, nothing saved.")
