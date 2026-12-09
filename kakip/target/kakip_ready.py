#!/usr/bin/env python3
"""
Kakip の起動時に動かし、「推論できる状態」になったことを Jetson に UDP で知らせる。
（systemd の kakip-ready.service から起動。Pi の bear-ready.service と同じ役）

1. 起動したら BOOT を送る
2. DRP-AI の SSD MobileNet V2 を読み込んで 1 回推論する（ssd_bench、DRP 前処理）
3. READY を送る。ネットワークがまだのこともあるので、0.5 s おきに 60 s 送り続ける
   送る内容：種類、推論が終わった時刻（CLOCK_BOOTTIME の秒）、送った時刻（同）、ssd_bench の終了コード
   Jetson は「受けた時刻 −（送った時刻 − 推論が終わった時刻）」で推論が終わった時刻を出す
"""
import socket
import subprocess
import time

JETSON = ("192.168.10.53", 5005)
BEAR = "/home/ubuntu/bear"


def bt():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def send_for(sock, msg_fn, sec, interval=0.5):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        try:
            sock.sendto(msg_fn().encode(), JETSON)
        except OSError:
            pass
        time.sleep(interval)


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    t_start = bt()
    try:
        sock.sendto(f"KAKIP_BOOT {t_start:.3f} {bt():.3f}".encode(), JETSON)
    except OSError:
        pass
    r = subprocess.run([f"{BEAR}/npu_bench/build/ssd_bench", "ssd_mnv2_drpai_v4", "bear.jpg", "drp", "1", "2"],
                       cwd=BEAR, capture_output=True, text=True)
    t_ready = bt()
    ok = "bear" in r.stdout
    send_for(sock, lambda: f"KAKIP_READY {t_ready:.3f} {bt():.3f} {r.returncode} {int(ok)} {t_start:.3f}", 60)


if __name__ == "__main__":
    main()
