"""Backends: how the agent actually touches the running system.

Two backends share one interface; the agent never shells out to anything else.

- LocalBackend (USED in this repo's demo + tests): the demo services are real
  processes managed by demo/app/supervisor.py. Actions go through the
  supervisor CLI (config edits + restarts), never by editing files directly.
- K8sBackend (code-complete, used when a kind cluster exists): the same
  actions via kubectl (set env / set resources / rollout undo / wait).
  Kept because the plan's primary path was kind; it is NOT exercised here
  because kind cannot run in this VM (see README § "Why local, not kind").

Every action the agent takes is a structured dict checked by guard.py first.
"""

import json
import subprocess
import time
import urllib.request

LOCAL_APP_DIR = None  # set by pipeline from repo layout


def _run(cmd, timeout=120):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


class LocalBackend:
    """Demo services as real supervisor-managed processes."""

    def __init__(self, app_dir):
        self.app_dir = app_dir
        self.supervisor = ["python3", f"{app_dir}/supervisor.py"]

    def status(self):
        rc, out, _ = _run(self.supervisor + ["status"], timeout=10)
        if rc != 0:
            return {"error": "supervisor not running", "services": {}}
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return {"error": "bad status json", "services": {}}

    def service_status(self, service):
        return self.status().get("services", {}).get(service, {})

    def set_env(self, service, key, value):
        return _run(self.supervisor + ["set", service, key, str(value)])

    def set_memory_limit(self, service, mb):
        return _run(self.supervisor + ["set-limit", service, str(int(mb))])

    def rollback(self, service):
        return _run(self.supervisor + ["rollback", service])

    def restart(self, service):
        # A config no-op bump forces the supervisor to restart the service.
        st = self.service_status(service)
        env = st.get("env", {})
        if not env:
            return 1, "", "no env to bump"
        key = sorted(env)[0]
        return self.set_env(service, key, env[key])

    def logs(self, service, tail=30):
        path = f"{self.app_dir}/state/{service}.log"
        try:
            with open(path) as f:
                lines = f.readlines()
            return "".join(lines[-tail:])
        except FileNotFoundError:
            return ""

    def health(self, service):
        st = self.service_status(service)
        return bool(st.get("health_ok")), bool(st.get("ready_ok"))

    def verify(self, service, timeout_s=90, settle_s=5):
        """Objective health proof: alive + /healthz 200 + /readyz 200 +
        restart count stable over `settle_s`, and no failure signature in
        the recent log. Returns (ok, evidence dict)."""
        deadline = time.time() + timeout_s
        evidence = {}
        while time.time() < deadline:
            st = self.service_status(service)
            if not st:
                time.sleep(2)
                continue
            health_ok, ready_ok = bool(st.get("health_ok")), bool(st.get("ready_ok"))
            evidence = {
                "alive": bool(st.get("alive")),
                "pid": st.get("pid"),
                "health_ok": health_ok,
                "ready_ok": ready_ok,
                "restarts": st.get("restarts"),
                "last_exit_code": st.get("last_exit_code"),
                "uptime_s": st.get("uptime_s"),
            }
            if st.get("alive") and health_ok and ready_ok:
                r0 = st.get("restarts")
                time.sleep(settle_s)
                st2 = self.service_status(service)
                evidence["restarts_after_settle"] = st2.get("restarts")
                evidence["restarts_stable"] = st2.get("restarts") == r0
                evidence["ready_still_ok"] = bool(st2.get("ready_ok"))
                log = self.logs(service, tail=15)
                evidence["log_tail_clean"] = not any(
                    sig in log for sig in ("Traceback", "MemoryError",
                                           "KeyError", "not-ready"))
                evidence["log_tail"] = log[-500:]
                ok = (evidence["restarts_stable"] and evidence["ready_still_ok"]
                      and evidence["log_tail_clean"])
                return ok, evidence
            time.sleep(2)
        evidence["timeout"] = True
        return False, evidence


class K8sBackend:
    """kubectl backend (kind cluster). Not exercised in this VM — see README."""

    def __init__(self, namespace="demo", kubectl="kubectl"):
        self.namespace = namespace
        self.kubectl = kubectl

    def _k(self, *args, timeout=120):
        return _run([self.kubectl, "-n", self.namespace, *args], timeout=timeout)

    def status(self):
        rc, out, _ = self._k("get", "pods", "-o", "json")
        return json.loads(out) if rc == 0 else {"error": out}

    def service_status(self, service):
        rc, out, _ = self._k("get", "pod", "-l", f"app={service}",
                             "-o", "jsonpath={.items[0].status.phase} {.items[0].status.containerStatuses[0].restartCount}")
        return {"raw": out, "rc": rc}

    def set_env(self, service, key, value):
        return self._k("set", "env", f"deployment/{service}", f"{key}={value}")

    def set_memory_limit(self, service, mb):
        return self._k("set", "resources", f"deployment/{service}",
                       f"--limits=memory={mb}Mi")

    def rollback(self, service):
        return self._k("rollout", "undo", f"deployment/{service}")

    def restart(self, service):
        return self._k("rollout", "restart", f"deployment/{service}")

    def logs(self, service, tail=30):
        rc, out, _ = self._k("logs", "-l", f"app={service}", "--tail",
                             str(tail), "--prefix=false")
        return out

    def verify(self, service, timeout_s=180, settle_s=5):
        rc, out, _ = self._k("wait", "--for=condition=ready", "pod",
                             "-l", f"app={service}", f"--timeout={timeout_s}s")
        ready = rc == 0
        rc2, out2, _ = self._k("get", "pods", "-l", f"app={service}",
                               "-o", "jsonpath={.items[0].status.containerStatuses[0].restartCount}")
        return ready, {"kubectl_wait_rc": rc, "wait_out": out,
                       "restarts": out2}
