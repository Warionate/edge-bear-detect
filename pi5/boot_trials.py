#!/usr/bin/env python3
"""
pi01 の起動時間とエネルギーを、サービスの条件を変えて測る（Jetson 上で実行）。
pi_power.py を --skip-infer で繰り返し、条件を交互に入れ替える。終わったら元の状態に戻す。

条件:
  base       : 今の設定のまま
  no_wait    : NetworkManager-wait-online.service を無効にする

例: python3 boot_trials.py --out results/boot-wait-online-20261109 --trials 5
"""
import argparse
import csv
import os
import statistics as st
import subprocess
import sys
import time

PI = "tamura@192.168.10.52"
UNIT = "NetworkManager-wait-online.service"
RESULTS = "results"


def ssh(cmd, timeout=30):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", PI, cmd],
                          capture_output=True, text=True, timeout=timeout)


def wait_up(limit=240):
    end = time.time() + limit
    while time.time() < end:
        try:
            if ssh("true", timeout=15).returncode == 0:
                return True
        except subprocess.TimeoutExpired:
            pass
        time.sleep(3)
    return False


def set_condition(name):
    action = "disable" if name == "no_wait" else "enable"
    r = ssh(f"sudo -n systemctl {action} {UNIT}", timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"systemctl {action} に失敗: {r.stderr}")
    state = ssh(f"systemctl is-enabled {UNIT}").stdout.strip()
    print(f"条件 {name}: {UNIT} = {state}", flush=True)
    return state


def one_run(name, log):
    before = set(os.listdir(RESULTS))
    cmd = ["python3", "pi_power.py", "--pi", PI, "--jetson-ip", "192.168.10.53", "--serial", "079712",
           "--skip-infer", "--idle", "30", "--wake", "60"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    with open(log, "a") as f:
        f.write(f"\n===== {name} {time.strftime('%H:%M:%S')}\n{r.stdout}\n{r.stderr}\n")
    new = sorted(set(os.listdir(RESULTS)) - before)
    if r.returncode != 0 or not new:
        raise RuntimeError(f"pi_power.py 失敗: {r.stderr[-300:]}")
    return os.path.join(RESULTS, new[-1])


def read_phases(d):
    with open(os.path.join(d, "phases.csv")) as f:
        return {r["phase"]: r for r in csv.DictReader(f)}


def analyze(out):
    with open(os.path.join(out, "runs.csv")) as f:
        runs = list(csv.DictReader(f))
    by = {}
    rows = []
    for r in runs:
        ph = read_phases(r["dir"])
        if "boot_ready" not in ph:
            print(f"boot_ready なし: {r['dir']}")
            continue
        rec = dict(condition=r["condition"], dir=r["dir"],
                   ssh_s=float(ph["boot_ssh"]["duration_s"]), ssh_j=float(ph["boot_ssh"]["energy_j"]),
                   ready_s=float(ph["boot_ready"]["duration_s"]), ready_j=float(ph["boot_ready"]["energy_j"]),
                   shutdown_j=float(ph["shutdown"]["energy_j"]))
        rows.append(rec)
        by.setdefault(r["condition"], []).append(rec)
    print(f"\n{'条件':<10}{'n':>3}{'SSHまで[s]':>16}{'SSH[J]':>16}{'READYまで[s]':>16}{'READY[J]':>16}")
    for k, v in by.items():
        def f(key):
            x = [i[key] for i in v]
            return f"{st.mean(x):.2f}±{(st.stdev(x) if len(x) > 1 else 0):.2f}"
        print(f"{k:<10}{len(v):>3}{f('ssh_s'):>16}{f('ssh_j'):>16}{f('ready_s'):>16}{f('ready_j'):>16}")
    with open(os.path.join(out, "summary.csv"), "w", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--analyze", action="store_true")
    args = ap.parse_args()
    if args.analyze:
        analyze(args.out)
        return

    os.makedirs(args.out, exist_ok=True)
    original = ssh(f"systemctl is-enabled {UNIT}").stdout.strip()
    print(f"元の状態: {UNIT} = {original}", flush=True)
    if original != "enabled":
        sys.exit("想定と違う状態なので止めます")

    log = os.path.join(args.out, "runs.log")
    runs_path = os.path.join(args.out, "runs.csv")
    with open(runs_path, "w") as f:
        f.write("condition,dir\n")
    try:
        for k in range(args.trials):
            for name in ("base", "no_wait"):
                set_condition(name)
                d = one_run(name, log)
                with open(runs_path, "a") as f:
                    f.write(f"{name},{d}\n")
                print(f"{k + 1}/{args.trials} {name}: {d}", flush=True)
                if not wait_up():
                    raise RuntimeError("Pi が起動後に SSH で戻ってきません")
                time.sleep(20)
    finally:
        if wait_up():
            r = ssh(f"sudo -n systemctl enable {UNIT} && systemctl is-enabled {UNIT}")
            print(f"元に戻した: {r.stdout.strip()} rc={r.returncode}", flush=True)
        else:
            print(f"Pi に接続できず、{UNIT} を戻せていません", flush=True)
    analyze(args.out)


if __name__ == "__main__":
    main()
