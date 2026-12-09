#!/usr/bin/env python3
"""UNO Q：PIR の反応（アプリ main.py からの UDP "PIR 1 <time> <mcu_ms>"）を受けたら、C270 で撮って推論する（起きたまま）。
~/bear/ で ~/bear-venv/bin/python unoq_pir_cam.py として動かす。撮影中に来た反応は数えるだけで捨てる。
撮り方は unoq_cam_wake.py の --fast と同じ（v4l2-ctl の MJPEG を直接読み、明るさが落ち着いた 1 枚を推論）。
出力：pir_日時/events.csv（反応ごとの時刻と各段階の時間）、tN.jpg"""
import argparse
import csv
import glob
import os
import socket
import subprocess
import time

import cv2
import numpy as np
from ai_edge_litert.interpreter import Interpreter

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=5007)
ap.add_argument("--w", type=int, default=640)
ap.add_argument("--h", type=int, default=480)
ap.add_argument("--k", type=int, default=5)
ap.add_argument("--tol", type=float, default=2.0)
ap.add_argument("--maxf", type=int, default=150)
ap.add_argument("--threads", type=int, default=4)
ap.add_argument("--n", type=int, default=10, help="この回数撮ったら終わる")
a = ap.parse_args()

out = time.strftime("pir_%Y%m%d_%H%M%S"); os.makedirs(out, exist_ok=True)
f = open(f"{out}/events.csv", "w", newline=""); w = csv.writer(f)
w.writerow(["n", "t_app", "mcu_ms", "t_recv", "udp_ms", "first_s", "stable_s", "stable_idx", "result_s", "infer_ms",
            "top", "score", "skipped_before"])

labels = [x.strip() for x in open("coco_labels.txt")]
it = Interpreter("ssd_mobilenet_v2_coco_quant_postprocess.tflite", num_threads=a.threads)
it.allocate_tensors()
inp = it.get_input_details()[0]; H, W = inp["shape"][1:3]; od = it.get_output_details()
it.set_tensor(inp["index"], np.zeros((1, H, W, 3), np.uint8)); it.invoke()


def find_c270():
    for d in glob.glob("/sys/class/video4linux/video*"):
        try:
            if "C270" in open(d + "/name").read() and open(d + "/index").read().strip() == "0":
                return "/dev/" + os.path.basename(d)
        except OSError:
            pass
    return None


def capture(t0):
    dev = find_c270()
    if dev is None:
        return None, None, None, -1
    p = subprocess.Popen(["v4l2-ctl", "-d", dev, f"--set-fmt-video=width={a.w},height={a.h},pixelformat=MJPG",
                          "--stream-mmap", f"--stream-count={a.maxf}", "--stream-to=-"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    buf = b""; br = []; t_first = None; last = None
    while True:
        chunk = p.stdout.read(65536)
        if not chunk:
            break
        buf += chunk
        while True:
            s = buf.find(b"\xff\xd8"); e = buf.find(b"\xff\xd9", s + 2)
            if s < 0 or e < 0:
                break
            jpg = buf[s:e + 2]; buf = buf[e + 2:]
            t = time.perf_counter() - t0
            g = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_4)
            if g is None:
                continue
            br.append(float(g.mean())); last = jpg
            if t_first is None:
                t_first = t
            if len(br) >= a.k and max(br[-a.k:]) - min(br[-a.k:]) <= a.tol:
                p.kill(); p.wait()
                return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR), t_first, t, len(br) - 1
    p.wait()
    if last is None:
        return None, None, None, -1
    return cv2.imdecode(np.frombuffer(last, np.uint8), cv2.IMREAD_COLOR), t_first, time.perf_counter() - t0, -1


sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind(("0.0.0.0", a.port))
print(f"ready, listening udp {a.port} -> {out}", flush=True)
n = 0; skipped = 0
while n < a.n:
    data, _ = sock.recvfrom(256)
    t_recv = time.time(); t0 = time.perf_counter()
    parts = data.decode(errors="replace").split()
    if len(parts) < 4 or parts[0] != "PIR" or parts[1] != "1":
        continue
    t_app, mcu_ms = float(parts[2]), parts[3]
    img, t_first, t_st, idx = capture(t0)
    if img is None:
        print(f"#{n}: カメラが読めない", flush=True); continue
    x = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), (W, H), interpolation=cv2.INTER_AREA)[None]
    t1 = time.perf_counter(); it.set_tensor(inp["index"], x); it.invoke(); t2 = time.perf_counter()
    cls = it.get_tensor(od[1]["index"])[0]; sc = it.get_tensor(od[2]["index"])[0]
    kk = int(np.argmax(sc)); c = int(cls[kk]); top = labels[c] if c < len(labels) else str(c)
    cv2.imwrite(f"{out}/t{n}.jpg", img)
    w.writerow([n, f"{t_app:.3f}", mcu_ms, f"{t_recv:.3f}", f"{(t_recv - t_app) * 1000:.1f}", f"{t_first:.3f}",
                f"{t_st:.3f}", idx, f"{t2 - t0:.3f}", f"{(t2 - t1) * 1000:.1f}", top, f"{sc[kk]:.3f}", skipped])
    f.flush()
    print(f"#{n}: app->recv {(t_recv - t_app) * 1000:.0f} ms  first {t_first:.2f}  stable {t_st:.2f} (#{idx})  "
          f"result {t2 - t0:.2f} s  top={top} {sc[kk]:.2f}", flush=True)
    n += 1
    # 撮影中にたまった反応は捨てる（数だけ記録）
    sock.setblocking(False); skipped = 0
    try:
        while True:
            sock.recvfrom(256); skipped += 1
    except BlockingIOError:
        pass
    sock.setblocking(True)
f.close()
print("->", out)
