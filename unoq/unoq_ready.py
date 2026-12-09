#!/usr/bin/env python3
"""
UNO Q の起動時に動かし、「推論できる状態」になったことを Jetson に UDP で知らせる。
（systemd の unoq-ready.service から起動。Kakip の kakip_ready.py と同じ役）
SSD MobileNet V2（CPU 4 スレッド）を読み込んで 1 回推論し、KAKIP_READY を 0.5 s おきに 60 s 送る
（Jetson 側の kakip_boot_ready.py をそのまま使えるように、名前は KAKIP_ にそろえている）。
"""
import os
import socket
import time

JETSON = ("192.168.10.53", 5005)
BEAR = "/home/arduino/bear"


def bt():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def main():
    t_start = bt()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(f"KAKIP_BOOT {t_start:.3f} {bt():.3f}".encode(), JETSON)
    except OSError:
        pass
    os.chdir(BEAR)
    import numpy as np
    from ai_edge_litert.interpreter import Interpreter
    from PIL import Image
    it = Interpreter("ssd_mobilenet_v2_coco_quant_postprocess.tflite", num_threads=4)
    it.allocate_tensors()
    inp = it.get_input_details()[0]
    h, w = inp["shape"][1:3]
    x = np.asarray(Image.open("bear.jpg").convert("RGB").resize((w, h), Image.LANCZOS), dtype=np.uint8)[None]
    it.set_tensor(inp["index"], x)
    it.invoke()
    out = it.get_output_details()
    cls = it.get_tensor(out[1]["index"])[0]
    sc = it.get_tensor(out[2]["index"])[0]
    ok = int(int(cls[int(np.argmax(sc))]) == 21)  # COCO の bear（coco_labels.txt の 22 行目、0 始まりで 21）
    t_ready = bt()
    end = time.monotonic() + 60
    while time.monotonic() < end:
        try:
            sock.sendto(f"KAKIP_READY {t_ready:.3f} {bt():.3f} 0 {ok} {t_start:.3f}".encode(), JETSON)
        except OSError:
            pass
        time.sleep(0.5)


if __name__ == "__main__":
    main()
