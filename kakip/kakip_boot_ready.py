#!/usr/bin/env python3
"""
Kakip の「電源投入 → 推論できる状態」の時間とエネルギーを測る（Jetson 上で実行）。
Pi 5 の boot_ready と同じ指標。電源の抜き差しは人が行う。

前提：Kakip に kakip-ready.service（power/kakip/）が入っていて、起動すると DRP-AI で 1 回推論し、
      UDP 5005 に KAKIP_READY を送る。

1 回の流れ：
  1. Kakip の電源が抜かれる（電力 < 0.05 W）のを待つ
     Linux が動いていれば、先に sudo poweroff を送っておく（SD カードを守るため）
  2. 電源が入る（0.1 W を超える）→ t_on
  3. KAKIP_READY を受ける → t_ready（受けた時刻 −（送った時刻 − 推論が終わった時刻））
  4. SSH が通る → t_ssh
  5. すぐ sudo poweroff を送り、次の抜き差しを待つ

例: python3 kakip_boot_ready.py --trials 3 --out results/kakip-boot-ready-20261111
"""
import argparse
import json
import os
import socket
import subprocess
import time

KM003C = os.path.expanduser("~/km003c-rs/target/release/km003c")
HOST = "ubuntu@192.168.10.54"
OFF_CMD = "sudo -n systemctl poweroff"


def ssh(cmd, timeout=12):
    try:
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", HOST, cmd],
                              capture_output=True, text=True, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return 255


class Meter:
    """km003c --no-reset の出力を読みつつ CSV に書く"""

    def __init__(self, path):
        self.f = open(path, "w")
        self.f.write("t,seq,v,i,p\n")
        self.p = subprocess.Popen([KM003C, "--serial", "080480", "--no-reset", "adc", "stream", "-r", "50",
                                   "-d", "86400", "--every", "1"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        os.set_blocking(self.p.stdout.fileno(), False)
        self.rows = []
        self.part = ""

    def poll(self):
        try:
            s = self.p.stdout.read()
        except (BlockingIOError, TypeError):
            s = None
        if not s:
            return
        self.part += s
        lines = self.part.split("\n")
        self.part = lines[-1]
        now = time.time()
        for line in lines[:-1]:
            x = line.split()
            try:
                seq = int(x[0]); v = float(x[1]); i = abs(float(x[2])); p = abs(float(x[3]))
            except (ValueError, IndexError):
                continue
            self.rows.append((now, p))
            self.f.write(f"{now:.3f},{seq},{v:.4f},{i:.4f},{p:.4f}\n")
        self.f.flush()

    def last(self):
        return self.rows[-1][1] if self.rows else None

    def energy(self, t0, t1):
        x = [p for t, p in self.rows if t0 <= t < t1]
        return sum(x) / len(x) * (t1 - t0) if x else None

    def close(self):
        self.p.terminate()
        self.f.close()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def main():
    global HOST
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--out", required=True)
    ap.add_argument("--host", default="ubuntu@192.168.10.54", help="例: arduino@192.168.10.55（UNO Q）")
    ap.add_argument("--off-cmd", default="sudo -n systemctl poweroff", help="抜く前に送るコマンド。UNO Q は poweroff で起動し直すので halt を使う")
    args = ap.parse_args()
    HOST = args.host
    os.makedirs(args.out, exist_ok=True)
    m = Meter(os.path.join(args.out, "raw.csv"))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 5005))
    sock.setblocking(False)
    results = []

    def wait(cond, limit, step=0.1):
        end = time.time() + limit
        while time.time() < end:
            m.poll()
            r = cond()
            if r:
                return r
            time.sleep(step)
        return None

    try:
        time.sleep(3)
        m.poll()
        if m.last() is None:
            raise SystemExit("電力計の値が来ません")
        if ssh("true") == 0:
            log("動いているので停止のコマンドを送る:", args.off_cmd)
            ssh(args.off_cmd, timeout=8)
        for k in range(1, args.trials + 1):
            log(f"[{k}/{args.trials}] 電源を抜いてください（今 {m.last():.3f} W）")
            if not wait(lambda: m.last() is not None and m.last() < 0.05, 1800):
                raise SystemExit("電源が抜かれませんでした")
            log(f"[{k}] 電源が抜かれた。5 秒以上おいて挿してください")
            while True:  # 受信の残りを捨てる
                try:
                    sock.recvfrom(256)
                except BlockingIOError:
                    break
            if not wait(lambda: m.last() is not None and m.last() > 0.1, 1800, step=0.02):
                raise SystemExit("電源が入りませんでした")
            t_on = next(t for t, p in reversed(m.rows) if p <= 0.1) if any(p <= 0.1 for _, p in m.rows[-50:]) else m.rows[-1][0]
            log(f"[{k}] 電源投入")
            ready = {}

            def got_ready():
                try:
                    data, _ = sock.recvfrom(256)
                except BlockingIOError:
                    return None
                x = data.decode().split()
                if x[0] == "KAKIP_READY":
                    ready.update(t=time.time() - (float(x[2]) - float(x[1])), rc=int(x[3]), ok=int(x[4]),
                                 bt_ready=float(x[1]), bt_start=float(x[5]))
                    return True
                return None

            if not wait(got_ready, 240, step=0.02):
                log(f"[{k}] READY が来ません")
            t_ssh = None
            end = time.time() + 120
            while time.time() < end:
                m.poll()
                if ssh("true", timeout=8) == 0:
                    t_ssh = time.time()
                    break
                time.sleep(1)
            r = {"trial": k, "t_on": t_on}
            if ready:
                r.update(ready_s=ready["t"] - t_on, ready_J=m.energy(t_on, ready["t"]), rc=ready["rc"], bear=ready["ok"],
                         boottime_ready=ready["bt_ready"], boottime_service_start=ready["bt_start"])
            if t_ssh:
                r.update(ssh_s=t_ssh - t_on, ssh_J=m.energy(t_on, t_ssh))
            results.append(r)
            log(f"[{k}] 結果", json.dumps({a: (round(b, 3) if isinstance(b, float) else b) for a, b in r.items() if a != "t_on"}, ensure_ascii=False))
            ssh(args.off_cmd, timeout=8)
            log(f"[{k}] 停止のコマンドを送った。今すぐ電源を抜いてよい")
            wait(lambda: False, 20)
    finally:
        m.close()
        with open(os.path.join(args.out, "results.json"), "w") as f:
            json.dump(results, f, ensure_ascii=False, indent=1)
        log("終了。結果は", os.path.join(args.out, "results.json"))


if __name__ == "__main__":
    main()
