#!/usr/bin/env python3
"""E2：カメラを開いてから「使える 1 枚」と推論の結果が出るまでの遅れを、繰り返し測る（UNO Q の ~/bear/ で動かす）。
1 回の流れ: open() → 1 枚ずつ読んで平均の明るさを記録 → 明るさが落ち着いたら（直近 k 枚の変化が tol 以内）その 1 枚を推論 → close → 待つ。
「落ち着いた」の判定は目安なので、後から frames.csv で見直せるよう、全部の枚の明るさを残す。
例: ~/bear-venv/bin/python unoq_cam_latency.py --dev /dev/video2 --n 10 --gap 20
出力: lat_日時/trials.csv、frames.csv、tN_first.jpg / tN_stable.jpg"""
import argparse
import csv
import os
import time

import cv2
import numpy as np
from ai_edge_litert.interpreter import Interpreter

ap = argparse.ArgumentParser()
ap.add_argument("--dev", default="/dev/video2")
ap.add_argument("--w", type=int, default=640)
ap.add_argument("--h", type=int, default=480)
ap.add_argument("--n", type=int, default=10)
ap.add_argument("--gap", type=float, default=20, help="試行の間の待ち（カメラは閉じている）")
ap.add_argument("--k", type=int, default=5, help="落ち着いたと見る連続枚数")
ap.add_argument("--tol", type=float, default=2.0, help="直近 k 枚の明るさ（0〜255）の最大−最小")
ap.add_argument("--maxf", type=int, default=150, help="1 回で読む最大枚数")
ap.add_argument("--threads", type=int, default=4)
a = ap.parse_args()

out = time.strftime("lat_%Y%m%d_%H%M%S")
os.makedirs(out, exist_ok=True)
tw = csv.writer(f_t := open(f"{out}/trials.csv", "w", newline=""))
tw.writerow(["trial", "t_open_start", "open_s", "first_frame_s", "stable_s", "stable_idx", "result_s", "close_s",
             "infer_ms", "top", "score", "bright_first", "bright_stable"])
fw = csv.writer(f_f := open(f"{out}/frames.csv", "w", newline=""))
fw.writerow(["trial", "i", "t_from_open", "bright"])

labels = [x.strip() for x in open("coco_labels.txt")]
it = Interpreter("ssd_mobilenet_v2_coco_quant_postprocess.tflite", num_threads=a.threads)
it.allocate_tensors()
inp = it.get_input_details()[0]; H, W = inp["shape"][1:3]; od = it.get_output_details()
it.set_tensor(inp["index"], np.zeros((1, H, W, 3), np.uint8)); it.invoke()  # 1 回目の重さを試行から外す

time.sleep(a.gap)
for n in range(a.n):
    t_wall = time.time(); t0 = time.perf_counter()
    cap = cv2.VideoCapture(a.dev, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, a.w); cap.set(cv2.CAP_PROP_FRAME_HEIGHT, a.h)
    t_open = time.perf_counter() - t0
    br = []; first = stable = None; t_first = t_stable = None; idx = -1
    for i in range(a.maxf):
        ok, f = cap.read()
        if not ok:
            continue
        t = time.perf_counter() - t0
        b = float(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).mean()); br.append(b)
        fw.writerow([n, i, f"{t:.4f}", f"{b:.2f}"])
        if first is None:
            first, t_first = f, t
        if len(br) >= a.k and max(br[-a.k:]) - min(br[-a.k:]) <= a.tol:
            stable, t_stable, idx = f, t, i
            break
    if stable is None:
        stable, t_stable, idx = f, t, -1  # 落ち着かなかった：最後の 1 枚で代用（stable_idx=-1）
    x = cv2.resize(cv2.cvtColor(stable, cv2.COLOR_BGR2RGB), (W, H), interpolation=cv2.INTER_AREA)[None]
    t1 = time.perf_counter(); it.set_tensor(inp["index"], x); it.invoke(); t2 = time.perf_counter()
    cls = it.get_tensor(od[1]["index"])[0]; s = it.get_tensor(od[2]["index"])[0]
    kk = int(np.argmax(s)); c = int(cls[kk]); top = labels[c] if c < len(labels) else str(c)
    t_res = t2 - t0
    tc = time.perf_counter(); cap.release(); t_close = time.perf_counter() - tc
    cv2.imwrite(f"{out}/t{n}_first.jpg", first); cv2.imwrite(f"{out}/t{n}_stable.jpg", stable)
    tw.writerow([n, f"{t_wall:.3f}", f"{t_open:.3f}", f"{t_first:.3f}", f"{t_stable:.3f}", idx, f"{t_res:.3f}",
                 f"{t_close:.3f}", f"{(t2 - t1) * 1000:.1f}", top, f"{s[kk]:.3f}", f"{br[0]:.1f}", f"{br[-1]:.1f}"])
    f_t.flush(); f_f.flush()
    print(f"trial {n}: open {t_open:.2f}  first {t_first:.2f}  stable {t_stable:.2f} (#{idx})  result {t_res:.2f} s  "
          f"top={top} {s[kk]:.2f}  bright {br[0]:.0f}->{br[-1]:.0f}", flush=True)
    time.sleep(a.gap)
f_t.close(); f_f.close()
print("->", out)
