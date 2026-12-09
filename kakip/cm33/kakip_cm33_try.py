#!/usr/bin/env python3
"""
Kakip の CM33 で自作の Zephyr プログラムを動かしてみる（Jetson 上で実行）。

手順:
  1. zephyr.bin を Kakip の /boot/zephyr_counter.bin に置く
  2. Linux のアイドル電力を測る → 再起動 → シリアルで U-Boot を止める
  3. Zephyr の rzv2h_evk の手順（boards/renesas/rzv2h_evk/doc/index.rst）で CM33 を起動する
     レジスタの書き込みはその場限りで、saveenv はしない
  4. md.l でカウンタを読み、増えているか確かめる
  5. boot で Linux を起動し、カウンタが動き続けるかを /dev/mem で読む。電力も測る

例: python3 kakip_cm33_try.py --bin build-counter/zephyr/zephyr.bin --out ../power/results/kakip-cm33-20261109
"""
import argparse
import csv
import os
import re
import signal
import statistics as st
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KAKIP_DIR = os.path.dirname(HERE)
COMMON_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "common"))
sys.path.insert(0, KAKIP_DIR)
import serial_cmd as sc  # noqa: E402

HOST = "ubuntu@192.168.10.54"
ADDR = 0x080F0000
CM33 = """dcache off
mw.l 0x10420D2C 0x02000000
mw.l 0x1043080c 0x08003000
mw.l 0x10430810 0x18003000
mw.l 0x10420604 0x00040004
mw.l 0x10420C1C 0x00003100
mw.l 0x10420C0C 0x00000001
mw.l 0x10420904 0x00380008
mw.l 0x10420904 0x00380038
ext4load mmc 0:2 0x08003000 boot/zephyr_counter.bin
mw.l 0x10420C0C 0x00000000
dcache on""".splitlines()

READ = ("python3 -c \"import mmap,os,struct;f=os.open('/dev/mem',os.O_RDONLY|os.O_SYNC);"
        f"m=mmap.mmap(f,4096,mmap.MAP_SHARED,mmap.PROT_READ,offset={ADDR:#x});"
        "print('%08x %d %d'%struct.unpack('<III',m[:12]))\"")


def ssh(cmd, timeout=25):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", HOST, cmd],
                          capture_output=True, text=True, timeout=timeout)


def wait_ssh(limit):
    end = time.time() + limit
    while time.time() < end:
        try:
            if ssh("true", timeout=10).returncode == 0:
                return True
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    marks = []

    def mark(n):
        marks.append((time.time(), n))
        print(time.strftime("%H:%M:%S"), n, flush=True)

    subprocess.run(["scp", "-q", "-o", "BatchMode=yes", args.bin, f"{HOST}:/tmp/zephyr_counter.bin"], check=True, timeout=60)
    r = ssh("sudo -n install -m 755 /tmp/zephyr_counter.bin /boot/zephyr_counter.bin && ls -la /boot/zephyr_counter.bin && sha256sum /boot/zephyr_counter.bin")
    print(r.stdout.strip(), r.stderr.strip(), flush=True)

    subprocess.run(["sudo", "-n", "chmod", "o+rw", sc.DEV], check=True)
    log = subprocess.Popen(["python3", os.path.join(COMMON_DIR, "km_log.py"), "--serial", "080480", "--rate", "50",
                            "--out", os.path.join(args.out, "raw.csv")])
    fd = sc.open_tty()
    text = ""
    ok = False
    try:
        time.sleep(5)
        mark("linux0_start")
        time.sleep(60)
        mark("linux0_end")
        sc.read_for(fd, 0.5)
        stopped = False
        for attempt in range(6):
            try:
                x = ssh("sudo -n systemctl reboot", timeout=15)
                print(f"reboot 送信 {attempt}: rc={x.returncode}", flush=True)
            except subprocess.TimeoutExpired:
                print(f"reboot 送信 {attempt}: タイムアウト", flush=True)
            end = time.time() + 30
            seen = False
            while time.time() < end:
                s = sc.read_for(fd, 0.2)
                text += s
                if s.strip():
                    seen = True
                    end = max(end, time.time() + 70)
                if "Hit any key" in text:
                    for _ in range(15):
                        os.write(fd, b"\r")
                        text += sc.read_for(fd, 0.1)
                    stopped = True
                    break
            if stopped or seen:
                break
        text += sc.wait_for(fd, ["=> "], 15)
        if "=> " not in text:
            raise RuntimeError("U-Boot のプロンプトに入れません")
        for line in CM33:
            out = sc.send(fd, line, 0.4)
            out += sc.wait_for(fd, ["=> "], 8)
            text += f"\n$$$ {line}\n{out}"
            print("$", line, "->", " ".join(out.split())[-70:], flush=True)
        vals = []
        for k in range(4):
            out = sc.send(fd, f"md.l {ADDR:#x} 3", 0.5) + sc.wait_for(fd, ["=> "], 5)
            text += f"\n$$$ md {k}\n{out}"
            print(out.replace("\r", "").strip().splitlines()[-2:], flush=True)
            m = re.search(r"080f0000:\s+([0-9a-f]{8})\s+([0-9a-f]{8})\s+([0-9a-f]{8})", out)
            vals.append(tuple(int(x, 16) for x in m.groups()) if m else None)
            time.sleep(2)
        ok = all(vals) and vals[0][0] == 0x4B414B49 and vals[-1][1] > vals[0][1]
        print("CM33 のカウンタが増えている:", ok, vals, flush=True)
        mark("uboot_cm33_start")
        time.sleep(30)
        mark("uboot_cm33_end")
        os.write(fd, b"boot\r")
    finally:
        with open(os.path.join(args.out, "serial.log"), "w") as f:
            f.write(text)
        back = wait_ssh(240)
        print("SSH で戻った:", back, flush=True)
        if not back:
            os.write(fd, b"reset\r")
        if back:
            time.sleep(10)
            # Linux から /dev/mem で読むとバスエラーになる（2026-11-09）ので読まない
            for k in range(0):
                try:
                    x = ssh("sudo -n " + READ, timeout=20)
                    print("Linux から読む:", x.stdout.strip(), x.stderr.strip()[-120:], flush=True)
                except subprocess.TimeoutExpired:
                    print("timeout", flush=True)
                time.sleep(3)
            time.sleep(120)
            mark("linux1_start")
            time.sleep(60)
            mark("linux1_end")
        log.send_signal(signal.SIGINT)
        log.wait(timeout=15)
        subprocess.run(["sudo", "-n", "chmod", "o-rw", sc.DEV])
    with open(os.path.join(args.out, "mark.txt"), "w") as f:
        for t, n in marks:
            f.write(f"{t:.3f},{n}\n")
    rows = [(float(r["t"]), float(r["p"])) for r in csv.DictReader(open(os.path.join(args.out, "raw.csv")))]
    m = dict((n, t) for t, n in marks)
    for a in ("linux0", "uboot_cm33", "linux1"):
        if a + "_start" in m:
            x = [p for t, p in rows if m[a + "_start"] <= t < m[a + "_end"]]
            if not x:
                print(a, "データなし")
                continue
            print(f"{a}: 平均 {st.mean(x):.3f} W、SD {st.pstdev(x):.3f}、n={len(x)}")


if __name__ == "__main__":
    main()
