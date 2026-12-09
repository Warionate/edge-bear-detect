#!/usr/bin/env python3
"""
Linux を起動したあとも Kakip の CM33 が動き続けているかを確かめる（Jetson 上で実行）。

Linux からは CM33 の SRAM を読めない（バスエラー）ので、次の順で調べる。
  1. U-Boot で CM33 を起動し、カウンタを読む
  2. Linux を起動して wait 秒待つ
  3. 再起動して U-Boot で止め、SRAM の値を読む
CM33 が Linux の間も動いていれば、時刻のカウンタは「CM33 の起動から再起動まで」の分だけ進んでいる。
Linux の起動中に止まったなら、そこで値が止まる。再起動で SRAM が消える場合は判定できない。

例: python3 kakip_cm33_alive.py --out ../power/results/kakip-cm33-alive-20261109
"""
import argparse
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kakip_cm33_try as t  # noqa: E402

sc = t.sc
RE = re.compile(r"080f0000:\s+([0-9a-f]{8})\s+([0-9a-f]{8})\s+([0-9a-f]{8})")


def stop_uboot(fd):
    text = ""
    for attempt in range(8):
        try:
            x = t.ssh("sudo -n systemctl reboot", timeout=15)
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
                text += sc.wait_for(fd, ["=> "], 15)
                if "=> " in text:
                    return text
                raise RuntimeError("U-Boot のプロンプトに入れません")
        if seen:
            raise RuntimeError("シリアルの出力はあったが U-Boot を止められません")
    raise RuntimeError("再起動の命令が届きません")


def read_counter(fd):
    out = sc.send(fd, f"md.l {t.ADDR:#x} 3", 0.5) + sc.wait_for(fd, ["=> "], 5)
    m = RE.search(out)
    return tuple(int(x, 16) for x in m.groups()) if m else None, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--wait", type=float, default=120)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    subprocess.run(["sudo", "-n", "chmod", "o+rw", sc.DEV], check=True)
    fd = sc.open_tty()
    log = ""
    try:
        sc.read_for(fd, 0.5)
        log += stop_uboot(fd)
        for line in t.CM33:
            out = sc.send(fd, line, 0.4) + sc.wait_for(fd, ["=> "], 8)
            log += f"\n$$$ {line}\n{out}"
        t_start = time.time()
        time.sleep(3)
        v0, out = read_counter(fd)
        log += out
        print("CM33 起動直後:", v0, flush=True)
        if not v0 or v0[0] != 0x4B414B49:
            raise RuntimeError("CM33 のカウンタが読めません")
        os.write(fd, b"boot\r")
        if not t.wait_ssh(240):
            raise RuntimeError("Linux が起動しません")
        t_linux = time.time()
        print(f"Linux 起動まで {t_linux - t_start:.0f} s（CM33 の起動から）", flush=True)
        time.sleep(args.wait)
        up = t.ssh("cut -d. -f1 /proc/uptime").stdout.strip()
        print("Linux の uptime:", up, flush=True)
        sc.read_for(fd, 0.5)
        t_reboot = time.time()
        log += stop_uboot(fd)
        v1, out = read_counter(fd)
        log += out
        time.sleep(3)
        v2, out2 = read_counter(fd)
        log += out2
        dt_real = t_reboot - t_start
        print("再起動後の 1 回目:", v1, flush=True)
        print("再起動後の 2 回目（3 s 後）:", v2, flush=True)
        print(f"CM33 の起動から再起動の命令まで {dt_real:.0f} s", flush=True)
        if v1 and v1[0] == 0x4B414B49:
            print(f"SRAM の時刻カウンタ {v1[2] / 1000:.1f} s、カウンタ {v1[1]}", flush=True)
            if v2 and v2[2] != v1[2]:
                print("→ U-Boot に戻っても CM33 が動き続けている（再起動でリセットされていない）", flush=True)
        else:
            print("→ SRAM の印が消えていて判定できない", flush=True)
        os.write(fd, b"boot\r")
    finally:
        with open(os.path.join(args.out, "serial.log"), "w") as f:
            f.write(log)
        print("SSH で戻った:", t.wait_ssh(240), flush=True)
        subprocess.run(["sudo", "-n", "chmod", "o-rw", sc.DEV])


if __name__ == "__main__":
    main()
