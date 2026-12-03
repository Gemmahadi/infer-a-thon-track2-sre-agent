"""Supervisor for the demo multi-service system (local-backend runtime).

A tiny process supervisor (stdlib only) that plays the role kind/kubelet
would play in the k8s variant:
- starts the demo services (api, worker, store) as real processes
- restarts a crashed service with backoff and counts restarts
  (CrashLoop equivalent: restart count climbs, visible in status)
- applies config changes from services.json (rolling restart of that service)
- enforces a memory limit with prlimit --as (kernel-enforced address-space
  limit; see README for why cgroup limits are unavailable in this VM)
- records readiness + deploy outcome in state/ so the agent can verify
  objectively (process alive + HTTP 200), never on the model's word.

Usage:
  supervisor.py daemon            # run in foreground (nohup it from setup.sh)
  supervisor.py status            # JSON status of all services
  supervisor.py set SVC KEY VAL   # change one env key, bump config version
  supervisor.py set-limit SVC MB  # change memory limit (0 = none)
  supervisor.py rollback SVC      # restore last known-good config for SVC

Config lives in services.json next to this file; runtime state in state/.
"""

import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "services.json")
STATE_DIR = os.path.join(HERE, "state")
STATUS_PATH = os.path.join(STATE_DIR, "status.json")
LAST_GOOD_PATH = os.path.join(STATE_DIR, "last_good.json")
DEPLOY_PATH = os.path.join(STATE_DIR, "deploy.json")

POLL_INTERVAL = 1.0
RESTART_BACKOFF = [1, 2, 5, 5, 5]  # seconds, then stays at 5


def _load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


def _save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_PATH)


def _http_ok(port, path, timeout=2.0):
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _log_path(svc):
    return os.path.join(STATE_DIR, f"{svc}.log")


class Service:
    def __init__(self, name, spec):
        self.name = name
        self.spec = spec
        self.proc = None
        self.restarts = 0
        self.last_exit = None
        self.last_start = None
        self.config_version = None
        self.next_restart_at = 0
        self.backoff_idx = 0

    def _build_cmd(self):
        cmd = []
        limit = int(self.spec.get("memory_limit_mb", 0) or 0)
        if limit > 0:
            cmd += ["prlimit", f"--as={limit * 1024 * 1024}"]
        cmd += [sys.executable] + self.spec["cmd"]
        return cmd

    def start(self):
        env = dict(os.environ)
        env.update({k: str(v) for k, v in self.spec.get("env", {}).items()})
        env["STATE_DIR"] = STATE_DIR
        logf = open(_log_path(self.name), "ab")
        self.proc = subprocess.Popen(
            self._build_cmd(), cwd=HERE, env=env,
            stdout=logf, stderr=subprocess.STDOUT,
            start_new_session=True)
        self.last_start = time.time()
        self.config_version = self.spec.get("_version")
        with open(os.path.join(STATE_DIR, f"{self.name}.pid"), "w") as f:
            f.write(str(self.proc.pid))
        return self.proc.pid

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.proc = None

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def poll_crash(self):
        """Return exit code if the child died since last check, else None."""
        if self.proc is None:
            return None
        rc = self.proc.poll()
        if rc is not None:
            self.last_exit = rc
            self.proc = None
            return rc
        return None


def run_daemon():
    os.makedirs(STATE_DIR, exist_ok=True)
    services = {}
    last_good = {}
    if os.path.exists(LAST_GOOD_PATH):
        last_good = json.load(open(LAST_GOOD_PATH))
    deploy = {"service": None, "status": "idle", "detail": ""}
    seen_version = None

    def write_status():
        now = time.time()
        st = {"time": now, "services": {}}
        for name, svc in services.items():
            spec = svc.spec
            port = spec.get("port")
            st["services"][name] = {
                "pid": svc.proc.pid if svc.proc else None,
                "alive": svc.alive(),
                "restarts": svc.restarts,
                "last_exit_code": svc.last_exit,
                "uptime_s": round(now - svc.last_start, 1) if svc.last_start and svc.alive() else 0,
                "health_ok": _http_ok(port, spec.get("health", "/healthz")) if port and svc.alive() else False,
                "ready_ok": _http_ok(port, spec.get("ready", "/readyz")) if port and svc.alive() else False,
                "memory_limit_mb": int(spec.get("memory_limit_mb", 0) or 0),
                "env": spec.get("env", {}),
                "config_version": svc.config_version,
            }
        with open(STATUS_PATH + ".tmp", "w") as f:
            json.dump(st, f, indent=2)
        os.replace(STATUS_PATH + ".tmp", STATUS_PATH)
        return st

    def write_deploy():
        with open(DEPLOY_PATH + ".tmp", "w") as f:
            json.dump(deploy, f, indent=2)
        os.replace(DEPLOY_PATH + ".tmp", DEPLOY_PATH)

    print("[supervisor] daemon started", flush=True)
    while True:
        try:
            cfg = _load_config()
        except Exception as exc:  # noqa: BLE001
            print(f"[supervisor] bad config: {exc}", flush=True)
            time.sleep(POLL_INTERVAL)
            continue
        version = cfg.get("version", 0)
        for name, spec in cfg.get("services", {}).items():
            spec = dict(spec)
            spec["_version"] = version
            svc = services.get(name)
            if svc is None:
                svc = Service(name, spec)
                services[name] = svc
                svc.start()
                print(f"[supervisor] started {name} pid={svc.proc.pid}", flush=True)
                continue
            if svc.config_version != version:
                # Config changed -> rolling restart of this service.
                print(f"[supervisor] config v{version} for {name}: restarting",
                      flush=True)
                svc.stop()
                svc.spec = spec
                svc.start()
                deploy.update({"service": name, "status": "deploying",
                               "detail": f"restarted with config v{version}"})
                write_deploy()
            # Crash handling: restart with backoff.
            rc = svc.poll_crash()
            if rc is not None:
                svc.restarts += 1
                delay = RESTART_BACKOFF[min(svc.backoff_idx, len(RESTART_BACKOFF) - 1)]
                svc.backoff_idx += 1
                svc.next_restart_at = time.time() + delay
                print(f"[supervisor] {name} exited rc={rc} "
                      f"(restarts={svc.restarts}) backoff {delay}s", flush=True)
            if svc.proc is None and svc.next_restart_at and time.time() >= svc.next_restart_at:
                svc.spec = spec
                svc.start()
                print(f"[supervisor] restarted {name} pid={svc.proc.pid}", flush=True)
        # Readiness gate: record deploy outcome per service.
        st = write_status()
        for name, s in st["services"].items():
            if deploy.get("service") == name and deploy.get("status") == "deploying":
                if s["ready_ok"] and s["health_ok"]:
                    deploy.update({"status": "healthy",
                                   "detail": f"{name} Ready + HTTP 200"})
                    last_good[name] = cfg["services"][name]
                    with open(LAST_GOOD_PATH, "w") as f:
                        json.dump(last_good, f, indent=2)
                    write_deploy()
        time.sleep(POLL_INTERVAL)


def cmd_status():
    if not os.path.exists(STATUS_PATH):
        print(json.dumps({"error": "supervisor not running (no status file)"}))
        return 1
    print(open(STATUS_PATH).read())
    return 0


def _bump_and_set(fn):
    cfg = _load_config()
    fn(cfg)
    cfg["version"] = int(cfg.get("version", 0)) + 1
    _save_config(cfg)
    print(json.dumps({"version": cfg["version"]}))
    return 0


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "daemon":
        run_daemon()
        return 0
    if cmd == "status":
        return cmd_status()
    if cmd == "set" and len(argv) == 5:
        _, _, svc, key, val = argv
        return _bump_and_set(
            lambda c: c["services"][svc]["env"].__setitem__(key, val))
    if cmd == "set-limit" and len(argv) == 4:
        _, _, svc, mb = argv
        return _bump_and_set(
            lambda c: c["services"][svc].__setitem__("memory_limit_mb", int(mb)))
    if cmd == "rollback" and len(argv) == 3:
        _, _, svc = argv
        if not os.path.exists(LAST_GOOD_PATH):
            print(json.dumps({"error": "no last-good config recorded"}))
            return 1
        last_good = json.load(open(LAST_GOOD_PATH))
        if svc not in last_good:
            print(json.dumps({"error": f"no last-good config for {svc}"}))
            return 1
        def _do(cfg, _svc=svc, _lg=last_good):
            cfg["services"][_svc] = dict(_lg[_svc])
        return _bump_and_set(_do)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
