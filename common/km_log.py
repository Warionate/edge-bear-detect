#!/usr/bin/env python3
"""
KM003C を時刻つきで記録し続ける（Jetson 上で実行）
`km003c adc stream` の各行に Jetson の時刻（time.time()）を付けて CSV に書く。
区切りの印は別のターミナルから mark.txt に「時刻,名前」を追記する（--mark で）。

例:
  python3 km_log.py --serial 080480 --out results/kakip-test/raw.csv
  python3 km_log.py --mark results/kakip-test gdm_stop
  python3 km_log.py --serial 080480 --no-reset --keep --out results/kakip-session/raw.csv

--no-reset  km003c に USB リセットをさせない（リセットのたびに 080480 が USB から外れることがあるため）
--keep      km003c が終わっても数秒おいて起動し直し、同じ CSV に追記し続ける（長時間の記録用）
"""
import argparse
import os
import subprocess
import sys
import time

KM003C = os.path.expanduser("~/km003c-rs/target/release/km003c")


def stream(args, f):
    """km003c を 1 回起動して、終わるまで CSV に書く。書いた行数を返す"""
    sel = ["--serial", args.serial] if args.serial else []
    if args.no_reset:
        sel.append("--no-reset")
    proc = subprocess.Popen(
        [KM003C, *sel, "adc", "stream", "-r", str(args.rate),
         "-d", "86400", "--every", "1"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    n = 0
    try:
        for line in proc.stdout:
            x = line.split()
            if len(x) < 4:
                continue
            try:
                seq = int(x[0])
                v, i, p = float(x[1]), abs(float(x[2])), abs(float(x[3]))
            except ValueError:
                continue
            f.write(f"{time.time():.3f},{seq},{v:.4f},{i:.4f},{p:.4f}\n")
            f.flush()
            n += 1
    finally:
        proc.terminate()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", help="KM003C のシリアル（pi01 は 079712、kakip は 080480）")
    ap.add_argument("--rate", type=int, default=50, choices=[2, 10, 50, 1000])
    ap.add_argument("--out", help="出力する CSV")
    ap.add_argument("--no-reset", action="store_true", help="km003c に USB リセットをさせない")
    ap.add_argument("--keep", action="store_true", help="km003c が終わっても起動し直して追記し続ける")
    ap.add_argument("--mark", nargs=2, metavar=("DIR", "NAME"),
                    help="DIR/mark.txt に今の時刻と NAME を追記して終わる")
    args = ap.parse_args()

    if args.mark:
        d, name = args.mark
        with open(os.path.join(d, "mark.txt"), "a") as f:
            f.write(f"{time.time():.3f},{name}\n")
        return
    if not args.out:
        sys.exit("--out か --mark を指定してください")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    new = not (args.keep and os.path.exists(args.out) and os.path.getsize(args.out) > 0)
    with open(args.out, "w" if new else "a") as f:
        if new:
            f.write("t,seq,v,i,p\n")
            f.flush()
        try:
            while True:
                n = stream(args, f)
                if not args.keep:
                    break
                print(time.strftime("%H:%M:%S"), f"km003c が終了（{n} 行）。10 秒後に起動し直す", file=sys.stderr, flush=True)
                time.sleep(10)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
