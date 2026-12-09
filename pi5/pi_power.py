#!/usr/bin/env python3
"""
Raspberry Pi 5 の消費電力を KM003C で測る（Jetson 上で実行）

構成: 電源 → KM003C → Pi 5、KM003C のデータ用USB → Jetson
km003c-rs の `km003c adc stream` を裏で動かし続け、
状態（フェーズ）ごとに平均電力とエネルギーを計算する。
Pi 側の bear_power.py からの UDP の知らせで、起動完了・推論の区間を区切る。

測るフェーズ:
  1. idle        : 起動済み・何もしていない状態
  2. shutdown    : halt を送ってから電力が下がりきるまで
  3. off         : 停止中（POWER_OFF_ON_HALT=1）
  4. boot_ssh    : RTC で電力が上がってから SSH がつながるまで
     boot_ready  : RTC で電力が上がってから、推論できる状態（READY）まで
                   （Pi の systemd サービス bear-ready が起動時に bear_power.py を動かす）
  5. idle_after  : 起動直後のアイドル（下がりきるのを待つ区間）
  6. base_full / infer_full     : 直前のアイドル → 縮小＋推論を繰り返す区間
     base_invoke / infer_invoke : 直前のアイドル → 推論だけを繰り返す区間

出力: results/<日時>/raw.csv, phases.csv, events.json, inference.csv
"""
import argparse
import csv
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime

KM003C = os.path.expanduser("~/km003c-rs/target/release/km003c")

# 表示行: Seq VBUS IBUS Power CC1 CC2 D+ D-
LINE_RE = re.compile(
    r"^\s*(\d+)"
    r"\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)"
    r"\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s*$"
)


class Logger:
    """km003c adc stream を裏で動かし、サンプルを貯める"""

    def __init__(self, rate, serial=None):
        self.rate = rate
        self.samples = []  # (t[s], seq, v[V], i[A], p[W])  t は seq から計算
        self.lock = threading.Lock()
        self.host_t0 = None
        self.seq0 = None
        self.seq_offset = 0
        self.prev_seq = None
        self.first = threading.Event()
        sel = ["--serial", serial] if serial else []
        self.proc = subprocess.Popen(
            [KM003C, *sel, "adc", "stream", "-r", str(rate),
             "-d", "86400", "--every", "1"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
        self.th = threading.Thread(target=self._read, daemon=True)
        self.th.start()

    def _read(self):
        for line in self.proc.stdout:
            m = LINE_RE.match(line)
            if not m:
                continue
            seq_raw = int(m.group(1))
            # seq は 65536 ms で 0 に戻るので連続値に直す
            if self.prev_seq is not None and seq_raw < self.prev_seq - 1000:
                self.seq_offset += 65536
            self.prev_seq = seq_raw
            seq = seq_raw + self.seq_offset
            v = float(m.group(2))
            i = abs(float(m.group(3)))  # 向きの符号は捨てる
            with self.lock:
                if self.seq0 is None:
                    self.seq0 = seq
                    self.host_t0 = time.time()
                t = self.host_t0 + (seq - self.seq0) / 1000.0  # seq はミリ秒
                self.samples.append((t, seq, v, i, v * i))
            self.first.set()

    def latest_power(self):
        with self.lock:
            return self.samples[-1][4] if self.samples else None

    def stop(self):
        self.proc.send_signal(2)  # SIGINT（Ctrl+C と同じ）で止める
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def check_clock(self):
        """seq をミリ秒とした仮定が正しいかを、Jetson の時計と比べる"""
        with self.lock:
            if len(self.samples) < 2:
                return None
            dev = self.samples[-1][0] - self.samples[0][0]
        host = time.time() - self.host_t0
        return dev, host


class EventServer:
    """Pi の bear_power.py からの UDP の知らせを受け、ACK を返す"""

    def __init__(self, port):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", port))
        self.events = {}  # ev -> {"t": イベントの時刻(Jetson の時計), "msg": ...}
        self.lock = threading.Lock()
        self.th = threading.Thread(target=self._serve, daemon=True)
        self.th.start()

    def _serve(self):
        while True:
            data, addr = self.sock.recvfrom(65536)
            t_recv = time.time()
            try:
                msg = json.loads(data.decode())
                ev = msg["ev"]
            except (ValueError, KeyError):
                continue
            self.sock.sendto(f"ACK {ev}".encode(), addr)
            with self.lock:
                if ev not in self.events:  # 送り直しの重複は最初の 1 つだけ使う
                    # 送信の遅れ（イベントから送信まで）を差し引く
                    t_ev = t_recv - (msg["send_bt"] - msg["ev_bt"])
                    self.events[ev] = {"t": t_ev, "t_recv": t_recv, "msg": msg}
                    print(f"  ← {ev} を受信")

    def wait(self, ev, timeout):
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                if ev in self.events:
                    return self.events[ev]
            time.sleep(0.1)
        return None


class Abort(Exception):
    """途中で打ち切るが、それまでのデータは保存する"""


def ssh(host, cmd, timeout=None, show=False):
    r = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", host, cmd],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        timeout=timeout,
    )
    if show and (r.returncode != 0 or r.stderr.strip()):
        print(f"  ssh 終了コード {r.returncode}")
        if r.stdout.strip():
            print("  stdout:", r.stdout.strip()[-2000:])
        if r.stderr.strip():
            print("  stderr:", r.stderr.strip()[-2000:])
    return r.returncode


def ssh_ok(host):
    try:
        return ssh(host, "true", timeout=6) == 0
    except subprocess.TimeoutExpired:
        return False


def wait_power(logger, cond, timeout):
    """電力が cond を満たすまで待つ。満たした時刻を返す"""
    end = time.time() + timeout
    while time.time() < end:
        p = logger.latest_power()
        if p is not None and cond(p):
            return time.time()
        time.sleep(0.05)
    return None


def summarize(samples, t0, t1):
    seg = [s for s in samples if t0 <= s[0] <= t1]
    if len(seg) < 2:
        return None
    energy = 0.0
    for a, b in zip(seg, seg[1:]):
        energy += (a[4] + b[4]) / 2 * (b[0] - a[0])  # 台形積分 [J]
    ps = [s[4] for s in seg]
    dur = seg[-1][0] - seg[0][0]
    return {
        "duration_s": dur,
        "n": len(seg),
        "mean_w": energy / dur if dur > 0 else float("nan"),
        "min_w": min(ps),
        "max_w": max(ps),
        "energy_j": energy,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pi", required=True, help="Pi の SSH 先（例: tamura@192.168.10.52）")
    ap.add_argument("--jetson-ip", required=True, help="Pi から見た Jetson の IP（UDP の送り先）")
    ap.add_argument("--port", type=int, default=5005, help="UDP のポート")
    ap.add_argument("--serial", help="KM003C のシリアル（例: pi01 は 079712、kakip は 080480）")
    ap.add_argument("--rate", type=int, default=50, choices=[2, 10, 50, 1000])
    ap.add_argument("--idle", type=float, default=180, help="アイドルを測る秒数")
    ap.add_argument("--wake", type=float, default=120,
                    help="RTC で起きるまでの秒数（シャットダウン命令から）")
    ap.add_argument("--off-threshold", type=float, default=0.5,
                    help="これ未満の電力を「停止した」とみなす [W]")
    ap.add_argument("--boot-threshold", type=float, default=0.5,
                    help="これを超えたら「起動が始まった」とみなす [W]")
    ap.add_argument("--base", type=float, default=30, help="推論の直前に測るアイドルの秒数")
    ap.add_argument("--loop", type=float, default=60, help="推論を繰り返す秒数")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--image", default="/app/coral-test/bear.jpg",
                    help="推論に使う画像（コンテナ内のパス）")
    ap.add_argument("--docker-image", default="coral-test")
    ap.add_argument("--skip-off", action="store_true", help="停止・起動を測らない")
    ap.add_argument("--skip-infer", action="store_true", help="推論を測らない")
    args = ap.parse_args()

    if not ssh_ok(args.pi):
        sys.exit(f"{args.pi} に SSH（鍵認証）でつながりません")
    if not args.skip_off:
        # 測り始める前に、パスワードなしで sudo できるかと RTC があるかを確かめる
        if ssh(args.pi, "sudo -n true", timeout=10, show=True) != 0:
            sys.exit("Pi でパスワードなしの sudo ができません（sudo -n true が失敗）")
        if ssh(args.pi, "sudo -n test -e /sys/class/rtc/rtc0/wakealarm",
               timeout=10, show=True) != 0:
            sys.exit("Pi に /sys/class/rtc/rtc0/wakealarm がありません")
        if ssh(args.pi, "systemctl is-enabled bear-ready.service",
               timeout=10) != 0:
            print("注意: Pi の bear-ready.service が有効になっていません。"
                  "boot_ready は測れません")

    outdir = os.path.join("results", datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(outdir, exist_ok=True)

    evs = EventServer(args.port)
    lg = Logger(args.rate, args.serial)
    if not lg.first.wait(15):
        lg.stop()
        sys.exit("KM003C からデータが来ません")
    time.sleep(2)  # 立ち上がりを捨てる

    phases = []  # (name, t0, t1)
    infer_rows = []

    def mark(name, t0, t1):
        phases.append((name, t0, t1))
        print(f"[{name}] {t1 - t0:.1f} s")

    def run_loop(what):
        # 直前のアイドル
        print(f"base_{what} を {args.base:.0f} 秒測ります")
        t0 = time.time()
        time.sleep(args.base)
        mark(f"base_{what}", t0, time.time())
        # 推論を繰り返す（Docker の起動とモデルの読み込みは区間に入れない）
        print(f"推論（{what}）を {args.loop:.0f} 秒繰り返します")
        cmd = (f"docker run --rm --network host "
               f"-v $HOME/edge-bear-detect:/app {args.docker_image} "
               f"python3 /app/coral-test/bear_power.py --mode loop --what {what} "
               f"--duration {args.loop} --threads {args.threads} "
               f"--image {args.image} --notify {args.jetson_ip}:{args.port}")
        try:
            ssh(args.pi, cmd, timeout=args.loop + 120, show=True)
        except subprocess.TimeoutExpired:
            print("  推論のコマンドが時間内に終わりませんでした")
        end = evs.wait(f"LOOP_END_{what}", 5)
        if end is None:
            print(f"  LOOP_END_{what} を受信できませんでした")
            return
        m = end["msg"]
        t1 = end["t"]
        t0 = t1 - m["loop_s"]  # 実際にループを始めた時刻
        mark(f"infer_{what}", t0, t1)
        infer_rows.append({"what": what, **{k: m[k] for k in (
            "n", "loop_s", "median_ms", "mean_ms", "backend", "image",
            "top")}})

    try:
        # 1. アイドル
        print(f"idle を {args.idle:.0f} 秒測ります")
        t0 = time.time()
        time.sleep(args.idle)
        mark("idle", t0, time.time())

        if not args.skip_off:
            # 2. シャットダウン（RTC のアラームを仕掛けてから止める）
            print(f"RTC アラームを {args.wake:.0f} 秒後にセットして、Pi をシャットダウンします")
            cmd = ("echo 0 | sudo -n tee /sys/class/rtc/rtc0/wakealarm >/dev/null && "
                   f"echo +{int(args.wake)} | sudo -n tee /sys/class/rtc/rtc0/wakealarm >/dev/null && "
                   "cat /sys/class/rtc/rtc0/wakealarm")
            if ssh(args.pi, cmd, timeout=10, show=True) != 0:
                print("RTC アラームをセットできませんでした。停止せずに打ち切ります")
                raise Abort
            t0 = time.time()
            # 停止の命令は SSH の切断で 255 が返ることがあるので、終了コードでは判断しない
            try:
                ssh(args.pi, "sudo -n halt", timeout=10)
            except subprocess.TimeoutExpired:
                pass
            t_down = wait_power(lg, lambda p: p < args.off_threshold, 120)
            if t_down is None:
                print(f"120 秒たっても {args.off_threshold} W 未満になりません。"
                      "停止の命令が効いていないか、POWER_OFF_ON_HALT が効いていない可能性。"
                      "ここで打ち切ります")
                mark("shutdown", t0, time.time())
                raise Abort
            mark("shutdown", t0, t_down)

            # 3. 停止中（RTC で起きて電力が上がるまで）
            print("停止中。RTC で起きるのを待っています")
            time.sleep(3)  # 落ち着くまで待つ
            tb = wait_power(lg, lambda p: p > args.boot_threshold,
                            args.wake + 120)
            if tb is None:
                print("RTC で起きませんでした。Pi は止まったままです"
                      "（手元で電源ボタンを押す必要あり）")
                mark("off", t_down + 3, time.time())
                raise Abort
            with lg.lock:
                rise = [s for s in lg.samples
                        if s[0] >= t_down + 3 and s[4] > args.boot_threshold]
            if rise:
                tb = rise[0][0]
            mark("off", t_down + 3, tb - 1)  # 立ち上がりの直前 1 秒は除く

            # 4. 起動（SSH まで、READY まで）
            while not ssh_ok(args.pi):
                time.sleep(0.5)
            mark("boot_ssh", tb, time.time())
            ready = evs.wait("READY", 180)
            if ready is None:
                print("READY を受信できませんでした（bear-ready.service を確認）")
            else:
                mark("boot_ready", tb, ready["t"])
                m = ready["msg"]
                # Pi の起動からの経過時間（カーネル起動から。電源投入〜カーネルは含まない）
                print(f"  Pi のカーネル起動から: Python 開始 {m['proc_bt']:.1f} s、"
                      f"モデル読み込み完了 {m['model_bt']:.1f} s、"
                      f"推論できる状態 {m['ev_bt']:.1f} s（{m['backend']}、{m['top']}）")

            # 5. 起動直後のアイドル
            print(f"idle_after を {args.idle:.0f} 秒測ります")
            t0 = time.time()
            time.sleep(args.idle)
            mark("idle_after", t0, time.time())

        # 6. 推論
        if not args.skip_infer:
            run_loop("full")
            run_loop("invoke")
    except Abort:
        print("途中で打ち切りました。ここまでのデータを保存します")
    finally:
        chk = lg.check_clock()
        lg.stop()

    with lg.lock:
        samples = list(lg.samples)

    with open(os.path.join(outdir, "raw.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_unix", "seq", "vbus_v", "ibus_a", "power_w"])
        w.writerows(samples)

    with open(os.path.join(outdir, "events.json"), "w") as f:
        json.dump(evs.events, f, ensure_ascii=False, indent=1)

    rows = []
    summ = {}
    for name, t0, t1 in phases:
        s = summarize(samples, t0, t1)
        if s:
            rows.append({"phase": name, **s})
            summ[name] = s
    with open(os.path.join(outdir, "phases.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["phase", "duration_s", "n", "mean_w",
                                          "min_w", "max_w", "energy_j"])
        w.writeheader()
        w.writerows(rows)

    print()
    print(f"{'phase':<14}{'時間[s]':>9}{'平均[W]':>9}{'最小[W]':>9}{'最大[W]':>9}{'エネルギー[J]':>14}")
    for r in rows:
        print(f"{r['phase']:<14}{r['duration_s']:>9.2f}{r['mean_w']:>9.3f}"
              f"{r['min_w']:>9.3f}{r['max_w']:>9.3f}{r['energy_j']:>14.2f}")

    # 推論 1 回あたり
    out_rows = []
    for r in infer_rows:
        what = r["what"]
        inf = summ.get(f"infer_{what}")
        base = summ.get(f"base_{what}")
        if not inf or r["n"] == 0:
            continue
        e_total = inf["energy_j"] / r["n"]
        e_marg = ((inf["mean_w"] - base["mean_w"]) * inf["duration_s"] / r["n"]
                  if base else float("nan"))
        out_rows.append({
            **r,
            "per_s": r["n"] / r["loop_s"],
            "mean_w": inf["mean_w"],
            "base_w": base["mean_w"] if base else float("nan"),
            "energy_per_inf_mj": e_total * 1000,
            "marginal_per_inf_mj": e_marg * 1000,
        })
    if out_rows:
        with open(os.path.join(outdir, "inference.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
            w.writeheader()
            w.writerows(out_rows)
        print()
        print("推論 1 回あたり（全体＝その間の電力すべて、上乗せ＝直前のアイドルを引いた分）")
        for r in out_rows:
            print(f"  {r['what']:<7} {r['backend']}: {r['n']} 回、{r['per_s']:.1f} 回/s、"
                  f"中央値 {r['median_ms']:.1f} ms、平均 {r['mean_w']:.3f} W"
                  f"（アイドル {r['base_w']:.3f} W）、"
                  f"全体 {r['energy_per_inf_mj']:.1f} mJ/回、"
                  f"上乗せ {r['marginal_per_inf_mj']:.1f} mJ/回、検出 {r['top']}")

    if chk:
        dev, host = chk
        print(f"\n時計の確認: seq から {dev:.1f} s、Jetson の時計で {host:.1f} s"
              "（大きくずれていたら seq=ミリ秒の仮定が誤り）")
    print(f"保存先: {outdir}")


if __name__ == "__main__":
    main()