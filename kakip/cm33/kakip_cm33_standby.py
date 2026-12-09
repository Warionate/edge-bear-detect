#!/usr/bin/env python3
"""
Kakip で「CM33 だけ残して、ほかの PLL を順に止めたとき」の電力を測る（Jetson 上で実行）。

CM33 のプログラムは app_standby（Zephyr）。起動直後に WDT0 を有効にし、決めた時刻に PLL を止めていき、
最後に WDT0 の更新をやめてシステム全体をリセットする。途中で CM33 が止まった場合も WDT0 でリセットされる。

手順:
  1. zephyr.bin を Kakip の /boot/zephyr_standby.bin に置く
  2. Linux のアイドルを測る → 再起動 → シリアルで U-Boot を止める → U-Boot のプロンプトを測る
  3. （--phy-down のとき）U-Boot から PHY を power down にして測る
  4. CM33 を起動する。以後は CM33 の予定表（SCHED）どおりに段階が進む
  5. シリアルに起動メッセージがもう一度出たら「リセットされた」と判定し、Linux が SSH で戻るのを待つ

例: python3 kakip_cm33_standby.py --bin build-standby/zephyr/zephyr.bin --out ../power/results/kakip-cm33-standby-20261111
"""
import argparse
import csv
import os
import signal
import statistics as st
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kakip_cm33_alive as alive  # noqa: E402

t = alive.t
sc = t.sc
COMMON_DIR = t.COMMON_DIR

# app_standby/src/main.c の SCHED（CM33 の中の秒数）
SCHED_CM33 = [40, 70, 110, 140, 170, 200, 230, 260]
# CM33 の空ループの待ちは実時間の約 0.813 倍で進む（2026-11-11 の 1 回目：予定 230.2 s が 187.25 s）
SCALE = 187.25 / 230.2
SCHED = [x * SCALE for x in SCHED_CM33]
NAMES = ["cm33_base", "pll_unused_off", "pllca55_off", "plleth_off", "pllddr0_off", "plldty_off", "pllcln_off", "others_off"]
CM33 = [x.replace("zephyr_counter.bin", "zephyr_standby.bin") for x in t.CM33]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--phy-down", action="store_true", help="CM33 の起動前に U-Boot から PHY を power down にする")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    marks = []

    def mark(n, when=None):
        marks.append((when if when is not None else time.time(), n))
        print(time.strftime("%H:%M:%S"), n, flush=True)

    subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", args.bin,
                    f"{t.HOST}:/tmp/zephyr_standby.bin"], check=True, timeout=60)
    r = t.ssh("sudo -n install -m 755 /tmp/zephyr_standby.bin /boot/zephyr_standby.bin && sync && sha256sum /boot/zephyr_standby.bin")
    print(r.stdout.strip(), r.stderr.strip(), flush=True)
    if r.returncode != 0:
        sys.exit("zephyr_standby.bin を置けません")

    subprocess.run(["sudo", "-n", "chmod", "o+rw", sc.DEV], check=True)
    log = subprocess.Popen(["python3", os.path.join(COMMON_DIR, "km_log.py"), "--serial", "080480", "--rate", "50",
                            "--out", os.path.join(args.out, "raw.csv")])
    fd = sc.open_tty()
    text = ""
    reset_after = None
    try:
        time.sleep(8)
        if os.path.getsize(os.path.join(args.out, "raw.csv")) < 500:
            raise RuntimeError("電力計の記録が始まっていません（USB から外れた可能性）。Kakip には何もしていません")
        mark("linux0_start")
        time.sleep(40)
        mark("linux0_end")
        sc.read_for(fd, 0.5)
        text += alive.stop_uboot(fd)
        time.sleep(5)
        mark("uboot_start")
        time.sleep(30)
        mark("uboot_end")
        if args.phy_down:
            for line in ["mii read 3 0", "mii write 3 0 0x1940", "mii read 3 0"]:
                out = sc.send(fd, line, 0.4) + sc.wait_for(fd, ["=> "], 6)
                text += f"\n$$$ {line}\n{out}"
                print("$", line, "->", " ".join(out.split())[-60:], flush=True)
            time.sleep(8)
            mark("uboot_phy_down_start")
            time.sleep(30)
            mark("uboot_phy_down_end")
        t_start = None
        for line in CM33:
            if line.startswith("mw.l 0x10420C0C 0x00000000"):
                t_start = time.time()
            out = sc.send(fd, line, 0.4)
            out += sc.wait_for(fd, ["=> "], 8)
            text += f"\n$$$ {line}\n{out}"
            print("$", line, "->", " ".join(out.split())[-70:], flush=True)
        print("CM33 起動:", time.strftime("%H:%M:%S", time.localtime(t_start)), flush=True)
        out = sc.send(fd, "md.l 0x080f0000 4", 0.5) + sc.wait_for(fd, ["=> "], 5)
        text += f"\n$$$ md\n{out}"
        print(out.replace("\r", "").strip().splitlines()[-2:], flush=True)

        # リセット（起動メッセージ）を待つ。予定の終わり＋60 s まで
        limit = t_start + SCHED_CM33[-1] + 90
        buf = ""
        while time.time() < limit:
            s = sc.read_for(fd, 0.5)
            if s:
                buf += s
                text += s
            if "NOTICE" in buf or "U-Boot 20" in buf:
                reset_after = time.time() - t_start
                break
        print("リセットされた:", reset_after is not None, "CM33 起動からの秒数:", reset_after, flush=True)
        if reset_after is not None:
            # U-Boot を止めて CM33 が SRAM に残した値を読み、そのあと boot する（止められなければそのまま起動する）
            end = time.time() + 25
            while time.time() < end and "Hit any key" not in buf:
                s = sc.read_for(fd, 0.2)
                buf += s
                text += s
            if "Hit any key" in buf:
                for _ in range(15):
                    os.write(fd, b"\r")
                    text += sc.read_for(fd, 0.1)
                out = sc.wait_for(fd, ["=> "], 10)
                text += out
                out = sc.send(fd, "md.l 0x080f0000 8", 0.5) + sc.wait_for(fd, ["=> "], 5)
                text += f"\n$$$ md after reset\n{out}"
                print("リセット後の SRAM:", out.replace("\r", "").strip().splitlines()[-3:], flush=True)
                os.write(fd, b"boot\r")
        # 段階ごとの区間（切り替えの 5 s 後から、次の切り替えの 2 s 前まで。リセットより前のものだけ）
        bounds = [0] + SCHED
        end_all = reset_after if reset_after is not None else SCHED[-1]
        for k, name in enumerate(NAMES):
            a, b = bounds[k] + 5, min(bounds[k + 1], end_all) - 2
            if b - a >= 5:
                marks.append((t_start + a, name + "_start"))
                marks.append((t_start + b, name + "_end"))
        if reset_after is None:
            print("リセットされないので U-Boot に reset を送る（CA55 が止まっていれば効かない）", flush=True)
            os.write(fd, b"\rreset\r")
        text += sc.read_for(fd, 30)
    finally:
        with open(os.path.join(args.out, "serial.log"), "w") as f:
            f.write(text)
        back = t.wait_ssh(300)
        print("SSH で戻った:", back, flush=True)
        if back:
            time.sleep(60)
            mark("linux1_start")
            time.sleep(40)
            mark("linux1_end")
        log.send_signal(signal.SIGINT)
        log.wait(timeout=15)
        subprocess.run(["sudo", "-n", "chmod", "o-rw", sc.DEV])
    marks.sort()
    with open(os.path.join(args.out, "mark.txt"), "w") as f:
        for tt, n in marks:
            f.write(f"{tt:.3f},{n}\n")
    with open(os.path.join(args.out, "events.txt"), "w") as f:
        f.write(f"t_start={t_start}\nreset_after={reset_after}\nsched={SCHED}\nphy_down={args.phy_down}\n")
    rows = [(float(r["t"]), float(r["p"])) for r in csv.DictReader(open(os.path.join(args.out, "raw.csv")))]
    m = dict((n, tt) for tt, n in marks)
    for a in ["linux0", "uboot", "uboot_phy_down"] + NAMES + ["linux1"]:
        if a + "_start" in m and a + "_end" in m:
            x = [p for tt, p in rows if m[a + "_start"] <= tt < m[a + "_end"]]
            if x:
                print(f"{a:<18} {m[a + '_end'] - m[a + '_start']:5.1f} s  平均 {st.mean(x):.3f} W  SD {st.pstdev(x):.3f}  最小 {min(x):.3f}")


if __name__ == "__main__":
    main()
